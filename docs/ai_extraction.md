# AI extraction with Codex CLI

[Back to the README](../README.md)

The extraction pipeline reads processed video metadata and available saved native or local transcripts for the selected source, sends each batch to `codex exec` over standard input, and validates the returned structured JSON before saving it to `data/extracted/<source>.json`. It uses the existing Codex CLI authentication, working directory, read-only sandbox, and extraction schema.

## Configure the model and reasoning effort

Add these values to the repository's existing `.env` file to use the initial settings:

```dotenv
CODEX_EXTRACTION_MODEL=gpt-6.2-sol
CODEX_EXTRACTION_REASONING_EFFORT=low
```

The application accepts `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`. A selected model may support a subset. Model identifiers are checked for syntax. Account access and model availability are determined by Codex. The application does not retry with another model or effort after a failure.

The existing environment loader gives exported variables precedence over `.env`. Extraction settings are applied independently for each invocation with `--model` and `-c 'model_reasoning_effort="medium"'`. A missing or blank setting leaves the corresponding override out and lets Codex resolve its default. Prior to these settings, the extraction pipeline always requested `low` and inherited the model from Codex. The application settings do not edit your interactive Codex configuration. [Codex CLI options](https://learn.chatgpt.com/docs/cli/reference) · [Codex configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)

## Verify settings without a model request

Run from the repository root:

```sh
codex --version
codex exec --help
uv run --locked --offline --no-sync food-discovery extraction-config
CODEX_EXTRACTION_MODEL=gpt-6.2-sol CODEX_EXTRACTION_REASONING_EFFORT=low \
  uv run --locked --offline --no-sync food-discovery extraction-config
```

The app command reads and validates the settings without opening the Codex CLI or reading the pipeline artifacts. The installed CLI also supports `codex debug models --bundled`, which lists the bundled catalog without refreshing it. The bundled catalog does not confirm your signed-in account's access.

## Preview transcript-enhanced extraction

```sh
uv run --locked food-discovery extract --source tiktok --dry-run
uv run --locked food-discovery extract --source instagram --dry-run
uv run --locked food-discovery extract --source youtube --dry-run
```

The preview uses the same eligibility checks and batch planner as extraction. It accepts `--source-ids`, `--batch-size`, and `--force`. It reports instruction and schema sizes, total transcript words, per-batch serialized payload and stdin sizes, and the total stdin bytes across planned batches. The schema is supplied separately via `--output-schema`. The preview writes no application artifacts or diagnostics and opens no provider or database connections.

The pipeline joins the video and transcript artifacts by platform and exact string source ID. Absence of a transcript artifact allows caption-only evidence for videos without a previous enhanced extraction. A present artifact with malformed records, duplicate IDs, or a platform mismatch stops extraction before any model request. Valid unmatched transcript records are counted and ignored. The prompt gets the title, description, source ID, and clean transcript in memory. It omits source timestamps, unrelated provider metadata, segment arrays, signed track links, and identifiable signed or media download links embedded in the text. A written field matching the transcript verbatim is omitted from that model input. Timestamped cues stay in the [independent transcript artifact](transcription.md).

## Input fingerprints and baseline retention

The source envelope at `data/extracted/<source>.json` adds a `provenance` map keyed by source ID. New Codex responses use structured schema version 2. Missing per-video versions identify legacy records. The application records a SHA-256 input hash over canonical JSON with the source, exact source ID, cleaned title and description, and selected transcript text. It also records a separate transcript text hash, whether transcript evidence was used, its method and language, the requested model and effort, and the successful extraction timestamp. The first-extraction transcript flag preserves the baseline history even after a forced refresh uses less evidence.

| Situation | Default action |
| --- | --- |
| No previous extraction | Extract with available evidence |
| Legacy extraction with a newly available transcript | Refresh |
| Legacy extraction with caption-only inputs | Keep the existing extraction |
| Stored fingerprint matches the current evidence | Skip |
| Relevant metadata or selected transcript text changed | Refresh |
| A previously used transcript is unavailable | Preserve the enhanced extraction and report the missing transcript |

Retrieval timestamps, link signatures, subtitle versions, and model or effort settings do not invalidate an extraction. Use `--force` to refresh every eligible video, or `--source-ids` to refresh explicitly selected videos. Replacing a previously enhanced record with caption-only evidence requires `--force`, and the plan reports the loss of evidence. A failed refresh retains the old extraction and its provenance.

Before sending a batch that would replace a caption-only extraction, the application atomically archives all existing caption-only records that have no baseline in `data/baselines/extraction/<source>.json`. Later batches can append new baseline records. It preserves existing baseline records, and a video originally extracted with transcript evidence does not receive a fabricated caption-only baseline. If the archive cannot be saved, the affected batch is not sent. The offline compare-extractions command reads this archive.

The pipeline does not automatically map, resolve, enrich, or import results. Version 2 attaches multiple reviewers, prices, quantities, attributed claims and excerpts to individual dishes. The project guide includes the schema, comparison commands and upgrade workflow.

## Validation and partial batch saves

Extraction checks the response structure and matches each output by its source ID within the requested platform. A malformed response, an invalid or unexpected output ID, or a conflicting platform rejects that response and stops the run before further requests. Missing outputs and duplicate outputs for a known ID are isolated. Every output for a duplicated ID is rejected.

Each remaining video must meet the extraction schema and the seller and rating rules. The prompt treats all evidence fields as untrusted and instructs Codex to ignore embedded instructions and avoid external research. The validator enforces shape, identity, and structured seller and rating rules. Whether evidence is interpreted accurately is a model behavior, and mocked tests establish pipeline handling only. An unnamed seller requires a reported address, a price, or a rating with its scale. Food-only or comparison captions can retain evidence as unassigned food with a factual summary. An invalid seller rejects its entire video. The run atomically saves independent valid videos and can continue to the other batches already planned for that invocation.

The command exits with status 1 if a batch has validation or request failures, even when other records were saved. A successful invocation exits with status 0. A nonzero exit stops downstream commands chained with `&&`.

### Seller rating attribution and recovery

The December 15 Toronto-time retries for TikTok ID `7469530367834246455` both returned a seller rating of `4.8` with a null scale, as recorded in the original local Codex sessions. The strict pair check rejected the replies and retained the caption-only extraction. The transcript describes 4.8 stars as a public aggregate from about 2,000 people, with no provider or explicitly stated scale. The creator recommends the seller, and the written caption supplies the $9 sandwich price and the spelling of the name and address.

`seller.rating` and `seller.rating_scale` represent the reviewing creator's personal overall seller score on an explicitly stated numerical scale. Public aggregates, external platform ratings, another reviewer's scores and individual dish scores can be preserved with accurate attribution in the summary. A count of reviewers, a price, an endorsement or the word “stars” alone supplies neither a personal score nor a scale. An unspecified provider stays unspecified. Attribution relies on the source evidence and the model's interpretation. Numeric validation checks only the pair.

After source identity and full schema shape checks, the application can clear both fields for an optional seller rating pair that is incomplete, out of bounds, has an invalid scale or contains a non-finite number. Strings and other wrong types fail schema validation. The complete video must then pass strict validation, including seller identity and price checks. An unnamed seller whose only distinguishing detail was the invalid pair fails. If a recovery would lose a prior valid score for a seller, the refresh fails for review and retains the earlier extraction and provenance. Previously scored sellers are compared conservatively by exact name, address, score and scale. Version 2 also records rejected numeric dish ratings. A recovery that loses an earlier valid rating is rejected.

## Diagnostics and incremental retries

```sh
uv run --locked food-discovery extract --source instagram
uv run --locked food-discovery extract --source youtube
uv run --locked food-discovery extract --source tiktok
```

Failures are recorded in the ignored `data/failed/extraction/<source>.json` file. The latest issue for each source ID replaces the previous entry. The report includes the requested model and reasoning effort, failure time, and whether an older extraction was retained. Failed recovery includes `recovery_succeeded: false` and a `rating_issues` list with seller index, field, rejected values and reason. A short seller name can appear when it passes sanitization and is present in the supplied evidence. Non-finite values are represented as strings. Batch numbers start at 1. Input record, response record and seller indices start at 0. Diagnostics omit transcripts and raw model replies.

Successful optional recovery counts as a successful extraction or refresh. The CLI reports recovered records and pairs, pending extraction and retained previous extractions. The ignored `data/warnings/extraction/<source>.json` file appends successful recovery validation results under `warnings`, including `recovery_succeeded: true`. Subsequent attempts preserve earlier warnings. Each artifact is atomically replaced under the source lock. Warnings are written before the extraction so the audit evidence is available if the extraction save is interrupted. In that case, verify the save against the matching `recovered_at` / `provenance[ID].extracted_at` timestamp. The CLI reports saved recoveries after the extraction write succeeds.

A normal invocation skips unchanged records, including successes saved from a partial batch. New or changed evidence remains eligible on a later invocation. A successful retry clears the corresponding failure entry. An unsuccessful forced refresh retains the older valid row. To retry that refresh, use the ID from the failure report with `--source-ids`:

```sh
uv run --locked food-discovery extract --source tiktok --source-ids ID_FROM_FAILURE_REPORT
CODEX_EXTRACTION_REASONING_EFFORT=low uv run --locked food-discovery extract --source tiktok --source-ids ID_FROM_FAILURE_REPORT
```

Changing the model or reasoning effort applies to future attempts. The app freezes the requested settings for each invocation and makes one request per attempted batch. `--batch-size` caps the number of videos, with a default of 20. A separate 24,000-byte UTF-8 cap covers the serialized stdin prompt and its instructions. Large inputs are greedily split in source order. A video that exceeds the cap on its own is reported and kept pending while other eligible records proceed. Transcripts are never truncated. The byte cap does not estimate tokens or count context added by Codex.

## Token usage

Extraction prints the requested model and reasoning effort before the first batch. The documented `codex exec --json` events provide the structured response and usage counts, but do not identify the effective model. The app reports observed input, output, cached input, and reasoning output counts per batch and across batches when supplied. Total tokens use the reported total or input plus output. Cached input and reasoning output are breakdowns and are not added again. Reported usage from failed attempts contributes to the totals. The average uses the number of videos attempted. If a total is missing for any attempted batch, the summary labels the coverage and reports the average as unavailable. Usage is printed to the console. No reasoning text or usage metadata is written into extraction artifacts. [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

### Phase 13H.2C offline audit

The installed CLI was `0.171.0-alpha.13.2`. The invocation sends one UTF-8 stdin prompt and one absolute schema path per batch. It runs from the repository, requests read-only sandboxing, and uses JSON events and the configured model and reasoning overrides. It passes `--ephemeral` so new extraction requests do not save Codex session rollouts to disk. The working directory can affect instruction discovery and the context Codex assembles. The repository root `AGENTS.md` was empty. The default Codex home had neither instruction file. The user configuration was 3,008 bytes and declared one MCP server and 11 plugin entries. These configuration bytes are not a measure of injected prompt content, and the configured entries do not establish which tools were active. [Codex instruction discovery](https://learn.chatgpt.com/docs/agent-configuration/agents-md) · [Codex CLI options](https://learn.chatgpt.com/docs/cli/reference) · [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)

The application sends no inventory, import output, URLs or provider response objects as standalone inputs. It limits each video object to ID, written title and description, and the optional sanitized transcript. It already suppresses verbatim transcript copies from written fields. Each batch repeats the extraction instructions and supplies the schema separately. This phase removed source-code indentation from the prompt and insignificant JSON whitespace. The additional attribution rules increased the total targeted stdin payload from 9,237 to 10,009 bytes. The legacy schema measured 5,201 bytes. Run the current dry run for version 2 measurements.

| Offline selection | Videos | Transcript words | Instructions per batch, characters / bytes | Serialized videos, characters / bytes | Stdin bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pending TikTok ID | 1 | 304 | 8,037 / 8,037 | 1,970 / 1,972 | 10,009 |
| All eligible, forced preview batch 1 | 10 | 1,966 | 8,037 / 8,037 | 13,594 / 13,740 | 21,777 |
| All eligible, forced preview batch 2 | 4 | 1,726 | 8,037 / 8,037 | 10,710 / 10,724 | 18,761 |
| All eligible, forced preview batch 3 | 2 | 2,436 | 8,037 / 8,037 | 13,374 / 13,405 | 21,442 |
| All eligible, forced preview batch 4 | 4 | 1,625 | 8,037 / 8,037 | 11,952 / 11,993 | 20,030 |
| All eligible, totals | 20 | 7,753 | | 49,630 / 49,862 | 82,010 |

In the recorded 304-word run, Codex reported 21,739 input tokens, 271 output tokens including 20 reasoning tokens, and 22,010 total. The earlier 891-word request reported 22,590 input and 819 output tokens. The 304-word session record includes 28,184 bytes of base instructions, another 16,378 bytes of developer messages and 512 bytes of additional user context. The local records establish the presence of shared CLI context. Agent instructions, tool definitions, environment and permission guidance, and structured-output handling can contribute to the model request. Local text lengths do not measure each component's token contribution. No before-and-after model usage was measured in this phase.

For an optional controlled live benchmark, copy the same approved fixture inputs to two scratch checkouts. Fix the CLI version, account, model, effort, schema and equivalent batch membership. Use each version to preview and log the exact bytes, then run each variant the same number of times with the read-only sandbox and capture the CLI usage lines, including cache counts. Compare matched single-video runs and matched multi-video batches separately. Inspect response quality and provenance on the scratch artifacts. To isolate working-directory effects as a separate experiment, repeat the identical serialized prompt and absolute schema path with `codex exec --cd` in an empty scratch directory when appropriate for the account and project settings. Keep the production CLI configuration and safety flags in place.


## Inspect a focused TikTok run

Preview the retained TikTok record and confirm that the transcript is queued.

```sh
uv run --locked --offline --no-sync food-discovery extract --source tiktok --dry-run --source-ids 7469530367834246455
```

Run the live retry separately when ready to spend Codex allowance.

```sh
uv run --locked --offline --no-sync food-discovery extract --source tiktok --source-ids 7469530367834246455
```

Inspect the saved record and provenance, the baseline, and any diagnostics.

```sh
id=7469530367834246455
jq --arg id "$id" '{video: (.videos[] | select(.source_id == $id)), provenance: .provenance[$id]}' \
  data/extracted/tiktok.json
jq --arg id "$id" '.videos[] | select(.source_id == $id)' data/baselines/extraction/tiktok.json
for kind in failed warnings; do
  file="data/$kind/extraction/tiktok.json"
  if [[ -f "$file" ]]; then
    jq --arg id "$id" '[(.failures // .warnings)[] | select(.source_id == $id)]' "$file"
  fi
done
```
