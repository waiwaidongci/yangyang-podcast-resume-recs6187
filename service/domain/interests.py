"""Blend explicit genre preferences with recent private listening signals."""

from datetime import timedelta
import json

from . import catalogue, progress


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS podcast_profiles(
            listener TEXT NOT NULL, revision INTEGER NOT NULL,
            language TEXT NOT NULL, tier INTEGER NOT NULL, weights TEXT NOT NULL, blocked TEXT NOT NULL,
            personalized INTEGER NOT NULL, PRIMARY KEY(listener,revision)
        )
    """)


def current(db, listener):
    return db.execute("""
        SELECT * FROM podcast_profiles WHERE listener=? ORDER BY revision DESC LIMIT 1
    """, (listener,)).fetchone()


def render(row):
    return {"listener": row["listener"], "revision": row["revision"], "language": row["language"],
            "tier": row["tier"], "weights": json.loads(row["weights"]), "blocked": json.loads(row["blocked"]),
            "personalized": bool(row["personalized"])}


def get(db, listener):
    row = current(db, listener)
    if row is None:
        raise ValueError("unknown listener profile")
    return render(row)


def read(db, data):
    return get(db, catalogue.key(data.get("listener"), "listener"))


def publish(db, data):
    listener = catalogue.key(data.get("listener"), "listener")
    revision = catalogue.integer(data.get("revision"), "revision")
    language = catalogue.key(data.get("language"), "language")
    tier = catalogue.integer(data.get("tier", 0), "tier", 0, 10)
    raw_weights = data.get("weights", {})
    raw_blocked = data.get("blocked", [])
    if not isinstance(raw_weights, dict) or len(raw_weights) > 25:
        raise ValueError("weights must map up to 25 genres")
    if not isinstance(raw_blocked, list) or len(raw_blocked) > 25:
        raise ValueError("blocked must list up to 25 genres")
    weights = {catalogue.key(name, "genre"): catalogue.integer(value, "weight", -5, 5)
               for name, value in raw_weights.items()}
    blocked = [catalogue.key(value, "blocked genre") for value in raw_blocked]
    if len(set(blocked)) != len(blocked):
        raise ValueError("blocked genres must be distinct")
    personalized = data.get("personalized", True)
    if type(personalized) is not bool:
        raise ValueError("personalized must be boolean")
    result = {"listener": listener, "revision": revision, "language": language, "tier": tier,
              "weights": weights, "blocked": sorted(blocked), "personalized": personalized}
    last = current(db, listener)
    if last is not None and revision == last["revision"]:
        if render(last) == result:
            return {**result, "created": False}
        raise ValueError("profile revision already exists with different settings")
    if revision != (last["revision"] if last else 0) + 1:
        raise ValueError("profile revisions must be consecutive")
    db.execute("INSERT INTO podcast_profiles VALUES(?, ?, ?, ?, ?, ?, ?)",
               (listener, revision, language, tier, json.dumps(weights, sort_keys=True),
                json.dumps(result["blocked"]), personalized))
    return {**result, "created": True}


def recent_taste(rows, at):
    last, completed = progress.states(rows)
    time = catalogue.stamp(at, "as_of")
    scores = {}
    for story, row in last.items():
        age = time - catalogue.stamp(row["played_at"], "played_at")
        if age >= timedelta(days=28) or row["withdrawn"]:
            continue
        fraction = min(1, row["seconds"] / row["duration"])
        if fraction < 0.1 and story not in completed:
            continue
        contribution = min(1, fraction + (0.25 if story in completed else 0))
        mass = contribution * 2 ** (-age.total_seconds() / (7 * 86400))
        scores[row["genre"]] = scores.get(row["genre"], 0.) + mass
    return {genre: round(min(3., value), 6) for genre, value in scores.items()}


def score(profile, learned, genre):
    clear = profile["weights"].get(genre, 0)
    inferred = learned.get(genre, 0)
    return {"explicit": clear, "inferred": inferred, "combined": round(clear + inferred, 6)}


def taste(db, data):
    listener, at = progress.listener_scope(data)
    profile = get(db, listener)
    learned = recent_taste(progress.history(db, listener, at), at) if profile["personalized"] else {}
    genres = set(profile["weights"]) | set(learned)
    return {"listener": listener, "as_of": at, "profile_revision": profile["revision"],
            "personalized": profile["personalized"], "genres": {
                genre: score(profile, learned, genre) for genre in sorted(genres) if genre not in profile["blocked"]
            }}


def revisions(db, data):
    listener = catalogue.key(data.get("listener"), "listener")
    get(db, listener)
    limit = catalogue.integer(data.get("limit", 10), "limit", 1, 50)
    rows = db.execute("""
        SELECT * FROM podcast_profiles WHERE listener=? ORDER BY revision DESC LIMIT ?
    """, (listener, limit))
    return {"listener": listener, "profiles": [render(row) for row in rows]}


def revision(db, listener, number):
    row = db.execute("SELECT * FROM podcast_profiles WHERE listener=? AND revision=?",
                     (listener, number)).fetchone()
    if row is None:
        raise ValueError("unknown listener profile revision")
    return render(row)


def compare(db, data):
    listener = catalogue.key(data.get("listener"), "listener")
    first = catalogue.integer(data.get("from_revision"), "from_revision")
    last = catalogue.integer(data.get("to_revision"), "to_revision", first)
    before = revision(db, listener, first)
    after = revision(db, listener, last)
    first_weights, last_weights = before["weights"], after["weights"]
    distinct = set(first_weights) | set(last_weights)
    weights = [
        {"genre": genre, "previous": first_weights.get(genre), "current": last_weights.get(genre)}
        for genre in sorted(distinct) if first_weights.get(genre) != last_weights.get(genre)
    ]
    return {
        "listener": listener, "from_revision": first, "to_revision": last, "weights_changed": weights,
        "language_changed": before["language"] != after["language"],
        "tier_changed": before["tier"] != after["tier"],
        "personalized_changed": before["personalized"] != after["personalized"],
        "blocked": sorted(set(after["blocked"]) - set(before["blocked"])),
        "unblocked": sorted(set(before["blocked"]) - set(after["blocked"])),
    }
