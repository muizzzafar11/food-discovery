import io
import json
import os
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dotenv import load_dotenv

from food_discovery.cli import main
from food_discovery.extraction.ai_extractor import (
    SCHEMA_PATH, ExtractionError, codex_command, extraction_settings, run_codex,
)
from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline


MODEL = "CODEX_EXTRACTION_MODEL"
EFFORT = "CODEX_EXTRACTION_REASONING_EFFORT"


def extracted_row(source_id):
    return dict(source_id=source_id, sellers=[], unassigned_food_items=[], events=[],
                summary="Sample", needs_more_information=False)


def completed(*ids, usage=None, result=None):
    answer = json.dumps(result if result is not None else {"videos": [extracted_row(source_id) for source_id in ids]})
    events = [
        {"type": "thread.started", "thread_id": "example"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "phase": "commentary", "text": "progress"}},
        {"type": "item.completed", "item": {"type": "reasoning", "text": "private-reasoning"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": answer}},
        {"type": "turn.completed", "usage": usage},
    ]
    return subprocess.CompletedProcess([], 0, "\n".join(map(json.dumps, events)), "")


def seller(**fields):
    return dict(dict(name=None, address=None, city=None, type=None, cuisine=None,
                     price=None, currency=None, rating=None, rating_scale=None,
                     food_items=[], dietary_attributes=[]), **fields)


def video(source_id, **fields):
    return dict(extracted_row(source_id), **fields)


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("food_discovery.extraction.ai_extractor.load_dotenv",
                                side_effect=lambda: load_dotenv(dotenv_path=Path(".env"))))
        self.enterContext(patch("food_discovery.ai.ollama_provider.load_dotenv",
                                side_effect=lambda: load_dotenv(dotenv_path=Path(".env"))))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        self.execute = self.enterContext(patch("food_discovery.extraction.ai_extractor.subprocess.run"))
        self.inventory = self.enterContext(patch("food_discovery.cli.load_inventories", return_value={}))

    def processed(self, source, *ids):
        file = Path("data/processed") / f"{source}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        videos = [{"source_id": source_id, "title": None, "description": "Local food",
                   "relevance": {"status": "relevant" if index % 2 else "uncertain"}}
                  for index, source_id in enumerate(ids)]
        file.write_text(json.dumps({"source": source, "videos": videos}))

    def existing(self, source, *ids):
        path = Path("data/extracted") / f"{source}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"source": source, "extracted_at": "before",
                                    "videos": [extracted_row(source_id) for source_id in ids]}))
        return path

    def test_model_and_effort_independent(self):
        cases = [
            ({}, (None, None), []),
            ({MODEL: " ", EFFORT: ""}, (None, None), []),
            ({MODEL: "provider/future-model:2027"}, ("provider/future-model:2027", None),
             ["--model", "provider/future-model:2027"]),
            ({EFFORT: "low"}, (None, "low"), ["-c", 'model_reasoning_effort="low"']),
            *[({MODEL: "gpt-6.2-sol", EFFORT: effort}, ("gpt-6.2-sol", effort),
               ["--model", "gpt-6.2-sol", "-c", f'model_reasoning_effort="{effort}"'])
              for effort in ("low", "medium", "high", "xhigh", "max", "ultra")],
        ]
        for env, expected, overrides in cases:
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                settings = extraction_settings()
                self.assertEqual(settings, expected)
                command = codex_command(*settings)
                self.assertEqual(command, [
                    "codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
                    "--ephemeral", "--output-schema", str(SCHEMA_PATH), "--json", *overrides, "-",
                ])
                self.assertLessEqual(command.count("--model"), 1)
                self.assertLessEqual(command.count("-c"), 1)

    def test_dotenv_and_environment_precedence(self):
        Path(".env").write_text(f"{MODEL}=gpt-6.2-sol\n{EFFORT}=medium\n")
        os.environ[EFFORT] = "low"
        self.assertEqual(main(["extraction-config"]), 0)
        self.assertIn("Requested model: gpt-6.2-sol", self.output.getvalue())
        self.assertIn("Requested reasoning effort: low", self.output.getvalue())
        self.assertNotIn("Effective model", self.output.getvalue())
        self.assertFalse(Path("data").exists())
        self.execute.assert_not_called()

    def test_config_preview_prints_defaults(self):
        self.assertEqual(main(["extraction-config"]), 0)
        self.assertIn("Requested model: Codex default", self.output.getvalue())
        self.assertIn("Requested reasoning effort: Codex default", self.output.getvalue())
        self.execute.assert_not_called()

    def test_invalid_configuration_does_not_call_codex_or_echo_values(self):
        for env, variable in (({EFFORT: "private-value"}, EFFORT), ({MODEL: "--private-value"}, MODEL),
                              ({MODEL: "gpt-6.2-sol\n--private-value"}, MODEL)):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(SystemExit) as error:
                    main(["extraction-config"])
                self.assertEqual(error.exception.code, 1)
                self.assertIn(variable, self.errors.getvalue())
        self.assertNotIn("private-value", self.errors.getvalue())
        self.execute.assert_not_called()

    def test_subprocess_options_and_jsonl_response(self):
        self.execute.return_value = completed("video", usage={"input_tokens": 1200, "output_tokens": 200,
                                                             "cached_input_tokens": 800, "reasoning_output_tokens": 10})
        command = codex_command("gpt-6.2-sol", "medium")
        response, usage = run_codex("prompt on stdin", command)
        self.execute.assert_called_once_with(
            command, input="prompt on stdin", capture_output=True, encoding="utf-8", check=True, timeout=300
        )
        self.assertEqual(json.loads(response)["videos"][0]["source_id"], "video")
        self.assertEqual(usage["total_tokens"], 1400)

    def test_multiple_batches_freeze_config_aggregate_usage_and_preserve_json(self):
        self.processed("instagram", "1", "2", "3", "4")
        path = self.existing("instagram", "1")
        os.environ.update({MODEL: "gpt-6.2-sol", EFFORT: "medium"})
        replies = iter([
            completed("2", "3", usage={"input_tokens": 100, "output_tokens": 20,
                                       "cached_input_tokens": 25, "reasoning_output_tokens": 0}),
            completed("4", usage={"input_tokens": 70, "output_tokens": 10,
                                  "cached_input_tokens": 10, "reasoning_output_tokens": 3}),
        ])

        def execute(*args, **kwargs):
            os.environ[EFFORT] = "high"
            return next(replies)

        self.execute.side_effect = execute
        self.assertEqual(main(["extract", "--source", "instagram", "--batch-size", "2"]), 0)
        self.assertEqual(self.execute.call_count, 2)
        for call in self.execute.call_args_list:
            self.assertEqual(call.args[0], codex_command("gpt-6.2-sol", "medium"))
            prompt_videos = json.loads(call.kwargs["input"].split("Video data:")[1])
            self.assertNotIn("1", [v["source_id"] for v in prompt_videos])
        report = self.output.getvalue()
        self.assertIn("Codex tokens used in batch 1: total 120", report)
        self.assertIn("Total Codex tokens used: 200", report)
        self.assertIn("Codex input tokens across batches: 170", report)
        self.assertIn("Codex output tokens across batches: 30", report)
        self.assertIn("Codex cached input tokens across batches: 35", report)
        self.assertIn("Codex reasoning output tokens across batches: 3", report)
        self.assertIn("Average Codex tokens per attempted video: 66.67", report)
        self.assertNotIn("private-reasoning", report)
        data = json.loads(path.read_text())
        self.assertEqual(set(data), {"source", "extracted_at", "videos", "provenance"})
        self.assertEqual([v["source_id"] for v in data["videos"]], ["1", "2", "3", "4"])

    def test_existing_records_are_never_regenerated_after_model_change(self):
        self.processed("instagram", "shared")
        self.processed("youtube", "shared")
        paths = [self.existing(source, "shared") for source in ("instagram", "youtube")]
        before = [path.read_bytes() for path in paths]
        for source, effort in (("instagram", "medium"), ("youtube", "low")):
            os.environ.update({MODEL: "future-model", EFFORT: effort})
            self.assertEqual(main(["extract", "--source", source]), 0)
        self.assertEqual([path.read_bytes() for path in paths], before)
        self.execute.assert_not_called()

    def test_source_ids_and_force_keep_existing_behavior(self):
        self.processed("youtube", "1", "2")
        self.existing("youtube", "1")
        self.execute.return_value = completed("1")
        self.assertEqual(main(["extract", "--source", "youtube", "--source-ids", "1"]), 0)
        self.execute.return_value = completed("1", "2")
        self.assertEqual(main(["extract", "--source", "youtube", "--force"]), 0)
        self.assertEqual(self.execute.call_count, 2)

    def test_partial_and_total_only_usage(self):
        self.processed("youtube", "1", "2")
        self.execute.side_effect = [completed("1", usage={"total_tokens": 25}), completed("2")]
        run_extraction_pipeline("youtube", batch_size=1)
        report = self.output.getvalue()
        self.assertIn("Total Codex tokens used: 25 (reported by 1/2 batches)", report)
        self.assertIn("Codex tokens used in batch 2: unavailable", report)
        self.assertIn("Average Codex tokens per attempted video: unavailable", report)
        self.assertNotIn("Codex cached input tokens across batches", report)

    def test_no_usage_is_not_reported_as_zero(self):
        self.processed("youtube", "1")
        self.execute.return_value = completed("1", usage={"input_tokens": None, "output_tokens": True})
        run_extraction_pipeline("youtube")
        self.assertIn("Total Codex tokens used: unavailable", self.output.getvalue())
        self.assertNotIn("total 0", self.output.getvalue())

    def test_failure_preserves_existing_data_and_no_retry(self):
        self.processed("youtube", "1", "2")
        path = self.existing("youtube", "1")
        before = path.read_bytes()
        self.execute.side_effect = subprocess.CalledProcessError(1, ["codex"], stderr="token secret details")
        with self.assertRaises(SystemExit) as error:
            main(["extract", "--source", "youtube"])
        self.assertEqual(error.exception.code, 1)
        self.assertIn("Codex CLI extraction failed (exit status 1)", self.errors.getvalue())
        self.assertNotIn("secret details", self.errors.getvalue())
        self.assertEqual(path.read_bytes(), before)
        self.execute.assert_called_once()

    def test_failure_on_later_batch_keeps_previously_completed_batches(self):
        self.processed("youtube", "1", "2", "3")
        path = self.existing("youtube", "1")
        self.execute.side_effect = [completed("2"), FileNotFoundError()]
        with self.assertRaisesRegex(ExtractionError, "Codex CLI executable not found"):
            run_extraction_pipeline("youtube", batch_size=1)
        self.assertEqual([v["source_id"] for v in json.loads(path.read_text())["videos"]], ["1", "2"])
        self.assertEqual(self.execute.call_count, 2)

    def read_failures(self, source="tiktok"):
        path = Path(f"data/failed/extraction/{source}.json")
        return {row["source_id"]: row for row in json.loads(path.read_text())["failures"]}

    def extract_tiktok(self, *args):
        return main(["extract", "--source", "tiktok", *args])

    def test_synthetic_caption_regressions_with_mocked_extraction(self):
        captions = [
            "For the pasta lovers #ottawa #ottawafood",
            "Ranking crab rangoons in Ottawa",
            "Toronto has better shawarma than Ottawa",
            "Paid $84 for a BBQ platter for two. Ribs, brisket and chicken.",
            "Try Di Rienzo's Grocery. Sandwiches are $9.",
            "It's right beside @jerkieschicken.",
        ]
        ids = [str(index) for index in range(len(captions))]
        self.processed("tiktok", *ids)
        path = Path("data/processed/tiktok.json")
        processed = json.loads(path.read_text())
        for row, caption in zip(processed["videos"], captions):
            row["description"] = caption
        path.write_text(json.dumps(processed))
        rows = [
            video("0", unassigned_food_items=["pasta"], needs_more_information=True),
            video("1", unassigned_food_items=["crab rangoons"], needs_more_information=True),
            video("2", unassigned_food_items=["shawarma"], needs_more_information=True),
            video("3", sellers=[seller(price=84, food_items=["ribs", "brisket", "chicken"])]),
            video("4", sellers=[seller(name="Di Rienzo's Grocery", price=9, food_items=["sandwiches"])]),
            video("5", needs_more_information=True),
        ]
        self.execute.return_value = completed(result={"videos": rows})
        self.assertEqual(self.extract_tiktok(), 0)
        actual = json.loads(Path("data/extracted/tiktok.json").read_text())["videos"]
        self.assertEqual(actual, rows)
        prompt = self.execute.call_args.kwargs["input"]
        for instruction in ("a reported address, a price, or a rating with its scale",
                            "Food and city comparisons alone identify no seller",
                            "neighbouring business", "unassigned_food_items"):
            self.assertIn(instruction, prompt)
        self.assertEqual([row["description"] for row in json.loads(prompt.split("Video data:")[1])], captions)

    def test_nine_valid_records_save_and_only_failed_video_retries(self):
        self.processed("tiktok", *map(str, range(10)))
        os.environ.update({MODEL: "gpt-6.2-sol", EFFORT: "low"})
        rows = [video(str(index)) for index in range(10)]
        rows[4]["sellers"] = [seller(city="Ottawa", food_items=["pasta"])]
        self.execute.return_value = completed(result={"videos": rows}, usage={"total_tokens": 23641})
        with self.assertRaises(SystemExit) as error:
            self.extract_tiktok()
        self.assertEqual(error.exception.code, 1)
        saved = Path("data/extracted/tiktok.json")
        self.assertEqual([row["source_id"] for row in json.loads(saved.read_text())["videos"]],
                         [str(index) for index in range(10) if index != 4])
        failures = self.read_failures()
        self.assertEqual(set(failures), {"4"})
        self.assertEqual(failures["4"]["record_index"], 4)
        self.assertEqual(failures["4"]["seller_index"], 0)
        self.assertEqual(failures["4"]["requested_model"], "gpt-6.2-sol")
        self.assertEqual(failures["4"]["requested_reasoning_effort"], "low")
        self.assertFalse(failures["4"]["retained_previous"])
        report = self.output.getvalue()
        for expected in ('Source: tiktok\nSource ID: 4\nBatch: 1\nRecord index: 4',
                         "Seller index: 0", "Successfully extracted: 9", "Validation failures: 1",
                         "Pending extraction: 1", "Total Codex tokens used: 23,641",
                         "Average Codex tokens per attempted video: 2,364.10"):
            self.assertIn(expected, report)
        self.execute.assert_called_once()
        self.execute.return_value = completed("4")
        self.assertEqual(self.extract_tiktok(), 0)
        attempted = json.loads(self.execute.call_args.kwargs["input"].split("Video data:")[1])
        self.assertEqual([row["source_id"] for row in attempted], ["4"])
        self.assertEqual(self.read_failures(), {})
        self.assertEqual(len(json.loads(saved.read_text())["videos"]), 10)
        self.assertEqual(self.execute.call_count, 2)

    def test_mixed_sellers_and_multiple_placeholders_reject_entire_videos(self):
        self.processed("tiktok", "a", "b", "c", "d")
        self.execute.return_value = completed(result={"videos": [
            video("d", sellers=[seller(rating=4, rating_scale=5), seller(address="Example Street")]),
            video("b", sellers=[seller(name="Valid"), seller(city="Ottawa")]),
            video("a", sellers=[seller(), seller(type="restaurant")]),
            video("c", sellers=[seller(name="First"), seller(name="Second")]),
        ]})
        with self.assertRaises(SystemExit):
            self.extract_tiktok()
        actual = json.loads(Path("data/extracted/tiktok.json").read_text())["videos"]
        self.assertEqual([row["source_id"] for row in actual], ["c", "d"])
        failures = self.read_failures()
        self.assertEqual(set(failures), {"a", "b"})
        self.assertEqual(failures["a"]["seller_index"], 0)
        self.assertEqual(failures["b"]["seller_index"], 1)
        self.assertEqual(failures["b"]["response_record_index"], 1)

    def test_missing_and_duplicate_ids_reject_only_affected_records(self):
        self.processed("tiktok", "a", "b", "c")
        self.execute.return_value = completed("a", "a", "c")
        with self.assertRaises(SystemExit):
            self.extract_tiktok()
        failures = self.read_failures()
        self.assertIn("duplicate outputs", failures["a"]["reason"])
        self.assertIn("missing this requested video", failures["b"]["reason"])
        self.assertNotIn("response_record_index", failures["b"])
        self.assertEqual(json.loads(Path("data/extracted/tiktok.json").read_text())["videos"], [video("c")])

    def test_unsafe_responses_save_none_and_never_echo_untrusted_fields(self):
        self.processed("tiktok", "a", "b")
        path = self.existing("tiktok", "previous")
        before = path.read_bytes()
        for result, reason in [
            ({"videos": [video("a"), video("sensitive-unknown")]}, "outside the requested batch"),
            ({"videos": [video("a"), video("b", source="youtube")]}, "source platform differs"),
            ({"videos": [video("a"), {"source_id": 123}]}, "nonempty string source ID"),
            ({"videos": [video("a"), None]}, "nonempty string source ID"),
            ({"videos": "bad"}, "containing a video list"),
            (["bad"], "containing a video list"),
        ]:
            with self.subTest(result=result):
                self.execute.return_value = completed(result=result, usage={"output_tokens": 25})
                with self.assertRaises(SystemExit) as error:
                    self.extract_tiktok()
                self.assertEqual(error.exception.code, 1)
                self.assertEqual(path.read_bytes(), before)
                failures = self.read_failures()
                self.assertEqual(set(failures), {"a", "b"})
                self.assertIn(reason, failures["a"]["reason"])
        self.assertNotIn("sensitive-unknown", self.output.getvalue())
        self.assertNotIn("sensitive-unknown", Path("data/failed/extraction/tiktok.json").read_text())
        self.assertIn("Codex output tokens across batches: 25", self.output.getvalue())

    def test_schema_and_business_rules_cannot_be_bypassed(self):
        self.processed("tiktok", "a", "b", "c", "d")
        self.execute.return_value = completed(result={"videos": [
            video("a", sellers=[seller(name="Named", rating="6", rating_scale=5)]),
            video("b", sellers=[seller(name="Named", price="private-price")]),
            video("c", sellers=[seller(name="Named", currency="ABCSECRET")]),
            video("d", unassigned_food_items=[{"secret": "private-food"}]),
        ]})
        with self.assertRaises(SystemExit):
            self.extract_tiktok()
        self.assertFalse(Path("data/extracted/tiktok.json").exists())
        failures = self.read_failures()
        self.assertIn("rating must be number or null", failures["a"]["reason"])
        self.assertIn("must be number or null", failures["b"]["reason"])
        self.assertIn("three-letter uppercase", failures["c"]["reason"])
        self.assertIn("must be string", failures["d"]["reason"])
        self.assertNotIn("ABCSECRET", self.output.getvalue())
        self.assertNotIn("private-price", self.output.getvalue())
        self.assertNotIn("private-food", self.output.getvalue())

    def test_failed_forced_record_is_retained_and_requires_explicit_retry(self):
        self.processed("tiktok", "a", "b")
        path = self.existing("tiktok", "a", "b")
        before = path.read_bytes()
        self.execute.return_value = completed(result={"videos": [video("a", sellers=[seller()])]})
        for _ in range(2):
            with self.assertRaises(SystemExit):
                self.extract_tiktok("--source-ids", "a")
            self.assertEqual(set(self.read_failures()), {"a"})
            self.assertTrue(self.read_failures()["a"]["retained_previous"])
            self.assertEqual(path.read_bytes(), before)
        self.execute.return_value = completed(result={"videos": [video("a", sellers=[seller()]), video("b")]})
        with self.assertRaises(SystemExit):
            self.extract_tiktok("--force")
        self.assertEqual(json.loads(path.read_text())["videos"][0], video("a"))
        calls_before = self.execute.call_count
        self.assertEqual(self.extract_tiktok(), 0)
        self.assertEqual(self.execute.call_count, calls_before)
        self.assertIn("Earlier refresh failures remain", self.output.getvalue())
        self.execute.return_value = completed(result={"videos": [video("a", summary="Refreshed")]})
        self.assertEqual(self.extract_tiktok("--source-ids", "a"), 0)
        self.assertEqual(self.read_failures(), {})
        self.assertEqual(json.loads(path.read_text())["videos"][0]["summary"], "Refreshed")

    def test_partial_batch_uses_atomic_replace(self):
        self.processed("tiktok", "a", "b")
        path = self.existing("tiktok", "previous")
        before = path.read_bytes()
        self.execute.return_value = completed(result={"videos": [video("a"), video("b", sellers=[seller()])]})
        with patch.object(Path, "replace", side_effect=OSError("disk failure")), self.assertRaisesRegex(
            ExtractionError, "Could not save or lock"
        ):
            run_extraction_pipeline("tiktok")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertFalse(Path("data/failed/extraction/tiktok.json").exists())

    def test_no_additional_requests_after_unsafe_response(self):
        self.processed("tiktok", "a", "b")
        self.execute.return_value = completed("outside")
        with self.assertRaises(SystemExit):
            self.extract_tiktok("--batch-size", "1")
        self.execute.assert_called_once()
        self.assertEqual(set(self.read_failures()), {"a"})
        self.assertIn("Attempted videos: 1", self.output.getvalue())
        self.assertIn("Pending extraction: 2", self.output.getvalue())

    def test_invalid_completed_json_preserves_reported_usage(self):
        self.processed("tiktok", "a")
        self.execute.return_value = subprocess.CompletedProcess([], 0, "\n".join([
            json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "{broken"}}),
            json.dumps({"type": "turn.completed", "usage": {"total_tokens": 40}}),
        ]), "")
        with self.assertRaises(SystemExit):
            self.extract_tiktok()
        self.assertIn("Total Codex tokens used: 40", self.output.getvalue())
        self.assertIn("invalid extraction JSON", self.read_failures()["a"]["reason"])

    def test_safe_partial_failure_continues_other_planned_batches(self):
        self.processed("tiktok", "a", "b", "c")
        self.execute.side_effect = [completed(result={"videos": [video("a", sellers=[seller()]), video("b")]}),
                                    completed("c")]
        with self.assertRaises(SystemExit):
            self.extract_tiktok("--batch-size", "2")
        self.assertEqual(self.execute.call_count, 2)
        rows = json.loads(Path("data/extracted/tiktok.json").read_text())["videos"]
        self.assertEqual([row["source_id"] for row in rows], ["b", "c"])

    def test_run_stops_before_downstream_steps_after_partial_extraction(self):
        self.processed("youtube", "a", "b")
        self.execute.return_value = completed(result={"videos": [video("a"), video("b", sellers=[seller()])]})
        for name in ("generate_broad_queries", "collect_youtube", "save_results", "process_source"):
            self.enterContext(patch(f"food_discovery.cli.{name}", return_value=[]))
        mapping = self.enterContext(patch("food_discovery.cli.run_mapping_pipeline"))
        resolution = self.enterContext(patch("food_discovery.cli.run_resolution_pipeline"))
        enrichment = self.enterContext(patch("food_discovery.cli.run_enrichment_pipeline"))
        with self.assertRaises(SystemExit) as error:
            main(["run", "--collect", "--extract", "--enrich"])
        self.assertEqual(error.exception.code, 1)
        mapping.assert_not_called()
        resolution.assert_not_called()
        enrichment.assert_not_called()

    def test_processed_platform_mismatch_does_not_invoke_codex(self):
        self.processed("tiktok", "shared")
        path = Path("data/processed/tiktok.json")
        data = json.loads(path.read_text())
        data["videos"][0]["source"] = "instagram"
        path.write_text(json.dumps(data))
        with self.assertRaises(SystemExit):
            self.extract_tiktok()
        self.execute.assert_not_called()
        self.assertIn("Invalid or duplicate source identity", self.errors.getvalue())

    def test_bad_model_account_and_reasoning_errors_are_sanitized(self):
        command = codex_command("example", "high")
        for message, expected in [
            ("model_not_found: hidden", "could not use the requested model"),
            ("account does not have access to the model hidden", "unavailable to the signed-in account"),
            ("Reasoning effort high is not supported for model hidden", "rejected the reasoning effort"),
        ]:
            event = json.dumps({"type": "turn.failed", "error": {"message": message}})
            with self.subTest(expected=expected):
                self.execute.side_effect = subprocess.CalledProcessError(1, command, output=event)
                with self.assertRaisesRegex(ExtractionError, expected) as error:
                    run_codex("prompt", command)
                self.assertNotIn("hidden", str(error.exception))

    def test_timeout_and_incomplete_response_fail(self):
        command = codex_command(None, None)
        self.execute.side_effect = subprocess.TimeoutExpired(command, 300)
        with self.assertRaisesRegex(ExtractionError, "timed out"):
            run_codex("prompt", command)
        self.execute.side_effect = None
        self.execute.return_value = subprocess.CompletedProcess(command, 0, '{"type":"turn.started"}', "")
        with self.assertRaisesRegex(ExtractionError, "did not return a completed"):
            run_codex("prompt", command)
