# CLI, configuration and operations

[Back to the README](../README.md)

## Command reference

Prefix examples with `uv run --locked food-discovery` unless an extra is required. Run `food-discovery <command> --help` for parser syntax. In this table, source means `youtube`, `instagram` or `tiktok`. Database target means the configured `DATABASE_URL`.

| Command and example arguments | Options and default | Inputs, result and effects |
|---|---|---|
| `status` | None | Lists loaded inventories locally. |
| `validate` | None | Checks inventory and manual creator definitions locally. |
| `social-config` | None | Shows selected providers, enable gates and credential presence offline. |
| `generate --source instagram --mode food` | Source defaults to YouTube. Modes broad, food, seller. | Instagram prints hashtags offline. YouTube sends the first three generated searches and merges raw results. |
| `collect --source tiktok --hashtag ottawafood --limit 10 --dry-run` | Required source and one of `--creator`, `--hashtag`, `--query`, `--url`, `--resume`. Adapter-specific limits. `--run-id` requires resume. | Dry run previews locally. Live writes raw metadata and usage or reservations. YouTube uses only creator mode here. Resume continues an existing reservation. |
| `process --source tiktok` | Defaults to YouTube. | Raw → regenerated processed projection on disk. |
| `transcribe --source tiktok --method native --limit 1 --dry-run` | Required source. Native default, auto or whisper. `--media`, `--source-ids`, `--limit`, `--force`, `--dry-run`. | Native may fetch an eligible remote subtitle. Whisper works with supplied local media and model. Writes transcripts or failure state outside dry run. |
| `extract --source tiktok --dry-run` | YouTube default, batch size 20. `--source-ids`, `--upgrade-schema`, `--force`. | Plans pending input offline. Live invokes Codex and saves accepted extraction, provenance and diagnostics. |
| `extraction-config` | None | Locally validates Codex overrides without invoking the model. |
| `compare-extractions --source tiktok --json` | Required source. `--baseline`, `--source-ids`, `--json`. | Compares prior and current evidence offline. |
| `map --source tiktok` | Defaults to YouTube. | Extracted → mapped JSON. |
| `resolve` | None | Reads all mapped sources, generates seller resolution snapshot. |
| `enrich --offline` | Provider defaults to `auto`. Explicit Google Places, Foursquare or Geoapify. `--limit`, `--seller-id`, `--force` or `--retry-unmatched`. | Offline refreshes projection from saved evidence. Live makes permitted provider calls and saves results and usage. |
| `debug-enrichment --seller-id "$seller_id"` | Seller ID required. Provider defaults to `google_places`. | Runs live matching diagnostics for the selected seller. |
| `place-details --seller-id "$seller_id" --provider google_places` | Seller ID required, optional provider. | Looks up live details using retained eligible association. |
| `discover-creators` | None | Builds discovered creator evidence offline from saved artifacts. |
| `creators --source tiktok --candidates` | `--source`, `--type`, `--author-id`, `--verified`, `--candidates`. Types are defined in creator inventory. | Lists local profiles, manual decisions or candidate evidence. |
| `resolve-creators` | None | Writes local resolution and candidate snapshots using manual decisions and source evidence. |
| `monitor-creators --dry-run --max-creators 1` | Optional `--source`, `--creator`. Defaults max 3 creators and 5 results per creator. | Dry run shows eligible plans. Live may collect for opted-in profiles and update monitoring state. |
| `review-duplicates --json` | Optional `--source`, `--json`. | Compares saved review evidence and manual groups offline. |
| `quality --json` | Optional `--source`, `--json`. | Reports artifact coverage and staleness without connecting to PostgreSQL. |
| `usage` or `usage --provider apify --cached` | `--cached` requires Apify. | Default reads local operation counters. Apify mode refreshes account usage unless cached. |
| `debug-apify --actor clockworks/tiktok-scraper --hashtag ottawafood` | One of `--actor`, `--run-id`. Actor context optionally creator, hashtag or query. `--inspect-results` requires run ID. | Reads current remote pricing or an existing run. No dispatch. Dataset inspection can incur storage usage. |
| `compare-names --left 'Cedar Lantern' --right 'Cedar Lantern Kitchen'` | Both strings required. `--semantic` opts into a locally cached model. | Normalized, fuzzy, phonetic and optional TF-IDF or embedding diagnostics. |
| `compare-coordinates --left 45.42 -75.69 --right 45.43 -75.70` | Both latitude/longitude pairs required. | Haversine distance in metres, offline. |
| `matching-experiment` | Requires matching extra. | Runs synthetic Splink/DuckDB experiment. |
| `setup-matching-model` | Requires matching extra. | Downloads optional multilingual model into local cache. |
| `build-batch` | None | Verifies derivation and writes `data/batches/current.json`. Offline. |
| `import-db --input data/batches/current.json --dry-run` | Required input. `--preserve-existing`, `--reconcile-food DECISIONS`. | Dry run validates files without libpq. Live writes transactionally to PostgreSQL. |
| `reconcile-food --input data/batches/current.json --dry-run --json` | Required input and dry-run flag. Optional platform, source ID and JSON output. | Read-only comparison against the migrated target. |
| `run --source tiktok --dry-run --build-batch` | YouTube/broad/default batch 20. Optional collect, query, transcribe method, extract, enrich, build-batch, import-db. | Dry run prints stages. Without dry run processes/maps, refreshes identity and offline enrichment, then executes explicitly enabled extra stages. |

## Environment variables

Shell exports override dotenv-loaded values because the loader uses its default non-overriding behavior. The inventory path resolves against the working directory unless overridden. Boolean flags take `true` or `false`. Use `social-config`, `extraction-config` and `usage` to check effective values without printing secrets.

| Variable | Purpose, default and accepted values | Sensitivity |
|---|---|---|
| `FOOD_DISCOVERY_INVENTORY_DIR` | Optional directory path, default `inventory` | Local path |
| `DATABASE_URL` | Required for database reads/writes, unset by default. libpq connection string or PostgreSQL DSN. | May contain credentials |
| `TEST_DATABASE_URL` | Optional under tests. Disposable PostgreSQL target. Unset skips DB integration tests. | May contain credentials |
| `YOUTUBE_ENABLED`, `INSTAGRAM_ENABLED`, `TIKTOK_ENABLED` | Collection gates, each true by default | No |
| `YOUTUBE_PROVIDER` | Defaults to and accepts `youtube` | No |
| `INSTAGRAM_PROVIDER` | `apify` default or `instaloader` | No |
| `TIKTOK_PROVIDER` | `apify` default or `tiktokapi` | No |
| `YOUTUBE_API_KEY` | Required for live YouTube, unset by default, example `YOUR_YOUTUBE_KEY` | Yes |
| `APIFY_ENABLED` | True by default, enables Apify dispatch | No |
| `APIFY_API_TOKEN` | Required for remote Apify operations, unset by default, example `YOUR_APIFY_TOKEN` | Yes |
| `APIFY_INSTAGRAM_CREATOR_ACTOR` | Default `apify/instagram-reel-scraper`. Also accepts `apify/instagram-scraper`. | No |
| `APIFY_MONTHLY_LIMIT_USD`, `APIFY_MAX_RUN_COST_USD`, `APIFY_WARNING_PERCENT` | Local budget, per-run cap and warning percentage, default `5.00`, `0.25`, `80`. Use finite nonnegative monetary values and a warning percentage greater than 0 and at most 100. | No |
| `INSTALOADER_ENABLED`, `TIKTOKAPI_ENABLED` | False by default. Enable explicit optional public URL collectors. | No |
| `SOCIAL_AUTO_FALLBACK` | False by default. Eligible TikTok URL budget fallback only. | No |
| `GOOGLE_PLACES_API_KEY` | Required for live Google Places, unset by default, example `YOUR_GOOGLE_PLACES_KEY` | Yes |
| `FOURSQUARE_ENABLED`, `GEOAPIFY_ENABLED` | False by default. Enables eligible providers. | No |
| `FOURSQUARE_API_KEY`, `GEOAPIFY_API_KEY` | Required for corresponding live operation, unset by default. Use placeholders `YOUR_FOURSQUARE_KEY`, `YOUR_GEOAPIFY_KEY`. | Yes |
| `FOURSQUARE_RETAIN_IDS` | False by default. Enables retention of eligible Foursquare IDs. | No |
| `CODEX_EXTRACTION_MODEL` | Optional CLI model override. Unset or empty inherits Codex defaults. The example sets `gpt-6.2-sol`. | No |
| `CODEX_EXTRACTION_REASONING_EFFORT` | Unset or empty inherits Codex defaults. Accepted overrides low, medium, high, xhigh, max, ultra. Example uses low. Provider/model compatibility still applies. | No |
| `AUTO_NATIVE_SUBTITLES` | False by default. Enables follow-up native retrieval after supported TikTok Apify collection. | No |
| `WHISPER_ENABLED`, `WHISPER_MODEL` | False and `models/ggml-base.bin` by default. Explicit local transcription enable gate and model path. | Local path |

Monitoring uses per-profile decisions in `inventory/master_creator_inventory.json`, plus CLI filters and limits. Experimental matching uses the optional extra and explicit model setup. Neither adds an application environment variable.

A minimal offline environment can be empty. A safe example disables dispatch:

```dotenv
APIFY_ENABLED=false
AUTO_NATIVE_SUBTITLES=false
WHISPER_ENABLED=false
```

For enabled features, start from [.env.example](../.env.example). This extended illustration uses placeholders and a password-free local DSN. Credential placeholders must be replaced before remote calls.

```dotenv
DATABASE_URL=postgresql:///food_discovery_demo
YOUTUBE_API_KEY=YOUR_YOUTUBE_KEY
GOOGLE_PLACES_API_KEY=YOUR_GOOGLE_PLACES_KEY
APIFY_API_TOKEN=YOUR_APIFY_TOKEN
APIFY_MONTHLY_LIMIT_USD=5.00
APIFY_MAX_RUN_COST_USD=0.25
FOURSQUARE_ENABLED=false
GEOAPIFY_ENABLED=false
CODEX_EXTRACTION_REASONING_EFFORT=low
```

Example one-command override:

```zsh
CODEX_EXTRACTION_REASONING_EFFORT=medium uv run --locked food-discovery extraction-config
```

## Providers and costs

| Provider | Scope and selectors | Authentication, execution and limits |
|---|---|---|
| YouTube Data API | Generated keyword searches and channel uploads. Video metadata and details, no video download in collection. | Remote API key, quota. No alternative provider. |
| Apify Instagram | Hashtag Scraper for hashtag discovery and keyword-to-tag requests. Reel Scraper or Instagram Scraper for creator profiles. | Remote Actor token, run/event and potential storage costs. Public metadata only under supported selectors. |
| Apify TikTok | Clockworks Actor for hashtag, keyword, public URL and creator discovery. Can save native subtitle metadata. | Remote Actor token and pricing gates. Optional eligible TikTok URL fallback to enabled TikTokApi. |
| Instaloader | Single public Instagram Reel URL. | Local Python adapter making live platform requests. Access can be restricted. No keyword, creator or automatic fallback mode. |
| TikTokApi / Playwright | One public video URL with Chromium. | Local browser making live platform requests. The adapter uses a public-page data path and does not collect session cookies. Does not handle discovery queues or automatic media downloads. |
| Google Places | Seller search and retained place details. | Remote API key and operation buckets. Default places provider for automatic selection. Eligible high-confidence results can support imported branch links. |
| Foursquare | Seller search and allowed details when enabled. | Remote API key, rolling local Pro budget, ID retention opt-in. |
| Geoapify | Seller search and allowed details when enabled. | Remote API key, rolling local credit budget and provider attribution. |

Repository guardrails in [api_usage.py](../src/food_discovery/core/api_usage.py) count YouTube search and read buckets daily. Google Places local monthly limits are 4,500 Text Search Pro, 9,000 Details Essentials, 4,500 Details Pro and 900 for each enterprise details bucket. Foursquare caps the app counter at 450 in a rolling 32-day window and Geoapify at 2,700 credits in 25 hours. These are local configured values, separate from account limits, current billing and provider prices.

Apify verifies pricing and compares account usage, outstanding reservations and unposted charges against the configured budget and run cap before dispatch. Live usage updates account cycle snapshots. Cached usage is offline and can be stale. Operator recovery attaches the original run to the reservation rather than starting another billable run. Use dry runs, bounded result limits and explicit provider selection. Inspect [social collection](social_collection.md) before scheduling or increasing limits.

## Workflow recipes

### Plan locally, then collect deliberately

```zsh
uv run --locked food-discovery social-config
uv run --locked food-discovery usage --provider apify --cached
uv run --locked food-discovery run --source youtube --mode food --collect --dry-run
uv run --locked food-discovery generate --source instagram --mode food
uv run --locked food-discovery collect --source instagram --hashtag ottawafood --limit 2 --dry-run
uv run --locked food-discovery collect --source tiktok --query "Ottawa lunch" --limit 2 --dry-run
uv run --locked food-discovery collect --source tiktok --hashtag ottawafood --limit 2 --dry-run
```

After configuring credentials, verifying terms and reviewing the selected plans, the following are separate live alternatives. Scope only the first experiment you intend to perform.

```zsh
uv run --locked food-discovery generate --source youtube --mode food
uv run --locked food-discovery collect --source instagram --hashtag ottawafood --limit 2
uv run --locked food-discovery collect --source tiktok --query "Ottawa lunch" --limit 2
```

For targeted creator collection, set `creator_selector` to an eligible local stable author ID or supported public profile selector.

```zsh
uv run --locked food-discovery collect --source tiktok --creator "$creator_selector" --limit 2 --dry-run
```

### Process input and review transcription and extraction

```zsh
(
  set -e
  for source in youtube instagram tiktok; do
    uv run --locked food-discovery process --source "$source"
  done
  uv run --locked food-discovery transcribe --source tiktok --method native --limit 1 --dry-run
  uv run --locked food-discovery extract --source tiktok --dry-run
)
```

Use a saved, eligible `video_id` for native retrieval or an authorized local `media_file` for Whisper. The final command sends the current inputs to Codex. A matching transcript is included automatically when usable.

```zsh
uv run --locked food-discovery transcribe --source tiktok --method native --source-ids "$video_id"
uv run --locked food-discovery transcribe --source tiktok --method whisper --source-ids "$video_id" --media "$media_file"
uv run --locked food-discovery extract --source tiktok --source-ids "$video_id"
```

### Resolve, enrich and review creators

Use the [offline rebuild](../README.md#recommended-incremental-workflow) to refresh mappings and seller groups first. The optional live enrichment example requires a selected resolver UUID and configured key.

```zsh
uv run --locked food-discovery enrich --offline
uv run --locked food-discovery discover-creators
uv run --locked food-discovery resolve-creators
uv run --locked food-discovery creators --candidates
uv run --locked food-discovery review-duplicates --json
uv run --locked food-discovery monitor-creators --dry-run --max-creators 1
```

```zsh
uv run --locked food-discovery enrich --provider google_places --seller-id "$seller_id" --limit 1
```

Run monitoring without `--dry-run` only for eligible, deliberately opted-in providers. It can use external quota. Use the [database operations sequence](postgresql_import.md#review-and-import) for batch preview, reviewed reconciliation, protected import, SQL verification and idempotent replay.

### Recover a collection

Use the reservation emitted by the interrupted operation. Provide the original run ID only if the reservation needs it. These commands contact the provider and can read the existing dataset. Inspect evidence before continuing.

```zsh
uv run --locked food-discovery usage --provider apify --cached
uv run --locked food-discovery debug-apify --run-id "$run_id"
uv run --locked food-discovery collect --source tiktok --resume "$reservation" --run-id "$run_id"
```

## Troubleshooting

| Symptom | Diagnostic | Resolution |
|---|---|---|
| Provider disabled or credential missing | `food-discovery social-config`, `extraction-config` or provider settings | Enable only the intended provider and set its credential in the shell or ignored environment. |
| Database connection or port error | `pg_isready` with the selected host/socket and port; `psql -X "$DATABASE_URL" -c 'SELECT current_database()'` | Check DSN and server. Set the local libpq library path if psycopg reports no wrapper. |
| Missing migration | Run `sql/phase13k_preflight.sql` on the intended target | Review installed objects and migrate a verified restore in order. |
| Stale mappings, batch or enrichment | `quality` and `import-db --dry-run` | Rebuild mapping, resolution, offline enrichment and batch. Changed extraction inputs can require a targeted extraction first. |
| Apify exhausted budget or unexpected pricing event | `usage --provider apify --cached`, then `debug-apify --actor …` when authorized | Keep dispatch blocked until account usage, pricing and outstanding charges are reconciled. |
| Apify empty result or access restriction | Inspect existing run status and selector. Check actor limit and platform access rules. | An empty result can be valid. Review bounds and permitted inputs before a new run. |
| Missing optional collector or Chromium | `social-config`, then the configured optional provider dry run | Install the relevant extra and Chromium for TikTokApi. |
| Expired native URL or missing transcript | `transcribe --source tiktok --method native --dry-run` and saved failure journal | Refresh metadata only via an authorized collection, use authorized local media, or proceed with caption-only extraction. |
| Codex invocation or schema errors | `extraction-config`, then `extract --dry-run` and saved failure records | Check authentication, CLI/model compatibility and input coverage. Retry failed IDs after diagnosis. |
| Invalid scale or partial extraction | Review failure and warning journals and original source evidence | Retain unknown scales and avoid writing unsupported values. Previously valid rows are retained. |
| Unresolved seller, provider ambiguity or database identity conflict | `quality`, saved resolution and provider evidence, import preview | Review evidence and accept unresolved status when identity remains unclear. |
| Decision required, stale approval or preservation block | Read-only `reconcile-food --dry-run` on the migrated restore | Review current fingerprints and scoped decisions. Preserve prior evidence and re-run the verified import. |
| Duplicate content or review | Collection merge counts and `review-duplicates --json` | Exact IDs and aliases deduplicate ingestion. Confirm separate review groups manually. |
| Interrupted collection | Cached usage, reservation and original run ID | Recover with `collect --resume` instead of dispatching again. |

### Security and operational boundaries

The repository uses ignored configuration, diagnostic redaction, source/selector validation, HTTP and billing gates, evidence-backed AI validation, temporary audio cleanup, atomic file replacement and transactional preservation. Operate with appropriately scoped credentials and access only permitted public content. Avoid sharing raw payloads, signed links or real datasets in bug reports. The app's local checks do not establish compliance with provider requirements or independently verify extracted claims. Review retention and attribution policies before persisting or sharing data.
