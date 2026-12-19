"""Local reservations cover only requests made through this ledger."""
import fcntl
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

USAGE_PATH = Path("data/usage/api_usage.json")
API_LIMITS = {"google_places": {
    "text_search_pro": {"period": "monthly", "free_limit": 5000, "limit": 4500},
    "place_details_essentials": {"period": "monthly", "free_limit": 10000, "limit": 9000},
    "place_details_pro": {"period": "monthly", "free_limit": 5000, "limit": 4500},
    "place_details_enterprise": {"period": "monthly", "free_limit": 1000, "limit": 900},
    "place_details_enterprise_atmosphere": {"period": "monthly", "free_limit": 1000, "limit": 900},
}}
API_LIMITS.update({
    "youtube": {
        "read": {"period": "daily", "free_limit": 10000, "limit": 10000},
        "search": {"period": "daily", "free_limit": 100, "limit": 100},
    },
    "foursquare": {"pro": {"period": "rolling32d", "free_limit": 500, "limit": 450}},
    "geoapify": {"credits": {"period": "rolling25h", "free_limit": 3000, "limit": 2700}},
})
WINDOWS = {"rolling32d": timedelta(days=32), "rolling25h": timedelta(hours=25)}
HOUR = "%Y-%m-%dT%HZ"
PERIOD_FORMAT = {"monthly": "%Y-%m", "daily": "%Y-%m-%d", **dict.fromkeys(WINDOWS, HOUR)}


@contextmanager
def exclusive_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sibling: atomic replacement changes the JSON file's inode.
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as file:
        temp = Path(file.name)
        try:
            json.dump(data, file, indent=4, ensure_ascii=False)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def settings(provider, operation):
    try:
        return API_LIMITS[provider][operation]
    except KeyError:
        raise ValueError(f"Unknown API operation: {provider}/{operation}") from None


def validate_usage(usage):
    try:
        for provider, periods in usage.items():
            if provider not in API_LIMITS:
                raise ValueError
            for key, counts in periods.items():
                if not counts:
                    raise ValueError
                for operation, count in counts.items():
                    fmt = PERIOD_FORMAT[settings(provider, operation)["period"]]
                    if datetime.strptime(key, fmt).strftime(fmt) != key:
                        raise ValueError
                    if type(count) is not int or count < 0:
                        raise ValueError
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f"Invalid usage ledger: {USAGE_PATH}") from None


def unique_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"Duplicate key in usage ledger: {USAGE_PATH}")
        values[key] = value
    return values


def load_usage():
    try:
        usage = json.loads(USAGE_PATH.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except FileNotFoundError:
        return {}
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError(f"Unreadable usage ledger: {USAGE_PATH}") from None
    validate_usage(usage)
    return usage


def save_usage(usage):
    validate_usage(usage)
    write_json_atomic(USAGE_PATH, usage)


def get_period_key(period):
    if period not in PERIOD_FORMAT:
        raise ValueError(f"Unknown billing period: {period}")
    zone = UTC if period in WINDOWS else ZoneInfo("America/Los_Angeles")
    return datetime.now(zone).strftime(PERIOD_FORMAT[period])


def period_usage(usage, provider, operation):
    """Return the write bucket and total covered by the provider's conservative window."""
    period = settings(provider, operation)["period"]
    counts = usage.get(provider, {})
    if period in WINDOWS:
        now = datetime.now(UTC)
        oldest = (now - WINDOWS[period]).strftime(HOUR)
        used = sum(row.get(operation, 0) for key, row in counts.items() if key >= oldest)
        return now.strftime(HOUR), used
    key = get_period_key(period)
    return key, counts.get(key, {}).get(operation, 0)


def get_usage(provider, operation):
    return period_usage(load_usage(), provider, operation)[1]


def get_remaining_usage(provider, operation):
    return max(0, settings(provider, operation)["limit"] - get_usage(provider, operation))


def reserve_usage(provider, operation, units=1):
    config = settings(provider, operation)
    if type(units) is not int or units <= 0:
        raise ValueError("Reservation units must be a positive integer")
    with exclusive_lock(USAGE_PATH):
        usage = load_usage()
        period, used = period_usage(usage, provider, operation)
        counts = usage.setdefault(provider, {}).setdefault(period, {})
        if used + units > config["limit"]:
            return False
        counts[operation] = counts.get(operation, 0) + units
        save_usage(usage)
        return True


def print_usage_report():
    with exclusive_lock(USAGE_PATH):
        usage = load_usage()
        if not USAGE_PATH.exists():
            save_usage(usage)
    for provider, operations in API_LIMITS.items():
        for op, config in operations.items():
            period, used = period_usage(usage, provider, op)
            if config["period"] in WINDOWS:
                period = config["period"]
            limit = config["limit"]
            print(f"{provider} {period} {op}: used {used}, free {config['free_limit']}, "
                  f"cutoff {limit}, remaining {max(0, limit - used)} "
                  f"({'credits' if op == 'credits' else 'requests'})")
