# SPDX-License-Identifier: MIT
"""Trigger and observe the single WikiTechMa publisher on GitHub Actions."""

import argparse
import gzip
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPOSITORY = "Derdaki/WikiTechMa_News_Bot"
WORKFLOW = f"https://api.github.com/repos/{REPOSITORY}/actions/workflows/daily.yml"
TICK_TITLE = "WikiTechMa tick "
PUBLISH_TITLE = "WikiTechMa manual publish"
RECENT_RUNS = "/runs?branch=main&per_page=10"
SLOT_SECONDS = 600


class RateLimit(Exception):
    def __init__(self, until):
        self.until = until


class UnknownResponse(Exception):
    pass


class Rejected(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def retry_until(headers, body, now):
    delay = headers.get("Retry-After")
    reset = headers.get("X-RateLimit-Reset")
    if delay:
        if delay.isascii() and delay.isdecimal():
            return now + max(1, int(delay))
        try:
            return max(now + 1, int(parsedate_to_datetime(delay).timestamp()))
        except (TypeError, ValueError, OverflowError):
            pass
    if headers.get("X-RateLimit-Remaining") == "0" and reset and reset.isdecimal():
        return max(now + 1, int(reset))
    if delay or headers.get("X-RateLimit-Remaining") == "0" or b"rate limit" in body.lower():
        return now + 60
    return None


def response_body(response):
    body = response.read()
    return gzip.decompress(body) if response.headers.get("Content-Encoding") == "gzip" else body


def api(token, endpoint="", payload=None):
    headers = {"Accept": "application/vnd.github+json", "Accept-Encoding": "gzip",
               "User-Agent": "WikiTechMa-Toolforge/10", "X-GitHub-Api-Version": "2022-11-28"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = Request(WORKFLOW + endpoint, data=None if payload is None else json.dumps(payload).encode(),
                      headers=headers)
    request.add_unredirected_header("Authorization", "Bearer " + token)
    opener = build_opener(NoRedirect())
    delays = (1, 3, None) if payload is None else (None,)
    for delay in delays:
        try:
            with opener.open(request, timeout=12) as response:
                if payload is not None and response.status in (200, 204):
                    return None
                if response.status != 200:
                    raise UnknownResponse
                return json.loads(response_body(response))
        except HTTPError as exc:
            if exc.code in {403, 429}:
                try:
                    body = response_body(exc)
                except (OSError, HTTPException, EOFError):
                    body = b""
                until = retry_until(exc.headers, body, int(time.time()))
                if until is not None or exc.code == 429:
                    raise RateLimit(until or int(time.time()) + 60) from None
            if exc.code != 408 and exc.code < 500:
                raise Rejected(f"GitHub returned HTTP {exc.code}") from None
        except (URLError, OSError, HTTPException, ValueError, EOFError):
            pass
        if delay is None:
            raise UnknownResponse from None
        time.sleep(delay)


def save(path, journal):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(journal, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run_slot(journal, persist, github, now, log=print):
    slot = now - now % SLOT_SECONDS
    tick_id = datetime.fromtimestamp(slot, timezone.utc).strftime("%Y%m%dT%H%MZ")
    until = journal.get("cooldown_until", 0)
    if now < until:
        log(f"GitHub API cooldown through {until} UTC epoch.")
        return True
    entries = journal.setdefault("slots", {})
    for key, entry in list(entries.items()):
        if entry["slot"] < slot - 86400:
            del entries[key]

    posted = False
    try:
        runs = github(RECENT_RUNS)["workflow_runs"]
        publishers = [run for run in runs if run["event"] == "schedule" or
                      run["display_title"] == PUBLISH_TITLE or run["display_title"].startswith(TICK_TITLE)]
        for run in publishers:
            title = run["display_title"]
            if title.startswith(TICK_TITLE) and title[len(TICK_TITLE):] in entries:
                entries[title[len(TICK_TITLE):]]["outcome"] = "observed"
        latest = next((run for run in publishers if run["status"] == "completed" and
                       run["conclusion"] != "skipped"), None)
        failed = bool(latest and latest["conclusion"] != "success" and latest["id"] != journal.get("alerted_run"))
        if latest:
            log(f"Last completed production run {latest['id']} conclusion {latest['conclusion']}.")
        if failed:
            journal["alerted_run"] = latest["id"]
        persist(journal)
        if any(run["status"] != "completed" for run in publishers):
            log("Production workflow already queued or running.")
        elif tick_id in entries or any(run["display_title"] == TICK_TITLE + tick_id for run in publishers):
            log(f"Tick {tick_id} already submitted or recorded.")
        elif any(run["conclusion"] == "success" and
                 datetime.fromisoformat(run["created_at"]).timestamp() >= slot for run in publishers):
            log(f"Slot {tick_id} covered by a successful production run.")
        else:
            # Persist intent before POST. A dropped response can still mean GitHub queued the run.
            entries[tick_id] = {"slot": slot, "outcome": "intent"}
            persist(journal)
            posted = True
            github("/dispatches", {"ref": "main", "inputs": {"mode": "tick", "tick_id": tick_id}})
            entries[tick_id]["outcome"] = "accepted"
            persist(journal)
            log(f"GitHub accepted tick {tick_id}.")
        return not failed
    except RateLimit as exc:
        if posted:
            entries.pop(tick_id)
        journal["cooldown_until"] = exc.until
        persist(journal)
        log(f"GitHub rate limited the request through {exc.until} UTC epoch.")
        return False
    except Rejected:
        if posted:
            entries.pop(tick_id)
            persist(journal)
        raise
    except UnknownResponse:
        if posted:
            entries[tick_id]["outcome"] = "unknown"
            persist(journal)
            log(f"Dispatch outcome unknown for {tick_id}; checking GitHub on the next tick.")
        else:
            log("Could not list GitHub Actions runs after bounded retries.")
        return False


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check Actions access without dispatching")
    args = parser.parse_args()
    token = os.environ.get("WIKITECHMA_DISPATCH_TOKEN")
    if not token:
        print("WIKITECHMA_DISPATCH_TOKEN is required.", file=sys.stderr)
        return 1
    try:
        if args.check:
            if api(token)["state"] != "active":
                raise Rejected("The GitHub publisher workflow is disabled")
            print("GitHub Actions workflow is active and readable.")
            return 0
        path = Path.home() / ".wikitechma-dispatch" / "slots.json"
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Another Toolforge dispatch is running.")
                return 0
            journal = json.loads(path.read_text()) if path.exists() else {}
            return 0 if run_slot(journal, lambda state: save(path, state),
                                 lambda endpoint, payload=None: api(token, endpoint, payload),
                                 int(time.time())) else 1
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, RateLimit, UnknownResponse) as exc:
        print(f"WikiTechMa scheduler stopped ({type(exc).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
