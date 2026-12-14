"""Shared credential gates, per-run request accounting and redacted HTTP errors."""

import logging
import os
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from food_discovery.core.api_usage import reserve_usage

activity = ContextVar("places_activity", default=None)


@contextmanager
def count_requests():
    counts = Counter()
    token = activity.set(counts)
    try:
        yield counts
    finally:
        activity.reset(token)


def record_request(provider, operation, units=1):
    counts = activity.get()
    if counts is not None:
        counts[provider, operation] += 1
        counts[provider, "units"] += units


class PlacesError(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind

    @property
    def stop_run(self):
        return self.kind in {"disabled", "missing_key", "authentication", "billing",
                             "rate_limit", "local_quota", "quota"}


def credential(provider):
    key_var = f"{provider.upper()}_API_KEY"
    key = os.getenv(key_var, "").strip()
    if not key:
        raise PlacesError("missing_key", f"Set {key_var} before querying {provider}")
    if provider != "google_places":
        flag = f"{provider.upper()}_ENABLED"
        if os.getenv(flag, "").lower() != "true":
            raise PlacesError("disabled", f"Confirm your plan and usage terms, then set {flag}=true")
    return key


def safe_http_log(record):
    """Suppress HTTPX's INFO request line for Geoapify because the URL includes a key."""
    return "api.geoapify.com" not in record.getMessage()


logging.getLogger("httpx").addFilter(safe_http_log)


def get_json(provider, bucket, operation, url, *, params, headers=None):
    """Reserve one unit for a bounded GET. Never expose response bodies or credential-bearing URLs."""
    if not reserve_usage(provider, bucket):
        raise PlacesError("local_quota", f"Local cutoff reached for {provider}/{bucket}")
    record_request(provider, operation)
    try:
        response = httpx.request("GET", url, params=params, headers=headers, timeout=20)
    except httpx.TimeoutException:
        raise PlacesError("timeout", f"{provider} request timed out") from None
    except httpx.RequestError:
        raise PlacesError("network", f"{provider} network failure") from None
    if not response.is_success:
        code = response.status_code
        kind = {401: "authentication", 403: "billing", 402: "billing", 429: "rate_limit"}.get(
            code, "server" if code >= 500 else "invalid_request")
        if code in {403, 429} and "quota" in response.text.lower():
            kind = "quota"
        raise PlacesError(kind, f"{provider} {kind} (HTTP {code})")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise PlacesError("malformed", f"Invalid {provider} response")
    return data
