"""Source identities and their allowed collection providers."""
from importlib.util import find_spec
import os
import re

PROVIDERS = {"youtube": ("youtube",), "instagram": ("apify", "instaloader"),
             "tiktok": ("apify", "tiktokapi")}


INSTAGRAM_REEL_ACTOR = "apify/instagram-reel-scraper"
INSTAGRAM_GENERAL_ACTOR = "apify/instagram-scraper"
INSTAGRAM_CREATOR_ACTORS = (INSTAGRAM_REEL_ACTOR, INSTAGRAM_GENERAL_ACTOR)


def instagram_creator_actor():
    actor = os.getenv("APIFY_INSTAGRAM_CREATOR_ACTOR", INSTAGRAM_REEL_ACTOR).strip()
    if actor not in INSTAGRAM_CREATOR_ACTORS:
        raise ValueError("APIFY_INSTAGRAM_CREATOR_ACTOR must be apify/instagram-reel-scraper or apify/instagram-scraper")
    return actor


def enabled(key, default=True):
    value = os.getenv(key, str(default)).strip().lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{key} must be true or false")
    return value == "true"


DEFAULT_LIMIT = 10


def discovery_term(hashtag, query, limit):
    if (hashtag is None) == (query is None):
        raise ValueError("Provide exactly one hashtag or keyword query")
    if type(limit) is not int or limit < 1:
        raise ValueError("--limit must be a positive integer")
    if query is not None:
        term = " ".join(query.split())
        if not term:
            raise ValueError("--query must contain a keyword")
        return "keyword", term
    term = hashtag.strip().removeprefix("#").lower()
    if not any(c.isalnum() for c in term) or not re.fullmatch(r"\w+", term):
        raise ValueError("--hashtag must be one hashtag containing letters or numbers")
    return "hashtag", term


def source_provider(source):
    if source not in PROVIDERS:
        raise ValueError("Unknown social source")
    choices = PROVIDERS[source]
    provider = os.getenv(f"{source.upper()}_PROVIDER", choices[0]).strip().lower()
    if provider not in choices:
        raise ValueError(f"Invalid provider for {source}")
    if not enabled(f"{source.upper()}_ENABLED"):
        raise ValueError(f"{source} collection disabled")
    if provider in {"instaloader", "tiktokapi"} and not enabled(provider.upper() + "_ENABLED", False):
        raise ValueError(f"{provider} is disabled. Set {provider.upper()}_ENABLED=true to select it.")
    if provider == "apify" and not enabled("APIFY_ENABLED"):
        raise ValueError("Apify disabled")
    return provider


def alternative_available(provider):
    modules = {"instaloader": ("instaloader",), "tiktokapi": ("TikTokApi", "playwright")}
    return all(find_spec(module) is not None for module in modules[provider])


def print_config():
    print(f"Automatic fallback: {'enabled' if enabled('SOCIAL_AUTO_FALLBACK', False) else 'disabled'}")
    for source, choices in PROVIDERS.items():
        configured = os.getenv(f"{source.upper()}_PROVIDER", choices[0]).strip().lower()
        selected = configured if configured in choices else "invalid"
        print(f"{source}: {'enabled' if enabled(source.upper() + '_ENABLED') else 'disabled'} | selected {selected}")
        if len(choices) == 1:
            print("  youtube: inventory keyword search and creator channel uploads")
            continue
        backup = choices[1]
        active = enabled(backup.upper() + "_ENABLED", False)
        installed = alternative_available(backup)
        methods = "hashtag, keyword and public video URL" if source == "tiktok" else "hashtag and keyword"
        print(f"  apify: {methods}, and public creator profiles")
        print(f"  {backup}: public {'Reel' if source == 'instagram' else 'video'} URL | "
              f"{'enabled' if active else 'disabled'} | optional packages {'available' if installed else 'missing'}")
    print(f"Instagram creator Actor: {instagram_creator_actor()}")
    print(f"Apify: {'enabled' if enabled('APIFY_ENABLED') else 'disabled'} | "
          f"token {'configured' if os.getenv('APIFY_API_TOKEN', '').strip() else 'missing'}")
    print("YouTube API key:", "configured" if os.getenv("YOUTUBE_API_KEY", "").strip() else "missing")
