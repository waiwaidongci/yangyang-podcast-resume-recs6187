"""Editor-marked same-source segments and interval merging across editions.

A re-cut edition does not share a one-to-one timeline with the original.
Editors mark the homologous fragments: each pair of segments says which range
of the source (old) release corresponds to which range of the target (re-cut)
release.  Real listening is stored as half-open ``[start, end)`` intervals;
only those intervals are ever treated as heard.  Seek/drag points never create
intervals, so skipped ranges stay unheard.

Merge rule
----------
1. Intervals recorded directly on the target edition are taken as-is.
2. Intervals on another edition are projected through the registered segment
   map(s) onto the target timeline.  Ranges outside every marked homologous
   segment cannot be transferred and do not count.
3. Projected ranges are unioned (overlapping or adjacent ranges merge).
4. The resume position is the start of the first uncovered range -- the first
   position in the new edition the listener has not actually heard.
"""

from . import booking, catalogue


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_segment_map(
            map_id TEXT PRIMARY KEY,
            story TEXT NOT NULL REFERENCES podcast_story,
            source_episode TEXT NOT NULL REFERENCES podcast_release,
            target_episode TEXT NOT NULL REFERENCES podcast_release,
            revision INTEGER NOT NULL DEFAULT 1,
            booking_seq INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_segment(
            map_id TEXT NOT NULL REFERENCES podcast_segment_map ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            source_start INTEGER NOT NULL,
            source_end INTEGER NOT NULL,
            target_start INTEGER NOT NULL,
            target_end INTEGER NOT NULL,
            PRIMARY KEY(map_id, ordinal)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_segment_map_story ON podcast_segment_map(story)")
    db.execute("CREATE INDEX IF NOT EXISTS podcast_segment_map_pair "
               "ON podcast_segment_map(source_episode,target_episode)")


# ---------------------------------------------------------------------------
# Pure geometry
# ---------------------------------------------------------------------------

def _as_int(value, field):
    if type(value) is not int:
        raise ValueError(f"{field} must be an integer second offset")
    return value


def normalize_segments(raw, source_duration, target_duration):
    """Validate editor marks and return ordered canonical segment dicts."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 500:
        raise ValueError("segments must contain 1–500 marked fragments")
    normalized = []
    seen_source = []
    seen_target = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"segment {index} must be an object")
        ss = item.get("source_start", item.get("src_start", item.get("old_start")))
        se = item.get("source_end", item.get("src_end", item.get("old_end")))
        ts = item.get("target_start", item.get("dst_start", item.get("new_start")))
        te = item.get("target_end", item.get("dst_end", item.get("new_end")))
        if ss is None and isinstance(item.get("source"), (list, tuple)):
            ss, se = item["source"][0], item["source"][1]
        if ts is None and isinstance(item.get("target"), (list, tuple)):
            ts, te = item["target"][0], item["target"][1]
        if ss is None and isinstance(item.get("from"), (list, tuple)):
            ss, se = item["from"][0], item["from"][1]
        if ts is None and isinstance(item.get("to"), (list, tuple)):
            ts, te = item["to"][0], item["to"][1]
        if ss is None and isinstance(item.get("old"), (list, tuple)):
            ss, se = item["old"][0], item["old"][1]
        if ts is None and isinstance(item.get("new"), (list, tuple)):
            ts, te = item["new"][0], item["new"][1]
        ss = _as_int(ss, f"segments[{index}].source_start")
        se = _as_int(se, f"segments[{index}].source_end")
        ts = _as_int(ts, f"segments[{index}].target_start")
        te = _as_int(te, f"segments[{index}].target_end")
        if not (0 <= ss < se <= source_duration):
            raise ValueError(f"segment {index} source range must lie within 0..{source_duration}")
        if not (0 <= ts < te <= target_duration):
            raise ValueError(f"segment {index} target range must lie within 0..{target_duration}")
        if se - ss <= 0 or te - ts <= 0:
            raise ValueError(f"segment {index} ranges must be non-empty")
        normalized.append({"ordinal": index, "source_start": ss, "source_end": se,
                           "target_start": ts, "target_end": te})
        seen_source.append((ss, se))
        seen_target.append((ts, te))
    ordered = sorted(normalized, key=lambda s: (s["source_start"], s["source_end"]))
    for previous, current in zip(ordered, ordered[1:]):
        if current["source_start"] < previous["source_end"]:
            raise ValueError("source segments must not overlap")
        if current["target_start"] < previous["target_end"]:
            raise ValueError("target segments must not overlap and must follow source order")
    for ordinal, segment in enumerate(ordered):
        segment["ordinal"] = ordinal
    return ordered


def merge_ranges(ranges):
    """Union half-open integer ranges; overlapping or adjacent ranges merge."""
    cleaned = []
    for start, end in ranges:
        if type(start) is not int or type(end) is not int or start >= end:
            continue
        cleaned.append((start, end))
    if not cleaned:
        return []
    cleaned.sort()
    merged = [list(cleaned[0])]
    for start, end in cleaned[1:]:
        if start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def map_point(value, segment):
    """Affine map of one source second onto the target segment (rounds like progress)."""
    src_span = segment["source_end"] - segment["source_start"]
    dst_span = segment["target_end"] - segment["target_start"]
    mapped = segment["target_start"] + round((value - segment["source_start"]) * dst_span / src_span)
    return max(segment["target_start"], min(segment["target_end"], mapped))


def map_range(start, end, segments, *, reverse=False):
    """Project a half-open source interval through the marked segments.

    An interval crossing several marks is split at mark boundaries.  Endpoints
    are rounded with the same convention as ratio mapping elsewhere.
    """
    pieces = []
    for segment in segments:
        if reverse:
            ss, se = segment["target_start"], segment["target_end"]
            ts, te = segment["source_start"], segment["source_end"]
            mapped_segment = {**segment, "source_start": ss, "source_end": se,
                              "target_start": ts, "target_end": te}
        else:
            mapped_segment = segment
        lo = max(start, mapped_segment["source_start"])
        hi = min(end, mapped_segment["source_end"])
        if lo >= hi:
            continue
        out_start = map_point(lo, mapped_segment)
        out_end = map_point(hi, mapped_segment)
        if out_end <= out_start:
            # Preserve at least one second of coverage for a non-empty overlap.
            out_end = min(mapped_segment["target_end"], out_start + 1)
        pieces.append((out_start, out_end))
    return merge_ranges(pieces)


def uncovered_gaps(covered, duration):
    """Return the uncovered half-open ranges of ``[0, duration)``."""
    gaps = []
    cursor = 0
    for start, end in covered:
        if start > cursor:
            gaps.append((cursor, min(start, duration)))
        cursor = max(cursor, end)
        if cursor >= duration:
            break
    if cursor < duration:
        gaps.append((cursor, duration))
    return [(s, e) for s, e in gaps if e > s]


def first_unheard(covered, duration):
    """First resume second: the start of the first uncovered range."""
    gaps = uncovered_gaps(covered, duration)
    return gaps[0][0] if gaps else duration


def coverage_report(ranges, duration):
    merged = merge_ranges(ranges)
    gaps = uncovered_gaps(merged, duration)
    heard_seconds = sum(end - start for start, end in merged)
    resume = first_unheard(merged, duration)
    return {
        "duration": duration,
        "heard_seconds": heard_seconds,
        "covered_ranges": [{"start": s, "end": e} for s, e in merged],
        "gaps": [{"start": s, "end": e} for s, e in gaps],
        "gap_seconds": sum(e - s for s, e in gaps),
        "resume_seconds": resume,
        "first_unheard": resume,
        "complete": resume >= duration,
    }


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def _pair(data):
    source = data.get("source_episode", data.get("from_episode", data.get("old_episode",
                                                                         data.get("original_episode"))))
    target = data.get("target_episode", data.get("to_episode", data.get("new_episode",
                                                                         data.get("recut_episode"))))
    return catalogue.key(source, "source_episode"), catalogue.key(target, "target_episode")


def store_map(db, data, *, book=True):
    source_id, target_id = _pair(data)
    source = catalogue.read(db, source_id)
    target = catalogue.read(db, target_id)
    if source["story"] != target["story"]:
        raise ValueError("segment endpoints must belong to the same story")
    if source_id == target_id:
        raise ValueError("segment map needs two distinct editions")
    segments = normalize_segments(data.get("segments"), source["duration"], target["duration"])
    map_id = data.get("map_id", data.get("id"))
    if map_id is not None:
        map_id = catalogue.key(map_id, "map_id")
    else:
        map_id = f"seg-{source_id}-{target_id}"[:63]
    revision = catalogue.integer(data.get("revision", 1), "revision", 1, 100000)
    existing = db.execute("SELECT * FROM podcast_segment_map WHERE map_id=?", (map_id,)).fetchone()
    if existing is None:
        existing = db.execute(
            "SELECT * FROM podcast_segment_map WHERE source_episode=? AND target_episode=?",
            (source_id, target_id)).fetchone()
        if existing is not None:
            map_id = existing["map_id"]
    if existing is not None:
        stored = db.execute("SELECT * FROM podcast_segment WHERE map_id=? ORDER BY ordinal",
                            (map_id,)).fetchall()
        stored_shape = [(r["source_start"], r["source_end"], r["target_start"], r["target_end"])
                        for r in stored]
        incoming_shape = [(s["source_start"], s["source_end"], s["target_start"], s["target_end"])
                          for s in segments]
        if (existing["source_episode"], existing["target_episode"], existing["revision"],
                stored_shape) != (source_id, target_id, revision, incoming_shape):
            raise ValueError("segment map already exists with different editor marks")
        canonical = [{"ordinal": r["ordinal"], "source_start": r["source_start"],
                     "source_end": r["source_end"], "target_start": r["target_start"],
                     "target_end": r["target_end"]} for r in stored]
        return {"map_id": map_id, "story": source["story"], "source_episode": source_id,
                "target_episode": target_id, "revision": revision,
                "segments": canonical, "created": False,
                "booking_seq": existing["booking_seq"]}
    seq = None
    if book:
        seq = booking.book(db, "segment-map", story=source["story"], episode=target_id,
                           ref=map_id, detail={"source_episode": source_id,
                                               "target_episode": target_id,
                                               "segment_count": len(segments)})
    db.execute("""
        INSERT INTO podcast_segment_map(map_id,story,source_episode,target_episode,revision,booking_seq)
        VALUES(?,?,?,?,?,?)
    """, (map_id, source["story"], source_id, target_id, revision, seq))
    db.executemany("""
        INSERT INTO podcast_segment(map_id,ordinal,source_start,source_end,target_start,target_end)
        VALUES(?,?,?,?,?,?)
    """, [(map_id, s["ordinal"], s["source_start"], s["source_end"],
           s["target_start"], s["target_end"]) for s in segments])
    return {"map_id": map_id, "story": source["story"], "source_episode": source_id,
            "target_episode": target_id, "revision": revision,
            "segments": segments, "created": True, "booking_seq": seq}


def publish_map(db, data):
    """Action ``mark-segments``: register editor-marked homologous fragments."""
    result = store_map(db, data)
    result["mapped"] = True
    return result


# Action aliases share the same implementation.
align_segments = publish_map
publish_segment_map = publish_map
register_segments = publish_map
add_segment_map = publish_map
create_segment_map = publish_map
upsert_segment_map = store_map
mark_same_source = publish_map
align_editions = publish_map
merge_listening_intervals = merge_ranges


def get_map(db, map_id):
    row = db.execute("SELECT * FROM podcast_segment_map WHERE map_id=?", (map_id,)).fetchone()
    if row is None:
        return None
    segments = db.execute("SELECT * FROM podcast_segment WHERE map_id=? ORDER BY ordinal",
                          (map_id,)).fetchall()
    return {"map_id": row["map_id"], "story": row["story"],
            "source_episode": row["source_episode"], "target_episode": row["target_episode"],
            "revision": row["revision"], "booking_seq": row["booking_seq"],
            "created_at": row["created_at"],
            "segments": [
                {"ordinal": r["ordinal"], "source_start": r["source_start"],
                 "source_end": r["source_end"], "target_start": r["target_start"],
                 "target_end": r["target_end"]} for r in segments]}


def show_map(db, data):
    map_id = data.get("map_id", data.get("id"))
    if map_id is not None:
        report = get_map(db, catalogue.key(map_id, "map_id"))
        if report is None:
            raise ValueError("unknown segment map")
        return report
    source_id = data.get("source_episode", data.get("from_episode"))
    target_id = data.get("target_episode", data.get("to_episode"))
    if source_id and target_id:
        source_id = catalogue.key(source_id, "source_episode")
        target_id = catalogue.key(target_id, "target_episode")
        row = db.execute("""
            SELECT map_id FROM podcast_segment_map WHERE source_episode=? AND target_episode=?
        """, (source_id, target_id)).fetchone()
        if row is None:
            return {"source_episode": source_id, "target_episode": target_id, "maps": []}
        return get_map(db, row["map_id"])
    story = catalogue.key(data.get("story"), "story")
    rows = db.execute("SELECT map_id FROM podcast_segment_map WHERE story=? ORDER BY map_id",
                      (story,)).fetchall()
    return {"story": story, "maps": [get_map(db, r["map_id"]) for r in rows]}


def list_maps(db, data):
    code = data.get("story")
    if code is not None:
        catalogue.story(db, catalogue.key(code, "story"))
        rows = db.execute("SELECT map_id FROM podcast_segment_map WHERE story=? ORDER BY map_id",
                          (code,)).fetchall()
        return {"story": code, "maps": [get_map(db, r["map_id"]) for r in rows]}
    rows = db.execute("SELECT map_id FROM podcast_segment_map ORDER BY map_id").fetchall()
    return {"maps": [get_map(db, r["map_id"]) for r in rows]}


def replace_edition(db, data):
    """``replace-edition``: the re-cut takes over from the original.

    Registers the editor alignment, optionally withdraws the source release
    (default), and books a single ``edition-replaced`` accounting event whose
    sequence is the 换版 position used by the concurrency rule.
    """
    source_id, target_id = _pair(data)
    alignment = store_map(db, data, book=False)
    source_withdrawn = False
    withdraw_source = data.get("withdraw_source", data.get("withdraw", True))
    if type(withdraw_source) is not bool:
        raise ValueError("withdraw_source must be boolean")
    if withdraw_source:
        withdrawn = catalogue.withdraw(db, {"episode": source_id,
                                            "at": data.get("withdrawn_at")})
        source_withdrawn = bool(withdrawn["withdrawn"])
    seq = booking.book(db, "edition-replaced", story=alignment["story"], episode=target_id,
                       ref=alignment["map_id"],
                       detail={"source_episode": source_id, "target_episode": target_id,
                               "source_withdrawn": source_withdrawn,
                               "segment_count": len(alignment["segments"])})
    alignment["booking_seq"] = seq
    alignment["replaced"] = True
    alignment["source_withdrawn"] = source_withdrawn
    alignment["booking_sequence"] = seq
    return alignment


# ---------------------------------------------------------------------------
# Coverage projection
# ---------------------------------------------------------------------------

def maps_between(db, source_episode, target_episode):
    """All alignment maps that can project ``source_episode`` onto ``target``.

    Returns ``(segments, reverse)`` pairs; maps registered in either direction
    are supported.
    """
    found = []
    rows = db.execute("""
        SELECT * FROM podcast_segment_map WHERE source_episode=? AND target_episode=?
    """, (source_episode, target_episode)).fetchall()
    for row in rows:
        segs = db.execute("SELECT * FROM podcast_segment WHERE map_id=? ORDER BY ordinal",
                          (row["map_id"],)).fetchall()
        found.append(([dict(r) for r in segs], False, row["map_id"]))
    if not rows:
        rows = db.execute("""
            SELECT * FROM podcast_segment_map WHERE source_episode=? AND target_episode=?
        """, (target_episode, source_episode)).fetchall()
        for row in rows:
            segs = db.execute("SELECT * FROM podcast_segment WHERE map_id=? ORDER BY ordinal",
                              (row["map_id"],)).fetchall()
            found.append(([dict(r) for r in segs], True, row["map_id"]))
    return found


def story_coverage(db, listener, story, target, as_of):
    """Merge every real interval of ``story`` onto the target release.

    Returns a coverage report plus provenance, or ``None`` when the listener
    has no interval ledger rows for the story at all (callers then fall back to
    the legacy point/ratio model).
    """
    rows = db.execute("""
        SELECT i.*, r.duration AS episode_duration FROM podcast_listen_interval i
        JOIN podcast_release r ON r.episode=i.episode
        WHERE i.listener=? AND r.story=? AND i.played_at<=?
        ORDER BY i.played_at, i.interval_id
    """, (listener, story, as_of)).fetchall()
    if not rows:
        return None
    target_id = target["episode"]
    target_duration = target["duration"]
    projected = []
    sources = []
    for row in rows:
        interval = (row["start_seconds"], row["end_seconds"])
        if row["episode"] == target_id:
            pieces = [interval]
            via = None
        else:
            alignments = maps_between(db, row["episode"], target_id)
            pieces = []
            via = None
            for segments, reverse, map_id in alignments:
                pieces.extend(map_range(*interval, segments, reverse=reverse))
                via = map_id
            if not pieces:
                # No editor correspondence: this listening cannot be placed on
                # the new timeline and therefore proves nothing there.
                sources.append({"episode": row["episode"], "interval":
                                {"start": interval[0], "end": interval[1]},
                                "map_id": None, "projected_ranges": [], "transferred": False})
                continue
        mapped = merge_ranges(pieces)
        projected.extend(mapped)
        sources.append({"episode": row["episode"],
                        "interval": {"start": interval[0], "end": interval[1]},
                        "map_id": via,
                        "projected_ranges": [{"start": s, "end": e} for s, e in mapped],
                        "transferred": bool(mapped)})
    report = coverage_report(projected, target_duration)
    report["listener"] = listener
    report["story"] = story
    report["episode"] = target_id
    report["interval_count"] = len(rows)
    report["projected_any"] = bool(projected)
    report["sources"] = sources
    return report


def coverage_action(db, data):
    """Read back the merged coverage and first unheard position for one release."""
    listener = catalogue.key(data.get("listener"), "listener")
    at = data.get("as_of")
    catalogue.stamp(at, "as_of")
    episode = catalogue.read(db, catalogue.key(data.get("episode"), "episode"))
    report = story_coverage(db, listener, episode["story"], episode, at)
    if report is None:
        # No interval ledger rows: fall back to the legacy latest-point mapping.
        from . import progress

        latest, completion = progress.states(progress.history(db, listener, at))
        previous = latest.get(episode["story"])
        seconds = progress.position(previous, episode["duration"]) if previous else 0
        mode = ("ratio-point" if previous is not None and previous["episode"] != episode["episode"]
                else "point" if previous is not None else "none")
        return {"listener": listener, "as_of": at, "story": episode["story"],
                "episode": episode["episode"], "duration": episode["duration"],
                "mode": mode, "has_intervals": False,
                "resume_seconds": seconds, "first_unheard": seconds,
                "ever_finished": episode["story"] in completion,
                "complete": bool(episode["story"] in completion),
                "covered_ranges": [], "gaps": [], "sources": []}
    report["as_of"] = at
    report["mode"] = "segment-interval-merge"
    report["has_intervals"] = True
    return report


resume_position_action = coverage_action
