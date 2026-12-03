"""Rank resumable episodes and safe discovery candidates under queue caps."""

from collections import Counter

from . import catalogue, eligibility, interests, progress


def reason_for(row, previous, resume):
    if resume:
        return "continue" if row["episode"] == previous["episode"] else "continue-alternate"
    if previous:
        return "restart"
    return "next-episode" if row["predecessor"] else "discover"


def grade(admission, row):
    previous = admission.latest.get(row["story"])
    resume = progress.position(previous, row["duration"]) if previous else 0
    taste = interests.score(admission.profile, admission.learned, row["genre"])
    gap = catalogue.stamp(admission.as_of, "as_of") - catalogue.stamp(row["published_at"], "published_at")
    freshness = round(max(0, 1 - gap.total_seconds() / (45 * 86400)), 6)
    continuation = 20 if resume else (9 if previous else 0)
    serial = 3 if row["predecessor"] else 0
    grade = continuation + taste["combined"] + freshness + serial
    return {
        "episode": row["episode"], "story": row["story"], "series": row["series"], "genre": row["genre"],
        "title": row["title"], "published_at": row["published_at"], "duration": row["duration"],
        "reason": reason_for(row, previous, resume), "resume_seconds": resume, "score": round(grade, 6),
        "source_episode": previous["episode"] if previous else None,
        "components": {"continuation": continuation, "explicit": taste["explicit"],
                       "inferred": taste["inferred"], "freshness": freshness, "serial": serial},
    }


def order(admission, releases):
    ranked = [grade(admission, release) for release in releases]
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
    ranked = order(admission, releases.values())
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
    return {**admission.scope(), "eligible": True, "item": grade(admission, item)}


def partition(db, data):
    result = recommend(db, data)
    resumptions = []
    discoveries = []
    for item in result["episodes"]:
        (resumptions if item["source_episode"] else discoveries).append(item["episode"])
    return {"listener": result["listener"], "as_of": result["as_of"], "profile_revision": result["profile_revision"],
            "continuations": resumptions, "discovery": discoveries, "suppressed_counts": result["suppressed_counts"]}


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
