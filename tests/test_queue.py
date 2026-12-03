from service.domain import catalogue, interests, queue

from tests.test_catalogue import ALT, ASK, DISCOVERY, FOLLOW, PROFILE, RELEASE, Store


class QueueTest(Store):
    def test_resume_has_priority_and_never_emits_alt_or_spoiler(self):
        self.play()
        state = queue.recommend(self.db, ASK)
        self.assertEqual([row["episode"] for row in state["episodes"]], [RELEASE["episode"], DISCOVERY["episode"]])
        self.assertEqual(state["episodes"][0]["resume_seconds"], 360)
        self.assertEqual(state["episodes"][0]["reason"], "continue")
        self.assertEqual(state["suppressed_counts"]["prerequisite-unfinished"], 2)

    def test_withdrawal_recomputes_choice_without_losing_position(self):
        self.play()
        catalogue.withdraw(self.db, RELEASE)
        item = queue.recommend(self.db, ASK)["episodes"][0]
        self.assertEqual((item["episode"], item["source_episode"], item["resume_seconds"], item["reason"]),
                         (ALT["episode"], RELEASE["episode"], 270, "continue-alternate"))
        self.assertFalse(queue.explain(self.db, {**ASK, **RELEASE})["eligible"])
        self.assertEqual(queue.explain(self.db, {**ASK, **RELEASE})["reason"], "withdrawn")

    def test_completion_enters_next_episode_and_queue_comparison(self):
        self.play()
        self.play(event="finish", action="finish", seconds=1200, played_at="2026-12-02T10:00:00Z")
        changes = queue.compare(self.db, {**ASK, "before": "2026-12-02T09:30:00Z", "after": ASK["as_of"]})
        self.assertEqual(changes["introduced"], [FOLLOW["episode"]])
        self.assertEqual(changes["removed"], [RELEASE["episode"]])
        upcoming = queue.recommend(self.db, ASK)["episodes"][0]
        self.assertEqual((upcoming["episode"], upcoming["reason"]), (FOLLOW["episode"], "next-episode"))

    def test_budget_filters_by_remaining_time_and_tracks_consumption(self):
        self.play()
        result = queue.listening_plan(self.db, {**ASK, "budget_seconds": 1000})
        self.assertEqual(result["unallocated_seconds"], 160)
        self.assertEqual(result["items"], [{"episode": RELEASE["episode"], "from_second": 360,
                                           "remaining_seconds": 840, "finishes_at_second": 840}])
        self.assertEqual(result["over_budget"], [DISCOVERY["episode"]])

    def test_caps_and_profile_changes_take_effect(self):
        self.play()
        initial = queue.partition(self.db, {**ASK, "max_discovery": 0})
        self.assertEqual(initial["continuations"], [RELEASE["episode"]])
        self.assertEqual(initial["discovery"], [])
        self.assertEqual(initial["suppressed_counts"]["discovery-cap"], 1)
        interests.publish(self.db, {**PROFILE, "revision": 2, "blocked": ["history"]})
        updated = queue.recommend(self.db, ASK)
        self.assertEqual([row["episode"] for row in updated["episodes"]], [DISCOVERY["episode"]])

    def test_series_cap_can_skip_a_safe_sequel(self):
        self.play(action="finish", seconds=1200)
        self.play(event="restart", action="restart", seconds=0, played_at="2026-12-02T10:00:00Z")
        result = queue.recommend(self.db, {**ASK, "per_series": 1})
        self.assertEqual(result["episodes"][0]["reason"], "restart")
        self.assertEqual(result["suppressed_counts"]["series-cap"], 1)

    def test_compare_detects_changed_resume_without_deduplication_churn(self):
        self.play()
        self.play(event="later", seconds=620, played_at="2026-12-02T10:00:00Z")
        result = queue.compare(self.db, {**ASK, "before": "2026-12-02T09:00:00Z", "after": ASK["as_of"]})
        self.assertEqual(result["updated"][0]["before_resume_seconds"], 360)
        self.assertEqual(result["updated"][0]["after_resume_seconds"], 620)
        self.assertEqual(result["introduced"], [])
