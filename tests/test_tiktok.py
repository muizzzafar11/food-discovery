import io
import json
import os
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.cli import main
from food_discovery.collectors import apify
from food_discovery.collectors.social_media import tiktok
from food_discovery.pipelines.collection_pipeline import collect_apify
from food_discovery.pipelines.processing_pipeline import process_source

VIDEO_ID = 7533731959172861206
INVENTORY = Path(__file__).resolve().parents[1] / "inventory"


def video(video_id=VIDEO_ID, **extra):
    return dict(id=video_id, webVideoUrl=f"https://www.tiktok.com/@example/video/{video_id}", **extra)


class TikTokTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"APIFY_API_TOKEN": "mock",
                                                "FOOD_DISCOVERY_INVENTORY_DIR": str(INVENTORY)}, clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.now = datetime.now(UTC)
        self.account = dict(monthlyUsageCycle=dict(startAt=(self.now - timedelta(days=1)).isoformat(),
                                                  endAt=(self.now + timedelta(days=20)).isoformat()),
                            limits={"maxMonthlyUsageUsd": 5}, current={"monthlyUsageUsd": 0})
        self.pricing = dict(startedAt=(self.now - timedelta(days=2)).isoformat(), pricingModel="PAY_PER_EVENT",
                            minimalMaxTotalChargeUsd=0.5,
                            pricingPerEvent={"actorChargeEvents": {
                                "result": dict(isPrimaryEvent=True, eventPriceUsd=0.0037),
                                "actor-start": dict(eventPriceUsd=0.001),
                                "video-download": dict(eventPriceUsd=0.0013),
                            }})
        self.dataset = [video(text="Shawarma in Ottawa")]
        self.run = dict(id="RunTest", actId="Clockworks", status="SUCCEEDED",
                        defaultDatasetId="DataTest", usageTotalUsd=0.038)
        self.get = self.enterContext(patch.object(httpx, "get", side_effect=self.get_response))
        self.post = self.enterContext(patch.object(httpx, "post", return_value=httpx.Response(
            201, json={"data": {"id": "RunTest"}}
        )))
        self.enterContext(patch.object(apify, "sleep"))
        self.inputs = tiktok.actor_input(hashtag="ottawafood")

    def get_response(self, url, **kwargs):
        route = url.removeprefix(apify.API)
        if route == "/users/me/limits":
            data = self.account
        elif route == "/actors/clockworks~tiktok-scraper":
            data = {"id": "Clockworks", "pricingInfos": [self.pricing]}
        elif route == "/actor-runs/RunTest":
            data = self.run
        elif route == "/datasets/DataTest/items":
            self.assertIn("commentsDatasetUrl", kwargs["params"]["omit"])
            return httpx.Response(200, json=self.dataset, headers={
                "X-Apify-Pagination-Total": str(len(self.dataset)),
                "X-Apify-Pagination-Offset": "0", "X-Apify-Pagination-Count": str(len(self.dataset)),
            })
        else:
            self.fail(f"Unexpected request {route}")
        return httpx.Response(200, json={"data": data})

    def test_input_and_dry_runs(self):
        self.assertEqual(self.inputs["hashtags"], ["ottawafood"])
        self.assertEqual(self.inputs["resultsPerPage"], 10)
        self.assertEqual(self.inputs["commentsPerPost"], 0)
        self.assertFalse(self.inputs["shouldDownloadVideos"])
        self.assertEqual(tiktok.actor_input(query="shawarma Ottawa", limit=3)["searchSection"], "/video")
        for flags in (["--query", "shawarma Ottawa"], ["--hashtag", "ottawafood"]):
            self.assertEqual(main(["collect", "--source", "tiktok", "--dry-run", *flags]), 0)
        for fields in (dict(hashtag="x", query="y"), dict(hashtag="x", limit=0), dict(query=" ", limit=10),
                       dict(query="food", limit=1000001)):
            with self.assertRaises(ValueError):
                tiktok.actor_input(**fields)
        with self.assertRaises(SystemExit):
            main(["collect", "--source", "tiktok", "--query", "a", "--hashtag", "b"])
        self.get.assert_not_called()
        self.post.assert_not_called()
        self.assertFalse(Path("data").exists())

    def test_current_minimum_blocks_and_budget_is_shared(self):
        with self.assertRaisesRegex(ValueError, r"Actor minimum USD 0.5"):
            collect_apify("tiktok", self.inputs)
        self.assertFalse(apify.load()["runs"])
        self.pricing["minimalMaxTotalChargeUsd"] = 0.1
        self.account["current"]["monthlyUsageUsd"] = 4.7
        apify.reserve_run("instagram", "synthetic/instagram", "PAY_PER_EVENT", 0)
        with self.assertRaisesRegex(ValueError, r"permitted USD 0.05"):
            collect_apify("tiktok", self.inputs)
        self.post.assert_not_called()

    def test_configuration_gates(self):
        for env in ({"TIKTOK_ENABLED": "false"}, {"APIFY_ENABLED": "false"}, {"APIFY_API_TOKEN": ""}):
            with patch.dict(os.environ, env), self.assertRaises(ValueError):
                collect_apify("tiktok", self.inputs)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_successful_chargeable_flow_if_provider_minimum_fits(self):
        self.pricing["minimalMaxTotalChargeUsd"] = 0.01
        self.account["current"]["monthlyUsageUsd"] = 4.87
        self.assertEqual(collect_apify("tiktok", self.inputs), 0)
        self.assertEqual(self.post.call_args.kwargs["params"]["maxTotalChargeUsd"], "0.13")
        row, = apify.load()["runs"].values()
        self.assertEqual((row["charge"], row["results"], row["source"]), ("0.038", 1, "tiktok"))
        process_source("tiktok")
        processed = json.loads(Path("data/processed/tiktok.json").read_text())["videos"][0]
        self.assertEqual((processed["source_id"], processed["relevance"]["status"]), (str(VIDEO_ID), "relevant"))

    def test_failed_or_unknown_run_is_not_retried(self):
        self.pricing["minimalMaxTotalChargeUsd"] = 0.01
        self.run["status"] = "FAILED"
        self.dataset = []
        self.assertEqual(collect_apify("tiktok", self.inputs), 1)
        row, = apify.load()["runs"].values()
        self.assertEqual(row["charge"], "0.038")
        self.post.side_effect = httpx.ReadTimeout("mock")
        new_input = tiktok.actor_input(query="ice cream")
        with self.assertRaisesRegex(ValueError, "Run creation unverified"):
            collect_apify("tiktok", new_input)
        with self.assertRaisesRegex(ValueError, "already pending"):
            collect_apify("tiktok", new_input)
        self.assertEqual(self.post.call_count, 2)

    def test_metadata_and_atomic_merge(self):
        record = video(text="food", createTime=1754083665,
                       authorMeta={"id": VIDEO_ID, "name": "example", "avatar": "https://a.test/p?refresh_token=secret"},
                       isAd=False, locationMeta={"locationName": "Ottawa"})
        counts = tiktok.merge_videos([record, video(str(VIDEO_ID)), video(id_error=True), {"error": "missing"}],
                                     "RunTest", self.inputs)
        self.assertEqual((counts["new"], counts["duplicates"], counts["invalid"]), (1, 2, 1))
        before = tiktok.RAW_PATH.read_bytes()
        row = json.loads(before)["videos"][0]
        self.assertEqual(row["author_id"], str(VIDEO_ID))
        self.assertEqual(row["published_at"], "2025-08-01T21:27:45+00:00")
        self.assertFalse(row["raw"]["isAd"])
        self.assertNotIn(b"secret", before)
        tiktok.merge_videos([], "None", self.inputs)
        self.assertEqual(tiktok.RAW_PATH.read_bytes(), before)
        with patch.object(Path, "replace", side_effect=OSError("mock")), self.assertRaises(OSError):
            tiktok.merge_videos([video(VIDEO_ID + 1)], "RunTest", self.inputs)
        self.assertEqual(tiktok.RAW_PATH.read_bytes(), before)
