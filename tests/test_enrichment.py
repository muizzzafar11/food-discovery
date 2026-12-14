import io
import json
import os
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx
from food_discovery.cli import main
from food_discovery.core.api_usage import get_usage, reserve_usage
from food_discovery.enrichment import google_places as google
from food_discovery.enrichment.seller_enricher import build_search_query, classify_name, match_candidate, normalize_unit
from food_discovery.pipelines import enrichment_pipeline as pipeline

INVENTORY = json.loads((Path(__file__).resolve().parents[1] /
                        "inventory/master_location_inventory.json").read_text())
SELLER = {"name": "Local Cafe", "location_id": "ca_on_ottawa", "addresses": [], "seller_id": "one",
          "identity_status": "provisional", "mentions": [{"rating": 9}]}


def candidate(place_id="abc", name="LOCAL-CAFE", **components):
    parts = {"country": "Canada", "locality": "Ottawa", **components}
    return {"id": place_id, "displayName": {"text": name}, "formattedAddress": "RESTRICTED",
            "addressComponents": [{"types": [k], "longText": v} for k, v in parts.items()]}


class GoogleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, GOOGLE_PLACES_API_KEY="secret-fixture"))
        self.http = self.enterContext(patch.object(httpx, "request"))

    def test_requests_and_highest_sku(self):
        self.http.return_value = httpx.Response(200, json={"places": [candidate()] * 6})
        self.assertEqual(len(google.search_places("example")), 5)
        method, url = self.http.call_args.args
        self.assertEqual((method, url), ("POST", "https://places.googleapis.com/v1/places:searchText"))
        args = self.http.call_args.kwargs
        self.assertEqual(args["json"], {"textQuery": "example", "regionCode": "CA",
                                        "languageCode": "en", "pageSize": 5})
        self.assertEqual(args["timeout"], 20)
        self.assertEqual(args["headers"]["X-Goog-FieldMask"], google.TEXT_SEARCH_FIELDS)
        self.http.return_value = httpx.Response(200, json={"id": "abc"})
        self.assertEqual(google.get_place_details("abc"), {"id": "abc"})
        self.assertEqual(self.http.call_args.args, ("GET", "https://places.googleapis.com/v1/places/abc"))
        self.assertEqual(self.http.call_args.kwargs["headers"]["X-Goog-FieldMask"], google.PLACE_DETAILS_FIELDS)
        for op in ("text_search_pro", "place_details_enterprise"):
            self.assertEqual(get_usage("google_places", op), 1)

    def test_blocked_before_network(self):
        with patch.dict(os.environ, GOOGLE_PLACES_API_KEY=""):
            with self.assertRaises(google.PlacesError) as error:
                google.search_places("example")
            self.assertEqual(error.exception.kind, "missing_key")
        self.assertEqual(get_usage("google_places", "text_search_pro"), 0)
        reserve_usage("google_places", "text_search_pro", 4500)
        with self.assertRaises(google.PlacesError) as error:
            google.search_places("example")
        self.assertEqual(error.exception.kind, "local_quota")
        self.http.assert_not_called()

    def test_safe_errors_and_no_refunds_or_retries(self):
        cases = [(400, "invalid_request"), (403, "authentication"), (402, "billing"),
                 (429, "quota"), (503, "server"), (200, "malformed")]
        for code, kind in cases:
            self.http.return_value = httpx.Response(code, text="secret-fixture")
            with self.assertRaises(google.PlacesError) as error:
                google.search_places("example")
            self.assertEqual(error.exception.kind, kind)
            self.assertNotIn("secret-fixture", str(error.exception))
        self.http.side_effect = httpx.ReadTimeout("secret-fixture")
        with self.assertRaises(google.PlacesError) as error:
            google.search_places("example")
        self.assertEqual(error.exception.kind, "timeout")
        self.assertEqual(self.http.call_count, len(cases) + 1)
        self.assertEqual(get_usage("google_places", "text_search_pro"), self.http.call_count)


class MatchTests(unittest.TestCase):
    def test_geography_and_names(self):
        good = candidate()
        wrong = [candidate("partial", name="Local"), candidate("foreign", country="United States"),
                 candidate("other-city", locality="Toronto"), dict(good, id="unknown", addressComponents=[])]
        self.assertEqual(match_candidate(SELLER, wrong, INVENTORY)[0], "unmatched")
        self.assertEqual(match_candidate(SELLER, wrong + [good], INVENTORY), ("matched", "abc", []))
        self.assertEqual(match_candidate(SELLER, [good, candidate("def")], INVENTORY),
                         ("ambiguous", None, ["abc", "def"]))
        area = dict(SELLER, location_id="ca_on_ottawa_greely")
        self.assertIn("Greely Ottawa Ontario Canada", build_search_query(area, INVENTORY))
        for seller, place, expected in [
            (area, candidate(locality="Greely"), "matched"),
            (SELLER, candidate(locality="Greely"), "matched"),
            (area, candidate(neighborhood="Kanata"), "unmatched"),
            (area, candidate(locality="Toronto", neighborhood="Greely"), "unmatched"),
        ]:
            self.assertEqual(match_candidate(seller, [place], INVENTORY)[0], expected)

    def test_known_address(self):
        seller = dict(SELLER, addresses=["10 Main St., Ottawa, ON K1A 0B1"])
        for number, route, postal, status in [
            ("10", "Main Street", "K1A0B1", "matched"), ("11", "Main St", "K1A0B1", "unmatched"),
            ("10", "Main St", "K1B0B1", "unmatched"), ("10", "Bank St", "K1A0B1", "unmatched"),
            ("", "", "K1A0B1", "unmatched"),
        ]:
            place = candidate(street_number=number, route=route, postal_code=postal)
            self.assertEqual(match_candidate(seller, [place], INVENTORY)[0], status)


class NameAndAddressTests(unittest.TestCase):
    def test_name_classes(self):
        for suffix in ("Inc.", "Incorporated", "Ltd", "Limited", "Corp.", "Corporation"):
            self.assertEqual(classify_name("Local Cafe", "Local Cafe " + suffix), "normalized_equivalent")
        for left, right, expected in [
            ("Dreamland Cafe", "Dreamland Café", "normalized_equivalent"),
            ("Local Cafe", "LOCAL-CAFE", "exact"),
            ("Gold", "Golden Ottawa", "conflict"),
            ("Local Corp Grill", "Local Grill", "conflict"),
            ("Golden Fries", "Golden Burger", "conflict"),
            ("North Local Cafe West", "Local Cafe", "extended"),
        ]:
            self.assertEqual(classify_name(left, right), expected)

    def test_diagnostic_cases(self):
        for name, display, address, locality, number, route, postal, unit in [
            ("Food Express", "Food Express Inc. Greely", "1319 Meadow Dr, Greely K4P 1N3",
             "Greely", "1319", "Meadow Drive", "K4P 1N3", ""),
            ("Golden Fries", "Golden Fries Ottawa", "6505 Jeanne-d'Arc Blvd. N, Ottawa K1C 2R1",
             "Ottawa", "6505", "Jeanne-d'Arc Boulevard N", "K1C 2R1", ""),
            ("Ottawa Shawarma", "Ottawa Shawarma (Clyde)", "1383 Clyde Ave. Unit 1, Ottawa K2G 3H7",
             "Ottawa", "1383", "Clyde Avenue", "K2G 3H7", "Unit 1"),
        ]:
            with self.subTest(name=name):
                seller = dict(SELLER, name=name, addresses=[address])
                if locality == "Greely":
                    seller["location_id"] = "ca_on_ottawa_greely"
                place = candidate(name=display, locality=locality, administrative_area_level_1="ON",
                                  street_number=number, route=route, postal_code=postal, subpremise=unit)
                reports = []
                self.assertEqual(match_candidate(seller, [place], INVENTORY, diagnostics=reports)[0], "matched")
                self.assertEqual(reports[0]["name_match"], "extended")
                self.assertTrue(reports[0]["strong_address_evidence"])
                if unit:
                    self.assertEqual(reports[0]["candidate_units"], ["1"])
                    self.assertEqual(reports[0]["seller_units"], ["1"])

    def test_extended_requires_complete_consistent_evidence(self):
        seller = dict(SELLER, addresses=["10 Main St. Ste. 12B, Ottawa K1A 0B1"])
        parts = dict(street_number="10", route="Main Street", postal_code="K1A0B1",
                     subpremise="Suite 12B", administrative_area_level_1="Ontario")
        display = "Local Cafe East"
        good = candidate(name=display, **parts)
        for key, conflict in [("street_number", "11"), ("route", "Bank St"), ("postal_code", "K1A0B2"),
                              ("subpremise", "#12A"), ("administrative_area_level_1", "Quebec")]:
            for value in ("", conflict):
                bad = candidate(name=display, **{**parts, key: value})
                self.assertEqual(match_candidate(seller, [bad], INVENTORY)[0], "unmatched", (key, value))
        for addresses in ([], ["10 Main Street"]):
            self.assertEqual(match_candidate(dict(seller, addresses=addresses), [good], INVENTORY)[0], "unmatched")
        other = candidate(name="Local Cafeteria", **parts)
        self.assertEqual(match_candidate(seller, [other], INVENTORY)[0], "unmatched")
        self.assertEqual(match_candidate(seller, [good, dict(good, id="two")], INVENTORY),
                         ("ambiguous", None, ["abc", "two"]))

    def test_unit_identifiers(self):
        for value in ("Unit 1", "unit 1", "Suite 1", "Ste. 1", "Apt 1", "#1", "1"):
            self.assertEqual(normalize_unit(value), "1")
        self.assertEqual(normalize_unit("Unit 12B"), "12b")


class DiagnosticTests(unittest.TestCase):
    def test_decisions_explain_missing_optional_and_conflicting_evidence(self):
        address = "10 Main St. unit 2, Ottawa, ON K1A 0B1"
        seller = dict(SELLER, addresses=[address])
        complete = candidate("ok", street_number="10", route="Main Street")
        conflict = candidate("wrong", name="Other", country="US", locality="Toronto",
                             administrative_area_level_1="Quebec", street_number="9",
                             route="Bank St", postal_code="K2A0B1", subpremise="3")
        places = [candidate(), conflict, complete]
        reports = []
        result = match_candidate(seller, places, INVENTORY, diagnostics=reports)
        self.assertEqual(result, match_candidate(seller, places, INVENTORY))
        self.assertEqual(result, ("ambiguous", None, ["abc", "ok"]))
        missing, wrong, good = reports
        self.assertEqual([r["compatible"] for r in reports], [False, False, True])
        self.assertEqual(good["normalized_seller_name"], good["normalized_candidate_name"])
        for field in ("street number", "street name"):
            self.assertIn((f"{field} [{address}]", False, "missing candidate data"), missing["checks"])
        for field in ("postal code", "unit"):
            self.assertIn((f"{field} [{address}]", True, "missing candidate data (optional)"), good["checks"])
        rejected = {field.split(" [")[0] for field, passed, detail in wrong["checks"]
                    if not passed and "conflict" in detail}
        self.assertEqual(rejected, {"name", "country", "province", "locality", "street number",
                                    "street name", "postal code", "unit"})

    def test_cli_uses_one_reserved_search_and_leaves_seller_files_intact(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, GOOGLE_PLACES_API_KEY="fixture-key"))
        self.enterContext(patch.object(pipeline, "load_inventories",
                                      return_value={"master_location_inventory.json": INVENTORY}))
        files = {pipeline.RESOLVED: json.dumps({"sellers": [SELLER]}).encode(),
                 pipeline.ENRICHED: b'{"prior_link":"saved"}'}
        for path, content in files.items():
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
        http = self.enterContext(patch.object(httpx, "request", return_value=httpx.Response(
            200, json={"places": [candidate(), candidate("other", name="Wrong")]})))
        args = ["debug-enrichment", "--seller-id", SELLER["seller_id"]]
        with redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(main(args), 0)
        for value in ("Local Cafe Ottawa Ontario Canada", "Google Maps", "RESTRICTED",
                      "Place ID: abc", "locality", "REJECT name", "Final match: matched abc",
                      "Returned candidates: 2", "Plausible candidates: 1", "Automatically eligible candidates: 1",
                      "Plausible candidate: yes", "Automatic linking eligible: no", "Hard conflicts: name"):
            self.assertIn(value, shown.getvalue())
        self.assertNotIn("fixture-key", shown.getvalue())
        self.assertEqual(http.call_args.kwargs["headers"]["X-Goog-FieldMask"], google.TEXT_SEARCH_FIELDS)
        self.assertEqual(get_usage("google_places", "text_search_pro"), 1)
        reserve_usage("google_places", "text_search_pro", 4499)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as blocked:
                main(args)
        self.assertEqual(blocked.exception.code, 1)
        self.assertIn("Local cutoff", error.getvalue())
        http.assert_called_once()
        for path, content in files.items():
            self.assertEqual(path.read_bytes(), content)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(pipeline, "load_inventories",
                                      return_value={"master_location_inventory.json": INVENTORY}))
        self.enterContext(patch.dict(os.environ, GOOGLE_PLACES_API_KEY="fixture",
                                    FOURSQUARE_ENABLED="false", GEOAPIFY_ENABLED="false"))
        self.real_search = google.search_places
        self.search = self.enterContext(patch.object(google, "search_places", return_value=[candidate()]))
        self.data = {"sellers": [deepcopy(SELLER), dict(SELLER, seller_id="two")],
                     "unresolved_sellers": [{"name": None}]}
        pipeline.RESOLVED.parent.mkdir(parents=True)
        self.save_input()

    def save_input(self):
        pipeline.RESOLVED.write_text(json.dumps(self.data))

    def test_reuse_resume_rebuild_and_evidence(self):
        original = pipeline.RESOLVED.read_bytes()
        result = pipeline.run_enrichment_pipeline(limit=1)
        self.assertEqual(self.search.call_count, 1)
        self.assertEqual(result["sellers"][1]["enrichment"]["status"], "not_attempted")
        self.assertEqual(result["unresolved_sellers"], self.data["unresolved_sellers"])
        self.assertEqual(pipeline.RESOLVED.read_bytes(), original)
        self.assertNotIn("RESTRICTED", pipeline.ENRICHED.read_text())
        for expected, seller in zip(self.data["sellers"], result["sellers"]):
            self.assertEqual({k: v for k, v in seller.items() if k not in {"enrichment", "provider_results"}}, expected)
        pipeline.run_enrichment_pipeline()
        pipeline.run_enrichment_pipeline()
        self.assertEqual(self.search.call_count, 2)
        self.data["sellers"].pop()
        self.data["sellers"][0]["addresses"] = ["10 Bank St"]
        self.save_input()
        result = pipeline.run_enrichment_pipeline()
        [seller] = result["sellers"]
        self.assertEqual(seller["enrichment"]["status"], "unmatched")
        pipeline.run_enrichment_pipeline()
        self.assertEqual(self.search.call_count, 3)

    def test_failed_forced_refresh_preserves_link_and_stops(self):
        pipeline.run_enrichment_pipeline(limit=1)
        reserve_usage("google_places", "text_search_pro", 4500)
        self.search.side_effect = self.real_search
        with patch.dict(os.environ, GOOGLE_PLACES_API_KEY="fixture"), patch.object(httpx, "request") as http:
            result = pipeline.run_enrichment_pipeline(force=True)
            http.assert_not_called()
        first, second = result["sellers"]
        self.assertEqual(first["enrichment"]["external_id"], "abc")
        self.assertEqual(first["enrichment"]["last_attempt_status"], "quota_exhausted")
        self.assertEqual(second["enrichment"]["status"], "not_attempted")

    def test_target_and_retry_selection(self):
        self.data["sellers"].extend(dict(SELLER, seller_id=id_) for id_ in ("three", "four", "five"))
        self.save_input()
        self.search.side_effect = [[candidate()], [], [candidate(), candidate("b")], []]
        baseline = pipeline.run_enrichment_pipeline(limit=4)["sellers"]
        self.search.side_effect = None
        self.search.reset_mock()
        main(["enrich", "--seller-id", "one"])
        self.search.assert_not_called()
        main(["enrich", "--seller-id", "four", "--force"])
        self.search.assert_called_once()
        current = json.loads(pipeline.ENRICHED.read_text())["sellers"]
        self.assertEqual(current[:3], baseline[:3])
        self.assertEqual(current[4], baseline[4])
        self.assertEqual(current[3]["enrichment"]["status"], "matched")
        main(["enrich", "--retry-unmatched", "--limit", "1"])
        retried = json.loads(pipeline.ENRICHED.read_text())["sellers"]
        self.assertEqual(self.search.call_count, 2)
        self.assertEqual(retried[1]["enrichment"]["status"], "matched")
        self.assertEqual(retried[0], current[0])
        self.assertEqual(retried[2:], current[2:])
        main(["enrich", "--retry-unmatched"])
        self.assertEqual(self.search.call_count, 2)
        with self.assertRaisesRegex(ValueError, "Unknown resolved seller"):
            pipeline.run_enrichment_pipeline(seller_id="absent")
        with self.assertRaises(ValueError):
            pipeline.run_enrichment_pipeline(force=True, retry_unmatched=True)

    def test_interruption_and_live_details(self):
        self.search.side_effect = [[candidate()], KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            pipeline.run_enrichment_pipeline()
        before = pipeline.ENRICHED.read_bytes()
        with patch.dict(pipeline.PROVIDERS["google_places"], details=Mock(return_value={"rating": 4.1})):
            details = pipeline.PROVIDERS["google_places"]["details"]
            with redirect_stdout(io.StringIO()) as stream:
                pipeline.show_seller_details("one")
            self.assertIn("Google Maps", stream.getvalue())
            details.assert_called_once_with("abc")
            with self.assertRaises(ValueError):
                pipeline.show_seller_details("two")
        self.assertEqual(before, pipeline.ENRICHED.read_bytes())
        self.search.side_effect = None
        pipeline.run_enrichment_pipeline()
        self.assertEqual(self.search.call_count, 3)

    def test_reuse_probable_and_legacy_links(self):
        self.data["sellers"][0]["name"] = "Tomo"
        self.save_input()
        self.search.side_effect = [[candidate(name="TOMO Sushi", administrative_area_level_1="ON")], [candidate()]]
        data = pipeline.run_enrichment_pipeline()
        probable, legacy = [s["enrichment"] for s in data["sellers"]]
        self.assertEqual((probable["status"], probable["confidence"]), ("probable_match", "medium"))
        legacy.pop("confidence")
        data["sellers"][1].pop("provider_results")
        pipeline.ENRICHED.write_text(json.dumps(data))
        for params in ({}, {"retry_unmatched": True}):
            self.assertEqual([s["enrichment"] for s in pipeline.run_enrichment_pipeline(**params)["sellers"]],
                             [probable, legacy])
        self.assertEqual(self.search.call_count, 2)
        with patch.dict(pipeline.PROVIDERS["google_places"], details=Mock(return_value={})), redirect_stdout(io.StringIO()) as output:
            pipeline.show_seller_details("one")
        self.assertIn("probable_match (provisional)", output.getvalue())


class PhaseElevenMatchTests(unittest.TestCase):
    def test_extensions_are_directional_distinctive_and_geographically_supported(self):
        for name, display in [("Trofi", "Trofí Restaurant"), ("Heartbreakers", "Heartbreakers Pizza - Parkdale Ave"),
                              ("Tomo", "TOMO Sushi and Steak"), ("Pelican Seafood Market", "Pelican Seafood Market & Grill")]:
            seller = dict(SELLER, name=name)
            place = candidate(name=display, administrative_area_level_1="ON")
            self.assertEqual(match_candidate(seller, [place, place], INVENTORY), ("probable_match", "abc", []))
            self.assertEqual(match_candidate(seller, [place, dict(place, id="branch")], INVENTORY),
                             ("ambiguous", None, ["abc", "branch"]))
            self.assertEqual(match_candidate(dict(SELLER, name=display), [candidate(name=name)], INVENTORY)[0],
                             "unmatched")
        for name, display in [("Pizza", "Pizza Palace"), ("Ottawa Grill", "Ottawa Grill East"),
                              ("Gold", "Golden Kitchen")]:
            self.assertEqual(match_candidate(dict(SELLER, name=name),
                             [candidate(name=display, administrative_area_level_1="ON")], INVENTORY)[0], "unmatched")
        for field, value in [("country", "US"), ("locality", "Toronto"), ("administrative_area_level_1", "QC")]:
            place = candidate(name="Trofí Restaurant", **{field: value})
            self.assertEqual(match_candidate(dict(SELLER, name="Trofi"), [place], INVENTORY)[0], "unmatched")

    def test_venue_and_equivalent_address(self):
        seller = dict(SELLER, name="Sik Fan Lah", addresses=["Parkdale Market"])
        place = candidate(name=seller["name"], administrative_area_level_1="ON",
                          street_number="10", route="Main Street", postal_code="K1A0B1")
        reports = []
        self.assertEqual(match_candidate(seller, [place], INVENTORY, diagnostics=reports)[0], "probable_match")
        self.assertFalse(reports[0]["strong_address_evidence"])
        self.assertEqual(reports[0]["address_evidence_type"], ["named venue"])
        for address in ["Parkdale Market, K1A 0B2", "Parkdale Market, 11 Main Street", "Unknown Street"]:
            self.assertEqual(match_candidate(dict(seller, addresses=[address]), [place], INVENTORY)[0], "unmatched")
        seller = dict(SELLER, name="Sear and Fry", addresses=["10 Main St, K1A 0B1"])
        place["displayName"]["text"] = "Sear & Fry"
        self.assertEqual(pipeline.decide_candidate(seller, [place], INVENTORY), ("matched", "abc", [], "high"))

    def test_compound_and_branch_ambiguity(self):
        seller = dict(SELLER, name="Town/Citizen")
        places = [candidate("a", "Town"), candidate("b", "Citizen")]
        self.assertEqual(match_candidate(seller, places[::-1], INVENTORY), ("ambiguous", None, ["a", "b"]))
        self.assertEqual(match_candidate(seller, places[:1], INVENTORY)[0], "unmatched")
        self.assertEqual(match_candidate(seller, [candidate(name="Town/Citizen")], INVENTORY)[0], "matched")
        seller = dict(SELLER, name="Vietnamese Pho House")
        places = [candidate(k, seller["name"]) for k in ("a", "b")]
        self.assertEqual(match_candidate(seller, places, INVENTORY), ("ambiguous", None, ["a", "b"]))
        branches = [candidate(k, f"Vietnamese Pho House - {k}", administrative_area_level_1="ON")
                    for k in ("East", "West")]
        self.assertEqual(match_candidate(seller, branches, INVENTORY), ("ambiguous", None, ["East", "West"]))
        self.assertEqual(match_candidate(seller, branches[:1], INVENTORY)[0], "unmatched")

    def test_generic_extensions_are_plausible_regardless_of_branch_format(self):
        seller = dict(SELLER, name="Noodle House")
        branches = [candidate(k, f"Family Noodle House ({k})", administrative_area_level_1="ON")
                    for k in ("North", "East", "South")]
        rejected = [candidate("other", "Other Kitchen"), candidate("wrong-city", "Family Noodle House",
                    locality="Toronto", administrative_area_level_1="ON")]
        reports = []
        self.assertEqual(pipeline.decide_candidate(seller, branches + rejected, INVENTORY, diagnostics=reports),
                         ("ambiguous", None, ["East", "North", "South"], None))
        for report in reports[:3]:
            self.assertTrue(report["plausible"])
            self.assertFalse(report["compatible"])
            self.assertEqual(report["hard_conflicts"], [])
            self.assertIn("distinctive name", report["insufficient_evidence"])
        self.assertFalse(any(report["plausible"] for report in reports[3:]))
        self.assertEqual(pipeline.decide_candidate(seller, [branches[0]] * 2 + rejected, INVENTORY),
                         ("unmatched", None, ["North"], None))

    def test_review_candidate_competes_with_an_eligible_probable_link(self):
        seller = dict(SELLER, name="Juniper", addresses=["10 Main St"])
        first = candidate("east", "Juniper East", street_number="10", route="Main Street",
                          administrative_area_level_1="ON")
        second = candidate("west", "Juniper West", administrative_area_level_1="ON")
        self.assertEqual(pipeline.decide_candidate(seller, [first], INVENTORY),
                         ("probable_match", "east", [], "medium"))
        for places in ([first, second], [second, first]):
            self.assertEqual(pipeline.decide_candidate(seller, places, INVENTORY),
                             ("ambiguous", None, ["east", "west"], None))

    def test_explicit_conflicts_and_reverse_extensions_cannot_compete(self):
        seller = dict(SELLER, name="Amber House", addresses=["10 Main St Unit 2, K1A 0B1"])
        fields = dict(administrative_area_level_1="ON", street_number="10", route="Main St",
                      subpremise="2", postal_code="K1A 0B1")
        good = candidate("confirmed", "Amber House Cafe", **fields)
        bad = [candidate(k, "Family Amber House", **{**fields, k: value})
               for k, value in [("country", "US"), ("administrative_area_level_1", "QC"),
                                ("locality", "Toronto"), ("street_number", "11"), ("route", "Bank St"),
                                ("subpremise", "3"), ("postal_code", "K2A 0B1")]]
        bad.append(candidate("partial", "Amber", **fields))
        self.assertEqual(pipeline.decide_candidate(seller, bad, INVENTORY), ("unmatched", None, [], None))
        self.assertEqual(pipeline.decide_candidate(seller, [*bad, good], INVENTORY),
                         ("matched", "confirmed", [], "high"))

    def test_duplicate_with_missing_evidence_cannot_erase_a_known_conflict(self):
        seller = dict(SELLER, name="Noodle House", addresses=["10 Main St"])
        missing = candidate("same", "Noodle House", administrative_area_level_1="ON")
        wrong = candidate("same", "Noodle House", street_number="11", route="Main Street")
        for places in ([wrong, missing], [missing, wrong]):
            reports = []
            self.assertEqual(pipeline.decide_candidate(seller, places, INVENTORY, diagnostics=reports),
                             ("unmatched", None, [], None))
            self.assertFalse(any(r["plausible"] for r in reports))
