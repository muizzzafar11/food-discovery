# Social metadata collection

The application supports YouTube through the YouTube Data API and uses Apify by default for Instagram and TikTok. Optional providers are disabled unless explicitly enabled. The existing `run` command continues to collect through YouTube. Explicitly collect one social query at a time.

| Source | Provider | Hashtag | Keyword | Explicit URL |
| --- | --- | --- | --- | --- |
| YouTube | `youtube` | — | Existing inventory search via `generate`/`run` | — |
| Instagram | `apify` | Yes | Yes | — |
| Instagram | `instaloader` | Requires authentication outside this integration | — | Public Reel |
| TikTok | `apify` | Yes | Videos only | Public video |
| TikTok | `tiktokapi` | — | — | Public video |

Run commands from the repository root. Copy any missing settings from [.env.example](../.env.example) into your local `.env`. Use an Apify token authorized to access account limits, Actor runs, and run storage. Both Apify sources use the same token and budget ledger. The optional providers have no direct provider fee and depend on platform access.

```sh
uv run --locked food-discovery social-config
uv run --locked food-discovery usage --provider apify --cached
uv run --locked food-discovery generate --source instagram --mode broad
uv run --locked food-discovery collect --source instagram --hashtag ottawafood --limit 10 --dry-run
uv run --locked food-discovery collect --source tiktok --hashtag ottawafood --limit 10 --dry-run
uv run --locked food-discovery collect --source tiktok --query "shawarma Ottawa" --limit 10 --dry-run
```

Dry runs make zero network calls, write no files and create no reservations. A cached balance is stale and authorizes USD 0 in new spending. For an already installed environment, `uv run --locked --offline --no-sync` also keeps uv offline.

## Apify discovery and first TikTok run

[Instagram Hashtag Scraper](https://apify.com/apify/instagram-hashtag-scraper/input-schema) takes a single entry in `hashtags` and sets `keywordSearch: true` for phrases. The app requests `resultsType: "reels"` and uses `resultsLimit`. Reel classification requires clips metadata or a Reel permalink.

[Clockworks TikTok Scraper](https://apify.com/clockworks/tiktok-scraper/input-schema) takes a single `hashtags` entry, a single `searchQueries` entry with `searchSection: "/video"`, or one `postURLs` entry. It uses `resultsPerPage` and defaults to 10 for discovery. The app leaves paid filters off and explicitly disables media downloads, comments, follower datasets, subtitles, transcription and AI add-ons. See the [TikTok output schema](https://apify.com/clockworks/tiktok-scraper/output-schema) and [pricing](https://apify.com/clockworks/tiktok-scraper/pricing).

The reviewed public Clockworks metadata declared a **USD 0.50 minimum accepted cap**, a possible USD 0.001 Actor start event, and pay-per-event pricing with included platform costs. The default local **USD 0.25** ceiling therefore blocks this Actor before dispatch. The application rechecks current provider pricing before each new run and fails closed on unknown billing events or an incompatible model. [Public Actor metadata](https://api.apify.com/v2/actors/clockworks~tiktok-scraper)

When you intend to authorize a USD 0.50 cap for the first run and have verified enough shared budget, use a one-command override. This is the maximum spend authorized for that run. The estimated result charge for 10 videos is lower and actual billing depends on the run.

```sh
uv run --locked food-discovery usage --provider apify
APIFY_MAX_RUN_COST_USD=0.50 uv run --locked food-discovery collect --source tiktok --hashtag ottawafood --limit 10
```

## Shared budget and reconciliation

The defaults are USD 5.00 per billing cycle, USD 0.25 per run and an 80% warning threshold. A file lock and atomic ledger writes coordinate Instagram and TikTok. The app verifies current provider usage and the active pricing model, reserves the lower of remaining funds and the configured cap, and passes that amount as `maxTotalChargeUsd` on the asynchronous POST. [Get user limits](https://docs.apify.com/api/v2/users-me-limits-get) · [Run Actor](https://docs.apify.com/api/v2/actors-runs-post)

A confirmed charge replaces the reservation, freeing the unused portion. The old ledger stored confirmed charges as unposted but had no automatic check to release their holds once billing caught up. The upgraded sync reads identified settled runs. A hold can clear when all charged event counts are accounted for, the event costs exactly explain the stored charge, the terminal run finished in the original cycle, and a subsequent account read supports the current-cycle total. An aggregate increase or a matching amount alone cannot attribute a charge. Missing, partial, mismatched or cross-cycle evidence keeps the hold conservative. Previously posted charges fall out of the budget at rollover, whereas unresolved reservations and unsupported settlements carry forward. [Get Actor run](https://docs.apify.com/api/v2/actor-run-get)

Existing ledger files need no conversion. Regular `usage --provider apify` reads live billing and atomically updates verified entries. `usage --provider apify --cached` is a read-only offline preview. The report distinguishes reservations, confirmed charges, holds awaiting evidence and the amount currently permitted. External spending can occur outside this ledger. Preserve unverified entries while checking the run in Apify Console.

A timeout or ambiguous POST response preserves the reservation and never launches another Actor automatically. The reservation key is printed before dispatch. Resume the same run to retrieve paginated results or recheck final charges, including charges for failed or aborted runs.

```sh
uv run --locked food-discovery collect --source tiktok --resume RESERVATION_KEY
uv run --locked food-discovery collect --source tiktok --resume RESERVATION_KEY --run-id ORIGINAL_APIFY_RUN_ID
```

Use `--source instagram` for an Instagram reservation. The second form is for cases where the app never received the run ID. Confirm the original run in Apify Console. The application checks the Actor, dispatch window, cap and original input when associating that ID. Recovery depends on run and dataset retention. [Dataset pagination](https://docs.apify.com/api/v2/dataset-items-get)

## Optional providers and switching

Install the extra only for a provider you plan to use. Switching one platform is independent of the other.

```sh
uv sync --locked --extra instaloader
INSTAGRAM_PROVIDER=instaloader INSTALOADER_ENABLED=true uv run --locked food-discovery collect \
  --source instagram --url 'https://www.instagram.com/reel/EXAMPLE/' --dry-run

uv sync --locked --extra tiktokapi
uv run --locked --extra tiktokapi playwright install chromium
TIKTOK_PROVIDER=tiktokapi TIKTOKAPI_ENABLED=true uv run --locked food-discovery collect \
  --source tiktok --url 'https://www.tiktok.com/@creator/video/123456789' --dry-run
```

Use a real public Reel or video URL when ready to try live. Instaloader uses `Post.from_shortcode` for the supplied Reel and stops on login requirements, access denial or rate limiting. The app uses no personal sessions. [Instaloader Python module](https://instaloader.github.io/as-module.html) · [Instaloader exceptions](https://instaloader.github.io/module/exceptions.html)

The TikTokApi integration reads the initial public HTML for an explicit video and passes the embedded video item to the library’s data constructor. A fresh Playwright context blocks scripts, media and unrelated requests, and closes its browser resources on exit. Upstream hashtag discovery relies on a signed session, and upstream keyword search targets users. The application’s public mode leaves both disabled and uses a plain browser context because the upstream default session uses stealth and reads session cookies. Public URL access depends on what TikTok serves anonymously. [TikTokApi video interface](https://github.com/davidteather/TikTok-Api/blob/v7.3.6/TikTokApi/api/video.py) · [TikTokApi session implementation](https://github.com/davidteather/TikTok-Api/blob/v7.3.6/TikTokApi/tiktok.py)

`SOCIAL_AUTO_FALLBACK=false` is the default. When set to `true`, an explicit TikTok URL can use TikTokApi once after a verified Apify affordability failure before Actor creation, provided TikTokApi and its packages are explicitly enabled and available. It preserves the URL and announces the fallback. A hashtag or keyword request has no equivalent alternative here. Credential, access, platform, and ambiguous or already-started run failures stop without fallback. Nothing switches from an alternative provider to paid Apify.

## Storage and downstream processing

Instagram and TikTok metadata are written to separate files, `data/raw/instagram.json` and `data/raw/tiktok.json`. The top-level envelope stores the source, collection timestamp, and `videos`. Entries include the platform and provider, string media ID, canonical public permalink, optional publication date, author, caption and thumbnail URL. The `collection` object carries the query and method, plus Actor and run IDs for Apify. The `raw` object retains permitted provider metadata such as tags, location and engagement counts. Credential fields and signed query information are excluded where detected. The merge keeps the first stored copy and provenance, so a later result cannot overwrite richer existing fields. Instagram also checks its Reel shortcode for duplicates. The database scopes each media ID to its platform.

TikTok uses `content_type: "video"`, with `text` as the description, `authorMeta` for author details, and `createTimeISO` or `createTime` for UTC publication time when available. A geotag can supply a location hint, while the discovery query supplies no location evidence. Short or missing captions can remain uncertain for later work.

The downstream pipeline is source-aware. These commands are separate from collection and should be run deliberately. Extraction uses its own configured Codex CLI settings. Resolution combines mapped sources. If an old enrichment snapshot exists, refresh it deliberately after resolution before generating a batch that includes it. See the [AI extraction documentation](ai_extraction.md) and [PostgreSQL workflow](postgresql_import.md).

```sh
uv run --locked food-discovery process --source tiktok
uv run --locked food-discovery extract --source tiktok
uv run --locked food-discovery map --source tiktok
uv run --locked food-discovery resolve
uv run --locked food-discovery build-batch
uv run --locked food-discovery import-db --input data/batches/current.json --dry-run
```
