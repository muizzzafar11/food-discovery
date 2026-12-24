from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.mapping.inventory_mapper import map_food
from food_discovery.matching.geography import geographic_relation
from food_discovery.pipelines.data_quality import prices_and_evidence, review_item
from food_discovery.pipelines.extraction_pipeline import mention_fingerprint_audit
from food_discovery.resolution.seller_candidates import candidates


class Phase14C(unittest.TestCase):
    def test_geography_and_branch_evidence(self):
        parents = {"ottawa": "ontario", "stittsville": "ottawa", "kanata": "ottawa",
                   "ontario": None}
        self.assertEqual(geographic_relation("ottawa", "stittsville", parents), "ancestor")
        self.assertEqual(geographic_relation("kanata", "stittsville", parents), "different")
        self.assertEqual(geographic_relation("ottawa", None, parents), "unknown")
        a = dict(name="Example Café", seller_id="a", location_id="ottawa", addresses=["12 Main St."])
        b = dict(name="Example Cafe", seller_id="b", location_id="stittsville", addresses=["12 Main St"])
        self.assertEqual(candidates([a, b], parents)[0]["sellers"], ["a", "b"])
        self.assertEqual(candidates([a, dict(b, addresses=["14 Main St"])], parents), [])

    def test_food_alias_and_uncertainty(self):
        inventory = load_inventories()["master_food_inventory.json"]
        for name in ("porc aigre-doux", "northern-style sweet and sour pork"):
            result = map_food(name, inventory)
            self.assertEqual(result["food_id"], "sweet_sour_pork")
            self.assertEqual(result["raw_name"], name)
        self.assertIsNone(map_food("nimo", inventory)["food_id"])

    def test_scope_counts_and_review_pin(self):
        video = {"source_id": "7642120024701881620", "sellers": [
            {"name": "Seller", "price": 84, "claims": [{"kind": "dietary", "evidence": []}],
             "food_items": [{"name": "Ribs", "prices": [], "ratings": [], "claims": []}]}
        ], "unassigned_food_items": [{"name": "Meal", "prices": [{"amount": "12", "kind": "bundle"}]}]}
        rows = prices_and_evidence("tiktok", video)
        self.assertEqual([(r["scope"], r["kind"]) for r in rows],
                         [("seller", "prices"), ("seller", "claims"), ("dish", "prices")])
        self.assertEqual(rows[-1]["source_id"], video["source_id"])
        a = review_item("food_mapping", "tiktok", video["source_id"], "Meal", "Review", evidence="A")
        b = review_item("food_mapping", "tiktok", video["source_id"], "Meal", "Review", evidence="B")
        self.assertEqual(a["id"], b["id"])
        self.assertNotEqual(a["fingerprint"], b["fingerprint"])

    def test_provenance_detects_unpinned_account_input(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for stage, video in (
                ("processed", {"source_id": "large-id", "account_mentions": [{"username": "food"}]}),
                ("extracted", {"source_id": "large-id"}),
            ):
                path = root / stage / "instagram.json"
                path.parent.mkdir()
                path.write_text(json.dumps({"source": "instagram", "videos": [video]}))
            first = mention_fingerprint_audit("instagram", root)
            self.assertEqual(first, mention_fingerprint_audit("instagram", root))
            self.assertFalse(first[0]["strict_pair"])
            self.assertIsNone(first[0]["saved"])
