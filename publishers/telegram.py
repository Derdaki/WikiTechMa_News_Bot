
import re
from datetime import timedelta

import requests

from collectors.http import retry_after
from config import TZ
from models import iso_datetime
from storage.state import mark_sent


class DeliveryError(Exception):
    def __init__(self, code, *, uncertain=False, delay=0):
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
        self.delay = delay


def length(text):
    return len(text.encode("utf-16-le")) // 2


class Telegram:
    def __init__(self, config, session=None):
        if config.dry_run:
            raise ValueError("Telegram is disabled for dry runs")
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", config.token):
            raise ValueError("Invalid Telegram bot token format")
        self.root = f"https://api.telegram.org/bot{config.token}/"
        self.session = session or requests.Session()
        self.chat = config.chat
        self.admin = config.admin_chat

    def _post(self, method, data):
        try:
            response = self.session.post(self.root + method, json=data, timeout=(5, 20),
                                         allow_redirects=False)
        except requests.ConnectTimeout:
            raise DeliveryError("telegram_connect_timeout", delay=60) from None
        except requests.RequestException:
            raise DeliveryError("telegram_response_unknown", uncertain=True) from None
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if response.status_code == 429 or payload.get("error_code") == 429:
            raw = payload.get("parameters", {}).get("retry_after") if isinstance(payload.get("parameters"), dict) else None
            delay = retry_after(raw) or retry_after(response.headers.get("Retry-After")) or 60
            raise DeliveryError("telegram_rate_limited", delay=delay)
        if 200 <= response.status_code < 300 and payload.get("ok") is True and isinstance(payload.get("result"), dict):
            return payload["result"]
        if (400 <= response.status_code < 500 and response.status_code != 408
                and payload.get("ok") is False and payload.get("error_code") == response.status_code):
            raise DeliveryError(f"telegram_rejected_{response.status_code}", delay=900)
        raise DeliveryError("telegram_response_unknown", uncertain=True)

    def send(self, text, chat=None):
        if not text.strip() or length(text) > 4096:
            raise ValueError("Telegram message must contain 1–4096 UTF-16 code units")
        result = self._post("sendMessage", {"chat_id": chat or self.chat, "text": text,
                                           "link_preview_options": {"is_disabled": True}})
        message_id = result.get("message_id")
        if type(message_id) is not int or message_id <= 0:
            raise DeliveryError("telegram_no_message_id", uncertain=True)
        return message_id

    def notify_admin(self, text):
        if not self.admin:
            return None
        public = self._post("getChat", {"chat_id": self.chat}).get("id")
        admin = self._post("getChat", {"chat_id": self.admin}).get("id")
        if type(public) is not int or type(admin) is not int or public == admin:
            raise DeliveryError("administrator_destination_unverified")
        return self.send(text, str(admin))


def ordered_pending(data):
    pending = [(key, row) for key, row in data["queue"].items() if row["state"] == "pending"]
    return sorted(pending, key=lambda pair: (not pair[1]["bypass"],
                                           -pair[1]["item"]["score"], pair[1]["queued_at"]))


def in_cooldown(data, now):
    until = iso_datetime(data["runs"].get("telegram_retry_after"))
    return bool(until and now < until)


def record_cooldown(data, error, now):
    if error.code == "telegram_rate_limited":
        data["runs"]["telegram_retry_after"] = (now + timedelta(seconds=error.delay)).isoformat()


def deliver(data, config, save, sender, clock):
    published, errors = [], []
    for key, row in ordered_pending(data):
        now = clock()
        if in_cooldown(data, now):
            break
        local_day = now.astimezone(TZ).date().isoformat()
        counts = data["counts"].setdefault(local_day, {})
        category = row["category"]
        if not row["bypass"] and category != "digest":
            if counts.get("ordinary", 0) >= config.daily_limit:
                continue
            source_cap = config.source_caps.get(row["source"], config.daily_limit)
            if counts.get("source:" + row["source"], 0) >= source_cap:
                continue
        retry_at = iso_datetime(row.get("retry_at"))
        if retry_at and now < retry_at:
            continue
        row["state"] = "sending"
        row["attempted_at"] = now.isoformat()
        row["attempts"] = row.get("attempts", 0) + 1
        # Reserve the slot before submission. An uncertain outcome retains its slot.
        if not row["bypass"] and category != "digest":
            counts["ordinary"] = counts.get("ordinary", 0) + 1
            key_source = "source:" + row["source"]
            counts[key_source] = counts.get(key_source, 0) + 1
            row["reserved_day"] = local_day
        save(data)
        try:
            telegram_id = sender.send(row["message"])
        except DeliveryError as exc:
            row["state"] = "uncertain" if exc.uncertain else "pending"
            row["failure"] = exc.code
            if not exc.uncertain:
                if row.pop("reserved_day", None):
                    counts["ordinary"] -= 1
                    counts["source:" + row["source"]] -= 1
                failed_at = clock()
                row["retry_at"] = (failed_at + timedelta(seconds=exc.delay)).isoformat()
                record_cooldown(data, exc, failed_at)
            save(data)
            errors.append({"key": key, "code": exc.code, "state": row["state"]})
            break
        sent_at = clock()
        mark_sent(data, key, telegram_id, sent_at)
        sent_day = sent_at.astimezone(TZ).date().isoformat()
        if row.get("reserved_day") and sent_day != local_day:
            counts["ordinary"] -= 1
            counts["source:" + row["source"]] -= 1
            sent_counts = data["counts"].setdefault(sent_day, {})
            sent_counts["ordinary"] = sent_counts.get("ordinary", 0) + 1
            sent_counts["source:" + row["source"]] = sent_counts.get("source:" + row["source"], 0) + 1
        save(data)
        published.append({"key": key, "message_id": telegram_id})
    return published, errors
