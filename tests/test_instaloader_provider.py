import io
import json
import os
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from food_discovery.cli import main
from food_discovery.collectors import apify
from food_discovery.collectors.social_media import instagram, instaloader_provider

URL = "https://www.instagram.com/reel/Test_Reel/"
MEDIA_ID = 3759894870669155149


class InstaloaderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {"INSTAGRAM_PROVIDER": "instaloader",
                                                 "INSTALOADER_ENABLED": "true"}, clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.apify_call = self.enterContext(patch.object(apify, "request", side_effect=AssertionError("Apify call")))
        self.loader = MagicMock()
        self.loader.__enter__.return_value = self.loader
        self.post = SimpleNamespace(
            shortcode="Test_Reel", is_video=True, mediaid=MEDIA_ID, owner_profile=SimpleNamespace(is_private=False),
            caption="Shawarma in Ottawa", owner_username="example", owner_id=100,
            date_utc=datetime(2026, 1, 1, tzinfo=UTC), url="https://img.test/art.jpg", caption_hashtags=["food"],
            caption_mentions=[], likes=42, comments=4,
        )
        error_names = ("LoginRequiredException", "QueryReturnedNotFoundException", "TooManyRequestsException",
                       "AbortDownloadException", "PrivateProfileNotFollowedException", "InstaloaderException")
        self.exceptions = SimpleNamespace(**{name: type(name, (Exception,), {}) for name in error_names})
        self.library = SimpleNamespace(Instaloader=MagicMock(return_value=self.loader), exceptions=self.exceptions,
                                       Post=SimpleNamespace(from_shortcode=MagicMock(return_value=self.post)))
        self.module = self.enterContext(patch.object(instaloader_provider, "import_module", return_value=self.library))

    def test_disabled_and_offline_plan(self):
        with patch.dict(os.environ, {"INSTALOADER_ENABLED": "false"}), self.assertRaises(SystemExit):
            main(["collect", "--source", "instagram", "--url", URL])
        self.assertEqual(main(["collect", "--source", "instagram", "--url", URL, "--dry-run"]), 0)
        self.module.assert_not_called()
        self.apify_call.assert_not_called()
        self.assertFalse(apify.LEDGER.exists())

    def test_missing_dependency_and_unsupported_methods(self):
        self.module.side_effect = ImportError()
        for kwargs, message in (({"hashtag": "food"}, "requires Instagram authentication"),
                                ({"query": "food"}, "does not support keyword"),
                                ({"url": "https://fake.test/reel/ABC/"}, "full public")):
            with self.assertRaisesRegex(ValueError, message):
                instaloader_provider.collect(**{"url": None, **kwargs})
        self.module.assert_not_called()
        with self.assertRaisesRegex(ValueError, "--extra instaloader"):
            instaloader_provider.collect(URL)

    def test_retrieve_metadata_and_deduplicate_apify(self):
        self.assertEqual(main(["collect", "--source", "instagram", "--url", URL]), 0)
        self.library.Post.from_shortcode.assert_called_once_with(self.loader.context, "Test_Reel")
        self.loader.__exit__.assert_called_once()
        settings = self.library.Instaloader.call_args.kwargs
        self.assertEqual(settings["max_connection_attempts"], 1)
        self.assertFalse(settings["iphone_support"])
        row, = json.loads(instagram.RAW_PATH.read_bytes())["videos"]
        self.assertEqual((row["provider"], row["source_id"], row["author_id"]),
                         ("instaloader", str(MEDIA_ID), "100"))
        self.assertEqual(row["collection"]["method"], "url")
        self.assertFalse(apify.LEDGER.exists())
        self.apify_call.assert_not_called()
        record = dict(id=str(MEDIA_ID), shortCode="Test_Reel", url=URL, productType="clips")
        self.assertEqual(instagram.merge_reels([record], "ActorRun", instagram.actor_input(hashtag="food"))["existing"], 1)

    def test_richer_apify_record_remains_intact(self):
        record = dict(id=str(MEDIA_ID), shortCode="Test_Reel", url=URL, productType="clips",
                      caption="More complete caption", locationName="Ottawa")
        instagram.merge_reels([record], "ActorRun", instagram.actor_input(hashtag="food"))
        before = instagram.RAW_PATH.read_bytes()
        instaloader_provider.collect(URL)
        self.assertEqual(instagram.RAW_PATH.read_bytes(), before)

    def test_platform_errors_and_malformed_metadata_abort(self):
        for name, message in (
            ("LoginRequiredException", "requires authentication"),
            ("PrivateProfileNotFollowedException", "restricts access"),
            ("QueryReturnedNotFoundException", "could not find"),
            ("TooManyRequestsException", "rate-limited"),
            ("InstaloaderException", "could not retrieve"),
        ):
            self.library.Post.from_shortcode.side_effect = getattr(self.exceptions, name)("sensitive")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message) as error:
                instaloader_provider.collect(URL)
            self.assertNotIn("sensitive", str(error.exception))
        self.library.Post.from_shortcode.side_effect = None
        self.post.mediaid = None
        with self.assertRaisesRegex(ValueError, "invalid media ID"):
            instaloader_provider.collect(URL)
        self.assertFalse(instagram.RAW_PATH.exists())
        self.apify_call.assert_not_called()
