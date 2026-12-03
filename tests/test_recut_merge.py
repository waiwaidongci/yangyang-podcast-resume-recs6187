"""Tests for the re-cut segment merge, offline backfill and clearance rules."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from service.application import Application
from service.domain import booking, clearance, queue, segments, workflow

from tests.test_catalogue import (ALT, ASK, FOLLOW, ONE, PROFILE, RELEASE, Store)

TWO_SEGMENTS = [
    {"source_start": 0, "source_end": 600, "target_start": 0, "target_end": 450},
    {"source_start": 600, "source_end": 1200, "target_start": 450, "target_end": 900},
]
HOLEY_INTERVALS = [
    {"id": "iv-a", "episode": RELEASE["episode"], "start_seconds": 0, "end_seconds": 400,
     "played_at": "2026-12-02T08:00:00Z"},
    {"id": "iv-b", "episode": RELEASE["episode"], "start_seconds": 500, "end_seconds": 1200,
     "played_at": "2026-12-02T09:00:00Z"},
]
WITHDRAWN_AT = "2026-12-02T10:30:00Z"


def action(name, db, data):
    return workflow.ACTIONS[name](db, data)


class SegmentMergeTest(Store):
    def mark_and_hole(self):
        action("mark-segments", self.db, {
            "map_id": "map-lights-1", "source_episode": RELEASE["episode"],
            "target_episode": ALT["episode"], "segments": TWO_SEGMENTS})
        for item in HOLEY_INTERVALS:
            action("record-listening", self.db, {"listener": "lee", **item})
        # A drag/seek lands inside the skipped source range [400,500).
        self.play(event="drag-skip", action="seek", seconds=450,
                  played_at="2026-12-02T09:30:00Z")
        action("withdraw-episode", self.db, {"episode": RELEASE["episode"], "at": WITHDRAWN_AT})

    def test_geometry_merges_ranges_and_finds_first_unheard(self):
        mapped = segments.map_range(0, 1200, TWO_SEGMENTS)
        self.assertEqual(mapped, [(0, 900)])
        mapped_hole = segments.map_range(400, 500, TWO_SEGMENTS)
        self.assertEqual(mapped_hole, [(300, 375)])
        report = segments.coverage_report([(0, 400), (500, 1200)], 1200)
        self.assertEqual(report["resume_seconds"], 400)
        self.assertEqual(report["gaps"], [{"start": 400, "end": 500}])
        self.assertEqual(segments.merge_ranges([(500, 600), (0, 400), (400, 500)]),
                         [(0, 600)])

    def test_resume_is_first_unheard_on_new_timeline_and_drag_does_not_count(self):
        self.mark_and_hole()
        coverage = segments.coverage_action(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertEqual(coverage["mode"], "segment-interval-merge")
        self.assertEqual(coverage["resume_seconds"], 300)
        self.assertFalse(coverage["complete"])
        self.assertEqual(coverage["gaps"], [{"start": 300, "end": 375}])
        self.assertEqual(coverage["covered_ranges"],
                         [{"start": 0, "end": 300}, {"start": 375, "end": 900}])

        mapped = action("map-playback", self.db, {**ASK, "episode": ALT["episode"]})
        self.assertEqual((mapped["source"], mapped["target"], mapped["seconds"],
                          mapped["basis"], mapped["mapped"]),
                         (RELEASE["episode"], ALT["episode"], 300,
                          "segment-interval-merge", True))
        # The seek at 450 would ratio-map to 338; the real gap starts at 300.
        self.assertNotEqual(mapped["seconds"], round(450 * 900 / 1200))

        result = queue.recommend(self.db, ASK)
        item = next(row for row in result["episodes"] if row["story"] == "lights-1")
        self.assertEqual(item["episode"], ALT["episode"])
        self.assertEqual(item["resume_seconds"], 300)
        self.assertEqual(item["resume_basis"], "segment-interval-merge")
        self.assertEqual(item["reason"], "continue-alternate")
        self.assertEqual(item["source_episode"], RELEASE["episode"])
        self.assertEqual(item["coverage"]["gaps"], [{"start": 300, "end": 375}])
        self.assertEqual(item["clearance_reason"], "already-opened")
        self.assertEqual(result["suppressed_counts"]["prerequisite-gaps"], 1)

        groups = queue.partition(self.db, ASK)
        self.assertEqual(groups["continuations"], [ALT["episode"]])
        self.assertEqual(groups["discovery"], ["voices"])
        self.assertEqual(groups["clearances"][0]["resume_seconds"], 300)

    def test_uniform_full_segment_matches_ratio_but_interval_holes_wins(self):
        action("mark-segments", self.db, {
            "source_episode": RELEASE["episode"], "target_episode": ALT["episode"],
            "segments": [{"source_start": 0, "source_end": 1200,
                          "target_start": 0, "target_end": 900}]})
        action("record-listening", self.db, {"listener": "lee", "id": "one",
                                             "episode": RELEASE["episode"],
                                             "start_seconds": 0, "end_seconds": 360,
                                             "played_at": "2026-12-02T08:00:00Z"})
        coverage = segments.coverage_action(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertEqual(coverage["resume_seconds"], 270)
        self.assertTrue(coverage["gaps"])

    def test_full_interval_coverage_satisfies_prerequisite_readback(self):
        # No finish event: complete real interval coverage is still 补齐.
        action("record-listening", self.db, {"listener": "lee", "id": "full",
                                             "episode": RELEASE["episode"],
                                             "start": 0, "end": 1200,
                                             "played_at": "2026-12-02T08:00:00Z"})
        report = workflow.ACTIONS["story-prerequisites"](self.db, {**ASK, **FOLLOW})
        node = report["prerequisites"][0]
        self.assertEqual(node["story"], ONE["story"])
        self.assertTrue(node["completed"])
        self.assertEqual(node["basis"], "coverage")
        self.assertTrue(report["eligible_by_completion"])
        cleared = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(cleared["cleared"])
        self.assertEqual(cleared["reason"], "prerequisites-covered")

    def test_coverage_fallback_uses_ratio_for_point_events(self):
        self.play()
        report = segments.coverage_action(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertFalse(report["has_intervals"])
        self.assertEqual(report["mode"], "ratio-point")
        self.assertEqual(report["resume_seconds"], 270)

    def test_accepts_alternative_payload_key_shapes(self):
        data = {"source_episode": RELEASE["episode"], "target_episode": ALT["episode"],
                "segments": [{"old": [0, 1200], "new": [0, 900]}]}
        created = action("mark-segments", self.db, data)
        self.assertTrue(created["created"])
        row = action("record-listening", self.db, {"listener": "lee", "id": "keys",
                                                    "episode": ALT["episode"],
                                                    "from_seconds": 0, "to_seconds": 450,
                                                    "played_at": "2026-12-02T08:00:00Z"})
        self.assertTrue(row["recorded"])
        coverage = segments.coverage_action(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertEqual(coverage["resume_seconds"], 450)


class BackfillTest(Store):
    def test_offline_backfill_before_withdrawal_is_idempotent(self):
        action("withdraw-episode", self.db,
               {"episode": RELEASE["episode"], "at": WITHDRAWN_AT})
        payload = {"listener": "lee", "batch_id": "batch-1", "intervals": HOLEY_INTERVALS}
        first = action("backfill-listening", self.db, payload)
        self.assertEqual((first["submitted"], first["recorded"], first["replayed"]), (2, 2, 0))
        second = action("backfill-listening", self.db, payload)
        self.assertEqual((second["recorded"], second["replayed"]), (0, 2))
        rows = progress_intervals(self.db)
        self.assertEqual(len(rows), 2)
        # Same content without client ids gets a deterministic identity too.
        bare = {"listener": "lee", "episode": RELEASE["episode"],
                "start_seconds": 0, "end_seconds": 100, "played_at": "2026-12-01T08:00:00Z"}
        self.assertTrue(action("backfill-listening", self.db, bare)["recorded"])
        self.assertFalse(action("backfill-listening", self.db, bare)["recorded"])

    def test_retry_with_changed_range_is_conflict_and_late_backfill_rejected(self):
        action("withdraw-episode", self.db,
               {"episode": RELEASE["episode"], "at": WITHDRAWN_AT})
        action("backfill-listening", self.db, {"listener": "lee", "intervals": [
            {"id": "bf-1", "episode": RELEASE["episode"], "start_seconds": 0, "end_seconds": 400,
             "played_at": "2026-12-02T08:00:00Z"}]})
        with self.assertRaisesRegex(ValueError, "different listening range"):
            action("backfill-listening", self.db, {"listener": "lee", "intervals": [
                {"id": "bf-1", "episode": RELEASE["episode"], "start_seconds": 0, "end_seconds": 401,
                 "played_at": "2026-12-02T08:00:00Z"}]})
        with self.assertRaisesRegex(ValueError, "before the edition was withdrawn"):
            action("backfill-listening", self.db, {"listener": "lee", "intervals": [
                {"id": "bf-late", "episode": RELEASE["episode"], "start_seconds": 0, "end_seconds": 10,
                 "played_at": "2026-12-02T13:00:00Z"}]})
        with self.assertRaisesRegex(ValueError, "predates publication"):
            action("backfill-listening", self.db, {"listener": "lee", "intervals": [
                {"id": "bf-early", "episode": RELEASE["episode"], "start_seconds": 0, "end_seconds": 10,
                 "played_at": "2026-11-20T08:00:00Z"}]})
        # Backfill only carries real ranges; a seek-style point payload is refused.
        with self.assertRaises(ValueError):
            action("backfill-listening", self.db, {"listener": "lee", "event": "seek-x",
                                                   "episode": RELEASE["episode"], "seconds": 450,
                                                   "action": "seek",
                                                   "played_at": "2026-12-02T09:00:00Z"})

    def test_concurrent_retries_apply_each_interval_once(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "bf.sqlite3", workflow.configure,
                          workflow.ACTIONS)
        app.dispatch("create-story", {"story": "lights-1", "series": "night-lights"})
        app.dispatch("publish-episode", {**RELEASE, "episode": "old"})
        app.dispatch("publish-profile", PROFILE)
        payload = {"listener": "lee", "intervals": [
            {"id": "c-1", "episode": "old", "start_seconds": 0, "end_seconds": 100,
             "played_at": ASK["as_of"]}]}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: app.dispatch("backfill-listening", payload, "bf-retry-key"), range(12)))
        self.assertEqual(sum(not replayed for _, replayed in results), 1)
        with app.storage.connection() as db:
            count = db.execute("SELECT count(*) FROM podcast_listen_interval").fetchone()[0]
        self.assertEqual(count, 1)


def progress_intervals(db):
    return workflow.ACTIONS["listening-intervals"](db, {**ASK, "limit": 1000})["intervals"]


class ClearanceOrderingTest(Store):
    def replace_with_holey_merge(self):
        replaced = action("replace-edition", self.db, {
            "map_id": "map-lights-1", "source_episode": RELEASE["episode"],
            "target_episode": ALT["episode"], "segments": TWO_SEGMENTS,
            "withdraw_source": True, "withdrawn_at": WITHDRAWN_AT})
        self.assertTrue(replaced["replaced"])
        self.assertGreaterEqual(replaced["booking_sequence"], 1)
        action("backfill-listening", self.db, {"listener": "lee", "intervals": HOLEY_INTERVALS})
        return replaced

    def test_new_successor_waits_for_gaps_and_unlocks_after_backfill(self):
        self.replace_with_holey_merge()
        blocked = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertFalse(blocked["cleared"])
        self.assertEqual(blocked["reason"], "prerequisite-gaps")
        self.assertEqual(blocked["gate"]["story"], "lights-1")
        self.assertEqual(blocked["gate"]["gaps"], [{"start": 300, "end": 375}])
        self.assertEqual(clearance.list_clearances(self.db, {"listener": "lee"})["clearances"], [])

        result = queue.recommend(self.db, ASK)
        self.assertNotIn(FOLLOW["episode"], [row["episode"] for row in result["episodes"]])
        self.assertEqual(result["suppressed_counts"]["prerequisite-gaps"], 1)

        # The missing homologous fragment is actually listened to offline.
        action("backfill-listening", self.db, {"listener": "lee", "intervals": [
            {"id": "iv-c", "episode": RELEASE["episode"], "start_seconds": 400, "end_seconds": 500,
             "played_at": "2026-12-02T09:30:00Z"}]})
        coverage = segments.coverage_action(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertTrue(coverage["complete"])
        self.assertEqual(coverage["resume_seconds"], 900)

        cleared = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(cleared["cleared"])
        self.assertTrue(cleared["created"])
        self.assertEqual(cleared["reason"], "prerequisites-covered")
        # Retry is idempotent and reads back the same clearance reason.
        replay = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertFalse(replay["created"])
        self.assertEqual(replay["booking_sequence"], cleared["booking_sequence"])

        readback = queue.resume_readback(self.db, ASK)
        follow = next(row for row in readback["continuations"]
                      if row["episode"] == FOLLOW["episode"])
        self.assertEqual(follow["resume_seconds"], 0)
        self.assertEqual(follow["clearance_reason"], "prerequisites-covered")
        self.assertEqual(follow["clearance"]["booking_sequence"], cleared["booking_sequence"])
        records = clearance.clearance_records(self.db, {"listener": "lee", "story": "lights-2"})
        self.assertEqual(records["clearances"][0]["reason"], "prerequisites-covered")

    def test_clearance_booked_before_replacement_is_grandfathered(self):
        # 开播/放行 first: the predecessor is finished under the old model.
        self.play(event="finish-one", action="finish", seconds=1200,
                  played_at="2026-12-02T08:00:00Z")
        cleared = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(cleared["cleared"])
        self.assertEqual(cleared["reason"], "prerequisites-completed")
        clear_seq = cleared["booking_sequence"]

        # 换版 lands afterwards and the detailed merge reveals drag gaps.
        replaced = self.replace_with_holey_merge()
        replace_seq = replaced["booking_sequence"]
        self.assertLess(clear_seq, replace_seq)

        diagnostic = workflow.ACTIONS["check-edition"](
            self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(diagnostic["eligible"])
        self.assertEqual(diagnostic["clearance_reason"], "prerequisites-completed")

        result = queue.recommend(self.db, ASK)
        follow = next(row for row in result["episodes"] if row["story"] == "lights-2")
        self.assertEqual(follow["episode"], FOLLOW["episode"])
        self.assertEqual(follow["clearance_reason"], "prerequisites-completed")
        self.assertEqual(follow["clearance"]["booking_sequence"], clear_seq)
        self.assertNotIn("prerequisite-gaps", result["suppressed_counts"])

        orders = booking.timeline(self.db, {"limit": 20})["bookings"]
        kinds = [(row["kind"], row["sequence"]) for row in orders]
        self.assertIn(("clearance", clear_seq), kinds)
        self.assertIn(("edition-replaced", replace_seq), kinds)
        self.assertTrue(any(k == "edition-replaced" for k, _ in kinds))

    def test_already_started_successor_keeps_resuming_when_gaps_appear(self):
        # The listener already opened lights-2 and has a point event on it.
        self.play(event="follow-start", episode=FOLLOW["episode"], seconds=120,
                  played_at="2026-12-02T08:30:00Z")
        self.replace_with_holey_merge()
        diagnostic = workflow.ACTIONS["check-edition"](
            self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(diagnostic["eligible"])
        result = queue.recommend(self.db, ASK)
        follow = next(row for row in result["episodes"] if row["story"] == "lights-2")
        self.assertEqual(follow["reason"], "continue")
        self.assertEqual(follow["resume_seconds"], 120)
        self.assertEqual(follow["clearance_reason"], "already-opened")
        # Explicit clearance booking records the grandfather reason too.
        cleared = action("clear-episode", self.db, {**ASK, "episode": FOLLOW["episode"]})
        self.assertTrue(cleared["cleared"])
        self.assertEqual(cleared["reason"], "already-opened")

    def test_concurrent_switch_and_launch_linearize_without_lost_update(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "race.sqlite3", workflow.configure,
                          workflow.ACTIONS)
        app.dispatch("create-story", {"story": "lights-1", "series": "night-lights"})
        app.dispatch("create-story", {"story": "lights-2", "series": "night-lights",
                                      "predecessor": "lights-1"})
        app.dispatch("publish-episode", RELEASE)
        app.dispatch("publish-episode", ALT)
        app.dispatch("publish-episode", FOLLOW)
        app.dispatch("publish-profile", PROFILE)
        app.dispatch("record-playback", {
            "event": "finish-one", "listener": "lee", "episode": RELEASE["episode"],
            "seconds": 1200, "action": "finish", "played_at": "2026-12-02T08:00:00Z"})
        segments_payload = {
            "source_episode": RELEASE["episode"], "target_episode": ALT["episode"],
            "segments": TWO_SEGMENTS, "withdraw_source": True, "withdrawn_at": WITHDRAWN_AT}

        def switch(_):
            return app.dispatch("replace-edition", segments_payload)

        def launch(_):
            return app.dispatch("clear-episode", {**ASK, "episode": FOLLOW["episode"]})

        with ThreadPoolExecutor(max_workers=2) as pool:
            switch_result = pool.submit(switch, 0)
            launch_result = pool.submit(launch, 0)
            switched = switch_result.result()
            launched = launch_result.result()
        self.assertTrue(switched[0]["replaced"])
        self.assertTrue(launched[0]["cleared"])
        queued = app.dispatch("resume-queue", ASK)[0]
        follow = next(row for row in queued["episodes"] if row["story"] == "lights-2")
        self.assertIsNotNone(follow["clearance_reason"])
        records = app.dispatch("clearance-records", {"listener": "lee"})[0]["clearances"]
        self.assertEqual(len(records), 1)
        bookings = app.dispatch("booking-timeline", {"limit": 20})[0]["bookings"]
        kinds = {row["kind"] for row in bookings}
        self.assertIn("clearance", kinds)
        self.assertIn("edition-replaced", kinds)
        seqs = [row["sequence"] for row in bookings]
        self.assertEqual(seqs, sorted(seqs, reverse=True))


class ActionSurfaceTest(unittest.TestCase):
    def test_recut_fixture_plays_through_dispatcher(self):
        from service.scenario import load_steps, play

        fixture = Path(__file__).resolve().parent.parent / "fixtures" / "recut-segments.json"
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "fixture.sqlite3",
                          workflow.configure, workflow.ACTIONS)
        steps = load_steps(fixture)
        result = play(app, steps)
        self.assertEqual(result["passed"], 21)
        self.assertTrue(all(step.action in workflow.ACTIONS for step in steps))

    def test_all_alias_actions_are_registered(self):
        for name in ("mark-segments", "align-segments", "publish-segment-map",
                     "replace-edition", "switch-edition", "backfill-listening",
                     "upload-listening", "record-listening", "clear-episode",
                     "admit-episode", "open-episode", "clearance-records",
                     "segment-coverage", "resume-readback", "booking-timeline"):
            self.assertIn(name, workflow.ACTIONS)

    def test_segment_map_round_trip_and_validation(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        workflow.configure(db)
        workflow.ACTIONS["create-story"](db, {"story": "s", "series": "c"})
        workflow.ACTIONS["publish-episode"](db, {**RELEASE, "episode": "o", "story": "s"})
        workflow.ACTIONS["publish-episode"](db, {**ALT, "episode": "n", "story": "s"})
        data = {"source_episode": "o", "target_episode": "n", "segments": [
            {"source_start": 0, "source_end": 1200, "target_start": 0, "target_end": 900}]}
        created = workflow.ACTIONS["mark-segments"](db, data)
        self.assertTrue(created["created"])
        again = workflow.ACTIONS["mark-segments"](db, data)
        self.assertFalse(again["created"])
        report = workflow.ACTIONS["segment-map"](db, {"source_episode": "o", "target_episode": "n"})
        self.assertEqual(report["segments"][0]["target_end"], 900)
        bad = {**data, "segments": [
            {"source_start": 0, "source_end": 1200, "target_start": 0, "target_end": 901}]}
        with self.assertRaises(ValueError):
            workflow.ACTIONS["mark-segments"](db, {**bad, "map_id": "other"})
        db.close()


if __name__ == "__main__":
    unittest.main()
