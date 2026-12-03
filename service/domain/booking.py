"""Monotonic booking ledger.

Every state-changing decision that participates in the
"version switch vs. launch" ordering rule books one row here inside the same
write transaction as its business change.  ``seq`` is the authoritative
accounting order (入账先后): SQLite hands out AUTOINCREMENT values while the
transaction holds the write reservation, so concurrent callers are linearized
by commit order.
"""

import json


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_booking(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            listener TEXT,
            story TEXT,
            episode TEXT,
            ref TEXT,
            detail TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_booking_kind ON podcast_booking(kind,seq)")


def book(db, kind, *, listener=None, story=None, episode=None, ref=None, detail=None):
    """Insert one booking row and return its monotonic sequence."""
    cursor = db.execute(
        """
        INSERT INTO podcast_booking(kind,listener,story,episode,ref,detail)
        VALUES(?,?,?,?,?,?)
        """,
        (kind, listener, story, episode, ref,
         json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)),
    )
    return int(cursor.lastrowid)


def render(row):
    import json as _json

    return {
        "sequence": row["seq"],
        "kind": row["kind"],
        "listener": row["listener"],
        "story": row["story"],
        "episode": row["episode"],
        "ref": row["ref"],
        "detail": _json.loads(row["detail"] or "{}"),
        "booked_at": row["created_at"],
    }


def timeline(db, data):
    from . import catalogue

    listener = data.get("listener")
    if listener is not None:
        listener = catalogue.key(listener, "listener")
    limit = catalogue.integer(data.get("limit", 50), "limit", 1, 200)
    kind = data.get("kind")
    if kind is not None and not isinstance(kind, str):
        raise ValueError("kind must be a string")
    sql = "SELECT * FROM podcast_booking"
    clauses = []
    params = []
    if listener is not None:
        clauses.append("listener=?")
        params.append(listener)
    if kind is not None:
        clauses.append("kind=?")
        params.append(kind)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY seq DESC LIMIT ?"
    params.append(limit)
    rows = db.execute(sql, params).fetchall()
    return {"bookings": [render(row) for row in rows]}
