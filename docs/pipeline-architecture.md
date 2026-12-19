# Pipeline architecture and data lineage

[Back to the README](../README.md)

## Python packages

```mermaid
flowchart LR
    CLI[cli.py] --> Pipe[pipelines]
    CLI --> Disc[discovery]
    Core[core config and api_usage] --> Pipe
    Pipe --> Collect[collectors]
    Collect --> Storage[storage]
    Pipe --> Prep[preprocessing]
    Pipe --> Extract[extraction]
    Extract --> Validate[validation and schemas]
    Pipe --> Map[mapping]
    Pipe --> Resolve[resolution]
    Pipe --> Enrich[enrichment]
    Enrich --> Match[matching]
    Resolve --> Match
    Map --> Match
    Disc --> Match
    CLI --> DB[database]
    DB --> Disc
    DB --> Resolve
```

| Module | Call path, inputs and outputs |
|---|---|
| [CLI](../src/food_discovery/cli.py) and [orchestrator](../src/food_discovery/pipelines/discovery_pipeline.py) | The installed script invokes `main(argv)`. `run_pipeline` plans or dispatches ordinary CLI handlers in order and halts on failure or stale prerequisites. |
| [Configuration](../src/food_discovery/core/config.py), [inventory loader](../src/food_discovery/discovery/inventory_loader.py), [validator](../src/food_discovery/discovery/inventory_validator.py) | `load_inventories` loads master JSON and the food supplement. `validate_inventories` checks IDs, hierarchy references and manual creator rules. |
| [Query generator](../src/food_discovery/discovery/query_generator.py) | `generate_broad_queries`, `generate_food_queries`, `generate_seller_queries` and `generate_instagram_hashtags` combine inventories into discovery terms. Instagram generation prints tags. YouTube generation sends the first three queries through collection. |
| [Collection pipeline](../src/food_discovery/pipelines/collection_pipeline.py), [TikTok adapter](../src/food_discovery/collectors/social_media/tiktok.py), [raw storage](../src/food_discovery/storage/social_raw.py) | `collect_apify` starts or continues a run and invokes `merge_videos` or `merge_reels`. `merge_records` standardizes permitted metadata and deduplicates aliases before writing raw JSON. `collect_youtube` deduplicates search result IDs before loading video details. |
| [Processing](../src/food_discovery/pipelines/processing_pipeline.py), [standardizer](../src/food_discovery/preprocessing/standardizer.py), [account mentions](../src/food_discovery/preprocessing/account_mentions.py) | `process_source` reads raw metadata, standardizes identities, retains provider tag evidence, removes raw payloads from the processed projection, cleans text and applies inventory relevance checks. |
| [Transcription](../src/food_discovery/pipelines/transcription_pipeline.py), [subtitle transport](../src/food_discovery/collectors/subtitle_http.py), [parsers](../src/food_discovery/preprocessing/subtitles.py), [local Whisper](../src/food_discovery/preprocessing/local_whisper.py) | `transcribe` selects eligible saved content. `fetch_subtitle`, `parse_subtitles` and `transcribe_files` return text and timed segments for storage. |
| [Extraction pipeline](../src/food_discovery/pipelines/extraction_pipeline.py), [input planner](../src/food_discovery/extraction/inputs.py), [Codex integration](../src/food_discovery/extraction/ai_extractor.py) | `extract_source` calls `plan_inputs` and `plan_batches`, then `extract_food_data` and `run_codex` for selected batches. Writes source-scoped observations, provenance and journals. |
| [Output validation](../src/food_discovery/validation/extraction_validator.py), [observations](../src/food_discovery/extraction/observations.py) | `validate_video` checks structure and values. `attribute_evidence` checks excerpts against stored source text and aligns unique transcript spans. |
| [Mapping](../src/food_discovery/pipelines/mapping_pipeline.py), [mapper](../src/food_discovery/mapping/inventory_mapper.py) | `run_mapping_pipeline` calls `map_food`, `map_seller_type` and location mapping helpers. Mapped JSON retains extracted wording plus typed inventory associations. |
| [Seller resolution pipeline](../src/food_discovery/pipelines/resolution_pipeline.py), [resolver](../src/food_discovery/resolution/seller_resolver.py) | `run_resolution_pipeline` passes mapped mentions to `resolve_sellers`. Outputs seller groups, stable resolver identities, source references, unresolved mentions and review candidates. |
| [Enrichment](../src/food_discovery/pipelines/enrichment_pipeline.py), [registry](../src/food_discovery/enrichment/provider_registry.py), [matcher](../src/food_discovery/enrichment/seller_enricher.py), [associations](../src/food_discovery/enrichment/associations.py) | `run_enrichment_pipeline` loads resolved groups and eligible saved decisions. Provider adapters normalize candidates. The matcher evaluates identity rules and saves provider-specific outcomes and history. |
| [Creator inventory](../src/food_discovery/discovery/creator_inventory.py), [classifier](../src/food_discovery/classification/creator_classifier.py), [identity resolution](../src/food_discovery/discovery/creator_identity.py), [monitoring](../src/food_discovery/pipelines/creator_monitoring.py) | `discover` reads saved source, extraction and seller evidence. `resolve_creators` compares account references against manual decisions. Monitoring plans collection only for opted-in eligible profiles. |
| [Duplicate review](../src/food_discovery/discovery/review_duplicates.py), [quality](../src/food_discovery/pipelines/quality.py) | `inspect_reviews` compares saved caption or transcript evidence and manual groups. `quality` inspects coverage and freshness. Both report locally. |
| [Current batch](../src/food_discovery/database/current_batch.py), [artifact reader](../src/food_discovery/database/import_artifacts.py), [importer](../src/food_discovery/database/importer.py) | `build_current_batch` writes a manifest after validation. `load_batch` reads and checks pinned inputs. `import_batch` applies the resulting records transactionally. |

## Collection and cost control

For `collect --source tiktok --hashtag ottawafood --limit 10`, the CLI validates the mutually exclusive selector, calls `source_provider` and packages the bounded request with `tiktok.actor_input`. For Apify it calls `collect_apify`, which starts a reserved run, retrieves its results and merges source IDs through `tiktok.merge_videos`. A successful run can invoke automatic native subtitle retrieval when enabled. A failure from the provider or local merge reports the existing reservation so it can be resumed. A dry run prints the request plan without dispatch.

```mermaid
sequenceDiagram
    actor User
    participant CLI as cli.main
    participant Config as social_config
    participant Pipeline as collection_pipeline
    participant Provider as Apify adapter
    participant Storage as social_raw
    User->>CLI: collect TikTok hashtag with limit
    CLI->>Config: Check source and provider selection
    CLI->>CLI: Validate and build actor_input
    alt Dry run
        CLI-->>User: Sanitized plan
    else Apify collection
        CLI->>Pipeline: collect_apify
        Pipeline->>Provider: Reserve, dispatch and retrieve
        alt Valid output
            Pipeline->>Storage: Standardize and merge videos
            Pipeline->>Provider: Mark results collected
            Pipeline-->>User: Counts, charge status and output path
        else Provider or merge failure
            Pipeline-->>CLI: Safe diagnostic and reservation
            CLI-->>User: Error and recovery command
        end
    end
```

```mermaid
flowchart LR
    Options[Source, selector, enable gates] --> Y[YouTube Data API]
    Options --> IA[Instagram Apify Actors]
    Options --> TA[TikTok Apify Actor]
    Options --> IL[Instaloader public Reel URL]
    Options --> TT[TikTokApi public video URL]
    Y --> YM[Keywords or channel uploads]
    IA --> IM[Hashtags, keyword-to-tag or creator]
    TA --> TM[Hashtag, keyword, URL or creator]
    TA -->|Enabled URL-only pre-dispatch budget fallback| TT
    YM --> Merge[Platform identifiers and alias deduplication]
    IM --> Merge
    TM --> Merge
    IL --> Merge
    TT --> Merge
    Merge --> Raw[(Raw platform JSON)]
```

```mermaid
flowchart TD
    Start[Selected Actor and bounded input] --> Check[Read billing cycle and pricing events]
    Check --> Gate{Pricing known and budget sufficient?}
    Gate -->|No| Block[Block dispatch]
    Gate -->|Yes| Reserve[Lock and reserve maximum run cost]
    Reserve --> Dispatch[Start Actor and record run ID]
    Dispatch --> Poll[Poll existing run]
    Poll --> Results[Read terminal status, charge and dataset]
    Results --> Persist[Merge valid results and mark collected]
    Results --> Reconcile[Reconcile posted and unposted charge]
    Reconcile --> Check
    Dispatch -->|Interrupted or uncertain| Recover[Recover reservation and original run ID]
    Recover --> Poll
```

Apify budget is shared across social sources. Unknown pricing, unverified accounting and unaffordable enabled events can block a run. A reservation is a conservative commitment, and a successful request can leave a charge unposted until billing catches up. Read the [collection and accounting runbook](social_collection.md) for exact recovery rules and the [provider table](cli-and-configuration.md#providers-and-costs) for service boundaries.

## Transcription and extraction

```mermaid
flowchart TD
    Start[Saved platform metadata] --> Prior{Existing transcript and no force?}
    Prior -->|Yes| Use[Reuse transcript]
    Prior -->|No| Mode{Requested method}
    Mode -->|Native or auto| Track{Supported native subtitle metadata?}
    Track -->|Yes| Fetch[Fetch permitted subtitle URL]
    Fetch --> Parse[Parse WebVTT, SRT or TikTok JSON]
    Track -->|No| Missing[Record unavailable status]
    Mode -->|Whisper| Local[Supplied local media, FFmpeg and whisper-cli]
    Missing -->|Auto with eligible local media and enabled Whisper| Local
    Parse --> Save[(Transcript text and segments)]
    Local --> Save
    Fetch -->|Failure| Journal[(Transcription diagnostics)]
    Local -->|Failure| Journal
    Use --> Extract[Transcript-enhanced extraction]
    Save --> Extract
```

Native retrieval is supported for eligible saved TikTok metadata. The CLI accepts every source for explicit local-media transcription. Availability and authorization of a subtitle URL are separate from the presence of caption metadata. [Transcription behavior and retry rules](transcription.md)

```mermaid
sequenceDiagram
    participant Files as Processed and transcript artifacts
    participant Plan as Extraction input planner
    participant AI as Codex CLI
    participant Validate as Validation and evidence attribution
    participant Store as Extraction artifacts
    Files->>Plan: Content, transcript and previous provenance
    Plan->>Plan: Select new or changed inputs and fit prompt limits
    alt Dry run or no eligible inputs
        Plan-->>Files: Report plan without model request
    else Pending batch
        Plan->>AI: Prompt and output schema
        AI-->>Validate: Structured rows and available usage metadata
        Validate->>Validate: Check IDs, fields, scales and quoted evidence
        Validate->>Store: Atomic merge of valid rows and provenance
        Validate->>Store: Recovery warnings and rejected record diagnostics
    end
```

The AI extracts reported sellers, events, dishes, prices, ratings, food claims and uncertainty from captions or transcripts. It handles variation in natural language before deterministic code joins records and checks schema and evidence. The subprocess uses the repository's [output schema](../src/food_discovery/schemas/extraction_schema.json). Planning uses input hashes, defaults to at most 20 videos per batch, and limits prompts to 24,000 UTF-8 bytes. Oversized individual requests are reported. Isolation by exact source ID lets valid batch rows advance while keeping previous valid records for failures. Optional recovery includes supported ratings or handles and writes warnings. Available token usage measures model activity rather than provider billing. A valid record can still contain an interpretation error. See [AI extraction](ai_extraction.md).

Mapping applies exact names and aliases, then supported compounds, categories, suffixes and evidence-backed descriptions. Ties can remain ambiguous. Distinct protein and serving forms matter. The text matcher uses Unicode normalization. Diagnostic tools additionally use phonetic comparison, sparse TF-IDF, Haversine distance, optional multilingual MiniLM embeddings and a synthetic Splink/DuckDB linkage experiment. These experiments are separate from default seller identity assignment. [Matching engine](matching_engine.md)

## Seller, provider and creator identities

```mermaid
flowchart LR
    Mention[Mapped seller mention] --> Key[Normalize seller name, geography and address]
    Key --> Compare{Compatible unique group?}
    Compare -->|Yes| Group[Resolved seller group and source references]
    Compare -->|Missing or conflicting evidence| Review[Unresolved mention or candidate]
    Group --> DB[Importer checks durable seller and branch continuity]
    DB -->|Conflict| NoLink[Preserve facts and avoid unsafe association]
```

Seller resolution uses reported names, geographic scope and compatible address keys. Ambiguous branch associations and weak handle signals remain reviewable. The importer independently checks continuity with existing source mentions and persisted resolver links. Places scoring is a later step. Its [deterministic rules](../src/food_discovery/enrichment/seller_enricher.py) compare full or extended names and geographic and address components. High confidence requires compatible country, province and locality with supporting numbered-street evidence. Multiple plausible distinct provider IDs remain ambiguous. Haversine distance is available as a separate diagnostic.

```mermaid
flowchart TD
    Sellers[Resolved seller groups] --> Saved[Saved provider outcomes and history]
    Saved --> Offline{Offline mode?}
    Offline -->|Yes| Project[Rebuild saved outcome projection]
    Offline -->|No| Select[Select provider and eligible groups]
    Select --> Quota{Credentials and local quota available?}
    Quota -->|No| Skip[Record diagnostic or skip provider]
    Quota -->|Yes| Places[Google Places, Foursquare or Geoapify]
    Places --> Score[Normalize and score candidates]
    Score --> Result[Matched, probable, ambiguous or unmatched]
    Result --> Project
    Result --> History[Provider-specific saved evidence]
    Project --> Import[Batch import considers eligible Google evidence]
    Import --> Links[Active branch provider links]
```

```mermaid
flowchart TD
    Content[Content authors and stable platform IDs] --> Profiles[Discovered profiles and classifications]
    Profiles --> Candidates[Cross-platform candidates]
    Decisions[Manual associations, rejections and exclusions] --> Candidates
    Decisions --> Verified[Verified identities]
    Profiles --> Monitor[Check opted-in eligible profiles]
    Decisions --> Monitor
    Monitor --> Checkpoint[Publication checkpoints and limits]
    Checkpoint --> Collect[Targeted incremental collection]
    Collect --> Dedup[Deduplicate by platform ID and aliases]
    Dedup --> Content
```

Business account tags are separate from creator verification, seller ownership and branch identity. Caption or transcript similarity can suggest a duplicate review. The comparator requires at least 12 words on each side and a similarity of at least 0.85, with supporting identity or seller evidence. Confirmation requires manual evidence and keeps both original posts. Monitoring is opt-in per profile, with exclusions evaluated before collection. [Creator discovery and monitoring](creator_discovery.md)

## Record lineage

These runtime artifacts use JSON. Paths may be absent on a fresh checkout.

| Stage or artifact | Producer → consumer | Identity and updates |
|---|---|---|
| `data/raw/<source>.json` | Collection → processing, transcription and creator discovery | Platform ID plus supported aliases, merge and deduplicate under provider-specific storage rules |
| `data/processed/<source>.json` | Processing → extraction, creator discovery and batch import | Exact platform source IDs, regenerated projection with raw checksum where available |
| `data/transcripts/<source>.json` | Transcription → extraction and batch validation | Exact source IDs, stores text, method and timed segments, successful updates merge |
| `data/extracted/<source>.json` | Extraction → mapping and quality | Source IDs with input fingerprints and provenance, accepted rows merged |
| `data/baselines/extraction/` | Extraction archival → comparison and migration investigations | Snapshot of prior extraction evidence per source |
| `data/mapped/<source>.json` | Mapping → resolution and batch builder | Source IDs plus inventory revision, deterministic regeneration |
| `data/resolved/sellers.json` | Resolution → enrichment, creators and import | Resolver groups with source references, rebuilt projection |
| `data/enriched/sellers.json` | Live or offline enrichment → batch builder | Resolver groups and provider identity, preserves applicable history and refreshes projection |
| `data/creators/` | Discovery, resolution and monitoring → operator review or future runs | Stable profile IDs, candidate snapshots and monitoring state |
| `data/batches/current.json` | Builder → dry run, reconciliation or import | Relative inputs and SHA-256 pins, replaced after validation |
| `data/usage/` | API adapters and Apify accounting → budget checks and reports | Provider, operation, cycle or reservation, guarded updates |
| `data/failed/`, `data/warnings/`, `data/diagnostics/` | Failed attempts, recoveries and inspections → operator remediation | Stage-specific source or run identifiers, saved locally where supported |
| Reconciliation decisions, operator-selected JSON file | Human review → `import-db --reconcile-food` | Source, observation and reviewed fingerprints, stale or unused decisions rejected |

For the fictional post `tiktok / 7100000000000000001`, the excerpts below illustrate selected fields from each artifact. Full records carry additional schema fields and validation metadata.

<details>
<summary>Fictional JSON lineage examples</summary>

**Raw metadata fragment**

```json
{"source":"tiktok","provider":"apify","source_id":"7100000000000000001","description":"Cedar Lantern Kitchen and Maple Spoon Bakery"}
```

**Processed metadata fragment**

```json
{"source":"tiktok","source_id":"7100000000000000001","description":"Cedar Lantern Kitchen and Maple Spoon Bakery","relevance":{"status":"relevant"}}
```

**Transcript fragment**

```json
{"source_id":"7100000000000000001","method":"native_subtitles","transcript":"The chicken shawarma plate is twelve dollars.","segments":[{"text":"The chicken shawarma plate is twelve dollars.","start_seconds":0,"end_seconds":3}]}
```

**Extraction fragments**

```json
{"source_id":"7100000000000000001","schema_version":2,"sellers":[{"name":"Cedar Lantern Kitchen","food_items":[{"name":"Chicken shawarma plate","ratings":[{"score":8,"scale":10,"reviewer":"creator","label":null}],"prices":[{"amount":"12","kind":"item","currency":null,"context":"reported"}]}]},{"name":"Maple Spoon Bakery","food_items":[{"name":"Brownie"}]}]}
```

**Mapping, resolution and enrichment fragments**

```json
{"raw_name":"Brownie","food_id":"brownie","category_id":"cookies_and_brownies","match_type":"exact_or_alias"}
```

```json
{"name":"Cedar Lantern Kitchen","source_references":[{"source":"tiktok","source_id":"7100000000000000001"}]}
```

```json
{"name":"Cedar Lantern Kitchen","provider_results":{"google_places":{"provider":"google_places","status":"not_attempted","external_id":null,"candidate_ids":[]}}}
```

**Manifest paths fragment**

```json
{"processed":["../processed/tiktok.json"],"mapped":["../mapped/tiktok.json"],"resolved":"../resolved/sellers.json","enriched":"../enriched/sellers.json","transcripts":["../transcripts/tiktok.json"]}
```

</details>

In PostgreSQL this becomes one `source_content` row, two `seller_mentions`, two observations, and separate rating and price rows attached to the plate. The bakery's observation remains distinct even when geography or identity is unresolved. See [database relationships and import](database-schema.md).

```mermaid
flowchart LR
    Encounter[Video collected or encountered again] --> Identity{Exact ID or known alias?}
    Identity -->|New| Raw[Merge new raw record]
    Identity -->|Existing| Existing[Reuse existing raw evidence]
    Raw --> Plan[Compare processed input and saved provenance]
    Existing --> Plan
    Transcript[New or changed transcript] --> Plan
    Failure[Prior extraction failed] --> Plan
    Plan -->|Changed, new or retry eligible| Extract[Extract and retain prior valid rows on failure]
    Plan -->|Unchanged| Skip[Reuse saved extraction]
    Extract --> Current[Remap, resolve and rebuild stale snapshots]
    Skip --> Current
    Current --> Import[Import validated batch]
    Import -->|Equivalent state| NoWrite[Unchanged records]
```

## Architectural trade-offs

| Choice | Problem it solves and cost |
|---|---|
| Python CLI and independent stages | Normal entry points are easy to inspect, rerun and test. Operators coordinate files and processes explicitly. See [cli.py](../src/food_discovery/cli.py). |
| JSON boundaries and relational query store | Artifacts preserve replayable evidence and make local diagnosis straightforward. Rebuilds and checksum validation are needed after input changes. SQL adds integrity and joins. See [freshness.py](../src/food_discovery/database/freshness.py). |
| Inventory rules plus AI extraction | Natural-language extraction broadens coverage. Deterministic validation retains uncertainty and can reject output, but cannot independently verify every claim. See [inputs.py](../src/food_discovery/extraction/inputs.py). |
| Native subtitles and optional local transcription | Saved provider captions can avoid media handling. Availability depends on metadata and URL lifetime. Local transcription adds external binaries and compute. See [transcription_pipeline.py](../src/food_discovery/pipelines/transcription_pipeline.py). |
| Explicit provider and identity decisions | Independent ledgers, account IDs, stable seller keys and manual associations reduce accidental costs and false merges. Some records remain unresolved. See [apify.py](../src/food_discovery/collectors/apify.py) and [creator_identity.py](../src/food_discovery/discovery/creator_identity.py). |
| Observation history and claim separation | Imported reviews remain traceable through refinements, splits and retirement. Active queries must use the current projection. See [reconciliation.py](../src/food_discovery/database/reconciliation.py). |
