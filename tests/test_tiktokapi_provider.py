import io
import json
import os
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from food_discovery.cli import main
from food_discovery.collectors import apify
from food_discovery.collectors.social_media import tiktok, tiktokapi_provider

VIDEO_ID = "7533731959172861206"
URL = f"https://www.tiktok.com/@creator/video/{VIDEO_ID}"


class TikTokApiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"TIKTOK_PROVIDER": "tiktokapi", "TIKTOKAPI_ENABLED": "true"},
                                     clear=True))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.apify = self.enterContext(patch.object(apify, "request", side_effect=AssertionError("Apify request")))
        self.item = dict(id=VIDEO_ID, desc="Ottawa shawarma", author={"id": VIDEO_ID, "uniqueId": "creator"},
                         createTime=1754083665, stats={"diggCount": 100}, video={"cover": "https://cdn.test/cover"})
        doc = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"statusCode": 0, "itemInfo": {"itemStruct": self.item}}}}
        state = SimpleNamespace(count=AsyncMock(return_value=1),
                                first=SimpleNamespace(text_content=AsyncMock(return_value=json.dumps(doc))))
        self.page = SimpleNamespace(url=URL, goto=AsyncMock(return_value=SimpleNamespace(status=200)),
                                    locator=MagicMock(return_value=state))
        self.context = SimpleNamespace(close=AsyncMock(), route=AsyncMock(), new_page=AsyncMock(return_value=self.page))
        self.browser = SimpleNamespace(new_context=AsyncMock(return_value=self.context), close=AsyncMock())
        self.manager = MagicMock()
        self.manager.__aenter__.return_value = SimpleNamespace(chromium=SimpleNamespace(
            launch=AsyncMock(return_value=self.browser)
        ))
        self.playwright = SimpleNamespace(async_playwright=MagicMock(return_value=self.manager),
                                          Error=type("PlaywrightError", (Exception,), {}),
                                          TimeoutError=type("PlaywrightTimeoutError", (Exception,), {}))
        self.api = MagicMock()
        self.api.video.return_value = SimpleNamespace(as_dict=self.item)
        self.library = SimpleNamespace(TikTokApi=MagicMock(return_value=self.api))
        self.loader = self.enterContext(patch.object(tiktokapi_provider, "import_module",
                                        side_effect=lambda name: self.library if name == "TikTokApi" else self.playwright))

    def test_cli_public_lookup_and_cleanup(self):
        self.assertEqual(main(["collect", "--source", "tiktok", "--url", URL]), 0)
        self.context.close.assert_awaited_once()
        self.browser.close.assert_awaited_once()
        self.manager.__aexit__.assert_awaited_once()
        self.browser.new_context.assert_awaited_once_with(java_script_enabled=False, service_workers="block")
        self.api.video.assert_called_once_with(data=self.item)
        self.api.create_sessions.assert_not_called()
        row, = json.loads(tiktok.RAW_PATH.read_bytes())["videos"]
        self.assertEqual((row["provider"], row["source_id"], row["author_id"]), ("tiktokapi", VIDEO_ID, VIDEO_ID))
        self.assertEqual(row["description"], "Ottawa shawarma")
        self.apify.assert_not_called()
        self.assertFalse(apify.LEDGER.exists())

    def test_route_allows_only_requested_html_document(self):
        tiktokapi_provider.collect(URL)
        route_handler = self.context.route.call_args.args[1]
        import asyncio
        for url, navigation, allowed in ((URL, True, True), (URL, False, False),
                                          ("https://www.tiktok.com/login", True, False)):
            route = SimpleNamespace(request=SimpleNamespace(url=url, is_navigation_request=lambda: navigation),
                                    continue_=AsyncMock(), abort=AsyncMock())
            asyncio.run(route_handler(route))
            self.assertEqual(route.continue_.await_count, int(allowed))
            self.assertEqual(route.abort.await_count, int(not allowed))

    def test_disabled_preview_and_unsupported_do_not_import_browser(self):
        with patch.dict(os.environ, {"TIKTOKAPI_ENABLED": "false"}), self.assertRaises(SystemExit):
            main(["collect", "--source", "tiktok", "--url", URL])
        self.assertEqual(main(["collect", "--source", "tiktok", "--url", URL, "--dry-run"]), 0)
        for kwargs in ({"query": "food"}, {"hashtag": "food"}):
            with self.assertRaisesRegex(ValueError, "explicit video URLs only"):
                tiktokapi_provider.collect(None, **kwargs)
        self.loader.assert_not_called()
        self.assertFalse(Path("data").exists())

    def test_missing_dependency_and_browser(self):
        launch = self.manager.__aenter__.return_value.chromium.launch
        launch.side_effect = self.playwright.Error("Executable doesn't exist")
        with self.assertRaisesRegex(ValueError, "playwright install chromium"):
            tiktokapi_provider.collect(URL)
        self.manager.__aexit__.assert_awaited_once()
        self.loader.side_effect = ImportError()
        with self.assertRaisesRegex(ValueError, "uv sync --locked --extra tiktokapi"):
            tiktokapi_provider.collect(URL)

    def test_denial_empty_response_timeout_and_invalid_json_cleanup(self):
        for status, message in ((401, "authentication"), (403, "restricts access"), (429, "rate-limited"),
                                (404, "could not find"), (None, "empty video response")):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, message):
                self.page.goto.return_value = None if status is None else SimpleNamespace(status=status)
                tiktokapi_provider.collect(URL)
        self.page.goto.side_effect = self.playwright.TimeoutError("private")
        with self.assertRaisesRegex(ValueError, "timed out"):
            tiktokapi_provider.collect(URL)
        self.page.goto.side_effect = None
        self.page.goto.return_value = SimpleNamespace(status=200)
        self.page.locator.return_value.first.text_content.return_value = "invalid"
        with self.assertRaisesRegex(ValueError, "invalid or missing"):
            tiktokapi_provider.collect(URL)
        self.assertEqual(self.context.close.await_count, 7)
        self.assertEqual(self.browser.close.await_count, 7)
        self.assertFalse(tiktok.RAW_PATH.exists())

    def test_cross_provider_preserves_existing_richer_record(self):
        apify_row = dict(id=VIDEO_ID, webVideoUrl=URL, text="food", locationMeta={"locationName": "Ottawa"})
        tiktok.merge_videos([apify_row], "RunA", tiktok.actor_input(hashtag="food"))
        before = tiktok.RAW_PATH.read_bytes()
        self.assertEqual(tiktokapi_provider.collect(URL), 0)
        self.assertEqual(tiktok.RAW_PATH.read_bytes(), before)

    def test_only_verified_pre_start_affordability_can_fall_back(self):
        with patch.dict(os.environ, {"TIKTOK_PROVIDER": "apify", "SOCIAL_AUTO_FALLBACK": "true"}), \
                patch("food_discovery.collectors.social_config.alternative_available", return_value=True), \
                patch("food_discovery.cli.collect_apify") as primary, \
                patch.object(tiktokapi_provider, "collect", return_value=0) as alternative:
            primary.side_effect = apify.BudgetUnavailable("Verified budget shortfall")
            self.assertEqual(main(["collect", "--source", "tiktok", "--url", URL]), 0)
            alternative.assert_called_once_with(URL, limit=None)
            alternative.reset_mock()
            for flags, error in ((["--hashtag", "food"], apify.BudgetUnavailable("Verified budget shortfall")),
                                 (["--url", URL], ValueError("Run creation unverified"))):
                primary.side_effect = error
                with self.assertRaises(SystemExit):
                    main(["collect", "--source", "tiktok", *flags])
                alternative.assert_not_called()
            primary.side_effect = None
            primary.return_value = 0
            self.assertEqual(main(["collect", "--source", "tiktok", "--url", URL]), 0)
            alternative.assert_not_called()
