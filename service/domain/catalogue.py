"""Manage episodes, alternative releases, and explicit story prerequisites."""

from datetime import datetime, timezone
from re import fullmatch

from . import booking


def key(value, field):
    if not isinstance(value, str) or not fullmatch("[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError(f"{field} must be a lowercase identifier")
    return value


def integer(value, field, low=1, high=100000):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer between {low} and {high}")
    return value


def stamp(value, field):
    if not isinstance(value, str) or not fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ValueError(f"{field} must be a UTC timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_story(
            story TEXT PRIMARY KEY, series TEXT NOT NULL, predecessor TEXT REFERENCES podcast_story
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_release(
            episode TEXT PRIMARY KEY, story TEXT NOT NULL REFERENCES podcast_story, title TEXT NOT NULL,
            genre TEXT NOT NULL, duration INTEGER NOT NULL, language TEXT NOT NULL, tier INTEGER NOT NULL,
            published_at TEXT NOT NULL, withdrawn INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS podcast_story_releases ON podcast_release(story,language,withdrawn)")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(podcast_release)")}
    if "withdrawn_at" not in columns:
        db.execute("ALTER TABLE podcast_release ADD COLUMN withdrawn_at TEXT")


def utc_now_stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def story(db, item):
    row = db.execute("SELECT * FROM podcast_story WHERE story=?", (item,)).fetchone()
    if row is None:
        raise ValueError("unknown story")
    return row


def add_story(db, data):
    code = key(data.get("story"), "story")
    series = key(data.get("series"), "series")
    predecessor = data.get("predecessor")
    if predecessor is not None:
        previous = story(db, key(predecessor, "predecessor"))
        if previous["series"] != series:
            raise ValueError("predecessor belongs to another series")
    prior = db.execute("SELECT * FROM podcast_story WHERE story=?", (code,)).fetchone()
    result = {"story": code, "series": series, "predecessor": predecessor}
    if prior:
        if dict(prior) == result:
            return {**result, "created": False}
        raise ValueError("immutable story already exists")
    db.execute("INSERT INTO podcast_story VALUES(?, ?, ?)", (code, series, predecessor))
    return {**result, "created": True}


def read(db, episode):
    row = db.execute("""
        SELECT r.*,s.series,s.predecessor FROM podcast_release r
        JOIN podcast_story s ON s.story=r.story WHERE r.episode=?
    """, (episode,)).fetchone()
    if row is None:
        raise ValueError("unknown release")
    return row


def show(db, data):
    result = dict(read(db, key(data.get("episode"), "episode")))
    result["withdrawn"] = bool(result["withdrawn"])
    return result


def add_release(db, data):
    episode = key(data.get("episode"), "episode")
    owner = story(db, key(data.get("story"), "story"))
    title = data.get("title")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise ValueError("title must contain 1–120 characters")
    stamp(data.get("published_at"), "published_at")
    item = {
        "episode": episode, "story": owner["story"], "title": title.strip(),
        "genre": key(data.get("genre"), "genre"), "duration": integer(data.get("duration"), "duration", 60, 86400),
        "language": key(data.get("language"), "language"), "tier": integer(data.get("tier", 0), "tier", 0, 10),
        "published_at": data["published_at"],
    }
    prior = db.execute("SELECT * FROM podcast_release WHERE episode=?", (episode,)).fetchone()
    if prior:
        if any(prior[key] != value for key, value in item.items()):
            raise ValueError("immutable episode release already exists")
        return {**show(db, data), "created": False}
    db.execute("""
        INSERT INTO podcast_release(episode,story,title,genre,duration,language,tier,published_at)
        VALUES(:episode,:story,:title,:genre,:duration,:language,:tier,:published_at)
    """, item)
    return {**show(db, data), "created": True}


def withdraw(db, data):
    row = show(db, data)
    changed = not row["withdrawn"]
    withdrawn_at = row["withdrawn_at"] if "withdrawn_at" in row.keys() else None
    if changed:
        requested = data.get("withdrawn_at", data.get("at"))
        if requested is not None:
            stamp(requested, "withdrawn_at")
            withdrawn_at = requested
        elif not withdrawn_at:
            withdrawn_at = utc_now_stamp()
        db.execute("UPDATE podcast_release SET withdrawn=1, withdrawn_at=? WHERE episode=?",
                   (withdrawn_at, row["episode"]))
        booking.book(db, "withdraw", story=row["story"], episode=row["episode"],
                     ref=row["episode"], detail={"withdrawn_at": withdrawn_at})
    return {"episode": row["episode"], "withdrawn": True, "changed": changed,
            "withdrawn_at": withdrawn_at}


def playable(db, language, as_of, tier):
    return db.execute("""
        SELECT r.*,s.series,s.predecessor FROM podcast_release r JOIN podcast_story s ON s.story=r.story
        WHERE r.language=? AND r.published_at<=? AND r.tier<=? AND r.withdrawn=0
        ORDER BY r.published_at DESC,r.episode
    """, (language, as_of, tier)).fetchall()


def editions(db, data):
    code = key(data.get("story"), "story")
    asset = story(db, code)
    rows = db.execute("""
        SELECT episode,language,duration,tier,published_at,withdrawn FROM podcast_release
        WHERE story=? ORDER BY published_at DESC,episode
    """, (code,)).fetchall()
    return {"story": code, "series": asset["series"], "predecessor": asset["predecessor"],
            "releases": [{**dict(row), "withdrawn": bool(row["withdrawn"])} for row in rows]}


def series_catalogue(db, data):
    code = key(data.get("series"), "series")
    rows = db.execute("""
        SELECT s.story,s.predecessor,count(r.episode) AS total,
               count(CASE WHEN r.withdrawn=0 THEN 1 END) AS active
        FROM podcast_story s LEFT JOIN podcast_release r ON r.story=s.story
        WHERE s.series=? GROUP BY s.story ORDER BY s.story
    """, (code,)).fetchall()
    return {"series": code, "stories": [dict(row) for row in rows]}


def release_coverage(db, data):
    code = key(data.get("story"), "story")
    report = editions(db, {"story": code})
    counts = {}
    for release in report["releases"]:
        language = release["language"]
        slot = counts.setdefault(language, {"active": 0, "withdrawn": 0, "lowest_active_tier": None})
        if release["withdrawn"]:
            slot["withdrawn"] += 1
            continue
        slot["active"] += 1
        current = slot["lowest_active_tier"]
        slot["lowest_active_tier"] = release["tier"] if current is None else min(current, release["tier"])
    return {"story": code, "languages": counts}
