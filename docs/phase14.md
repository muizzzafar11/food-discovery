# Phase 14 integration and data quality

[README](../README.md) · [Database audit](database_integrity.md) · [Upgrade and recovery](database_upgrade.md) · [Local extraction](local_ai_benchmark.md)

Phase 14 integrates optional local extraction, current seller mention tracking, historical evidence retention and offline quality review. The original database upgrade applied migrations 003 through 005 after verifying a fresh custom archive, comparing a full restore, and rehearsing both preservation imports. The final import changed one food mapping, and its repeat wrote zero records. The database audit found no critical or high-severity structural findings.

```mermaid
flowchart LR
    A[Saved extraction and source evidence] --> M[Offline inventory mapping]
    M --> R[Seller resolution and cached enrichment]
    R --> B[Pinned batch and reconciliation preview]
    B --> D[Preservation import]
    D --> C[Current mentions and active dishes]
    D --> H[Retained mentions and food lineage]
    A --> Q[Data quality and review queue]
    D --> I[Read-only database audit]
```

## Verify

```zsh
uv run --locked food-discovery status
uv run --locked food-discovery validate
uv run --locked food-discovery db-status
uv run --locked food-discovery db-audit --batch data/batches/current.json
uv run --locked food-discovery db-audit --check mentions --json
uv run --locked food-discovery data-quality --database-aware
uv run --locked food-discovery data-quality --source tiktok --review --json
uv run --locked food-discovery review-duplicates --json
uv run --locked food-discovery usage --provider apify --cached
```

The normal CLI audit reads `DATABASE_URL`. For an explicit target, supply `--host`, `--port`, `--user`, `--database` and `--data-directory` together. The standalone audit still requires explicit target values. A platform filter limits the artifact analysis. Database-aware output includes whole-database integrity statistics.

After verifying the target with the runbook, run the read-only SQL checks with PostgreSQL 17.

```zsh
PGOPTIONS='-c default_transaction_read_only=on' psql -X -w -v ON_ERROR_STOP=1 "${DATABASE_URL:?Set DATABASE_URL}" \
  -f sql/verify_pipeline_import.sql -f sql/verify_creators.sql \
  -f sql/verify_phase13.sql -f sql/verify_phase13k.sql -f sql/verify_phase14b.sql \
  -f sql/phase13k_search.sql
```

## Count definitions

The Phase 14A benchmark counted eight seller-level prices and 31 dish prices. The current batch and structured price table count the 31 dish prices. The 33 benchmark claims include two seller-level claims and 31 structured dish claims. Direct dish evidence accounts for 138 references. Another 121 references belong to dish ratings, prices and claims, for 259 dish references. Two seller claim excerpts bring the broad extraction total to 261. Each reference is counted under its observation, even when the same source phrase supports several observations.

The 112 incoming dishes include 23 unassigned observations. Of the incoming set, 86 have an item or category, 81 have an item, and five have a category alone. Coverage uses all 112 as its denominator. The database has 113 active observations, including one retained active observation, and 18 historical observations linked through reconciliation. It has 69 current and 19 retained seller mentions.

## Evidence and decisions

- Geography compatibility uses inventory ancestry. Ottawa and its explicitly linked areas may support a match where the normalized full address corroborates it. Conflicting addresses keep branches separate. Candidate reports preserve persistent seller UUIDs.
- A stored extraction with no account-mention digest cannot establish identical historical account input when current structured mentions exist. The quality report shows both hashes when available. Historical provenance stays intact.
- Dish normalization preserves original names, exact or alias mappings, category-only mappings, and unresolved cases. The current improvement maps northern-style sweet and sour pork to an existing item and adds a French alias. Generic and uncertain transcript terms remain available for review.
- Creator candidate ranking prioritizes explicit public self-links and shared handles. Platform identities stay separate pending manual verification. Duplicate review reports include shared dishes, publication dates, and an evidence fingerprint. Explicit verified groups use a common review identity.
- A review item includes evidence and a fingerprint for comparison after artifacts change. Use existing creator and review inventories for approved identities and groups. Food changes go through the reconciliation preview and checked decision file. The importer protects existing references and rejects stale food decisions and conflicting verified review membership.

## Read readiness

Use `current_seller_mentions` for current membership and `active_food_observations` for active dishes. Count distinct verified review groups and use the platform source as the fallback for individual videos. Aggregate observations before joining multiple evidence references. Keep seller and dish ratings separate. Explicit compatible scales support normalization, while a missing scale remains unknown. The quality report counts evidence-backed creator dish ratings with validated scales as eligible.

Preserve price basis, source date and reported currency. A resolved Canadian branch can support contextual CAD inference. Bundle amounts belong to their bundles. Estimated, interpreted and explicit amounts retain separate meanings. Dietary claims retain their reported scope and attribution. A no-pork statement, a halal ingredient, a vegetarian option and a reported certification each provide only the stated evidence.

Phase 15 can use these read paths with documented review limitations. Five current unresolved mentions, unconfirmed creator and duplicate-review candidates, and 26 unmapped dish observations remain. Further local AI benchmarking is deferred.
