"""Rank resumable episodes and safe discovery candidates under queue caps."""

from collections import Counter

from . import catalogue, eligibility, interests, progress


def reason_for(row, previous, resume):
    if resume:
        return "continue" if row["episode"] == previous["episode"] else "continue-alternate"
    if previous:
        return "restart"
    return "next-episode" if row["predecessor"] else "discover"


def grade(admission, row, db=None):
    previous = admission.latest.get(row["story"])
    coverage_info = None
    if db is not None:
        resume_info = progress.resume_for_release(db, admission, row)
        resume = resume_info["seconds"]
        resume_basis = resume_info["basis"]
        coverage_info = resume_info.get("coverage")
    else:
        resume = progress.position(previous, row["duration"]) if previous else 0
        resume_basis = "point" if previous is not None else "none"
    has_interval_history = bool(coverage_info and coverage_info.get("interval_count"))
    if resume > 0:
        continuation = 20
    elif previous is not None or has_interval_history:
        continuation = 9
    else:
        continuation = 0
    taste = interests.score(admission.profile, admission.learned, row["genre"])
    gap = catalogue.stamp(admission.as_of, "as_of") - catalogue.stamp(row["published_at"], "published_at")
    freshness = round(max(0, 1 - gap.total_seconds() / (45 * 86400)), 6)
    serial = 3 if row["predecessor"] else 0
    grade = continuation + taste["combined"] + freshness + serial
    if previous is not None:
        source_episode = previous["episode"]
    elif coverage_info is not None and coverage_info.get("sources"):
        direct = next((s for s in coverage_info["sources"] if s["episode"] == row["episode"]
                       and s["transferred"]), None)
        source_episode = row["episode"] if direct else coverage_info["sources"][0]["episode"]
    else:
        source_episode = None
    if resume > 0:
        if source_episode == row["episode"]:
            reason = "continue"
        else:
            reason = "continue-alternate"
    elif previous is not None:
        reason = "restart"
    elif has_interval_history:
        reason = "restart"
    else:
        reason = "next-episode" if row["predecessor"] else "discover"
    grandfather = eligibility.grandfathered(db, row, admission) if db is not None else None
    clearance_record = admission.clearances.get(row["story"])
    if clearance_record is not None:
        clearance_reason = clearance_record["reason"]
        clearance_readback = {
            "episode": clearance_record["episode"],
            "reason": clearance_record["reason"],
            "booking_sequence": clearance_record["booking_sequence"],
            "cleared_at": clearance_record["cleared_at"],
            "source": "clearance"}
    elif grandfather is not None:
        clearance_reason = grandfather["reason"]
        clearance_readback = grandfather
    elif row["predecessor"] and db is not None:
        statuses = eligibility.prerequisite_statuses(db, admission, row["story"])
        if statuses and all(item["basis"] == "finish" and item["satisfied"] for item in statuses):
            clearance_reason = "prerequisites-completed"
        elif statuses and all(item["satisfied"] for item in statuses):
            clearance_reason = "prerequisites-covered"
        else:
            clearance_reason = None
        clearance_readback = None
    elif row["predecessor"]:
        clearance_reason = "prerequisites-completed" if admission.completed else None
        clearance_readback = None
    else:
        clearance_reason = None
        clearance_readback = None
    item = {
        "episode": row["episode"], "story": row["story"], "series": row["series"], "genre": row["genre"],
        "title": row["title"], "published_at": row["published_at"], "duration": row["duration"],
        "reason": reason, "resume_seconds": resume, "resume_basis": resume_basis,
        "score": round(grade, 6),
        "source_episode": source_episode,
        "clearance_reason": clearance_reason,
        "admission_reason": clearance_reason,
        "clearance": clearance_readback,
        "components": {"continuation": continuation, "explicit": taste["explicit"],
                       "inferred": taste["inferred"], "freshness": freshness, "serial": serial},
    }
    if coverage_info is not None and coverage_info.get("projected_any"):
        item["coverage"] = {
            "mode": "segment-interval-merge",
            "complete": coverage_info["complete"],
            "heard_seconds": coverage_info["heard_seconds"],
            "gap_seconds": coverage_info["gap_seconds"],
            "gaps": coverage_info["gaps"],
            "covered_ranges": coverage_info["covered_ranges"],
        }
    return item


def order(admission, releases, db=None):
    ranked = [grade(admission, release, db) for release in releases]
    ranked.sort(key=lambda row: (-row["score"], row["episode"]))
    return ranked


def allocate(items, limit, series_cap, discovery_cap):
    used = Counter()
    discovery = 0
    chosen = []
    suppressed = []
    for item in items:
        discover = item["reason"] in ("discover", "next-episode")
        if len(chosen) == limit:
            why = "queue-limit"
        elif used[item["series"]] >= series_cap:
            why = "series-cap"
        elif discover and discovery == discovery_cap:
            why = "discovery-cap"
        else:
            chosen.append({**item, "position": len(chosen) + 1})
            used[item["series"]] += 1
            discovery += int(discover)
            continue
        suppressed.append({"episode": item["episode"], "reason": why})
    return chosen, suppressed


def recommend(db, data):
    admission = eligibility.prepare(db, data)
    limit = catalogue.integer(data.get("limit", 8), "limit", 1, 40)
    per_series = catalogue.integer(data.get("per_series", min(2, limit)), "per_series", 1, limit)
    max_discovery = catalogue.integer(data.get("max_discovery", min(3, limit)), "max_discovery", 0, limit)
    releases, rejected = eligibility.candidates(db, admission)
    ranked = order(admission, releases.values(), db)
    chosen, suppressed = allocate(ranked, limit, per_series, max_discovery)
    return {
        **admission.scope(),
        "algorithm": "resume-and-prerequisite",
        "scoped_stories": len(releases),
        "episodes": chosen,
        "suppressed_counts": dict(Counter([*rejected.values(), *(row["reason"] for row in suppressed)])),
    }


def explain(db, data):
    admission = eligibility.prepare(db, data)
    item = catalogue.read(db, catalogue.key(data.get("episode"), "episode"))
    why = eligibility.rejection(db, item, admission)
    if why:
        return {**admission.scope(), "episode": item["episode"], "eligible": False, "reason": why}
    candidates, _ = eligibility.candidates(db, admission)
    chosen = candidates[item["story"]]
    if chosen["episode"] != item["episode"]:
        return {**admission.scope(), "episode": item["episode"], "eligible": False,
                "reason": "alternative-edition", "chosen_episode": chosen["episode"]}
    return {**admission.scope(), "eligible": True, "item": grade(admission, item, db)}


def partition(db, data):
    result = recommend(db, data)
    resumptions = []
    discoveries = []
    clearance_readback = []
    for item in result["episodes"]:
        (resumptions if item["source_episode"] else discoveries).append(item["episode"])
        if item["clearance_reason"] is not None:
            clearance_readback.append({
                "episode": item["episode"], "story": item["story"],
                "resume_seconds": item["resume_seconds"],
                "resume_basis": item["resume_basis"],
                "clearance_reason": item["clearance_reason"],
                "clearance": item["clearance"]})
    return {"listener": result["listener"], "as_of": result["as_of"], "profile_revision": result["profile_revision"],
            "continuations": resumptions, "discovery": discoveries,
            "clearances": clearance_readback,
            "suppressed_counts": result["suppressed_counts"]}


def resume_readback(db, data):
    """Read back every queued continuation with its resume point and 放行缘由."""
    result = recommend(db, data)
    rows = []
    for item in result["episodes"]:
        if not item["source_episode"] and not item["clearance_reason"]:
            continue
        rows.append({
            "episode": item["episode"], "story": item["story"], "series": item["series"],
            "source_episode": item["source_episode"], "reason": item["reason"],
            "resume_seconds": item["resume_seconds"], "resume_basis": item["resume_basis"],
            "clearance_reason": item["clearance_reason"],
            "admission_reason": item["admission_reason"],
            "clearance": item["clearance"],
            "coverage": item.get("coverage"),
            "score": item["score"], "position": item["position"],
        })
    return {"listener": result["listener"], "as_of": result["as_of"],
            "profile_revision": result["profile_revision"],
            "continuations": rows, "suppressed_counts": result["suppressed_counts"]}


def compare(db, data):
    before = data.get("before")
    after = data.get("after")
    if catalogue.stamp(after, "after") < catalogue.stamp(before, "before"):
        raise ValueError("after must not precede before")
    old = recommend(db, {**data, "as_of": before})["episodes"]
    new = recommend(db, {**data, "as_of": after})["episodes"]
    removed = {row["story"]: row for row in old}
    updated = []
    introduced = []
    for item in new:
        earlier = removed.pop(item["story"], None)
        if earlier is None:
            introduced.append(item["episode"])
        elif (earlier["episode"], earlier["position"], earlier["resume_seconds"]) != (
                item["episode"], item["position"], item["resume_seconds"]):
            updated.append({"story": item["story"], "before": earlier["episode"], "after": item["episode"],
                            "before_position": earlier["position"], "after_position": item["position"],
                            "before_resume_seconds": earlier["resume_seconds"],
                            "after_resume_seconds": item["resume_seconds"]})
    return {"before": before, "after": after, "introduced": introduced, "updated": updated,
            "removed": [item["episode"] for item in removed.values()]}


def listening_plan(db, data):
    output = recommend(db, data)
    budget = catalogue.integer(data.get("budget_seconds", 3600), "budget_seconds", 1, 86400)
    available = budget
    plan = []
    skipped = []
    for item in output["episodes"]:
        duration = item["duration"] - item["resume_seconds"]
        if duration > available:
            skipped.append(item["episode"])
            continue
        plan.append({"episode": item["episode"], "from_second": item["resume_seconds"],
                     "remaining_seconds": duration, "finishes_at_second": budget - available + duration})
        available -= duration
    return {"listener": output["listener"], "profile_revision": output["profile_revision"],
            "budget_seconds": budget, "unallocated_seconds": available, "items": plan, "over_budget": skipped}
