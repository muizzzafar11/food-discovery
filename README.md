# Food Discovery

[![Python 3.12–3.13](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB)](https://www.python.org/)
[![PostgreSQL 17 tested](https://img.shields.io/badge/PostgreSQL-17%20tested-4169E1)](https://www.postgresql.org/docs/17/)
[![Dependencies locked with uv](https://img.shields.io/badge/dependencies-uv%20lock-6147CC)](https://docs.astral.sh/uv/)

Food Discovery turns public food-related videos into structured, source-linked records about sellers, dishes, prices, ratings and claims. It is an Ottawa-first, CLI-driven data engineering project implemented through Phase 14. Saved JSON artifacts support offline inspection and rebuilds. PostgreSQL supports relational queries and preserves historical food evidence as extraction improves.

A caption or transcript may describe several restaurants, quote a promotional price and include scores from multiple speakers. Searching the text alone loses those distinctions. The pipeline aims to preserve what was reported, which dish and seller it concerned, and where the evidence appeared, while resolving inventory concepts and identities only when supported.

## Contents

- [What it does](#what-it-does)
- [Application demonstration](#application-demonstration)
- [System architecture](#system-architecture)
- [Technology stack](#technology-stack)
- [Repository structure](#repository-structure)
- [Installation and quick start](#installation-and-quick-start)
- [Execution workflows](#execution-workflows)
- [PostgreSQL and historical evidence](#postgresql-and-historical-evidence)
- [Testing and reliability](#testing-and-reliability)
- [Limitations and roadmap](#limitations-and-roadmap)
- [Documentation index](#documentation-index)

## What it does

- Generates discovery terms from maintained food, keyword, seller and location inventories.
- Collects public metadata from YouTube, Instagram and TikTok through explicitly selected providers. Apify requests have account-level accounting and pre-dispatch affordability checks.
- Normalizes and filters metadata, retrieves eligible native subtitles, and supports optional local transcription of supplied media.
- Uses Codex CLI for schema-validated extraction. Preserves original wording, source evidence, and transcript offsets when supported.
- Maps inventory concepts, resolves sellers and locations, and projects saved business enrichment. Creator discovery, classification, identity review, monitoring and duplicate-review inspection have separate workflows.
- Loads validated JSON batches into PostgreSQL. Provides read-only queries, reviewable food reconciliation decisions, and access to retired observations.

## Application demonstration

A fictional TikTok post describes a chicken shawarma plate at Cedar Lantern Kitchen and a dessert at Maple Spoon Bakery. The pipeline can attach the creator's score and quoted price to the plate, preserve a guest score separately and keep the dessert tied to the bakery. The database retains the platform post and its author, stores seller mentions separately from resolved businesses, and keeps each rating or price on the relevant observation. An unresolved address, unknown rating scale or missing currency stays explicitly unknown.

```zsh
uv run --locked food-discovery validate
uv run --locked food-discovery generate --source instagram --mode food
uv run --locked food-discovery run --source tiktok --dry-run --build-batch
```

These commands exercise inventory validation, offline query generation and pipeline planning on a fresh checkout. With saved artifacts, `quality` inspects coverage and freshness, and `import-db --dry-run` validates an existing manifest. See the [fictional record walkthrough](docs/pipeline-architecture.md#record-lineage) and the [synthetic PostgreSQL demonstration](docs/postgresql_import.md#run-the-synthetic-fixture-on-macos).

## System architecture

```mermaid
flowchart LR
    User[Developer or operator] --> CLI[food-discovery CLI]
    Config[Environment and local settings] --> CLI
    Inventory[JSON inventories] --> CLI
    CLI --> Social[Social collection adapters]
    Social --> Platforms[YouTube and social providers]
    CLI --> Transform[Processing, transcription and extraction]
    Transform --> Codex[Codex CLI]
    CLI --> Interpret[Mapping, seller resolution and enrichment]
    Interpret --> Places[Configured places providers]
    Social --> Files[(Saved JSON artifacts)]
    Transform <--> Files
    Interpret <--> Files
    CLI --> Reports[Quality and identity review]
    Files --> Reports
    Files --> Import[Validated batch import]
    Import --> DB[(PostgreSQL)]
    DB --> SQL[Read-only SQL queries and provenance]
```

### End-to-end data flow

```mermaid
flowchart TD
    Inventory[Inventories] --> Generate[Query and hashtag generation]
    Generate --> Collect[Selected collection provider]
    CreatorPlan[Target profile or opted-in monitoring] --> Collect
    Collect --> Raw[Raw metadata]
    Raw --> Process[Normalize and check relevance]
    Raw --> Transcribe[Optional native subtitles or local media transcription]
    Process --> Extract[Incremental Codex extraction]
    Transcribe -->|Saved transcript when available| Extract
    Extract --> Map[Inventory mapping]
    Inventory --> Map
    Map --> Resolve[Seller resolution]
    Resolve --> Enrich[Offline projection or optional places searches]
    Process --> Discover[Creator discovery and classification]
    Map --> Discover
    Resolve --> Discover
    Discover --> Identity[Creator candidates and verified profile inventory]
    Process --> Duplicate[Duplicate review inspection]
    Extract --> Duplicate
    Process --> Batch[Build and validate batch]
    Map --> Batch
    Enrich --> Batch
    Identity -->|Manual verification only| Batch
    Duplicate -->|Confirmed groups only| Batch
    Batch --> Preview[Optional read-only reconciliation]
    Preview -->|Reviewed decisions when required| Import[Transactional import]
    Batch --> Import
    Import --> DB[(PostgreSQL)]
    DB --> Preview
    DB --> SQL[Search and verification SQL]
```

The normal flow is CLI → pipeline → provider or transformation → saved artifact. The [module walkthroughs](docs/pipeline-architecture.md#python-packages) show the individual call paths. `run` orchestrates the same CLI stages and gates expensive stages behind explicit options.

## Technology stack

Versions below are constraints or tested targets from the repository. The resolved Python dependency set is in [uv.lock](uv.lock).

| Technology | Role and location | Requirement |
|---|---|---|
| [Python](https://docs.python.org/3/) and `argparse` | Pipelines, CLI, local files and test harness | Python ≥3.12, <3.14 |
| [uv](https://docs.astral.sh/uv/) and `uv_build` | Locked sync, editable installation and console entry point | uv recommended, build backend ≥0.10,<0.11 |
| JSON and [JSON Schema](https://json-schema.org/) | Inventories, evidence envelopes, manifests and Codex structured output contract | Core |
| [HTTPX](https://www.python-httpx.org/) | HTTP requests for provider APIs and native subtitle retrieval | ≥0.29.0 |
| [python-dotenv](https://github.com/theskumar/python-dotenv) | Loads local settings in provider and extraction paths | ≥1.2.4 |
| [RapidFuzz](https://rapidfuzz.github.io/RapidFuzz/) and [Jellyfish](https://github.com/jamesturk/jellyfish) | String comparison and diagnostic phonetic scores | ≥3.14.7 and ≥1.3.0 |
| [PostgreSQL](https://www.postgresql.org/docs/17/), SQL and [psycopg](https://www.psycopg.org/psycopg3/docs/) | Relational storage, import, backup and evidence queries | PostgreSQL 17 tested, psycopg ≥3.3.10, libpq for database commands |
| [YouTube Data API](https://developers.google.com/youtube/v3), [Apify](https://docs.apify.com/) and platform Actors | Public metadata discovery, channel/profile collection and saved provider metadata | Optional external services |
| [Google Places](https://developers.google.com/maps/documentation/places/web-service), [Foursquare Places](https://docs.foursquare.com/), [Geoapify](https://apidocs.geoapify.com/) | Business candidate lookup and provider evidence | Optional external services |
| [Codex CLI](https://learn.chatgpt.com/docs/cli) | Structured AI extraction subprocess, authentication managed by Codex | Optional for live extraction |
| [Instaloader](https://instaloader.github.io/) | Public Instagram Reel URL adapter | Extra `instaloader`, ≥4.15,<5 |
| [TikTokApi](https://github.com/davidteather/TikTok-Api), [Playwright](https://playwright.dev/python/) and Chromium | Public TikTok URL adapter and browser runtime | Extra `tiktokapi`, TikTokApi ≥7.3.6,<8 |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) and [FFmpeg](https://ffmpeg.org/) | Local speech recognition and temporary PCM conversion | Optional external binaries and a local model |
| [scikit-learn](https://scikit-learn.org/), [Sentence Transformers](https://sbert.net/), [DuckDB](https://duckdb.org/) and [Splink](https://moj-analytical-services.github.io/splink/) | TF-IDF, local multilingual embeddings and synthetic record linkage | Extra `matching`, ≥1.10.0, ≥6.3.0, ≥2.0.1 and ≥5.0.0 respectively |
| [unittest](https://docs.python.org/3/library/unittest.html) | Tests, mocks and PostgreSQL integration fixtures | Standard library |

## Repository structure

```text
.
├── README.md
├── FOOD_DISCOVERY_PROJECT_GUIDE.md
├── pyproject.toml / uv.lock
├── .env.example
├── docs/                          Maintainer references and runbooks
├── inventory/                     Geography, food, keywords, sellers, sources, creators
├── src/food_discovery/
│   ├── cli.py                     Console entry point and argument handling
│   ├── core/                      Configuration and usage accounting
│   ├── collectors/                Social adapters, pricing and subtitle transport
│   ├── pipelines/                 Stage orchestration and quality reporting
│   ├── discovery/                 Inventories, query generation and identity evidence
│   ├── preprocessing/            Metadata, account tags and transcripts
│   ├── extraction/                Codex prompts, input identity and food observations
│   ├── validation/                Extraction validation
│   ├── schemas/                   Extraction schema
│   ├── mapping/                   Inventory association
│   ├── resolution/                Seller grouping and identity candidates
│   ├── matching/                  Deterministic helpers and offline experiments
│   ├── enrichment/                Places providers, matching and saved associations
│   ├── storage/                   Raw social metadata persistence
│   └── database/                  Manifest verification, import and reconciliation
├── migrations/                    PostgreSQL schema changes 001–004
├── sql/                           Preflight, verification and search examples
└── tests/                         Unit and integration tests with synthetic fixtures
```

Runtime files live under `data/`. Some generated files are Git-ignored and a fresh checkout may have no local dataset. Placeholder packages, Docker scaffolding and planned modules do not imply a running API.

## Installation and quick start

Install Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). Use native arm64 tools on Apple Silicon. The core Python workflow also works on Linux with a supported Python runtime. Use a PostgreSQL 17 server and client tools for database work. On macOS, Homebrew can install `postgresql@17` and `libpq`. On Linux, use the distribution or PostgreSQL package repository for the server, client tools and shared client library. See the [PostgreSQL runbook](docs/postgresql_import.md) for the private socket fixture and macOS library discovery.

```zsh
git clone https://github.com/YOUR-ORG/food-discovery.git
cd food-discovery
uv sync --locked
uv run --locked food-discovery --help
uv run --locked food-discovery validate
uv run --locked food-discovery social-config
```

Replace the example repository URL before cloning. Offline validation and planning need no API keys. Copy [.env.example](.env.example) to `.env` when configuring providers, and populate only credentials required by selected stages. The shell environment can override local settings for a single command. See the [configuration reference](docs/cli-and-configuration.md#environment-variables).

```zsh
uv sync --locked --extra matching --extra instaloader --extra tiktokapi
uv run --locked --extra tiktokapi playwright install chromium
```

Install only the extras you need. Browser installation downloads Chromium. Local transcription requires separate setup of whisper.cpp, FFmpeg and a model. [Transcription setup](docs/transcription.md)

## Execution workflows

### Recommended incremental workflow

1. Preview the intended collection and check cached budgets. Run a bounded live collection only when authorized.
2. Process the changed source. Retrieve native captions if needed, or run local transcription on supplied media. Review an extraction dry run and extract only pending eligible inputs.
3. Map changed sources, then resolve sellers and refresh saved enrichment offline. Rebuild creator snapshots when author or seller evidence changes.
4. Build the pinned batch, inspect quality and preview the import. For a populated database, verify the backup and review reconciliation before writing.

```zsh
uv run --locked food-discovery usage --provider apify --cached
uv run --locked food-discovery collect --source tiktok --hashtag ottawafood --limit 10 --dry-run
uv run --locked food-discovery extract --source tiktok --dry-run
uv run --locked food-discovery quality
```

For a rebuild from existing extraction artifacts, remap all stale platforms before resolving. Running inside a subshell stops the sequence on the first failed stage.

```zsh
(
  set -e
  for source in youtube instagram tiktok; do
    uv run --locked food-discovery map --source "$source"
  done
  uv run --locked food-discovery resolve
  uv run --locked food-discovery enrich --offline
  uv run --locked food-discovery build-batch
  uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
)
```

This workflow writes derived JSON in the working directory. Use the [scratch-copy sequence](docs/phase13k.md#offline-rebuild) to preserve a local snapshot. The [workflow reference](docs/cli-and-configuration.md#workflow-recipes) covers first live collection, creator monitoring, subtitles, live enrichment and interrupted runs.

## PostgreSQL and historical evidence

Migrations 001–004 create source and author identities, sellers and branches, inventory-backed observations, creator links, structured claims, provider evidence and historical reconciliation. Content retains its exact source ID under its platform. A seller mention can remain unresolved and a dish can remain unassigned. Source-scoped seller and branch constraints prevent unrelated observations from joining through a reused position. Seller-level ratings live on seller mentions. Dish ratings, prices and claims reference the stable observation ID.

The importer verifies artifact freshness and alignment, serializes writes with a transaction-scoped advisory lock, and rolls back on conflicts. The current projection is `active_food_observations`. Retired records and evidence remain available in the base tables. Pricing retains the reported currency separately from contextual inference. Reviewed duplicate groups and creator links retain their original source rows.

See the [database reference](docs/database-schema.md) for every table, keys, checks, indexes, diagrams and read-only queries. Use the [operational runbook](docs/postgresql_import.md#preflight-and-backup) before applying migrations to an existing database.

## Testing and reliability

```zsh
uv sync --locked --extra matching
uv run --locked --extra matching python -m unittest discover -s tests -v
uv run --locked --extra matching python -m unittest discover -s tests -p 'test_phase13k.py' -v
```

The suite covers deterministic transforms, validation, mocked providers and Codex responses, collection deduplication, budget protection, identity conflicts, staleness, rollback and idempotency. Set `TEST_DATABASE_URL` only to a disposable PostgreSQL target for schema and import tests. See the [test database setup](docs/postgresql_import.md#run-the-synthetic-fixture-on-macos). Mocked tests exercise application behavior. Provider availability, account access and external pricing need separate live verification.

Keep secrets in the shell or ignored local configuration, and treat raw metadata, signed subtitle links, usage ledgers and operator decisions as potentially sensitive. Git ignore rules cover many runtime paths but do not blanket-ignore all of `data/`. Excerpts are treated as evidence with attribution. The application uses input validation, budget gates, guarded file writes and database transactions. Retention and public-content use still require operator review under the relevant provider policies. See [reliability and troubleshooting](docs/cli-and-configuration.md#troubleshooting).

## Limitations and roadmap

This is a local CLI and data pipeline with SQL query examples. Phase 14 adds local extraction evaluation, database integrity auditing and offline quality reporting. Backend and interface scaffolding do not offer a supported application entry point. Future linkage evaluation described in the project notes would require labelled matches and hard negatives.

Coverage depends on the inventories, provider metadata and the available caption or transcript. Mapped categories and AI-extracted claims still need evaluation against their sources. Author associations, ambiguous sellers and legacy food changes can need manual review. Seller-branch identity and provider associations can be unavailable, and strict price queries may exclude otherwise useful evidence. The Phase 13K rehearsal used a reconstructed legacy database. Follow the runbook to verify any actual populated target on its own restore.


## Local AI extraction

Phase 14A adds an opt-in Ollama provider and an isolated benchmark against the saved Codex extractions. Run `uv run --locked food-discovery benchmark-extraction --dry-run` to verify which videos have comparable references. See the [local AI benchmark guide](docs/local_ai_benchmark.md) for setup, execution, resuming and reviewing results.

## Documentation index

| Reference | Contents |
|---|---|
| [Pipeline architecture](docs/pipeline-architecture.md) | Module dependencies, collection lifecycle, AI extraction, entity resolution and JSON lineage |
| [CLI and configuration](docs/cli-and-configuration.md) | Every command, environment variables, provider selection, recipes and troubleshooting |
| [Database schema](docs/database-schema.md) | Four migrations, ER diagrams, all tables, import sequence and SQL |
| [Social collection](docs/social_collection.md) | Provider behavior and budget operations |
| [Transcription](docs/transcription.md) | Native subtitle support and whisper.cpp setup |
| [AI extraction](docs/ai_extraction.md) | Prompting, provenance, quality and replay |
| [Matching engine](docs/matching_engine.md) | Deterministic comparisons and experiments |
| [Multi-provider enrichment](docs/multi_provider_enrichment.md) | Places matching and evidence retention |
| [Creator discovery](docs/creator_discovery.md) | Classification, review decisions and monitoring |
| [PostgreSQL operations](docs/postgresql_import.md) | Backup, verified restore, migrations and controlled import |
| [Phase 14 integration and data quality](docs/phase14.md) | Offline quality checks, evidence reconciliation and read readiness |
| [Database audit](docs/database_integrity.md) | PostgreSQL integrity and historical membership |
| [Database upgrade and recovery](docs/database_upgrade.md) | Verified backup and preservation import |
| [Phase 13K verification](docs/phase13k.md) | Stabilization results and preserved-data rehearsal |
| [Project guide](FOOD_DISCOVERY_PROJECT_GUIDE.md) and [inventory guide](inventory/README.md) | Development context and inventory conventions |
