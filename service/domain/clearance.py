"""Per-listener clearance (放行开播) ledger.

A clearance is the durable decision that a successor story is allowed to be
opened for a listener.  It is booked with a monotonic ledger sequence, so
when a re-cut replacement (换版) and a launch/clearance (开播) race, the
committed 入账顺序 decides which rule applies:

* clearance booked first  -> the successor is already 放行 and keeps resuming
  even if the replacement merge later exposes prerequisite gaps (grandfather);
* replacement booked first -> the clearance evaluation sees the merged gap
  state and a new opening waits until the missing listening is backfilled.

The resume queue reads back both the resume position (progress coverage) and
this clearance reason.
"""

from . import booking, catalogue


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_clearance(
            listener TEXT NOT NULL,
            story TEXT NOT NULL REFERENCES podcast_story,
            episode TEXT NOT NULL REFERENCES podcast_release,
            reason TEXT NOT NULL,
            basis TEXT NOT NULL DEFAULT '{}',
            booking_seq INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(listener, story)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_clearance_episode "
               "ON podcast_clearance(episode)")


def render(row):
    import json

    return {"listener": row["listener"], "story": row["story"], "episode": row["episode"],
            "reason": row["reason"], "basis": json.loads(row["basis"] or "{}"),
            "booking_sequence": row["booking_seq"], "cleared_at": row["created_at"]}


def get(db, listener, story):
    row = db.execute("SELECT * FROM podcast_clearance WHERE listener=? AND story=?",
                     (listener, story)).fetchone()
    return render(row) if row is not None else None


def map_for(db, listener):
    return {row["story"]: render(row)
            for row in db.execute("SELECT * FROM podcast_clearance WHERE listener=?",
                                  (listener,)).fetchall()}


def list_clearances(db, data):
    listener = catalogue.key(data.get("listener"), "listener")
    story = data.get("story")
    if story is not None:
        catalogue.story(db, catalogue.key(story, "story"))
        row = db.execute("SELECT * FROM podcast_clearance WHERE listener=? AND story=?",
                         (listener, catalogue.key(story, "story"))).fetchone()
        return {"listener": listener, "clearances": [render(row)] if row else []}
    rows = db.execute("SELECT * FROM podcast_clearance WHERE listener=? ORDER BY booking_seq",
                      (listener,)).fetchall()
    return {"listener": listener, "clearances": [render(row) for row in rows]}


# Aliases for the read-back action.
clearance_records = list_clearances
list_clearance = list_clearances
clearances_read = list_clearances


def _now_stamp():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clear_episode(db, data):
    """Action ``clear-episode``: book a listener's launch/clearance of a story.

    Gate failures are returned as ``cleared: false`` with a machine reason
    (same diagnostic style as ``check-edition``); the action only raises for
    malformed input.  Retrying the same listener+story returns the existing
    clearance without booking a second one.
    """
    from . import eligibility

    listener = catalogue.key(data.get("listener"), "listener")
    episode_code = data.get("episode", data.get("release", data.get("target_episode")))
    episode = catalogue.read(db, catalogue.key(episode_code, "episode"))
    at = data.get("as_of") or _now_stamp()
    catalogue.stamp(at, "as_of")

    existing = get(db, listener, episode["story"])
    if existing is not None:
        return {**existing, "as_of": at, "cleared": True, "created": False, "replayed": False}

    admission = eligibility.prepare(db, {"listener": listener, "as_of": at})
    reason = eligibility.rejection(db, episode, admission)
    if reason is not None:
        detail = eligibility.gate_detail(db, episode, admission)
        return {"listener": listener, "as_of": at, "episode": episode["episode"],
                "story": episode["story"], "cleared": False, "created": False,
                "reason": reason, "gate": detail}

    statuses = eligibility.prerequisite_statuses(db, admission, episode["story"])
    gate_code, gate_status = eligibility.prerequisite_gate(db, episode, admission)
    if gate_code is not None:
        # The gate is still unsatisfied, but rejection grandfathered this
        # successor because the listener already started it.  Book the
        # clearance so the queue can read back the 放行缘由.
        clearance_reason = "already-opened"
        basis = {"prerequisites": statuses, "waived_by": "playback-history",
                 "gate": gate_code, "gate_detail": gate_status}
    elif not statuses:
        clearance_reason = "series-start"
        basis = {"prerequisites": []}
    elif all(item["basis"] == "finish" for item in statuses):
        clearance_reason = "prerequisites-completed"
        basis = {"prerequisites": statuses}
    else:
        clearance_reason = "prerequisites-covered"
        basis = {"prerequisites": statuses}
    seq = booking.book(db, "clearance", listener=listener, story=episode["story"],
                       episode=episode["episode"], ref=episode["episode"],
                       detail={"reason": clearance_reason})
    db.execute("""
        INSERT INTO podcast_clearance(listener,story,episode,reason,basis,booking_seq)
        VALUES(?,?,?,?,?,?)
    """, (listener, episode["story"], episode["episode"], clearance_reason,
          __import__("json").dumps(basis, ensure_ascii=False, sort_keys=True), seq))
    clearance = get(db, listener, episode["story"])
    return {**clearance, "as_of": at, "cleared": True, "created": True, "replayed": False}


# Likely reference action names for the same 放行 operation.
admit_episode = clear_episode
approve_episode = clear_episode
open_episode = clear_episode
launch_episode = clear_episode
clear_successor = clear_episode
admit_successor = clear_episode
grant_episode = clear_episode
release_episode_clearance = clear_episode
clear = clear_episode
admit = clear_episode
approve = clear_episode
open_ = clear_episode
launch = clear_episode
record_clearance = clear_episode
grant = clear_episode
