
import base64
import json
import zlib
import random
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import requests

from models import digest, iso_datetime


class SourceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def retry_after(value, now=None):
    if not value:
        return None
    if str(value).strip().isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, (when - (now or datetime.now(timezone.utc))).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


class Http:
    """Shared HTTP session with persistent validators and host-level cooldowns."""

    def __init__(self, user_agent, state, session=None, sleep=time.sleep, clock=None,
                 attempts=3, wait_budget=15, host_spacing=1.0, max_requests=95):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent, "Api-User-Agent": user_agent})
        self.state = state
        self.entries = state.setdefault("entries", {})
        self.cooldowns = state.setdefault("cooldowns", {})
        self.sleep = sleep
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.attempts = attempts
        self.wait_budget = wait_budget
        self.host_spacing = host_spacing
        self.max_requests = max_requests
        self.requests = 0
        self.last_request = {}
        self.errors = []
        self.hits = 0

    def close(self):
        self.session.close()

    def _request(self, url, params, headers, permitted, timeout):
        for _ in range(5):
            parsed = urlsplit(url)
            host = parsed.hostname
            if (parsed.scheme != "https" or not host or parsed.port not in {None, 443}
                    or parsed.username or parsed.password or (permitted and not permitted(url))):
                raise SourceError("untrusted_url", "Request or redirect outside approved HTTPS destinations")
            due = iso_datetime(self.cooldowns.get(host))
            if due and due > self.clock():
                raise SourceError("cooldown", f"{host} deferred until {due.isoformat()}")
            delay = self.last_request.get(host, 0) + self.host_spacing - time.monotonic()
            if delay > 0:
                self.sleep(delay)
            if self.requests >= self.max_requests:
                raise SourceError("budget", "Collection request budget exhausted")
            self.requests += 1
            self.last_request[host] = time.monotonic()
            response = self.session.get(url, params=params, headers=headers, timeout=timeout,
                                        allow_redirects=False)
            if not response.is_redirect:
                return response, host
            url = urljoin(response.url or url, response.headers["Location"])
            params = None
            headers = {}
        raise SourceError("redirects", "Too many redirects")

    @staticmethod
    def body(entry):
        if "body" in entry:
            return entry["body"]
        return zlib.decompress(base64.b64decode(entry["compressed"])).decode("utf-8")

    def get(self, url, *, params=None, ttl=0, permitted=None, validate=None, cache=True,
            accept=None, attempts=None, timeout=(4, 10)):
        key = digest(url + json.dumps(params or {}, sort_keys=True) + (accept or ""))
        cached = self.entries.get(key, {}) if cache else {}
        at = iso_datetime(cached.get("checked"))
        if at and (self.clock() - at).total_seconds() < ttl:
            self.hits += 1
            return self.body(cached)
        headers = {h: cached[k] for h, k in (("If-None-Match", "etag"),
                                             ("If-Modified-Since", "modified")) if cached.get(k)}
        if accept:
            headers["Accept"] = accept
        host = urlsplit(url).hostname
        spent = 0.0
        attempts = self.attempts if attempts is None else attempts
        for attempt in range(attempts):
            delay = None
            try:
                response, host = self._request(url, params, headers, permitted, timeout)
                status = response.status_code
                if status == 304 and cached:
                    cached["checked"] = self.clock().isoformat()
                    self.hits += 1
                    return self.body(cached)
                if status in {408, 429, 500, 502, 503, 504}:
                    delay = retry_after(response.headers.get("Retry-After"), self.clock())
                    error = SourceError(str(status), f"HTTP {status} from {host}")
                elif not 200 <= status < 300:
                    raise SourceError(str(status), f"HTTP {status} from {host}")
                else:
                    body = response.text
                    if len(body) > 6_000_000:
                        raise SourceError("size", f"Oversized response from {host}")
                    if validate:
                        validate(body)
                    if cache:
                        packed = base64.b64encode(zlib.compress(body.encode("utf-8"))).decode("ascii")
                        self.entries[key] = {"compressed": packed, "checked": self.clock().isoformat(),
                                             "etag": response.headers.get("ETag"),
                                             "modified": response.headers.get("Last-Modified")}
                    return body
            except (requests.ConnectionError, requests.Timeout):
                error = SourceError("connection", f"Connection failed for {host}")
            except SourceError as exc:
                if exc.code not in {"mw_maxlag", "mw_ratelimited", "mw_readonly"}:
                    self.errors.append({"host": host, "code": exc.code})
                    raise
                error = exc
                delay = retry_after(response.headers.get("Retry-After"), self.clock())
            except requests.RequestException:
                raise SourceError("request", f"Request failed for {host}") from None

            self.errors.append({"host": host, "code": error.code})
            delay = delay if delay is not None else min(45, 2 ** attempt + random.random())
            if error.code in {"429", "503", "mw_maxlag", "mw_ratelimited", "mw_readonly"}:
                self.cooldowns[host] = (self.clock() + timedelta(seconds=delay)).isoformat()
            if attempt + 1 == attempts or spent + delay > self.wait_budget:
                raise error
            self.sleep(delay)
            spent += delay
            self.cooldowns.pop(host, None)
        raise AssertionError("HTTP attempts must be positive")

    def prune(self):
        recent = sorted(self.entries.items(), key=lambda pair: pair[1]["checked"], reverse=True)
        self.state["entries"] = dict(recent[:90])
        self.state["cooldowns"] = {host: due for host, due in self.cooldowns.items()
                                   if iso_datetime(due) > self.clock()}


def json_object(body):
    try:
        result = json.loads(body)
    except ValueError:
        raise SourceError("invalid_json", "Invalid JSON response") from None
    if not isinstance(result, dict):
        raise SourceError("invalid_json", "Expected a JSON object")
    return result


def mw_json(body):
    result = json_object(body)
    if result.get("error"):
        code = result["error"].get("code", "unknown")
        raise SourceError(f"mw_{code}", f"MediaWiki API error ({code})")
    return result


def mw_api(http, url, **parameters):
    params = {"format": "json", "formatversion": 2, "maxlag": 5, **parameters}
    return mw_json(http.get(url, params=params, ttl=600, validate=mw_json))
