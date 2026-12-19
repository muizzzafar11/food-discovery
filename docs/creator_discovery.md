# Creator discovery and monitoring

[Back to the README](../README.md)

Phase 13G tracks public content authors independently from the sellers mentioned in their content. A platform account is keyed by `(source, author_id)`. An internal creator may have several manually verified accounts. Seller resolution continues to use its own evidence and identifiers.

## Offline discovery and review

```sh
uv run --locked food-discovery validate
uv run --locked food-discovery discover-creators
uv run --locked food-discovery creators
uv run --locked food-discovery creators --source instagram
uv run --locked food-discovery creators --source tiktok
uv run --locked food-discovery creators --source youtube
uv run --locked food-discovery creators --type food_influencer
uv run --locked food-discovery creators --type unknown
uv run --locked food-discovery creators --source instagram --author-id 72528588620
uv run --locked food-discovery resolve-creators
uv run --locked food-discovery creators --candidates
```

- `data/creators/discovered.json` contains the distinct content count, sorted platform profiles, and unresolved content references. Discovery uses processed metadata alongside source-specific raw evidence, including YouTube channel IDs and social author metadata. Conflicting IDs for one content record leave attribution unresolved. Missing author IDs never fall back to display names. Observed username variations remain attached to a stable ID.
- Each profile includes its public profile URL when safely derivable, observed handles and display names, publication range, distinct collected and analyzed content, review evidence, seller coverage, mapped food and location IDs, and suggested, confirmed and effective classifications. Location evidence describes the content. Extracted records supply evidence when mapped records are absent. Seller resolution distinguishes explicitly unresolved mentions from mentions without a resolution outcome. Engagement fields report a total and the number of distinct content records reporting that metric. A missing total is `null`; an observed zero remains zero. Views, plays, likes, comments and shares remain separate throughout.
- `data/creators/resolved.json` contains confirmed identities, independent profile references, verified profiles absent from the local evidence, conflicts and unresolved content. `candidates.json` contains potential pairs and explicit rejections. Generated files use atomic writes with deterministic ordering. The files are local and ignored by Git.
- Each potential pair uses a shared normalized handle, similar public display names or an explicitly labelled public self-link in existing captions. Normalization preserves handle punctuation. Candidate relationships stay independent even when several pairs share a profile. A potential match between separately verified identities is reported as a conflict. A rejected association stays suppressed on regeneration.

The automatic `food_influencer` suggestion requires two or more review, recommendation or explicit rating records and two or more distinct named businesses. The rule uses existing extracted evidence and excludes explicit promotional summaries from the review threshold. Explicit public self-descriptions can support `restaurant`, `home_seller`, `food_media` or `lifestyle_creator`. A matching public business name plus repeated first-person ordering language can suggest a restaurant. Single posts, ambiguous promotional evidence and conflicting signals stay `unknown`. `individual` is available for manual confirmation. The manual classification takes precedence. Classification never enables monitoring.

## Manual creator inventory

Edit `inventory/master_creator_inventory.json` and run `food-discovery validate`. Use stable platform IDs from reviewed evidence. Use a short justification or public evidence reference in optional administrative notes. The IDs in this example are synthetic.

```json
{
  "creators": [
    {
      "id": "example-food-media",
      "display_name": "Example Food Media",
      "classification": "food_media",
      "profiles": [
        {
          "source": "instagram",
          "author_id": "123456789",
          "username": "examplefoodmedia",
          "monitoring_enabled": true
        },
        {
          "source": "tiktok",
          "author_id": "987654321",
          "excluded": true
        }
      ]
    }
  ],
  "rejected_matches": [
    {
      "profiles": [
        {"source": "instagram", "author_id": "123456789"},
        {"source": "tiktok", "author_id": "444444444"}
      ]
    }
  ]
}
```

Profiles inside one creator entry are explicitly verified as belonging to that creator. Use `classification: null` or omit the field to leave classification to the evidence. To confirm a candidate, add both verified profile references to the same creator entry. To reject one, add its two references to `rejected_matches`. The validator rejects duplicate creator IDs, duplicate profile assignments, invalid sources and classifications, and rejections that contradict a verified association. Enable monitoring by setting `monitoring_enabled` to `true` on that profile. Set it to `false` or omit it to disable monitoring. An explicit `excluded: true` also blocks targeted collection for that stable ID. A configured username can be used for selection when it resolves to one known account. Rerun discovery and resolution after editing to refresh generated snapshots.

## Creator collection

| Source | Provider | Profile selection and window |
| --- | --- | --- |
| Instagram | Apify Instagram Reel Scraper by default, with Instagram Scraper available explicitly | Public Reels for one profile. A known username or canonical profile URL selects the stable account ID. The Actor receives the known username when available. |
| TikTok | Clockworks TikTok Scraper | Public videos for one stable numeric account ID, latest sorting, videos section only. A locally verified or observed handle can select that ID. |
| YouTube | YouTube Data API | A stable channel ID selects the uploads playlist through `channels.list`, then one bounded `playlistItems.list` page and one batch of `videos.list`. The local duration cutoff under four minutes follows the existing short-duration selection. An uploads playlist does not indicate official Shorts status. |
| Instagram and TikTok alternatives | Instaloader and TikTokApi | Creator profile collection is unsupported. Existing optional public content URL modes remain available through their configured providers. |

Creator collection defaults to 10 results and accepts limits from 1 to 50. Use stable IDs to avoid alias ambiguity. An Instagram or TikTok handle must already map to one stable ID in local data or manual configuration. TikTok requests the stable ID. Instagram sends the known username and checks every returned Reel against its expected stable owner ID. Selecting a numeric Instagram ID uses the unique known username when available. If several usernames are known, specify the current one. The Actor documents numeric IDs, so an explicit numeric selection without a known username remains available, with a dry-run notice about the observed lookup failure. Returned content keeps the existing `(source, source_id)` identity and Instagram permalink alias checks. The raw record keeps its original provenance and richer evidence. If a creator run finds the same post again, the first creator collection can add a separate `creator_collection` reference. YouTube keyword and creator collection both append by video ID to the same raw file.

Instagram, TikTok and YouTube creator data flows through the existing raw artifacts. Run `food-discovery process --source PLATFORM` separately for standardization and relevance checks. Existing extraction, mapping, seller resolution, enrichment and database import remain separate commands. Collection leaves media, transcripts, and optional paid add-ons disabled. Instagram can supply embedded comments as Actor metadata, and the dataset request omits them. TikTok excludes follower, following and comment datasets in the request. [Instagram input schema](https://apify.com/apify/instagram-reel-scraper/input-schema) · [TikTok input schema](https://apify.com/clockworks/tiktok-scraper/input-schema) · [YouTube uploads workflow](https://developers.google.com/youtube/data/guides/implementation/videos).

```sh
uv run --locked food-discovery collect --source instagram --creator foodreviewsnearme --limit 10 --dry-run
uv run --locked food-discovery collect --source tiktok --creator foodreviewsnearme --limit 10 --dry-run
uv run --locked food-discovery collect --source youtube --creator UCcU3zWSm0Om03Pmi_RTg-ZQ --limit 10 --dry-run
```

Dry runs print the target, provider, result count, sanitized input and local budget or quota information. Dry runs make no network requests, reserve no quota or funds, and write no state. The following are examples for a future authorized live smoke test, with one item per provider. The TikTok command needs a configured cap that meets the Actor's verified minimum and fits the remaining monthly budget. Keep the existing budget settings unless making a deliberate spending decision.

```sh
uv run --locked food-discovery collect --source instagram --creator 72528588620 --limit 1
uv run --locked food-discovery collect --source tiktok --creator 7467391281077945349 --limit 1
uv run --locked food-discovery collect --source youtube --creator UCcU3zWSm0Om03Pmi_RTg-ZQ --limit 1
```

### Alternative Instagram creator Actor

Keep `apify/instagram-reel-scraper` as the default. Set `APIFY_INSTAGRAM_CREATOR_ACTOR=apify/instagram-scraper` in the local environment to try the general Actor for creator collection and monitoring. Instagram hashtag and keyword collection continue to use the Hashtag Scraper. Collection never switches Actors automatically. Two completed Reel Scraper runs for `foodreviewsnearme`, using the numeric ID and the username respectively, returned blocked `no_items` records. The operator also reported access-blocked results from the general Actor. Successful retrieval remains unverified.

```sh
APIFY_INSTAGRAM_CREATOR_ACTOR=apify/instagram-scraper uv run --locked food-discovery social-config
APIFY_INSTAGRAM_CREATOR_ACTOR=apify/instagram-scraper uv run --locked food-discovery collect --source instagram --creator foodreviewsnearme --limit 10 --dry-run
uv run --locked food-discovery debug-apify --actor apify/instagram-scraper --creator foodreviewsnearme
```

The dry run sends `directUrls: ["https://www.instagram.com/foodreviewsnearme/"]`, `resultsType: "reels"`, and `resultsLimit: 10`. A profile ID may select a locally known username. The general Actor requires that username to construct the URL. The stable owner ID is still required in each result. The general Actor's documented post/Reel result fields fit the common adapter, including top-level `ownerId`, `shortCode`, and clips evidence on a `/p/` permalink. The request uses no comment or profile-details mode, media downloads, transcript add-ons, or parent metadata. The application drops embedded comment fields. [Instagram Scraper modes and examples](https://apify.com/apify/instagram-scraper) · [Input schema](https://apify.com/apify/instagram-scraper/input-schema) · [Output schema](https://apify.com/apify/instagram-scraper/output-schema)

The public Actor API reported Actor ID `shu8hvrXbJbY3Eb9W` and active pay-per-event pricing effective February 20, 2026 at 12:24:59.754 UTC. Its only advertised event was `result`, at USD 0.0027 Free, 0.0023 Bronze, 0.0019 Silver, and 0.0015 Gold. The highest rate and minimum cap are both USD 0.0027. Ten delivered results at the Free rate would cost USD 0.027 in result events. The shared reserve still uses live affordability and `maxTotalChargeUsd`. Unexpected charge events and input outside the reviewed profile Reels mode block execution. [Public Actor metadata](https://api.apify.com/v2/actors/apify~instagram-scraper) · [Actor pricing](https://apify.com/apify/instagram-scraper/pricing) · [Provider run options](https://docs.apify.com/api/v2/actors-runs-post)

For an optional live test after reviewing diagnostics, use one result first.

```sh
APIFY_INSTAGRAM_CREATOR_ACTOR=apify/instagram-scraper uv run --locked food-discovery collect --source instagram --creator foodreviewsnearme --limit 1
```

### Instagram output and existing-run inspection

The Hashtag Scraper keeps its existing output contract. The Reel Scraper also documents top-level `id`, `shortCode`, `url`, `type`, `productType`, `caption`, `ownerUsername`, `ownerId`, and `timestamp`. The creator adapter accepts its numeric post `pk` as a fallback when `id` is absent or unusable. A missing permalink can be built from a documented shortcode when the record explicitly identifies clips. A `/p/` link still requires `productType=clips`. Only the top-level stable owner ID can establish creator attribution. Captions, display names, and optional parent profile metadata do not supply identity. [Reel Scraper output schema](https://apify.com/apify/instagram-reel-scraper/output-schema) · [Hashtag Scraper output schema](https://apify.com/apify/instagram-hashtag-scraper/output-schema)

Creator collection reports counts and safe item references for provider errors, missing IDs or permalinks, unsupported types, malformed or unavailable records, and missing or mismatched owner IDs. A mixed-owner response is withheld. An all-invalid dataset returns a failing exit status even if the Actor succeeded. Confirmed charges still settle against the original reservation.

```sh
uv run --locked food-discovery debug-apify --run-id MJdnFSduhS42ZqsYp --inspect-results
```

The completed run contained one `no_items` error object and no Reels. Both URL fields used the numeric input as an Instagram profile path, and all 11 provider request-error messages had a blocked marker. This establishes the failed request and the reason for rejecting its result. It does not establish that the account is private or that every numeric ID will fail. No content from this run can be recovered.

Result inspection reads an existing dataset without modifying local files, settling the ledger, or starting an Actor. It shows field names and safe error details without printing raw payloads or media links. Post-run dataset access can incur standard Apify platform usage. [Apify storage charges](https://docs.apify.com/actors/store)

### Cost, quota and recovery

Instagram Reel Scraper and TikTok Scraper share the same monthly ledger with all Apify keyword and hashtag modes. The application defaults remain USD 5 per month and USD 0.25 per run. Current Actor metadata is checked before creating a reservation. The application requires reviewed pay-per-event billing with included run-time platform usage, a recognized set of billing events and a permitted cap meeting the Actor's minimum. Apify receives that cap as `maxTotalChargeUsd`. A failed pricing or balance check blocks dispatch. Post-run dataset reads are subject to Apify's standard platform usage, separately from the Actor's run-charge cap. The creator path bounds dataset reads to the requested size. [Apify billing](https://docs.apify.com/actors/store) · [Apify run options](https://docs.apify.com/api/v2/actors-runs-post).

The Instagram Reel Scraper lists USD 1.00–2.60 per 1,000 reels depending on plan. TikTok lists USD 1.70–3.70 per 1,000 results depending on plan, with possible startup costs. These rates are estimates for result events. The application checks each Actor's actual minimum separately. The verified Instagram Reel Scraper minimum of USD 0.0073 fits the default USD 0.25 cap. TikTok’s verified USD 0.50 minimum exceeds it. See the [read-only Apify diagnostics](social_collection.md#read-only-apify-diagnostics) for current event details and run billing. [Instagram Reel Scraper pricing](https://apify.com/apify/instagram-reel-scraper/pricing) · [TikTok Scraper pricing](https://apify.com/clockworks/tiktok-scraper/pricing).

YouTube uses at most three read units per creator check, drawing on the repository's existing local API usage ledger. The ledger tracks the YouTube read and search buckets separately and resets at midnight Pacific time. Google enforces the actual project quotas, which include activity outside this application. [YouTube quota calculator](https://developers.google.com/youtube/data/determine_quota_cost).

After an ambiguous Apify dispatch or interrupted dataset fetch, use the same reservation. Supply `--run-id` only when attaching the original provider run to an unverified dispatch. Collection recovery uses the original reservation, Actor, and saved input even after the configured Actor changes. It can reprocess valid records from a completed dataset and deduplicates any data already saved. Legacy reservations can use the original single numeric selector as the expected stable ID. Recovery does not reserve funds or dispatch another Actor. A monitoring checkpoint that failed to commit can advance on the next successful monitoring check.

```sh
uv run --locked food-discovery collect --source instagram --resume RESERVATION
uv run --locked food-discovery collect --source instagram --resume RESERVATION --run-id RUN_ID
```

## Incremental monitoring

```sh
uv run --locked food-discovery monitor-creators --dry-run
uv run --locked food-discovery monitor-creators --source instagram --dry-run
uv run --locked food-discovery monitor-creators --source instagram --max-creators 3 --limit-per-creator 5
uv run --locked food-discovery monitor-creators --source instagram --creator 72528588620 --limit-per-creator 5
```

Monitoring runs on demand. Defaults are three profiles and five results per profile. The least recently attempted enabled profiles are selected first. A live invocation checks full-plan affordability against fresh account data and verifies budgets again through the ordinary provider reservation path before dispatching each Actor. Dry runs show the planned maximum Actor charges and cached available funds. The report includes attempted, successful, skipped and failed profiles, content counts and available billing data.

`data/creators/monitoring.json` stores per-profile attempts, last successful check, newest observed timestamp and the last outcome and counters. Stable content IDs in the existing raw artifact prevent duplicates. Explicit collection includes pinned posts. Monitoring sends `skipPinnedPosts=true` for the dedicated Instagram Reel Scraper and `excludePinnedPosts=true` for TikTok. The general Instagram Scraper documents pinned exclusion for Posts mode, so its Reels input omits that flag. The application filters any results marked pinned and reports incomplete coverage because those results can still consume paid slots. Neither option is listed as a paid event in the reviewed Actor metadata. TikTok retains `profileSorting=latest` and leaves the separate paid search sorting and date filters inactive. If an Actor still returns a pinned record during monitoring, it is filtered, cannot change the publication checkpoint, and the report flags possibly incomplete coverage. Unpinned items are accepted by stable ID even when their publication dates precede the checkpoint. It uses bounded recent windows instead of timestamp watermarks. A full or provider-truncated window may leave older content undiscovered. Local deduplication occurs after results are returned and has no effect on provider event charges. Complete empty or duplicate-only responses count as successful checks. Incomplete windows retain their raw results and leave the previous success and publication checkpoints in place. Invalid responses, failed persistence, access failures and unresolved runs preserve the previous successful checkpoint.

To preview a single existing Instagram profile, manually add a creator entry with an internal ID, display name, and one profile containing its verified `source`, string `author_id`, `username` and `monitoring_enabled: true`. Leave other profiles disabled. An explicit exclusion always wins. With the example Instagram profile from this guide, validate the inventory and preview with:

```sh
uv run --locked food-discovery validate
APIFY_INSTAGRAM_CREATOR_ACTOR=apify/instagram-scraper uv run --locked food-discovery monitor-creators --source instagram --creator foodreviewsnearme --max-creators 1 --limit-per-creator 5 --dry-run
```

## Process the existing TikTok backlog

These commands use existing raw TikTok artifacts. Incremental extraction selects relevant or uncertain items that lack a successful extraction. If a later Instagram collection succeeds, also run the same three source-specific commands with `--source instagram` before the shared stages.

```sh
uv run --locked food-discovery process --source tiktok
uv run --locked food-discovery extract --source tiktok
uv run --locked food-discovery map --source tiktok
uv run --locked food-discovery resolve
uv run --locked food-discovery enrich --provider google_places
uv run --locked food-discovery discover-creators
uv run --locked food-discovery resolve-creators
uv run --locked food-discovery build-batch
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
```

Extraction and enrichment in this sequence can use their configured providers. After validating the manifest and confirming the intended database target, run the PostgreSQL import and verification commands below.

## PostgreSQL

Migration `002_creator_identity.sql` adds `creators` and `creator_profiles`. The link table references `content_authors` through its existing composite platform key. Content relationships and seller identities use their existing schema. `build-batch` includes an optional `verified_creators` snapshot from the manual inventory. A dry run validates and counts the snapshot. An import links verified profiles to imported author rows and reports verified profiles awaiting an author row. It rejects conflicting assignments and preserves previous associations when a verified profile or the whole snapshot is omitted. Keep previously applied migrations intact.

Existing manifests without verified creator identities can import using migration 001 alone. Apply migration 002 before importing a manifest with verified creators or running the creator verification SQL. The migration includes its own `BEGIN` and `COMMIT`. Use the existing disposable PostgreSQL setup in [Local PostgreSQL import](postgresql_import.md) for testing. On an existing database, after explicitly selecting the intended PostgreSQL 17 target and reviewing its migration state, apply version 002 once. A fresh database requires versions 001 and 002 in order.

```sh
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f migrations/002_creator_identity.sql
uv run --locked food-discovery build-batch
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
uv run --locked food-discovery import-db --input data/batches/current.json --preserve-existing
psql "$DATABASE_URL" -X -v ON_ERROR_STOP=1 -f sql/verify_creators.sql
```

The read-only verification script reports platform profiles, confirmed identities and verified associations, unmatched profiles, content and seller coverage by platform and creator, creator-to-seller evidence, food observations, and any duplicate or orphaned links. Live smoke testing remains necessary for actual Actor billing metadata, public profile access, result shapes, settlement timing and Google project quota.

## Offline verification of the local dataset

| Source | Content | Platform profiles |
| --- | ---: | ---: |
| Instagram | 9 | 8 |
| TikTok | 10 | 9 |
| YouTube | 16 | 10 |
| **Total** | **35** | **27** |

All 35 records had stable author IDs. Existing extraction and mapping covered 35 records, including 15 with review or recommendation evidence. The profiles account for 45 seller mentions, 43 resolved mentions and two explicitly unresolved mentions. The seller resolver contains 36 distinct seller groups. The automatic distribution was four `food_influencer` and 23 `unknown`. YouTube's TwoTaste had four content records and 16 distinct resolved sellers. YouTube's FoodReviewsNearMe had four records and five distinct resolved sellers. The Instagram and TikTok profiles named `foodreviewsnearme` each had two records and two distinct resolved sellers.

| Potential pair | Evidence |
| --- | --- |
| Instagram `12098224159` and YouTube `UCs0blMflhhRf9X0I_jtNvCg` | Similar public display names |
| Instagram `72528588620` and TikTok `7467391281077945349` | Shared `foodreviewsnearme` handle and similar public display names |
| Instagram `72528588620` and YouTube `UCcU3zWSm0Om03Pmi_RTg-ZQ` | Similar public display names |
| TikTok `6754871495731872773` and YouTube `UCX8ePV8ipHsykD1XVHT3sJQ` | Similar public display names |
| TikTok `7467391281077945349` and YouTube `UCcU3zWSm0Om03Pmi_RTg-ZQ` | Similar public display names |

The initially empty manual inventory yielded zero confirmed identities, zero verified associations, zero conflicts and zero monitoring opt-ins.

## Implementation map

| Phase | New code and functions | Existing code reused or changed |
| --- | --- | --- |
| 13G.1 | `discovery/creator_inventory.py` adds `discover`, `validate_manual` and profile evidence helpers. The empty creator inventory is versioned with the other manual inventories. | `inventory_loader.py`, `inventory_validator.py` and `cli.py` load and expose creator data. Discovery reuses atomic JSON writes and the seller resolution evidence join. |
| 13G.2 | `classification/creator_classifier.py` adds `classify_creator`. | The CLI displays evidence and distribution and applies the current manual classification to listings. |
| 13G.3 | `discovery/creator_identity.py` adds `resolve_creators` and `matching_evidence`. Migration 002 and `sql/verify_creators.sql` add and verify database support. | `database/current_batch.py`, `import_artifacts.py` and `importer.py` implement verified snapshots, preview, and `import_verified_creators`. These reuse the transactional batch import and author rows. |
| 13G.4 | `pipelines/creator_collection.py` adds `creator_plan`, `collect_creator` and `resume_creator`. | `collectors/apify.py` adds creator reservation continuity and dataset bounds. `social_media/youtube.py` adds `list_items`, `channel_uploads` and `merge_videos`. The existing CLI, source configuration, API usage ledger, YouTube collection pipeline, standardizer and shared raw merge are extended. |
| 13G.5 | `pipelines/creator_monitoring.py` adds `monitor_creators` and `monitor_plan`. | Monitoring reuses creator collection, raw identity deduplication and atomic writes. Apify adds `current_funds` for fresh shared-plan affordability and reporting. |

Tests are in `test_creators.py`, `test_creator_collection.py`, `test_creator_monitoring.py` and the existing `test_database_import.py`. The project guide, inventory README, social collection guide and PostgreSQL import guide link to this workflow. `.gitignore` excludes generated creator artifacts.

## Duplicate-review decisions

Run `uv run --locked food-discovery review-duplicates --json` to inspect the
source IDs and evidence behind each suggested pair. Verify the actual posts
before recording a decision. Store confirmed groups in
`inventory/review_groups.json` using an array of
`{"id":"review-id","members":[{"source":"instagram","source_id":"..."},{"source":"tiktok","source_id":"..."}],"evidence":"Why these posts contain the same underlying review"}`
objects. Store reviewed independent pairs in `inventory/independent_reviews.json`
using the same `members` and `evidence` fields. Preserve the original platform
posts and source evidence. Verified duplicate groups affect review counts
independently of manual creator identity associations.

Structured provider tags are visible in offline quality output and migrate
into `source_account_mentions` on import. A provider-supplied username and
display name describe a tagged account. Ownership, featured-seller status and
branch association require separate evidence.
