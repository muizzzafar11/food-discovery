import io
import json
import os
import unittest
from contextlib import chdir, redirect_stdout
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx

from food_discovery.core.api_usage import get_usage, reserve_usage
from food_discovery.enrichment import geoapify
from food_discovery.enrichment.associations import migrate_seller
from food_discovery.enrichment.candidate_mapper import map_foursquare_candidate, map_geoapify_candidate, map_google_candidate
from food_discovery.enrichment.provider_http import PlacesError
from food_discovery.enrichment.seller_enricher import decide_candidate
from food_discovery.pipelines import enrichment_pipeline as pipeline
from test_enrichment import INVENTORY, SELLER, candidate


class SharedMatcherTests(unittest.TestCase):
    def places(self, name, place_id="one", number="10", unit="2", postcode="K1A0B1", city="Ottawa"):
        google = candidate(place_id, name, administrative_area_level_1="ON", locality=city, street_number=number,
                           route="Main Street", subpremise=unit, postal_code=postcode)
        fsq = dict(fsq_place_id=place_id, name=name, location=dict(locality=city, region="ON", country="CA",
                   address=f"{number} Main Street Unit {unit}", postcode=postcode))
        geo = dict(properties=dict(place_id=place_id, name=name, city=city, state_code="ON", country_code="ca",
                   housenumber=number, street="Main Street", address_line1=f"Unit {unit}", postcode=postcode))
        return [map_google_candidate(google), map_foursquare_candidate(fsq), map_geoapify_candidate(geo)]

    def test_equivalent_evidence_produces_identical_decisions(self):
        addresses = ["10 Main St Unit 2, K1A 0B1"]
        for source, display, address, change, expected in [
            ("Sear & Fry", "Sear and Fry", addresses, {}, "matched"),
            ("Amber", "Amber Cafe", [], {}, "probable_match"),
            ("Amber", "Amber", ["Amber Market"], {}, "probable_match"),
            ("Noodle House", "Noodle House East", [], {}, "unmatched"),
            ("Amber", "Amber Cafe", addresses, {"unit": "3"}, "unmatched"),
            ("Amber", "Amber Cafe", addresses, {"number": "11"}, "unmatched"),
            ("Amber", "Amber Cafe", addresses, {"postcode": "K2A0B1"}, "unmatched"),
            ("Amber", "Amber Cafe", addresses, {"city": "Toronto"}, "unmatched"),
        ]:
            with self.subTest(source=source, change=change):
                seller = dict(SELLER, name=source, addresses=address)
                decisions = [decide_candidate(seller, [p, p], INVENTORY) for p in self.places(display, **change)]
                self.assertEqual(decisions, [decisions[0]] * 3)
                self.assertEqual(decisions[0][0], expected)
        for source, first, second in [("Town/Citizen", "Town", "Citizen"),
                                      ("Noodle House", "Family Noodle House N", "Family Noodle House S")]:
            for pair in zip(self.places(first), self.places(second, "two"), strict=True):
                self.assertEqual(decide_candidate(dict(SELLER, name=source), pair, INVENTORY),
                                 ("ambiguous", None, ["one", "two"], None))


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, GOOGLE_PLACES_API_KEY="g", FOURSQUARE_API_KEY="f",
                                    FOURSQUARE_ENABLED="true", FOURSQUARE_RETAIN_IDS="true",
                                    GEOAPIFY_API_KEY="a", GEOAPIFY_ENABLED="true"))
        self.http = self.enterContext(patch.object(httpx, "request", side_effect=AssertionError("unexpected HTTP")))
        self.enterContext(patch.object(pipeline, "load_inventories",
                                     return_value={"master_location_inventory.json": INVENTORY}))
        self.seller = dict(SELLER, name="Amber")
        pipeline.RESOLVED.parent.mkdir(parents=True)
        self.save([self.seller])
        self.search = {}
        for provider, spec in pipeline.PROVIDERS.items():
            self.search[provider] = Mock(return_value=[])
            self.enterContext(patch.dict(spec, search=self.search[provider]))

    def save(self, sellers):
        pipeline.RESOLVED.write_text(json.dumps({"sellers": sellers, "unresolved_sellers": [{"mention": 1}]}))

    def run_first(self, **kwargs):
        return pipeline.run_enrichment_pipeline(**kwargs)["sellers"][0]

    def test_google_stops_and_fallback_preserves_probable_and_ambiguous(self):
        google, fsq = self.search["google_places"], self.search["foursquare"]
        google.return_value = [candidate("g", "Amber", administrative_area_level_1="ON")]
        self.assertEqual(self.run_first()["enrichment"]["external_id"], "g")
        fsq.assert_not_called()
        google.return_value = [candidate("g", "Amber East", administrative_area_level_1="ON")]
        fsq.return_value = [dict(fsq_place_id="f", name="Amber", location=dict(locality="Ottawa", country="CA"))]
        row = self.run_first(force=True)
        self.assertEqual(row["provider_results"]["google_places"]["status"], "probable_match")
        self.assertEqual(row["provider_results"]["foursquare"]["external_id"], "f")
        self.assertEqual(row["enrichment"]["status"], "ambiguous")
        google.return_value *= 2
        google.return_value[1] = dict(google.return_value[1], id="g2")
        row = self.run_first(force=True, provider="google_places")
        self.assertEqual(row["enrichment"]["candidate_ids"], ["g", "g2"])
        self.assertIsNone(row["enrichment"]["external_id"])
        self.assertEqual(fsq.call_count, 1)

    def test_disable_for_run_resume_and_provider_specific_retry(self):
        self.save([self.seller, dict(self.seller, seller_id="two")])
        self.search["google_places"].side_effect = PlacesError("authentication", "invalid key")
        self.run_first()
        self.assertEqual(self.search["google_places"].call_count, 1)
        self.assertEqual(self.search["foursquare"].call_count, 2)
        self.assertEqual(self.search["geoapify"].call_count, 2)
        self.run_first(provider="foursquare", seller_id="two", retry_unmatched=True)
        self.assertEqual(self.search["foursquare"].call_count, 3)
        self.assertEqual(self.search["geoapify"].call_count, 2)
        self.run_first(provider="foursquare")
        self.assertEqual(self.search["foursquare"].call_count, 3)

    def test_cutoffs_fall_through_and_retry_after_window(self):
        for op, units in [(("google_places", "text_search_pro"), 4500), (("foursquare", "pro"), 450),
                          (("geoapify", "credits"), 2700)]:
            reserve_usage(*op, units)
        row = self.run_first()
        self.assertEqual({r["status"] for r in row["provider_results"].values()}, {"quota_exhausted"})
        for search in self.search.values():
            search.assert_not_called()
        from food_discovery.core import api_usage
        ledger = api_usage.load_usage()
        value = next(iter(ledger["geoapify"].values()))
        ledger["geoapify"] = {"2000-01-01T00Z": value}
        api_usage.save_usage(ledger)
        self.run_first()
        self.search["geoapify"].assert_called_once()

    def test_unconfigured_and_targeted_details(self):
        with patch.dict(os.environ, GOOGLE_PLACES_API_KEY="", FOURSQUARE_ENABLED="false", GEOAPIFY_API_KEY=""):
            row = self.run_first()
            self.assertEqual(row["enrichment"]["status"], "not_configured")
            with self.assertRaisesRegex(ValueError, "FOURSQUARE_ENABLED"):
                self.run_first(provider="foursquare")
        fsq = self.search["foursquare"]
        fsq.return_value = [dict(fsq_place_id="only-fsq", name="Amber", location=dict(locality="Ottawa", country="CA"))]
        row = self.run_first(provider="foursquare")
        with patch.dict(pipeline.PROVIDERS["foursquare"], details=Mock(return_value={})):
            pipeline.show_seller_details("one")
            pipeline.PROVIDERS["foursquare"]["details"].assert_called_once_with("only-fsq")
        with self.assertRaisesRegex(ValueError, "selected"):
            pipeline.show_seller_details("one", "google_places")
        fsq.side_effect = PlacesError("timeout", "timeout")
        refreshed = self.run_first(provider="foursquare", force=True)
        self.assertEqual(refreshed["enrichment"]["external_id"], row["enrichment"]["external_id"])

    def test_transient_foursquare_id_and_checkpoint(self):
        self.search["foursquare"].return_value = [dict(fsq_place_id="transient-secret", name="Amber",
                                                location=dict(locality="Ottawa", country="CA"))]
        self.search["geoapify"].side_effect = KeyboardInterrupt()
        with patch.dict(os.environ, FOURSQUARE_RETAIN_IDS="false"), self.assertRaises(KeyboardInterrupt):
            self.run_first()
        self.assertNotIn("transient-secret", pipeline.ENRICHED.read_text())
        self.search["geoapify"].side_effect = None
        row = self.run_first()
        self.assertEqual(row["provider_results"]["foursquare"]["id_retention"], "transient")
        self.search["foursquare"].assert_called_once()
        self.assertIsNone(row["enrichment"]["external_id"])

    def test_billed_requests_and_seller_limit_end_to_end(self):
        self.save([self.seller, dict(self.seller, seller_id="two")])
        self.http.side_effect = [
            httpx.Response(200, json={"places": []}), httpx.Response(200, json={"results": []}),
            httpx.Response(200, json={"features": [{"properties": dict(city="Ottawa", state="Ontario",
                country="Canada", result_type="city", place_id="geo-boundary")}]}),
            httpx.Response(200, json={"features": []})]
        from food_discovery.enrichment import provider_registry as registry
        geoapify.city_boundary.cache_clear()
        self.addCleanup(geoapify.city_boundary.cache_clear)
        for p, fn in zip(pipeline.PROVIDER_ORDER, [registry.google_search, registry.foursquare_search,
                                                   registry.geoapify_search], strict=True):
            self.enterContext(patch.dict(pipeline.PROVIDERS[p], search=fn))
        self.run_first(limit=1)
        self.assertEqual(self.http.call_count, 4)
        self.assertEqual(get_usage("geoapify", "credits"), 2)
        self.assertIn("geoapify: 2 requests", self.out.getvalue())
        self.assertIn("Sellers processed: 1", self.out.getvalue())
        self.assertNotIn("geo-boundary", pipeline.ENRICHED.read_text())

    def test_idempotent_migration_and_failure_atomicity(self):
        old = dict(self.seller, enrichment=dict(provider="google_places", status="ambiguous", external_id=None,
                   candidate_ids=["old-a", "old-b"], checked_at="2026-11-01T00:00:00+00:00"))
        migrated = deepcopy(old)
        migrate_seller(migrated)
        first = deepcopy(migrated)
        migrate_seller(migrated)
        self.assertEqual(first, migrated)
        self.assertEqual(old["enrichment"], migrated["enrichment"])
        self.assertEqual(migrated["provider_results"]["geoapify"]["status"], "not_attempted")
        old["enrichment"]["status"] = "invalid"
        pipeline.ENRICHED.parent.mkdir(parents=True)
        prior = json.dumps({"sellers": [old]})
        pipeline.ENRICHED.write_text(prior)
        with self.assertRaises(ValueError):
            self.run_first()
        self.assertEqual(pipeline.ENRICHED.read_text(), prior)
        self.http.assert_not_called()

    def test_debug_specific_provider_is_quota_tracked_and_read_only(self):
        from food_discovery.enrichment.provider_registry import foursquare_search
        self.http.side_effect = [httpx.Response(200, json={"results": []})]
        original = pipeline.RESOLVED.read_bytes()
        with patch.dict(pipeline.PROVIDERS["foursquare"], search=foursquare_search):
            pipeline.debug_enrichment("one", "foursquare")
        self.assertEqual(get_usage("foursquare", "pro"), 1)
        self.assertIn("API requests: 1", self.out.getvalue())
        self.assertIn("Quota units reserved: 1", self.out.getvalue())
        self.assertIn("Final match: unmatched", self.out.getvalue())
        self.assertEqual(pipeline.RESOLVED.read_bytes(), original)
        self.assertFalse(pipeline.ENRICHED.exists())

    def test_remote_quota_and_rate_limit_skip_provider_for_run(self):
        self.save([self.seller, dict(self.seller, seller_id="two")])
        self.search["google_places"].side_effect = PlacesError("quota", "quota")
        self.search["foursquare"].side_effect = PlacesError("rate_limit", "rate limit")
        row = self.run_first()
        self.assertEqual(row["provider_results"]["google_places"]["status"], "quota_exhausted")
        self.assertEqual(row["provider_results"]["foursquare"]["last_error"], "rate_limit")
        self.assertEqual(self.search["google_places"].call_count, 1)
        self.assertEqual(self.search["foursquare"].call_count, 1)
        self.assertEqual(self.search["geoapify"].call_count, 2)
        self.run_first()
        self.assertEqual(self.search["google_places"].call_count, 1)
