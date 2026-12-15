"""Optional anonymous metadata lookup for an explicit public Instagram Reel."""

from datetime import UTC
from importlib import import_module
import re

from food_discovery.collectors.social_media import instagram
from food_discovery.storage.social_raw import merge_records, string_id


def request_url(url, *, hashtag=None, query=None, limit=None):
    if hashtag is not None:
        raise ValueError("Instaloader hashtag collection requires Instagram authentication. Use an explicit public Reel URL.")
    if query is not None:
        raise ValueError("Instaloader does not support keyword discovery. Use an explicit public Reel URL.")
    link = instagram.public_url(url)
    if not link or link[0] not in {"reel", "reels"}:
        raise ValueError("Instaloader requires a full public Instagram /reel/ URL.")
    if limit is not None and limit != 1:
        raise ValueError("A Reel URL selects one post. Omit --limit or use 1.")
    return f"https://www.instagram.com/reel/{link[1]}/", link[1]


def retrieve(url, shortcode):
    try:
        library = import_module("instaloader")
    except ImportError:
        raise ValueError("Instaloader is unavailable. Install it with uv sync --locked --extra instaloader.") from None

    errors = library.exceptions
    try:
        with library.Instaloader(quiet=True, max_connection_attempts=1, request_timeout=15,
                                 fatal_status_codes=[401, 403, 429], iphone_support=False) as loader:
            post = library.Post.from_shortcode(loader.context, shortcode)
            if post is None or post.shortcode != shortcode or post.is_video is not True:
                raise ValueError("Instaloader returned no matching Reel video metadata.")
            if post.owner_profile.is_private:
                raise ValueError("Instagram restricts this Reel to a private profile.")
            if not string_id(post.mediaid):
                raise ValueError("Instaloader returned an invalid media ID.")
            return {
                "id": string_id(post.mediaid), "shortCode": shortcode, "url": url, "type": "Video",
                "caption": post.caption, "ownerUsername": post.owner_username, "ownerId": string_id(post.owner_id),
                "timestamp": post.date_utc.replace(tzinfo=UTC).isoformat() if post.date_utc else None,
                "displayUrl": post.url, "hashtags": post.caption_hashtags, "mentions": post.caption_mentions,
                "likesCount": post.likes, "commentsCount": post.comments,
            }
    except errors.LoginRequiredException:
        raise ValueError("Instagram requires authentication for this Reel. This collector uses public access.") from None
    except errors.QueryReturnedNotFoundException:
        raise ValueError("Instagram could not find this Reel.") from None
    except errors.TooManyRequestsException:
        raise ValueError("Instagram rate-limited the Instaloader request.") from None
    except errors.AbortDownloadException as exc:
        if re.search(r"\b429\b", str(exc)):
            raise ValueError("Instagram rate-limited the Instaloader request.") from None
        raise ValueError("Instagram denied access or requires authentication for this Reel.") from None
    except errors.PrivateProfileNotFollowedException:
        raise ValueError("Instagram restricts access to this Reel.") from None
    except (errors.InstaloaderException, OSError):
        raise ValueError("Instaloader could not retrieve Reel metadata from Instagram.") from None
    except (AttributeError, KeyError, TypeError):
        raise ValueError("Instaloader returned malformed Reel metadata.") from None


def standardize(record):
    row = instagram.standardize_reel(record)
    if row is not None:
        row["provider"] = "instaloader"
    return row


def collect(url, *, hashtag=None, query=None, limit=None, dry_run=False):
    url, shortcode = request_url(url, hashtag=hashtag, query=query, limit=limit)
    print(f"Source instagram | provider instaloader | public Reel {url}")
    if dry_run:
        return 0
    record = retrieve(url, shortcode)
    counts = merge_records(instagram.RAW_PATH, "instagram", [record], standardize, instagram.aliases,
                           dict(method="url", query=url))
    print("New {new} | existing {existing} | invalid {invalid} | total stored {total}".format(**counts))
    return int(not counts["valid"])
