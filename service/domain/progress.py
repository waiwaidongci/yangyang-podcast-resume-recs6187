"""Track idempotent playback, chronological progress and completion by story."""

from re import fullmatch

from . import catalogue, segments


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_progress(
            event TEXT PRIMARY KEY, listener TEXT NOT NULL,
            episode TEXT NOT NULL REFERENCES podcast_release,
            seconds INTEGER NOT NULL, action TEXT NOT NULL, played_at TEXT NOT NULL
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_progress_listener ON podcast_progress(listener,played_at,event)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_listen_interval(
            interval_id TEXT PRIMARY KEY, listener TEXT NOT NULL,
            episode TEXT NOT NULL REFERENCES podcast_release,
            start_seconds INTEGER NOT NULL, end_seconds INTEGER NOT NULL,
            played_at TEXT NOT NULL, origin TEXT NOT NULL DEFAULT 'live',
            batch_id TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_interval_listener "
               "ON podcast_listen_interval(listener,episode,played_at)")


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
    interval = data.get("interval", data.get("range"))
    if interval is not None:
        add_interval(db, {"listener": listener, "episode": episode["episode"],
                          "id": event, **_interval_fields(interval, episode["duration"]),
                          "played_at": at, "origin": "live"}, origin="live")
    return {**payload, "recorded": True}


def _interval_fields(raw, duration):
    """Accept ``{start,end}`` / ``{start_seconds,end_seconds}`` or ``[s,e]``."""
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        start, end = raw
    elif isinstance(raw, dict):
        start = raw.get("start_seconds", raw.get("start", raw.get("from_seconds",
                                                              raw.get("begin", raw.get("start_position")))))
        end = raw.get("end_seconds", raw.get("end", raw.get("to_seconds",
                                                            raw.get("finish", raw.get("end_position")))))
    else:
        raise ValueError("interval must be {start,end} or [start,end]")
    if type(start) is not int or type(end) is not int:
        raise ValueError("interval endpoints must be integers")
    if not 0 <= start < end <= duration:
        raise ValueError(f"interval must satisfy 0 <= start < end <= {duration}")
    return {"start_seconds": start, "end_seconds": end}


def _interval_identity(listener, episode, start, end, played_at):
    import hashlib

    digest = hashlib.sha256(
        f"{listener}|{episode}|{start}|{end}|{played_at}".encode("utf-8")).hexdigest()
    return f"iv-{digest[:32]}"


def _extract_interval_fields(data, duration):
    raw = data.get("interval", data.get("range", data.get("segment")))
    if raw is not None:
        return _interval_fields(raw, duration)
    if any(key in data for key in ("start_seconds", "end_seconds", "start", "end",
                                   "from_seconds", "to_seconds", "start_position",
                                   "end_position")):
        return _interval_fields(data, duration)
    raise ValueError("interval requires start and end offsets")


def add_interval(db, data, *, origin="live", batch_id=None):
    """Validate and persist one actual-listening interval.

    Returns ``(row_dict, recorded)``.  Identity is the client interval id when
    supplied, otherwise a deterministic hash of the interval content, so
    retries never count the same listening twice.
    """
    listener = catalogue.key(data.get("listener"), "listener")
    episode = catalogue.read(db, catalogue.key(data.get("episode"), "episode"))
    fields = _extract_interval_fields(data, episode["duration"])
    at = data.get("played_at", data.get("listened_at", data.get("at")))
    catalogue.stamp(at, "played_at")
    interval_id = data.get("id", data.get("interval_id", data.get("event")))
    if interval_id is None:
        interval_id = _interval_identity(listener, episode["episode"],
                                         fields["start_seconds"], fields["end_seconds"], at)
    interval_id = str(interval_id)
    if not fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}", interval_id):
        raise ValueError("interval id must be 1–128 identifier characters")
    if origin == "live":
        if episode["withdrawn"] or at < episode["published_at"]:
            raise ValueError("episode unavailable for live listening logging")
    else:  # offline backfill: only genuine pre-withdrawal listening is accepted
        if at < episode["published_at"]:
            raise ValueError("backfilled listening predates publication")
        if episode["withdrawn"]:
            cutoff = episode["withdrawn_at"] if "withdrawn_at" in episode.keys() else None
            if cutoff is None:
                row = db.execute(
                    "SELECT created_at FROM podcast_booking WHERE kind='withdraw' AND episode=? "
                    "ORDER BY seq DESC LIMIT 1", (episode["episode"],)).fetchone()
                cutoff = row["created_at"].replace(" ", "T") + "Z" if row else None
            if cutoff is not None and catalogue.stamp(at, "played_at") > catalogue.stamp(cutoff, "withdrawn_at"):
                raise ValueError("backfill only covers listening before the edition was withdrawn")
    payload = {"interval_id": interval_id, "listener": listener, "episode": episode["episode"],
               "start_seconds": fields["start_seconds"], "end_seconds": fields["end_seconds"],
               "played_at": at, "origin": origin, "batch_id": batch_id}
    prior = db.execute("SELECT * FROM podcast_listen_interval WHERE interval_id=?",
                       (interval_id,)).fetchone()
    if prior is not None:
        # Identity is the listening itself: provenance (live/backfill, batch)
        # must not turn a redelivered retry into a conflicting row.
        semantic = ("listener", "episode", "start_seconds", "end_seconds", "played_at")
        if any(prior[name] != payload[name] for name in semantic):
            raise ValueError("interval id already identifies a different listening range")
        return dict(prior), False
    db.execute("""
        INSERT INTO podcast_listen_interval
            (interval_id,listener,episode,start_seconds,end_seconds,played_at,origin,batch_id)
        VALUES(:interval_id,:listener,:episode,:start_seconds,:end_seconds,:played_at,:origin,:batch_id)
    """, payload)
    return payload, True


def record_listening(db, data):
    """Action ``record-listening``: report one real played interval (no seeks)."""
    row, recorded = add_interval(db, data, origin="live")
    return {**row, "recorded": recorded}


def backfill_listening(db, data):
    """Action ``backfill-listening``: offline upload of genuine listening intervals.

    Accepts either a single interval (flat fields) or a batch under
    ``intervals``.  Every row is idempotent by interval identity; retries are
    merged and never double-counted.  Only interval ranges are accepted —
    drag/seek positions have no representation here.
    """
    listener = catalogue.key(data.get("listener"), "listener")
    batch_id = data.get("batch_id", data.get("batch"))
    if batch_id is not None:
        batch_id = catalogue.key(batch_id, "batch_id")
    raw_intervals = (data.get("intervals") or data.get("ranges") or data.get("items")
                     or data.get("listening") or data.get("records") or data.get("events"))
    if raw_intervals is None:
        raw_intervals = [data]
    if not isinstance(raw_intervals, list) or not 1 <= len(raw_intervals) <= 1000:
        raise ValueError("intervals must contain 1–1000 ranges")
    reports = []
    recorded = 0
    replayed = 0
    for item in raw_intervals:
        if not isinstance(item, dict):
            raise ValueError("each interval must be an object")
        merged_data = {**item, "listener": item.get("listener", listener)}
        row, was_recorded = add_interval(db, merged_data, origin="backfill", batch_id=batch_id)
        recorded += int(was_recorded)
        replayed += int(not was_recorded)
        reports.append({name: row[name] for name in
                        ("interval_id", "listener", "episode", "start_seconds", "end_seconds",
                         "played_at", "origin", "batch_id")})
    return {"listener": listener, "batch_id": batch_id, "origin": "backfill",
            "submitted": len(reports), "recorded": recorded, "replayed": replayed,
            "intervals": reports}


# Action aliases for the same interval ledger contract.
report_listening = record_listening
record_interval = record_listening
record_listen_interval = record_listening
log_listening = record_listening
record_intervals = backfill_listening
upload_listening = backfill_listening
backfill_playback = backfill_listening
backfill_intervals = backfill_listening
offline_backfill = backfill_listening
submit_listening = backfill_listening


def intervals_read(db, data):
    """Read back persisted actual-listening intervals."""
    listener, at = listener_scope(data)
    code = data.get("story")
    episode = data.get("episode")
    sql = """
        SELECT i.*, r.story, r.duration FROM podcast_listen_interval i
        JOIN podcast_release r ON r.episode=i.episode
        WHERE i.listener=? AND i.played_at<=?
    """
    params = [listener, at]
    if code is not None:
        catalogue.story(db, catalogue.key(code, "story"))
        sql += " AND r.story=?"
        params.append(catalogue.key(code, "story"))
    if episode is not None:
        catalogue.read(db, catalogue.key(episode, "episode"))
        sql += " AND i.episode=?"
        params.append(catalogue.key(episode, "episode"))
    limit = catalogue.integer(data.get("limit", 100), "limit", 1, 1000)
    sql += " ORDER BY i.played_at DESC, i.interval_id DESC LIMIT ?"
    params.append(limit)
    rows = db.execute(sql, params).fetchall()
    return {"listener": listener, "as_of": at, "intervals": [dict(row) for row in rows]}


def resume_for_release(db, admission, row):
    """Coverage-aware resume point for a candidate release.

    New interval/segment data activates the merge engine; otherwise the legacy
    latest-event ratio mapping is used unchanged.
    """
    coverage = segments.story_coverage(db, admission.listener, row["story"], row,
                                       admission.as_of)
    if coverage is not None and coverage["projected_any"]:
        return {"seconds": coverage["resume_seconds"], "basis": "segment-interval-merge",
                "coverage": coverage}
    previous = admission.latest.get(row["story"])
    seconds = position(previous, row["duration"]) if previous else 0
    basis = "point-ratio" if previous is not None and previous["episode"] != row["episode"] else (
        "point" if previous is not None else "none")
    return {"seconds": seconds, "basis": basis, "coverage": coverage}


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


def latest_interval_episode(db, listener, as_of):
    """Most recent interval episode per story (the edition actually heard)."""
    rows = db.execute("""
        SELECT i.episode, r.story, i.played_at FROM podcast_listen_interval i
        JOIN podcast_release r ON r.episode=i.episode
        WHERE i.listener=? AND i.played_at<=?
        ORDER BY i.played_at DESC, i.interval_id DESC
    """, (listener, as_of)).fetchall()
    latest = {}
    for row in rows:
        latest.setdefault(row["story"], row["episode"])
    return latest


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
    coverage = segments.story_coverage(db, listener, release["story"], release, at)
    ever_finished = release["story"] in completion
    if coverage is not None and coverage["projected_any"]:
        source_episode = row["episode"] if row is not None else None
        if source_episode is None:
            transferred = [s["episode"] for s in coverage["sources"] if s["transferred"]]
            source_episode = transferred[0] if transferred else release["episode"]
        return {"story": release["story"], "source": source_episode,
                "target": release["episode"], "seconds": coverage["resume_seconds"],
                "first_unheard": coverage["resume_seconds"], "ever_finished": ever_finished,
                "mapped": source_episode != release["episode"],
                "basis": "segment-interval-merge",
                "merge": {"complete": coverage["complete"],
                          "heard_seconds": coverage["heard_seconds"],
                          "gap_seconds": coverage["gap_seconds"],
                          "gaps": coverage["gaps"],
                          "covered_ranges": coverage["covered_ranges"],
                          "sources": coverage["sources"]}}
    if row is None:
        return {"story": release["story"], "source": None, "target": release["episode"], "seconds": 0,
                "ever_finished": False, "mapped": False, "basis": "none"}
    return {"story": release["story"], "source": row["episode"], "target": release["episode"],
            "seconds": position(row, release["duration"]), "ever_finished": ever_finished,
            "mapped": row["episode"] != release["episode"], "basis": "ratio-point"}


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
