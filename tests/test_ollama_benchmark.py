import asyncio
import json
import os
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

import httpx

from food_discovery.ai import ollama_provider as ollama
from food_discovery.benchmark import runner, system
from food_discovery.benchmark.quality import compare_video, scores
from food_discovery.extraction.ai_extractor import ExtractionError
from food_discovery.validation.extraction_validator import BatchIntegrityError, validate_extraction

PROVIDER = "food_discovery.ai.ollama_provider"
RUNNER = "food_discovery.benchmark.runner"
META = {"context_limit": 32768, "digest": "test-digest"}
MODEL = ollama.MODELS[0]
VIDEO = {"source_id": "a", "title": "Dinner", "description": "Pizza for $5"}


def response_content(value, **extra):
    return {
        "message": {"content": value}, "done": True, "done_reason": "stop",
        "eval_count": 100, "eval_duration": 2_000_000_000, **extra,
    }


def record(**extra):
    return dict({"source_id": "a", "schema_version": 2, "summary": "Dinner",
                 "needs_more_information": False, "sellers": [], "events": [],
                 "unassigned_food_items": []}, **extra)


class OllamaProviderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch(f"{PROVIDER}.load_dotenv"))
        self.settings = ollama.OllamaSettings(model=MODEL)

    def test_configuration_and_default(self):
        self.assertEqual(ollama.extraction_provider(), "codex")
        with patch.dict(os.environ, {"AI_EXTRACTION_PROVIDER": "ollama", "OLLAMA_TIMEOUT_SECONDS": "50"}):
            self.assertEqual(ollama.extraction_provider(), "ollama")
            self.assertEqual(ollama.OllamaSettings.from_env().timeout, 50)

    def test_loopback_and_configuration_enforcement(self):
        for key, value in (
            ("OLLAMA_BASE_URL", "http://127.0.0.1:11434@external.invalid"),
            ("OLLAMA_BASE_URL", "http://external.invalid"),
            ("OLLAMA_EXTRACTION_MODEL", "qwen3.5:9b"),
            ("OLLAMA_TIMEOUT_SECONDS", "0"),
            ("OLLAMA_CONTEXT_LENGTH", "80000"),
        ):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                with self.assertRaises(ExtractionError):
                    ollama.OllamaSettings.from_env()

    def test_structured_request_and_timing(self):
        payload = response_content(json.dumps({"videos": [record()]}))
        with patch(f"{PROVIDER}.request", return_value=payload) as request:
            result, metrics = ollama.extract_ollama([VIDEO], self.settings, metadata=META)
        self.assertEqual(result["videos"], [record()])
        self.assertEqual(metrics["eval_duration_seconds"], 2)
        body = request.call_args.kwargs["payload"]
        self.assertEqual(body["format"]["type"], "object")
        self.assertEqual(json.loads(body["messages"][1]["content"]), [VIDEO])
        self.assertFalse(body["think"])
        self.assertFalse(body["truncate"])

    def test_invalid_json_missing_schema_and_truncation(self):
        for response in (
            response_content("{"),
            response_content('{"videos":[],"videos":[]}'),
            response_content("[]"),
            response_content('{"videos":[NaN]}'),
            response_content('{"videos":[]}', done_reason="length"),
            response_content('{"videos":[]}', done=False),
        ):
            with patch(f"{PROVIDER}.request", return_value=response):
                with self.assertRaises(ExtractionError):
                    ollama.extract_ollama([VIDEO], self.settings, metadata=META)

    def test_no_truncation_for_oversized_input(self):
        with patch(f"{PROVIDER}.request") as request:
            with self.assertRaisesRegex(ExtractionError, "context"):
                ollama.extract_ollama([dict(VIDEO, transcript="x" * 40_000)], self.settings, metadata=META)
            request.assert_not_called()

    def test_unavailable_and_remote_models(self):
        for listing in ({"models": []}, {"models": [{"name": MODEL, "remote_model": MODEL}]}):
            with patch(f"{PROVIDER}.request", side_effect=[listing, {}]):
                with self.assertRaises(ExtractionError):
                    ollama.model_metadata(MODEL)

    def test_timeout_and_http_client_configuration(self):
        with patch(f"{PROVIDER}.httpx.Client") as client:
            instance = client.return_value.__enter__.return_value
            instance.request.side_effect = httpx.ReadTimeout("test")
            with self.assertRaisesRegex(ExtractionError, "timed out"):
                ollama.request("/api/tags")
            self.assertFalse(client.call_args.kwargs["trust_env"])
            self.assertFalse(client.call_args.kwargs["follow_redirects"])

    def test_stream_monitors_before_first_token(self):
        class StalledResponse:
            is_error = False

            def raise_for_status(self):
                pass

            async def aiter_lines(self):
                await asyncio.sleep(60)
                yield ""

        monitor = MagicMock(side_effect=system.HardwareLimit("unsafe memory pressure"))
        with patch(f"{PROVIDER}.httpx.AsyncClient") as client:
            instance = client.return_value.__aenter__.return_value
            instance.stream.return_value.__aenter__.return_value = StalledResponse()
            with self.assertRaisesRegex(system.HardwareLimit, "unsafe memory"):
                ollama.request("/api/chat", payload={}, timeout=5, monitor=monitor)
        monitor.assert_called_once()

    def test_normal_pipeline_has_no_codex_fallback(self):
        with TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, {"AI_EXTRACTION_PROVIDER": "ollama"}):
            from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline
            Path("data/processed").mkdir(parents=True)
            Path("data/processed/youtube.json").write_text(json.dumps(
                {"videos": [dict(VIDEO, relevance={"status": "relevant"})]}
            ))
            with patch(f"{PROVIDER}.extract_ollama", side_effect=ExtractionError("timed out")), patch(
                "food_discovery.pipelines.extraction_pipeline.codex_command"
            ) as codex:
                with self.assertRaisesRegex(ExtractionError, "timed out"):
                    run_extraction_pipeline("youtube")
                codex.assert_not_called()
                self.assertFalse(Path("data/extracted/youtube.json").exists())


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.settings = ollama.OllamaSettings(model=MODEL)
        self.entry = {"source": "youtube", "input": VIDEO, "input_hashes": {"input_hash": "fixture"},
                      "processed": VIDEO, "transcript": {"transcript": None}}
        self.directory = Path("data/benchmarks/ollama/run/qwen3.5-2b")

    def test_validation_rejects_unexpected_duplicate_missing_and_invalid(self):
        for results in ([record(), record()], [], [record(events="bad schema")]):
            accepted, failed, _ = validate_extraction([VIDEO], {"videos": results}, "youtube", previous={})
            self.assertEqual(accepted, [])
            self.assertIn("a", failed)
        with self.assertRaises(BatchIntegrityError):
            validate_extraction([VIDEO], {"videos": [record(source_id="changed")]}, "youtube", previous={})

    def test_retry_checkpoint_resume_and_compatibility(self):
        watch = MagicMock()
        with patch(f"{RUNNER}.extract_ollama", side_effect=[
            ExtractionError("response truncated"), ({"videos": [record()]}, {"eval_count": 500}),
        ]) as extract:
            checkpoint = runner.infer(self.entry, META, self.settings, watch, self.directory, "identity")
            self.assertEqual(checkpoint["video"]["source_id"], "a")
            self.assertEqual(extract.call_args_list[1].kwargs["output_tokens"], 6144)
            self.assertEqual(len(list((self.directory / "failures").rglob("*.json"))), 1)
            self.assertEqual(runner.infer(self.entry, META, self.settings, watch, self.directory, "identity"),
                             checkpoint)
            self.assertEqual(extract.call_count, 2)
            with self.assertRaisesRegex(ExtractionError, "Checkpoint identity"):
                runner.infer(self.entry, dict(META, digest="other"), self.settings, watch,
                             self.directory, "identity")
        self.assertFalse(Path("data/extracted").exists())
        stats = runner.performance([checkpoint])
        self.assertEqual(stats["failed_attempts"], 1)
        self.assertEqual(stats["output_tokens"], 500)
        self.assertEqual(stats["successful"], 1)

    def test_protected_artifacts_exclude_benchmark_and_detect_mutation(self):
        Path("data/extracted").mkdir(parents=True)
        baseline = Path("data/extracted/youtube.json")
        baseline.write_text("{}")
        originals = runner.protected_files()
        runner.write_rows(self.directory, {("youtube", "a"): record()})
        runner.verify_protection(originals)
        baseline.write_text('{"edited": true}')
        with self.assertRaisesRegex(ExtractionError, "Protected"):
            runner.verify_protection(originals)
        with self.assertRaisesRegex(ExtractionError, "isolated"):
            runner.within_benchmarks(Path("data/extracted"))

    def test_model_reuse_and_storage_guard(self):
        state = {"running": True, "installed": [{"name": MODEL}]}
        with patch.object(system, "ollama_state", return_value=state), patch.object(
            system, "model_storage", return_value=(Path("models"), system.GIB)
        ), patch.object(system, "model_metadata", return_value=META), patch.object(system.subprocess, "run") as cmd:
            self.assertTrue(system.provision_model("ollama", MODEL)["reused"])
            with self.assertRaises(system.HardwareLimit):
                system.provision_model("ollama", ollama.MODELS[1])
            cmd.assert_not_called()

    def test_model_switch_unloads_only_benchmark_owned_tag(self):
        idle = {"running": True, "loaded": []}
        watch = MagicMock()
        watch.samples = []
        watch.report.return_value = {}
        with (
            patch(f"{RUNNER}.MemoryWatch", return_value=watch),
            patch(f"{RUNNER}.provision_model", return_value=META),
            patch(f"{RUNNER}.ollama_state", return_value=idle),
            patch(f"{RUNNER}.inspect_command", return_value=None),
            patch(f"{RUNNER}.infer", return_value={"video": record(), "attempts": []}),
            patch(f"{RUNNER}.request", side_effect=[
                {"models": [{"name": MODEL}, {"name": "unrelated"}]},
                {"done": True},
                {"models": [{"name": "unrelated"}]},
            ]) as request,
        ):
            status = runner.run_model(self.directory.parent, MODEL, [self.entry], "id", 1, "ollama", 0, "test")
        self.assertTrue(status["unload_verified"])
        self.assertEqual(request.call_args_list[1].kwargs["payload"]["model"], MODEL)

    def test_identical_unnamed_sellers_remain_distinct(self):
        unnamed = dict(name=None, address=None, price=5, currency="CAD", mapped_food_items=[],
                       food_items=[])
        baseline = record(sellers=[unnamed, dict(unnamed, price=12)], mapped_unassigned_food_items=[])
        identical = dict(baseline, sellers=list(reversed(baseline["sellers"])))
        metrics, issues, matched = compare_video(baseline, identical, VIDEO)
        self.assertEqual(matched, {0: 1, 1: 0})
        self.assertEqual(metrics["seller"]["matched"], 2)
        self.assertEqual(issues, [])

    def test_quality_scope_duplicates_and_claims(self):
        def seller(name, food, **extra):
            return dict(name=name, address=None, food_items=[], mapped_food_items=food, **extra)

        def meal(**extra):
            return dict({"name": "Pizza", "prices": [{"amount": 5, "currency": "CAD"}],
                         "ratings": [{"rating": 5, "rating_scale": 10}]}, **extra)

        def mapped(*sellers):
            return record(sellers=list(sellers), mapped_unassigned_food_items=[])

        left = mapped(seller("Alpha", [meal()]), seller("Beta", []), seller("Missing", []))
        right = mapped(seller("Alpha", []), seller("Beta", [
            meal(prices=[{"amount": 5, "currency": "USD"}],
                 ratings=[{"rating": 5, "rating_scale": 5}], claims=[{"attribute": "halal"}]),
            meal(),
        ]))
        samples, issues, matched = compare_video(left, right, VIDEO)
        self.assertEqual(len(matched), 2)
        self.assertEqual(samples["food"]["matched"], 0)
        self.assertEqual(samples["food"]["candidate"], 2)
        self.assertTrue(any(i["field"] == "claims" for i in issues))
        matched_food, _, _ = compare_video(
            mapped(seller("Alpha", [meal()])),
            mapped(seller("Alpha", [meal(prices=[{"amount": 5, "currency": "USD"}],
                                        ratings=[{"rating": 5, "rating_scale": 5}])])),
            VIDEO,
        )
        self.assertEqual(matched_food["prices"]["matched"], 0)
        self.assertEqual(matched_food["ratings"]["matched"], 0)
        self.assertEqual(scores(2, 3, 1)["f1"], .4)
        self.assertIsNone(scores(0, 0, 0)["f1"])
