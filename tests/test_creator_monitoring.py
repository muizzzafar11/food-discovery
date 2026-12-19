import os
import unittest
from contextlib import chdir, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from food_discovery.collectors import apify
from food_discovery.discovery.creator_inventory import EMPTY
from food_discovery.pipelines import creator_monitoring as monitoring
from food_discovery.pipelines.creator_collection import collect_creator, social_result


def manual(*profiles):
    return dict(EMPTY, creators=[dict(id="fixture", display_name="Fixture", profiles=list(profiles))])


def profile(author_id, source="instagram", **settings):
    return dict(settings, source=source, author_id=author_id)


def result(**values):
    return dict(dict(new=0, existing=0, duplicates=0, invalid=0, filtered=0, latest=None,
                     potentially_incomplete=False, returned=0, charge=Decimal("0.005")), **values)


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, INSTAGRAM_PROVIDER="apify", INSTAGRAM_ENABLED="true",
                                     TIKTOK_PROVIDER="apify", TIKTOK_ENABLED="true",
                                     APIFY_INSTAGRAM_CREATOR_ACTOR=apify.INSTAGRAM_REEL_ACTOR,
                                     APIFY_ENABLED="true", APIFY_MONTHLY_LIMIT_USD="5.00",
                                     APIFY_MAX_RUN_COST_USD="0.25"))
        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        funds = self.enterContext(patch.object(apify, "current_funds", return_value=dict(
            available=Decimal("1.00"), pending=Decimal("0.10"), unposted=Decimal("0.00"),
        )))
        self.funds = funds
        self.enterContext(patch.object(apify, "verify_actor_pricing", return_value=("actor", Decimal("0.01"))))
        self.collect = self.enterContext(patch.object(monitoring, "collect_creator"))

    def state(self, author_id="1"):
        return monitoring.read_optional(monitoring.STATE, {})["instagram"][author_id]

    def test_only_opted_in_profiles_and_dry_run_is_immutable(self):
        config = manual(profile("1"), profile("2", monitoring_enabled=True),
                        profile("3", monitoring_enabled=True, excluded=True))
        self.assertEqual(monitoring.monitor_creators(manual=config, dry_run=True), 0)
        self.assertFalse(Path("data").exists())
        self.assertIn("planned provider runs 1", self.stdout.getvalue())
        self.collect.assert_not_called()
        self.funds.assert_not_called()
        with self.assertRaisesRegex(ValueError, "not enabled"):
            monitoring.monitor_creators(source="instagram", selector="1", manual=config)
        with self.assertRaisesRegex(ValueError, "excluded"):
            monitoring.monitor_creators(source="instagram", selector="3", manual=config)

    def test_incremental_records_with_pinned_out_of_order_and_duplicate_only_results(self):
        config = manual(profile("1", monitoring_enabled=True))
        newer = dict(id="100", ownerId="1", url="https://www.instagram.com/reel/New/",
                     timestamp="2026-11-26T12:00:00Z")
        pinned = dict(id="101", ownerId="1", url="https://www.instagram.com/reel/Pinned/",
                      timestamp="2026-12-10T12:00:00Z", isPinned=True)
        older = dict(id="102", ownerId="1", url="https://www.instagram.com/reel/Older/",
                     timestamp="2026-11-10T12:00:00Z")
        self.collect.side_effect = lambda plan: dict(social_result(plan, [newer], "initial"), charge=Decimal("0.005"))
        self.assertEqual(monitoring.monitor_creators(manual=config), 0)
        self.assertEqual(self.state()["new_count"], 1)
        saved = self.state()["last_successful_at"]
        self.collect.side_effect = lambda plan: dict(social_result(plan, [pinned, newer, older], "repeat"), charge=Decimal("0.005"))
        self.assertEqual(monitoring.monitor_creators(manual=config, limit=3), 1)
        self.assertTrue(self.collect.call_args.args[0]["input"]["skipPinnedPosts"])
        self.assertIn("Filtered 1 pinned", self.stdout.getvalue())
        self.assertEqual(self.state()["new_count"], 1)
        self.assertEqual(self.state()["duplicate_count"], 1)
        self.assertEqual(self.state()["latest_published_at"], "2026-11-26T12:00:00+00:00")
        self.assertTrue(self.state()["potentially_incomplete"])
        self.assertEqual(self.state()["last_successful_at"], saved)
        self.assertEqual(monitoring.monitor_creators(manual=config), 1)
        self.assertEqual(self.state()["new_count"], 0)
        self.assertEqual(self.state()["duplicate_count"], 2)
        self.assertEqual(self.state()["outcome"], "failed")

    def test_empty_success_failures_and_invalid_results_preserve_checkpoint(self):
        config = manual(profile("1", monitoring_enabled=True))
        self.collect.return_value = result()
        self.assertEqual(monitoring.monitor_creators(manual=config), 0)
        saved = self.state()["last_successful_at"]
        self.collect.side_effect = ValueError("Provider access error")
        self.assertEqual(monitoring.monitor_creators(manual=config), 1)
        self.assertEqual(self.state()["last_successful_at"], saved)
        self.assertEqual(self.state()["outcome"], "failed")
        self.collect.side_effect = None
        self.collect.return_value = result(invalid=1, returned=1, potentially_incomplete=True)
        self.assertEqual(monitoring.monitor_creators(manual=config), 1)
        self.assertEqual(self.state()["invalid_count"], 1)
        self.assertEqual(self.state()["last_successful_at"], saved)
        self.collect.side_effect = apify.BudgetUnavailable("Budget changed before dispatch")
        monitoring.monitor_creators(manual=config)
        self.assertEqual(self.state()["last_successful_at"], saved)
        self.assertEqual(self.state()["outcome"], "skipped")

    def test_both_instagram_actors_and_tiktok_keep_checkpoints_safe(self):
        config = manual(profile("1", username="sample", monitoring_enabled=True),
                        profile("2", source="tiktok", username="sample", monitoring_enabled=True))
        reel = dict(id="100", ownerId="1", url="https://www.instagram.com/p/Reel/",
                    type="Video", productType="clips", timestamp="2026-11-26T12:00:00Z")
        video = dict(id="200", authorMeta={"id": "2"}, webVideoUrl="https://www.tiktok.com/@sample/video/200",
                     createTimeISO="2026-11-26T12:00:00Z")
        self.collect.side_effect = collect_creator
        cases = (
            ("instagram", apify.INSTAGRAM_REEL_ACTOR, reel, "skipPinnedPosts"),
            ("instagram", apify.INSTAGRAM_GENERAL_ACTOR, reel, None),
            ("tiktok", apify.TIKTOK_ACTOR, video, "excludePinnedPosts"),
        )
        with patch.object(apify, "start_run", return_value="Fixture") as start, patch.object(apify, "reconcile"), \
                patch.object(apify, "finish_run") as finish:
            for source, actor, item, pinned_flag in cases:
                env = {"APIFY_INSTAGRAM_CREATOR_ACTOR": actor} if source == "instagram" else {}
                with self.subTest(actor=actor), patch.dict(os.environ, env):
                    start.reset_mock()
                    finish.reset_mock()
                    self.assertEqual(monitoring.monitor_creators(source=source, manual=config, dry_run=True), 0)
                    start.assert_not_called()
                    finish.assert_not_called()
                    pinned = dict(item, isPinned=True)
                    finish.return_value = ({"reserved": "0.25"}, "FixtureRun", "SUCCEEDED",
                                           Decimal("0.01"), [pinned, item])
                    before = monitoring.read_optional(monitoring.STATE, {}).get(source, {}).get("1" if source=="instagram" else "2", {})
                    self.assertEqual(monitoring.monitor_creators(source=source, manual=config), 1)
                    self.assertEqual(start.call_args.args[1], actor)
                    inputs = start.call_args.args[2]
                    if pinned_flag:
                        self.assertIs(inputs[pinned_flag], True)
                    else:
                        self.assertEqual(set(inputs), {"directUrls", "resultsType", "resultsLimit"})
                        self.assertIs(start.call_args.kwargs["monitoring"], True)
                    id_ = "1" if source == "instagram" else "2"
                    state = monitoring.read_optional(monitoring.STATE, {})[source][id_]
                    self.assertTrue(state["potentially_incomplete"])
                    self.assertEqual(state.get("latest_published_at"), before.get("latest_published_at"))
                    if actor == apify.INSTAGRAM_GENERAL_ACTOR:
                        self.assertEqual((state["new_count"], state["duplicate_count"]), (0, 1))
                    finish.return_value = ({"reserved": "0.25"}, "Blocked", "SUCCEEDED",
                                           Decimal("0.01"), [{"error": "no_items"}])
                    self.assertEqual(monitoring.monitor_creators(source=source, manual=config), 1)
                    failed = monitoring.read_optional(monitoring.STATE, {})[source][id_]
                    self.assertEqual(failed.get("last_successful_at"), state.get("last_successful_at"))
                    finish.return_value = ({"reserved": "0.25"}, "Empty", "SUCCEEDED", Decimal("0.01"), [])
                    incomplete = actor == apify.INSTAGRAM_GENERAL_ACTOR
                    self.assertEqual(monitoring.monitor_creators(source=source, manual=config), int(incomplete))
                    empty = monitoring.read_optional(monitoring.STATE, {})[source][id_]
                    self.assertEqual((empty["outcome"], empty["returned_count"]), ("failed" if incomplete else "successful", 0))

    def test_cumulative_affordability_and_bounded_rotation(self):
        config = manual(*(profile(str(id_), monitoring_enabled=True) for id_ in range(1, 5)))
        self.funds.return_value["available"] = Decimal("0.30")
        self.assertEqual(monitoring.monitor_creators(manual=config, max_creators=2), 1)
        self.collect.assert_not_called()
        self.assertFalse(monitoring.STATE.exists())
        self.funds.return_value["available"] = Decimal("1.00")
        self.collect.return_value = result()
        for _ in range(2):
            self.assertEqual(monitoring.monitor_creators(manual=config, max_creators=2), 0)
        self.assertEqual([call.args[0]["author_id"] for call in self.collect.call_args_list], ["1", "2", "3", "4"])

    def test_failed_persistence_leaves_previous_success(self):
        config = manual(profile("1", monitoring_enabled=True))
        self.collect.return_value = result()
        self.assertEqual(monitoring.monitor_creators(manual=config), 0)
        previous = self.state()["last_successful_at"]
        original = monitoring.write_json_atomic

        def flaky(path, data):
            if data["instagram"]["1"]["outcome"] == "successful":
                raise OSError("Simulated checkpoint write failure")
            original(path, data)

        with patch.object(monitoring, "write_json_atomic", side_effect=flaky), self.assertRaises(OSError):
            monitoring.monitor_creators(manual=config)
        self.assertEqual(self.state()["last_successful_at"], previous)
        self.assertEqual(self.state()["outcome"], "attempting")
        self.collect.side_effect = OSError("Simulated raw persistence failure")
        self.assertEqual(monitoring.monitor_creators(manual=config), 1)
        self.assertEqual(self.state()["last_successful_at"], previous)
        self.assertEqual(self.state()["outcome"], "failed")
