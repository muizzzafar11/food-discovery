import os
import unittest
from contextlib import chdir
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.core import api_usage as usage
from food_discovery.enrichment import geoapify as geo
from food_discovery.enrichment.candidate_mapper import map_geoapify_candidate
from food_discovery.enrichment.provider_http import PlacesError

CITY = dict(city="Ottawa", province="Ontario", country="Canada")


def features(*properties):
    return httpx.Response(200, json={"features": [
        {"properties": p, "geometry": {"type": "Point", "coordinates": [-75, 45]}} for p in properties]})


class GeoapifyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, GEOAPIFY_API_KEY="private-fixture", GEOAPIFY_ENABLED="true"))
        geo.city_boundary.cache_clear()
        self.addCleanup(geo.city_boundary.cache_clear)
        self.http = self.enterContext(patch.object(httpx, "request"))
        self.enterContext(patch.object(geo.time, "sleep"))

    def test_credit_budget_and_boundary_reuse(self):
        self.http.side_effect = [features(dict(place_id="boundary", result_type="city", city="Ottawa",
                                              state="Ontario", country="Canada")),
                                 features(dict(place_id="one", name="Amber", categories=["catering.cafe"]),
                                          dict(place_id="street", name="Main", categories=["building"])),
                                 features(), features(dict(place_id="one"))]
        usage.reserve_usage("geoapify", "credits", 2696)
        [row] = geo.search_places("Amber", CITY, ["cafe"])
        mapped = map_geoapify_candidate(row)
        self.assertEqual((mapped["longitude"], mapped["latitude"]), (-75, 45))
        self.assertEqual(mapped["address"]["route"], [])
        self.assertEqual(geo.search_places("Birch", CITY), [])
        self.assertEqual(geo.get_place_details("one"), {"place_id": "one"})
        self.assertEqual([c.args[1] for c in self.http.call_args_list], [geo.BASE + path for path in
                         ["/v1/geocode/search", "/v2/places", "/v2/places", "/v2/place-details"]])
        params = [c.kwargs["params"] for c in self.http.call_args_list]
        self.assertEqual(params[0]["text"], "Ottawa, Ontario, Canada")
        self.assertEqual(params[1]["categories"], "catering.cafe")
        self.assertEqual((params[1]["name"], params[1]["filter"], params[1]["limit"]), ("Amber", "place:boundary", 10))
        self.assertIn("commercial.marketplace", params[2]["categories"])
        self.assertEqual(params[3]["features"], "details")
        self.assertEqual(usage.get_usage("geoapify", "credits"), 2700)
        with self.assertRaisesRegex(PlacesError, "cutoff"):
            geo.get_place_details("one")
        self.assertEqual(self.http.call_count, 4)

    def test_unreliable_geography_errors_and_key_redaction(self):
        self.http.return_value = features(dict(place_id="x", result_type="city", city="Ottawa", state="Kansas", country="USA"))
        with self.assertRaisesRegex(PlacesError, "search area"):
            geo.search_places("Amber", CITY)
        self.assertEqual(self.http.call_count, 1)
        for response, kind in [(httpx.Response(429, text="private-fixture"), "rate_limit"),
                               (httpx.Response(200, json={"features": [{}]}), "malformed")]:
            self.http.return_value = response
            with self.assertRaises(PlacesError) as error:
                geo.get_place_details("one")
            self.assertEqual(error.exception.kind, kind)
            self.assertNotIn("private-fixture", str(error.exception))
        before = self.http.call_count
        with patch.dict(os.environ, GEOAPIFY_API_KEY=""), self.assertRaisesRegex(PlacesError, "GEOAPIFY_API_KEY"):
            geo.search_places("Amber", CITY)
        self.assertEqual(self.http.call_count, before)
