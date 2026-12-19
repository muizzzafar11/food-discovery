import json
import logging
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from food_discovery.cli import main
from food_discovery.collectors import subtitle_http
from food_discovery.pipelines.transcription_pipeline import select_track, transcribe
from food_discovery.preprocessing.subtitles import SubtitleError, parse_subtitles

HOST = "v16m-webapp.tiktokcdn-us.com"
EU_HOST = "v16-webapp.tiktokcdn-eu.com"
URL = f"https://{HOST}/fixture/?mime_type=video_mp4&signature=sensitive%2Fvalue+literal"
NEW = f"https://{EU_HOST}/other/?policy=another-secret"
SOURCE_ID = "009007199254740999"
VTT = """WEBVTT

NOTE this is a provider annotation

first-caption
00:00.000 --> 00:02.500 align:start
<v Speaker><i>Chez André</i> à 12 rue des Érables.
Le shawarma coûte 12,50 $ &amp; je donne 9/10.

00:02.000 --> 00:04.000
Le shawarma coûte 12,50 $ &amp; je donne 9/10.
Je recommande le poulet halal.

00:04.000 --> 00:05.000
Merci !

00:05.000 --> 00:06.000
Merci !
"""


def track(url=URL, **metadata):
    return dict(dict(language="eng-US", source="ASR", sourceUnabbreviated="automatic speech recognition",
                     version="1:big_caption", downloadLink=url, tiktokLink=url), **metadata)


def raw_row(id_, tracks):
    return dict(source_id=id_, raw=dict(videoMeta=dict(subtitleLinks=tracks)))


class SubtitleParserTests(unittest.TestCase):
    def test_webvtt_preserves_text_and_segments_without_repeating_rolling_lines(self):
        parsed = parse_subtitles("\ufeff" + VTT.replace("\n", "\r\n"))
        self.assertEqual(parsed["subtitle_format"], "webvtt")
        self.assertEqual(parsed["transcript"],
                         "Chez André à 12 rue des Érables. Le shawarma coûte 12,50 $ & je donne 9/10. "
                         "Je recommande le poulet halal. Merci ! Merci !")
        self.assertEqual(parsed["segments"][0]["end_seconds"], 2.5)
        self.assertEqual(parsed["segments"][1]["start_seconds"], 2.0)
        self.assertEqual(len(parsed["segments"]), 4)

    def test_srt_removes_indices_and_formatting_and_keeps_repeated_speech(self):
        parsed = parse_subtitles("""1
00:01:02,040 --> 00:01:03,500
<b>Café d’été</b> — €15 et 8/10.

2
00:01:04,000 --> 00:01:05,000
Oui, oui.
""")
        self.assertEqual(parsed["subtitle_format"], "srt")
        self.assertEqual(parsed["transcript"], "Café d’été — €15 et 8/10. Oui, oui.")
        self.assertAlmostEqual(parsed["segments"][0]["start_seconds"], 62.04)

    def test_tiktok_json_and_rejection_of_error_or_unsupported_payloads(self):
        parsed = parse_subtitles(json.dumps({"utterances": [
            {"text": "Glace à l’érable", "start_time": 180, "end_time": 2500},
        ]}))
        self.assertEqual(parsed["subtitle_format"], "tiktok_json")
        self.assertEqual(parsed["segments"], [dict(start_seconds=0.18, end_seconds=2.5, text="Glace à l’érable")])
        for body, reason in (
            ('{"error":"blocked"}', "invalid_response"),
            ('{"utterances":[]}', "empty_transcript"),
            (json.dumps({"utterances": [{"text": "\ud800", "start_time": 0, "end_time": 1}]}),
             "invalid_response"),
            ('{"utterances":[{"text":"word","start_time":null,"end_time":5}]}', "invalid_response"),
            ("WEBVTT\n\n00:04.000 --> 00:02.000\nBroken", "invalid_response"),
            ("WEBVTT\n\nNOTE only a note", "empty_transcript"),
            ("<html>Blocked</html>", "invalid_response"),
            ("plain video description", "unsupported_format"),
        ):
            with self.subTest(reason=reason, body=body), self.assertRaisesRegex(SubtitleError, reason):
                parse_subtitles(body)


class SubtitleHTTPTests(unittest.TestCase):
    def request(self, handler, url=URL):
        with httpx.Client(transport=httpx.MockTransport(handler), trust_env=False) as client:
            return subtitle_http.fetch_subtitle(client, url)

    def test_safe_redirect_preserves_signature_and_uses_no_credentials(self):
        requests = []

        def handler(request):
            requests.append(request)
            self.assertNotIn("Cookie", request.headers)
            self.assertNotIn("Authorization", request.headers)
            if len(requests) == 1:
                return httpx.Response(302, headers={"Location": NEW, "Set-Cookie": "tracking=test; Path=/"})
            return httpx.Response(200, text=VTT, headers={"Content-Type": "video/mp4"})

        with self.assertNoLogs("httpx", level=logging.INFO):
            self.assertEqual(self.request(handler), VTT)
        self.assertEqual(requests[0].url.raw_path, b"/fixture/?mime_type=video_mp4&signature=sensitive%2Fvalue+literal")
        self.assertEqual(str(requests[1].url), NEW)

    def test_unsafe_destinations_and_redirects_are_never_requested(self):
        for value in (f"http://{HOST}/file", f"https://{HOST}.example.org/file",
                      f"https://user@{HOST}/file", f"https://{HOST}:444/file", "https://127.0.0.1/private",
                      f"https://{HOST}/file#fragment"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(SubtitleError, "invalid_url"):
                    self.request(lambda _: self.fail("unsafe URL requested"), value)
                calls = []

                def redirect(request):
                    calls.append(request)
                    return httpx.Response(302, headers={"Location": value})

                with self.assertRaisesRegex(SubtitleError, "unsafe_redirect"):
                    self.request(redirect)
                self.assertEqual(len(calls), 1)

    def test_bounded_redirect_chain(self):
        calls = []

        def redirect(request):
            calls.append(request)
            return httpx.Response(302, headers={"Location": "/same"})

        with self.assertRaisesRegex(SubtitleError, "unsafe_redirect"):
            self.request(redirect)
        self.assertEqual(len(calls), subtitle_http.MAX_REDIRECTS + 1)

    def test_declines_binary_after_probe(self):
        chunks = []

        class Media(httpx.SyncByteStream):
            def __iter__(self):
                chunks.append("probe")
                yield b"\x00\x00\x00 ftyp" + b"\x00" * subtitle_http.PROBE_BYTES
                self.fail_on_continuation()

            @staticmethod
            def fail_on_continuation():
                raise AssertionError("media read past the bounded probe")

        with self.assertRaisesRegex(SubtitleError, "unsupported_format"):
            self.request(lambda _: httpx.Response(200, stream=Media()))
        self.assertEqual(chunks, ["probe"])

    def test_oversize_from_headers_or_stream(self):
        for response in (
            httpx.Response(200, headers={"Content-Length": str(subtitle_http.MAX_BYTES + 1)}),
            httpx.Response(200, stream=httpx.ByteStream(b"WEBVTT\n" + b"x" * subtitle_http.MAX_BYTES)),
        ):
            with self.assertRaisesRegex(SubtitleError, "response_too_large"):
                self.request(lambda _: response)

    def test_http_errors_and_explicit_expiry(self):
        cases = (
            (403, "denied", "access_denied"),
            (403, '{"error":{"code":"ExpiredToken"}}', "expired"),
            (403, "<Error><Code>RequestExpired</Code></Error>", "expired"),
            (404, "", "not_found"),
            (429, "", "rate_limited"),
            (503, "", "server_error"),
            (200, "", "empty_transcript"),
            (200, "  ", "empty_transcript"),
            (200, "<!DOCTYPE html><html>Sign in</html>", "invalid_response"),
        )
        for status, body, failure in cases:
            with self.subTest(status=status, failure=failure), self.assertRaisesRegex(SubtitleError, failure):
                self.request(lambda _: httpx.Response(status, text=body))

    def test_timeout_and_transport_errors_hide_url(self):
        for error, status in ((httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "network_error")):
            def fail(_):
                raise error(URL)

            with self.assertRaises(SubtitleError) as caught:
                self.request(fail)
            self.assertEqual(str(caught.exception), status)


class TranscriptionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.path = Path("data/transcripts/tiktok.json")
        self.failures = Path("data/failed/transcription/tiktok.json")
        self.enterContext(patch("food_discovery.collectors.apify.start_run", side_effect=AssertionError("Apify call")))
        self.enterContext(patch("food_discovery.pipelines.extraction_pipeline.extract_food_data",
                                side_effect=AssertionError("AI call")))

    def save_raw(self, rows, source="tiktok"):
        path = Path("data/raw") / f"{source}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(source=source, videos=rows)))
        return path

    def connect(self, handler):
        client = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
        return patch("food_discovery.pipelines.transcription_pipeline.httpx.Client", return_value=client)

    def test_language_and_source_priority_and_malformed_metadata(self):
        entries = [track(language="fra-CA", source="human", sourceUnabbreviated=None),
                   track(language="en_US", source="ASR"),
                   track(NEW, language="English", source="original", sourceUnabbreviated=None)]
        selected, reason = select_track(entries)
        self.assertIsNone(reason)
        self.assertEqual((selected["url"], selected["language"], selected["subtitle_source"]),
                         (NEW, "English", "original"))
        self.assertEqual(select_track(entries[:1])[0]["language"], "fra-CA")
        self.assertIsNone(select_track([track(language=None)])[0]["language"])
        self.assertEqual(select_track([track(tiktokLink=NEW, downloadLink="https://example.test/video")])[0]["url"], NEW)
        for metadata, status in ((None, "no_subtitle_metadata"), ([], "no_subtitle_metadata"),
                                 ({}, "no_usable_track"), ([None], "no_usable_track"),
                                 ([track("http://unsafe.example/file")], "invalid_url")):
            self.assertEqual(select_track(metadata), (None, status))

    def test_dry_run_never_writes_or_contacts_a_provider(self):
        self.save_raw([raw_row(SOURCE_ID, [track()]), raw_row("2", None), {"source_id": "3"}])
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        with patch("httpx.Client", side_effect=AssertionError("HTTP client initialized")), \
                patch("food_discovery.pipelines.transcription_pipeline.write_json_atomic",
                      side_effect=AssertionError("write")):
            self.assertEqual(main(["transcribe", "--source", "tiktok", "--dry-run"]), 0)
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()})
        self.assertIn("Videos with subtitle metadata: 1 | Without: 2", self.output.getvalue())
        self.assertIn("No subtitle access or response format has been verified", self.output.getvalue())

    def test_no_transcript_is_inferred_from_youtube_or_instagram(self):
        rows = {"youtube": {"id": "id_yt", "contentDetails": {"caption": "true"},
                            "snippet": {"description": "a video"}},
                "instagram": {"source_id": "123", "description": "a reel",
                              "raw": {"caption": "post caption", "transcript": "provider-generated transcript"}}}
        for source, row in rows.items():
            self.save_raw([row], source)
            with patch("httpx.Client", side_effect=AssertionError("provider request")):
                self.assertEqual(transcribe(source), 0)
            failure_file = self.failures.with_name(f"{source}.json")
            self.assertEqual(json.loads(failure_file.read_text())["failures"][0]["reason"], "no_subtitle_metadata")
            self.assertFalse(self.path.with_name(f"{source}.json").exists())

    def test_eligible_limit_ignores_missing_tracks_and_selects_exact_ids(self):
        self.save_raw([raw_row("0", []), raw_row(SOURCE_ID, [track()]), raw_row("2", [track(NEW)])])
        seen = []
        with self.connect(lambda request: (seen.append(str(request.url)), httpx.Response(200, text=VTT))[1]):
            self.assertEqual(transcribe("tiktok", limit=1), 0)
        self.assertEqual(seen, [URL])
        self.assertEqual(json.loads(self.path.read_text())["videos"][0]["source_id"], SOURCE_ID)
        with self.connect(lambda request: httpx.Response(200, text=VTT)):
            self.assertEqual(main(["transcribe", "--source", "tiktok", "--source-ids", "2"]), 0)
        for argv in (["--source-ids", SOURCE_ID.lstrip("0")], ["--limit", "0"]):
            with self.subTest(argv=argv), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                main(["transcribe", "--source", "tiktok", *argv])
            self.assertEqual(caught.exception.code, 2)

    def test_url_dedup_partial_success_and_idempotent_rerun(self):
        raw = self.save_raw([raw_row(SOURCE_ID, [track()]), raw_row("2", [track()]), raw_row("3", [track(NEW)]),
                             raw_row("4", [])])
        raw_before = raw.read_bytes()
        protected = Path("data/extracted/tiktok.json")
        protected.parent.mkdir()
        protected.write_text('{"videos": []}')
        calls = []

        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(200, text=VTT) if str(request.url) == URL else httpx.Response(403)

        with self.connect(respond):
            self.assertEqual(transcribe("tiktok"), 1)
        self.assertEqual(calls, [URL, NEW])
        content = self.path.read_bytes()
        rows = json.loads(content)["videos"]
        self.assertEqual([row["source_id"] for row in rows], [SOURCE_ID, "2"])
        self.assertEqual(rows[0]["subtitle_version"], "1:big_caption")
        self.assertEqual(rows[0]["method"], "native_subtitles")
        self.assertNotIn(b"sensitive", content)
        self.assertNotIn(b"another-secret", self.failures.read_bytes())
        self.assertEqual(raw.read_bytes(), raw_before)
        self.assertEqual(protected.read_text(), '{"videos": []}')
        calls.clear()
        with self.connect(respond):
            self.assertEqual(transcribe("tiktok"), 1)
        self.assertEqual(calls, [NEW])
        self.assertEqual(self.path.read_bytes(), content)
        with self.connect(lambda _: httpx.Response(200, text=VTT)):
            self.assertEqual(transcribe("tiktok"), 0)
        self.assertEqual([row["source_id"] for row in json.loads(self.failures.read_text())["failures"]], ["4"])

    def test_failed_force_preserves_success_and_rate_limit_defers_remaining(self):
        self.save_raw([raw_row("1", [track()]), raw_row("2", [track(NEW)])])
        with self.connect(lambda _: httpx.Response(200, text=VTT)):
            self.assertEqual(transcribe("tiktok"), 0)
        before = self.path.read_bytes()
        calls = []

        def limited(request):
            calls.append(str(request.url))
            return httpx.Response(429)

        with self.connect(limited):
            self.assertEqual(transcribe("tiktok", force=True), 1)
        self.assertEqual(calls, [URL])
        self.assertEqual(self.path.read_bytes(), before)
        failure, = json.loads(self.failures.read_text())["failures"]
        self.assertEqual((failure["reason"], failure["retained_previous"]), ("rate_limited", True))
        self.assertIn("Deferred after rate limiting: 1", self.output.getvalue())

    def test_failed_atomic_replace_keeps_previous_json(self):
        self.save_raw([raw_row("1", [track()])])
        with self.connect(lambda _: httpx.Response(200, text=VTT)):
            self.assertEqual(transcribe("tiktok"), 0)
        before = self.path.read_bytes()
        with self.connect(lambda _: httpx.Response(200, text=VTT)), \
                patch.object(Path, "replace", side_effect=OSError("simulated write failure")):
            with self.assertRaises(OSError):
                transcribe("tiktok", force=True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual({file.name for file in self.path.parent.iterdir()}, {"tiktok.json", "tiktok.lock"})
