"""Resolve live story eligibility, privilege filters and spoiler prerequisites."""

from dataclasses import dataclass

from . import catalogue, interests, progress


@dataclass(frozen=True)
class Admission:
    listener: str
    as_of: str
    profile: dict
    latest: dict
    completed: set
    learned: dict

    def scope(self):
        return {"listener": self.listener, "as_of": self.as_of, "profile_revision": self.profile["revision"]}


def prepare(db, data):
    listener, at = progress.listener_scope(data)
    policy = interests.get(db, listener)
    plays = progress.history(db, listener, at)
    current, completed = progress.states(plays)
    learned = interests.recent_taste(plays, at) if policy["personalized"] else {}
    return Admission(listener, at, policy, current, completed, learned)


def unfinished_prerequisite(db, row, admission):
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
    if unfinished_prerequisite(db, row, admission):
        return "prerequisite-unfinished"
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
    return {**admission.scope(), "episode": code, "story": row["story"], "eligible": reason is None,
            "reason": reason, "chosen_release": selected}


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
