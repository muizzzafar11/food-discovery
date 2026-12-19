# Food discovery master inventories — v1.0

[Back to the README](../README.md)

Ottawa-first seed configuration. No scraping code, actual collected listings, or AI model is included. Existing food inventory is preserved unchanged. All source adapters are unimplemented and disabled. Source names, URLs, availability and data rights are candidate assumptions except where a reference is provided; check before activation.

## Files
- `master_food_inventory.json`: 462 food items across 30 categories; existing taxonomy.
- `master_source_inventory.json`: 97 potential collection sources including websites, social, marketplaces, open data and first-party submissions.
- `master_location_inventory.json`: 64 geographic records, including 40 Ottawa search areas; 13 active search locations (Ottawa plus 12 areas). Expansion cities disabled. No boundaries or coordinates are supplied.
- `master_seller_inventory.json`: 24 seller types (including unknown), 10 content actor roles, and fulfilment/operating classifications. Includes all legacy food-inventory seller IDs. Use this as authoritative seller taxonomy; the legacy list is a compatible subset.
- `master_keyword_inventory.json`: 8 English/French keyword groups, 81 term entries, 19 templates and 15 candidate Ottawa hashtags.

- `master_creator_inventory.json` holds manually verified public creator profiles, classification, monitoring opt-ins, exclusions and rejected associations. See the [creator guide](../docs/creator_discovery.md#manual-creator-inventory).

## Intended use
1. Load JSON files, validate references, and pick an active city and allowed implemented source.
2. Generate a small batch of broad queries first (e.g. `Ottawa home bakery`, `Kanata Ottawa food`). Source adapters decide which modes they support. No full Cartesian product.
3. Collect authorized data with provenance (URL, source ID, retrieval time and rights constraints); deduplicate. Raw input is not proof of location, food availability or dietary status.
4. Extract actual businesses, offerings and content actors separately. Match food and seller IDs, verify geography, preserve unrecognized names for review. AI may assist, not replace evidence.
5. Store verified and unverified claims separately in the future database. Only publish permitted data; home seller residential addresses must not be inferred or exposed.

## Next implementation
Build a Python inventory loader and query planner, test source-specific adapter contracts, and evaluate OpenStreetMap, permitted local websites, Ottawa Farmers’ Market, YouTube official API, and consent-based submissions. Set `enabled=true` only after access/rights review and successful implementation. API quota and rate limits are separate from internal scheduler ceilings.

## References for initial evaluation
- YouTube search: https://developers.google.com/youtube/data/reference/rest/v3/search/list
- YouTube quotas: https://developers.google.com/youtube/data/determine_quota_cost
- Overpass instances/policies: https://wiki.openstreetmap.org/wiki/Overpass_API
- Meta research access: https://developers.facebook.com/documentation/meta-content-library/
- Ottawa area guide: https://ottawatourism.ca/en/about-ottawa/neighbourhoods

## Validation performed
JSON parsing, unique IDs, food category/parent references, seller compatibility, location parent references, source-to-seller references, query template placeholders/groups/categories, hashtag location references, and all sources disabled. This is structural validation only; no live adapter testing, exhaustive location checks, source access review, or commercial licensing review was performed.
