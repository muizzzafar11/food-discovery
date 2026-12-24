import unittest
from argparse import Namespace
from unittest.mock import Mock

from food_discovery.database.audit import duplicate_candidates, lineage, verify_target
from food_discovery.database.import_artifacts import InvalidBatch


class AuditTests(unittest.TestCase):
    def test_explicit_target_verifies_every_identity_field(self):
        args = Namespace(database="clone", user="owner", port=55433, data_directory="/test")
        identity = dict(database="clone", role="owner", port=55433, major=17, data_directory="/test")
        db = Mock()
        db.execute.return_value.fetchone.return_value = identity
        self.assertEqual(verify_target(db, args), identity)
        for key in identity:
            with self.subTest(key=key):
                db.execute.return_value.fetchone.return_value = dict(identity, **{key: "wrong"})
                with self.assertRaises(InvalidBatch):
                    verify_target(db, args)

    def test_lineage_flags_cycle_and_cross_source_reference(self):
        def observation(oid, source, target):
            decision = dict(operation="refine", replacement_observation_ids=[target], platform="youtube",
                            source_id=str(source), observation_id=oid, existing_fingerprint="old",
                            source_fingerprint="new", reason="Fixture")
            return dict(observation_id=oid, source_content_id=source, external_id=str(source),
                        platform_id="youtube", retired_at="retired", reconciliation=decision)

        db = Mock()
        db.execute.return_value = [observation(1, 1, 2), observation(2, 1, 1), observation(3, 2, 2)]
        summary, findings = lineage(db)
        self.assertEqual(summary["historical"], 3)
        self.assertEqual({item["code"]: item["affected"] for item in findings},
                         {"food_lineage_cycle": [1, 2], "invalid_food_lineage": 3})

    def test_duplicate_candidates_include_cross_geography_address(self):
        sellers = [
            dict(id="city", name="Mr. Example", locations=[
                dict(address="123 Main Street", address_key="123 main street", geography_id="city")
            ]),
            dict(id="suburb", name="Mr Example", locations=[
                dict(address="123 Main Street", address_key="123 main street", geography_id="suburb")
            ]),
            dict(id="other", name="Independent Restaurant", locations=[]),
        ]
        candidates = duplicate_candidates(sellers)
        self.assertEqual({c["evidence"][0] for c in candidates}, {"normalized_name", "shared_address"})
        self.assertTrue(all(c["seller_ids"] == ["city", "suburb"] for c in candidates))
