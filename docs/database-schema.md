# PostgreSQL schema and evidence queries

[Back to the README](../README.md)

The application targets PostgreSQL 17 in tests and operational examples. [001](../migrations/001_food_discovery.sql) creates core inventory, source, seller and provider tables. [002](../migrations/002_creator_identity.sql) adds verified creators. [003](../migrations/003_food_evidence.sql) adds stable observation IDs, claim tables and duplicate groups. [004](../migrations/004_food_history.sql) adds retirement, source account evidence and contextual pricing. Apply migrations in order. The [runbook](postgresql_import.md) covers client setup, `DATABASE_URL`, verified restores and upgrades.

## Source, authors and identity

```mermaid
erDiagram
    SOURCE_PLATFORMS ||--o{ CONTENT_AUTHORS : identifies
    SOURCE_PLATFORMS ||--o{ SOURCE_CONTENT : identifies
    CONTENT_AUTHORS o|--o{ SOURCE_CONTENT : authors
    CONTENT_AUTHORS ||--o| CREATOR_PROFILES : verifies
    CREATORS ||--o{ CREATOR_PROFILES : groups
    SOURCE_CONTENT ||--o| REVIEW_GROUP_MEMBERS : participates
    SOURCE_CONTENT ||--o{ SOURCE_ACCOUNT_MENTIONS : tags
    SOURCE_CONTENT ||--o{ CONTENT_EVENTS : reports
    GEOGRAPHIES o|--o{ CONTENT_EVENTS : locates
    SOURCE_PLATFORMS {
        text id PK
        boolean enabled
    }
    CONTENT_AUTHORS {
        text platform_id PK,FK
        text external_id PK
        text name
    }
    SOURCE_CONTENT {
        bigint id PK
        text platform_id FK
        text external_id
        text author_external_id FK
    }
    CREATORS {
        text id PK
        text display_name
        text classification
    }
    CREATOR_PROFILES {
        text platform_id PK,FK
        text external_id PK,FK
        text creator_id FK
    }
    REVIEW_GROUP_MEMBERS {
        bigint source_content_id PK,FK
        text group_id
        text evidence
    }
    SOURCE_ACCOUNT_MENTIONS {
        bigint source_content_id PK,FK
        text evidence_hash PK
        jsonb evidence
    }
    CONTENT_EVENTS {
        bigint source_content_id PK,FK
        integer position PK
        text geography_id FK
    }
```

## Sellers, locations and provider evidence

```mermaid
erDiagram
    SOURCE_CONTENT ||--o{ SELLER_MENTIONS : reports
    SELLERS o|--o{ SELLER_MENTIONS : resolves
    SELLERS ||--o{ SELLER_LOCATIONS : operates
    SELLER_LOCATIONS o|--o{ SELLER_MENTIONS : anchors
    GEOGRAPHIES ||--o{ SELLER_LOCATIONS : locates
    GEOGRAPHIES o|--o{ GEOGRAPHIES : contains
    GEOGRAPHIES o|--o{ SELLER_MENTIONS : locates
    SELLER_TYPES o|--o{ SELLER_TYPES : specializes
    SELLER_TYPES o|--o{ SELLER_MENTIONS : classifies
    SELLERS o|--o{ RESOLVER_SELLER_LINKS : resolves
    RESOLVER_SELLER_LINKS ||--o{ PROVIDER_LOOKUPS : records
    SELLER_LOCATIONS o|--o{ PROVIDER_LOOKUPS : scopes
    SELLER_LOCATIONS ||--o{ LOCATION_PROVIDER_LINKS : projects
    PROVIDER_LOOKUPS ||--o{ LOCATION_PROVIDER_LINKS : supports
    SELLERS {
        uuid id PK
        text normalized_name
    }
    SELLER_LOCATIONS {
        uuid id PK
        uuid seller_id FK
        text geography_id FK
        text address_key
    }
    SELLER_MENTIONS {
        bigint id PK
        bigint source_content_id FK
        uuid seller_id FK
        uuid seller_location_id FK
        text geography_id FK
        text seller_type_id FK
        numeric rating
        numeric rating_scale
    }
    GEOGRAPHIES {
        text id PK
        text parent_id FK
    }
    SELLER_TYPES {
        text id PK
        text parent_id FK
    }
    RESOLVER_SELLER_LINKS {
        uuid resolver_id PK
        uuid seller_id FK
    }
    PROVIDER_LOOKUPS {
        uuid resolver_id PK,FK
        text provider PK
        timestamptz checked_at PK
        uuid seller_location_id FK
    }
    LOCATION_PROVIDER_LINKS {
        uuid seller_location_id PK,FK
        text provider PK,FK
        text external_id
        uuid resolver_id FK
        timestamptz checked_at FK
    }
```

## Food and claims

```mermaid
erDiagram
    SOURCE_CONTENT ||--o{ FOOD_OBSERVATIONS : reports
    SELLER_MENTIONS o|--o{ FOOD_OBSERVATIONS : attributes
    FOOD_CATEGORIES ||--o{ FOOD_ITEMS : classifies
    FOOD_ITEMS o|--o{ FOOD_ITEMS : specializes
    FOOD_ITEMS o|--o{ FOOD_OBSERVATIONS : maps
    FOOD_CATEGORIES o|--o{ FOOD_OBSERVATIONS : maps
    FOOD_OBSERVATIONS ||--o{ FOOD_RATINGS : cites
    FOOD_OBSERVATIONS ||--o{ FOOD_PRICES : cites
    FOOD_OBSERVATIONS ||--o{ FOOD_CLAIMS : cites
    FOOD_CATEGORIES {
        text id PK
        text name
    }
    FOOD_ITEMS {
        text id PK
        text category_id FK
        text parent_id FK
    }
    FOOD_OBSERVATIONS {
        bigint source_content_id PK,FK
        integer position PK
        bigint observation_id UK
        bigint seller_mention_id FK
        text food_id FK
        text category_id FK
        timestamptz retired_at
        jsonb reconciliation
        jsonb evidence
    }
    FOOD_RATINGS {
        bigint observation_id PK,FK
        text claim_key PK
        numeric score
        numeric scale
        text reviewer
    }
    FOOD_PRICES {
        bigint observation_id PK,FK
        text claim_key PK
        numeric amount
        text currency
        text inferred_currency
        text kind
    }
    FOOD_CLAIMS {
        bigint observation_id PK,FK
        text claim_key PK
        text kind
        text statement
    }
```

Composite FK constraints use platform plus external author ID, branch plus seller UUID, mention plus source content ID, item plus category, and resolver plus provider plus lookup timestamp. These constraints are enforced by the migrations even when the ER lines show a single relationship. Food categories can be retained without an item. The migration 004 `active_food_observations` view selects rows without `retired_at`. Retirement lineage is stored in JSON on the old observation. Replacement IDs in that document are audit data rather than a foreign-keyed junction. A duplicate `group_id` is a grouping label in `review_group_members`.

## Table reference

Every primary key establishes uniqueness and has an implicit PostgreSQL index. The following table lists additional important indexes and integrity rules.

| Table and primary key | Evidence, constraints and population |
|---|---|
| `source_platforms(id)` | Inventory-defined platform name and enabled flag. Parent of content and author identities. |
| `geographies(id)` | Inventory name, kind, active flag and optional parent. Deferred self-FK, parent index, direct self-reference forbidden. |
| `seller_types(id)` | Inventory name and optional deferred parent, direct self-reference forbidden. |
| `food_categories(id)` | Inventory category names. |
| `food_items(id)` | Item name, status, required category, optional parent in same category. Unique `(id,category_id)`; deferred parent FK and no direct self-reference. |
| `content_authors(platform_id,external_id)` | Processed author ID and optional display name. Platform FK. |
| `source_content(id)` | Generated bigint, unique `(platform_id,external_id)`, optional same-platform author, required URL and optional title and type. Publication timestamp and date-only fields are mutually exclusive. |
| `sellers(id)` | Generated UUID, reported and normalized names. Writer creates a new UUID only when resolution supports a new identity. |
| `seller_locations(id)` | Generated UUID, seller and geography FKs, address and normalized address key. Unique seller/geography/address and unique branch ID/seller. Indexed by geography/address. |
| `resolver_seller_links(resolver_id)` | Connects pipeline resolver IDs to durable seller UUIDs, optionally unresolved. Seller FK and index. |
| `seller_mentions(id)` | Source and nonnegative position, reported name, address, type, city, price, scale, dietary evidence and conflict markers. Optional seller, branch, type and geography FKs. Branch/seller consistency enforced. Unique source/position and ID/source. Geography, seller and branch indexes. Migration 003 adds handles and claims. |
| `food_observations(source_content_id,position)` | Reported food, optional same-source mention, item and category. Stable unique observation ID, hash, version 1/2, positive quantity when present, enumerated quantity basis, uncertainty and evidence array. Indexed by food/source and mention, with a partial active food/source index in 004. Retired rows require reconciliation JSON. |
| `content_events(source_content_id,position)` | Nonnegative position, reported name, date and location, optional geography and original rating. Date-only and timestamp fields are mutually exclusive. |
| `provider_lookups(resolver_id,provider,checked_at)` | Resolver FK, optional branch FK, enumerated outcome, optional high/medium confidence, external ID and candidate ID array. Index on branch/provider/descending check time supports current association lookup. Import currently persists eligible Google lookup evidence. |
| `location_provider_links(seller_location_id,provider)` | Active branch/provider projection. Branch and historical lookup FKs, unique provider/external ID. Only eligible matched branch outcomes become active links. |
| `creators(id)` | Manually verified nonempty ID and display name, optional enumerated classification. |
| `creator_profiles(platform_id,external_id)` | Same key as linked author, required creator FK, creator index. Populated from verified manual associations. |
| `food_ratings(observation_id,claim_key)` | Nonnegative numeric score and optional positive scale bounding the score. Reviewer is creator, guest, unidentified or public aggregate. Evidence array and optional speaker label. |
| `food_prices(observation_id,claim_key)` | Numeric nonnegative amount, positive quantity if present, kind, reported context and currency, evidence. Percentage discounts cap at 100 and carry no currency. Migration 004 separates inferred currency, its basis and amount basis. |
| `food_claims(observation_id,claim_key)` | Dietary, nutrition, certification or ingredient statement and evidence array. Migration 004 changes all three food claim FKs to preserve dependent records on attempted observation deletion. |
| `review_group_members(source_content_id)` | Confirmed review group label and nonempty evidence. Group index supports deduplication by confirmed group. |
| `source_account_mentions(source_content_id,evidence_hash)` | Source FK and JSON object of tagged account facts. Append by evidence hash. No seller or branch ownership inference. |

## Transaction and reconciliation

```mermaid
sequenceDiagram
    participant CLI
    participant Files as Manifest and artifacts
    participant Importer
    participant PG as PostgreSQL
    CLI->>Files: Read and verify identities, mappings and pins
    alt Offline dry run
        Files-->>CLI: Validated counts
    else Database import
        CLI->>Importer: Batch and optional reviewed decisions
        Importer->>PG: Begin transaction and acquire advisory lock
        Importer->>PG: Read prior content, mentions and identity links
        Importer->>PG: Upsert inventories, sources, sellers and evidence
        Importer->>Importer: Check preservation and reconciliation pins
        alt Valid decisions and constraints
            Importer->>PG: Commit
        else Conflict or rejected change
            Importer->>PG: Roll back
        end
    end
```

```mermaid
flowchart TD
    Start[Compare current batch with stored source-local observations] --> Candidate{Unique identity with compatible evidence and seller?}
    Candidate -->|Exact, normalized or supported alias| Reuse[Reuse observation ID]
    Candidate -->|New observation| New[Insert observation]
    Candidate -->|Changed, missing or ambiguous| Decision{Reviewed fingerprint-bound decision?}
    Decision -->|Missing, contradictory or stale| Rollback[Stop import and roll back]
    Decision -->|Preserve or reject| Hold[Retain current observation and suppress reviewed proposal where applicable]
    Decision -->|Equivalent| Reuse
    Decision -->|Refine, split or merge| Replace[Retain retired evidence and store replacement observation IDs]
    Decision -->|Retire| History[Retain evidence in history]
    Replace --> History
```

Batch import can be repeated against the same compatible data without changes. Migration 004 preserves old seller mentions when reported facts change. A populated database may therefore have more mention and observation rows than current JSON. A reviewed split or merge preserves old ratings, prices, claims and timestamps on their original observations. Use the transaction, backup and rollback procedures in [PostgreSQL operations](postgresql_import.md#review-and-import).

## Read-only examples

Examples assume all four migrations. Run the project scripts [verify_phase13k.sql](../sql/verify_phase13k.sql), [phase13k_search.sql](../sql/phase13k_search.sql) and [verify_creators.sql](../sql/verify_creators.sql) for broader checks. Use a verified restore with eligible data for database experiments.

```sql
BEGIN READ ONLY;

-- Resolved restaurants, grouped by durable seller and supported branch.
SELECT DISTINCT s.id, s.name, l.address
FROM sellers s
JOIN seller_mentions m ON m.seller_id = s.id
LEFT JOIN seller_locations l ON l.id = m.seller_location_id
WHERE m.seller_type_id = 'restaurant';

-- Dish lookup with optional seller or branch.
SELECT f.reported_name, s.name AS seller, l.address, c.url
FROM active_food_observations f
JOIN source_content c ON c.id = f.source_content_id
LEFT JOIN seller_mentions m ON m.id = f.seller_mention_id
LEFT JOIN sellers s ON s.id = m.seller_id
LEFT JOIN seller_locations l ON l.id = m.seller_location_id
WHERE f.reported_name ILIKE '%shawarma%';

-- Sellers and branches in a geography and its descendants.
WITH RECURSIVE area AS (
  SELECT id FROM geographies WHERE id = 'ca_on_ottawa'
  UNION
  SELECT g.id FROM geographies g JOIN area a ON a.id = g.parent_id
)
SELECT s.id, s.name, b.address FROM seller_locations b
JOIN area a ON a.id = b.geography_id JOIN sellers s ON s.id = b.seller_id;

-- Dish ratings with supported normalization, and separately reported seller ratings.
SELECT f.reported_name, r.reviewer, r.score, r.scale, r.score/r.scale AS normalized
FROM active_food_observations f JOIN food_ratings r USING (observation_id)
WHERE r.scale IN (5,10,100) AND r.reviewer IN ('creator','guest');

SELECT c.url, m.reported_name, m.rating, m.rating_scale
FROM seller_mentions m JOIN source_content c ON c.id = m.source_content_id
WHERE m.rating IS NOT NULL;

SELECT f.reported_name, p.amount, p.kind, p.currency, p.inferred_currency, p.amount_basis
FROM active_food_observations f JOIN food_prices p USING (observation_id)
WHERE p.kind IN ('item','bundle','meal','regular','sale','promotion');

SELECT f.reported_name, a.kind, a.statement, a.evidence
FROM active_food_observations f JOIN food_claims a USING (observation_id);

-- Platform coverage and content from a verified creator.
SELECT s.id, s.name, count(DISTINCT c.platform_id) AS platforms
FROM sellers s JOIN seller_mentions m ON m.seller_id = s.id
JOIN source_content c ON c.id = m.source_content_id
GROUP BY s.id, s.name HAVING count(DISTINCT c.platform_id) > 1;

SELECT c.platform_id, c.external_id, c.url
FROM creator_profiles cp JOIN source_content c
  ON (c.platform_id,c.author_external_id) = (cp.platform_id,cp.external_id)
WHERE cp.creator_id = 'example-verified-creator';

SELECT id, reported_name, reported_city, identity_conflict
FROM seller_mentions WHERE seller_id IS NULL;

SELECT resolver_id, provider, checked_at, candidate_ids
FROM provider_lookups WHERE outcome = 'ambiguous';

SELECT seller_location_id, provider, external_id, checked_at
FROM location_provider_links;

SELECT observation_id, reported_name, retired_at, reconciliation
FROM food_observations WHERE retired_at IS NOT NULL;

SELECT observation_id, reported_name FROM active_food_observations;

SELECT c.url, f.observation_id, e->>'excerpt' AS excerpt,
       e->>'start_seconds' AS start_seconds, e->>'end_seconds' AS end_seconds
FROM active_food_observations f JOIN source_content c ON c.id = f.source_content_id
CROSS JOIN LATERAL jsonb_array_elements(f.evidence) AS e;

-- Confirmed groups preserve every source post. Find possible pairs with review-duplicates.
SELECT g.group_id, c.platform_id, c.external_id, g.evidence
FROM review_group_members g JOIN source_content c ON c.id = g.source_content_id
ORDER BY g.group_id, c.platform_id;

COMMIT;
```

Cross-platform coverage counts platforms, not independent reviewers. For independent-creator ranking use the bundled [search examples](../sql/phase13k_search.sql), which deduplicate confirmed groups and verified creators separately. Historical sale prices stay dated evidence.
