import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.collectors import apify
from food_discovery.collectors.social_config import source_provider
from food_discovery.pipelines.collection_pipeline import collect_youtube
from food_discovery.pipelines.processing_pipeline import process_source


class SocialTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"APIFY_API_TOKEN": "private-test-token"}, clear=True))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        now = datetime.now(UTC)
        self.data = {"monthlyUsageCycle": {"startAt": (now - timedelta(days=2)).isoformat(),
                                           "endAt": (now + timedelta(days=28)).isoformat()},
                     "limits": {"maxMonthlyUsageUsd": 12}, "current": {"monthlyUsageUsd": 0}}
        self.get = self.enterContext(patch.object(httpx, "get", side_effect=self.response))

    def response(self, url, **kwargs):
        self.assertEqual(url, "https://api.apify.com/v2/users/me/limits")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer private-test-token")
        return httpx.Response(200, json={"data": self.data})

    def reserve(self, source="instagram"):
        return apify.reserve_run(source, "synthetic/actor", "PAY_PER_EVENT", "0.01")

    def test_usage_thresholds(self):
        for usage, warning, exhausted in [(0, False, False), (2, False, False), (4, True, False),
                                          (5, True, True), (6, True, True)]:
            with self.subTest(usage=usage):
                self.data["current"]["monthlyUsageUsd"] = usage
                self.output.seek(0)
                self.output.truncate()
                self.assertEqual(apify.report(), 0)
                self.assertEqual("Budget warning:" in self.output.getvalue(), warning)
                self.assertEqual("APIFY MONTHLY BUDGET EXHAUSTED" in self.output.getvalue(), exhausted)
                if exhausted:
                    with self.assertRaises(ValueError):
                        self.reserve()

    def test_account_failures_and_stale(self):
        apify.report()
        for response in [httpx.Response(401), httpx.Response(403), httpx.Response(500),
                         httpx.Response(200, text="{"), httpx.Response(200, json={"data": {}})]:
            self.get.side_effect = None
            self.get.return_value = response
            with self.assertRaises(ValueError):
                self.reserve()
            self.assertEqual(apify.report(), 1)
        self.get.side_effect = httpx.ReadTimeout("private-test-token")
        with self.assertRaisesRegex(ValueError, "timeout"):
            self.reserve()
        self.assertIn("STALE", self.output.getvalue())
        self.assertNotIn("private-test-token", self.output.getvalue())
        self.assertEqual(apify.load()["runs"], {})

    def test_configuration(self):
        for env in [{"APIFY_API_TOKEN": ""}, {"APIFY_ENABLED": "false"},
                    {"INSTAGRAM_PROVIDER": "tiktokapi"}, {"INSTAGRAM_PROVIDER": "instaloader"},
                    {"INSTAGRAM_ENABLED": "false"},
                    {"INSTAGRAM_PROVIDER": "instaloader", "INSTALOADER_ENABLED": "true"}]:
            with patch.dict(os.environ, env), self.assertRaises(ValueError):
                self.reserve()
        with patch.dict(os.environ, TIKTOK_PROVIDER="instaloader"), self.assertRaises(ValueError):
            source_provider("tiktok")
        with self.assertRaises(ValueError):
            apify.reserve_run("tiktok", "actor", "PRICE_PER_DATASET_ITEM", 0)
        self.get.assert_not_called()

    def test_shared_concurrent_reservations(self):
        self.data["limits"]["maxMonthlyUsageUsd"] = 1
        self.data["current"]["monthlyUsageUsd"] = 0.8754321
        def attempt(source):
            try:
                return self.reserve(source)[1]["maxTotalChargeUsd"]
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            caps = list(pool.map(attempt, ["instagram", "tiktok"]))
        self.assertCountEqual(caps, [None, "0.1245679"])
        self.assertEqual(len(apify.load()["runs"]), 1)

    def test_settlement_and_rollover(self):
        key, _ = self.reserve()
        apify.reconcile(key, status="unknown")
        self.assertEqual(apify.balance(apify.load(), apify.account_usage())["pending"], Decimal(".25"))
        final = dict(status="FAILED", run_id="abc", results=1, charge="0.075")
        for _ in range(2):
            apify.reconcile(key, **final)
        self.assertEqual(apify.balance(apify.load(), apify.account_usage())["available"], Decimal("4.925"))
        self.data["current"]["monthlyUsageUsd"] = 1.075
        apify.reconcile(key, **final, posted=True)
        self.assertEqual(apify.balance(apify.load(), apify.account_usage())["available"], Decimal("3.925"))
        self.reserve("tiktok")
        self.data["monthlyUsageCycle"]["startAt"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        self.data["current"]["monthlyUsageUsd"] = 0
        apify.report()
        self.assertEqual(len(apify.load()["cycles"]), 2)
        self.assertEqual(apify.balance(apify.load(), apify.account_usage())["pending"], Decimal(".25"))

    def test_confirmed_charge_leaves_hold_only_with_run_level_billing_evidence(self):
        self.data["limits"]["maxMonthlyUsageUsd"] = 5
        self.data["current"]["monthlyUsageUsd"] = "0.000000517257"
        key, _ = apify.reserve_run("instagram", "synthetic/actor", "PAY_PER_EVENT", 0,
                                  actor_id="Actor", actor_input={"hashtags": ["food"]})
        apify.reconcile(key, status="SUCCEEDED", run_id="Instagram", charge="0.026", results=10)
        row = apify.load()["runs"][key]
        run = dict(status="SUCCEEDED", finishedAt=row["timestamp"],
                   pricingInfo={"pricingModel": "PAY_PER_EVENT"}, usageTotalUsd="0.026",
                   chargedEventCounts={"result": 10}, accountedChargedEventCounts={"result": 10},
                   eventUsage={"result": {"eventTotalUsd": "0.026"}})
        with patch.object(apify, "get_run", return_value=run):
            apify.report()
            self.assertFalse(apify.load()["runs"][key]["posted"])
            self.assertIn("available USD 4.973999482743", self.output.getvalue())
            self.data["current"]["monthlyUsageUsd"] = "0.026013118952"
            run["accountedChargedEventCounts"]["result"] = 7
            apify.report()
            self.assertFalse(apify.load()["runs"][key]["posted"])
            self.assertIn("available USD 4.947986881048", self.output.getvalue())
            run["accountedChargedEventCounts"]["result"] = 10
            for _ in range(2):
                apify.report()
                self.assertTrue(apify.load()["runs"][key]["posted"])
                self.assertIn("available USD 4.973986881048", self.output.getvalue())

    def test_external_activity_and_rollover_keep_unverified_holds(self):
        key, _ = apify.reserve_run("tiktok", "synthetic/actor", "PAY_PER_EVENT", 0,
                                  actor_id="Actor", actor_input={"hashtags": ["food"]})
        pending, _ = self.reserve()
        apify.reconcile(key, status="FAILED", run_id="Tiktok", charge="0.06")
        apify.reconcile(pending, status="unknown")
        before = apify.load()["runs"][key]
        self.data["current"]["monthlyUsageUsd"] = "0.80"
        run = dict(status="FAILED", finishedAt=before["timestamp"], pricingInfo={"pricingModel": "PAY_PER_EVENT"},
                   usageTotalUsd="0.06", chargedEventCounts={"result": 1}, accountedChargedEventCounts={},
                   eventUsage={"result": {"eventTotalUsd": "0.06"}})
        with patch.object(apify, "get_run", return_value=run):
            apify.report()
            self.assertFalse(apify.load()["runs"][key]["posted"])
            old_start = datetime.fromisoformat(self.data["monthlyUsageCycle"]["startAt"])
            self.data["monthlyUsageCycle"]["startAt"] = (old_start + timedelta(hours=1)).isoformat()
            self.data["current"]["monthlyUsageUsd"] = 0
            apify.report()
            self.assertIn("Previous-cycle holds: 2", self.output.getvalue())
            run["accountedChargedEventCounts"] = {"result": 1}
            apify.report()
            ledger = apify.load()
            funds = apify.balance(ledger, apify.latest_snapshot(ledger))
            self.assertEqual(funds["unposted"], 0)
            self.assertEqual(funds["pending"], Decimal(".25"))

    def test_cached_preview_never_writes_or_calls_provider(self):
        apify.report()
        original = apify.LEDGER.read_bytes()
        self.get.reset_mock()
        self.assertEqual(apify.report(cached_only=True), 0)
        self.assertEqual(apify.LEDGER.read_bytes(), original)
        self.get.assert_not_called()

    def test_bad_currency_cycle_and_minimum(self):
        for invalid in [None, -1, "NaN", {}, True]:
            self.data["current"]["monthlyUsageUsd"] = invalid
            with self.assertRaises(ValueError):
                self.reserve()
        self.data["current"]["monthlyUsageUsd"] = 4.999
        with self.assertRaises(ValueError):
            self.reserve()
        self.data["monthlyUsageCycle"]["endAt"] = "2000-01-01T00:00:00Z"
        with self.assertRaises(ValueError):
            self.reserve()

    def test_youtube_and_source_scoped_files(self):
        with patch("food_discovery.pipelines.collection_pipeline.search_youtube", return_value=[]), \
                patch("food_discovery.pipelines.collection_pipeline.get_video_details", return_value=[]) as details:
            self.assertEqual(collect_youtube(["food"]), [])
            details.assert_called_once_with([])
        Path("data/raw").mkdir(parents=True)
        for source in ("instagram", "tiktok"):
            record = dict(source=source, source_id="001", provider="apify", title="Food", description="", author="")
            artifact = dict(source=source, videos=[record], collected_at="now")
            Path(f"data/raw/{source}.json").write_text(json.dumps(artifact))
            with patch("food_discovery.pipelines.processing_pipeline.load_inventories"), \
                    patch("food_discovery.pipelines.processing_pipeline.check_relevance", return_value={}):
                process_source(source)
        for source in ("instagram", "tiktok"):
            row = json.loads(Path(f"data/processed/{source}.json").read_text())["videos"][0]
            self.assertEqual((row["source"], row["source_id"], row["provider"]), (source, "001", "apify"))
