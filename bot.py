import os
import re
import json
import html
import hashlib
import calendar
from datetime import datetime, timedelta, date, timezone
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

TZ = ZoneInfo("Africa/Casablanca")

# Latest RSS news only
RSS_FRESH_HOURS = 48

# Tech News is weekly
TECH_NEWS_MAX_AGE_DAYS = 8

# Upcoming technical events only
EVENT_DAYS_AHEAD = 30

# Avoid Telegram spam
MAX_ITEMS_PER_DAY = 5

HEADERS = {
    "User-Agent": (
        "WikiTechMa-News-Bot/3.0 "
        "(Wikimedia technical community news bot)"
    )
}


# =========================================================
# KEYWORDS
# =========================================================

TECH_KEYWORDS = [
    "mediawiki",
    "technical",
    "technology",
    "developer",
    "developers",
    "engineering",
    "software",
    "api",
    "toolforge",
    "wikimedia cloud",
    "cloud services",
    "phabricator",
    "wikidata",
    "parsoid",
    "visualeditor",
    "rest api",
    "authentication",
    "security",
    "privacy",
    "database",
    "infrastructure",
    "data center",
    "datacenter",
    "search",
    "interface",
    "extension",
    "javascript",
    "python",
    "lua",
    "bot",
    "artificial intelligence",
    "machine learning",
    "hackathon",
]


MAJOR_FOUNDATION_KEYWORDS = [
    "board of trustees",
    "chief executive",
    "chief executive officer",
    "ceo",
    "executive director",
    "leadership",
    "annual plan",
    "strategy",
    "strategic",
    "governance",
    "restructuring",
    "restructure",
    "staff changes",
    "organizational change",
    "organisation change",
    "security incident",
    "data breach",
    "lawsuit",
    "legal action",
    "court",
    "major partnership",
    "partnership",
    "agreement",
    "product and technology",
    "endowment",
    "fundraising",
    "budget",
]


TECH_EVENT_KEYWORDS = [
    "hackathon",
    "technical",
    "technology",
    "developer",
    "developers",
    "engineering",
    "mediawiki",
    "toolforge",
    "wikimedia cloud",
    "wikidata",
    "programming",
    "coding",
    "software",
    "api",
    "product and technology",
]


BAD_TEXT_MARKERS = [
    "error 500",
    "server error",
    "that's an error",
    "that’s an error",
    "please try again later",
    "that's all we know",
    "that’s all we know",
    "<!doctype html",
    "<html",
]


# =========================================================
# TEXT HELPERS
# =========================================================

def clean_text(text):
    if not text:
        return ""

    text = html.unescape(str(text))

    text = re.sub(
        r"<script.*?>.*?</script>",
        " ",
        text,
        flags=re.I | re.S
    )

    text = re.sub(
        r"<style.*?>.*?</style>",
        " ",
        text,
        flags=re.I | re.S
    )

    text = re.sub(
        r"<[^>]+>",
        " ",
        text
    )

    text = re.sub(
        r"\s+",
        " ",
        text
    )

    return text.strip()


def clean_multiline(text):
    if not text:
        return ""

    text = html.unescape(str(text))

    text = re.sub(
        r"<[^>]+>",
        " ",
        text
    )

    text = text.replace("\r", "")

    text = re.sub(
        r"[ \t]+",
        " ",
        text
    )

    text = re.sub(
        r"\n{3,}",
        "\n\n",
        text
    )

    return text.strip()


def contains_arabic(text):
    return bool(
        re.search(
            r"[\u0600-\u06FF]",
            text or ""
        )
    )


def is_bad_text(text):
    if not text:
        return False

    lower = text.lower()

    return any(
        marker in lower
        for marker in BAD_TEXT_MARKERS
    )


def safe_translate_ar(text):
    """
    Translate to Arabic safely.

    If translation fails or returns an error page,
    return None instead of sending the error to Telegram.
    """

    text = clean_text(text)

    if not text:
        return ""

    if is_bad_text(text):
        return None

    if contains_arabic(text):
        return text

    text = text[:1000]

    try:
        translated = GoogleTranslator(
            source="auto",
            target="ar"
        ).translate(text)

        translated = clean_text(
            translated
        )

        if not translated:
            return None

        if is_bad_text(translated):
            print(
                "Translation service returned "
                "an error page. Item skipped."
            )
            return None

        return translated

    except Exception as e:
        print(
            f"Translation failed: {e}"
        )

        return None


# =========================================================
# SEEN / DUPLICATES
# =========================================================

def make_id(item):
    unique_value = (
        item.get("source_id")
        or (
            item.get("kind", "")
            + "|"
            + item.get("url", "")
            + "|"
            + item.get("title", "")
        )
    )

    return hashlib.sha256(
        unique_value.encode("utf-8")
    ).hexdigest()


def load_seen():
    if not os.path.exists(SEEN_FILE):
        return set()

    try:
        with open(
            SEEN_FILE,
            "r",
            encoding="utf-8"
        ) as f:
            data = json.load(f)

        if not isinstance(data, list):
            return set()

        return set(data)

    except Exception as e:
        print(
            f"seen.json error: {e}"
        )

        return set()


def save_seen(seen):
    values = sorted(seen)

    if len(values) > 5000:
        values = values[-5000:]

    with open(
        SEEN_FILE,
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            values,
            f,
            ensure_ascii=False,
            indent=2
        )


# =========================================================
# MEDIAWIKI API
# =========================================================

META_API = "https://meta.wikimedia.org/w/api.php"


def meta_api(params):
    params = dict(params)

    params["format"] = "json"

    response = requests.get(
        META_API,
        params=params,
        headers=HEADERS,
        timeout=30
    )

    response.raise_for_status()

    return response.json()


def get_page_extract(title):
    data = meta_api({
        "action": "query",
        "prop": "extracts",
        "titles": title,
        "explaintext": 1,
        "redirects": 1,
    })

    pages = (
        data
        .get("query", {})
        .get("pages", {})
    )

    if not pages:
        return None

    page = next(
        iter(pages.values())
    )

    if page.get("missing") is not None:
        return None

    return page.get(
        "extract",
        ""
    )


# =========================================================
# LATEST TECH NEWS
# =========================================================

def summarize_tech_news(text):
    text = clean_multiline(text)

    if not text:
        return ""

    markers = [
        "آخر أخبار تُهّم المحررين",
        "آخر أخبار تهم المحررين",
        "آخر أخبار تهمّ المحررين",
        "تحديثات للمحررين",
        "Updates for editors",
    ]

    positions = []

    for marker in markers:
        pos = text.find(marker)

        if pos >= 0:
            positions.append(pos)

    if positions:
        text = text[min(positions):]

    footer_markers = [
        "الأخبار التقنية إعداد",
        "Tech news prepared by",
    ]

    for footer in footer_markers:
        pos = text.find(footer)

        if pos >= 0:
            text = text[:pos]

    text = re.sub(
        r"\[[0-9٠-٩]+\]",
        "",
        text
    )

    text = text.strip()

    if len(text) > 1500:
        text = (
            text[:1497]
            + "..."
        )

    return text


def fetch_latest_tech_news():
    print(
        "Checking latest Wikimedia Tech News..."
    )

    try:
        data = meta_api({
            "action": "query",
            "titles": "Tech/News/Latest",
            "redirects": 1,
            "prop": "revisions",
            "rvprop": "ids|timestamp",
        })

        pages = (
            data
            .get("query", {})
            .get("pages", {})
        )

        if not pages:
            return []

        page = next(
            iter(pages.values())
        )

        title = page.get(
            "title",
            ""
        )

        revisions = page.get(
            "revisions",
            []
        )

        if not title or not revisions:
            return []

        revision = revisions[0]

        timestamp = revision.get(
            "timestamp"
        )

        if not timestamp:
            return []

        updated = datetime.fromisoformat(
            timestamp.replace(
                "Z",
                "+00:00"
            )
        )

        age = (
            datetime.now(timezone.utc)
            - updated
        )

        # Never send an old Tech News issue
        if age > timedelta(
            days=TECH_NEWS_MAX_AGE_DAYS
        ):
            print(
                "Latest Tech News is too old."
            )
            return []

        # Prefer official Arabic translation
        arabic_title = (
            title + "/ar"
        )

        extract = get_page_extract(
            arabic_title
        )

        url_title = arabic_title

        if not extract:
            print(
                "Arabic Tech News translation "
                "not available. Trying English."
            )

            extract = get_page_extract(
                title
            )

            if not extract:
                return []

            translated = safe_translate_ar(
                extract[:1800]
            )

            if not translated:
                return []

            extract = translated
            url_title = title

        summary = summarize_tech_news(
            extract
        )

        if not summary:
            return []

        issue_number = (
            title.split("/")[-1]
        )

        url = (
            "https://meta.wikimedia.org/wiki/"
            + url_title.replace(
                " ",
                "_"
            )
        )

        return [{
            "kind": "tech",
            "title": (
                f"الأخبار التقنية: {issue_number}"
            ),
            "description": summary,
            "url": url,
            "date": updated.date().isoformat(),
            "priority": 100,
            "already_arabic": True,
            "source_id": (
                f"tech-news:{title}"
            ),
        }]

    except Exception as e:
        print(
            f"Tech News error: {e}"
        )

        return []


# =========================================================
# FRESH TECH / FOUNDATION NEWS
# =========================================================

def get_entry_datetime(entry):
    for field in [
        "published_parsed",
        "updated_parsed"
    ]:

        value = getattr(
            entry,
            field,
            None
        )

        if value:
            return datetime.fromtimestamp(
                calendar.timegm(value),
                tz=timezone.utc
            )

    return None


def has_keyword(text, keywords):
    text = text.lower()

    return any(
        word in text
        for word in keywords
    )


def fetch_fresh_news():
    print(
        "Checking fresh Wikimedia news..."
    )

    feeds = [
        {
            "name": "Wikimedia Diff",
            "url": (
                "https://diff.wikimedia.org/feed/"
            ),
        },
        {
            "name": "Wikimedia Foundation",
            "url": (
                "https://wikimediafoundation.org/"
                "news/feed/"
            ),
        },
    ]

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(
            hours=RSS_FRESH_HOURS
        )
    )

    items = []

    for source in feeds:

        try:
            feed = feedparser.parse(
                source["url"],
                request_headers=HEADERS
            )

            for entry in feed.entries[:30]:

                published = get_entry_datetime(
                    entry
                )

                # If we cannot verify the publication
                # date, do not send it.
                if not published:
                    continue

                # No old news
                if published < cutoff:
                    continue

                title = clean_text(
                    entry.get(
                        "title",
                        ""
                    )
                )

                description = clean_text(
                    entry.get(
                        "summary",
                        entry.get(
                            "description",
                            ""
                        )
                    )
                )

                url = entry.get(
                    "link",
                    ""
                )

                if (
                    not title
                    or not url
                ):
                    continue

                if (
                    is_bad_text(title)
                    or is_bad_text(description)
                ):
                    continue

                searchable = (
                    title
                    + " "
                    + description
                ).lower()

                tech_match = has_keyword(
                    searchable,
                    TECH_KEYWORDS
                )

                foundation_match = has_keyword(
                    searchable,
                    MAJOR_FOUNDATION_KEYWORDS
                )

                # ONLY technical news
                # OR major Foundation changes
                if not (
                    tech_match
                    or foundation_match
                ):
                    continue

                if foundation_match:
                    kind = "foundation"
                    priority = 90

                else:
                    kind = "tech_article"
                    priority = 80

                items.append({
                    "kind": kind,
                    "title": title,
                    "description": (
                        description[:650]
                    ),
                    "url": url,
                    "date": (
                        published
                        .date()
                        .isoformat()
                    ),
                    "priority": priority,
                    "source": source["name"],
                    "source_id": (
                        f"rss:{url}"
                    ),
                })

        except Exception as e:
            print(
                f"{source['name']} error: {e}"
            )

    return items


# =========================================================
# UPCOMING TECHNICAL EVENTS
# =========================================================

def fetch_technical_events():
    print(
        "Checking upcoming technical events..."
    )

    url = (
        "https://meta.wikimedia.org/wiki/"
        "Events_calendar/ICalendar"
        "?action=raw&templates=expand"
    )

    items = []

    today = datetime.now(
        TZ
    ).date()

    max_date = (
        today
        + timedelta(
            days=EVENT_DAYS_AHEAD
        )
    )

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        calendar_data = Calendar.from_ical(
            response.content
        )

        for component in calendar_data.walk():

            if component.name != "VEVENT":
                continue

            title = clean_text(
                component.get(
                    "summary",
                    ""
                )
            )

            description = clean_text(
                component.get(
                    "description",
                    ""
                )
            )

            start_property = component.get(
                "dtstart"
            )

            if (
                not title
                or not start_property
            ):
                continue

            start = (
                start_property
                .decoded
            )

            if isinstance(
                start,
                datetime
            ):
                event_date = start.date()

            elif isinstance(
                start,
                date
            ):
                event_date = start

            else:
                continue

            # Past events are NEVER sent
            if event_date < today:
                continue

            # Only relatively close events
            if event_date > max_date:
                continue

            searchable = (
                title
                + " "
                + description
            ).lower()

            # Only technical events
            if not has_keyword(
                searchable,
                TECH_EVENT_KEYWORDS
            ):
                continue

            event_url = clean_text(
                component.get(
                    "url",
                    ""
                )
            )

            if not event_url:
                event_url = (
                    "https://meta.wikimedia.org/"
                    "wiki/Events_calendar"
                )

            items.append({
                "kind": "event",
                "title": title,
                "description": (
                    description[:500]
                ),
                "url": event_url,
                "date": event_date.isoformat(),
                "priority": 70,
                "source_id": (
                    "event:"
                    + title
                    + ":"
                    + event_date.isoformat()
                ),
            })

    except Exception as e:
        print(
            f"Events error: {e}"
        )

    return items


# =========================================================
# FORMAT
# =========================================================

def format_item(item):
    if item.get(
        "already_arabic"
    ):
        title = item["title"]
        description = item.get(
            "description",
            ""
        )

    else:
        title = safe_translate_ar(
            item["title"]
        )

        # If even the title cannot be translated,
        # skip the whole item.
        if not title:
            print(
                "Item skipped because "
                "translation failed."
            )
            return None

        description = ""

        if item.get(
            "description"
        ):
            translated_description = (
                safe_translate_ar(
                    item["description"]
                )
            )

            # Description is optional.
            # Never send translation errors.
            if translated_description:
                description = (
                    translated_description
                )

    if (
        is_bad_text(title)
        or is_bad_text(description)
    ):
        return None

    if item["kind"] == "tech":
        icon = "💻"
        label = "الأخبار التقنية"

    elif item["kind"] == "tech_article":
        icon = "🛠️"
        label = "مستجد تقني"

    elif item["kind"] == "foundation":
        icon = "🏛️"
        label = "تغيير مهم في ويكيميديا"

    elif item["kind"] == "event":
        icon = "📅"
        label = "حدث تقني قادم"

    else:
        return None

    message = (
        f"{icon} {label}\n"
        f"{title}"
    )

    if item.get("date"):
        message += (
            f"\n📆 {item['date']}"
        )

    if item.get("source"):
        message += (
            f"\n📌 {item['source']}"
        )

    if description:
        if len(description) > 900:
            description = (
                description[:897]
                + "..."
            )

        message += (
            "\n\n"
            + description
        )

    message += (
        "\n\n🔗 "
        + item["url"]
    )

    return message


# =========================================================
# TELEGRAM
# =========================================================

def send_telegram(text):
    url = (
        "https://api.telegram.org/"
        f"bot{TELEGRAM_BOT_TOKEN}/"
        "sendMessage"
    )

    response = requests.post(
        url,
        data={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": True,
        },
        timeout=30
    )

    response.raise_for_status()


def split_messages(
    text,
    limit=3900
):
    if len(text) <= limit:
        return [text]

    separator = (
        "\n\n──────────────\n\n"
    )

    sections = text.split(
        separator
    )

    messages = []
    current = ""

    for section in sections:

        candidate = (
            section
            if not current
            else (
                current
                + separator
                + section
            )
        )

        if len(candidate) > limit:
            if current:
                messages.append(
                    current
                )

            current = section

        else:
            current = candidate

    if current:
        messages.append(
            current
        )

    return messages


# =========================================================
# MAIN
# =========================================================

def main():
    print(
        "======================================"
    )
    print(
        "WikiTechMa News Bot v3"
    )
    print(
        "======================================"
    )

    seen = load_seen()

    items = []

    # Official weekly technical news
    items.extend(
        fetch_latest_tech_news()
    )

    # Only very recent technical /
    # major Foundation news
    items.extend(
        fetch_fresh_news()
    )

    # Only upcoming technical events
    items.extend(
        fetch_technical_events()
    )

    # Remove duplicate results
    unique = {}

    for item in items:
        item_id = make_id(
            item
        )

        if item_id not in unique:
            unique[item_id] = item

    items = list(
        unique.values()
    )

    # Priority first
    items.sort(
        key=lambda item: (
            item.get(
                "priority",
                0
            ),
            item.get(
                "date",
                ""
            )
        ),
        reverse=True
    )

    formatted = []
    sent_items = []

    for item in items:

        item_id = make_id(
            item
        )

        # NEVER repeat something
        # that has already been sent
        if item_id in seen:
            continue

        message = format_item(
            item
        )

        # Translation/source error:
        # skip silently
        if not message:
            continue

        formatted.append(
            message
        )

        sent_items.append(
            item
        )

        if (
            len(sent_items)
            >= MAX_ITEMS_PER_DAY
        ):
            break

    # If there is genuinely nothing new,
    # do not bother the group.
    if not formatted:
        print(
            "No new relevant news."
        )
        return

    today = (
        datetime
        .now(TZ)
        .strftime(
            "%d/%m/%Y"
        )
    )

    header = (
        "🌐 مستجدات WikiTechMa\n"
        f"📆 {today}\n\n"
        "أحدث المستجدات التقنية المهمة في ويكيميديا"
        "\n\n"
    )

    separator = (
        "\n\n──────────────\n\n"
    )

    final_message = (
        header
        + separator.join(
            formatted
        )
    )

    for part in split_messages(
        final_message
    ):
        send_telegram(
            part
        )

    # Mark ONLY successfully sent items
    for item in sent_items:
        seen.add(
            make_id(item)
        )

    save_seen(
        seen
    )

    print(
        f"Successfully sent "
        f"{len(sent_items)} items."
    )


if __name__ == "__main__":
    main()
