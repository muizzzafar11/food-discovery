import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from unittest.mock import patch

from food_discovery.core import api_usage as api

OP = ("google_places", "text_search_pro")


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))

    def test_reservations_and_cutoff(self):
        self.assertEqual(api.load_usage(), {})
        self.assertTrue(api.reserve_usage(*OP, 4499))
        self.assertEqual(api.get_remaining_usage(*OP), 1)
        self.assertTrue(api.reserve_usage(*OP))
        before = api.USAGE_PATH.read_bytes()
        self.assertFalse(api.reserve_usage(*OP))
        self.assertEqual(api.USAGE_PATH.read_bytes(), before)
        self.assertEqual(api.get_usage(*OP), 4500)
        for units in (0, -1, True, 1.2):
            with self.assertRaises(ValueError):
                api.reserve_usage(*OP, units)
        for pair in [("unknown", OP[1]), (OP[0], "unknown")]:
            with self.assertRaises(ValueError):
                api.reserve_usage(*pair)

    def test_pacific_period_boundary(self):
        with patch.object(api, "datetime") as clock:
            for hour, month, day in [(6, "2026-06", "2026-06-30"), (7, "2026-07", "2026-07-01")]:
                clock.now.side_effect = lambda tz: datetime(2026, 7, 1, hour, tzinfo=UTC).astimezone(tz)
                self.assertEqual(api.get_period_key("monthly"), month)
                self.assertEqual(api.get_period_key("daily"), day)

    def test_corrupt_ledger_fails_closed(self):
        api.reserve_usage(*OP)
        for bad in ["{", "[]", '{"google_places":{}, "google_places":{}}', '{"google_places":[]}', *[
            json.dumps({OP[0]: {"2026-12": {OP[1]: n}}}) for n in (-1, True, 1.5)
        ]]:
            api.USAGE_PATH.write_text(bad)
            with self.assertRaises(ValueError):
                api.reserve_usage(*OP)
            self.assertEqual(api.USAGE_PATH.read_text(), bad)

    def test_competing_reservations(self):
        api.reserve_usage(*OP, 4480)
        with ThreadPoolExecutor(max_workers=8) as pool:
            accepted = list(pool.map(lambda _: api.reserve_usage(*OP), range(40)))
        self.assertEqual(sum(accepted), 20)
        self.assertEqual(api.get_usage(*OP), 4500)

    def test_shared_windows_are_independent_of_pacific_month_and_midnight(self):
        api.reserve_usage(*OP, 3)
        google = api.load_usage()["google_places"]
        # Real datetime parsing remains active while the current UTC time advances.
        class Clock(datetime):
            instant = datetime(2026, 6, 30, 23, 59, tzinfo=UTC)
            @classmethod
            def now(cls, tz):
                return cls.instant.astimezone(tz)
        with patch.object(api, "datetime", Clock):
            self.assertTrue(api.reserve_usage("foursquare", "pro", 450))
            self.assertTrue(api.reserve_usage("geoapify", "credits", 2700))
            Clock.instant = datetime(2026, 7, 1, 1, tzinfo=UTC)
            self.assertFalse(api.reserve_usage("geoapify", "credits"))
            self.assertFalse(api.reserve_usage("foursquare", "pro"))
            Clock.instant = datetime(2026, 7, 2, 2, tzinfo=UTC)
            self.assertTrue(api.reserve_usage("geoapify", "credits"))
            self.assertFalse(api.reserve_usage("foursquare", "pro"))
            Clock.instant = datetime(2026, 8, 2, 2, tzinfo=UTC)
            self.assertTrue(api.reserve_usage("foursquare", "pro"))
        self.assertEqual(api.load_usage()["google_places"], google)
