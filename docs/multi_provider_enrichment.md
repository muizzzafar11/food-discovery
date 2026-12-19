# Multi-provider seller enrichment

[Back to the README](../README.md)

## Search and matching

```text
Original seller + mapped location
  → cached decision or Google Places
  → Foursquare when further evidence is needed
  → Geoapify when further evidence is needed
Each search → reserve usage → HTTP → map candidates → shared matcher
Each decision → provider_results → legacy enrichment projection → atomic checkpoint
```

Normal enrichment uses the registry order above. A retained Google match ends the search. A probable, ambiguous, unmatched, unconfigured or quota-blocked Google result permits fallback. The same policy applies to subsequent providers. Missing credentials and disabled providers are skipped automatically. Explicit provider selection checks configuration before modifying the output.

The registry defines the search, details, candidate mapper, search quota bucket and attribution for each provider. Credentials and enablement are evaluated at request time. Each search takes the seller's original name and mapped geography. Google also receives the original available address. Foursquare receives the source name and a geocodable locality in `near`. Geoapify receives a food category set, the name and a boundary derived from its own city geocoding. Provider data never seeds another provider's request. No pagination, automatic details lookup or HTTP retry occurs.

The temporary candidate contains `provider`, `external_id`, `name`, `formatted`, `address`, `latitude`, `longitude`, `categories` and `business_status`. Address fields map to lists so city, country, province and neighborhood aliases can survive normalization. Missing evidence is represented by an empty list or an absent scalar. Google keeps short and long address components. Foursquare street lines use the same numbered-address parser as seller evidence. GeoJSON points arrive in longitude, latitude order.

The shared matcher handles exact and extended names, units, geography and explicit contradictions. A single plausible generic name can remain unmatched with its ID retained for review. Multiple plausible IDs produce ambiguity. Matching and confidence refer to associations with individual provider listings. Original seller types, food items, source mentions and internal IDs remain source-owned. See the [matching engine](matching_engine.md).

## Credentials and provider contracts

Official endpoint, pricing and policy documentation was reviewed on **December 13, 2026**. The published plans describe provider offerings. Operators must check the plan, billing dashboard and applicable contract on the account whose key they use.

| Provider | Calls and authentication | Accounting |
| --- | --- | --- |
| Google Places | Existing Text Search and explicit Place Details with the existing field masks and Google API key | Existing Pacific-calendar monthly SKU buckets and cutoffs |
| Foursquare | GET `https://places-api.foursquare.com/places/search` and `/places/{fsq_place_id}`. Bearer service key and `X-Places-Api-Version: 2025-06-17`. Explicit field list is `fsq_place_id,name,location,latitude,longitude,categories`. At most 10 search results. | Published free tier of 500 Pro calls. Local cutoff 450, shared across both endpoints. One unit per request. |
| Geoapify | GET `https://api.geoapify.com/v1/geocode/search`, `/v2/places`, `/v2/place-details`. Project key in the `apiKey` parameter. Details requests specify only `features=details`. | Published free tier of 3,000 credits/day, up to five requests/second. Local cutoff 2,700 credits shared across all endpoints. |

Foursquare revised its rates effective June 1, 2026. The new Places API uses a service key from the Developer Console. Create or sign into a developer account, create a project, generate a **service API key**, and review Pro access, billing, caps and usage for that organization. The implementation requests six fields in the Pro group. [Authentication](https://docs.foursquare.com/fsq-developers-places/reference/authentication) · [Search](https://docs.foursquare.com/fsq-developers-places/reference/place-search) · [Details](https://docs.foursquare.com/fsq-developers-places/reference/place-details) · [Field classifications](https://docs.foursquare.com/fsq-developers-places/reference/response-fields) · [June pricing change](https://docs.foursquare.com/developer/reference/upcoming-changes).

For Geoapify, create a free account in MyProjects, create a project, and obtain a project API key. Confirm the daily credits, allowed traffic and rate cap. Geoapify permits commercial development on Free and sets limitations for commercial production use. Confirm that the intended deployment is covered. Apply available key restrictions and account-side safeguards before enabling use. Preserve OpenStreetMap attribution and the Geoapify credit on the free plan. Retain any additional data-source attribution when displaying results. [Projects](https://myprojects.geoapify.com/) · [Pricing](https://www.geoapify.com/pricing/) · [Credit schedule](https://www.geoapify.com/pricing-details/) · [Terms](https://www.geoapify.com/terms-and-conditions/).

Put local values in the Git-ignored `.env`. The example file contains placeholders. Google retains its existing configuration. For each new provider set its API key and change its enablement flag to `true` **after** confirming the applicable entitlement, use conditions, billing allowance and sufficient remaining balance. Keys alone leave both new integrations disabled.

```dotenv
GOOGLE_PLACES_API_KEY=
FOURSQUARE_API_KEY=
FOURSQUARE_ENABLED=false
FOURSQUARE_RETAIN_IDS=false
GEOAPIFY_API_KEY=
GEOAPIFY_ENABLED=false
```

Foursquare ID retention is a separate opt-in. Confirm the right to persist IDs for this application under the applicable Places agreement before setting `FOURSQUARE_RETAIN_IDS=true`. With the default, live IDs exist only during matching or an explicit diagnostic display. Saved Foursquare results retain the observed status, internal confidence and timestamp with `id_retention: "transient"`, null external ID and empty candidate IDs. A transient match allows further fallback, and details require a retained association. Use an explicit forced refresh if retention rights are established later. Display the Foursquare attribution with results and use the required branded attribution in external materials. [Foursquare Places API agreement](https://foursquare.com/legal/terms/apilicenseagreement/).

Geoapify describes storage of Places results as permitted, subject to attribution and underlying data licences. Here only identifiers and decision metadata persist. The local Geoapify boundary cache is process-local. Google Place IDs remain subject to the existing Places policy. Provider addresses, coordinates, ratings, hours, raw responses and vectors stay out of the enriched file. Provider data does not enter any embedding or linkage experiment. [Geoapify Places FAQ](https://www.geoapify.com/places-api/) · [Google Places policies](https://developers.google.com/maps/documentation/places/web-service/policies).

## Geographic scope and cost

The current inventory contains city, province, country and search-area names. Its boundary and centroid fields are empty. Geoapify geocodes the mapped city and accepts one distinct city ID only when the returned city, state and country agree. A search area within the city is still checked by the matcher. A failed boundary resolution yields an unavailable lookup. Known limitations include alternate administrative spellings, mobile vendors without listings and provider coverage of local markets.

The category map selects restaurant, cafe, bakery, specialty food, grocery, butcher, seafood or convenience categories according to source seller types. Mobile, market and unknown types use broader catering, food-and-drink, marketplace and kiosk categories. A missing name match ends the search. Street geocodes cannot enter the candidate list as business results. [Geocoding](https://apidocs.geoapify.com/docs/geocoding/) · [Places filters and categories](https://apidocs.geoapify.com/docs/places/) · [Place Details](https://apidocs.geoapify.com/docs/place-details/).

A geocode costs one credit. Places costs one credit per group of 20 results. A limit of 1–20 therefore reserves one credit even if zero results come back. The documentation gives a rounding example for nonempty results. The implementation conservatively keeps the reservation for an empty or failed call. The single details feature costs one credit. A cold city search can issue two network requests and reserve two credits. Reusing a cached boundary reduces that to one. Requests are sequential, paced at least 210 ms apart within the Geoapify client process.

The exact billing reset boundaries for the two new providers could not be confirmed. Reservations accumulate in UTC hourly bins covering at least the previous **32 days** for Foursquare or **25 hours** for Geoapify. The oldest partially covered hour is included in full. This can delay release of allowance. Existing Google usage retains its original keys. Reads and reservations validate the ledger. Each reservation holds its existing exclusive lock and commits atomically before dispatch. Errors and timeouts keep their reservations. HTTP rate-limit, authentication, entitlement and quota failures disable that provider for the run. Other available providers can continue. Remote quota exhaustion also stores a retry time, and local exhaustion becomes eligible as usage expires. A local ledger covers only this application's calls. Other projects, keys and processes using a different ledger can consume the same account allowance or cause charges.

## Results, migration and reconciliation

`provider_results` is authoritative. A synthetic example of one entry follows.

```json
{
  "provider": "geoapify",
  "status": "probable_match",
  "external_id": "example-geo-id",
  "candidate_ids": [],
  "confidence": "medium",
  "checked_at": "2026-12-13T16:00:00+00:00"
}
```

Each seller has an entry for Google Places, Foursquare and Geoapify. Status values are `matched`, `probable_match`, `ambiguous`, `unmatched`, `not_attempted`, `not_configured`, `quota_exhausted` and `provider_error`. The legacy `enrichment` object is derived from these entries. New records use high, medium or null confidence. Historical absent confidence remains unknown.

Migration copies a legacy association including timestamps, IDs, candidate IDs, confidence and previous failure metadata. It initializes the other providers as not attempted and is idempotent. The provider decisions are independent of each other's IDs. An ambiguous provider result keeps ambiguity visible even if another provider returns one listing. Without branch ambiguity, a high-confidence match independently anchored to the original address can take precedence. Equally strong compatible results use provider order. Several weak links without independent branch resolution yield an ambiguous overall projection. Cross-provider ambiguity can have an empty overall candidate list: the ID lists and associations remain under their individual provider keys. Consumers should check both status and the presence of a retained ID before offering details.

The pipeline serializes runs and writes a checkpoint after each provider lookup. A crash after a request reservation and before its result is checkpointed can require a new charged lookup. Completed provider searches are reused for the same source identity. Changed source name, location or addresses invalidate identity decisions. A changed seller type invalidates the category-filtered Geoapify search. A failed forced request preserves the previous link and records failure metadata. Per-provider outcome counts can overlap. Overall counts classify each seller once. Activity summaries count actual request dispatches, including failed HTTP calls, independently of the number of sellers processed.

## Commands

```bash
uv run food-discovery usage
uv run food-discovery enrich
uv run food-discovery enrich --provider auto --limit 5
uv run food-discovery enrich --provider foursquare --seller-id SELLER_ID --force
uv run food-discovery enrich --retry-unmatched
uv run food-discovery enrich --provider geoapify --retry-unmatched
uv run food-discovery debug-enrichment --provider geoapify --seller-id SELLER_ID
uv run food-discovery place-details --seller-id SELLER_ID
uv run food-discovery place-details --provider foursquare --seller-id SELLER_ID
```

The limit counts sellers entering a provider lookup, including a locally blocked attempt. Cached links and disabled providers consume no lookup slots. One seller may trigger multiple independently reserved requests. Automatic retry-unmatched selects previously unmatched overall sellers and retries their unmatched provider results. Explicit retry-unmatched selects the named provider's unmatched results. Normal automatic runs already continue unfinished fallback for ambiguous and probable sellers. Force and retry-unmatched are mutually exclusive.

Debug defaults to Google and uses the selected provider's ordinary search, quota and matcher. It displays the source query, geographic context, reservation count, candidate checks and final decision without writing seller data. Details defaults to the retained ID in the overall projection. Explicit selection uses only that provider's retained ID. Neither path automatically picks an ambiguous candidate.

## Validation and extension

Run `uv run python -m unittest discover -s tests -v`. HTTP fixtures and temporary ledgers cover request shapes, expiry, limits, transient IDs, redaction, fallback, interrupted runs and migration. Provider response changes and account-specific billing remain live-validation concerns. A process-local pacer cannot coordinate other applications sharing an account.

To add a provider, implement its bounded search and details client, define its confirmed quota and retention policy, map its response into the common candidate, and add a registry entry. Reuse the deterministic matcher and add synthetic mapping, billing and fallback regression tests.

## Social collection providers

Social collection uses a separate source configuration and account ledger. Google Places remains the active business enrichment provider. See [social collection and the Apify budget](social_collection.md).
