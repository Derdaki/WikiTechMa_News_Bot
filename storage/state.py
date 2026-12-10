
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from filelock import FileLock

from classifiers.relevance import event_like
from config import TZ
from models import canonical_url, digest, iso_datetime, normalized
from monitoring.incidents import incident_version

VERSION = 10
LEGACY_LISTS = ("seen_ids", "legacy_seen", "legacy_fingerprints", "history")
DICT_KEYS = ("queue", "sent", "incidents", "events", "source_health", "observations",
             "http_cache", "runs", "counts", "admin")
INCIDENT_CATEGORIES = {"incident", "resolved", "maintenance"}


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


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        if os.name == "posix":
            dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        Path(name).unlink(missing_ok=True)


class Store:
    def __init__(self, config):
        self.path = config.state_path
        self.dry = config.dry_run
        self.git = config.git_checkpoint

    @contextmanager
    def lock(self):
        if self.dry:
            yield
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self.path) + ".lock", timeout=0):
                yield

    def save(self, data):
        if self.dry:
            return
        atomic_json(self.path, data)
        if self.git:
            self.git_save()

    def _push_checkpoint(self, options):
        # The local commit is immutable across retries, including after a lost response.
        # A competing update is never overwritten.
        transient = re.compile(
            r"connection (?:reset|timed out)|failed to connect|could not resolve host|"
            r"remote end hung up unexpectedly|the requested url returned error: (?:408|500|502|503|504)",
            re.IGNORECASE,
        )
        command = ["git", "push", "origin", "HEAD"]
        for delay in (1, 3, None):
            try:
                result = subprocess.run(
                    command, **(options | {"stderr": subprocess.PIPE, "text": True, "errors": "replace"})
                )
                if result.returncode == 0:
                    return
                retryable = transient.search(result.stderr)
            except subprocess.TimeoutExpired:
                retryable = True
            if not retryable or delay is None:
                raise RuntimeError("Unable to push the private state checkpoint")
            time.sleep(delay)

    def git_save(self, path=None):
        # A failed checkpoint propagates; callers must never submit after one.
        path = Path(path or self.path).resolve()
        if path.parent != self.path.resolve().parent:
            raise ValueError("Git checkpoints must stay within the private runtime repository")
        options = {"cwd": path.parent, "stdout": subprocess.DEVNULL,
                   "stderr": subprocess.DEVNULL, "timeout": 45}
        subprocess.run(["git", "add", "--", path.name], check=True, **options)
        check = subprocess.run(["git", "diff", "--staged", "--quiet", "--", path.name], **options)
        if check.returncode == 1:
            subprocess.run(["git", "commit", "-m", "Checkpoint WikiTechMa V10 state",
                            "--", path.name], check=True, **options)
        elif check.returncode != 0:
            raise RuntimeError("Unable to inspect the state checkpoint")
        self._push_checkpoint(options)


def event_version(item):
    keys = ("start", "end", "registration_open", "registration_deadline", "scholarship_deadline",
            "application_deadline", "event_status", "ma_eligibility", "application_closed",
            "registration_closed", "scholarship_closed", "scholarship_eligibility",
            "remote_eligibility", "verified_remote_work", "remote_workboard")
    return digest("|".join(str(item.fields.get(key, "")) for key in keys))


def event_identity(item, events):
    current = canonical_url(item.url)
    title = normalized(item.fields.get("original_title") or item.title)
    year = str(item.fields.get("start", "") or item.fields.get("application_deadline", ""))[:4]
    for key, known in events.items():
        if current in known.get("aliases", []):
            return key
        previous = known.get("item", {})
        fields = previous.get("fields", {})
        other_title = fields.get("original_title") or previous.get("title")
        other_year = str(fields.get("start", "") or fields.get("application_deadline", ""))[:4]
        if title and len(title) >= 12 and title == normalized(other_title) and year and year == other_year:
            return key
    return current


def publication_key(item):
    if item.category in {"digest", "reminder"}:
        return digest(item.base_id)
    if item.category in INCIDENT_CATEGORIES:
        return digest(f"{item.base_id}|{incident_version(item)}|{item.fields.get('lifecycle_revision', 0)}")
    if event_like(item):
        return digest(f"event|{item.fields['event_key']}|{event_version(item)}|{item.fields.get('event_revision', 0)}")
    return digest(item.base_id)


def fingerprint(item):
    title = item.fields.get("original_title") or item.title
    period = item.fields.get("dated_section") or item.published[:10]
    payload = normalized(" ".join([title, item.text[:1000]]))
    return digest(f"{period}|{payload}")


def legacy_duplicate(item, data):
    legacy = set(data["seen_ids"]) | set(data["legacy_seen"])
    if any(digest(value) in legacy for value in item.legacy_ids):
        return True
    if item.category in INCIDENT_CATEGORIES or item.fields.get("source_url_is_listing"):
        return False
    target = canonical_url(item.url, fragment=True)
    for old_date in {item.published, item.published[:10]}:
        signature = "|".join([item.url, item.title, item.text, old_date])
        if digest(signature) in data["legacy_fingerprints"]:
            return True
    if item.fields.get("rolling"):
        title = normalized(item.title).removeprefix("toolforge ")
        for old in data["history"]:
            stamp = iso_datetime(old.get("sent_at"))
            when = iso_datetime(item.published)
            if not stamp or not when or not timedelta() <= stamp - when <= timedelta(days=7):
                continue
            if canonical_url(old.get("url", "")) != canonical_url(item.url):
                continue
            old_title = normalized(old.get("original_title") or old.get("title"))
            if len(old_title) >= 50 and (title.startswith(old_title.removeprefix("toolforge ")) or
                                       old_title.removeprefix("toolforge ").startswith(title)):
                return True
        return False
    stories = data["stories"]
    if isinstance(stories, dict):
        stories = stories.values()
    return bool(target and any(canonical_url(old.get("url", ""), fragment=True) == target
                               for old in [*stories, *data["history"]]
                               if isinstance(old, dict) and not old.get("key")))


def duplicate(item, key, data, now):
    records = list(data["sent"].values()) + list(data["queue"].values())
    if key in data["queue"] or key in data["sent"]:
        return True
    if item.category in INCIDENT_CATEGORIES or event_like(item) or item.category in {"digest", "reminder"}:
        return False
    current = canonical_url(item.url, fragment=True)
    title = normalized(item.fields.get("original_title") or item.title)
    tokens = set(normalized(item.text[:1000]).split())
    date = iso_datetime(item.published)
    for record in records:
        if record.get("state") in {"expired", "superseded"} or record.get("category") != item.category:
            continue
        other = iso_datetime(record.get("published"))
        if record.get("fingerprint") == fingerprint(item):
            return True
        if current and current == record.get("url") and not (item.fields.get("rolling") or record.get("rolling")):
            return True
        if title != record.get("title") or len(title) < 15 or not date or not other:
            continue
        overlap = tokens & set(record.get("tokens", []))
        union = tokens | set(record.get("tokens", []))
        if not item.fields.get("rolling") and not record.get("rolling") and abs(date - other) <= timedelta(days=2):
            if len(overlap) >= 5 and len(overlap) / max(len(union), 1) >= 0.55:
                return True
    return False


def queue_candidate(data, item, message, now, bypass=False):
    key = publication_key(item)
    data["queue"][key] = {"item": item.serialize(), "message": message, "state": "pending",
                          "category": item.category, "source": item.source, "queued_at": now.isoformat(),
                          "published": item.published, "fingerprint": fingerprint(item),
                          "url": canonical_url(item.url, fragment=True),
                          "title": normalized(item.fields.get("original_title") or item.title),
                          "tokens": sorted(set(normalized(item.text[:1000]).split())),
                          "rolling": bool(item.fields.get("rolling")), "bypass": bypass}
    return key


def recover(data):
    count = 0
    for record in data["queue"].values():
        if record["state"] == "sending":
            record["state"] = "uncertain"
            record["failure"] = "interrupted_after_durable_send_intent"
            count += 1
    return count


def mark_sent(data, key, telegram_id, when):
    row = data["queue"].pop(key)
    raw = row["item"]
    row.pop("message")
    row.pop("item")
    row["state"] = "sent"
    event = data["events"].get(raw["fields"].get("event_key"))
    if event:
        event["announced"] = True
    row["telegram_message_id"] = telegram_id
    row["sent_at"] = when.isoformat()
    day = when.astimezone(TZ).date().isoformat()
    day_counts = data["counts"].setdefault(day, {})
    day_counts["confirmed"] = day_counts.get("confirmed", 0) + 1
    category_count = "category:" + row["category"]
    day_counts[category_count] = day_counts.get(category_count, 0) + 1
    data["sent"][key] = row
    data["history"].append({k: raw[k] for k in ("title", "url", "source", "category", "score")} | {
        "summary": raw["fields"].get("summary", ""), "sent_at": when.isoformat(),
        "key": key, "telegram_message_id": telegram_id})
    return row
