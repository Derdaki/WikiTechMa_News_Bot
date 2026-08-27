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

# Maximum number of items per daily report
MAX_ITEMS_PER_DAY = 5

# How far ahead to show upcoming events
EVENT_DAYS_AHEAD = 120

TZ = ZoneInfo("Africa/Casablanca")

HEADERS = {
    "User-Agent": (
        "WikiTechMa-News-Bot/2.0 "
        "(Wikimedia community news bot)"
    )
}


# =========================================================
# IMPORTANT KEYWORDS
# =========================================================

IMPORTANT_META = [
    # Major Wikimedia events
    "wikimania",
    "wikiindaba",
    "wikiconference",
    "conference",
    "hackathon",
    "summit",

    # Opportunities
    "scholarship",
    "scholarships",
    "call for applications",
    "call_for_applications",
    "call for participation",
    "call_for_participation",
    "open call",
    "application deadline",

    # Events
    "event:",
    "events calendar",
    "events_calendar",
    "meetup",
    "workshop",

    # Campaigns
    "contest",
    "competition",
    "campaign",

    # Technical
    "mediawiki",
    "toolforge",
    "developer conference",
    "developer summit",
]


RSS_PRIORITY_KEYWORDS = [
    "wikimania",
    "wikiindaba",
    "conference",
    "scholarship",
    "grant",
    "hackathon",
    "event",
    "workshop",
    "meetup",
    "campaign",
    "competition",
    "contest",
    "call for applications",
    "call for participation",
    "deadline",
    "mediawiki",
    "toolforge",
    "developer",
    "africa",
    "mena",
    "morocco",
    "arabic",
]


# Pages we do NOT want from Meta-Wiki RecentChanges
EXCLUDED_WORDS = [
    "/final_report",
    "/final report",
    "/midpoint_report",
    "/midpoint report",
    "/progress_report",
    "/progress report",
    "/report",
    "final report",
    "midpoint report",
]


EXCLUDED_PREFIXES = (
    "grants:",
    "talk:",
    "user:",
    "user talk:",
    "template:",
    "template talk:",
    "category:",
    "category talk:",
    "module:",
    "module talk:",
    "translations:",
)


# =========================================================
# HELPERS
# =========================================================

def clean_text(text):
    """
    Remove HTML and excessive whitespace.
    """

    if not text:
        return ""

    text = str(text)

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

    text = re.sub(r"<[^>]+>", " ", text)

    text = (
        text
        .replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )

    text = re.sub(r"\s+", " ", text)

    return text.strip()


def translate_ar(text):
    """
    Translate text to Arabic.

    If Google Translate returns an error page
    instead of a translation, use the original text.
    """

    text = clean_text(text)

    if not text:
        return ""

    # Avoid very large translation requests
    text = text[:1200]

    try:

        translated = GoogleTranslator(
            source="auto",
            target="ar"
        ).translate(text)

        if not translated:
            return text

        translated = clean_text(translated)

        bad_responses = [
            "error 500",
            "server error",
            "that's an error",
            "that’s an error",
            "please try again later",
            "that’s all we know",
            "that's all we know",
            "1500.that",
        ]

        translated_lower = translated.lower()

        if any(
            bad in translated_lower
            for bad in bad_responses
        ):
            print(
                "Translation service returned "
                "an error page. Using original text."
            )

            return text

        return translated

    except Exception as e:

        print(
            f"Translation error: {e}"
        )

        return text


def make_id(item):
    """
    Create a unique ID for every news item.
    """

    value = (
        item.get("url", "")
        + "|"
        + item.get("title", "")
        + "|"
        + item.get("kind", "")
    )

    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()


def load_seen():
    """
    Load already sent items.
    """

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
            f"Could not load seen.json: {e}"
        )

        return set()


def save_seen(seen):
    """
    Save sent news IDs.

    Limit the file size so it does not grow forever.
    """

    values = list(seen)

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
# META-WIKI EVENTS CALENDAR
# =========================================================

def fetch_events():

    print(
        "Fetching Wikimedia Events Calendar..."
    )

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

        cal = Calendar.from_ical(
            response.content
        )

        today = datetime.now(TZ).date()

        max_date = (
            today
            + timedelta(
                days=EVENT_DAYS_AHEAD
            )
        )

        for component in cal.walk():

            if component.name != "VEVENT":
                continue

            title = clean_text(
                component.get(
                    "summary",
                    ""
                )
            )

            if not title:
                continue

            start_property = component.get(
                "dtstart"
            )

            if not start_property:
                continue

            start = start_property.decoded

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

            # Ignore past events
            if event_date < today:
                continue

            # Ignore very distant events
            if event_date > max_date:
                continue

            description = clean_text(
                component.get(
                    "description",
                    ""
                )
            )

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
                "description": description,
                "url": event_url,
                "date": event_date.isoformat(),
                "priority": 10,
            })

    except Exception as e:

        print(
            f"Events error: {e}"
        )

    print(
        f"Found {len(items)} upcoming events."
    )

    return items


# =========================================================
# META-WIKI RECENT CHANGES
# =========================================================

def fetch_meta_recent_changes():

    print(
        "Fetching relevant Meta-Wiki changes..."
    )

    api = (
        "https://meta.wikimedia.org/"
        "w/api.php"
    )

    now = datetime.now(
        timezone.utc
    )

    before = (
        now
        - timedelta(days=2)
    )

    params = {
        "action": "query",
        "format": "json",
        "list": "recentchanges",

        "rcprop": (
            "title|timestamp|ids"
        ),

        "rclimit": "500",
        "rctype": "new|edit",
        "rcshow": "!bot",

        "rcstart": now.strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),

        "rcend": before.strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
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
            .get(
                "recentchanges",
                []
            )
        )

        for change in changes:

            title = (
                change
                .get(
                    "title",
                    ""
                )
                .strip()
            )

            if not title:
                continue

            title_lower = (
                title.lower()
            )

            # ---------------------------------
            # Exclude unwanted namespaces
            # ---------------------------------

            if title_lower.startswith(
                EXCLUDED_PREFIXES
            ):
                continue

            # ---------------------------------
            # Exclude reports
            # ---------------------------------

            if any(
                excluded
                in title_lower

                for excluded
                in EXCLUDED_WORDS
            ):
                continue

            # ---------------------------------
            # Keep only genuinely relevant items
            # ---------------------------------

            if not any(
                keyword
                in title_lower

                for keyword
                in IMPORTANT_META
            ):
                continue

            # ---------------------------------
            # Avoid duplicate page titles
            # ---------------------------------

            if title in used_titles:
                continue

            used_titles.add(title)

            page_url = (
                "https://meta.wikimedia.org/"
                "wiki/"
                + quote(
                    title.replace(
                        " ",
                        "_"
                    ),
                    safe="/:"
                )
            )

            items.append({
                "kind": "meta",
                "title": title,
                "description": "",
                "url": page_url,

                "date": (
                    change
                    .get(
                        "timestamp",
                        ""
                    )[:10]
                ),

                "priority": 7,
            })

    except Exception as e:

        print(
            f"Meta API error: {e}"
        )

    print(
        f"Found {len(items)} "
        "relevant Meta-Wiki updates."
    )

    return items


# =========================================================
# WIKIMEDIA RSS NEWS
# =========================================================

def fetch_rss_news():

    print(
        "Fetching Wikimedia news feeds..."
    )

    feeds = [
        {
            "name": "Wikimedia Diff",
            "url": (
                "https://diff.wikimedia.org/"
                "feed/"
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

    items = []

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(days=3)
    )

    for source in feeds:

        try:

            feed = feedparser.parse(
                source["url"],
                request_headers=HEADERS
            )

            for entry in feed.entries[:30]:

                published = None

                if getattr(
                    entry,
                    "published_parsed",
                    None
                ):

                    published = (
                        datetime.fromtimestamp(
                            calendar.timegm(
                                entry
                                .published_parsed
                            ),
                            tz=timezone.utc
                        )
                    )

                # Ignore older news
                if (
                    published
                    and published < cutoff
                ):
                    continue

                title = clean_text(
                    entry.get(
                        "title",
                        ""
                    )
                )

                if not title:
                    continue

                description = clean_text(
                    entry.get(
                        "summary",
                        entry.get(
                            "description",
                            ""
                        )
                    )
                )

                link = entry.get(
                    "link",
                    ""
                )

                if not link:
                    continue

                full_text = (
                    title
                    + " "
                    + description
                ).lower()

                keyword_match = any(
                    keyword
                    in full_text

                    for keyword
                    in RSS_PRIORITY_KEYWORDS
                )

                # Priority news first
                priority = (
                    6
                    if keyword_match
                    else 3
                )

                items.append({
                    "kind": "news",
                    "source": source["name"],
                    "title": title,
                    "description": description,
                    "url": link,

                    "date": (
                        published
                        .date()
                        .isoformat()

                        if published
                        else ""
                    ),

                    "priority": priority,
                })

        except Exception as e:

            print(
                f"RSS error "
                f"({source['name']}): "
                f"{e}"
            )

    print(
        f"Found {len(items)} recent news posts."
    )

    return items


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
            "chat_id":
                TELEGRAM_CHAT_ID,

            "text":
                text,

            "disable_web_page_preview":
                True,
        },
        timeout=30,
    )

    if not response.ok:

        print(
            "Telegram error:"
        )

        print(
            response.text
        )

    response.raise_for_status()


def split_messages(
    text,
    limit=3900
):

    if len(text) <= limit:
        return [text]

    messages = []

    current = ""

    sections = text.split(
        "\n\n──────────────\n\n"
    )

    for section in sections:

        if not current:

            current = section

            continue

        candidate = (
            current
            + "\n\n"
            + "──────────────"
            + "\n\n"
            + section
        )

        if len(candidate) > limit:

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
# FORMAT ITEMS
# =========================================================

def format_item(item):

    # -------------------------------
    # Translate title
    # -------------------------------

    title_ar = translate_ar(
        item["title"]
    )

    # -------------------------------
    # Translate description
    # -------------------------------

    description_ar = ""

    if item.get(
        "description"
    ):

        description_ar = translate_ar(
            item[
                "description"
            ][:600]
        )

    # -------------------------------
    # Type
    # -------------------------------

    if item["kind"] == "event":

        icon = "📅"
        type_name = (
            "فعالية قادمة"
        )

    elif item["kind"] == "meta":

        icon = "🔔"
        type_name = (
            "مستجد من Meta-Wiki"
        )

    else:

        icon = "📰"
        type_name = (
            "خبر ويكيميديا"
        )

    # -------------------------------
    # Message
    # -------------------------------

    result = (
        f"{icon} {type_name}\n"
        f"{title_ar}"
    )

    if item.get("date"):

        result += (
            f"\n📆 "
            f"{item['date']}"
        )

    if item.get(
        "source"
    ):

        result += (
            f"\n📌 "
            f"{item['source']}"
        )

    if description_ar:

        if (
            len(
                description_ar
            )
            > 400
        ):

            description_ar = (
                description_ar[:397]
                + "..."
            )

        result += (
            "\n\n"
            + description_ar
        )

    result += (
        "\n\n🔗 "
        + item["url"]
    )

    return result


# =========================================================
# MAIN
# =========================================================

def main():

    print(
        "======================================"
    )

    print(
        "Starting WikiTechMa News Bot..."
    )

    print(
        "======================================"
    )

    seen = load_seen()

    all_items = []

    # Upcoming Wikimedia events
    all_items.extend(
        fetch_events()
    )

    # Relevant changes from Meta-Wiki
    all_items.extend(
        fetch_meta_recent_changes()
    )

    # Wikimedia Diff / Foundation news
    all_items.extend(
        fetch_rss_news()
    )

    print(
        f"Total collected items: "
        f"{len(all_items)}"
    )

    # =====================================================
    # REMOVE DUPLICATES
    # =====================================================

    unique = {}

    for item in all_items:

        item_id = make_id(
            item
        )

        if item_id not in unique:

            unique[item_id] = (
                item
            )

    all_items = list(
        unique.values()
    )

    # =====================================================
    # SORT BY PRIORITY
    # =====================================================

    all_items.sort(
        key=lambda x: (
            x.get(
                "priority",
                0
            ),

            x.get(
                "date",
                ""
            )
        ),
        reverse=True
    )

    # =====================================================
    # SELECT ONLY NEW ITEMS
    # =====================================================

    new_items = []

    for item in all_items:

        item_id = make_id(
            item
        )

        if item_id in seen:
            continue

        new_items.append(
            item
        )

        if (
            len(new_items)
            >= MAX_ITEMS_PER_DAY
        ):
            break

    # =====================================================
    # NO NEWS
    # =====================================================

    if not new_items:

        print(
            "No new relevant Wikimedia news."
        )

        return

    print(
        f"New items to send: "
        f"{len(new_items)}"
    )

    # =====================================================
    # BUILD DAILY MESSAGE
    # =====================================================

    today = (
        datetime
        .now(TZ)
        .strftime(
            "%d/%m/%Y"
        )
    )

    header = (
        "🌐 مستجدات ويكيميديا\n"
        f"📆 {today}\n\n"
    )

    formatted_items = []

    # Translate only selected items
    # This avoids unnecessary translation requests
    for item in new_items:

        formatted_items.append(
            format_item(
                item
            )
        )

    message = (
        header
        + "\n\n"
        .join([])
    )

    message = (
        header
        + (
            "\n\n"
            "──────────────"
            "\n\n"
        ).join(
            formatted_items
        )
    )

    # =====================================================
    # SEND
    # =====================================================

    messages = split_messages(
        message
    )

    for part in messages:

        send_telegram(
            part
        )

    # =====================================================
    # MARK ITEMS AS SENT
    # =====================================================

    for item in new_items:

        seen.add(
            make_id(
                item
            )
        )

    save_seen(
        seen
    )

    print(
        "======================================"
    )

    print(
        f"Successfully sent "
        f"{len(new_items)} items."
    )

    print(
        "======================================"
    )


# =========================================================
# START
# =========================================================

if __name__ == "__main__":
    main()
