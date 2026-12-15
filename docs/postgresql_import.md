# Local PostgreSQL import

The importer reads existing pipeline JSON into PostgreSQL. The Phase 12 fixture contains one synthetic local-food-blog article, three seller mentions, two resolved sellers, one unresolved mention, four food observations, one event and two synthetic Google lookup outcomes. The repository's existing YouTube API metadata and the dataset extracted from it require a permitted-use and retention decision before persistent import or serving. Assess fields, intended uses, retention or refresh periods, and deletion requirements before making a manifest for that dataset. [YouTube API Services Developer Policies](https://developers.google.com/youtube/terms/developer-policies).

## Import the current application artifacts

From the repository root, build the manifest and inspect its input counts. These commands use existing artifacts without rerunning the collection, extraction, mapping, resolution or enrichment pipelines.

```sh
uv run --locked food-discovery build-batch
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
```

The generated `data/batches/current.json` is a local, ignored file with relative paths. It links the current `data/mapped/<platform>.json` files to their matching `data/processed/<platform>.json` files and the combined `data/resolved/sellers.json`. It also includes the combined `data/enriched/sellers.json` when available. The builder checks that the included resolution covers the mapped mentions and that enrichment, if present, carries the same resolution snapshot. Repair missing or inconsistent inputs before rebuilding. A failed build preserves the previous manifest. Rebuild and preview again whenever the pipeline files change.

The preview runs without a database connection. Its counts describe input content, creators, seller groups and mentions, food observations, events and eligible Google lookup outcomes. The provider counts use the explicit Google decision rather than the combined enrichment projection. Actual inserts, updates, identity conflicts, foreign-key checks and active provider links depend on the database and are determined during import.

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

The provider allowlist stores Google Place IDs and the application's timestamped outcome, confidence and candidate IDs. The importer prefers the explicit Google provider result and accepts the namespaced legacy Google-only format. Lookup history can include probable and ambiguous results. An active Google link requires a high-confidence matched outcome for a single branch with current source address evidence. Historical matched results with unknown confidence remain lookup evidence. Google raw responses and place attributes, Foursquare IDs and other provider payloads are excluded. The importer connects only to the configured PostgreSQL database. The content table stores source permalinks and optional author identifiers. Temporary media URLs and raw provider payloads are excluded. The schema represents creators through `content_authors` and has no separate influencer classification or field for the Instagram collection provider. [Google Places data storage policies](https://developers.google.com/maps/documentation/places/web-service/policies#data_storage_caching_and_scraping).
