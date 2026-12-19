from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from food_discovery.database.freshness import mapping_revision
from food_discovery.database.price_context import amount_basis
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.mapping.inventory_mapper import map_food
from food_discovery.preprocessing.account_mentions import candidate_accounts


class SearchReadinessTests(TestCase):
    def test_specific_dish_context_preserves_protein_preparation_and_serving(self):
        inventory = load_inventories()["master_food_inventory.json"]

        def map_id(name):
            return map_food(name, inventory)["food_id"]

        self.assertEqual(map_id("beef and chicken mixed shawarma plate"), "mixed_shawarma_plate")
        self.assertEqual(map_id("chicken and beef mixed shawarma plates"), "mixed_shawarma_plate")
        self.assertNotEqual(map_id("Chicken shawarma plate"), map_id("Chicken shawarma sandwich"))
        self.assertNotEqual(map_id("Chicken shawarma sandwich"), map_id("Beef shawarma sandwich"))
        self.assertNotEqual(map_id("Chocolate chip ice cream"), map_id("Chocolate chip cookie"))
        self.assertIsNone(map_id("confetti"))
        described = {"name": "confetti", "description": "A cookie sampled on camera.", "evidence": [{"source": "caption"}]}
        self.assertEqual(map_food(described, inventory)["food_id"], "cookie")

    def test_amount_basis_preserves_reported_fields(self):
        price = {"kind": "regular", "context": "reported", "amount": 13.99,
                 "currency": None, "evidence": [{"quality": "automatically_transcribed"}]}
        self.assertEqual(amount_basis(price), "interpreted")
        self.assertEqual(price["context"], "reported")
        self.assertIsNone(price["currency"])
        self.assertEqual(amount_basis(dict(price, context="estimate")), "estimate")
        self.assertEqual(amount_basis(dict(price, evidence=[*price["evidence"], {"quality": "reported"}])), "reported")

    def test_provider_mentions_do_not_create_a_seller_assignment(self):
        row = {"raw": {"detailedMentions": [{"name": "costco", "id": "123", "nickName": "Costco Wholesale"}]}}
        candidates = candidate_accounts("tiktok", row)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["username"], "costco")
        self.assertEqual(candidates[0]["external_id"], "123")
        self.assertNotIn("seller_location_id", candidates[0])
        self.assertEqual(candidate_accounts("youtube", row), [])

    def test_mapping_revision_tracks_inventory_changes(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", FOOD_DISCOVERY_INVENTORY_DIR=tmp):
            initial = mapping_revision()
            (Path(tmp) / "phase13_food_items.json").write_text("[]")
            self.assertNotEqual(initial, mapping_revision())
