import os
import re
import json
import html
import hashlib
import calendar
from difflib import SequenceMatcher
from datetime import datetime, timedelta, date, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
import feedparser
from icalendar import Calendar
from deep_translator import GoogleTranslator
from bs4 import BeautifulSoup


# =========================================================
# SETTINGS
# =========================================================

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

STATE_FILE = "seen.json"

TZ = ZoneInfo("Africa/Casablanca")

# Normal news: only last 48 hours
RSS_FRESH_HOURS = 48

# Weekly Tech News
TECH_NEWS_MAX_AGE_DAYS = 8

# Technical events coming soon
EVENT_DAYS_AHEAD = 14

# Maximum news items per daily report
MAX_ITEMS_PER_DAY = 5

# Minimum importance accepted
MIN_IMPORTANCE = 3

# Article text used for detailed summary
ARTICLE_TEXT_MAX = 2400

# Arabic summary length sent to Telegram
SUMMARY_MAX = 1900

HEADERS = {
    "User-Agent": (
        "WikiTechMa-News-Bot/7.0 "
        "(Wikimedia technical community news bot)"
    )
}


# =========================================================
# FILTERS
# =========================================================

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
    "rest api",
    "phabricator",
    "parsoid",
    "visualeditor",
    "wikidata",
    "wikifunctions",
    "abstract wikipedia",
    "security",
    "cybersecurity",
    "privacy",
    "database",
    "infrastructure",
    "data center",
    "datacenter",
    "interface",
    "extension",
    "extensions",
    "javascript",
    "python",
    "lua",
    "machine learning",
    "artificial intelligence",
    "authentication",
]


STRONG_TECH_KEYWORDS = [
    "mediawiki",
    "toolforge",
    "wikimedia cloud",
    "api",
    "phabricator",
    "parsoid",
    "visualeditor",
    "wikifunctions",
    "security",
    "cybersecurity",
    "database",
    "infrastructure",
    "extension",
    "javascript",
    "python",
    "lua",
]


# Helps exclude articles that only contain broad tech-ish wording
NON_TECH_TITLE_KEYWORDS = [
    "classroom",
    "education",
    "teacher",
    "teachers",
    "student",
    "students",
    "cultural heritage",
    "heritage",
    "digitization",
    "digitalization",
    "photo contest",
    "photography",
    "edit-a-thon",
    "editathon",
    "library",
    "museum",
]


# Only major Wikimedia Foundation changes
MAJOR_FOUNDATION_TITLE_KEYWORDS = [
    "board of trustees",
    "chief executive officer",
    "chief executive",
    "ceo",
    "executive director",
    "leadership",
    "annual plan",
    "strategic plan",
    "strategy",
    "governance",
    "restructuring",
    "organizational change",
    "organisation change",
    "security incident",
    "data breach",
    "legal action",
    "lawsuit",
    "major partnership",
    "product and technology",
    "budget",
]


TECH_EVENT_TITLE_KEYWORDS = [
    "hackathon",
    "technical",
    "developer",
    "developers",
    "developer conference",
    "engineering",
    "mediawiki",
    "toolforge",
    "wikimedia cloud",
    "wikidata",
    "wikifunctions",
    "programming",
    "coding",
    "software",
]


CRITICAL_KEYWORDS = [
    "security",
    "cybersecurity",
    "data breach",
    "security incident",
    "outage",
    "infrastructure",
    "data center",
    "datacenter",
    "board of trustees",
    "chief executive officer",
    "ceo",
    "restructuring",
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


TRUSTED_ARTICLE_DOMAINS = {
    "diff.wikimedia.org",
    "wikimediafoundation.org",
    "www.wikimediafoundation.org",
}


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
        flags=re.I | re.S,
    )

    text = re.sub(
        r"<style.*?>.*?</style>",
        " ",
        text,
        flags=re.I | re.S,
    )

    text = re.sub(
        r"<[^>]+>",
        " ",
        text,
    )

    text = re.sub(
        r"\s+",
        " ",
        text,
    )

    return text.strip()


def contains_arabic(text):
    return bool(
        re.search(
            r"[\u0600-\u06FF]",
            text or "",
        )
    )


def is_bad_text(text):
    if not text:
        return False

    lowered = text.lower()

    return any(
        marker in lowered
        for marker in BAD_TEXT_MARKERS
    )


def keyword_matches(text, keyword):
    """
    Match complete English words or phrases.

    Example:
    API matches "MediaWiki API"
    API does NOT match "capital"
    """

    text = (text or "").lower()
    keyword = keyword.lower().strip()

    pattern = (
        r"(?<![a-z0-9])"
        + re.escape(keyword)
        + r"(?![a-z0-9])"
    )

    return bool(
        re.search(
            pattern,
            text,
        )
    )


def has_keyword(text, keywords):
    return any(
        keyword_matches(
            text,
            keyword,
        )
        for keyword in keywords
    )


# =========================================================
# SAFE ARABIC TRANSLATION
# =========================================================

def safe_translate_ar(text):
    text = clean_text(text)

    if not text:
        return ""

    if is_bad_text(text):
        return None

    if contains_arabic(text):
        return text

    text = text[:ARTICLE_TEXT_MAX]

    try:
        translated = GoogleTranslator(
            source="auto",
            target="ar",
        ).translate(text)

        translated = clean_text(
            translated
        )

        if not translated:
            return None

        if is_bad_text(translated):
            print(
                "Translation returned an error page."
            )
            return None

        return translated

    except Exception as exc:
        print(
            f"Translation failed: {exc}"
        )

        return None


# =========================================================
# STORY / DUPLICATE SYSTEM
# =========================================================

def normalize_story_title(title):
    title = clean_text(
        title
    ).lower()

    # Remove words that often change in follow-up headlines
    title = re.sub(
        r"\b(update|updated|new|latest|announcement|announcing)\b",
        " ",
        title,
    )

    title = re.sub(
        r"\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b",
        " ",
        title,
    )

    title = re.sub(
        r"[^a-z0-9\u0600-\u06ff]+",
        " ",
        title,
    )

    title = re.sub(
        r"\s+",
        " ",
        title,
    )

    return title.strip()


def story_key(item):
    domain = urlparse(
        item.get(
            "url",
            "",
        )
    ).netloc.lower()

    normalized = normalize_story_title(
        item.get(
            "original_title"
        )
        or item.get(
            "title",
            "",
        )
    )

    raw = (
        f"{domain}|{normalized}"
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


def item_fingerprint(item):
    raw = (
        item.get("url", "")
        + "|"
        + item.get("title", "")
        + "|"
        + item.get("description", "")
        + "|"
        + item.get("date", "")
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


# Compatibility with older versions of WikiTechMa bot
def legacy_id(item):
    source_id = item.get(
        "source_id"
    )

    if source_id:
        raw = source_id

    else:
        raw = (
            item.get("kind", "")
            + "|"
            + item.get("url", "")
            + "|"
            + item.get("title", "")
        )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()


# =========================================================
# STATE
# =========================================================

def default_state():
    return {
        "seen_fingerprints": [],
        "legacy_seen": [],
        "stories": {},
        "history": [],
        "last_weekly_summary": "",
    }


def load_state():
    state = default_state()

    if not os.path.exists(
        STATE_FILE
    ):
        return state

    try:
        with open(
            STATE_FILE,
            "r",
            encoding="utf-8",
        ) as f:

            data = json.load(f)

        # Old seen.json was a simple list
        if isinstance(
            data,
            list,
        ):
            state[
                "legacy_seen"
            ] = data

            return state

        if isinstance(
            data,
            dict,
        ):

            for key in state:
                if key in data:
                    state[key] = data[key]

        return state

    except Exception as exc:
        print(
            f"State load error: {exc}"
        )

        return state


def save_state(state):
    state[
        "seen_fingerprints"
    ] = state.get(
        "seen_fingerprints",
        [],
    )[-5000:]

    state[
        "legacy_seen"
    ] = state.get(
        "legacy_seen",
        [],
    )[-5000:]

    state[
        "history"
    ] = state.get(
        "history",
        [],
    )[-300:]

    with open(
        STATE_FILE,
        "w",
        encoding="utf-8",
    ) as f:

        json.dump(
            state,
            f,
            ensure_ascii=False,
            indent=2,
        )


# =========================================================
# META-WIKI
# =========================================================

META_API = (
    "https://meta.wikimedia.org/w/api.php"
)


def meta_api(params):
    params = dict(
        params
    )

    params[
        "format"
    ] = "json"

    response = requests.get(
        META_API,
        params=params,
        headers=HEADERS,
        timeout=30,
    )

    response.raise_for_status()

    return response.json()


def parse_meta_page(title):
    try:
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

    except Exception as exc:
        print(
            f"Meta parse error for {title}: {exc}"
        )

        return ""


# =========================================================
# TECH NEWS
# =========================================================

def extract_tech_news_bullets(
    page_html,
):
    if not page_html:
        return []

    soup = BeautifulSoup(
        page_html,
        "html.parser",
    )

    root = (
        soup.select_one(
            ".mw-parser-output"
        )
        or soup
    )

    bullets = []
    active = False

    for element in root.find_all(
        [
            "h2",
            "h3",
            "h4",
            "ul",
        ]
    ):

        if element.name in (
            "h2",
            "h3",
            "h4",
        ):

            heading = clean_text(
                element.get_text(
                    " ",
                    strip=True,
                )
            )

            active = (
                (
                    "آخر أخبار"
                    in heading
                    and (
                        "المحررين"
                        in heading
                        or
                        "المساهمين الفنيين"
                        in heading
                    )
                )
                or
                "Updates for editors"
                in heading
                or
                "Updates for technical contributors"
                in heading
            )

            continue

        if (
            element.name == "ul"
            and active
        ):

            for li in element.find_all(
                "li",
                recursive=False,
            ):

                text = clean_text(
                    li.get_text(
                        " ",
                        strip=True,
                    )
                )

                text = re.sub(
                    r"\[[0-9٠-٩]+\]",
                    "",
                    text,
                ).strip()

                text = re.sub(
                    r"^Image:\s*Recurrent item\s*",
                    "",
                    text,
                    flags=re.I,
                )

                if (
                    len(text) >= 25
                    and text not in bullets
                ):
                    bullets.append(
                        text
                    )

    return bullets[:8]


def fetch_latest_tech_news():
    print(
        "Checking Wikimedia Tech News..."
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
            iter(
                pages.values()
            )
        )

        title = page.get(
            "title",
            "",
        )

        match = re.fullmatch(
            r"Tech/News/(\d{4})/(\d{1,2})",
            title,
        )

        if not match:
            return []

        year = int(
            match.group(1)
        )

        week = int(
            match.group(2)
        )

        try:
            issue_date = (
                date.fromisocalendar(
                    year,
                    week,
                    1,
                )
            )

        except ValueError:
            return []

        today = datetime.now(
            TZ
        ).date()

        if (
            today
            - issue_date
            > timedelta(
                days=TECH_NEWS_MAX_AGE_DAYS
            )
        ):
            return []

        # Prefer official Arabic translation
        arabic_title = (
            f"{title}/ar"
        )

        bullets = (
            extract_tech_news_bullets(
                parse_meta_page(
                    arabic_title
                )
            )
        )

        page_title_for_url = (
            arabic_title
        )

        # Fallback to English
        if not bullets:
            english_bullets = (
                extract_tech_news_bullets(
                    parse_meta_page(
                        title
                    )
                )
            )

            translated = []

            for bullet in english_bullets:
                ar = safe_translate_ar(
                    bullet
                )

                if ar:
                    translated.append(
                        ar
                    )

            bullets = translated
            page_title_for_url = title

        if not bullets:
            return []

        description = "\n".join(
            f"• {bullet}"
            for bullet in bullets
        )

        url = (
            "https://meta.wikimedia.org/wiki/"
            + page_title_for_url.replace(
                " ",
                "_",
            )
        )

        return [{
            "kind": "tech",
            "title": (
                f"الأخبار التقنية: "
                f"{year}-{week:02d}"
            ),
            "original_title": (
                f"Tech News: "
                f"{year}-{week:02d}"
            ),
            "description": description,
            "url": url,
            "date": issue_date.isoformat(),
            "priority": 5,
            "source": "Meta-Wiki",
            "already_arabic": True,
            "source_id": (
                f"tech-news:{title}"
            ),
        }]

    except Exception as exc:
        print(
            f"Tech News error: {exc}"
        )

        return []


# =========================================================
# RSS ARTICLE DATE
# =========================================================

def get_entry_datetime(entry):
    for field in (
        "published_parsed",
        "updated_parsed",
    ):

        value = getattr(
            entry,
            field,
            None,
        )

        if value:
            return datetime.fromtimestamp(
                calendar.timegm(
                    value
                ),
                tz=timezone.utc,
            )

    return None


# =========================================================
# GET DETAILED ARTICLE TEXT
# =========================================================

def fetch_article_text(url):
    try:
        domain = urlparse(
            url
        ).netloc.lower()

        if (
            domain
            not in TRUSTED_ARTICLE_DOMAINS
        ):
            return ""

        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30,
        )

        response.raise_for_status()

        if is_bad_text(
            response.text
        ):
            return ""

        soup = BeautifulSoup(
            response.text,
            "html.parser",
        )

        for tag in soup([
            "script",
            "style",
            "nav",
            "header",
            "footer",
            "form",
            "aside",
        ]):
            tag.decompose()

        container = (
            soup.find("article")
            or soup.find("main")
            or soup.select_one(
                ".entry-content"
            )
            or soup.select_one(
                ".post-content"
            )
            or soup
        )

        paragraphs = []

        total = 0

        for p in container.find_all(
            "p"
        ):

            text = clean_text(
                p.get_text(
                    " ",
                    strip=True,
                )
            )

            if len(text) < 50:
                continue

            lowered = (
                text.lower()
            )

            if any(
                x in lowered
                for x in (
                    "cookie",
                    "subscribe",
                    "privacy policy",
                    "newsletter",
                )
            ):
                continue

            paragraphs.append(
                text
            )

            total += len(
                text
            )

            if (
                total
                >= ARTICLE_TEXT_MAX
                or
                len(paragraphs)
                >= 6
            ):
                break

        return (
            " ".join(
                paragraphs
            )[:ARTICLE_TEXT_MAX]
        )

    except Exception as exc:
        print(
            f"Article fetch error for {url}: {exc}"
        )

        return ""


# =========================================================
# CLASSIFICATION
# =========================================================

def classify_rss_item(title):
    # Exclude non-tech articles unless they contain
    # a strong technical keyword.
    if (
        has_keyword(
            title,
            NON_TECH_TITLE_KEYWORDS,
        )
        and
        not has_keyword(
            title,
            STRONG_TECH_KEYWORDS,
        )
    ):
        return None

    if has_keyword(
        title,
        MAJOR_FOUNDATION_TITLE_KEYWORDS,
    ):
        return "foundation"

    if has_keyword(
        title,
        TECH_TITLE_KEYWORDS,
    ):
        return "tech_article"

    return None


def score_importance(
    kind,
    title,
):
    score = {
        "tech": 5,
        "foundation": 5,
        "tech_article": 4,
        "event": 3,
    }.get(
        kind,
        1,
    )

    if has_keyword(
        title,
        CRITICAL_KEYWORDS,
    ):
        score = 5

    return max(
        1,
        min(
            5,
            score,
        ),
    )


# =========================================================
# FRESH NEWS
# =========================================================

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
        datetime.now(
            timezone.utc
        )
        - timedelta(
            hours=RSS_FRESH_HOURS
        )
    )

    items = []

    for source in feeds:
        try:
            feed = feedparser.parse(
                source["url"],
                request_headers=HEADERS,
            )

            for entry in feed.entries[:30]:
                published = (
                    get_entry_datetime(
                        entry
                    )
                )

                # No verified date = reject
                if not published:
                    continue

                # Old news = reject
                if published < cutoff:
                    continue

                original_title = clean_text(
                    entry.get(
                        "title",
                        "",
                    )
                )

                url = entry.get(
                    "link",
                    "",
                )

                if (
                    not original_title
                    or
                    not url
                ):
                    continue

                kind = classify_rss_item(
                    original_title
                )

                if not kind:
                    continue

                # First try actual article body
                feed_summary = clean_text(
                    entry.get(
                        "summary",
                        entry.get(
                            "description",
                            "",
                        ),
                    )
                )

                article_text = (
                    fetch_article_text(
                        url
                    )
                )

                description = (
                    article_text
                    or
                    feed_summary
                )

                description = (
                    description[
                        :ARTICLE_TEXT_MAX
                    ]
                )

                if (
                    is_bad_text(
                        original_title
                    )
                    or
                    is_bad_text(
                        description
                    )
                ):
                    continue

                priority = (
                    score_importance(
                        kind,
                        original_title,
                    )
                )

                if (
                    priority
                    < MIN_IMPORTANCE
                ):
                    continue

                items.append({
                    "kind": kind,
                    "title": original_title,
                    "original_title": original_title,
                    "description": description,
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

        except Exception as exc:
            print(
                f"{source['name']} error: {exc}"
            )

    return items


# =========================================================
# TECHNICAL EVENTS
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
            timeout=30,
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

            original_title = clean_text(
                component.get(
                    "summary",
                    "",
                )
            )

            description = clean_text(
                component.get(
                    "description",
                    "",
                )
            )

            start_property = (
                component.get(
                    "dtstart"
                )
            )

            if (
                not original_title
                or
                not start_property
            ):
                continue

            start = (
                start_property
                .decoded
            )

            if isinstance(
                start,
                datetime,
            ):
                event_date = (
                    start.date()
                )

            elif isinstance(
                start,
                date,
            ):
                event_date = start

            else:
                continue

            # Past event
            if (
                event_date
                < today
            ):
                continue

            # Too far away
            if (
                event_date
                > max_date
            ):
                continue

            if not has_keyword(
                original_title,
                TECH_EVENT_TITLE_KEYWORDS,
            ):
                continue

            event_url = clean_text(
                component.get(
                    "url",
                    "",
                )
            )

            if not event_url:
                event_url = (
                    "https://meta.wikimedia.org/"
                    "wiki/Events_calendar"
                )

            items.append({
                "kind": "event",
                "title": original_title,
                "original_title": original_title,
                "description": (
                    description[
                        :ARTICLE_TEXT_MAX
                    ]
                ),
                "url": event_url,
                "date": (
                    event_date
                    .isoformat()
                ),
                "priority": (
                    score_importance(
                        "event",
                        original_title,
                    )
                ),
                "source": (
                    "Wikimedia Events"
                ),
                "source_id": (
                    f"event:"
                    f"{original_title}:"
                    f"{event_date.isoformat()}"
                ),
            })

    except Exception as exc:
        print(
            f"Events error: {exc}"
        )

    return items


# =========================================================
# IMPORTANCE
# =========================================================

def importance_label(
    score,
):
    labels = {
        5: "عالية جدًا",
        4: "عالية",
        3: "متوسطة",
        2: "منخفضة",
        1: "منخفضة",
    }

    return labels.get(
        score,
        "متوسطة",
    )


# =========================================================
# WHY IT MATTERS
# =========================================================

def why_it_matters(item):
    title = (
        item.get(
            "original_title"
        )
        or
        item.get(
            "title",
            "",
        )
    )

    kind = item.get(
        "kind"
    )

    if has_keyword(
        title,
        [
            "security",
            "cybersecurity",
            "data breach",
            "security incident",
        ],
    ):
        return (
            "لأنه مرتبط بأمان مشاريع ويكيميديا "
            "أو حماية بيانات المستخدمين والمساهمين."
        )

    if has_keyword(
        title,
        [
            "api",
            "mediawiki",
            "extension",
            "javascript",
            "python",
            "lua",
            "parsoid",
        ],
    ):
        return (
            "لأنه قد يؤثر مباشرة على الأدوات والبوتات "
            "والإضافات أو طريقة عمل المحررين والمطورين."
        )

    if has_keyword(
        title,
        [
            "toolforge",
            "wikimedia cloud",
            "infrastructure",
            "database",
            "data center",
            "datacenter",
        ],
    ):
        return (
            "لأنه يمس البنية التحتية والخدمات التي "
            "تعتمد عليها أدوات ومشاريع ويكيميديا."
        )

    if kind == "foundation":
        return (
            "لأنه تغيير مؤسساتي كبير قد يؤثر على "
            "توجهات مؤسسة ويكيميديا أو قراراتها أو أولوياتها."
        )

    if kind == "event":
        return (
            "لأنه حدث تقني قريب ومهم للمطورين "
            "وأصحاب الأدوات والمساهمين التقنيين."
        )

    if kind == "tech":
        return (
            "لأنه يلخص التغييرات التقنية الرسمية التي قد "
            "تؤثر على المحررين والمطورين خلال هذا الأسبوع."
        )

    return (
        "لأنه مستجد تقني مباشر مرتبط بمنتجات "
        "أو بنية أو أدوات ويكيميديا."
    )


# =========================================================
# FORMAT
# =========================================================

def format_item(
    item,
    is_update=False,
):
    original_title = item.get(
        "original_title",
        item["title"],
    )

    # Official Arabic Tech News
    if item.get(
        "already_arabic"
    ):
        arabic_title = (
            item["title"]
        )

        arabic_summary = item.get(
            "description",
            "",
        )

    else:
        arabic_title = (
            safe_translate_ar(
                item["title"]
            )
        )

        if not arabic_title:
            return None

        source_text = (
            item.get(
                "description",
                "",
            )
        )

        arabic_summary = (
            safe_translate_ar(
                source_text
            )
            if source_text
            else ""
        )

        # Avoid incomplete/broken messages
        if (
            source_text
            and
            not arabic_summary
        ):
            return None

    if (
        is_bad_text(
            arabic_title
        )
        or
        is_bad_text(
            arabic_summary
        )
    ):
        return None

    if (
        len(arabic_summary)
        > SUMMARY_MAX
    ):
        arabic_summary = (
            arabic_summary[
                :SUMMARY_MAX - 3
            ]
            + "..."
        )

    if is_update:
        icon = "🔄"
        label = "تحديث مهم"

    elif (
        item["kind"]
        == "tech"
    ):
        icon = "💻"
        label = "الأخبار التقنية"

    elif (
        item["kind"]
        == "tech_article"
    ):
        icon = "🛠️"
        label = "مستجد تقني"

    elif (
        item["kind"]
        == "foundation"
    ):
        icon = "🏛️"
        label = (
            "تغيير مهم في مؤسسة ويكيميديا"
        )

    elif (
        item["kind"]
        == "event"
    ):
        icon = "📅"
        label = "حدث تقني قادم"

    else:
        return None

    message = (
        f"{icon} {label}\n"
        f"{arabic_title}\n"
        f"🌐 العنوان الأصلي: {original_title}\n"
        f"⭐ الأهمية: "
        f"{importance_label(item.get('priority', 3))}"
    )

    if item.get(
        "date"
    ):
        message += (
            f"\n📆 "
            f"{item['date']}"
        )

    if item.get(
        "source"
    ):
        message += (
            f"\n📌 "
            f"{item['source']}"
        )

    if arabic_summary:
        message += (
            "\n\n📝 الملخص:\n"
            + arabic_summary
        )

    message += (
        "\n\n💡 لماذا هذا مهم؟\n"
        + why_it_matters(
            item
        )
    )

    message += (
        "\n\n🔗 المصدر الأصلي:\n"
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
            response.text
        )

    response.raise_for_status()


def split_messages(
    text,
    limit=3900,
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

        if (
            len(candidate)
            > limit
        ):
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
# HISTORY
# =========================================================

def record_history(
    state,
    item,
    is_update,
):
    state[
        "history"
    ].append({
        "sent_at":
            datetime.now(
                TZ
            ).isoformat(),

        "title":
            item.get(
                "title",
                "",
            ),

        "original_title":
            item.get(
                "original_title",
                item.get(
                    "title",
                    "",
                ),
            ),

        "url":
            item.get(
                "url",
                "",
            ),

        "kind":
            item.get(
                "kind",
                "",
            ),

        "priority":
            item.get(
                "priority",
                3,
            ),

        "source":
            item.get(
                "source",
                "",
            ),

        "is_update":
            bool(
                is_update
            ),
    })


# =========================================================
# SELECT NEW ITEMS
# =========================================================

def select_daily_items(
    items,
    state,
):
    selected = []

    seen_fingerprints = set(
        state.get(
            "seen_fingerprints",
            [],
        )
    )

    legacy_seen = set(
        state.get(
            "legacy_seen",
            [],
        )
    )

    stories = state.setdefault(
        "stories",
        {},
    )

    items.sort(
        key=lambda item: (
            item.get(
                "priority",
                0,
            ),
            item.get(
                "date",
                "",
            ),
        ),
        reverse=True,
    )

    for item in items:
        fingerprint = (
            item_fingerprint(
                item
            )
        )

        # Exact duplicate
        if (
            fingerprint
            in seen_fingerprints
        ):
            continue

        # Prevent old v5/v6 messages from being resent
        if (
            legacy_id(
                item
            )
            in legacy_seen
        ):
            continue

        skey = (
            story_key(
                item
            )
        )

        previous = stories.get(
            skey
        )

        is_update = False

        if previous:
            if (
                previous.get(
                    "fingerprint"
                )
                == fingerprint
            ):
                continue

            current_sample = clean_text(
                item.get(
                    "description",
                    "",
                )
            )[:1200]

            old_sample = previous.get(
                "content_sample",
                "",
            )

            # Minor edit: do not resend it
            if (
                old_sample
                and
                current_sample
            ):
                similarity = (
                    SequenceMatcher(
                        None,
                        old_sample,
                        current_sample,
                    )
                    .ratio()
                )

                if (
                    similarity
                    >= 0.92
                ):
                    continue

            # Same story, meaningful change
            is_update = True

        formatted = format_item(
            item,
            is_update=is_update,
        )

        if not formatted:
            continue

        selected.append((
            item,
            formatted,
            fingerprint,
            skey,
            is_update,
        ))

        if (
            len(selected)
            >= MAX_ITEMS_PER_DAY
        ):
            break

    return selected


# =========================================================
# SAVE SENT STORIES
# =========================================================

def apply_sent_items_to_state(
    state,
    selected,
):
    now_iso = (
        datetime.now(
            TZ
        ).isoformat()
    )

    seen = state.setdefault(
        "seen_fingerprints",
        [],
    )

    stories = state.setdefault(
        "stories",
        {},
    )

    for (
        item,
        _,
        fingerprint,
        skey,
        is_update,
    ) in selected:

        seen.append(
            fingerprint
        )

        stories[
            skey
        ] = {
            "fingerprint":
                fingerprint,

            "last_sent":
                now_iso,

            "url":
                item.get(
                    "url",
                    "",
                ),

            "title":
                item.get(
                    "original_title",
                    item.get(
                        "title",
                        "",
                    ),
                ),

            "content_sample":
                clean_text(
                    item.get(
                        "description",
                        "",
                    )
                )[:1200],
        }

        record_history(
            state,
            item,
            is_update,
        )


# =========================================================
# WEEKLY SUMMARY
# =========================================================

def maybe_send_weekly_summary(
    state,
):
    now = datetime.now(
        TZ
    )

    # Sunday only
    if (
        now.weekday()
        != 6
    ):
        return False

    iso_year, iso_week, _ = (
        now.isocalendar()
    )

    week_id = (
        f"{iso_year}-"
        f"W{iso_week:02d}"
    )

    # Don't send weekly summary twice
    if (
        state.get(
            "last_weekly_summary"
        )
        == week_id
    ):
        return False

    cutoff = (
        now
        - timedelta(
            days=7
        )
    )

    candidates = []

    for entry in state.get(
        "history",
        [],
    ):
        try:
            sent_at = (
                datetime.fromisoformat(
                    entry[
                        "sent_at"
                    ]
                )
            )

        except Exception:
            continue

        if (
            sent_at
            >= cutoff
        ):
            candidates.append(
                entry
            )

    # No history this week
    if not candidates:
        state[
            "last_weekly_summary"
        ] = week_id

        return False

    candidates.sort(
        key=lambda x: (
            x.get(
                "priority",
                0,
            ),
            x.get(
                "sent_at",
                "",
            ),
        ),
        reverse=True,
    )

    top = (
        candidates[:5]
    )

    lines = [
        "📊 ملخص WikiTechMa الأسبوعي",

        (
            f"📆 الأسبوع "
            f"{iso_week} من "
            f"{iso_year}"
        ),

        "",

        (
            "أهم المستجدات التقنية "
            "والتغييرات الكبيرة التي نُشرت "
            "خلال آخر 7 أيام:"
        ),

        "",
    ]

    for index, entry in enumerate(
        top,
        start=1,
    ):
        prefix = (
            "🔄"
            if entry.get(
                "is_update"
            )
            else "•"
        )

        lines.append(
            f"{index}. "
            f"{prefix} "
            f"{entry.get('original_title') or entry.get('title')}\n"
            f"   ⭐ "
            f"{importance_label(entry.get('priority', 3))}\n"
            f"   🔗 "
            f"{entry.get('url', '')}"
        )

    send_telegram(
        "\n\n".join(
            lines
        )
    )

    state[
        "last_weekly_summary"
    ] = week_id

    return True


# =========================================================
# MAIN
# =========================================================

def main():
    print(
        "======================================"
    )

    print(
        "WikiTechMa News Bot v7"
    )

    print(
        "======================================"
    )

    state = load_state()

    items = []

    # Official Tech News
    items.extend(
        fetch_latest_tech_news()
    )

    # Last 48 hours
    items.extend(
        fetch_fresh_news()
    )

    # Upcoming technical events
    items.extend(
        fetch_technical_events()
    )

    # =====================================================
    # SAME-RUN DUPLICATES
    # =====================================================

    unique = {}

    for item in items:
        fingerprint = (
            item_fingerprint(
                item
            )
        )

        if (
            fingerprint
            not in unique
        ):
            unique[
                fingerprint
            ] = item

    items = list(
        unique.values()
    )

    # =====================================================
    # SELECT
    # =====================================================

    selected = (
        select_daily_items(
            items,
            state,
        )
    )

    # =====================================================
    # DAILY REPORT
    # =====================================================

    if selected:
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
            "والتغييرات المهمة في ويكيميديا"
        )

        separator = (
            "\n\n──────────────\n\n"
        )

        body = separator.join(
            formatted
            for (
                _,
                formatted,
                _,
                _,
                _,
            )
            in selected
        )

        final_message = (
            header
            + "\n\n"
            + body
        )

        for part in split_messages(
            final_message
        ):
            send_telegram(
                part
            )

        apply_sent_items_to_state(
            state,
            selected,
        )

        print(
            f"Sent "
            f"{len(selected)} "
            f"daily items."
        )

    else:
        print(
            "No new relevant Wikimedia technical news."
        )

    # =====================================================
    # WEEKLY SUMMARY
    # =====================================================

    maybe_send_weekly_summary(
        state
    )

    # =====================================================
    # SAVE STATE
    # =====================================================

    save_state(
        state
    )


if __name__ == "__main__":
    main()
