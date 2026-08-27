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
from bs4 import BeautifulSoup


TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

SEEN_FILE = "seen.json"

TZ = ZoneInfo("Africa/Casablanca")

RSS_FRESH_HOURS = 48
TECH_NEWS_MAX_AGE_DAYS = 8
EVENT_DAYS_AHEAD = 30
MAX_ITEMS_PER_DAY = 5

HEADERS = {
    "User-Agent": (
        "WikiTechMa-News-Bot/4.0 "
        "(Wikimedia technical community news bot)"
    )
}


TECH_TITLE_KEYWORDS = [
    "mediawiki",
    "tech news",
    "technical",
    "developer",
    "developers",
    "engineering",
    "software",
    "toolforge",
    "wikimedia cloud",
    "cloud services",
    "api",
    "phabricator",
    "parsoid",
    "visualeditor",
    "security",
    "privacy",
    "database",
    "infrastructure",
    "datacenter",
    "data center",
    "interface",
    "extension",
    "javascript",
    "python",
    "lua",
    "wikidata",
    "abstract wikipedia",
    "machine learning",
    "artificial intelligence",
]


MAJOR_FOUNDATION_TITLE_KEYWORDS = [
    "board of trustees",
    "chief executive officer",
    "chief executive",
    "ceo",
    "executive director",
    "leadership",
    "annual plan",
    "strategy",
    "strategic plan",
    "governance",
    "restructuring",
    "organizational change",
    "organisation change",
    "security incident",
    "data breach",
    "lawsuit",
    "legal action",
    "major partnership",
    "product and technology",
    "budget",
]


TECH_EVENT_TITLE_KEYWORDS = [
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
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)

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
    text = clean_text(text)

    if not text or is_bad_text(text):
        return None

    if contains_arabic(text):
        return text

    text = text[:1000]

    try:
        translated = GoogleTranslator(
            source="auto",
            target="ar"
        ).translate(text)

        translated = clean_text(translated)

        if not translated or is_bad_text(translated):
            print(
                "Translation failed or returned an error page."
            )
            return None

        return translated

    except Exception as e:
        print(f"Translation failed: {e}")
        return None


def make_id(item):
    unique_value = item.get("source_id") or (
        item.get("kind", "")
        + "|"
        + item.get("url", "")
        + "|"
        + item.get("title", "")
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
        print(f"seen.json error: {e}")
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


def parse_page_html(title):
    data = meta_api({
        "action": "parse",
        "page": title,
        "prop": "text",
        "redirects": 1,
    })

    return (
        data
        .get("parse", {})
        .get("text", {})
        .get("*", "")
    )


def extract_tech_news_bullets(page_html, arabic=True):
    if not page_html:
        return []

    soup = BeautifulSoup(
        page_html,
        "html.parser"
    )

    root = (
        soup.select_one(".mw-parser-output")
        or soup
    )

    if arabic:
        section_markers = [
            "آخر أخبار تُهّم المحررين",
            "آخر أخبار تهم المحررين",
            "آخر أخبار تهمّ المحررين",
            "آخر أخبار تُهّم المساهمين الفنيين",
            "آخر أخبار تهم المساهمين الفنيين",
            "آخر أخبار تهمّ المساهمين الفنيين",
            "تحديثات للمحررين",
            "تحديثات للمساهمين الفنيين",
        ]
    else:
        section_markers = [
            "updates for editors",
            "updates for technical contributors",
            "weekly highlight",
        ]

    active = False
    bullets = []

    for node in root.find_all(
        ["h2", "h3", "h4", "li"]
    ):
        if node.name in (
            "h2",
            "h3",
            "h4"
        ):
            heading = clean_text(
                node.get_text(
                    " ",
                    strip=True
                )
            )

            heading_cmp = (
                heading
                if arabic
                else heading.lower()
            )

            active = any(
                marker in heading_cmp
                for marker in section_markers
            )

            continue

        if (
            node.name == "li"
            and active
        ):
            text = clean_text(
                node.get_text(
                    " ",
                    strip=True
                )
            )

            if not text:
                continue

            text = re.sub(
                r"^Image:\s*Recurrent item\s*",
                "",
                text,
                flags=re.I
            )

            text = re.sub(
                r"\[[0-9٠-٩]+\]",
                "",
                text
            ).strip()

            if (
                text
                and text not in bullets
            ):
                bullets.append(text)

    return bullets


def fetch_latest_tech_news():
    print(
        "Checking latest Wikimedia Tech News..."
    )

    try:
        data = meta_api({
            "action": "query",
            "titles": "Tech/News/Latest",
            "redirects": 1,
            "prop": "info",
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

        match = re.fullmatch(
            r"Tech/News/(\d{4})/(\d{1,2})",
            title
        )

        if not match:
            print(
                f"Unexpected Tech News title: {title}"
            )
            return []

        issue_year = int(
            match.group(1)
        )

        issue_week = int(
            match.group(2)
        )

        try:
            issue_date = (
                date.fromisocalendar(
                    issue_year,
                    issue_week,
                    1
                )
            )

        except ValueError:
            return []

        today = datetime.now(
            TZ
        ).date()

        if (
            today - issue_date
            > timedelta(
                days=TECH_NEWS_MAX_AGE_DAYS
            )
        ):
            print(
                "Latest Tech News issue is too old."
            )
            return []

        arabic_title = (
            f"{title}/ar"
        )

        arabic_html = parse_page_html(
            arabic_title
        )

        bullets = (
            extract_tech_news_bullets(
                arabic_html,
                arabic=True
            )
        )

        url_title = arabic_title

        if not bullets:
            print(
                "Arabic Tech News not found; "
                "trying English."
            )

            english_html = parse_page_html(
                title
            )

            english_bullets = (
                extract_tech_news_bullets(
                    english_html,
                    arabic=False
                )
            )

            translated = []

            for bullet in english_bullets[:8]:
                ar = safe_translate_ar(
                    bullet
                )

                if ar:
                    translated.append(ar)

            bullets = translated
            url_title = title

        if not bullets:
            print(
                "No Tech News content found."
            )
            return []

        bullets = bullets[:8]

        description = "\n".join(
            f"• {bullet}"
            for bullet in bullets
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
                f"الأخبار التقنية: "
                f"{issue_year}-{issue_week:02d}"
            ),
            "description": description,
            "url": url,
            "date": issue_date.isoformat(),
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


def get_entry_datetime(entry):
    for field in (
        "published_parsed",
        "updated_parsed"
    ):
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


def title_has_keyword(
    title,
    keywords
):
    title = title.lower()

    return any(
        keyword in title
        for keyword in keywords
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
                published = (
                    get_entry_datetime(
                        entry
                    )
                )

                if (
                    not published
                    or published < cutoff
                ):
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

                if not title or not url:
                    continue

                if (
                    is_bad_text(title)
                    or is_bad_text(
                        description
                    )
                ):
                    continue

                tech_match = (
                    title_has_keyword(
                        title,
                        TECH_TITLE_KEYWORDS
                    )
                )

                foundation_match = (
                    title_has_keyword(
                        title,
                        MAJOR_FOUNDATION_TITLE_KEYWORDS
                    )
                )

                # مهم:
                # الفلترة تعتمد على العنوان نفسه،
                # ماشي كلمة عابرة داخل المقال.
                if not (
                    tech_match
                    or foundation_match
                ):
                    continue

                kind = (
                    "foundation"
                    if foundation_match
                    else "tech_article"
                )

                priority = (
                    90
                    if foundation_match
                    else 80
                )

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
                    "source": (
                        source["name"]
                    ),
                    "source_id": (
                        f"rss:{url}"
                    ),
                })

        except Exception as e:
            print(
                f"{source['name']} error: {e}"
            )

    return items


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

        calendar_data = (
            Calendar.from_ical(
                response.content
            )
        )

        for component in (
            calendar_data.walk()
        ):
            if (
                component.name
                != "VEVENT"
            ):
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

            start_property = (
                component.get(
                    "dtstart"
                )
            )

            if (
                not title
                or not start_property
            ):
                continue

            start = (
                start_property.decoded
            )

            if isinstance(
                start,
                datetime
            ):
                event_date = (
                    start.date()
                )

            elif isinstance(
                start,
                date
            ):
                event_date = start

            else:
                continue

            if (
                event_date < today
                or event_date > max_date
            ):
                continue

            # الحدث نفسه خاص يكون تقني
            if not title_has_keyword(
                title,
                TECH_EVENT_TITLE_KEYWORDS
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
                "date": (
                    event_date.isoformat()
                ),
                "priority": 70,
                "source_id": (
                    f"event:{title}:"
                    f"{event_date.isoformat()}"
                ),
            })

    except Exception as e:
        print(
            f"Events error: {e}"
        )

    return items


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

        if not title:
            print(
                "Item skipped: "
                "translation failed."
            )
            return None

        description = ""

        if item.get(
            "description"
        ):
            translated = (
                safe_translate_ar(
                    item["description"]
                )
            )

            if translated:
                description = translated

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
        label = (
            "تغيير مهم في مؤسسة ويكيميديا"
        )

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
        if len(description) > 1800:
            description = (
                description[:1797]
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


def main():
    print(
        "======================================"
    )
    print(
        "WikiTechMa News Bot v4"
    )
    print(
        "======================================"
    )

    seen = load_seen()

    items = []

    items.extend(
        fetch_latest_tech_news()
    )

    items.extend(
        fetch_fresh_news()
    )

    items.extend(
        fetch_technical_events()
    )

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

        # ممنوع التكرار نهائيا
        if item_id in seen:
            continue

        message = format_item(
            item
        )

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

    if not formatted:
        print(
            "No new relevant Wikimedia technical news."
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
        "أحدث المستجدات التقنية "
        "والتغييرات المهمة في ويكيميديا\n\n"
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

    # غير اللي تصيفط بنجاح هو اللي يتحفظ
    for item in sent_items:
        seen.add(
            make_id(item)
        )

    save_seen(
        seen
    )

    print(
        f"Successfully sent "
        f"{len(sent_items)} new items."
    )


if __name__ == "__main__":
    main()
