# Local extraction with Ollama

Phase 14A evaluates two quantized local models on saved application evidence. Codex remains the default extraction provider. The benchmark selects Ollama directly and has no fallback. It uses loopback HTTP, the existing extraction prompt and schema, one video per request, temperature zero, and disabled thinking.

## Preflight and setup

Run from the repository root with the locked Python environment.

```sh
uv run --locked food-discovery ai-system-check
uv run --locked food-discovery benchmark-extraction --dry-run
uv run --locked food-discovery benchmark-extraction --all-models
```

The full run checks the baseline, reuses the local Ollama daemon if it is idle, and pulls missing approved tags sequentially. To provision separately, use `uv run --locked food-discovery setup-ollama`. To provision or benchmark a single tag, add `--model qwen3.5:2b` or `--model qwen3.5:4b` to the corresponding command.

On macOS the runner looks for an existing Ollama executable and the installed Ollama app. When neither is available, it can install Ollama through an existing Homebrew installation. If Homebrew is unavailable, install the official macOS Ollama app and rerun the command. [Ollama for macOS](https://ollama.com/download/mac)

The model store needs at least 10 GiB beyond the anticipated model download and temporary storage for the next missing model. A model being small enough to download says little about whether it fits in RAM. The runner samples macOS memory pressure and swap before, during, and after inference. It stops for persistent critical pressure or 1 GiB of additional swapping since the model session began. If the smaller model hits a hardware limit, the all-model runner defers loading the larger model. Model-only setup can still verify either download without loading weights. If swap occupancy is unavailable, cumulative swapouts act as a conservative proxy. Occupied swap before the run does not trigger that limit. Ollama's residency sample supplies the backend's reported VRAM allocation when available. That allocation is distinct from peak system RAM.

The runner budgets the complete input in UTF-8 bytes as a conservative upper bound for Qwen's byte-level tokenizer, plus a chat-template margin and output allowance. Because the full shared instructions are about 9 KB, this generally selects 16K context even for shorter captions. The output schema is a decoding constraint. The runner fails oversized requests, detects incomplete or length-limited replies, and can retry truncation once with a larger output reservation. It leaves oversized inputs pending rather than splitting evidence across independent extractions.

The runner waits for an idle server. It unloads the benchmark model between runs and leaves any pre-existing workload alone. If you manually started a model for your own session, use `ollama ps` to confirm its residency and `ollama stop qwen3.5:2b` or `ollama stop qwen3.5:4b` to release it. A future higher-memory inference machine can run the benchmark against a copied workspace and its own loopback daemon. The current endpoint is restricted to loopback.

## Resume and inspect results

```sh
uv run --locked food-discovery benchmark-extraction --resume
uv run --locked food-discovery benchmark-report
```

Interrupted runs write isolated checkpoints under `data/benchmarks/ollama/<run-id>/`. The runner reuses successful and terminal checkpoints for the latest run when the manifest, prompt, schema, model digest, source and settings match. Bounded failures and timing metadata remain available separately. Start a new run after changing the inputs, settings or inference implementation. The report command can refresh a prior run with the current comparison code when the pinned application data and input contract still match. To keep a local terminal log, run the benchmark with `2>&1 | tee phase14a.log`, placing the log outside production data directories.

The manifest pins application and inventory checksums, exact serialized inputs, affected provenance and deterministic development and held-out memberships. It references the active schema-v2 Codex outputs, keeps the caption-only archive separate and records any missing or mismatched records. Matching against historical prompt text is limited by the metadata saved with the references. Strict pairing requires matching source fingerprints, including account mentions when present.

Open `comparison/report.md` first. The JSON and CSV provide per-video and per-field counts. Seller and dish identity are matched one-to-one with normalized names and approved inventory aliases. Dish matching is scoped to its seller or to the unassigned set. The downstream comparison evaluates both mention coverage and pairwise group membership, independent of group UUIDs. Precision or recall can be undefined when their denominator is zero. Macro scores average defined per-video scores, while micro scores aggregate observations first.

Review each flagged discrepancy against its original source. A phrase found in the caption or transcript supports review of that phrase. Attribution, dietary scope, refined dish identity and factual meaning still require judgment. The Codex baseline is a comparison reference. The benchmark does not use online enrichment, and candidate comparisons cannot carry over cached provider links without independently verified seller identity. Reported throughput varies with the source mix, memory state and context size.

## Opt in to local application extraction

After reviewing the benchmark, use a dry run before targeting application data.

```sh
AI_EXTRACTION_PROVIDER=ollama OLLAMA_EXTRACTION_MODEL=qwen3.5:2b \
  uv run --locked food-discovery extract --source youtube --dry-run
```

Omit `--dry-run` only when you intend to write normal extraction artifacts. The `extract` command retains its normal eligibility and refresh controls. See `.env.example` for the optional timeout, context ceiling and idle residency settings. An ordinary benchmark uses the isolated `benchmark-extraction` command.
