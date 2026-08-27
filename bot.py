import os
import re
import json
import hashlib
import calendar
from datetime import datetime, timedelta, date, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
import feedparser
from icalendar import Calendar
from deep_translator import GoogleTranslator


# =========================================================
# SETTINGS
# =========================================================

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

SEEN_FILE = "seen.json"
MAX_ITEMS_PER_DAY = 10

TZ = ZoneInfo("Africa/Casablanca")

HEADERS = {
    "User-Agent": "WikiTechMa-News-Bot/1.0 Wikimedia community news bot"
}


# =========================================================
# KEYWORDS
# =========================================================

KEYWORDS = [
    # Events
    "event",
    "events",
    "conference",
    "meetup",
    "workshop",
    "hackathon",
    "summit",
    "wikimania",
    "wikiindaba",
    "indaba",

    # Opportunities
    "scholarship",
    "grant",
    "grants",
    "call for",
    "application",
    "applications",
    "deadline",
    "contest",
    "competition",
    "campaign",

    # Technical
    "technical",
    "technology",
    "tech news",
    "mediawiki",
    "toolforge",
    "phabricator",
    "developer",
    "developers",

    # Regions/topics
    "africa",
    "mena",
    "morocco",
    "arabic",
    "wikipedia 25",
]


# =========================================================
# HELPERS
# =========================================================

def clean_text(text):
    if not text:
        return ""

    text = str(text)

    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def translate_ar(text):
    text = clean_text(text)

    if not text:
        return ""

    # Avoid very long translation requests
    text = text[:1500]

    try:
        return GoogleTranslator(
            source="auto",
            target="ar"
        ).translate(text)
    except Exception as e:
        print(f"Translation error: {e}")
        return text


def make_id(item):
    value = (
        item.get("url", "")
        + "|"
        + item.get("title", "")
        + "|"
        + item.get("kind", "")
    )

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_seen():
    if not os.path.exists(SEEN_FILE):
        return set()

    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        return set(data)

    except Exception:
        return set()


def save_seen(seen):
    # Keep file from growing forever
    values = list(seen)[-3000:]

    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(
            values,
            f,
            ensure_ascii=False,
            indent=2
        )


# =========================================================
# META-WIKI EVENTS CALENDAR
# =========================================================

def fetch_events():
    print("Fetching Wikimedia Events Calendar...")

    url = (
        "https://meta.wikimedia.org/wiki/"
        "Events_calendar/ICalendar"
        "?action=raw&templates=expand"
    )

    items = []

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        cal = Calendar.from_ical(response.content)

        today = datetime.now(TZ).date()
        max_date = today + timedelta(days=120)

        for component in cal.walk():

            if component.name != "VEVENT":
                continue

            title = clean_text(
                component.get("summary", "")
            )

            if not title:
                continue

            start_value = component.get("dtstart")

            if not start_value:
                continue

            start = start_value.decoded

            if isinstance(start, datetime):
                event_date = start.date()
            elif isinstance(start, date):
                event_date = start
            else:
                continue

            # Upcoming events only
            if event_date < today:
                continue

            if event_date > max_date:
                continue

            description = clean_text(
                component.get("description", "")
            )

            event_url = clean_text(
                component.get("url", "")
            )

            if not event_url:
                event_url = (
                    "https://meta.wikimedia.org/wiki/"
                    "Events_calendar"
                )

            items.append({
                "kind": "event",
                "title": title,
                "description": description,
                "url": event_url,
                "date": event_date.isoformat(),
                "priority": 5,
            })

    except Exception as e:
        print(f"Events error: {e}")

    return items


# =========================================================
# META-WIKI RECENT CHANGES
# =========================================================

def fetch_meta_recent_changes():
    print("Fetching Meta-Wiki recent changes...")

    api = "https://meta.wikimedia.org/w/api.php"

    now = datetime.now(timezone.utc)
    before = now - timedelta(days=2)

    params = {
        "action": "query",
        "format": "json",
        "list": "recentchanges",
        "rcprop": "title|timestamp|ids",
        "rclimit": "500",
        "rctype": "new|edit",
        "rcshow": "!bot",
        "rcstart": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rcend": before.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    items = []
    used_titles = set()

    try:
        response = requests.get(
            api,
            params=params,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        data = response.json()

        changes = (
            data
            .get("query", {})
            .get("recentchanges", [])
        )

        for change in changes:

            title = change.get("title", "")

            title_lower = title.lower()

            if title in used_titles:
                continue

            if not any(
                keyword in title_lower
                for keyword in KEYWORDS
            ):
                continue

            used_titles.add(title)

            page_url = (
                "https://meta.wikimedia.org/wiki/"
                + quote(
                    title.replace(" ", "_"),
                    safe="/:"
                )
            )

            items.append({
                "kind": "meta",
                "title": title,
                "description": "",
                "url": page_url,
                "date": change.get("timestamp", "")[:10],
                "priority": 4,
            })

    except Exception as e:
        print(f"Meta API error: {e}")

    return items


# =========================================================
# RSS NEWS
# =========================================================

def fetch_rss_news():
    print("Fetching Wikimedia RSS feeds...")

    feeds = [
        {
            "name": "Wikimedia Diff",
            "url": "https://diff.wikimedia.org/feed/",
        },
        {
            "name": "Wikimedia Foundation",
            "url": "https://wikimediafoundation.org/news/feed/",
        },
    ]

    items = []

    cutoff = datetime.now(timezone.utc) - timedelta(days=3)

    for source in feeds:

        try:
            feed = feedparser.parse(
                source["url"],
                request_headers=HEADERS
            )

            for entry in feed.entries[:20]:

                published = None

                if getattr(entry, "published_parsed", None):

                    published = datetime.fromtimestamp(
                        calendar.timegm(
                            entry.published_parsed
                        ),
                        tz=timezone.utc
                    )

                if published and published < cutoff:
                    continue

                title = clean_text(
                    entry.get("title", "")
                )

                description = clean_text(
                    entry.get(
                        "summary",
                        entry.get("description", "")
                    )
                )

                link = entry.get("link", "")

                full_text = (
                    title + " " + description
                ).lower()

                # Wikimedia news is relevant anyway,
                # but keyword matches get more priority
                keyword_match = any(
                    keyword in full_text
                    for keyword in KEYWORDS
                )

                priority = 3 if keyword_match else 2

                items.append({
                    "kind": "news",
                    "source": source["name"],
                    "title": title,
                    "description": description,
                    "url": link,
                    "date": (
                        published.date().isoformat()
                        if published
                        else ""
                    ),
                    "priority": priority,
                })

        except Exception as e:
            print(
                f"RSS error ({source['name']}): {e}"
            )

    return items


# =========================================================
# TELEGRAM
# =========================================================

def send_telegram(text):
    url = (
        f"https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )

    response = requests.post(
        url,
        data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": True,
        },
        timeout=30,
    )

    if not response.ok:
        print(response.text)

    response.raise_for_status()


def split_messages(text, limit=3900):
    if len(text) <= limit:
        return [text]

    messages = []

    current = ""

    sections = text.split("\n\n")

    for section in sections:

        candidate = (
            current
            + "\n\n"
            + section
        ).strip()

        if len(candidate) > limit:

            if current:
                messages.append(current)

            current = section

        else:
            current = candidate

    if current:
        messages.append(current)

    return messages


# =========================================================
# FORMAT
# =========================================================

def format_item(item):
    title_ar = translate_ar(
        item["title"]
    )

    description_ar = ""

    if item.get("description"):

        description_ar = translate_ar(
            item["description"][:500]
        )

    if item["kind"] == "event":
        icon = "📅"
        type_name = "فعالية"

    elif item["kind"] == "meta":
        icon = "🔔"
        type_name = "مستجد من Meta-Wiki"

    else:
        icon = "📰"
        type_name = "خبر"

    result = (
        f"{icon} {type_name}\n"
        f"{title_ar}"
    )

    if item.get("date"):
        result += (
            f"\n📆 {item['date']}"
        )

    if description_ar:

        if len(description_ar) > 350:
            description_ar = (
                description_ar[:347] + "..."
            )

        result += (
            f"\n\n{description_ar}"
        )

    result += (
        f"\n\n🔗 {item['url']}"
    )

    return result


# =========================================================
# MAIN
# =========================================================

def main():
    print("Starting WikiTechMa News Bot...")

    seen = load_seen()

    all_items = []

    all_items.extend(
        fetch_events()
    )

    all_items.extend(
        fetch_meta_recent_changes()
    )

    all_items.extend(
        fetch_rss_news()
    )

    # Remove duplicates
    unique = {}

    for item in all_items:

        item_id = make_id(item)

        if item_id not in unique:
            unique[item_id] = item

    all_items = list(
        unique.values()
    )

    # Priority first
    all_items.sort(
        key=lambda x: (
            x.get("priority", 0),
            x.get("date", "")
        ),
        reverse=True
    )

    new_items = []

    for item in all_items:

        item_id = make_id(item)

        if item_id in seen:
            continue

        new_items.append(item)

        if len(new_items) >= MAX_ITEMS_PER_DAY:
            break

    if not new_items:

        print("No new Wikimedia news.")

        return

    today = datetime.now(TZ).strftime(
        "%d/%m/%Y"
    )

    message = (
        "🌐 مستجدات ويكيميديا\n"
        f"📆 {today}\n\n"
    )

    formatted = []

    for item in new_items:
        formatted.append(
            format_item(item)
        )

    message += "\n\n──────────────\n\n".join(
        formatted
    )

    messages = split_messages(message)

    for part in messages:
        send_telegram(part)

    # Only mark successfully sent items
    for item in new_items:
        seen.add(
            make_id(item)
        )

    save_seen(seen)

    print(
        f"Sent {len(new_items)} new items."
    )


if __name__ == "__main__":
    main()
