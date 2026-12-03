from service.domain import catalogue, interests

from tests.test_catalogue import ALT, ASK, PROFILE, RELEASE, Store


class InterestTest(Store):
    def test_explicit_and_learned_interest_can_be_decomposed(self):
        self.play(played_at=ASK["as_of"], seconds=360)
        breakdown = interests.taste(self.db, ASK)["genres"]
        self.assertEqual(breakdown["history"], {"explicit": 2, "inferred": 0.3, "combined": 2.3})
        self.assertEqual(breakdown["music"], {"explicit": 1, "inferred": 0, "combined": 1})

    def test_alternate_episode_does_not_double_count_story(self):
        self.play(played_at="2026-12-02T10:59:59Z", seconds=600)
        self.play(played_at=ASK["as_of"], event="alt", episode=ALT["episode"], seconds=450)
        breakdown = interests.taste(self.db, ASK)["genres"]
        self.assertEqual(breakdown["history"]["inferred"], .5)

    def test_withdrawn_source_and_expired_events_stop_biasing_taste(self):
        self.play(played_at=ASK["as_of"], seconds=600)
        self.assertEqual(interests.taste(self.db, ASK)["genres"]["history"]["inferred"], .5)
        expired = interests.taste(self.db, {**ASK, "as_of": "2026-12-30T11:00:00Z"})
        self.assertEqual(expired["genres"]["history"]["inferred"], 0)
        catalogue.withdraw(self.db, RELEASE)
        self.assertEqual(interests.taste(self.db, ASK)["genres"]["history"]["inferred"], 0)

    def test_disable_learning_and_blocked_genre(self):
        self.play(played_at=ASK["as_of"], seconds=600)
        interests.publish(self.db, {**PROFILE, "revision": 2, "personalized": False, "blocked": ["music"]})
        report = interests.taste(self.db, ASK)
        self.assertFalse(report["personalized"])
        self.assertEqual(report["genres"], {"history": {"explicit": 2, "inferred": 0, "combined": 2}})

    def test_profile_versions_retry_and_compare_revision_semantics(self):
        self.assertFalse(interests.publish(self.db, PROFILE)["created"])
        with self.assertRaisesRegex(ValueError, "different"):
            interests.publish(self.db, {**PROFILE, "tier": 1})
        interests.publish(self.db, {**PROFILE, "revision": 2, "blocked": ["music"], "tier": 2,
                                    "weights": {"history": -1, "travel": 3}})
        report = interests.compare(self.db, {**ASK, "from_revision": 1, "to_revision": 2})
        self.assertTrue(report["tier_changed"])
        self.assertEqual(report["blocked"], ["music"])
        self.assertEqual([entry["genre"] for entry in report["weights_changed"]], ["history", "music", "travel"])
        self.assertEqual([row["revision"] for row in interests.revisions(self.db, ASK)["profiles"]], [2, 1])

    def test_profile_validates_weights_blocks_and_consecutive_edits(self):
        for extra in ({"revision": 3}, {"revision": 2, "weights": {"history": 7}},
                      {"revision": 2, "blocked": ["music", "music"]},
                      {"revision": 2, "personalized": "false"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                interests.publish(self.db, {**PROFILE, **extra})
