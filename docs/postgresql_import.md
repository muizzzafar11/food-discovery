# Local PostgreSQL import

[Back to the README](../README.md)

The importer reads existing pipeline JSON into PostgreSQL. The Phase 12 fixture contains one synthetic local-food-blog article, three seller mentions, two resolved sellers, one unresolved mention, four food observations, one event and two synthetic Google lookup outcomes. The repository's existing YouTube API metadata and the dataset extracted from it require a permitted-use and retention decision before persistent import or serving. Assess fields, intended uses, retention or refresh periods, and deletion requirements before making a manifest for that dataset. [YouTube API Services Developer Policies](https://developers.google.com/youtube/terms/developer-policies).

## Import the current application artifacts

From the repository root, build the manifest and inspect its input counts. These commands use existing artifacts without rerunning the collection, extraction, mapping, resolution or enrichment pipelines.

```sh
uv run --locked food-discovery build-batch
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
```

The generated `data/batches/current.json` is a local, ignored file with relative paths. It links the current `data/mapped/<platform>.json` files to their matching `data/processed/<platform>.json` files and the combined `data/resolved/sellers.json`. It also includes the combined `data/enriched/sellers.json` when available. The builder checks that the included resolution covers the mapped mentions and that enrichment, if present, carries the same resolution snapshot. Repair missing or inconsistent inputs before rebuilding. A failed build preserves the previous manifest. Rebuild and preview again whenever the pipeline files change.

The preview and batch builder run without a database connection or PostgreSQL client library. If the preview reports stale mapping, follow the [offline rebuild sequence](phase13k.md#offline-rebuild). Its counts describe input content, creators, seller groups and mentions, food observations, events and eligible Google lookup outcomes. The provider counts use the explicit Google decision rather than the combined enrichment projection. Actual inserts, updates, identity conflicts, foreign-key checks and active provider links depend on the database and are determined during import.

After confirming that the configured `DATABASE_URL` points to the intended already-migrated database and the included data is eligible for PostgreSQL storage, run:

```sh
uv run --locked food-discovery import-db --input data/batches/current.json --preserve-existing
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f sql/verify_pipeline_import.sql
```

Use `--preserve-existing` for the application workflow. It rolls back the transaction if an existing evidence row or active provider link would need to be removed. Repeated imports of the same snapshot leave stored rows and seller IDs unchanged. Import counts include shared inventory rows, so they are larger than the number of videos or sellers. The command does not apply migrations.

The [read-only SQL script](../sql/verify_pipeline_import.sql) reports content and creators by platform, seller and mention counts, sellers spanning platforms, Instagram records, unresolved mentions, food associations, lookup outcomes, active provider links and exact fixture markers. A previous fixture import can coexist with application records. The known fixture uses `local_food_blog` and `synthetic-ottawa-menu`, with two synthetic Google IDs. Shared inventory rows are not evidence of a fixture import.

## Run the synthetic fixture on macOS

From the repository root, use Homebrew PostgreSQL and uv. The Homebrew bin directory also gives psycopg access to `pg_config`, which locates the PostgreSQL client library. The cluster below uses a private temporary directory and a Unix socket. [Homebrew PostgreSQL 17](https://formulae.brew.sh/formula/postgresql@17) · [psycopg installation](https://www.psycopg.org/psycopg3/docs/basic/install.html).

```sh
brew install postgresql@17
export PATH="$(brew --prefix postgresql@17)/bin:$PATH"
uv sync --locked

pg_dir="$(mktemp -d /tmp/food-phase12.XXXXXX)"
initdb -D "$pg_dir/pgdata" -A trust --no-locale -E UTF8
pg_ctl -D "$pg_dir/pgdata" -l "$pg_dir/postgres.log" \
  -o "-k $pg_dir -c listen_addresses='' -p 55432" -w start
createdb -h "$pg_dir" -p 55432 food_phase12_demo
createdb -h "$pg_dir" -p 55432 food_phase12_test

export DATABASE_URL="host=$pg_dir port=55432 dbname=food_phase12_demo"
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f migrations/001_food_discovery.sql
uv run --locked food-discovery import-db --input tests/fixtures/database/batch.json
uv run --locked food-discovery import-db --input tests/fixtures/database/batch.json
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f sql/ottawa_shawarma.sql

export TEST_DATABASE_URL="host=$pg_dir port=55432 dbname=food_phase12_test"
uv run --locked python -m unittest discover -s tests -v
```

Apply each versioned migration once on a fresh database. The integration tests create isolated schemas and apply the migration through the driver. With `TEST_DATABASE_URL` unset, PostgreSQL integration tests are skipped. The expected fixture results are two Ottawa rows at `https://example.test/ottawa-menu`. Chicken shawarma has the `10 Example Street` branch, and Beef shawarma has a resolved seller and an empty branch. The second import changes zero records.

Stop the temporary server when finished.

```sh
pg_ctl -D "$pg_dir/pgdata" -w stop
unset DATABASE_URL TEST_DATABASE_URL
```

## Batch inputs

`import-db --input` requires a manifest path. References inside that JSON are relative to the manifest directory. The manifest selects the sources and stages eligible for this batch. The importer reads inventories from the existing inventory loader.

| Manifest field or artifact | Database role |
| --- | --- |
| `processed` array | Files in the `data/processed/<platform>.json` format supply the platform, external source ID, URL, optional author ID and display name, title, content type, and publication date or instant. Raw collection JSON is upstream of this metadata. |
| `mapped` array | Files in the `data/mapped/<platform>.json` format define which sources to import and their current mentions, dish observations, events, and optional inventory mappings. The mapped artifact already contains the relevant `data/extracted/<platform>.json` evidence. A separate extraction file is unnecessary. |
| Optional `resolved` | A file in the `data/resolved/sellers.json` format supplies the resolver UUID5 groups, their embedded mapped seller snapshots, and explicit unresolved mentions. |
| Optional `enriched` | A file in the `data/enriched/sellers.json` format supplies eligible Google outcomes by resolver UUID. Its embedded resolution can supply the `resolved` input when that field is omitted. |
| Inventory files | The source, location, seller, and food inventories populate platform, geography, seller type, food category, and food item references. Previously imported IDs survive their removal from the inventory file. |

Each mapped source needs matching processed metadata by platform and source ID. The legacy importer reconciles current evidence for included sources. Use `--preserve-existing` to abort the batch if an obsolete row or provider link would be removed. Omitted sources keep their last imported evidence. A batch commits in one transaction under a PostgreSQL advisory lock. Imported and unchanged counts cover database records processed by the batch. The unresolved and conflict counts refer to mentions in the batch, and the active-link count covers the database.

The extraction format reports prices, currencies, ratings and rating scales at seller-mention level. Those values stay on the mention and are available to attached dishes through a join. The importer keeps an unnamed mention and its unknown currency, and an unassigned dish keeps its direct source link. Dates without a time are stored as dates. Imprecise event dates remain available in their reported text.

Seller and branch UUIDs are assigned by the application database. Resolver decisions come from the embedded mention evidence. Reordered positions can be checked against that evidence. When a resolver UUID changes, an exact resolver-normalized address or a unique same-source mention with unchanged dish evidence can carry the existing seller UUID forward. Conflicting assignments remain unresolved and are counted. A city-only mention links to a seller when supported, with a null branch. An address must parse as a numbered street to create a branch in this phase. Other address text remains available as reported evidence.

When an edited extraction changes the reported evidence, use a current resolution artifact. For a batch without fresh resolution, omit both resolution-bearing inputs. The importer can then carry forward supported links using the previous evidence in the database.

The provider allowlist stores Google Place IDs and the application's timestamped outcome, confidence and candidate IDs. The importer prefers the explicit Google provider result and accepts the namespaced legacy Google-only format. Lookup history can include probable and ambiguous results. An active Google link requires a high-confidence matched outcome for a single branch with current source address evidence. Historical matched results with unknown confidence remain lookup evidence. Google raw responses and place attributes, Foursquare IDs and other provider payloads are excluded. The importer connects only to the configured PostgreSQL database. The content table stores source permalinks and optional author identifiers. Temporary media URLs and raw provider payloads are excluded. Platform profiles live in `content_authors`. Migration 002 adds confirmed creator identities and classifications. Instagram collection provider details stay in the source artifacts. [Google Places data storage policies](https://developers.google.com/maps/documentation/places/web-service/policies#data_storage_caching_and_scraping).

## Verified creator identities

Batch manifests can include a `verified_creators` array copied from the manual inventory. The importer links those profiles to the existing `content_authors` rows after migration 002. Older manifests continue to work without creator migration or generated creator files. A verified-creator import with migration 002 missing fails before applying any batch changes. Under `--preserve-existing`, sparse source metadata keeps an existing author association, and a different reported author ID raises a conflict. See [creator migration and verification](creator_discovery.md#postgresql) for exact commands and SQL checks.

For the existing local PostgreSQL 17 instance on port 55433, check the target and table status before applying the migration once. Both creator table names should be absent before applying it. The migration has its own transaction, so use `ON_ERROR_STOP` without `--single-transaction`. Use the intended PostgreSQL role for each command.

```sh
psql -X -v ON_ERROR_STOP=1 -p 55433 -d food_discovery -c "SELECT current_database(), current_setting('port'), to_regclass('content_authors'), to_regclass('creators'), to_regclass('creator_profiles');"
psql -X -v ON_ERROR_STOP=1 -p 55433 -d food_discovery -f migrations/002_creator_identity.sql
psql -X -v ON_ERROR_STOP=1 -p 55433 -d food_discovery -f sql/verify_creators.sql
```

## Phase 13K structured evidence

Migration 003 adds a durable observation ID to each existing food row. Migration
004 adds a retained-history projection, contextual price metadata, and source-level
tagged-account evidence. Start with [the Phase 13K checklist and offline sequence](phase13k.md).
Use the additive migrations in order. The application queries in
`sql/phase13k_search.sql` use `active_food_observations`. Audits can read all rows
from `food_observations`.

### PostgreSQL client on macOS

Live import and the reconciliation preview require psycopg and libpq. If
psycopg cannot find an existing Homebrew libpq installation, set its library
path in the current shell before running those commands.

```zsh
export DYLD_FALLBACK_LIBRARY_PATH="$(brew --prefix libpq)/lib${DYLD_FALLBACK_LIBRARY_PATH:+:$DYLD_FALLBACK_LIBRARY_PATH}"
```

### Preflight and backup

Select the actual database and verify its name, role, search path, migration
objects and counts. Store the pre-migration backup on durable storage. The
example assumes a database-level connection string with the intended schema
configured through PostgreSQL search path. For databases with unrelated schemas
or external roles and extensions, coordinate the restore target and prerequisites
with the database administrator.

```zsh
export PATH="$(brew --prefix postgresql@17)/bin:$PATH"
psql -X -v ON_ERROR_STOP=1 "${DATABASE_URL:?Select target database}" -f sql/phase13k_preflight.sql
backup_dir="$HOME/Documents/food-discovery-backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p -m 700 "$backup_dir"
pg_dump --format=custom --file="$backup_dir/pre-phase13k.dump" "$DATABASE_URL"
pg_restore --list "$backup_dir/pre-phase13k.dump" > "$backup_dir/contents.txt"
shasum -a 256 "$backup_dir/pre-phase13k.dump" > "$backup_dir/pre-phase13k.sha256"
```

### Verify the restore

Create a separate empty database using the same PostgreSQL major version.
Point `RESTORE_DATABASE_URL` at that database. Inspect both preflight outputs
and compare representative source IDs, seller UUIDs, provider lookup timestamps
and creator associations. A directory listing of the dump alone does not
exercise restoration.

```zsh
psql -X -v ON_ERROR_STOP=1 "${RESTORE_DATABASE_URL:?Select a separate empty restore database}" -c 'SELECT current_database(), current_schema();'
shasum -a 256 -c "$backup_dir/pre-phase13k.sha256"
pg_restore --exit-on-error --dbname="$RESTORE_DATABASE_URL" "$backup_dir/pre-phase13k.dump"
psql -X -v ON_ERROR_STOP=1 "$RESTORE_DATABASE_URL" -f sql/phase13k_preflight.sql
```

### Migrate the restored database

For a restored 001/002 database, apply 003 and 004. For a database already
on 003, apply only 004. For an empty database, apply 001 and 002 first.
Repeat the migration on the populated target only after the separate restore,
review and verification have succeeded and the backup is usable.

```zsh
psql -X -v ON_ERROR_STOP=1 "$RESTORE_DATABASE_URL" -f migrations/003_food_evidence.sql
psql -X -v ON_ERROR_STOP=1 "$RESTORE_DATABASE_URL" -f migrations/004_food_history.sql
psql -X -v ON_ERROR_STOP=1 "$RESTORE_DATABASE_URL" -f sql/verify_phase13k.sql
```

### Review and import

Run both previews. The first reads only batch files. The second opens a
read-only repeatable-read transaction on the selected database and emits
existing IDs, evidence counts and source-local proposals.

```zsh
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
DATABASE_URL="$RESTORE_DATABASE_URL" uv run --locked food-discovery reconcile-food --input data/batches/current.json --dry-run
DATABASE_URL="$RESTORE_DATABASE_URL" uv run --locked food-discovery reconcile-food --input data/batches/current.json --dry-run --json > "$backup_dir/reconciliation-preview.json"
```

Copy the reviewed `platform`, `source_id`, `observation_id`,
`existing_fingerprint`, and `source_fingerprint` fields into each decision.
Copy the selected candidate fingerprint values into `proposed_fingerprints`.
Include the operation and a specific reason. The decisions file is an array.
This example uses placeholder fingerprints.

```json
[
  {
    "platform": "tiktok",
    "source_id": "source-from-preview",
    "observation_id": 42,
    "existing_fingerprint": "old-fingerprint-from-preview",
    "source_fingerprint": "source-fingerprint-from-preview",
    "operation": "split",
    "proposed_fingerprints": ["first-fingerprint-from-preview", "second-fingerprint-from-preview"],
    "reason": "Reviewed the tasting and identified two separately described dishes."
  }
]
```

| Operation | Proposed fingerprints | Result |
|---|---:|---|
| `preserve` | 0 | Keep the old observation active, suppressing its equivalent replacement when present |
| `equivalent` | 1 | Reuse the old ID if seller scope and existing evidence remain compatible |
| `refine` | 1 | Retire the old observation and record lineage to the new one |
| `split` | 2 or more | Retire the old observation and record lineage to each replacement |
| `merge` | 1 per old observation | Two or more decisions retire the old observations into a shared projection |
| `retire` | 0 | Retain evidence in history and remove the observation from the active view |
| `reject` | 1 or more | Keep the old observation and suppress the selected proposals for this reviewed input |

Re-run preview after any observation or proposal changes. Unused, stale,
missing and contradictory decisions fail the import. Retired observations and
dependent evidence retain their original IDs and timestamps. A split or
refinement imports the replacement's own evidence. Older seller mention
records stay available even when the new artifact reports different facts.
Price currency inference requires an addressed Canadian branch and records a
separate basis. Strict searches use reported currency. Search examples keep
automatic-transcript interpretations and historical promotions visible in
evidence.

```zsh
DATABASE_URL="$RESTORE_DATABASE_URL" uv run --locked food-discovery import-db --input data/batches/current.json --preserve-existing --reconcile-food "$backup_dir/reconciliation-decisions.json"
psql -X -v ON_ERROR_STOP=1 "$RESTORE_DATABASE_URL" -f sql/verify_phase13k.sql -f sql/phase13k_search.sql
DATABASE_URL="$RESTORE_DATABASE_URL" uv run --locked food-discovery import-db --input data/batches/current.json --preserve-existing
```

A failed import or migration rolls back as a transaction. To roll back a
committed change, restore the pre-migration dump into another database, verify
its records, then switch the configured target. Retain the upgraded database
if it contains evidence recorded after the backup.
