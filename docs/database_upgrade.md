# PostgreSQL upgrade and recovery

Run this procedure only during an authorized deployment window. Rehearse on a new disposable database first. Pause application imports and artifact generation for deployment and keep them paused until the audit and repeat import pass. The backup and baseline verification assume the source stays stable.

```mermaid
flowchart TD
  T[Verify target and migration state] --> B[Back up and restore into a new database]
  B --> V[Compare baseline records and identifiers]
  V --> M[Apply only missing migrations in order]
  M --> P[Validate batch and preview reconciliation]
  P --> D[Verify reviewed decisions]
  D --> I[Import with preservation enabled]
  I --> A[Audit and repeat import]
```

## Target guard and baseline

Run from the integrated application checkout. Use the PostgreSQL 17 tools. The verification checks the connected server and database, including for test writes.

```zsh
export PATH="$(brew --prefix postgresql@17)/bin:$PATH"
unset PGDATABASE PGHOST PGPORT PGUSER PGOPTIONS PGSERVICE DATABASE_URL
pg_target=(-h /tmp -p 55433 -U "$(id -un)")
pg_identity="SELECT concat_ws('|',current_database(),current_user,current_setting('port'),current_setting('server_version_num')::int/10000,current_setting('data_directory'))"
verify_target() {
  local expected="$1"
  local actual
  actual="$(psql -X -w -v ON_ERROR_STOP=1 "${pg_target[@]}" -d "$expected" -Atc "$pg_identity")" &&
    [[ "$actual" == "$expected|$(id -un)|55433|17|/opt/homebrew/var/postgresql@17" ]]
}
verify_rehearsal() {
  [[ "$1" == food_discovery_phase14b_restore_* ]] && verify_target "$1"
}
source_db=food_discovery
verify_target "$source_db" &&
  PGOPTIONS='-c default_transaction_read_only=on' psql -X -w -v ON_ERROR_STOP=1 \
    "${pg_target[@]}" -d "$source_db" -f sql/phase13k_preflight.sql
```

Use audit status alongside preflight to check catalog capabilities and every table's baseline. Migration 001 creates the core, 002 adds creators, 003 adds the structured food schema, 004 adds retained food history, and 005 adds mention membership. If the catalog is partially inconsistent, stop and investigate. The rehearsed original state was 001/002.

## Backup and restore

```mermaid
flowchart LR
  A[Verified original database] --> B[Timestamped custom archive]
  B --> C[Checksum and inventory]
  C --> D[New empty verified database]
  D --> E[Restore and compare baseline]
  E --> F[Rehearse or verify recovered data]
  F --> G[Explicitly select a recovered target if required]
```

Use a restrictive umask and a new directory. The baseline function returns deterministic row counts and row-content digests per table. Keep its results with the archive. Archive checksums establish file integrity. The restore and table comparisons exercise recovery.

```zsh
baseline() {
  verify_target "$1" || return 1
  PGOPTIONS='-c default_transaction_read_only=on' psql -X -w -At -v ON_ERROR_STOP=1 \
    "${pg_target[@]}" -d "$1" <<'SQL'
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT format('SELECT %L, count(*), md5(string_agg(md5(to_jsonb(t)::text), '''' ORDER BY md5(to_jsonb(t)::text))) FROM %I.%I t',
              tablename,schemaname,tablename)
FROM pg_tables WHERE schemaname='public' ORDER BY tablename \gexec
COMMIT;
SQL
}

(
  set -e
  umask 077
  verify_target "$source_db"
  backup_dir="$(mktemp -d "$HOME/food-discovery-backups/phase14b_$(date +%Y%m%d_%H%M%S).XXXXXX")"
  printf '%s\n' "$backup_dir"
  psql -X -w -At -v ON_ERROR_STOP=1 "${pg_target[@]}" -d "$source_db" \
    -c "SELECT current_database(), version(), clock_timestamp()" > "$backup_dir/identity.txt"
  baseline "$source_db" > "$backup_dir/source-baseline.txt"
  PGOPTIONS='-c default_transaction_read_only=on' pg_dump -w "${pg_target[@]}" \
    -d "$source_db" -Fc -f "$backup_dir/food_discovery.dump"
  cd "$backup_dir"
  wc -c food_discovery.dump > size.txt
  pg_restore -l food_discovery.dump > contents.txt
  shasum -a 256 food_discovery.dump > sha256.txt
  shasum -a 256 -c sha256.txt
  restore_db="food_discovery_phase14b_restore_$(date +%Y%m%d_%H%M%S)"
  verify_target postgres
  createdb -w "${pg_target[@]}" "$restore_db"
  verify_rehearsal "$restore_db"
  pg_restore -w "${pg_target[@]}" --single-transaction --exit-on-error \
    -d "$restore_db" food_discovery.dump
  baseline "$restore_db" > restore-baseline.txt
  cmp source-baseline.txt restore-baseline.txt
  printf '%s\n' "$restore_db" > restore-target.txt
)
```

For large future databases replace the aggregate digest with a streaming snapshot comparison to bound memory use. If a restore fails, inspect the error and use a new name for the retry. If a comparison fails, inspect the differences and check for concurrent writes. Keep previous archives and databases intact.

## Validate artifacts and rehearse

Select `backup_dir` from the successful restore and set `batch` to the absolute path of a private copy of `data/batches/current.json` with the pinned relative paths intact. Copy the manifest and all of its checksum inputs while upstream generation is paused. Use checkout inventory matching the pins. Validate from the intended checkout using `uv run --locked food-discovery import-db --input "$batch" --dry-run`. The dry run validates artifact freshness and consistency. It never connects to PostgreSQL.

Set `restore_db="$(cat "$backup_dir/restore-target.txt")"`. The command below is for the rehearsed 001/002 baseline. On a different verified baseline, apply just the missing migrations in order. There is no enclosing transaction for the three migration files.

```zsh
verify_rehearsal "$restore_db" &&
  psql -X -w -v ON_ERROR_STOP=1 "${pg_target[@]}" -d "$restore_db" \
    -f migrations/003_food_evidence.sql -f migrations/004_food_history.sql \
    -f migrations/005_seller_mention_current.sql
```

Define the following function in the same shell. Point `decisions` at the reviewed JSON file only after comparing it with a preview from the target. Exact replay requires source, old evidence and proposal pins to match. IDs or regenerated UUIDs can differ across restores. Any ambiguous mismatch requires new review.

```zsh
preview_target() (
  set -e
  umask 077
  verify_target "$1"
  DATABASE_URL="host=/tmp port=55433 user=$(id -un) dbname=$1" \
    uv run --locked food-discovery reconcile-food --input "${batch:?}" --dry-run --json > "$2"
)
preview_target "$restore_db" "$backup_dir/rehearsal-preview.json"
```

After review, run the preservation import, read-only verification and the repeat import. The preservation import validates pins again within its write transaction. Check all outputs before proceeding to the original.

```zsh
import_and_verify() (
  set -e
  umask 077
  verify_target "$1"
  export DATABASE_URL="host=/tmp port=55433 user=$(id -un) dbname=$1"
  uv run --locked food-discovery import-db --input "${batch:?}" --preserve-existing \
    --reconcile-food "${decisions:?}" > "$2-first-import.txt"
  uv run --locked python -m food_discovery.database.audit --host /tmp --port 55433 \
    --user "$(id -un)" --database "$1" --data-directory /opt/homebrew/var/postgresql@17 \
    --batch "$batch" --json > "$2-audit.json"
  PGOPTIONS='-c default_transaction_read_only=on' psql -X -w -v ON_ERROR_STOP=1 \
    "${pg_target[@]}" -d "$1" -f sql/verify_pipeline_import.sql -f sql/verify_creators.sql \
    -f sql/verify_phase13.sql -f sql/verify_phase13k.sql -f sql/verify_phase14b.sql \
    -f sql/phase13k_search.sql > "$2-verification.txt"
  uv run --locked food-discovery import-db --input "$batch" --preserve-existing > "$2-repeat.txt"
  uv run --locked python -m food_discovery.database.audit --host /tmp --port 55433 \
    --user "$(id -un)" --database "$1" --data-directory /opt/homebrew/var/postgresql@17 \
    --batch "$batch" --json > "$2-repeat-audit.json"
  cmp "$2-audit.json" "$2-repeat-audit.json"
  cat "$2-first-import.txt" "$2-repeat.txt"
)
verify_rehearsal "$restore_db" && import_and_verify "$restore_db" "$backup_dir/rehearsal"
```

Success requires the expected baseline identities and provider/evidence records to survive, lineage to agree with every decision, no high or critical structural findings, and zero writes, retirements, removals and identity conflicts on the repeat. Compare batch-specific counts with the rehearsal. Evaluate historical records and semantic warnings on their own evidence.

## Explicit production deployment

After deployment authorization, re-run the backup and restore verification against the original under the write pause. Confirm the current preflight still matches the rehearsed 001/002 state before using this exact sequence. Keep the same batch and environment throughout. Paste the migration step and review step separately.

```zsh
deploy_migrations() {
  [[ "$1" == food_discovery && "$2" == APPLY_TO_ORIGINAL ]] &&
    verify_target "$1" &&
    psql -X -w -v ON_ERROR_STOP=1 "${pg_target[@]}" -d "$1" \
      -f migrations/003_food_evidence.sql -f migrations/004_food_history.sql \
      -f migrations/005_seller_mention_current.sql
}
deploy_migrations food_discovery APPLY_TO_ORIGINAL &&
  preview_target food_discovery "$backup_dir/original-preview.json"
```

Compare the original preview with the verified decisions and select the matching file. If any ambiguity remains, leave the import pending.

```zsh
verify_target food_discovery && import_and_verify food_discovery "$backup_dir/original"
```

If a later migration fails, earlier committed migration files can remain installed. The importer either commits its whole batch or rolls it back on error. Inspect catalog state and diagnostic output before retrying. If the import has committed and verification fails, keep writes paused and evaluate recovery. Dropping migration 005 would discard membership and should only be considered before membership is in use, after removing the dependent view.

To recover, verify the archive's checksum and restore it into another new database with the same guard and baseline procedure. Compare the recovered identifiers, row contents, schema and provider history against the backup snapshot. Only after verification, independently authorize switching the application's connection to the recovery database. Keep the upgraded database available for inspection or recovery of post-backup changes.
