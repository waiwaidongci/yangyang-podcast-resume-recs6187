"""Resolve live story eligibility, privilege filters and spoiler prerequisites."""

from dataclasses import dataclass, field

from . import catalogue, clearance, interests, progress, segments


@dataclass(frozen=True)
class Admission:
    listener: str
    as_of: str
    profile: dict
    latest: dict
    completed: set
    learned: dict
    clearances: dict = field(default_factory=dict)
    interval_episode: dict = field(default_factory=dict)

    def scope(self):
        return {"listener": self.listener, "as_of": self.as_of, "profile_revision": self.profile["revision"]}


def prepare(db, data):
    listener, at = progress.listener_scope(data)
    policy = interests.get(db, listener)
    plays = progress.history(db, listener, at)
    current, completed = progress.states(plays)
    learned = interests.recent_taste(plays, at) if policy["personalized"] else {}
    interval_episode = progress.latest_interval_episode(db, listener, at)
    return Admission(listener, at, policy, current, completed, learned,
                     clearance.map_for(db, listener), interval_episode)


def prerequisite_chain(db, story):
    """Immediate predecessor first, then upstream stories (spoiler order)."""
    chain = []
    next_id = catalogue.story(db, story)["predecessor"]
    while next_id:
        chain.append(next_id)
        next_id = catalogue.story(db, next_id)["predecessor"]
    return chain


def prerequisite_statuses(db, admission, story):
    """Per-predecessor satisfaction under completion and merged coverage.

    A predecessor is satisfied by an explicit finish event, or — when interval
    data exists — by complete merged actual-listening coverage on the edition
    the queue would currently select.  Interval coverage with holes reports
    ``basis="coverage"`` and the uncovered ranges.
    """
    statuses = []
    for pred in prerequisite_chain(db, story):
        if pred in admission.completed:
            statuses.append({"story": pred, "completed": True, "satisfied": True,
                            "basis": "finish", "resume_seconds": None, "gaps": []})
            continue
        options = [r for r in catalogue.playable(
            db, admission.profile["language"], admission.as_of, admission.profile["tier"])
            if r["story"] == pred]
        if options:
            previous = admission.latest.get(pred)
            if previous is None and pred in admission.interval_episode:
                previous = {"episode": admission.interval_episode[pred]}
            target = select_edition(options, previous)
            coverage = segments.story_coverage(
                db, admission.listener, pred, target, admission.as_of)
            if coverage is not None and coverage["projected_any"]:
                statuses.append({"story": pred, "completed": False,
                                 "satisfied": bool(coverage["complete"]),
                                 "basis": "coverage",
                                 "resume_seconds": coverage["resume_seconds"],
                                 "gaps": coverage["gaps"]})
                continue
        statuses.append({"story": pred, "completed": False, "satisfied": False,
                        "basis": "none", "resume_seconds": None, "gaps": []})
    return statuses


def prerequisite_gate(db, row, admission):
    """Return ``(reason, status)`` for the first unsatisfied predecessor."""
    for status in prerequisite_statuses(db, admission, row["story"]):
        if status["satisfied"]:
            continue
        if status["basis"] == "coverage":
            return "prerequisite-gaps", status
        return "prerequisite-unfinished", status
    return None, None


def gate_detail(db, row, admission):
    _, status = prerequisite_gate(db, row, admission)
    return status


def unfinished_prerequisite(db, row, admission):
    """Legacy completion-only walk, kept for direct callers/tests."""
    next_id = row["predecessor"]
    while next_id:
        if next_id not in admission.completed:
            return next_id
        next_id = catalogue.story(db, next_id)["predecessor"]
    return None


def rejection(db, row, admission):
    if row["withdrawn"]:
        return "withdrawn"
    if row["published_at"] > admission.as_of:
        return "not-published"
    profile = admission.profile
    if row["language"] != profile["language"]:
        return "language-mismatch"
    if row["tier"] > profile["tier"]:
        return "tier-too-high"
    if row["genre"] in profile["blocked"]:
        return "blocked-genre"
    row_state = admission.latest.get(row["story"])
    if row_state and row_state["action"] == "finish":
        return "story-completed"
    code, _ = prerequisite_gate(db, row, admission)
    if code is not None:
        # Grandfathered openings keep resuming even when a concurrent re-cut
        # replacement later exposes predecessor gaps:
        #  - an explicit 放行 clearance was booked for this story, or
        #  - the listener has already started this successor (playback or
        #    real intervals on it) -- it is already 开播 for them.
        if admission.clearances.get(row["story"]) is not None:
            return None
        if row["story"] in admission.latest or row["story"] in admission.interval_episode:
            return None
        return code
    return None


def grandfathered(db, row, admission):
    """Describe why a gated successor is still allowed to resume."""
    record = admission.clearances.get(row["story"])
    if record is not None:
        return {"source": "clearance", "reason": record["reason"],
                "booking_sequence": record["booking_sequence"], "episode": record["episode"]}
    if row["story"] in admission.latest or row["story"] in admission.interval_episode:
        return {"source": "playback-history", "reason": "already-opened",
                "booking_sequence": None, "episode": row["episode"]}
    return None


def select_edition(rows, previous):
    active = [row for row in rows if previous is not None and row["episode"] == previous["episode"]]
    return active[0] if active else rows[0]


def candidates(db, admission):
    editions = {}
    rejected = {}
    rows = catalogue.playable(db, admission.profile["language"], admission.as_of, admission.profile["tier"])
    for release in rows:
        reason = rejection(db, release, admission)
        if reason:
            rejected[release["episode"]] = reason
        else:
            editions.setdefault(release["story"], []).append(release)
    items = {}
    for story, options in editions.items():
        selected = select_edition(options, admission.latest.get(story))
        items[story] = selected
        for item in options:
            if item["episode"] != selected["episode"]:
                rejected[item["episode"]] = "alternative-edition"
    return items, rejected


def diagnostic(db, data):
    admission = prepare(db, data)
    code = catalogue.key(data.get("episode"), "episode")
    row = catalogue.read(db, code)
    reason = rejection(db, row, admission)
    selected = None
    if reason is None:
        selected = candidates(db, admission)[0][row["story"]]["episode"]
        if selected != code:
            reason = "alternative-edition"
    result = {**admission.scope(), "episode": code, "story": row["story"],
              "eligible": reason is None, "reason": reason, "chosen_release": selected}
    clearance_record = admission.clearances.get(row["story"])
    if clearance_record is not None:
        result["clearance_reason"] = clearance_record["reason"]
        result["clearance"] = {
            "episode": clearance_record["episode"], "reason": clearance_record["reason"],
            "booking_sequence": clearance_record["booking_sequence"],
            "cleared_at": clearance_record["cleared_at"]}
    if reason == "prerequisite-gaps":
        result["gate"] = gate_detail(db, row, admission)
    return result


def slate(db, data):
    admission = prepare(db, data)
    items, rejected = candidates(db, admission)
    return {**admission.scope(), "reach": len(items), "eligible_stories": sorted(items),
            "suppressed": [{"episode": episode, "reason": reason} for episode, reason in sorted(rejected.items())]}


def prerequisites(db, data):
    admission = prepare(db, data)
    story = catalogue.story(db, catalogue.key(data.get("story"), "story"))
    lineage = []
    previous = story["predecessor"]
    while previous:
        lineage.append({"story": previous, "completed": previous in admission.completed})
        previous = catalogue.story(db, previous)["predecessor"]
    lineage.reverse()
    status_by_story = {item["story"]: item
                       for item in prerequisite_statuses(db, admission, story["story"])}
    for node in lineage:
        status = status_by_story.get(node["story"])
        if status is None:
            continue
        node["basis"] = status["basis"]
        if status["satisfied"]:
            # A predecessor is 补齐 either by finish or by complete merged coverage.
            node["completed"] = True
        if status.get("gaps"):
            node["gaps"] = status["gaps"]
        if status.get("resume_seconds") is not None:
            node["resume_seconds"] = status["resume_seconds"]
    return {**admission.scope(), "story": story["story"], "prerequisites": lineage,
            "eligible_by_completion": all(item["completed"] for item in lineage)}


def series_access(db, data):
    admission = prepare(db, data)
    selected = catalogue.series_catalogue(db, data)
    candidates_by_story, _ = candidates(db, admission)
    records = []
    for entry in selected["stories"]:
        ready = candidates_by_story.get(entry["story"])
        lineage = prerequisites(db, {**data, "story": entry["story"]})["prerequisites"]
        records.append({
            "story": entry["story"],
            "completed": entry["story"] in admission.completed,
            "release": ready["episode"] if ready else None,
            "missing_prerequisites": [node["story"] for node in lineage if not node["completed"]],
            "active_editions": entry["active"],
        })
    return {**admission.scope(), "series": selected["series"], "stories": records}


def verify_queue(db, data):
    admission = prepare(db, data)
    episodes = data.get("episodes")
    if not isinstance(episodes, list) or len(episodes) > 40:
        raise ValueError("episodes must provide at most 40 release identifiers")
    allowed, rejected = candidates(db, admission)
    choices = {row["episode"] for row in allowed.values()}
    results = []
    unique = set()
    for episode in episodes:
        code = catalogue.key(episode, "episode")
        row = catalogue.read(db, code)
        reason = rejection(db, row, admission) or rejected.get(code)
        if code in unique:
            reason = "duplicate-entry"
        unique.add(code)
        results.append({"episode": code, "eligible": code in choices and reason is None, "reason": reason})
    return {**admission.scope(), "valid": all(row["eligible"] for row in results), "results": results}
