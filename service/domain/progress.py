"""Track idempotent playback, chronological progress and completion by story."""

from . import catalogue


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_progress(
            event TEXT PRIMARY KEY, listener TEXT NOT NULL,
            episode TEXT NOT NULL REFERENCES podcast_release,
            seconds INTEGER NOT NULL, action TEXT NOT NULL, played_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_progress_listener ON podcast_progress(listener,played_at,event)")


def report(row):
    return {name: row[name] for name in ("event", "listener", "episode", "seconds", "action", "played_at")}


def write(db, data):
    event = catalogue.key(data.get("event"), "event")
    listener = catalogue.key(data.get("listener"), "listener")
    episode = catalogue.read(db, catalogue.key(data.get("episode"), "episode"))
    action = data.get("action")
    if action not in ("seek", "listen", "finish", "restart"):
        raise ValueError("action must be seek, listen, finish or restart")
    seconds = catalogue.integer(data.get("seconds"), "seconds", 0, episode["duration"])
    at = data.get("played_at")
    catalogue.stamp(at, "played_at")
    if (action == "finish" and seconds != episode["duration"]) or (action == "restart" and seconds != 0):
        raise ValueError("finish must be at duration and restart must be at zero")
    payload = {"listener": listener, "episode": episode["episode"], "seconds": seconds, "action": action,
               "played_at": at, "event": event}
    prior = db.execute("SELECT * FROM podcast_progress WHERE event=?", (event,)).fetchone()
    if prior is not None:
        if report(prior) != payload:
            raise ValueError("event already identifies a different listening action")
        return {**payload, "recorded": False}
    if episode["withdrawn"] or at < episode["published_at"]:
        raise ValueError("episode unavailable for playback logging")
    db.execute("""
        INSERT INTO podcast_progress(event,listener,episode,seconds,action,played_at)
        VALUES(:event,:listener,:episode,:seconds,:action,:played_at)
    """, payload)
    return {**payload, "recorded": True}


def history(db, listener, as_of):
    return db.execute("""
        SELECT p.*,r.story,r.duration,r.genre,r.withdrawn,s.series FROM podcast_progress p
        JOIN podcast_release r ON p.episode=r.episode JOIN podcast_story s ON r.story=s.story
        WHERE p.listener=? AND p.played_at<=? ORDER BY p.played_at,p.event
    """, (listener, as_of)).fetchall()


def listener_scope(data):
    listener = catalogue.key(data.get("listener"), "listener")
    at = data.get("as_of")
    catalogue.stamp(at, "as_of")
    return listener, at


def completed(db, listener, as_of):
    return {row["story"] for row in history(db, listener, as_of) if row["action"] == "finish"}


def states(rows):
    latest = {}
    completion = set()
    for row in rows:
        latest[row["story"]] = row
        if row["action"] == "finish":
            completion.add(row["story"])
    return latest, completion


def position(row, duration):
    if row["action"] == "finish":
        return duration
    if row["action"] == "restart":
        return 0
    if row["duration"] == duration:
        return min(row["seconds"], duration)
    return min(round(row["seconds"] * duration / row["duration"]), duration)


def status(db, data):
    listener, at = listener_scope(data)
    latest, completion = states(history(db, listener, at))
    return {"listener": listener, "as_of": at, "stories": [
        {"story": story, "episode": row["episode"], "seconds": row["seconds"], "duration": row["duration"],
         "ever_finished": story in completion, "current_action": row["action"], "played_at": row["played_at"],
         "withdrawn_source": bool(row["withdrawn"])} for story, row in sorted(latest.items())
    ]}


def timeline(db, data):
    listener, at = listener_scope(data)
    limit = catalogue.integer(data.get("limit", 20), "limit", 1, 100)
    code = data.get("story")
    if code is not None:
        catalogue.story(db, catalogue.key(code, "story"))
    rows = [row for row in history(db, listener, at) if code is None or row["story"] == code]
    return {"listener": listener, "story": code, "events": [
        {**report(row), "story": row["story"], "series": row["series"]} for row in rows[-limit:][::-1]
    ]}


def compare_releases(db, data):
    listener, at = listener_scope(data)
    release = catalogue.read(db, catalogue.key(data.get("episode"), "episode"))
    if release["withdrawn"] or release["published_at"] > at:
        raise ValueError("target release is unavailable")
    latest, completion = states(history(db, listener, at))
    row = latest.get(release["story"])
    if row is None:
        return {"story": release["story"], "source": None, "target": release["episode"], "seconds": 0,
                "ever_finished": False, "mapped": False}
    return {"story": release["story"], "source": row["episode"], "target": release["episode"],
            "seconds": position(row, release["duration"]), "ever_finished": release["story"] in completion,
            "mapped": row["episode"] != release["episode"]}


def participation(db, data):
    listener, at = listener_scope(data)
    selected = history(db, listener, at)
    latest, completion = states(selected)
    return {
        "listener": listener, "as_of": at, "distinct_stories": len(latest),
        "finished_stories": len(completion), "events": len(selected),
        "partial_stories": sum(0 < row["seconds"] < row["duration"] and row["story"] not in completion
                               for row in latest.values()),
    }


def recent_series(db, data):
    listener, at = listener_scope(data)
    rows = history(db, listener, at)
    scoped = {}
    for row in rows:
        stats = scoped.setdefault(row["series"], {"stories": set(), "completed": set(),
                                                  "last_played_at": None, "events": 0})
        stats["stories"].add(row["story"])
        if row["action"] == "finish":
            stats["completed"].add(row["story"])
        stats["last_played_at"] = row["played_at"]
        stats["events"] += 1
    return {"listener": listener, "as_of": at, "series": [
        {"series": series, "stories": len(stats["stories"]), "completed": len(stats["completed"]),
         "last_played_at": stats["last_played_at"], "events": stats["events"]}
        for series, stats in sorted(scoped.items(), key=lambda item: (item[1]["last_played_at"], item[0]), reverse=True)
    ]}
