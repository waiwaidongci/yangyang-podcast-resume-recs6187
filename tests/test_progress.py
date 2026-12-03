from service.domain import catalogue, progress

from tests.test_catalogue import ASK, ALT, FOLLOW, PLAY, RELEASE, Store


class ProgressTest(Store):
    def test_retries_are_identical_and_cannot_change_position(self):
        self.assertTrue(self.play()["recorded"])
        self.assertFalse(self.play()["recorded"])
        with self.assertRaisesRegex(ValueError, "different"):
            self.play(seconds=720)

    def test_completion_and_restart_require_exact_playback_positions(self):
        for action, seconds in (("restart", 1), ("finish", 1199), ("seek", 1201), ("listen", False)):
            with self.subTest(action=action, seconds=seconds), self.assertRaises(ValueError):
                self.play(action=action, seconds=seconds)
        self.play(event="finish", action="finish", seconds=1200)
        self.play(event="restart", action="restart", seconds=0, played_at="2026-12-02T09:30:00Z")
        state = progress.status(self.db, ASK)["stories"][0]
        self.assertEqual((state["current_action"], state["ever_finished"]), ("restart", True))

    def test_order_and_as_of_selection_ignore_later_events(self):
        self.play(event="later", seconds=500, played_at="2026-12-02T10:00:00Z")
        self.play(event="before", seconds=300, played_at="2026-12-02T08:00:00Z")
        self.play(event="future", seconds=700, played_at="2026-12-02T12:00:00Z")
        state = progress.status(self.db, ASK)["stories"][0]
        self.assertEqual(state["seconds"], 500)
        timeline = progress.timeline(self.db, {**ASK, "limit": 2})
        self.assertEqual([row["event"] for row in timeline["events"]], ["later", "before"])

    def test_progress_maps_by_ratio_when_source_is_withdrawn(self):
        self.play()
        catalogue.withdraw(self.db, RELEASE)
        result = progress.compare_releases(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertEqual((result["source"], result["target"], result["seconds"], result["mapped"]),
                         (RELEASE["episode"], ALT["episode"], 270, True))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            progress.compare_releases(self.db, {**ASK, "episode": RELEASE["episode"]})

    def test_withdrawn_and_future_releases_reject_new_play_events(self):
        self.play()
        catalogue.withdraw(self.db, RELEASE)
        self.assertFalse(self.play()["recorded"])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.play(event="new")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.play(event="old", episode=ALT["episode"], played_at="2026-11-26T13:00:00Z")

    def test_independent_listener_and_series_counters(self):
        self.play()
        self.play(event="follow", episode=FOLLOW["episode"], action="finish", seconds=1200)
        self.play(event="outsider", listener="sam")
        summary = progress.participation(self.db, ASK)
        self.assertEqual((summary["distinct_stories"], summary["finished_stories"], summary["partial_stories"]),
                         (2, 1, 1))
        recent = progress.recent_series(self.db, ASK)["series"][0]
        self.assertEqual((recent["stories"], recent["completed"], recent["events"]), (2, 1, 2))
