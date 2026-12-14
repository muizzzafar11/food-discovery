import json
import unittest
from contextlib import chdir
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from food_discovery.pipelines.resolution_pipeline import run_resolution_pipeline
from food_discovery.resolution.seller_resolver import resolve_sellers


def mention(index, name="Local Cafe", location="ottawa", address=None):
    return {
        "source": "youtube",
        "source_id": "clip",
        "seller_index": index,
        "seller": {
            "name": name, "address": address, "city": "Ottawa",
            "type": "cafe", "cuisine": "Italian", "food_items": ["pizza"],
            "rating": 9, "rating_scale": 10, "price": 12.99, "currency": None,
            "dietary_attributes": ["vegetarian"],
            "mapped_seller_type": {"seller_type_id": "cafe"},
            "mapped_location": {"location_id": location},
            "mapped_food_items": [
                {"raw_name": "pizza", "food_id": "pizza", "category_id": "pies"}
            ],
        },
    }


class SellerResolutionTests(unittest.TestCase):
    def test_enrichment_equivalence_does_not_merge_resolved_ids(self):
        records = [mention(0, name="Sear and Fry"), mention(1, name="Sear & Fry")]
        sellers, unresolved = resolve_sellers(records)
        self.assertEqual(unresolved, [])
        self.assertEqual(len({s["seller_id"] for s in sellers}), 2)
        self.assertCountEqual([s["mentions"] for s in sellers], [[r] for r in records])

    def test_address_rules(self):
        for addresses, sizes, ambiguous in [
            (["Main St.", "MAIN ST"], [2], 0),
            ([None, None], [2], 0),
            ([None, "Main St"], [2], 0),
            (["Main St", "Bank St"], [1, 1], 0),
            (["Main St", None, "Bank St", "MAIN ST"], [1, 2], 1),
        ]:
            with self.subTest(addresses=addresses):
                records = [mention(i, address=a) for i, a in enumerate(addresses)]
                records[0]["seller"]["name"] = "LOCAL-CAFE"
                snapshots = []
                for ordered in (records, records, records[::-1]):
                    sellers, unresolved = resolve_sellers(ordered)
                    groups = {
                        s["seller_id"]: sorted(m["seller_index"] for m in s["mentions"])
                        for s in sellers
                    }
                    self.assertEqual(sorted(map(len, groups.values())), sizes)
                    self.assertTrue(all(UUID(key).version == 5 for key in groups))
                    self.assertEqual(len(unresolved), ambiguous)
                    for m in unresolved:
                        self.assertIsNone(m["seller"]["address"])
                        self.assertEqual(m["reason"], "ambiguous_address")
                    indices = [i for members in groups.values() for i in members]
                    indices.extend(m["seller_index"] for m in unresolved)
                    self.assertCountEqual(indices, range(len(records)))
                    for seller in sellers:
                        known = {m["seller"]["address"].lower().rstrip(".")
                                 for m in seller["mentions"] if m["seller"]["address"]}
                        self.assertLessEqual(len(known), 1)
                    snapshots.append(groups)
                self.assertEqual(snapshots[0], snapshots[1])
                self.assertEqual(snapshots[0], snapshots[2])

    def test_name_and_location_required(self):
        records = [mention(0), mention(1, location="toronto"), mention(2, name="Diner"),
                   mention(3, name=None), mention(4, name=" -- "), mention(5, location=None)]
        sellers, unresolved = resolve_sellers(records)
        self.assertCountEqual([s["mentions"] for s in sellers], [[r] for r in records[:3]])
        self.assertEqual(unresolved, [dict(r, reason="missing_identity") for r in records[3:]])

    def test_aggregation_preserves_evidence(self):
        records = [mention(0), mention(1), mention(0, name="LOCAL CAFE")]
        records[-1]["source"] = "other"
        records[-1]["seller"]["type"] = "restaurant"
        records[-1]["seller"]["mapped_seller_type"]["seller_type_id"] = "restaurant"
        original = deepcopy(records)
        [seller], unresolved = resolve_sellers(records)
        self.assertEqual(unresolved, [])
        self.assertEqual(seller["mentions"], original)
        for field, expected in {
            "identity_status": "provisional", "mention_count": 3, "source_count": 2,
            "source_references": [{"source": s, "source_id": "clip"} for s in ("other", "youtube")],
            "seller_type_ids": ["cafe", "restaurant"], "food_ids": ["pizza"],
            "name": "LOCAL CAFE", "name_variations": ["LOCAL CAFE", "Local Cafe"],
            "food_names": ["pizza"], "category_ids": ["pies"], "cuisines": ["Italian"],
            "reported_dietary_attributes": ["vegetarian"],
        }.items():
            self.assertEqual(seller[field], expected, field)


class ResolutionPipelineTests(unittest.TestCase):
    def test_rebuild_from_mapped_files_and_preserve_last_success(self):
        with TemporaryDirectory() as directory, chdir(directory):
            mapped = Path("data/mapped")
            mapped.mkdir(parents=True)
            with self.assertRaises(FileNotFoundError):
                run_resolution_pipeline()
            video = {"source_id": "clip", "sellers": [mention(0)["seller"]],
                     "mapped_unassigned_food_items": [{"raw_name": "extra"}],
                     "events": [{"name": "Festival"}]}
            inputs = {}
            for source in ("youtube", "other"):
                path = mapped / f"{source}.json"
                inputs[path] = json.dumps({"source": source, "videos": [video]}).encode()
                path.write_bytes(inputs[path])
            output = run_resolution_pipeline()
            [seller] = output["sellers"]
            self.assertEqual(output["sources"], ["other", "youtube"])
            self.assertEqual(seller["source_count"], 2)
            self.assertEqual(seller["food_names"], ["pizza"])
            self.assertEqual([p.read_bytes() for p in inputs], list(inputs.values()))
            saved = Path("data/resolved/sellers.json")
            before = saved.read_bytes()
            self.assertEqual(json.loads(before), output)
            extra = mapped / "extra.json"
            for bad, error in [(inputs[path], ValueError), (b"{", json.JSONDecodeError),
                               (b'{"source":"bad","videos":{}}', ValueError)]:
                extra.write_bytes(bad)
                with self.assertRaises(error):
                    run_resolution_pipeline()
                self.assertEqual(saved.read_bytes(), before)
            extra.unlink()
            path.unlink()
            rebuilt = run_resolution_pipeline()
            self.assertEqual(rebuilt["total_seller_mentions"], 1)
            self.assertEqual(rebuilt["sources"], ["youtube"])
