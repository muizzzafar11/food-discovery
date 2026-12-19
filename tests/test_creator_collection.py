import os
import unittest
from datetime import UTC, datetime, timedelta
from contextlib import chdir, redirect_stderr, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.cli import main
from food_discovery.collectors import apify
from food_discovery.collectors.social_media import instagram, youtube
from food_discovery.core.api_usage import get_usage, write_json_atomic
from food_discovery.discovery.creator_inventory import EMPTY
from food_discovery.pipelines.creator_collection import (
    collect_creator, creator_plan, print_result, resume_creator, social_result, validate_social_item,
)

ROOT = Path(__file__).resolve().parents[1]
CHANNEL = "UC" + "x" * 22


class CreatorCollectionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, FOOD_DISCOVERY_INVENTORY_DIR=str(ROOT / "inventory"),
                                     YOUTUBE_API_KEY="mock-key", YOUTUBE_ENABLED="true",
                                     YOUTUBE_PROVIDER="youtube", APIFY_ENABLED="true",
                                     INSTAGRAM_PROVIDER="apify", INSTAGRAM_ENABLED="true",
                                     APIFY_INSTAGRAM_CREATOR_ACTOR=apify.INSTAGRAM_REEL_ACTOR,
                                     TIKTOK_PROVIDER="apify", TIKTOK_ENABLED="true"))
        self.stdout = self.enterContext(redirect_stdout(StringIO()))

    def test_actor_inputs_and_offline_cli(self):
        write_json_atomic(Path("data/creators/discovered.json"), dict(profiles=[
            dict(source="instagram", author_id="123", observed_usernames=["sample"]),
        ]))
        before = set(Path(".").rglob("*"))
        with patch("httpx.get", side_effect=AssertionError("network")), patch("httpx.request", side_effect=AssertionError("network")):
            self.assertEqual(main(["collect", "--source", "instagram", "--creator", "@sample", "--dry-run"]), 0)
            self.assertEqual(main(["collect", "--source", "youtube", "--creator", CHANNEL, "--dry-run"]), 0)
        self.assertEqual(set(Path(".").rglob("*")), before)
        reel = creator_plan("instagram", "123", 10, manual=EMPTY)
        tiktok = creator_plan("tiktok", "456", 5, manual=EMPTY)
        self.assertEqual(reel["actor"], "apify/instagram-reel-scraper")
        self.assertEqual(reel["input"]["username"], ["sample"])
        self.assertEqual(reel["author_id"], "123")
        for selector in ("sample", "@Sample", "https://www.instagram.com/sample/"):
            with self.subTest(selector=selector):
                self.assertEqual(creator_plan("instagram", selector, 10, manual=EMPTY)["input"]["username"], ["sample"])
        self.assertEqual(creator_plan("instagram", "987", 10, manual=EMPTY)["input"]["username"], ["987"])
        self.assertFalse(reel["input"]["skipPinnedPosts"])
        self.assertFalse(tiktok["input"]["excludePinnedPosts"])
        for source, id_, field in (("instagram", "123", "skipPinnedPosts"), ("tiktok", "456", "excludePinnedPosts")):
            self.assertTrue(creator_plan(source, id_, 5, manual=EMPTY, monitoring=True)["input"][field])
        self.assertFalse(reel["input"]["includeTranscript"])
        self.assertFalse(reel["input"]["includeDownloadedVideo"])
        self.assertEqual(tiktok["input"]["profiles"], ["456"])
        self.assertEqual(tiktok["input"]["profileScrapeSections"], ["videos"])
        self.assertEqual(tiktok["input"]["profileSorting"], "latest")
        self.assertEqual(tiktok["input"]["maxFollowersPerProfile"], 0)

    def test_alternative_actor_uses_known_profile_url_and_shared_validation(self):
        write_json_atomic(Path("data/creators/discovered.json"), dict(profiles=[
            dict(source="instagram", author_id="123", observed_usernames=["sample"]),
        ]))
        with patch.dict(os.environ, APIFY_INSTAGRAM_CREATOR_ACTOR=apify.INSTAGRAM_GENERAL_ACTOR):
            plan = creator_plan("instagram", "123", 5, manual=EMPTY)
            self.assertEqual(plan["input"], dict(directUrls=["https://www.instagram.com/sample/"],
                                                resultsType="reels", resultsLimit=5))
            with self.assertRaisesRegex(ValueError, "known public username"):
                creator_plan("instagram", "789", 5, manual=EMPTY)
            self.assertEqual(creator_plan("tiktok", "123", 5, manual=EMPTY)["actor"], apify.TIKTOK_ACTOR)
            self.assertEqual(main(["social-config"]), 0)
            self.assertIn("Instagram creator Actor: apify/instagram-scraper", self.stdout.getvalue())
        with patch.dict(os.environ, APIFY_INSTAGRAM_CREATOR_ACTOR="unsupported"):
            with self.assertRaisesRegex(ValueError, "APIFY_INSTAGRAM_CREATOR_ACTOR"):
                creator_plan("instagram", "123", 5, manual=EMPTY)
        row = dict(id="9007199254740999", ownerId="123", shortCode="abc", type="Video", productType="clips",
                   url="https://www.instagram.com/p/abc/", caption="Original rich caption")
        instagram.merge_reels([row], "HashtagRun", instagram.actor_input(hashtag="food"))
        result = social_result(plan, [dict(row, id=None, pk=row["id"], caption=None)], "GeneralRun")
        self.assertEqual((result["new"], result["existing"]), (0, 1))
        self.assertIn("Original rich caption", instagram.RAW_PATH.read_text())
        self.assertIn(apify.INSTAGRAM_GENERAL_ACTOR, instagram.RAW_PATH.read_text())
        result = social_result(plan, [dict(row, ownerId="789"), {"error": "no_items"},
                                      dict(row, productType="feed")], "InvalidRun")
        self.assertEqual([entry[0] for entry in result["rejected"]],
                         ["creator_identity_mismatch", "provider_error_record", "unsupported_content_type"])

    def test_general_actor_resume_uses_saved_actor_and_monitoring_mode(self):
        inputs = dict(directUrls=["https://www.instagram.com/sample/"], resultsType="reels", resultsLimit=5)
        ledger = {"runs": {"original": dict(source="instagram", actor=apify.INSTAGRAM_GENERAL_ACTOR,
                                            creator_id="123", input=inputs, monitoring=True)}}
        pinned = dict(id="1", type="Video", productType="clips", ownerId="123",
                      url="https://www.instagram.com/p/abc/", isPinned=True)
        with patch.object(apify, "load", return_value=ledger), \
                patch.object(apify, "start_run", side_effect=AssertionError("unexpected dispatch")), \
                patch.object(apify, "reconcile"), patch.object(apify, "finish_run", return_value=(
                    {"reserved": "0.25"}, "CompletedRun", "SUCCEEDED", Decimal("0.0027"), [pinned]
                )) as finish:
            self.assertEqual(resume_creator("instagram", "original"), 0)
        self.assertEqual(finish.call_args.args, ("original", "instagram", apify.INSTAGRAM_GENERAL_ACTOR))
        self.assertFalse(instagram.RAW_PATH.exists())

    def test_selector_errors_and_conflicting_discovery(self):
        with self.assertRaisesRegex(ValueError, "unknown or ambiguous"):
            creator_plan("instagram", "unknown", 3, manual=EMPTY)
        with self.assertRaises(ValueError):
            creator_plan("instagram", "https://example.test/sample", 3, manual=EMPTY)
        with self.assertRaises(ValueError):
            creator_plan("youtube", CHANNEL, 51, manual=EMPTY)
        with patch.dict(os.environ, INSTAGRAM_PROVIDER="instaloader", INSTALOADER_ENABLED="true"):
            with self.assertRaisesRegex(ValueError, "unsupported"):
                creator_plan("instagram", "123", 3, manual=EMPTY)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            main(["collect", "--source", "instagram", "--creator", "123", "--hashtag", "food"])
        self.assertEqual(error.exception.code, 2)
        manual = dict(EMPTY, creators=[dict(id="one", display_name="One", profiles=[
            dict(source="instagram", author_id="1", username="shared", excluded=True),
            dict(source="instagram", author_id="2", username="shared"),
        ])])
        with self.assertRaisesRegex(ValueError, "excluded"):
            creator_plan("instagram", "1", 3, manual=manual)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            creator_plan("instagram", "@shared", 3, manual=manual)

    def test_existing_hashtag_records_keep_richer_evidence_and_gain_provenance(self):
        plan = creator_plan("instagram", "123", 3, manual=EMPTY)
        row = dict(id="456", ownerId="123", url="https://www.instagram.com/reel/Abc/",
                   caption="Original caption", timestamp="2026-11-04T12:00:00Z")
        inputs = instagram.actor_input(hashtag="food")
        instagram.merge_reels([row], "original", inputs)
        result = social_result(plan, [dict(row, caption=None), dict(row, caption=None)], "creator")
        self.assertEqual((result["new"], result["existing"], result["duplicates"]), (0, 1, 1))
        content = instagram.RAW_PATH.read_text()
        self.assertIn("Original caption", content)
        self.assertIn('"method": "hashtag"', content)
        self.assertIn('"method": "creator"', content)
        rejected = social_result(plan, [row, dict(row, ownerId="789")], "wrong")
        self.assertEqual(rejected["rejected"], [("creator_identity_mismatch", 2, "456", None)])
        self.assertEqual(rejected["withheld"], 1)
        self.assertEqual(print_result(plan, dict(rejected, charge=Decimal("0.01"))), 1)
        self.assertEqual(instagram.RAW_PATH.read_text(), content)

    def test_youtube_uploads_details_duration_and_quota(self):
        video_id, long_id = "x" * 11, "y" * 11
        short = dict(id=video_id, snippet=dict(channelId=CHANNEL, publishedAt="2026-12-01T00:00:00Z"),
                     contentDetails=dict(duration="PT45S"))
        long = dict(id=long_id, snippet=dict(channelId=CHANNEL), contentDetails=dict(duration="PT4M"))
        plan = creator_plan("youtube", CHANNEL, 2, manual=EMPTY)
        responses = [
            dict(items=[dict(id=CHANNEL, contentDetails=dict(relatedPlaylists=dict(uploads="UU-test")))]),
            dict(items=[dict(contentDetails=dict(videoId=id_)) for id_ in (video_id, long_id)]),
            dict(items=[short, long]),
        ]
        with patch.object(youtube.httpx, "get", side_effect=[httpx.Response(200, json=row) for row in responses]) as get:
            result = collect_creator(plan)
            self.assertEqual([call.args[0].rsplit("/", 1)[1] for call in get.call_args_list],
                             ["channels", "playlistItems", "videos"])
            self.assertEqual(get.call_args_list[1].kwargs["params"]["playlistId"], "UU-test")
        self.assertEqual(get_usage("youtube", "read"), 3)
        self.assertEqual((result["new"], result["returned"], result["filtered"]), (1, 2, 1))
        self.assertTrue(result["potentially_incomplete"])
        self.assertIn(video_id, youtube.RAW_PATH.read_text())
        self.assertNotIn(long_id, youtube.RAW_PATH.read_text())
        with patch("food_discovery.pipelines.creator_collection.get_remaining_usage", return_value=2), \
                patch.object(youtube.httpx, "get", side_effect=AssertionError("network")):
            with self.assertRaisesRegex(ValueError, "Insufficient local YouTube quota"):
                collect_creator(plan)

    def test_budget_failure_and_recovery_reuse_existing_apify_reservation(self):
        plan = creator_plan("instagram", "123", 5, manual=EMPTY)
        with patch.object(apify, "start_run", side_effect=apify.BudgetUnavailable("cap below minimum")):
            with self.assertRaises(apify.BudgetUnavailable):
                collect_creator(plan)
        ledger = dict(runs=dict(recover=dict(source="instagram", actor=plan["actor"], creator_id="123", input=plan["input"])))
        with patch.object(apify, "start_run", return_value="recover") as start, \
                patch.object(apify, "load", return_value=ledger), \
                patch.object(apify, "finish_run", side_effect=ValueError("Interrupted dataset read")):
            with self.assertRaisesRegex(ValueError, "--resume recover"):
                collect_creator(plan)
        start.assert_called_once_with("instagram", plan["actor"], plan["input"], creator_id="123", monitoring=False)
        write_json_atomic(Path("data/creators/discovered.json"), dict(profiles=[
            dict(source="instagram", author_id="123", observed_usernames=["newhandle"]),
        ]))
        with patch.object(apify, "start_run", side_effect=AssertionError("second run")), \
                patch.object(apify, "load", return_value=ledger), \
                patch.object(apify, "finish_run", return_value=({}, "original", "SUCCEEDED", Decimal("0.01"), [])), \
                patch.object(apify, "reconcile") as reconcile, \
                patch("food_discovery.pipelines.creator_collection.load_manual", return_value=EMPTY):
            self.assertEqual(resume_creator("instagram", "recover"), 0)
        reconcile.assert_called_once_with("recover", status="SUCCEEDED", run_id="original",
                                          charge=Decimal("0.01"), results=0, collected=True)


    def test_completed_numeric_run_reprocesses_once_without_billing_again(self):
        now = datetime.now(UTC)
        start, end = (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()
        plan = creator_plan("instagram", "123", 5, manual=EMPTY)
        reservation = dict(actor=plan["actor"], actor_id="Actor", source="instagram",
                           input=plan["input"], run_id="Existing", provider="apify", status="SUCCEEDED",
                           timestamp=now.isoformat(), cycle=start, reserved="0.25", charge="0.0036",
                           posted=True, results=1, collected=True)
        write_json_atomic(apify.LEDGER, dict(runs={"original": reservation}, cycles={start: dict(
            start=start, end=end, synced=now.isoformat(), usage="0.0036", limit="5",
        )}))
        write_json_atomic(Path("data/creators/discovered.json"), dict(profiles=[
            dict(source="instagram", author_id="123", observed_usernames=["sample"]),
        ]))
        item = dict(id="456", ownerId="123", url="https://www.instagram.com/reel/Abc/")
        with patch.object(apify, "start_run", side_effect=AssertionError("second reservation")), \
                patch.object(apify, "request", side_effect=AssertionError("unexpected dispatch")), \
                patch.object(apify, "poll_run", return_value=dict(status="SUCCEEDED", defaultDatasetId="Saved")), \
                patch.object(apify, "dataset_items", return_value=[item]):
            self.assertEqual(main(["collect", "--source", "instagram", "--resume", "original"]), 0)
            before = instagram.RAW_PATH.read_bytes()
            self.assertEqual(resume_creator("instagram", "original"), 0)
            self.assertEqual(instagram.RAW_PATH.read_bytes(), before)
        self.assertEqual(apify.load()["runs"], {"original": reservation})

    def test_reservation_binds_stable_author_and_blocks_legacy_pending_duplicates(self):
        now = datetime.now(UTC)
        start, end = (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()
        snapshot = dict(start=start, end=end, synced=now.isoformat(), usage="0", limit="5")
        actor = apify.INSTAGRAM_REEL_ACTOR
        with patch.object(apify, "sync_accounting", return_value=snapshot):
            old, _ = apify.reserve_run("instagram", actor, "PAY_PER_EVENT", "0.0073",
                                       actor_id="Actor", actor_input={"username": ["123"], "resultsLimit": 10})
            with self.assertRaisesRegex(ValueError, "already pending"):
                apify.reserve_run("instagram", actor, "PAY_PER_EVENT", "0.0073", creator_id="123",
                                  actor_id="Actor", actor_input={"username": ["sample"], "resultsLimit": 5})
            new, _ = apify.reserve_run("instagram", actor, "PAY_PER_EVENT", "0.0073", creator_id="456",
                                       actor_id="Actor", actor_input={"username": ["different"], "resultsLimit": 5})
        rows = apify.load()["runs"]
        self.assertEqual(apify.creator_reservation_id(rows[old]), "123")
        self.assertEqual(rows[new]["creator_id"], "456")

    def test_reel_scraper_fallbacks_preserve_reel_and_identity_checks(self):
        row = dict(pk="9007199254740999", shortCode="abc", ownerId=123, type="Video", productType="clips")
        content, error = validate_social_item("instagram", row, "123")
        self.assertIsNone(error)
        self.assertEqual((content["source"], content["provider"], content["author_id"], content["source_id"]),
                         ("instagram", "apify", "123", "9007199254740999"))
        self.assertEqual(content["url"], "https://www.instagram.com/reel/abc/")
        legacy = dict(row, id=9007199254740999, url="https://www.instagram.com/p/abc/")
        self.assertEqual(validate_social_item("instagram", legacy, "123")[0]["source_id"], content["source_id"])
        self.assertIsNone(instagram.standardize_reel(row))
        examples = (
            (dict(row, pk=None), "missing_content_id"),
            (dict(row, shortCode=None), "missing_content_url"),
            (dict(row, ownerId=None, owner={"id": "123"}), "missing_creator_identity"),
            (dict(legacy, productType="feed"), "unsupported_content_type"),
            (dict(legacy, private=True), "unavailable_content"),
            (dict(legacy, id="66"), "malformed_record"),
            (None, "malformed_record"),
        )
        for record, reason in examples:
            with self.subTest(reason=reason):
                self.assertEqual(validate_social_item("instagram", record, "123"), (None, reason))

    def test_provider_error_is_reported_after_recording_charge(self):
        plan = creator_plan("instagram", "123", 5, manual=EMPTY)
        failed = dict(url="https://www.instagram.com/123/", inputUrl="https://www.instagram.com/123/",
                      requestErrorMessages=["internal token secret"], error="no_items",
                      errorDescription="Empty or private data for provided input")
        with patch.object(apify, "start_run", return_value="original"), patch.object(apify, "reconcile") as reconcile:
            with patch.object(apify, "finish_run", return_value=(
                {"reserved": "0.25"}, "existing", "SUCCEEDED", Decimal("0.0036"), [failed],
            )):
                result = collect_creator(plan)
        reconcile.assert_called_once_with("original", status="SUCCEEDED", run_id="existing",
                                          charge=Decimal("0.0036"), results=1, collected=True)
        self.assertEqual(print_result(plan, result), 1)
        self.assertIn("provider_error_record | item 1 (no_items)", self.stdout.getvalue())
        self.assertIn("All returned items were rejected", self.stdout.getvalue())
        self.assertIn("Confirmed Apify charge USD 0.0036", self.stdout.getvalue())
        self.assertNotIn("internal token secret", self.stdout.getvalue())
        self.assertFalse(instagram.RAW_PATH.exists())

    def test_initial_collection_keeps_pinned_reels(self):
        plan = creator_plan("instagram", "123", 3, manual=EMPTY)
        row = dict(id="456", ownerId="123", url="https://www.instagram.com/reel/Abc/", isPinned=True)
        result = social_result(plan, [row], "initial")
        self.assertEqual((result["new"], result["filtered"]), (1, 0))

    def test_tiktok_monitoring_filters_returned_pinned_posts_before_counting_publication(self):
        plan = creator_plan("tiktok", "123", 5, manual=EMPTY, monitoring=True)
        base = dict(authorMeta={"id": "123", "name": "sample"}, isPinned=True, createTimeISO="2026-12-01T00:00:00Z")
        pinned = dict(base, id="1", webVideoUrl="https://www.tiktok.com/@sample/video/1")
        unpinned = dict(base, id="2", webVideoUrl="https://www.tiktok.com/@sample/video/2",
                        isPinned=False, createTimeISO="2026-11-01T00:00:00Z")
        result = social_result(plan, [pinned, unpinned], "observed")
        self.assertEqual((result["returned"], result["new"], result["pinned"]), (2, 1, 1))
        self.assertEqual(result["latest"], "2026-11-01T00:00:00+00:00")
        self.assertTrue(result["potentially_incomplete"])

    def test_creator_pricing_is_actor_specific_and_shared_with_hashtag_holds(self):
        now = datetime.now(UTC)
        plan = creator_plan("instagram", "123", 5, manual=EMPTY)
        pricing = dict(startedAt=(now - timedelta(days=2)).isoformat(), pricingModel="PAY_PER_EVENT",
                       minimalMaxTotalChargeUsd="0.10", isPPEPlatformUsagePaidByUser=False,
                       pricingPerEvent=dict(actorChargeEvents={
                           "reel": dict(isPrimaryEvent=True, eventPriceUsd="0.0026"),
                           "transcript": dict(eventPriceUsd="0.05"),
                       }))
        account = dict(monthlyUsageCycle=dict(startAt=(now - timedelta(days=1)).isoformat(),
                                             endAt=(now + timedelta(days=20)).isoformat()),
                       limits=dict(maxMonthlyUsageUsd=5), current=dict(monthlyUsageUsd="4.70"))
        with patch.dict(os.environ, APIFY_API_TOKEN="synthetic", APIFY_MONTHLY_LIMIT_USD="5", APIFY_MAX_RUN_COST_USD="0.25"), \
                patch("httpx.get", return_value=httpx.Response(200, json={"data": account})):
            apify.reserve_run("instagram", instagram.ACTOR, "PAY_PER_EVENT", 0, actor_id="Hashtag",
                              actor_input=instagram.actor_input(hashtag="food"))
        def get(url, **kwargs):
            data = account if url.endswith("/limits") else dict(id="Reels", pricingInfos=[pricing])
            return httpx.Response(200, json={"data": data})

        with patch.dict(os.environ, APIFY_API_TOKEN="synthetic", APIFY_MONTHLY_LIMIT_USD="5", APIFY_MAX_RUN_COST_USD="0.25"), \
                patch("httpx.get", side_effect=get), patch("httpx.post", side_effect=AssertionError("chargeable dispatch")):
            with self.assertRaisesRegex(apify.BudgetUnavailable, "permitted USD 0.05"):
                collect_creator(plan)
            pricing["isPPEPlatformUsagePaidByUser"] = True
            with self.assertRaisesRegex(ValueError, "platform costs must be included"):
                collect_creator(plan)
        row, = apify.load()["runs"].values()
        self.assertEqual(row["actor"], instagram.ACTOR)
