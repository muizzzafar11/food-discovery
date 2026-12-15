# AI extraction with Codex CLI

The extraction pipeline reads processed video metadata for the selected source, sends each batch to `codex exec` over standard input, and validates the returned structured JSON before saving it to `data/extracted/<source>.json`. It uses the existing Codex CLI authentication, working directory, read-only sandbox, and extraction schema.

## Configure the model and reasoning effort

Add these values to the repository's existing `.env` file to use the initial settings:

```dotenv
CODEX_EXTRACTION_MODEL=gpt-6.2-sol
CODEX_EXTRACTION_REASONING_EFFORT=medium
```

Switch to `CODEX_EXTRACTION_REASONING_EFFORT=low` for low reasoning effort. The application accepts `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`. A selected model may support a subset. Model identifiers are checked for syntax. Account access and model availability are determined by Codex. The application does not retry with another model or effort after a failure.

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

## Validation and partial batch saves

Extraction checks the response structure and matches each output by its source ID within the requested platform. A malformed response, an invalid or unexpected output ID, or a conflicting platform rejects that response and stops the run before further requests. Missing outputs and duplicate outputs for a known ID are isolated. Every output for a duplicated ID is rejected.

Each remaining video must meet the extraction schema and the seller and rating rules. An unnamed seller requires a reported address, a price, or a rating with its scale. Food-only or comparison captions can retain evidence as unassigned food with a factual summary. An invalid seller rejects its entire video. The run atomically saves independent valid videos and can continue to the other batches already planned for that invocation.

The command exits with status 1 if a batch has validation or request failures, even when other records were saved. A successful invocation exits with status 0. A nonzero exit stops downstream commands chained with `&&`.

## Diagnostics and incremental retries

```sh
uv run --locked food-discovery extract --source instagram
uv run --locked food-discovery extract --source youtube
uv run --locked food-discovery extract --source tiktok
```

Failures are recorded in the ignored `data/failed/extraction/<source>.json` file. The latest issue for each source ID replaces the previous entry. The report includes the requested model and reasoning effort, failure time, and whether an older extraction was retained. Batch numbers start at 1. Input record, response record, and seller indices start at 0. Diagnostics contain identifiers and validation reasons without captions or model replies.

A normal invocation skips valid stored extractions, including records saved from a partial batch. Videos with no valid stored extraction remain eligible. A successful retry clears the corresponding failure entry. An unsuccessful forced refresh retains the older valid row. To retry that refresh, use the ID from the failure report with `--source-ids`:

```sh
uv run --locked food-discovery extract --source tiktok --source-ids ID_FROM_FAILURE_REPORT
CODEX_EXTRACTION_REASONING_EFFORT=medium uv run --locked food-discovery extract --source tiktok --source-ids ID_FROM_FAILURE_REPORT
```

Changing the model or reasoning effort applies to future attempts. The app keeps the configured settings for each invocation and makes one request per attempted batch. Use `--batch-size` to set the number of videos in a batch or `--force` to refresh all eligible videos. With no videos pending, the command exits without calling Codex.

## Token usage

Extraction prints the requested model and reasoning effort before the first batch. The documented `codex exec --json` events provide the structured response and usage counts, but do not identify the effective model. The app reports observed input, output, cached input, and reasoning output counts per batch and across batches when supplied. Total tokens use the reported total or input plus output. Cached input and reasoning output are breakdowns and are not added again. Reported usage from failed attempts contributes to the totals. The average uses the number of videos attempted. If a total is missing for any attempted batch, the summary labels the coverage and reports the average as unavailable. Usage is printed to the console. No reasoning text or usage metadata is written into extraction artifacts. [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode)
