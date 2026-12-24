# PostgreSQL integrity and evidence history

The schema has five migration capabilities. The audit detects installed objects through the catalog. Migration files each own their transaction. The importer uses a transaction-scoped advisory lock and commits the entire batch, including mention membership and reviewed food decisions, together.

| Relations | Identity and responsibilities |
| --- | --- |
| `source_platforms`, `geographies`, `seller_types`, `food_categories`, `food_items` | Inventory IDs are durable. Geography and type parents are foreign keys. Food item parent and category pairs constrain hierarchy. |
| `source_content`, `content_authors` | Internal source ID and unique platform/external ID. Profiles use platform/external ID. A source author reference is platform-scoped. Date-only and timestamp fields are mutually exclusive. |
| `creators`, `creator_profiles`, `review_group_members` | Verified creator identity and verified platform membership are separate from imported source authors. Verified duplicate review membership is source-keyed. |
| `sellers`, `seller_locations`, `resolver_seller_links` | Durable seller and branch UUIDs. Branch uniqueness includes seller, geography and normalized address. Resolver UUIDs map to at most one seller and may remain unresolved. |
| `seller_mentions`, `current_seller_mentions` | Stable mention IDs and unique source/slot. The composite branch/seller FK enforces seller ownership. Migration 005 records membership in the latest successful import per source. |
| `food_observations`, `active_food_observations` | Source/slot key and durable observation ID from 003. Composite FKs constrain the mention's source and food category. Migration 004 stores retirement and lineage. |
| `food_ratings`, `food_prices`, `food_claims` | Observation ID and claim key. Checks enforce structural rating scales, price kinds and claim kinds. Evidence arrays retain reported context. |
| `content_events`, `source_account_mentions` | Source and position identify events. Source and evidence hash identify account candidates. |
| `location_provider_links`, `provider_lookups` | An active branch/provider entry is unique by branch/provider and provider/external ID. It references a retained resolver/provider/timestamp lookup. |

## Mentions and sellers

```mermaid
flowchart LR
  E[Processed source and mapped mentions] --> R[Resolver groups]
  R --> S[Persistent seller and optional branch]
  E --> M[Match source-local mention facts]
  S --> M
  M --> C[Reuse stable mention or append a new one]
  C --> P[Set current membership for included sources]
  P --> H[Keep older mentions and their evidence]
```

Once migration 005 is installed, existing rows have unknown membership until an import covers their source. The importer marks the chosen rows current and other rows for the included source retained. Sources omitted from the batch keep their prior state. A recommendation without dishes can be current. The stored position is a durable slot and can differ from the artifact's position after reordering. Current membership changes are excluded from historical food fingerprints.

Seller identities and locations can retain historical evidence or provider links with zero current mentions. This is why 005 exposes a current mention view while seller and branch status remains a query-specific interpretation. Use active observations to query current dishes, ratings, prices and food claims. Join their original mention for seller and branch evidence, including observations intentionally held after the corresponding mention projection changes. Count independent reviews at the source or confirmed review-group level.

## Food reconciliation

```mermaid
flowchart LR
  A[Stored source evidence] --> P[Read-only preview]
  B[Validated batch] --> P
  P --> D[Operator reviews ambiguous cases]
  D --> V[Importer validates source and proposal fingerprints]
  V --> I[Retain IDs or append replacements]
  I --> L[Store retirement and source-local lineage]
  L --> X[Verify active view and retained evidence]
```

The preview binds each decision to the stored source and evidence plus proposed facts and seller/branch targets. Import rejects stale or unused decisions, incompatible evidence, or contradictory replacement claims. Refinements and splits retain the old row and point to replacements. Equivalent decisions can refer to their own ID. A preserved observation can remain active independently of the new artifact.

Migration 003's identity values depend on the allocation order when existing rows are rewritten. In the Phase 14B rehearsal all 52 old observation IDs and their archived previews matched. Compare fingerprints and source identities on every restore. An observed ID match on one pair of restores provides no guarantee for later restores.

## Audit

Run from the worktree, using a locked environment and a matching private batch snapshot when supplied.

```zsh
uv run --locked python -m food_discovery.database.audit \
  --host /tmp --port 55433 --user muizafar \
  --database food_discovery_phase14b_20261219_181842 \
  --data-directory /opt/homebrew/var/postgresql@17 \
  --batch "${batch:?Select the pinned manifest}" --json
```

Use `--check status` for catalog/FK status and `--check sellers|mentions|food|reconciliation` for focused reports. Exit codes are 0 for a completed check without high/critical findings, 1 for high/critical findings, and 2 for an input, target or execution failure. JSON includes relation counts, constraints, columns, indexes, view definitions, source and mention IDs, resolver links, duplicate candidates and lineage. Save it in a private directory outside Git. The audit opens a read-only repeatable-read transaction and uses the same source-local mention matcher and seller plan as the importer.

The audit checks installed foreign keys, including composite keys, and reports unvalidated constraints and invalid indexes. Most duplicate identity checks already correspond to primary or unique keys. Optional branch and author references is supported. A nullable resolver seller FK intentionally represents unresolved mappings. For numeric currency and claim facts, structural checks are distinct from source review. Promotional sequences, bundles, range interpretation, unsupported certifications, contradictory dietary attribution and creator versus aggregate attribution require the source and context. Preserve unknown rating scales.

Duplicate candidates use normalized names and stored addresses. Confirm scope and address hierarchy with source evidence. Identical addresses under a city and its child geography can be a duplicate branch. Distinct branch addresses can be valid even for the same business. A handle and a display name can indicate an alias or unrelated entities. Keep candidates pending review.

## Index and constraint review

Unique keys cover source IDs by platform, author profiles, resolver IDs, seller/geography/address branch identity, mention and observation slots, claim keys and provider links. The existing mention indexes support seller, branch and geography joins. Food observations have both full and partial active-food indexes. The full index still serves history. Claim keys start with observation ID, and provider history can be queried by branch and provider. Read-only plans on the rehearsal database showed the expected access paths are eligible. At this cardinality sequential scans are reasonable.

A seller normalized-name index and source-to-creator join indexes are candidates once search traffic and larger plans justify them. Migration 005 adds a nullable field and one view. It adds no index or constraint. No legacy migration was rewritten.

## Rehearsal findings

- The previously upgraded Phase 13K clone held 56 persistent sellers and the validated batch held 55 resolver groups, with one persistent seller per current group. The extra seller is the earlier Mr.Shawarma identity. Its one retained mention, one branch and one active provider link use the Stittsville geography. The current identity uses Ottawa geography for the same reported street address. This is a duplicate seller and location candidate with a plausible geography-related split. Review jurisdiction and source evidence before changing either identity.
- Exact comparison of source-local mention facts and assigned seller/branch linked 69 of 88 stored mentions to the batch. All 19 remaining rows existed in the baseline. The 51 baseline rows became 32 current matches and 19 retained rows, and the import added 37 distinct current rows. Eighteen retained rows share their current counterpart's seller/branch assignment, including unresolved pairs. The Mr.Shawarma pair changed both. The five unresolved current mentions and two retained unresolved mentions explain the seven unresolved stored rows.
- All 20 stored decisions matched the archived and fresh previews. The replay applied 12 refinements, three splits, three retirements, one equivalent and one preserve. The retained drink accounts for the difference between 112 incoming and 113 active observations. Eighteen observations remain in history.
- Two normalized-name candidates merit review. The same-address Mr.Shawarma case has stronger evidence than the Shawarma AL MOUNA display name and handle pair. Ten dish ratings have unknown scales. Review these separately from structural findings.
- The Phase 13K search script used an inventory JSON field name as a SQL column. It now uses the catalog's `food_items.parent_id`.

See [database upgrade and recovery](database_upgrade.md) for the target guard, restore, rehearsal and deployment sequence.
