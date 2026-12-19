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
from food_discovery.collectors.social_media.instagram import ACTOR, RAW_PATH, actor_input, merge_reels, standardize_reel
from food_discovery.database.import_artifacts import artifact_videos
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.discovery.query_generator import generate_instagram_hashtags
from food_discovery.pipelines.collection_pipeline import collect_reels
from food_discovery.pipelines.processing_pipeline import process_source

INVENTORY = Path(__file__).resolve().parents[1] / "inventory"
MEDIA_ID = 3759894870669155149


def reel(media_id=MEDIA_ID, code="TestReel", **fields):
    return dict(id=media_id, shortCode=code, type="Video", productType="clips",
                url=f"https://www.instagram.com/p/{code}/", **fields)


class InstagramTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"APIFY_API_TOKEN": "mock-secret",
                                                "FOOD_DISCOVERY_INVENTORY_DIR": str(INVENTORY)}, clear=True))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.now = datetime.now(UTC)
        self.cycle = {"startAt": (self.now - timedelta(days=1)).isoformat(),
                      "endAt": (self.now + timedelta(days=29)).isoformat()}
        self.account = {"monthlyUsageCycle": self.cycle, "limits": {"maxMonthlyUsageUsd": 5},
                        "current": {"monthlyUsageUsd": 0}}
        self.pricing = {
            "startedAt": self.cycle["startAt"], "pricingModel": "PAY_PER_EVENT",
            "isPPEPlatformUsagePaidByUser": False, "minimalMaxTotalChargeUsd": 0.003,
            "pricingPerEvent": {"actorChargeEvents": {"result": {"isPrimaryEvent": True,
                                                                "eventPriceUsd": 0.0026}}},
        }
        self.actor = {"id": "ActorTest", "pricingInfos": [self.pricing], "defaultRunOptions": {"memoryMbytes": 2048}}
        self.run = {"id": "RunTest", "actId": "ActorTest", "status": "SUCCEEDED",
                    "defaultDatasetId": "DataTest", "usageTotalUsd": 0.026}
        self.statuses = []
        self.dataset = {0: [reel(caption="Shawarma in Ottawa")]}
        self.dataset_failure = False
        self.inputs = actor_input(hashtag="ottawafood")
        self.get = self.enterContext(patch.object(httpx, "get", side_effect=self.get_response))
        self.post = self.enterContext(patch.object(httpx, "post", return_value=httpx.Response(
            201, json={"data": {"id": "RunTest"}}
        )))
        self.sleep = self.enterContext(patch.object(apify, "sleep"))

    def get_response(self, url, *, params, headers, timeout, follow_redirects):
        self.assertEqual(headers, {"Authorization": "Bearer mock-secret"})
        self.assertGreater(timeout, 0)
        self.assertFalse(follow_redirects)
        self.assertNotIn("mock-secret", url)
        path = url.removeprefix(apify.API)
        if path == "/users/me/limits":
            data = self.account
        elif path == "/actors/apify~instagram-hashtag-scraper":
            data = self.actor
        elif path == "/actor-runs/RunTest":
            # A known ID is persisted before the first poll.
            status = self.statuses.pop(0) if self.statuses else self.run["status"]
            data = dict(self.run, status=status)
        elif path == "/key-value-stores/InputTest/records/INPUT":
            return httpx.Response(200, json=self.inputs)
        elif path == "/datasets/DataTest/items":
            if self.dataset_failure:
                return httpx.Response(503, text="mock-secret")
            offset = params["offset"]
            rows = self.dataset[offset]
            self.assertIn("latestComments", params["omit"])
            self.assertEqual(params["format"], "json")
            return httpx.Response(200, json=rows, headers={
                "X-Apify-Pagination-Total": str(sum(len(page) for page in self.dataset.values())),
                "X-Apify-Pagination-Offset": str(offset), "X-Apify-Pagination-Count": str(len(rows)),
            })
        else:
            self.fail(f"Unexpected URL {url}")
        return httpx.Response(200, json={"data": data})

    def row(self):
        runs = apify.load()["runs"]
        self.assertEqual(len(runs), 1)
        return next(iter(runs.items()))

    def test_hashtag_and_keyword_input(self):
        self.assertEqual(actor_input(hashtag=" #OttawaFood "), {
            "hashtags": ["ottawafood"], "keywordSearch": False, "resultsType": "reels", "resultsLimit": 10,
        })
        self.assertEqual(actor_input(query=" shawarma   Ottawa ", limit=2), {
            "hashtags": ["shawarma Ottawa"], "keywordSearch": True, "resultsType": "reels", "resultsLimit": 2,
        })

    def test_invalid_inputs_and_conflicts(self):
        for fields in ({}, {"hashtag": "x", "query": "y"}, {"hashtag": "##x"}, {"hashtag": "x y"},
                       {"query": " "}, *({"hashtag": "x", "limit": n} for n in (0, -1, 1.5, "3", True))):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                actor_input(**fields)
        for args in (["--hashtag", "x", "--query", "y"], ["--hashtag", "x", "--limit", "no"],
                     ["--hashtag", "x", "--limit", "0"], ["--resume", "key", "--dry-run"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                main(["collect", "--source", "instagram", *args])
            self.assertEqual(exc.exception.code, 2)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_dry_run_has_no_side_effects(self):
        self.assertEqual(main(["collect", "--source", "instagram", "--query", "Ottawa food", "--dry-run"]), 0)
        self.get.assert_not_called()
        self.post.assert_not_called()
        self.assertFalse(Path("data").exists())
        self.assertIn('"resultsType": "reels"', self.output.getvalue())
        self.assertIn("Configured maximum run cost USD 0.25", self.output.getvalue())
        self.assertNotIn("mock-secret", self.output.getvalue())

    def test_cached_dry_run_is_read_only(self):
        self.assertEqual(apify.report(), 0)
        before = apify.LEDGER.read_bytes()
        self.get.reset_mock()
        self.output.truncate(0)
        self.output.seek(0)
        main(["collect", "--source", "instagram", "--hashtag", "ottawafood", "--dry-run"])
        self.get.assert_not_called()
        self.post.assert_not_called()
        self.assertEqual(apify.LEDGER.read_bytes(), before)
        self.assertIn("STALE cached budget", self.output.getvalue())
        self.assertNotIn("permitted run", self.output.getvalue())

    def test_inventory_hashtags_are_offline_and_city_specific(self):
        inventories = load_inventories()
        broad = generate_instagram_hashtags(inventories)
        self.assertIn("ottawafood", broad)
        self.assertEqual(broad, list(dict.fromkeys(broad)))
        food = generate_instagram_hashtags(inventories, "food")
        self.assertIn("ottawashawarma", food)
        self.assertIn("ottawaburgers", food)
        self.assertTrue(generate_instagram_hashtags(inventories, "seller"))
        locations = inventories["master_location_inventory.json"]
        next(row for row in locations["locations"] if row["id"] == locations["default_city_id"])["name"] = "Toronto"
        self.assertIn("torontoshawarma", generate_instagram_hashtags(inventories, "food"))
        self.assertEqual(main(["generate", "--source", "instagram", "--mode", "broad"]), 0)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_configuration_prevents_even_read_requests(self):
        for overrides in ({"INSTAGRAM_ENABLED": "false"}, {"APIFY_ENABLED": "false"}, {"APIFY_API_TOKEN": ""},
                          {"INSTAGRAM_PROVIDER": "instaloader"}):
            with patch.dict(os.environ, overrides), self.assertRaises(ValueError):
                collect_reels(self.inputs)
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_account_zero_repeated_and_precise_decimal(self):
        for _ in range(3):
            self.assertEqual(apify.report(), 0)
        self.assertEqual(len(apify.load()["cycles"]), 1)
        self.assertEqual(apify.latest_snapshot(apify.load())["usage"], "0")
        self.account["current"]["monthlyUsageUsd"] = "0.012345678901234567"
        self.assertEqual(apify.account_usage()["usage"], "0.012345678902")

    def test_rollover_in_utc_and_provider_lag(self):
        self.cycle.update(startAt="2026-11-15T00:00:00Z", endAt="2026-12-14T23:59:59.999Z")
        self.pricing["startedAt"] = self.cycle["startAt"]
        with patch.object(apify, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat("2026-12-14T23:59:59.999999+00:00")
            self.assertEqual(apify.report(), 0)
            clock.now.return_value = datetime.fromisoformat("2026-12-15T00:00:00+00:00")
            self.output.seek(0)
            self.output.truncate()
            self.assertEqual(apify.report(), 1)
            with self.assertRaisesRegex(ValueError, "billing cycle has ended"):
                collect_reels(self.inputs)
            self.assertIn("STALE cached usage", self.output.getvalue())
            self.assertIn("permitted run USD 0", self.output.getvalue())
            self.post.assert_not_called()
            self.cycle.update(startAt="2026-12-14T19:00:00-05:00", endAt="2027-01-14T23:59:59.999Z")
            self.assertEqual(apify.report(), 0)
            self.assertIn("2026-12-15T00:00:00+00:00", apify.load()["cycles"])

    def test_billing_diagnostics_do_not_show_input_values(self):
        valid = self.cycle.copy()
        for key, value, message in (
            ("startAt", None, "startAt is null"),
            ("startAt", "mock-secret", "startAt must be an ISO"),
            ("startAt", "2026-12-14T00:00:00", "startAt must be an ISO"),
            ("startAt", "2999-12-14T00:00:00Z", "endAt must follow startAt"),
            ("endAt", valid["startAt"], "endAt must follow startAt"),
        ):
            with self.subTest(key=key, value=value):
                self.cycle.update(valid)
                self.cycle[key] = value
                with self.assertRaisesRegex(ValueError, message) as exc:
                    apify.account_usage()
                self.assertNotIn("mock-secret", str(exc.exception))
        self.cycle.update(startAt="2999-01-01T00:00:00Z", endAt="2999-02-01T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "billing cycle has not started"):
            apify.account_usage()
        self.cycle.update(valid)
        self.account["current"]["monthlyUsageUsd"] = None
        with self.assertRaisesRegex(ValueError, "current.monthlyUsageUsd is null"):
            apify.account_usage()
        self.account["current"].clear()
        with self.assertRaisesRegex(ValueError, "current.monthlyUsageUsd is missing"):
            apify.account_usage()

    def test_invalid_cached_cycle_fails_closed_with_specific_error(self):
        apify.report()
        ledger = apify.load()
        apify.latest_snapshot(ledger)["usage"] = None
        apify.LEDGER.write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError, "cached cycle usage.*usage is null"):
            collect_reels(self.inputs)
        self.post.assert_not_called()

    def test_current_public_tiered_pricing_shape(self):
        # Shape returned by the public Actor endpoint, including the optional platform flag.
        self.pricing.pop("isPPEPlatformUsagePaidByUser")
        self.pricing["minimalMaxTotalChargeUsd"] = 0.0026
        self.pricing["pricingPerEvent"]["actorChargeEvents"]["result"] = {
            "isPrimaryEvent": True,
            "eventTieredPricingUsd": {
                tier: {"tieredEventPriceUsd": price} for tier, price in (
                    ("FREE", 0.0026), ("BRONZE", 0.0023), ("SILVER", 0.0021), ("GOLD", 0.0019),
                )
            },
        }
        self.assertEqual(str(apify.verify_actor_pricing(ACTOR)[1]), "0.0026")
        self.account["current"]["monthlyUsageUsd"] = 4.998
        with self.assertRaisesRegex(ValueError, "Insufficient budget"):
            collect_reels(self.inputs)
        self.post.assert_not_called()

    def test_stale_http_auth_and_network_failures(self):
        apify.report()
        for code in (401, 403, 429, 500):
            with self.subTest(code=code), patch.object(httpx, "get", return_value=httpx.Response(
                code, text="mock-secret"
            )):
                self.assertEqual(apify.report(), 1)
                self.assertIn(f"HTTP {code}", self.output.getvalue())
        for failure in (httpx.ReadTimeout("mock-secret"), httpx.ConnectError("mock-secret")):
            with patch.object(httpx, "get", side_effect=failure):
                self.assertEqual(apify.report(), 1)
        self.assertNotIn("mock-secret", self.output.getvalue())
        self.post.assert_not_called()

    def test_pricing_changes_and_startup(self):
        future = (self.now + timedelta(days=1)).isoformat()
        self.actor["pricingInfos"].append({"startedAt": future, "pricingModel": "PRICE_PER_DATASET_ITEM"})
        self.assertEqual(str(apify.verify_actor_pricing(ACTOR)[1]), "0.003")
        events = self.pricing["pricingPerEvent"]["actorChargeEvents"]
        events["apify-actor-start"] = {"eventTieredPricingUsd": {"FREE": {"tieredEventPriceUsd": 0.005}}}
        self.assertEqual(str(apify.verify_actor_pricing(ACTOR)[1]), "0.010")
        self.account["current"]["monthlyUsageUsd"] = 4.993
        with self.assertRaisesRegex(ValueError, "Insufficient budget"):
            collect_reels(self.inputs)
        self.pricing["pricingModel"] = "PRICE_PER_DATASET_ITEM"
        with self.assertRaisesRegex(ValueError, "PAY_PER_EVENT"):
            collect_reels(self.inputs)
        self.pricing["pricingModel"] = "PAY_PER_EVENT"
        self.pricing["isPPEPlatformUsagePaidByUser"] = True
        with self.assertRaisesRegex(ValueError, "platform costs"):
            collect_reels(self.inputs)
        self.post.assert_not_called()

    def test_shared_budget_exhaustion_and_stale_account_block_dispatch(self):
        self.account["current"]["monthlyUsageUsd"] = 4.75
        apify.reserve_run("tiktok", "synthetic/actor", "PAY_PER_EVENT", 0)
        with self.assertRaisesRegex(ValueError, "Insufficient budget"):
            collect_reels(self.inputs)
        self.cycle["endAt"] = self.cycle["startAt"]
        with self.assertRaisesRegex(ValueError, "must follow startAt"):
            collect_reels(self.inputs)
        self.post.assert_not_called()

    def test_success_caps_post_polls_and_paginates(self):
        self.account["current"]["monthlyUsageUsd"] = 4.9
        self.statuses = ["READY", "RUNNING", "SUCCEEDED"]
        self.dataset[1] = [reel(MEDIA_ID + 1, "Reel2"), reel()]
        self.assertEqual(collect_reels(self.inputs), 0)
        self.post.assert_called_once()
        request = self.post.call_args
        self.assertEqual(request.args, (apify.API + "/actors/ActorTest/runs",))
        self.assertEqual(request.kwargs["params"]["maxTotalChargeUsd"], "0.10")
        self.assertEqual(request.kwargs["json"], self.inputs)
        self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer mock-secret")
        self.assertFalse(request.kwargs["follow_redirects"])
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [5, 5, 10])
        _, row = self.row()
        self.assertEqual((row["run_id"], row["charge"], row["results"], row["collected"]),
                         ("RunTest", "0.026", 3, True))
        self.assertIn("Remaining budget USD 0.074", self.output.getvalue())
        self.assertIn("new 2 | existing 0 | duplicate 1", self.output.getvalue())

    def test_failed_aborted_or_timed_out_runs_can_be_charged(self):
        self.run.update(status="FAILED", usageTotalUsd=0.011)
        key = apify.start_run("instagram", ACTOR, self.inputs)
        self.assertEqual(collect_reels(reservation=key), 1)
        self.assertEqual(self.row()[1]["charge"], "0.011")
        self.assertTrue(RAW_PATH.exists())
        for status in ("TIMED-OUT", "ABORTED"):
            self.dataset = {0: []}
            self.run["status"] = status
            with patch.object(apify, "reconcile") as settlement, patch.object(apify, "load", return_value={
                "runs": {key: dict(self.row()[1], charge=None)}
            }):
                self.assertEqual(apify.finish_run(key, "instagram", ACTOR, omit=["latestComments"])[2], status)
                self.assertEqual(settlement.call_args.kwargs["status"], status)

    def test_local_poll_timeout_keeps_the_run_and_hold(self):
        self.run["status"] = "RUNNING"
        with self.assertRaisesRegex(ValueError, "polling timed out"):
            collect_reels(self.inputs)
        _, row = self.row()
        self.assertEqual((row["run_id"], row["charge"]), ("RunTest", None))
        self.assertEqual(self.sleep.call_count, 39)
        self.post.assert_called_once()

    def test_ambiguous_creation_recovers_original_run_without_repost(self):
        self.post.side_effect = httpx.ReadTimeout("mock-secret")
        with self.assertRaisesRegex(ValueError, "Run creation unverified") as exc:
            collect_reels(self.inputs)
        self.assertNotIn("mock-secret", str(exc.exception))
        key, row = self.row()
        self.assertEqual((row["status"], row["run_id"], row["charge"]), ("unknown", None, None))
        with self.assertRaisesRegex(ValueError, "already pending"):
            collect_reels(self.inputs)
        self.run.update(startedAt=row["timestamp"], defaultKeyValueStoreId="InputTest",
                        options={"maxTotalChargeUsd": 0.25, "isMaxTotalChargeUsdSetByUser": True})
        self.assertEqual(collect_reels(reservation=key, run_id="RunTest"), 0)
        self.post.assert_called_once()

    def test_malformed_creation_response_is_also_ambiguous(self):
        self.post.return_value = httpx.Response(201, json={"data": {}})
        with self.assertRaisesRegex(ValueError, "Run creation unverified"):
            collect_reels(self.inputs)
        self.assertEqual(self.row()[1]["status"], "unknown")
        self.post.assert_called_once()

    def test_dataset_failure_recovery_reuses_settlement_and_run(self):
        self.dataset_failure = True
        with self.assertRaisesRegex(ValueError, "dataset items unavailable"):
            collect_reels(self.inputs)
        key, row = self.row()
        self.assertEqual(row["charge"], "0.026")
        self.assertFalse(RAW_PATH.exists())
        self.dataset_failure = False
        with self.assertRaisesRegex(ValueError, "already pending"):
            collect_reels(self.inputs)
        self.assertEqual(collect_reels(reservation=key), 0)
        self.post.assert_called_once()

    def test_missing_charge_retains_hold_and_can_be_confirmed_as_zero(self):
        self.run["usageTotalUsd"] = None
        self.assertEqual(collect_reels(self.inputs), 0)
        key, row = self.row()
        self.assertIsNone(row["charge"])
        self.assertIn("charge unresolved", self.output.getvalue())
        self.assertIn("Remaining budget USD 4.75", self.output.getvalue())
        self.run["usageTotalUsd"] = 0
        self.assertEqual(collect_reels(reservation=key), 0)
        self.assertEqual(self.row()[1]["charge"], "0")

    def test_public_reel_mapping_and_nullable_metadata(self):
        row = standardize_reel(reel(ownerId=MEDIA_ID, timestamp="2026-01-01T12:00:00Z"))
        self.assertEqual(row["source_id"], str(MEDIA_ID))
        self.assertEqual(row["author_id"], str(MEDIA_ID))
        self.assertEqual(row["published_at"], "2026-01-01T12:00:00Z")
        self.assertEqual(row["content_type"], "reel")
        for nullable in ("title", "description", "author", "thumbnail_url"):
            self.assertIsNone(row[nullable])
        for invalid in (reel(None), reel(float(MEDIA_ID)), {**reel(), "type": "Image"},
                        {**reel(), "productType": "feed"}, reel(isPrivate=True), {"error": "unavailable"}):
            self.assertIsNone(standardize_reel(invalid))
        self.assertIsNone(standardize_reel(reel(timestamp="bad"))["published_at"])
        self.assertIsNotNone(standardize_reel({**reel(), "productType": None,
                                              "url": "https://www.instagram.com/reel/TestReel/"}))

    def test_preserves_existing_data_and_deduplicates_raw_records(self):
        original = reel(hashtags=["ottawa"], commentsCount=2, latestComments=["comment"],
                        metadata={"accessToken": "mock-secret"}, videoViewCount=21)
        counts = merge_reels([original, reel(str(MEDIA_ID)), {"error": "unavailable"}], "RunA", self.inputs)
        self.assertEqual(counts, dict(valid=2, new=1, existing=0, duplicates=1, invalid=1, total=1))
        old_bytes = RAW_PATH.read_bytes()
        merge_reels([], "RunB", self.inputs)
        self.assertEqual(RAW_PATH.read_bytes(), old_bytes)
        counts = merge_reels([reel(MEDIA_ID + 1), reel(MEDIA_ID + 2, "Reel2")], "RunB", self.inputs)
        self.assertEqual((counts["existing"], counts["new"]), (1, 1))
        first, second = json.loads(RAW_PATH.read_bytes())["videos"]
        self.assertEqual(first["collection"]["run_id"], "RunA")
        self.assertEqual(second["collection"]["run_id"], "RunB")
        self.assertEqual(first["raw"]["commentsCount"], 2)
        self.assertEqual(first["raw"]["videoViewCount"], 21)
        self.assertEqual(first["raw"]["shortCode"], "TestReel")
        self.assertNotIn("latestComments", first["raw"])
        self.assertNotIn(b"mock-secret", RAW_PATH.read_bytes())

    def test_atomic_write_preserves_existing_file_on_replace_failure(self):
        merge_reels([reel()], "RunA", self.inputs)
        before = RAW_PATH.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("mock atomic write failure")):
            with self.assertRaises(OSError):
                merge_reels([reel(MEDIA_ID + 1, "Reel2")], "RunB", self.inputs)
        self.assertEqual(RAW_PATH.read_bytes(), before)
        self.assertEqual({p.name for p in RAW_PATH.parent.iterdir()}, {"instagram.json", "instagram.lock"})

    def test_process_caption_location_and_cross_source_ids(self):
        merge_reels([reel(caption="Best shawarma in Ottawa &amp; fresh"),
                     reel(MEDIA_ID + 1, "Reel2", caption="shawarma"),
                     reel(MEDIA_ID + 2, "Reel3", caption="shawarma", locationName="Ottawa"),
                     reel(MEDIA_ID + 3, "Reel4")], "RunA", self.inputs)
        youtube = RAW_PATH.with_name("youtube.json")
        youtube.write_text(json.dumps({"source": "youtube", "collected_at": "now", "videos": [
            {"id": str(MEDIA_ID), "snippet": {
                "title": "Ottawa shawarma", "description": "", "channelTitle": "Channel",
                "channelId": "channel", "publishedAt": "now", "thumbnails": {"high": {"url": "test"}},
            }},
        ]}))
        self.assertEqual(main(["process", "--source", "instagram"]), 0)
        self.assertFalse(Path("data/processed/youtube.json").exists())
        process_source("youtube")
        rows = artifact_videos(["youtube.json", "instagram.json"], Path("data/processed"), "processed")
        self.assertEqual(len(rows), 5)
        self.assertIn(("youtube", str(MEDIA_ID)), rows)
        first = rows["instagram", str(MEDIA_ID)]
        self.assertEqual(first["description"], "Best shawarma in Ottawa & fresh")
        self.assertIsNone(first["title"])
        self.assertEqual(first["relevance"]["status"], "relevant")
        self.assertEqual(first["collection"]["run_id"], "RunA")
        self.assertEqual(rows["instagram", str(MEDIA_ID + 1)]["relevance"]["matched_locations"], [])
        self.assertEqual(rows["instagram", str(MEDIA_ID + 2)]["relevance"]["status"], "relevant")
        self.assertEqual(rows["instagram", str(MEDIA_ID + 3)]["relevance"]["status"], "uncertain")
        self.get.assert_not_called()
        self.post.assert_not_called()
