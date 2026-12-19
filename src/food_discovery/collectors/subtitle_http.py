"""Bounded, credential-free access to native subtitle resources already in raw artifacts."""

import json
import logging
import re
from contextlib import contextmanager
from threading import get_ident
from urllib.parse import urljoin, urlsplit

import httpx

from food_discovery.preprocessing.subtitles import SubtitleError, subtitle_format

# Exact hosts present in the saved TikTok subtitleLinks, not a wildcard for other media hosts.
TIKTOK_SUBTITLE_HOSTS = {"v16m-webapp.tiktokcdn-us.com", "v16-webapp.tiktokcdn-eu.com"}
MAX_BYTES = 1024 * 1024
PROBE_BYTES = 4096
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(10, connect=5)
REDIRECTS = {301, 302, 303, 307, 308}
EXPIRY_CODES = {"expiredtoken", "requestexpired", "signatureexpired"}


def safe_subtitle_url(url):
    if (not isinstance(url, str) or not url.isascii()
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)
            or "\\" in url or "#" in url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in TIKTOK_SUBTITLE_HOSTS
                and parts.netloc.lower() in (parts.hostname, f"{parts.hostname}:443")
                and parts.path.startswith("/") and parts.path != "/")
    except ValueError:
        return False


def expired_response(response):
    if response.headers.get("x-amz-error-code", "").lower() in EXPIRY_CODES:
        return True
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return False
    probe = next(response.iter_bytes(chunk_size=PROBE_BYTES), b"")
    if match := re.search(rb"<Code>([a-zA-Z]+)</Code>", probe):
        return match[1].decode("ascii").lower() in EXPIRY_CODES
    try:
        body = json.loads(probe)
    except (ValueError, RecursionError):
        return False
    if isinstance(body, dict):
        error = body.get("error")
        values = [body.get(key) for key in ("code", "Code", "error", "errorCode")]
        if isinstance(error, dict):
            values.append(error.get("code"))
        return any(isinstance(value, str) and value.lower() in EXPIRY_CODES for value in values)
    return False


def check_status(response):
    status = response.status_code
    if status in (401, 403):
        raise SubtitleError("expired" if expired_response(response) else "access_denied")
    if status == 204:
        raise SubtitleError("empty_transcript")
    if status in (404, 410):
        raise SubtitleError("not_found")
    if status == 429:
        raise SubtitleError("rate_limited")
    if 500 <= status < 600:
        raise SubtitleError("server_error")
    if status != 200:
        raise SubtitleError("invalid_response")


def read_subtitle_body(response):
    size = response.headers.get("content-length")
    if size is not None:
        if not re.fullmatch(r"[0-9]{1,20}", size):
            raise SubtitleError("invalid_response")
        if int(size) > MAX_BYTES:
            raise SubtitleError("response_too_large")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise SubtitleError("unsupported_format")

    chunks = response.iter_bytes(chunk_size=PROBE_BYTES)
    first = next(chunks, b"")
    if not first:
        raise SubtitleError("empty_transcript")
    if len(first) > MAX_BYTES:
        raise SubtitleError("response_too_large")
    # Examine a bounded prefix even when the provider labels subtitles video/mp4.
    # Decline unknown bodies before reading beyond the probe.
    if any(byte < 32 and byte not in (9, 10, 13) for byte in first):
        raise SubtitleError("unsupported_format")
    prefix = first.decode("utf-8-sig", errors="replace").lstrip()
    media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if subtitle_format(prefix) is None:
        if prefix.startswith("<") or media_type in {"text/html", "application/xhtml+xml"} or "-->" in prefix:
            raise SubtitleError("invalid_response")
        raise SubtitleError("empty_transcript" if not prefix and len(first) < PROBE_BYTES else "unsupported_format")
    body = bytearray(first)
    for chunk in chunks:
        if len(body) + len(chunk) > MAX_BYTES:
            raise SubtitleError("response_too_large")
        body.extend(chunk)
    try:
        text = body.decode("utf-8-sig")
    except UnicodeError:
        raise SubtitleError("invalid_response") from None
    if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
        raise SubtitleError("unsupported_format")
    return text


@contextmanager
def hide_http_logs():
    """HTTPX request and HTTPCore debug logs can contain signed URLs or headers."""
    thread = get_ident()
    loggers = [logging.getLogger(name) for name in (
        "httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks",
    )]

    def other_threads(record):
        return record.thread != thread

    for logger in loggers:
        logger.addFilter(other_threads)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_threads)


@hide_http_logs()
def fetch_subtitle(client, url):
    if not safe_subtitle_url(url):
        raise SubtitleError("invalid_url")
    try:
        for hop in range(MAX_REDIRECTS + 1):
            # The client is dedicated to captions, and no Set-Cookie is carried forward.
            client.cookies.clear()
            with client.stream("GET", url, auth=None, follow_redirects=False, timeout=TIMEOUT,
                               headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code in REDIRECTS:
                    target = response.headers.get("location", "")
                    if (not target or any(char.isspace() or ord(char) < 32 for char in target)
                            or "\\" in target or hop == MAX_REDIRECTS):
                        raise SubtitleError("unsafe_redirect")
                    try:
                        url = urljoin(url, target)
                    except ValueError:
                        raise SubtitleError("unsafe_redirect") from None
                    if not safe_subtitle_url(url):
                        raise SubtitleError("unsafe_redirect")
                    continue
                check_status(response)
                return read_subtitle_body(response)
    except httpx.TimeoutException:
        raise SubtitleError("timeout") from None
    except (httpx.InvalidURL, ValueError) as exc:
        if isinstance(exc, SubtitleError):
            raise
        raise SubtitleError("invalid_url") from None
    except httpx.HTTPError:
        raise SubtitleError("network_error") from None
