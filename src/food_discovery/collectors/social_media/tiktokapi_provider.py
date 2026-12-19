"""Optional TikTokApi parsing of a public video's document metadata."""

import asyncio
from importlib import import_module
import json
import logging

from food_discovery.collectors.social_media import tiktok
from food_discovery.storage.social_raw import merge_records, optional_text, permitted_metadata, string_id


def request_url(url, *, hashtag=None, query=None, limit=None):
    if hashtag is not None or query is not None:
        raise ValueError("TikTokApi in public metadata mode supports explicit video URLs only.")
    canonical = tiktok.public_url(url)
    if canonical is None:
        raise ValueError("Provide a full public TikTok /@creator/video/ID URL.")
    if limit is not None and limit != 1:
        raise ValueError("A video URL selects one post. Omit --limit or use 1.")
    return canonical


def video_item(document, video_id, *, universal):
    try:
        data = json.loads(document)
        if universal:
            detail = data["__DEFAULT_SCOPE__"]["webapp.video-detail"]
            if detail.get("statusCode", 0) != 0:
                raise ValueError("TikTok reports this video is missing or access-restricted.")
            item = detail["itemInfo"]["itemStruct"]
        else:
            item = data["ItemModule"][video_id]
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        raise ValueError("TikTok returned invalid or missing video metadata.") from None
    if not isinstance(item, dict) or string_id(item.get("id")) != video_id:
        raise ValueError("TikTok returned video metadata that does not match the requested URL.")
    if item.get("privateItem") is True or item.get("secret") is True or item.get("isPrivate") is True:
        raise ValueError("TikTok marks this video as private or access-restricted.")
    author = item.get("author")
    if isinstance(author, dict) and author.get("privateAccount") is True:
        raise ValueError("TikTok marks this video creator as private.")
    return item


async def retrieve(url):
    try:
        library = import_module("TikTokApi")
        playwright = import_module("playwright.async_api")
    except ImportError:
        raise ValueError("TikTokApi is unavailable. Install it with uv sync --locked --extra tiktokapi.") from None

    async def public_document(route):
        # Allow the requested document only and verify the final URL before reading it.
        if route.request.is_navigation_request() and route.request.url == url:
            await route.continue_()
        else:
            await route.abort()

    video_id = url.rsplit("/", 1)[1]
    try:
        async with asyncio.timeout(45), playwright.async_playwright() as session:
            browser = await session.chromium.launch()
            try:
                context = await browser.new_context(java_script_enabled=False, service_workers="block")
                try:
                    await context.route("**/*", public_document)
                    page = await context.new_page()
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    if response is None:
                        raise ValueError("TikTok returned an empty video response.")
                    if response.status in (401, 403) or page.url != url:
                        raise ValueError("TikTok requires authentication or restricts access to this video.")
                    if response.status == 429:
                        raise ValueError("TikTok rate-limited the video lookup.")
                    if response.status == 404:
                        raise ValueError("TikTok could not find the requested video.")
                    if response.status != 200:
                        raise ValueError(f"TikTok video lookup failed (HTTP {response.status}).")
                    state = page.locator("script#__UNIVERSAL_DATA_FOR_REHYDRATION__")
                    universal = bool(await state.count())
                    if not universal:
                        state = page.locator("script#SIGI_STATE")
                    if not await state.count():
                        raise ValueError("TikTok returned no public video metadata. The page may require access.")
                    item = video_item(await state.first.text_content(timeout=2000), video_id, universal=universal)
                finally:
                    await asyncio.wait_for(context.close(), timeout=5)
            finally:
                await asyncio.wait_for(browser.close(), timeout=5)
        # Use only the library's data constructor. Its default discovery session
        # uses browser stealth and retrieves session cookies.
        permitted = permitted_metadata(item, tiktok.OMIT)
        try:
            return library.TikTokApi(logging_level=logging.CRITICAL).video(data=permitted).as_dict
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            # The library requires some optional video fields to build a full object.
            # The public item already has a verified video ID and can still be standardized.
            return permitted
    except (TimeoutError, playwright.TimeoutError):
        raise ValueError("TikTokApi public video lookup timed out.") from None
    except playwright.Error as exc:
        if "executable doesn't exist" in str(exc).lower():
            raise ValueError("TikTokApi needs Chromium. Run uv run --locked --extra tiktokapi playwright install chromium.") from None
        raise ValueError("TikTokApi could not open Chromium or load the public video page.") from None
    except (AttributeError, KeyError, TypeError, OSError, OverflowError):
        raise ValueError("TikTokApi returned malformed video metadata or a browser resource failed.") from None


def standardize(record, url):
    author = record.get("author")
    author = author if isinstance(author, dict) else {}
    media = record.get("video")
    media = media if isinstance(media, dict) else {}
    source_id = string_id(record.get("id"))
    if source_id is None or not url.endswith(f"/{source_id}"):
        return None
    return dict(source="tiktok", provider="tiktokapi", source_id=source_id, content_type="video", url=url, title=None,
                description=optional_text(record.get("desc")), author=optional_text(author.get("uniqueId")),
                author_id=string_id(author.get("id")), published_at=tiktok.published_at(None, record.get("createTime")),
                thumbnail_url=optional_text(media.get("cover")), location_name=None)


def collect(url, *, hashtag=None, query=None, limit=None, dry_run=False):
    url = request_url(url, hashtag=hashtag, query=query, limit=limit)
    print(f"Source tiktok | provider tiktokapi | public video {url}")
    if dry_run:
        return 0
    record = asyncio.run(retrieve(url))
    if not isinstance(record, dict):
        raise ValueError("TikTokApi returned no usable video metadata.")
    counts = merge_records(tiktok.RAW_PATH, "tiktok", [record], lambda item: standardize(item, url),
                           tiktok.aliases, dict(method="url", query=url), omit=tiktok.OMIT)
    print("New {new} | existing {existing} | invalid {invalid} | total stored {total}".format(**counts))
    if counts["valid"]:
        from food_discovery.pipelines.transcription_pipeline import auto_native
        auto_native("tiktok", [url.rsplit("/",1)[-1]])
    return int(not counts["valid"])
