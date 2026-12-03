import sqlite3
import unittest

from service.domain import catalogue, workflow


ONE = {"story": "lights-1", "series": "night-lights"}
TWO = {"story": "lights-2", "series": "night-lights", "predecessor": ONE["story"]}
THREE = {"story": "lights-3", "series": "night-lights", "predecessor": TWO["story"]}
OTHER = {"story": "street-voices", "series": "field-notes"}
RELEASE = {"episode": "lights-1-original", "story": ONE["story"], "title": "街灯 第一集", "genre": "history",
           "duration": 1200, "language": "zh", "published_at": "2026-11-25T14:00:00Z"}
ALT = {**RELEASE, "episode": "lights-1-recut", "duration": 900, "published_at": "2026-11-26T14:00:00Z"}
FOLLOW = {**RELEASE, "episode": "lights-2-original", "story": TWO["story"], "title": "街灯 第二集"}
THIRD = {**FOLLOW, "episode": "lights-3-original", "story": THREE["story"], "title": "街灯 第三集"}
DISCOVERY = {**RELEASE, "episode": "voices", "story": OTHER["story"], "title": "街声采访", "genre": "music"}
PROFILE = {"listener": "lee", "revision": 1, "language": "zh", "weights": {"history": 2, "music": 1}}
ASK = {"listener": "lee", "as_of": "2026-12-02T11:00:00Z"}
PLAY = {"event": "start", "listener": "lee", "episode": RELEASE["episode"], "seconds": 360,
        "action": "listen", "played_at": "2026-12-02T09:00:00Z"}


class Store(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.db.close)
        workflow.configure(self.db)
        for item in (ONE, TWO, THREE, OTHER):
            catalogue.add_story(self.db, item)
        for item in (RELEASE, ALT, FOLLOW, THIRD, DISCOVERY):
            catalogue.add_release(self.db, item)
        workflow.ACTIONS["publish-profile"](self.db, PROFILE)

    def play(self, **extra):
        return workflow.ACTIONS["record-playback"](self.db, {**PLAY, **extra})


class CatalogueTest(Store):
    def test_story_predecessor_is_immutable_and_series_matched(self):
        self.assertFalse(catalogue.add_story(self.db, TWO)["created"])
        cases = [({**TWO, "predecessor": None}, "immutable"),
                 ({"story": "outside", "series": OTHER["series"], "predecessor": ONE["story"]}, "another series"),
                 ({"story": "missing", "series": ONE["series"], "predecessor": "missing"}, "unknown")]
        for data, reason in cases:
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, reason):
                catalogue.add_story(self.db, data)

    def test_new_edition_has_independent_availability(self):
        catalogue.withdraw(self.db, RELEASE)
        self.assertTrue(catalogue.show(self.db, RELEASE)["withdrawn"])
        self.assertFalse(catalogue.show(self.db, ALT)["withdrawn"])
        self.assertEqual(catalogue.series_catalogue(self.db, ONE)["stories"][0]["active"], 1)

    def test_immutable_edition_retry_keeps_withdrawn_state(self):
        self.assertTrue(catalogue.withdraw(self.db, RELEASE)["changed"])
        self.assertFalse(catalogue.withdraw(self.db, RELEASE)["changed"])
        replay = catalogue.add_release(self.db, RELEASE)
        self.assertTrue(replay["withdrawn"])
        self.assertFalse(replay["created"])
        with self.assertRaisesRegex(ValueError, "immutable"):
            catalogue.add_release(self.db, {**RELEASE, "duration": 1500})

    def test_playable_filters_language_tier_and_time(self):
        cases = [
            {**RELEASE, "episode": "english", "language": "en"},
            {**RELEASE, "episode": "member", "tier": 2},
            {**RELEASE, "episode": "future", "published_at": "2026-12-03T00:00:00Z"},
        ]
        for case in cases:
            catalogue.add_release(self.db, case)
        rows = catalogue.playable(self.db, "zh", ASK["as_of"], 0)
        self.assertFalse({row["episode"] for row in rows} & {"english", "member", "future"})

    def test_language_coverage_excludes_withdrawn_tier(self):
        catalogue.add_release(self.db, {**ALT, "episode": "english", "language": "en", "tier": 3})
        catalogue.withdraw(self.db, RELEASE)
        result = catalogue.release_coverage(self.db, ONE)["languages"]
        self.assertEqual(result["zh"], {"active": 1, "withdrawn": 1, "lowest_active_tier": 0})
        self.assertEqual(result["en"]["lowest_active_tier"], 3)

    def test_type_boundaries_and_unpublished_time(self):
        for extra in ({"duration": 20}, {"tier": True}, {"title": " "}, {"language": "bad LANG"},
                      {"published_at": "2026-11-5T14:00:00Z"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                catalogue.add_release(self.db, {**ALT, "episode": "invalid", **extra})
