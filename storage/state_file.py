import json
from pathlib import Path


VERSION = 10
LEGACY_LISTS = ("seen_ids", "legacy_seen", "legacy_fingerprints", "history")
DICT_KEYS = ("queue", "sent", "incidents", "events", "source_health", "observations",
             "http_cache", "runs", "counts", "admin")


def migrate(original):
    if isinstance(original, list):
        original = {"legacy_seen": original}
    if not isinstance(original, dict) or original.get("version") not in (None, 9, VERSION, "9", str(VERSION)):
        raise ValueError("Unsupported state schema")
    data = dict(original)
    data["version"] = VERSION
    data.setdefault("legacy_fingerprints", data.get("seen_fingerprints", []))
    for key in LEGACY_LISTS:
        if not isinstance(data.setdefault(key, []), list):
            raise ValueError(f"Invalid legacy state field {key}")
    if not isinstance(data.setdefault("stories", []), (dict, list)):
        raise ValueError("Invalid legacy story history")
    for key in DICT_KEYS:
        if not isinstance(data.setdefault(key, {}), dict):
            raise ValueError(f"Invalid state field {key}")
    if not isinstance(data.setdefault("decisions", []), list):
        raise ValueError("Invalid decision history")
    return data


def read_state(path, *, require_existing=False):
    if not Path(path).exists():
        if require_existing:
            raise ValueError("Production state is missing. Seed it with the latest V9 history.")
        return migrate({})
    with Path(path).open(encoding="utf-8-sig") as handle:
        original = json.load(handle)
    if require_existing and not original:
        raise ValueError("Production state is empty. Restore the latest authoritative history.")
    return migrate(original)
