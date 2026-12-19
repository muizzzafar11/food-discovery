# Phase 13K stabilization

[Back to the README](../README.md)

| Phase | Verification |
|---|---|
| 13K.1 | Source-local preview separates text equivalence from seller and evidence conflicts. Reviewed both caption-era snapshots on a private PostgreSQL cluster. |
| 13K.2 | Decisions bind source, stored facts, replacement facts and planned seller targets. A rehearsal preserved old identities, retired one fixture observation and repeated without writes. |
| 13K.3 | Applied 001–004 on clean PostgreSQL 17, restored a populated 001/002 simulation and exercised migration rollback. A dump from the populated development database was unavailable. |
| 13K.4 | Validated inventory references and compared coverage on the same 112 observations. |
| 13K.5 | Verified ordered matching, the mixed shawarma exception, item-specific context and competing serving styles. |
| 13K.6 | Verified reported versus inferred currency and retained automatic-transcript interpretations in separate metadata. |
| 13K.7 | Imported all six representative sellers’ evidence on clean PostgreSQL and ran a separate preservation rehearsal with legacy records. |
| 13K.8 | Recovered 11 structured tagged-account candidates without another extraction request. |
| 13K.9 | Regenerated creator and duplicate candidates offline. Manual identity decisions are pending. |
| 13K.10 | Ran read-only rating, independence, currency, branch and price eligibility queries on PostgreSQL 17. |
| 13K.11 | Moved experimental matching dependencies to an extra and refreshed the lock. Isolated offline installation encountered missing wheels. A minimal-runtime smoke test passed without the matching extra. |
| 13K.12 | Rebuilt derived artifacts on copies, verified stale manifest rejection and matched checksums for all 42 protected artifacts. The full PostgreSQL-enabled suite passed 244 tests. |

## Offline rebuild

Run from the repository root. This sequence copies application data to a
scratch directory and uses the checked-out source and inventory from the
locked environment. It runs no collection, extraction, transcription or live
enrichment.

```zsh
uv sync --locked
repo="$PWD"
scratch="$(mktemp -d /tmp/food-phase13k.XXXXXX)"
cp -R "$repo/data" "$scratch/"
export FOOD_DISCOVERY_INVENTORY_DIR="$repo/inventory"
export PYTHONDONTWRITEBYTECODE=1
(
  cd "$scratch"
  cli="$repo/.venv/bin/food-discovery"
  "$cli" validate &&
  "$cli" map --source youtube &&
  "$cli" map --source instagram &&
  "$cli" map --source tiktok &&
  "$cli" resolve &&
  "$cli" enrich --offline &&
  "$cli" discover-creators &&
  "$cli" resolve-creators &&
  "$cli" review-duplicates --json &&
  "$cli" quality --json &&
  "$cli" build-batch &&
  "$cli" import-db --input data/batches/current.json --dry-run
)
```

Run the same mapping-through-batch sequence at the repository root when
intentionally refreshing checked-out derived artifacts. Rebuild before checking an older batch after a mapping revision. The offline commands run without PostgreSQL client libraries. Use the
[PostgreSQL runbook](postgresql_import.md) for the backup, restore, migration,
reconciliation, import and verification steps. To test against a disposable
PostgreSQL 17 database, set `TEST_DATABASE_URL` to its connection string and run
`uv run --locked --extra matching python -m unittest discover -s tests`.

Normal use requires `uv sync --locked`. Install matching experiments with
`uv sync --locked --extra matching`. Install the optional content collectors
with `uv sync --locked --extra instaloader --extra tiktokapi`. Local transcription
uses a separately configured whisper.cpp binary and model. See
[offline transcription setup](transcription.md) when deploying that feature.

## Inventory review

| Metric | Before | After |
|---|---:|---:|
| Exact canonical name | 11 | 25 |
| Alias or normalized form | 5 | 14 |
| Dish suffix | 27 | 31 |
| Approved compound word order | 0 | 1 |
| Category match | 4 | 5 |
| Description-backed item | 0 | 9 |
| Ambiguous | 0 | 0 |
| Unmatched | 65 | 27 |
| Mapped | 47/112 (42.0%) | 85/112 (75.9%) |
| Rated observations mapped | 21/38 | 32/38 |
| Ratings on mapped observations | 22/48 | 40/48 |

The before frequency report had one repeated unmatched term, Crab Rangoons
(5). All other unmatched terms occurred once. The failure review below assigns a
primary cause using the reported term and saved description. Cross-cutting
issues can apply to the same observation.

| Primary reason | Affected names from the original run |
|---|---|
| Missing inventory concept | Crab Rangoons (5), tzatziki, Dalgona coffee, Garlic sauce, coffee, vegetarian chili, cotton candy, tanghulu, lamb shank meal, sambusa, sweet bread, makloub, kaisen chirashi, Suzhou Squirrel Fish, Crispy fried eggplant, Cumin beef, cumin chicken, Chopped Cheese |
| Missing alias | family barbecue platter, shrimp Hargo |
| Singular or plural variation | Ribs, sides, Tomato Basil Pizza Crisp. The plural or singular form alone leaves the meat, side or snack concept unspecified. |
| Compound phrase | beef and chicken mixed shawarma plate, hot chocolate with pancakes, Grilled chicken thigh with your choice of rice or fries, spicy buffalo chicken & spicy sausages specialty poutine, sushi & sashimi combination |
| Descriptive modifier | Cookie Butter Mousse, halal chicken chili, northern-style sweet and sour pork, All-You-Can-Eat Noodles, Hand torn cabbage |
| Missing category detail | platter, platter for 2, barbecue |
| Ambiguous food | Strawberry, Hot honey, sugar free candy cane, quarter chicken |
| Missing contextual information in the name | death by chocolate, nimo, no pork special, confetti, Reese's, triple chocolate, chocolate chunk, candy cane surprise, ginger molasses, Mixed Plate |
| Suspected transcription error | score, fresh sarge, chicken tawoop, Dubai prep |
| Seller-specific or branded product | salmon drip, BAJA BLAST, VIMTO SHAKE, Alexi’s Diavolo |
| Insufficient evidence for dish classification | Green tea coffee, s'mores, Ramadan special |

The 27 still unmatched include generic portions, bundled meals, branded items,
and words that would need clip review to interpret. Descriptions only help
when they identify the dish type. Flavour names do not create permanent
inventory concepts. The mapping percentage measures coverage of the inventory,
while correspondence to the original source still depends on the saved evidence.

## Measured PostgreSQL and quality results

| Evidence | Archived 52-observation restore | Rehearsal after preservation decisions | Clean structured import |
|---|---:|---:|---:|
| Content / author profiles | 45 / 27 | 45 / 27 | 45 / 27 |
| Sellers / locations / mentions | 40 / 16 / 51 | 56 / 17 / 88 | 55 / 16 / 69 |
| Active / historical observations | 52 / 0 | 125 / 1 | 112 / 0 |
| Ratings / prices / claims | 0 / 0 / 0 | 47 / 27 / 31 | 48 / 31 / 31 |
| Direct dish / all evidence references | 0 / 0 | 130 / 246 | 138 / 259 |
| Active provider links / lookup records | 7 / 38 | 7 / 38 | 7 / 38 |
| Verified creator associations / confirmed duplicate groups | 0 / 0 | 0 / 0 | 0 / 0 |
| Structured account candidates | 0 | 11 | 11 |

The preview matched 9 legacy rows exactly and 23 through normalization. It
flagged 20 for review after resolving proposed seller and branch targets.
The 20 comprise 8 seller changes, 4 possible refinements, 3 possible splits,
3 missing rows and 2 changed-context cases. The report separately listed
54 newly discovered observations, with other new observations shown in
the manual cases. The rehearsal used 19 holds and one split for the two
Kawartha Dairy flavours. Holds intentionally withheld some proposed evidence
while retaining existing observations. All 52 original food IDs, 45 exact
source IDs, 40 seller UUIDs, 51 seller mention records, 38 lookup records and
7 active links survived. The next identical import reported zero writes and
removals. The archived database was reconstructed and dumped from local
artifacts inside the private cluster. It does not represent a backup of the
populated development database.

The pending review includes the eight seller changes across the Instagram
platter, Royal Rooster shawarma, the crab rangoon tasting and Costco. Review
the two Mr.Shawarma serving styles and the potential refinements involving
Au spot, African BBQ House, Layali Noir and the YouTube noodles. Review the
Kawartha Dairy, Mj Poke & Roll and Di Rienzo’s split candidates and the missing
Di Rienzo’s, Strati Tiramisù and shawarma rows. See the preview for exact IDs
and current database fingerprints.

The clean import has 38 ratings with a supported scale and 10 with unknown
scales. Reviewer attribution is 37 creator, 9 guest and 2 unidentified.
All 31 prices have null reported currencies. Eleven have contextual CAD and
20 remain unknown in PostgreSQL. The 31 amount bases are 23 interpreted,
3 advertised, 4 reported and 1 estimated.

- Asli Dining retains its 9.4 seller rating, separate 9.4 lamb shank, 8.8 lentil soup and 9.4 sambusa ratings, and the 25 meal price.
- Layali Noir retains bundles of four protein cookies for 30 and four regular cookies for 20, a 9.6 s’mores brownie rating and the protein claim’s 27.842–30.641 second span.
- Insomnia Cookie retains independently attributed creator and guest scores and one 68.92 transaction price for two boxes, attached to the bundle observation.
- Di Rienzo’s retains the 9 no-pork-special sandwich price and item-specific dietary evidence. The seller rating field is empty for that source and the public aggregate is excluded from creator rating queries.
- Sham Shawarma retains 76.99 regular, 20 percent discount and an estimated 61.50 sale amount. These retain separate kinds and amount bases.
- Costco retains 13.99 regular, 9.99 sale and 4 off as interpreted automatic-transcript evidence. Its currency and branch are both unknown.

Collection coverage is 16 YouTube, 9 Instagram and 20 TikTok records. All
45 structured extractions and 45 archived caption records are present.
TikTok has 19 native transcripts with 7,753 words and 1,158 timestamped
segments. The other platforms have no stored transcript artifact. TikTok reports zero current validation failures and three optional
handle recoveries. Failure journals for the other platforms are unavailable.

Offline evidence contains 69 current seller mentions, 64 resolved, 5 unresolved,
55 resolved groups and 8 cross-platform seller groups. The tagged accounts
include `thekingshawarmaottawa`, `mrshawarmaottawa` and `costco`. There are
27 author profiles, four food influencer classifications and five creator
identity candidates. Two cross-platform duplicate candidates include Strati
Tiramisù. None of the real candidates were confirmed.

## Phase 13K work files

New files are `docs/phase13k.md`, `migrations/004_food_history.sql`,
`sql/phase13k_preflight.sql`, `sql/phase13k_search.sql`,
`sql/verify_phase13k.sql`, `src/food_discovery/database/price_context.py`,
`src/food_discovery/database/reconciliation.py` and `tests/test_phase13k.py`.

Modified files are `FOOD_DISCOVERY_PROJECT_GUIDE.md`,
`docs/creator_discovery.md`, `docs/postgresql_import.md`,
`inventory/phase13_food_items.json`, `pyproject.toml`, `uv.lock`,
`sql/ottawa_shawarma.sql`, `sql/phase13_queries.sql`,
`src/food_discovery/cli.py`, `src/food_discovery/database/current_batch.py`,
`src/food_discovery/database/food_evidence.py`, `src/food_discovery/database/freshness.py`,
`src/food_discovery/database/import_artifacts.py`, `src/food_discovery/database/import_identity.py`,
`src/food_discovery/database/importer.py`, `src/food_discovery/mapping/inventory_mapper.py`,
`src/food_discovery/pipelines/mapping_pipeline.py`, `src/food_discovery/pipelines/quality.py`,
`src/food_discovery/preprocessing/account_mentions.py` and `tests/test_database_import.py`.
