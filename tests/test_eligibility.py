from service.domain import catalogue, eligibility, interests

from tests.test_catalogue import ALT, ASK, DISCOVERY, FOLLOW, ONE, PROFILE, RELEASE, THIRD, THREE, Store


class EligibilityTest(Store):
    def test_transitive_prerequisite_requires_all_previous_stories(self):
        self.play(event="finish-second", episode=FOLLOW["episode"], action="finish", seconds=1200)
        status = eligibility.diagnostic(self.db, {**ASK, "episode": THIRD["episode"]})
        self.assertEqual(status["reason"], "prerequisite-unfinished")
        report = eligibility.prerequisites(self.db, {**ASK, **THREE})
        self.assertEqual([entry["completed"] for entry in report["prerequisites"]], [False, True])
        self.play(event="finish-first", action="finish", seconds=1200)
        self.assertTrue(eligibility.prerequisites(self.db, {**ASK, **THREE})["eligible_by_completion"])

    def test_dedup_favors_current_edition_and_switches_after_withdrawal(self):
        base = eligibility.prepare(self.db, ASK)
        self.assertEqual(eligibility.candidates(self.db, base)[0][ONE["story"]]["episode"], ALT["episode"])
        self.play()
        active = eligibility.prepare(self.db, ASK)
        self.assertEqual(eligibility.candidates(self.db, active)[0][ONE["story"]]["episode"], RELEASE["episode"])
        catalogue.withdraw(self.db, RELEASE)
        result = eligibility.diagnostic(self.db, {**ASK, "episode": ALT["episode"]})
        self.assertTrue(result["eligible"])

    def test_rejections_explain_withdrawal_publish_time_language_and_tier(self):
        cases = (
            ({**RELEASE, "episode": "spanish", "language": "es"}, "language-mismatch"),
            ({**RELEASE, "episode": "member", "tier": 2}, "tier-too-high"),
            ({**RELEASE, "episode": "upcoming", "published_at": "2026-12-03T00:00:00Z"}, "not-published"),
        )
        for row, reason in cases:
            with self.subTest(episode=row["episode"]):
                catalogue.add_release(self.db, row)
                self.assertEqual(eligibility.diagnostic(self.db, {**ASK, **row})["reason"], reason)
        catalogue.withdraw(self.db, RELEASE)
        self.assertEqual(eligibility.diagnostic(self.db, {**ASK, **RELEASE})["reason"], "withdrawn")

    def test_finished_item_leaves_queue_but_restart_is_allowed(self):
        self.play(action="finish", seconds=1200)
        self.assertEqual(eligibility.diagnostic(self.db, {**ASK, **RELEASE})["reason"], "story-completed")
        self.play(event="restart", action="restart", seconds=0, played_at="2026-12-02T10:00:00Z")
        self.assertTrue(eligibility.diagnostic(self.db, {**ASK, **RELEASE})["eligible"])
        self.assertTrue(eligibility.diagnostic(self.db, {**ASK, **FOLLOW})["eligible"])

    def test_profile_blocks_genre_in_all_copies(self):
        interests.publish(self.db, {**PROFILE, "revision": 2, "blocked": ["history"]})
        summary = eligibility.slate(self.db, ASK)
        self.assertEqual(summary["eligible_stories"], [DISCOVERY["story"]])
        self.assertEqual([row["reason"] for row in summary["suppressed"]], ["blocked-genre"] * 4)

    def test_verify_queue_and_series_access_expose_failures(self):
        self.play()
        result = eligibility.verify_queue(self.db, {**ASK, "episodes": [RELEASE["episode"], RELEASE["episode"],
                                                                        FOLLOW["episode"], ALT["episode"]]})
        self.assertFalse(result["valid"])
        self.assertEqual([row["reason"] for row in result["results"]],
                         [None, "duplicate-entry", "prerequisite-unfinished", "alternative-edition"])
        report = eligibility.series_access(self.db, {**ASK, **ONE})
        self.assertEqual(report["stories"][0]["release"], RELEASE["episode"])
        self.assertEqual(report["stories"][2]["missing_prerequisites"], ["lights-1", "lights-2"])
