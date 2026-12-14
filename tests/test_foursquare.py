import os
import unittest
from contextlib import chdir
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.core import api_usage as usage
from food_discovery.enrichment import foursquare as fsq
from food_discovery.enrichment.candidate_mapper import map_foursquare_candidate
from food_discovery.enrichment.provider_http import PlacesError


class FoursquareTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, FOURSQUARE_API_KEY="private-fixture", FOURSQUARE_ENABLED="true"))
        self.http = self.enterContext(patch.object(httpx, "request"))

    def test_shared_reservation_and_request_shape(self):
        row = dict(fsq_place_id="one", name="Amber", location=dict(address="12 Main St Unit 5",
                   locality="Example", region="ON", country="CA"))
        def respond(method, url, *, params, headers, timeout):
            self.assertEqual(method, "GET")
            self.assertEqual(headers["Authorization"], "Bearer private-fixture")
            self.assertEqual(headers["X-Places-Api-Version"], "2025-06-17")
            self.assertEqual(set(params["fields"].split(",")),
                             {"fsq_place_id", "name", "latitude", "longitude", "location", "categories"})
            if url.endswith("/search"):
                self.assertEqual(url, fsq.BASE + "/search")
                self.assertEqual((params["query"], params["near"], params["limit"]), ("Amber", "Example, ON", 10))
                self.assertEqual(usage.get_usage("foursquare", "pro"), 449)
                return httpx.Response(200, json={"results": [row]})
            self.assertEqual(url, fsq.BASE + "/one")
            self.assertEqual(usage.get_usage("foursquare", "pro"), 450)
            return httpx.Response(200, json=row)
        self.http.side_effect = respond
        usage.reserve_usage("foursquare", "pro", 448)
        [place] = fsq.search_places("Amber", "Example, ON")
        mapped = map_foursquare_candidate(place)
        self.assertEqual(mapped["external_id"], "one")
        self.assertEqual(mapped["address"]["subpremise"], ["Unit 5"])
        self.assertEqual(mapped["address"]["street_number"], ["12"])
        self.assertIsNone(mapped["latitude"])
        self.assertEqual(fsq.get_place_details("one"), row)
        with self.assertRaisesRegex(PlacesError, "cutoff"):
            fsq.search_places("Amber", "Example")
        self.assertEqual(self.http.call_count, 2)

    def test_errors_and_empty_results(self):
        for code, body, kind in [(401, {}, "authentication"), (402, {}, "billing"), (429, {}, "rate_limit"),
                                 (429, {"error": "quota reached"}, "quota"), (500, {}, "server"),
                                 (200, {"results": [{}]}, "malformed")]:
            self.http.return_value = httpx.Response(code, json=body)
            with self.assertRaises(PlacesError) as error:
                fsq.search_places("Amber", "Example")
            self.assertEqual(error.exception.kind, kind)
        self.http.return_value = httpx.Response(200, json={"results": []})
        self.assertEqual(fsq.search_places("Amber", "Example"), [])
        self.http.side_effect = httpx.ReadTimeout("private-fixture")
        with self.assertRaisesRegex(PlacesError, "timed out") as error:
            fsq.search_places("Amber", "Example")
        self.assertNotIn("private-fixture", str(error.exception))
        self.assertEqual(usage.get_usage("foursquare", "pro"), self.http.call_count)
        self.http.reset_mock()
        with patch.dict(os.environ, FOURSQUARE_API_KEY=""), self.assertRaisesRegex(PlacesError, "FOURSQUARE_API_KEY"):
            fsq.search_places("Amber", "Example")
        with patch.dict(os.environ, FOURSQUARE_ENABLED="false"), self.assertRaisesRegex(PlacesError, "ENABLED"):
            fsq.get_place_details("one")
        self.http.assert_not_called()
