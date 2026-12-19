import copy
import io
import os
import unittest
from contextlib import chdir, redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.cli import main
from food_discovery.collectors import apify
from food_discovery.collectors.social_media import tiktok
from food_discovery.core.api_usage import write_json_atomic

REEL_INPUT = dict(username=["123"], resultsLimit=10, includeSharesCount=False, includeTranscript=False,
                  includeDownloadedVideo=False)
REEL_RATES = {"actor-start": "0.001", "reel": "0.0026", "shares-count": "0.007",
              "transcript": "0.048", "video-download": "0.02"}
TIKTOK_RATES = {"actor-start": "0.001", "result": "0.0037", "filter-applied": "0.0013",
                "popularity-filter-applied": "0.0013", "follower-dataset-item": "0.004",
                "mobile-filter-sorting-applied": "0.0013", "video-download": "0.0013",
                "comment-dataset-item": "0.00125", "scrape-as-in-country": "0.0013",
                "transcription-minute": "0.048", "ai-video-description": "0.0013", "ai-video-summary": "0.0013"}


def pricing(rates, start, minimum, primary):
    return dict(startedAt=start, pricingModel="PAY_PER_EVENT", minimalMaxTotalChargeUsd=minimum,
                pricingPerEvent=dict(actorChargeEvents={
                    name: dict(eventTieredPricingUsd={"FREE": {"tieredEventPriceUsd": rate}},
                               isPrimaryEvent=name == primary)
                    for name, rate in rates.items()
                }))


def tiktok_run(timestamp):
    counts = dict.fromkeys(TIKTOK_RATES, 0)
    counts.update(result=10, **{"actor-start": 1})
    costs = dict.fromkeys(counts, "0")
    costs.update(result="0.037000000000000005", **{"actor-start": "0.001"})
    return dict(id="TikTokRun", actId="TikTokActor", status="SUCCEEDED", finishedAt=timestamp,
                pricingInfo=dict(pricingModel="PAY_PER_EVENT", startedAt="2026-08-18T07:19:07.761Z"),
                chargedEventCounts=counts, accountedChargedEventCounts=dict(counts),
                usageTotalUsd="0.038000000000000006",
                eventUsage={name: {"eventTotalUsd": value} for name, value in costs.items()})


class ApifyDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"APIFY_API_TOKEN": "test-secret", "APIFY_MAX_RUN_COST_USD": "0.25"},
                                     clear=True))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.now = datetime.now(UTC)
        self.start = (self.now - timedelta(days=1)).isoformat()
        self.end = (self.now + timedelta(days=2)).isoformat()
        self.timestamp = self.now.isoformat()
        self.snapshot = dict(start=self.start, end=self.end, synced=self.timestamp, usage="0.06403", limit="5")
        self.run = tiktok_run(self.timestamp)
        self.row = dict(actor=apify.TIKTOK_ACTOR, actor_id="TikTokActor", run_id="TikTokRun", provider="apify",
                        source="tiktok", cycle=self.start, timestamp=self.timestamp, charge="0.038000000001",
                        reserved="0.5", status="SUCCEEDED", posted=False)
        self.pricing = pricing(REEL_RATES, self.start, "0.0073", "reel")
        self.actor = dict(id="ReelsActor", pricingInfos=[self.pricing])
        self.ledger = dict(runs={"run": self.row}, cycles={self.start: self.snapshot})
        self.enterContext(patch("httpx.post", side_effect=AssertionError("Unexpected Actor dispatch")))

    def test_reel_pricing_and_optional_inputs(self):
        with patch.object(apify, "request", return_value=httpx.Response(200, json=dict(data=self.actor))):
            self.assertEqual(apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, REEL_INPUT),
                             ("ReelsActor", Decimal("0.0073")))
            for flag in ("includeSharesCount", "includeTranscript", "includeDownloadedVideo"):
                with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "paid add-ons enabled"):
                    apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, dict(REEL_INPUT, **{flag: True}))
            with self.assertRaisesRegex(ValueError, "disabled state unverified"):
                apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, {"username": ["123"]})
            self.pricing["pricingPerEvent"]["actorChargeEvents"]["mystery"] = {"eventPriceUsd": "0.001"}
        with patch.object(apify, "request", return_value=httpx.Response(200, json=dict(data=self.actor))):
            with self.assertRaisesRegex(ValueError, "unexpected charge events: mystery"):
                apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, REEL_INPUT)

    def test_pricing_versions_and_models(self):
        history = self.actor["pricingInfos"]
        future = dict(startedAt=self.end, pricingModel="PRICE_PER_DATASET_ITEM")
        earlier = dict(startedAt=(self.now - timedelta(days=2)).isoformat(), pricingModel="PRICE_PER_DATASET_ITEM")
        history[:] = [future, self.pricing, earlier]
        for rows, expected in ((history[:], None), ([future], "No unique effective"),
                               ([self.pricing, self.pricing], "No unique effective"),
                               ([], "Missing Actor pricing history"), ([earlier], "PAY_PER_EVENT")):
            self.actor["pricingInfos"] = rows
            with patch.object(apify, "request", return_value=httpx.Response(200, json=dict(data=self.actor))):
                if expected:
                    with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                        apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, REEL_INPUT)
                else:
                    self.assertEqual(apify.verify_actor_pricing(apify.INSTAGRAM_REEL_ACTOR, REEL_INPUT)[1],
                                     Decimal("0.0073"))

    def test_tiktok_paid_search_and_creator_options(self):
        active = pricing(TIKTOK_RATES, self.start, "0.5", "result")
        for options in (tiktok.actor_input(hashtag="food"), tiktok.actor_input(query="food"),
                        dict(tiktok.METADATA_OPTIONS, profiles=["123"], profileSorting="latest", excludePinnedPosts=True)):
            self.assertEqual(apify.pricing_minimum(apify.TIKTOK_ACTOR, {}, active, options), Decimal("0.5"))
        for flag, value in (("videoSearchDateFilter", "PAST_WEEK"), ("videoSearchSorting", "LATEST"),
                            ("proxyCountryCode", "CA"), ("aiVideoDescription", True)):
            options = dict(tiktok.actor_input(query="food"), **{flag: value})
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "paid add-ons enabled"):
                apify.pricing_minimum(apify.TIKTOK_ACTOR, {}, active, options)

    def test_observed_tiktok_counts_and_precision(self):
        self.assertIsNone(apify.accounting_issue(self.row, self.snapshot, self.run))
        del self.run["chargedEventCounts"]["video-download"]
        del self.run["eventUsage"]["transcription-minute"]
        self.assertIsNone(apify.accounting_issue(self.row, self.snapshot, self.run))
        self.run["usageTotalUsd"] = "0.038"
        self.assertIn("Monetary discrepancy", apify.accounting_issue(self.row, self.snapshot, self.run))
        self.run["usageTotalUsd"] = "0.038000000001"
        self.assertIsNone(apify.accounting_issue(self.row, self.snapshot, self.run))
        self.run["eventUsage"]["video-download"]["eventTotalUsd"] = "0.000000000000000001"
        self.assertIn("Nonzero event cost", apify.accounting_issue(self.row, self.snapshot, self.run))

    def test_incomplete_or_disputed_billing_evidence(self):
        examples = [
            ({"accountedChargedEventCounts": None}, "Missing or invalid"),
            ({"chargedEventCounts": {"result": -1}}, "Missing or invalid"),
            ({"accountedChargedEventCounts": {"result": 10}}, "Partial"),
            ({"eventUsage": {"result": {"eventTotalUsd": "0.037"}}}, "Missing event cost"),
            ({"usageTotalUsd": "0.039"}, "Monetary discrepancy"),
            ({"finishedAt": self.end.replace("+00:00", "")}, "invalid run"),
            ({"finishedAt": self.start}, "outside the recorded"),
        ]
        for values, issue in examples:
            with self.subTest(values=values):
                self.assertIn(issue, apify.accounting_issue(self.row, self.snapshot, dict(self.run, **values)))

    def test_delayed_account_posting(self):
        self.ledger["runs"]["instagram"] = dict(self.row, run_id="InstagramRun", actor_id="InstagramActor",
                                                 charge="0.026", posted=True)
        self.ledger["runs"]["uncertain"] = dict(self.row, run_id="UncertainRun", charge="0.003")
        self.ledger["runs"]["pending"] = dict(self.row, run_id=None, charge=None, reserved="0.25")
        other = dict(self.run, accountedChargedEventCounts=None)
        ledger = copy.deepcopy(self.ledger)
        with patch.object(apify, "get_run", side_effect=lambda run_id, _: self.run if run_id == "TikTokRun" else other):
            with patch.object(apify, "verify_snapshot", return_value=dict(self.snapshot, usage="0.064")):
                apify.sync_accounting(ledger)
                self.assertFalse(ledger["runs"]["run"]["posted"])
            with patch.object(apify, "verify_snapshot", return_value=self.snapshot):
                for _ in range(2):
                    apify.sync_accounting(ledger)
                    self.assertEqual(apify.balance(ledger, self.snapshot)["unposted"], Decimal("0.003"))
                    self.assertEqual(apify.balance(ledger, self.snapshot)["pending"], Decimal("0.25"))
        self.assertTrue(ledger["runs"]["run"]["posted"])
        self.assertEqual(ledger["runs"]["run"]["charge"], "0.038000000001")
        self.assertFalse(ledger["runs"]["uncertain"]["posted"])

    def test_read_only_cli(self):
        write_json_atomic(apify.LEDGER, self.ledger)
        before = apify.LEDGER.read_bytes()
        def get(url, **kwargs):
            if url.endswith("/actor-runs/TikTokRun"):
                return httpx.Response(200, json=dict(data=self.run))
            if url.endswith("/actors/apify~instagram-reel-scraper"):
                return httpx.Response(200, json=dict(data=self.actor))
            self.fail("Unexpected Apify GET")
        with patch("httpx.get", side_effect=get), patch.object(apify, "verify_snapshot", return_value=self.snapshot):
            self.assertEqual(main(["debug-apify", "--actor", apify.INSTAGRAM_REEL_ACTOR]), 0)
            self.assertEqual(main(["debug-apify", "--run-id", "TikTokRun"]), 0)
        self.assertEqual(apify.LEDGER.read_bytes(), before)
        self.assertFalse(apify.LEDGER.with_suffix(".lock").exists())
        output = self.stdout.getvalue()
        for text in ("effective minimum USD 0.0073", "shares-count | optional disabled", "startup",
                     "0.038000000000000006", "eligible for automatic reconciliation"):
            self.assertIn(text, output)
        self.assertNotIn("test-secret", output)


    def test_inspection_reports_error_structure_without_mutating_reservation(self):
        self.row.update(source="instagram", actor=apify.INSTAGRAM_REEL_ACTOR, actor_id="ReelsActor",
                        run_id="CompletedRun", input=REEL_INPUT, posted=True)
        write_json_atomic(apify.LEDGER, self.ledger)
        before = apify.LEDGER.read_bytes()
        data = dict(id="CompletedRun", actId="ReelsActor", status="SUCCEEDED", defaultDatasetId="SavedDataset")
        record = dict(url="https://www.instagram.com/123/", inputUrl="https://www.instagram.com/123/",
                      error="no_items", errorDescription="Empty or private data for provided input",
                      requestErrorMessages=["secret signed URL"])
        with patch.object(apify, "get_run", return_value=data) as get, \
                patch.object(apify, "dataset_items", return_value=[record]) as dataset, \
                patch.object(apify, "reconcile", side_effect=AssertionError("ledger write")):
            self.assertEqual(main(["debug-apify", "--run-id", "CompletedRun", "--inspect-results"]), 0)
        dataset.assert_called_once()
        self.assertEqual(dataset.call_args.args, ("SavedDataset",))
        get.assert_called_once_with("CompletedRun", "ReelsActor")
        self.assertEqual(apify.LEDGER.read_bytes(), before)
        self.assertFalse(apify.LEDGER.with_suffix(".lock").exists())
        output = self.stdout.getvalue()
        for expected in ("dataset SavedDataset", "provider error records 1", "numeric author ID",
                         "No content can be recovered", "errorDescription"):
            self.assertIn(expected, output)
        self.assertNotIn("secret signed URL", output)
        self.assertNotIn("https://www.instagram.com/123/", output)


    def test_general_actor_pricing_only_allows_reviewed_profile_reels(self):
        general = apify.INSTAGRAM_GENERAL_ACTOR
        inputs = dict(directUrls=["https://www.instagram.com/sample/"], resultsLimit=10, resultsType="reels")
        active = pricing({"result": "0.0027"}, self.start, "0.0027", "result")
        self.assertEqual(apify.pricing_minimum(general, {}, active, inputs), Decimal("0.0027"))
        with self.assertRaisesRegex(ValueError, "bounded profile Reel"):
            apify.pricing_minimum(general, {}, active, dict(inputs, addParentData=True))
        events = active["pricingPerEvent"]["actorChargeEvents"]
        events["unreviewed"] = dict(eventPriceUsd="0.001")
        with self.assertRaisesRegex(ValueError, "unexpected charge events"):
            apify.pricing_minimum(general, {}, active, inputs)
        del events["unreviewed"]
        self.actor["pricingInfos"] = [active]
        with patch.dict(os.environ, APIFY_MAX_RUN_COST_USD="0.001"), \
                patch.object(apify, "request", return_value=httpx.Response(200, json=dict(data=self.actor))), \
                patch.object(apify, "sync_accounting", return_value=self.snapshot):
            self.assertEqual(main(["debug-apify", "--actor", general]), 1)
            with self.assertRaisesRegex(apify.BudgetUnavailable, "Actor minimum USD 0.0027"):
                apify.start_run("instagram", general, inputs, creator_id="123")
        self.assertEqual(apify.load()["runs"], {})
        self.assertIn("configured cap USD 0.001", self.stdout.getvalue())
