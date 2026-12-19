import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from food_discovery.core.api_usage import write_json_atomic
from food_discovery.discovery.creator_inventory import EMPTY, discover, validate_manual


class CreatorDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def write(self, stage, source, rows):
        write_json_atomic(self.root / stage / f"{source}.json", {"videos": rows})

    def test_offline_deduplication_and_manual_settings(self):
        instagram = [
            dict(source_id="1", author_id=9007199254740993, author="new", like_count=0, published_at="2026-01-02T00:00:00Z"),
            dict(source_id="2", author_id="9007199254740993", author="old"),
            dict(source_id="3", author="new"),
        ]
        self.write("processed", "instagram", instagram + instagram[:1])
        self.write("raw", "instagram", instagram[:1])
        self.write("processed", "tiktok", [dict(source_id="1", author_id="9007199254740993", author="other")])
        self.write("extracted", "instagram", [dict(source_id="1", sellers=[{"name": "Example"}])])
        manual = dict(EMPTY, creators=[dict(id="sample", display_name="Sample", classification="individual",
                      profiles=[dict(source="instagram", author_id="9007199254740993", monitoring_enabled=True)])])
        before = json.dumps(manual)
        artifact = discover(self.root, manual=manual)
        path = self.root / "creators/discovered.json"
        written = path.read_bytes()
        self.assertEqual(artifact, discover(self.root, manual=manual))
        self.assertEqual(written, path.read_bytes())
        self.assertEqual(before, json.dumps(manual))
        self.assertEqual(artifact["content_count"], 4)
        self.assertEqual(len(artifact["profiles"]), 2)
        self.assertEqual(artifact["unresolved_content"][0]["source_id"], "3")
        profile, other = artifact["profiles"]
        self.assertEqual(profile["observed_usernames"], ["new", "old"])
        self.assertEqual(profile["content_count"], 2)
        self.assertEqual(profile["seller_mention_count"], 1)
        self.assertEqual(profile["unassessed_seller_mention_count"], 1)
        self.assertEqual(profile["engagement"]["likes"], dict(total=0, reported_content_count=1))
        self.assertEqual(profile["engagement"]["plays"], dict(total=None, reported_content_count=0))
        self.assertEqual(profile["earliest_published_at"], "2026-01-02T00:00:00+00:00")
        self.assertEqual(profile["effective_classification"], "individual")
        self.assertTrue(profile["monitoring_enabled"])
        self.assertFalse(other["monitoring_enabled"])

    def test_conflicting_observed_ids_remain_unresolved(self):
        self.write("processed", "instagram", [dict(source_id="1", author_id="1")])
        self.write("raw", "instagram", [dict(source_id="1", author_id="2")])
        artifact = discover(self.root, manual=EMPTY)
        self.assertEqual(artifact["profiles"], [])
        self.assertEqual(artifact["unresolved_content"][0]["reason"], "conflicting_author_ids")

    def test_manual_validation(self):
        profile = {"source": "instagram", "author_id": "42"}
        creator = dict(id="sample", display_name="Sample", profiles=[profile])
        for profiles in ([profile, profile], [dict(profile, monitoring_enabled="yes")],
                         [dict(profile, source="other")], [dict(profile, author_id=42)]):
            with self.subTest(profiles=profiles), self.assertRaises(ValueError):
                validate_manual(dict(EMPTY, creators=[dict(creator, profiles=profiles)]))
        with self.assertRaises(ValueError):
            validate_manual(dict(EMPTY, creators=[creator, creator]))


class CreatorClassificationTests(unittest.TestCase):
    def test_classification_requires_independent_review_evidence(self):
        from food_discovery.classification.creator_classifier import classify_creator

        reviews = [dict(summary="The creator reviews this restaurant.", sellers=[dict(name=name, rating=8, rating_scale=10)])
                   for name in ("One", "Two")]
        self.assertEqual(classify_creator(reviews, [])[0], "food_influencer")
        self.assertEqual(classify_creator(reviews[:1], [])[0], "unknown")
        self.assertEqual(classify_creator(reviews[:1] * 2, [])[0], "unknown")
        self.assertEqual(classify_creator(reviews, [], seller_assignments={(0, 0): "same", (1, 0): "same"})[0],
                         "unknown")
        self.assertEqual(classify_creator(reviews, [], ["We are a restaurant"])[0], "unknown")

    def test_promotion_without_ownership_stays_unknown(self):
        from food_discovery.classification.creator_classifier import classify_creator

        promotions = [dict(summary="Sponsored post", sellers=[dict(name="Sample")])]
        self.assertEqual(classify_creator(promotions, ["Sample"])[0], "unknown")
        self.assertEqual(classify_creator(promotions, [], ["We are a restaurant"])[0], "restaurant")
        self.assertEqual(classify_creator(promotions, ["Sample"], ["Order from us", "See our menu"])[0], "restaurant")


class CreatorIdentityTests(unittest.TestCase):
    setUp = CreatorDiscoveryTests.setUp
    write = CreatorDiscoveryTests.write

    def test_candidates_require_review_and_rejections_persist(self):
        from food_discovery.discovery.creator_identity import resolve_creators

        for source in ("instagram", "tiktok"):
            self.write("processed", source, [dict(source_id="1", author_id="11", author=" @Shared ")])
        self.write("processed", "youtube", [dict(source_id="1", author_id="UC-test", author="Shared Name")])
        self.write("raw", "instagram", [dict(source_id="1", author_id="11",
                                            raw=dict(ownerFullName="Shared Names"))])
        discover(self.root, manual=EMPTY)
        resolved, output = resolve_creators(self.root, manual=EMPTY)
        self.assertEqual(len(output["candidates"]), 2)
        self.assertEqual(resolved["confirmed_creators"], [])
        self.assertEqual(len(resolved["independent_profiles"]), 3)
        pair = [dict(source=source, author_id="11") for source in ("instagram", "tiktok")]
        resolved, output = resolve_creators(self.root, manual=dict(EMPTY, rejected_matches=[dict(profiles=pair)]))
        self.assertEqual(len(output["candidates"]), 1)
        manual = dict(EMPTY, creators=[dict(id="shared", display_name="Shared", profiles=pair)])
        result = resolve_creators(self.root, manual=manual)
        self.assertEqual(result, resolve_creators(self.root, manual=manual))
        self.assertEqual(result[0]["verified_association_count"], 2)
        self.assertEqual(len(result[0]["independent_profiles"]), 1)
        with self.assertRaises(ValueError):
            validate_manual(dict(manual, rejected_matches=[dict(profiles=pair)]))
