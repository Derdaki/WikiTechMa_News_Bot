import os
import re
import json
import html
import hashlib
import calendar
from datetime import datetime, timedelta, date, timezone
from difflib import SequenceMatcher
from urllib.parse import urlparse, quote
from zoneinfo import ZoneInfo

import requests
import feedparser
from icalendar import Calendar
from bs4 import BeautifulSoup

# =========================================================
# SETTINGS
# =========================================================
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = "seen.json"
TZ = ZoneInfo("Africa/Casablanca")

RSS_FRESH_HOURS = 48
CHANGELOG_FRESH_DAYS = 3
EVENT_DAYS_AHEAD = 30
EVENT_SEARCH_EDIT_DAYS = 7
MAX_ITEMS_PER_DAY = 6
SUMMARY_SOURCE_MAX = 2600
SUMMARY_EN_MAX = 1700

HEADERS = {
    "User-Agent": "WikiTechMa-News-Bot/9.0 (Wikimedia technical community bot; contact via Meta-Wiki WikiTechMa)"
}

# =========================================================
# OFFICIAL SOURCES
# =========================================================
META_API = "https://meta.wikimedia.org/w/api.php"
MEDIAWIKI_API = "https://www.mediawiki.org/w/api.php"
WIKITECH_API = "https://wikitech.wikimedia.org/w/api.php"
STATUS_INCIDENTS_API = "https://www.wikimediastatus.net/api/v2/incidents.json"
STATUS_MAINT_API = "https://www.wikimediastatus.net/api/v2/scheduled-maintenances/upcoming.json"
TOOLFORGE_CHANGELOG_URL = "https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog"
API_CHANGELOG_URL = "https://www.mediawiki.org/wiki/Wikimedia_APIs/Changelog"
MEDIAWIKI_RELEASE_URL = "https://www.mediawiki.org/wiki/Release_notes"

# =========================================================
# FILTERS
# =========================================================
TECH_KEYWORDS = [
    "mediawiki", "tech news", "technical", "developer", "developers",
    "engineering", "software", "toolforge", "wikimedia cloud", "cloud vps",
    "api", "rest api", "phabricator", "parsoid", "visualeditor", "wikidata",
    "wikifunctions", "abstract wikipedia", "security", "cybersecurity",
    "privacy", "database", "infrastructure", "data center", "datacenter",
    "extension", "javascript", "python", "lua", "machine learning",
    "artificial intelligence", "authentication", "deployment", "kubernetes",
    "opensearch", "elasticsearch", "buildpack", "components-api", "jobs-api",
    "jobs-cli", "builds-api", "cloud services", "sre", "site reliability",
]

STRONG_TECH_KEYWORDS = [
    "mediawiki", "tech news", "toolforge", "wikimedia cloud", "cloud vps",
    "api", "rest api", "phabricator", "parsoid", "visualeditor",
    "wikifunctions", "abstract wikipedia", "security", "cybersecurity",
    "database", "infrastructure", "kubernetes", "opensearch", "elasticsearch",
    "developer", "developers", "engineering", "software", "extension",
    "javascript", "python", "lua", "deployment", "buildpack", "components-api",
    "jobs-api", "jobs-cli", "builds-api", "sre", "site reliability", "hackathon",
]

MAJOR_FOUNDATION_KEYWORDS = [
    "board of trustees", "chief executive", "chief executive officer", "ceo",
    "executive director", "leadership", "annual plan", "strategic plan",
    "strategy", "governance", "restructuring", "organizational change",
    "organisation change", "security incident", "data breach", "lawsuit",
    "legal action", "product and technology", "budget", "major partnership",
]

TECH_EVENT_KEYWORDS = [
    "hackathon", "technical", "technology", "developer", "developers",
    "engineering", "mediawiki", "toolforge", "wikimedia cloud", "wikidata",
    "wikifunctions", "programming", "coding", "software", "api",
]

MOROCCO_KEYWORDS = [
    "morocco", "maroc", "المغرب", "مغربي", "مغربية", "wikitechma",
    "wikimedia morocco", "wikimedia ma", "darija", "tamazight", "amazigh",
    "الدارجة", "الأمازيغية", "المغربية",
]

REGIONAL_KEYWORDS = [
    "mena", "middle east", "north africa", "africa", "arabic", "arab world",
    "الشرق الأوسط", "شمال أفريقيا", "إفريقيا", "أفريقيا", "العربية",
]

NON_TECH_HINTS = [
    "classroom", "teacher", "student", "cultural heritage", "photo contest",
    "photography", "edit-a-thon", "editathon", "museum", "library",
]

BAD_TEXT_MARKERS = [
    "error 500", "server error", "that's an error", "that’s an error",
    "please try again later", "that's all we know", "that’s all we know",
    "<!doctype html", "<html",
]

TRUSTED_ARTICLE_DOMAINS = {
    "diff.wikimedia.org", "wikimediafoundation.org", "www.wikimediafoundation.org",
    "techblog.wikimedia.org"
}

# =========================================================
# HELPERS
# =========================================================
def now_utc():
    return datetime.now(timezone.utc)


def clean_text(text):
    if not text:
        return ""
    text = html.unescape(str(text))
    text = re.sub(r"<script.*?>.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style.*?>.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def is_bad_text(text):
    """Return True when a source/response looks like an error page."""
    if not text:
        return False
    lowered = str(text).lower()
    return any(marker in lowered for marker in BAD_TEXT_MARKERS)


def keyword_matches(text, keyword):
    """Match complete words/phrases; for example, 'api' will not match 'capital'."""
    text = (text or "").lower()
    keyword = (keyword or "").lower().strip()
    if not keyword:
        return False
    pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
    return bool(re.search(pattern, text))


def has_keyword(text, keywords):
    return any(keyword_matches(text, keyword) for keyword in keywords)


def count_keywords(text, keywords):
    """Count distinct matching keywords/phrases."""
    return sum(1 for keyword in keywords if keyword_matches(text, keyword))


def parse_iso_datetime(value):
    """Parse ISO-8601 timestamps from Wikimedia APIs/status pages safely."""
    if not value:
        return None

    value = str(value).strip()

    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"

        dt = datetime.fromisoformat(value)

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)

        return dt

    except (ValueError, TypeError):
        for fmt in (
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                dt = datetime.strptime(value, fmt)
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass

    return None


def relevance_boost(text):
    score = 0
    if has_keyword(text, MOROCCO_KEYWORDS):
        score += 3
    if has_keyword(text, REGIONAL_KEYWORDS):
        score += 1
    return score


def normalize_title(title):
    title = clean_text(title).lower()
    title = re.sub(r"\b(update|updated|new|latest|announcement|announcing|official)\b", " ", title)
    title = re.sub(r"\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b", " ", title)
    title = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", title)
    return re.sub(r"\s+", " ", title).strip()


def title_tokens(title):
    stop = {"the", "a", "an", "and", "or", "of", "for", "to", "in", "on", "with", "from", "wikimedia", "wikipedia"}
    return {x for x in normalize_title(title).split() if len(x) > 2 and x not in stop}


def titles_similar(a, b):
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = title_tokens(a), title_tokens(b)
    union = ta | tb
    jac = len(ta & tb) / len(union) if union else 0
    return seq >= 0.88 or (len(ta & tb) >= 3 and jac >= 0.72)


def canonical_id(item):
    raw = item.get("source_id") or f"{item.get('url','')}|{item.get('title','')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def legacy_id(item):
    raw = item.get("source_id") or f"{item.get('kind','')}|{item.get('url','')}|{item.get('title','')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def legacy_fingerprint(item):
    raw = f"{item.get('url','')}|{item.get('title','')}|{item.get('description','')}|{item.get('date','')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()

# =========================================================
# STATE / DEDUP
# =========================================================
def default_state():
    return {
        "seen_ids": [],
        "legacy_seen": [],
        "legacy_fingerprints": [],
        "stories": [],
        "history": [],
        "last_weekly_summary": "",
    }


def load_state():
    state = default_state()
    if not os.path.exists(STATE_FILE):
        return state
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            state["legacy_seen"] = data
            return state
        if not isinstance(data, dict):
            return state
        state["seen_ids"] = data.get("seen_ids", [])
        state["legacy_seen"] = data.get("legacy_seen", [])
        state["legacy_fingerprints"] = data.get("legacy_fingerprints", data.get("seen_fingerprints", []))
        state["history"] = data.get("history", [])
        state["last_weekly_summary"] = data.get("last_weekly_summary", "")
        old_stories = data.get("stories", [])
        if isinstance(old_stories, list):
            state["stories"] = old_stories
        elif isinstance(old_stories, dict):
            for value in old_stories.values():
                if isinstance(value, dict):
                    state["stories"].append({
                        "title": value.get("title", ""),
                        "url": value.get("url", ""),
                        "sent_at": value.get("last_sent", ""),
                    })
        return state
    except Exception as exc:
        print(f"State load error: {exc}")
        return state


def save_state(state):
    state["seen_ids"] = state.get("seen_ids", [])[-8000:]
    state["legacy_seen"] = state.get("legacy_seen", [])[-5000:]
    state["legacy_fingerprints"] = state.get("legacy_fingerprints", [])[-5000:]
    state["stories"] = state.get("stories", [])[-1000:]
    state["history"] = state.get("history", [])[-500:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def is_duplicate(item, state):
    cid = canonical_id(item)
    if cid in set(state.get("seen_ids", [])):
        return True
    if legacy_id(item) in set(state.get("legacy_seen", [])):
        return True
    if legacy_fingerprint(item) in set(state.get("legacy_fingerprints", [])):
        return True

    # Rolling changelogs use exact entry IDs; don't suppress future entries just because title is same.
    if item.get("allow_same_title"):
        return False

    cutoff = datetime.now(TZ) - timedelta(days=45)
    for story in state.get("stories", []):
        sent_at = parse_iso_datetime(story.get("sent_at", ""))
        if sent_at and sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=TZ)
        if sent_at and sent_at < cutoff:
            continue
        if item.get("url") and story.get("url") == item.get("url"):
            return True
        if titles_similar(item.get("original_title") or item.get("title", ""), story.get("title", "")):
            return True
    return False


def record_sent(item, state):
    state.setdefault("seen_ids", []).append(canonical_id(item))
    state.setdefault("stories", []).append({
        "title": item.get("original_title") or item.get("title", ""),
        "url": item.get("url", ""),
        "sent_at": datetime.now(TZ).isoformat(),
    })
    state.setdefault("history", []).append({
        "title": item.get("title", ""),
        "original_title": item.get("original_title", item.get("title", "")),
        "url": item.get("url", ""),
        "kind": item.get("kind", ""),
        "priority": item.get("priority", 3),
        "source": item.get("source", ""),
        "morocco": bool(item.get("morocco")),
        "sent_at": datetime.now(TZ).isoformat(),
    })

# =========================================================
# MEDIAWIKI API HELPERS
# =========================================================
def mw_api(api_url, params):
    p = dict(params)
    p["format"] = "json"
    response = requests.get(api_url, params=p, headers=HEADERS, timeout=30)
    response.raise_for_status()
    return response.json()


def parse_wiki_page(api_url, title):
    try:
        data = mw_api(api_url, {
            "action": "parse", "page": title, "prop": "text", "redirects": 1
        })
        return data.get("parse", {}).get("text", {}).get("*", "")
    except Exception as exc:
        print(f"Parse error {title}: {exc}")
        return ""


def page_revision(api_url, title):
    try:
        data = mw_api(api_url, {
            "action": "query", "titles": title, "prop": "revisions",
            "rvprop": "ids|timestamp", "redirects": 1,
        })
        pages = data.get("query", {}).get("pages", {})
        if not pages:
            return None
        page = next(iter(pages.values()))
        revs = page.get("revisions", [])
        if not revs:
            return None
        return revs[0]
    except Exception as exc:
        print(f"Revision error {title}: {exc}")
        return None

# =========================================================
# TECH NEWS
# =========================================================
def extract_tech_news_bullets(page_html):
    if not page_html:
        return []
    soup = BeautifulSoup(page_html, "html.parser")
    root = soup.select_one(".mw-parser-output") or soup
    bullets, active = [], False
    for el in root.find_all(["h2", "h3", "h4", "ul"]):
        if el.name in {"h2", "h3", "h4"}:
            heading = clean_text(el.get_text(" ", strip=True))
            active = (
                ("آخر أخبار" in heading and ("المحررين" in heading or "المساهمين الفنيين" in heading))
                or "Updates for editors" in heading
                or "Updates for technical contributors" in heading
                or "Weekly highlight" in heading
            )
            continue
        if el.name == "ul" and active:
            for li in el.find_all("li", recursive=False):
                text = clean_text(li.get_text(" ", strip=True))
                text = re.sub(r"\[[0-9٠-٩]+\]", "", text).strip()
                text = re.sub(r"^Image:\s*Recurrent item\s*", "", text, flags=re.I)
                if len(text) >= 25 and text not in bullets:
                    bullets.append(text)
    if not bullets:
        # Fallback if section headings changed.
        for li in root.find_all("li"):
            text = clean_text(li.get_text(" ", strip=True))
            if len(text) >= 60 and not any(x in text.lower() for x in ["translate", "subscribe", "previous", "next"]):
                if text not in bullets:
                    bullets.append(text)
    return bullets[:10]


def fetch_tech_news():
    items = []
    try:
        data = mw_api(META_API, {
            "action": "query", "titles": "Tech/News/Latest", "redirects": 1, "prop": "info"
        })
        pages = data.get("query", {}).get("pages", {})
        if not pages:
            return items
        title = next(iter(pages.values())).get("title", "")
        m = re.fullmatch(r"Tech/News/(\d{4})/(\d{1,2})", title)
        if not m:
            return items
        year, week = int(m.group(1)), int(m.group(2))
        issue_date = date.fromisocalendar(year, week, 1)
        if datetime.now(TZ).date() - issue_date > timedelta(days=8):
            return items

        # English-only: read the original English Tech News page directly.
        bullets = extract_tech_news_bullets(parse_wiki_page(META_API, title))
        if not bullets:
            return items

        desc = "\n".join(f"• {b}" for b in bullets)
        items.append({
            "kind": "tech_news", "title": f"Tech News: {year}-{week:02d}",
            "original_title": f"Tech News: {year}-{week:02d}", "description": desc,
            "url": "https://meta.wikimedia.org/wiki/" + title.replace(" ", "_"),
            "date": issue_date.isoformat(), "priority": 5, "source": "Meta-Wiki / Tech News",
            "source_id": f"tech-news:{title}", "morocco": False,
        })
    except Exception as exc:
        print(f"Tech News error: {exc}")
    return items

# =========================================================
# RSS: DIFF + FOUNDATION
# =========================================================
def entry_datetime(entry):
    for field in ("published_parsed", "updated_parsed"):
        value = getattr(entry, field, None)
        if value:
            return datetime.fromtimestamp(calendar.timegm(value), tz=timezone.utc)
    return None


def fetch_article_text(url):
    try:
        if urlparse(url).netloc.lower() not in TRUSTED_ARTICLE_DOMAINS:
            return ""
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        if is_bad_text(r.text):
            return ""
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "form", "aside"]):
            tag.decompose()
        root = soup.find("article") or soup.find("main") or soup.select_one(".entry-content") or soup
        paras, total = [], 0
        for p in root.find_all("p"):
            text = clean_text(p.get_text(" ", strip=True))
            if len(text) < 50:
                continue
            if any(x in text.lower() for x in ["cookie", "subscribe", "privacy policy", "newsletter"]):
                continue
            paras.append(text)
            total += len(text)
            if total >= SUMMARY_SOURCE_MAX or len(paras) >= 6:
                break
        return " ".join(paras)[:SUMMARY_SOURCE_MAX]
    except Exception as exc:
        print(f"Article fetch error {url}: {exc}")
        return ""


def classify_rss(source, title, description, tags):
    """
    Strict RSS classification.

    Diff is a movement/community blog, so an article is accepted as technical
    only when the TITLE itself contains a strong technical signal.
    A technical word buried in the article body is not enough.

    Foundation News is accepted only for major institutional changes.
    """
    title = clean_text(title)
    description = clean_text(description)
    tags_text = " ".join(tags or [])

    if source == "Wikimedia Foundation":
        if has_keyword(title, MAJOR_FOUNDATION_KEYWORDS):
            return "foundation"
        return None

    if source == "Wikimedia Diff":
        if has_keyword(title, NON_TECH_HINTS) and not has_keyword(title, STRONG_TECH_KEYWORDS):
            return None

        if has_keyword(title, STRONG_TECH_KEYWORDS):
            return "tech_article"

        if has_keyword(tags_text, ["technology", "technical", "engineering", "developer"]):
            if count_keywords(title, STRONG_TECH_KEYWORDS) >= 1:
                return "tech_article"

        return None

    return None


def fetch_rss_news():
    feeds = [
        ("Wikimedia Diff", "https://diff.wikimedia.org/feed/"),
        ("Wikimedia Foundation", "https://wikimediafoundation.org/news/feed/"),
    ]

    cutoff = now_utc() - timedelta(hours=RSS_FRESH_HOURS)
    items = []

    for source, feed_url in feeds:
        try:
            feed = feedparser.parse(feed_url, request_headers=HEADERS)

            for entry in feed.entries[:40]:
                published = entry_datetime(entry)
                if not published or published < cutoff:
                    continue

                title = clean_text(entry.get("title", ""))
                url = entry.get("link", "")
                if not title or not url:
                    continue

                feed_summary = clean_text(
                    entry.get("summary", entry.get("description", ""))
                )
                tags = [
                    clean_text(t.get("term", ""))
                    for t in entry.get("tags", [])
                    if isinstance(t, dict)
                ]

                kind = classify_rss(source, title, feed_summary, tags)
                if not kind:
                    continue

                article = fetch_article_text(url) or feed_summary
                if is_bad_text(article):
                    continue

                combined = f"{title} {article}"
                morocco = has_keyword(combined, MOROCCO_KEYWORDS)

                priority = 5 if kind == "foundation" else 4
                priority = min(7, priority + relevance_boost(combined))

                items.append({
                    "kind": kind,
                    "title": title,
                    "original_title": title,
                    "description": article[:SUMMARY_SOURCE_MAX],
                    "url": url,
                    "date": published.date().isoformat(),
                    "priority": priority,
                    "source": source,
                    "source_id": f"rss:{url}",
                    "morocco": morocco,
                })

        except Exception as exc:
            print(f"RSS error {source}: {exc}")

    return items

# =========================================================
# WIKIMEDIA STATUS
# =========================================================
def fetch_status_updates():
    items = []
    now = now_utc()

    try:
        response = requests.get(
            STATUS_INCIDENTS_API,
            headers=HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()

        for inc in data.get("incidents", []):
            name = clean_text(inc.get("name", ""))
            if not name:
                continue

            status = clean_text(inc.get("status", "")).lower()
            impact = clean_text(inc.get("impact", "")).lower()

            created = parse_iso_datetime(inc.get("created_at"))
            updated = parse_iso_datetime(inc.get("updated_at"))
            resolved = parse_iso_datetime(inc.get("resolved_at"))

            active = status not in {"resolved", "completed"}

            recently_resolved_major = (
                status == "resolved"
                and impact in {"critical", "major"}
                and resolved is not None
                and resolved >= now - timedelta(hours=12)
            )

            if not active and not recently_resolved_major:
                continue

            updates = inc.get("incident_updates", []) or []
            body = clean_text(updates[0].get("body", "")) if updates else ""

            if not body:
                body = (
                    f"Current incident status: {status or 'investigating'}."
                    if active
                    else "The major incident was resolved recently."
                )

            event_time = updated or created or resolved or now

            items.append({
                "kind": "status",
                "title": name,
                "original_title": name,
                "description": body,
                "url": inc.get("shortlink") or "https://www.wikimediastatus.net/",
                "date": event_time.date().isoformat(),
                "priority": 7 if impact in {"critical", "major"} else 5,
                "source": "Wikimedia Status",
                "source_id": f"status-incident:{inc.get('id')}:{status}",
                "morocco": False,
                "allow_same_title": True,
            })

    except Exception as exc:
        print(f"Status incidents error: {exc}")

    try:
        response = requests.get(
            STATUS_MAINT_API,
            headers=HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()

        horizon = now + timedelta(days=7)

        for maint in data.get("scheduled_maintenances", []):
            start = parse_iso_datetime(maint.get("scheduled_for"))
            if not start or start < now or start > horizon:
                continue

            name = clean_text(maint.get("name", ""))
            if not name:
                continue

            updates = maint.get("incident_updates", []) or []
            body = clean_text(updates[0].get("body", "")) if updates else ""

            items.append({
                "kind": "maintenance",
                "title": name,
                "original_title": name,
                "description": body or "Scheduled Wikimedia maintenance is upcoming.",
                "url": maint.get("shortlink") or "https://www.wikimediastatus.net/",
                "date": start.date().isoformat(),
                "priority": 5,
                "source": "Wikimedia Status",
                "source_id": f"status-maint:{maint.get('id')}:{start.isoformat()}",
                "morocco": False,
                "allow_same_title": True,
            })

    except Exception as exc:
        print(f"Status maintenance error: {exc}")

    return items

# =========================================================
# TOOLFORGE CHANGELOG
# =========================================================
def fetch_toolforge_changelog():
    """
    Parse Toolforge's official changelog as complete date/update pairs.
    """
    items = []

    html_text = parse_wiki_page(
        WIKITECH_API,
        "Portal:Toolforge/Changelog",
    )

    if not html_text:
        return items

    soup = BeautifulSoup(html_text, "html.parser")
    root = soup.select_one(".mw-parser-output") or soup

    cutoff = datetime.now(TZ).date() - timedelta(days=CHANGELOG_FRESH_DAYS)
    found = set()

    for dt in root.find_all("dt"):
        date_text = clean_text(dt.get_text(" ", strip=True))

        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", date_text):
            continue

        try:
            entry_date = date.fromisoformat(date_text)
        except ValueError:
            continue

        if entry_date < cutoff:
            continue

        sibling = dt.find_next_sibling()

        while sibling is not None and sibling.name != "dt":
            if getattr(sibling, "name", None) == "dd":
                description = clean_text(
                    sibling.get_text(" ", strip=True)
                )

                if len(description) >= 25:
                    key = (entry_date.isoformat(), description)

                    if key not in found:
                        found.add(key)

                        title_core = description
                        if len(title_core) > 125:
                            title_core = title_core[:122].rstrip() + "..."

                        items.append({
                            "kind": "toolforge",
                            "title": f"Toolforge: {title_core}",
                            "original_title": f"Toolforge: {title_core}",
                            "description": description,
                            "url": TOOLFORGE_CHANGELOG_URL,
                            "date": entry_date.isoformat(),
                            "priority": 5,
                            "source": "Wikitech / Toolforge Changelog",
                            "source_id": (
                                f"toolforge:{entry_date.isoformat()}:"
                                f"{hashlib.sha1(description.encode()).hexdigest()}"
                            ),
                            "morocco": False,
                            "allow_same_title": True,
                        })

            sibling = sibling.find_next_sibling()

    if not items:
        text_content = BeautifulSoup(
            html_text,
            "html.parser",
        ).get_text("\n", strip=True)

        lines = [
            clean_text(line)
            for line in text_content.splitlines()
            if clean_text(line)
        ]

        current_date = None

        for line in lines:
            if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", line):
                try:
                    current_date = date.fromisoformat(line)
                except ValueError:
                    current_date = None
                continue

            if not current_date or current_date < cutoff:
                continue

            if len(line) < 45:
                continue

            if line.startswith(("Help:", "Portal:", "User:", "phab:")):
                continue

            key = (current_date.isoformat(), line)
            if key in found:
                continue

            found.add(key)

            title_core = line[:125]

            items.append({
                "kind": "toolforge",
                "title": f"Toolforge: {title_core}",
                "original_title": f"Toolforge: {title_core}",
                "description": line,
                "url": TOOLFORGE_CHANGELOG_URL,
                "date": current_date.isoformat(),
                "priority": 5,
                "source": "Wikitech / Toolforge Changelog",
                "source_id": (
                    f"toolforge:{current_date.isoformat()}:"
                    f"{hashlib.sha1(line.encode()).hexdigest()}"
                ),
                "morocco": False,
                "allow_same_title": True,
            })

    items.sort(key=lambda x: x["date"], reverse=True)
    return items[:3]

# =========================================================
# WIKIMEDIA API CHANGELOG
# =========================================================
def extract_current_month_section(page_html):
    if not page_html:
        return ""
    soup = BeautifulSoup(page_html, "html.parser")
    root = soup.select_one(".mw-parser-output") or soup
    month = datetime.now(TZ).strftime("%B %Y")
    heading = None
    for h in root.find_all(["h2", "h3"]):
        txt = clean_text(h.get_text(" ", strip=True))
        if month.lower() in txt.lower():
            heading = h
            break
    if not heading:
        return ""
    chunks = []
    for sib in heading.find_next_siblings():
        if sib.name == heading.name:
            break
        txt = clean_text(sib.get_text(" ", strip=True)) if hasattr(sib, "get_text") else ""
        if txt:
            chunks.append(txt)
        if sum(map(len, chunks)) > 1800:
            break
    text = " ".join(chunks)
    # Empty template sections like Changed / Added / Removed / Fixed only are not useful.
    stripped = re.sub(r"\b(Changed|Added|Removed|Fixed|edit)\b", " ", text, flags=re.I)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return text if len(stripped) >= 40 else ""


def fetch_api_changelog():
    items = []
    rev = page_revision(MEDIAWIKI_API, "Wikimedia APIs/Changelog")
    if not rev:
        return items
    ts = parse_iso_datetime(rev.get("timestamp"))
    if not ts or ts < now_utc() - timedelta(days=CHANGELOG_FRESH_DAYS):
        return items
    section = extract_current_month_section(parse_wiki_page(MEDIAWIKI_API, "Wikimedia APIs/Changelog"))
    if not section:
        return items
    title = "Wikimedia APIs Changelog"
    items.append({
        "kind": "api_changelog", "title": title, "original_title": title,
        "description": section[:SUMMARY_SOURCE_MAX], "url": API_CHANGELOG_URL,
        "date": ts.date().isoformat(), "priority": 5,
        "source": "MediaWiki.org / Wikimedia APIs Changelog",
        "source_id": f"api-changelog:{rev.get('revid')}", "morocco": False,
        "allow_same_title": True,
    })
    return items


# =========================================================
# MEDIAWIKI RELEASE NOTES
# =========================================================
def fetch_mediawiki_release_updates():
    items = []
    rev = page_revision(MEDIAWIKI_API, "Release notes")
    if not rev:
        return items
    ts = parse_iso_datetime(rev.get("timestamp"))
    if not ts or ts < now_utc() - timedelta(days=CHANGELOG_FRESH_DAYS):
        return items
    page_html = parse_wiki_page(MEDIAWIKI_API, "Release notes")
    text = clean_text(BeautifulSoup(page_html, "html.parser").get_text(" ", strip=True))
    m = re.search(r"Stable version\s*\(MediaWiki\s+([0-9.]+)\)", text, flags=re.I)
    if not m:
        return items
    version = m.group(1)
    summary = f"The MediaWiki release notes page was updated. The current stable version shown is MediaWiki {version}."
    items.append({
        "kind": "mediawiki_release", "title": f"MediaWiki {version} release information updated",
        "original_title": f"MediaWiki {version} release information updated",
        "description": summary, "url": MEDIAWIKI_RELEASE_URL,
        "date": ts.date().isoformat(), "priority": 5,
        "source": "MediaWiki.org / Release notes",
        "source_id": f"mediawiki-release:{rev.get('revid')}", "morocco": False,
        "allow_same_title": True,
    })
    return items

# =========================================================
# EVENTS CALENDAR
# =========================================================
def fetch_calendar_events():
    items = []
    url = "https://meta.wikimedia.org/wiki/Events_calendar/ICalendar?action=raw&templates=expand"
    today = datetime.now(TZ).date()
    max_date = today + timedelta(days=EVENT_DAYS_AHEAD)
    try:
        r = requests.get(url, headers=HEADERS, timeout=30)
        r.raise_for_status()
        cal = Calendar.from_ical(r.content)
        for comp in cal.walk():
            if comp.name != "VEVENT":
                continue
            title = clean_text(comp.get("summary", ""))
            desc = clean_text(comp.get("description", ""))
            start_prop = comp.get("dtstart")
            if not title or not start_prop:
                continue
            start = start_prop.decoded
            event_date = start.date() if isinstance(start, datetime) else start if isinstance(start, date) else None
            if not event_date or event_date < today or event_date > max_date:
                continue
            combined = f"{title} {desc}"
            if not has_keyword(combined, TECH_EVENT_KEYWORDS):
                continue
            event_url = clean_text(comp.get("url", "")) or "https://meta.wikimedia.org/wiki/Events_calendar"
            uid = clean_text(comp.get("uid", ""))
            morocco = has_keyword(combined, MOROCCO_KEYWORDS)
            priority = min(7, 4 + relevance_boost(combined))
            items.append({
                "kind": "event", "title": title, "original_title": title,
                "description": desc[:SUMMARY_SOURCE_MAX], "url": event_url,
                "date": event_date.isoformat(), "priority": priority,
                "source": "Meta-Wiki Events Calendar",
                "source_id": f"calendar:{uid or title + ':' + event_date.isoformat()}", "morocco": morocco,
            })
    except Exception as exc:
        print(f"Calendar error: {exc}")
    return items

# =========================================================
# META EVENT NAMESPACE SEARCH (catches events not on calendar)
# =========================================================
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def future_date_from_text(text):
    today = datetime.now(TZ).date()
    horizon = today + timedelta(days=120)
    candidates = []
    for y, m, d in re.findall(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", text):
        try:
            candidates.append(date(int(y), int(m), int(d)))
        except Exception:
            pass
    for d, mon, y in re.findall(r"\b(\d{1,2})\s+(January|February|March|April|May|June|July|August|September|October|November|December)\s+(20\d{2})\b", text, flags=re.I):
        try:
            candidates.append(date(int(y), MONTHS[mon.lower()], int(d)))
        except Exception:
            pass
    for mon, d, y in re.findall(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})(?:st|nd|rd|th)?[,]?\s+(20\d{2})\b", text, flags=re.I):
        try:
            candidates.append(date(int(y), MONTHS[mon.lower()], int(d)))
        except Exception:
            pass
    future = sorted(d for d in candidates if today <= d <= horizon)
    return future[0] if future else None


def get_event_namespace_id():
    try:
        data = mw_api(META_API, {"action": "query", "meta": "siteinfo", "siprop": "namespaces"})
        for ns_id, info in data.get("query", {}).get("namespaces", {}).items():
            if str(info.get("canonical", "")).lower() == "event" or str(info.get("*", "")).lower() == "event":
                return int(ns_id)
    except Exception:
        pass
    return None


def fetch_event_namespace_search():
    items, seen_titles = [], set()
    ns_id = get_event_namespace_id()
    if ns_id is None:
        return items
    queries = ["hackathon", "technical", "developer", "toolforge", "mediawiki", "wikidata", "wikifunctions", "WikiTechMa", "Morocco"]
    recent_cutoff = now_utc() - timedelta(days=EVENT_SEARCH_EDIT_DAYS)
    for q in queries:
        try:
            data = mw_api(META_API, {
                "action": "query", "list": "search", "srsearch": q,
                "srnamespace": ns_id, "srlimit": 15, "srsort": "last_edit_desc",
                "srprop": "timestamp|snippet",
            })
            for result in data.get("query", {}).get("search", []):
                title = result.get("title", "")
                if not title or title in seen_titles:
                    continue
                edited = parse_iso_datetime(result.get("timestamp"))
                if not edited or edited < recent_cutoff:
                    continue
                # Fetch plaintext extract.
                page = mw_api(META_API, {
                    "action": "query", "prop": "extracts", "explaintext": 1,
                    "exchars": 3000, "titles": title, "redirects": 1,
                })
                pages = page.get("query", {}).get("pages", {})
                extract = clean_text(next(iter(pages.values())).get("extract", "")) if pages else ""
                combined = f"{title} {extract}"
                if not has_keyword(combined, TECH_EVENT_KEYWORDS):
                    continue
                event_date = future_date_from_text(combined)
                if not event_date:
                    continue
                seen_titles.add(title)
                url = "https://meta.wikimedia.org/wiki/" + quote(title.replace(" ", "_"), safe="/:_")
                morocco = has_keyword(combined, MOROCCO_KEYWORDS)
                items.append({
                    "kind": "event", "title": title.removeprefix("Event:"),
                    "original_title": title.removeprefix("Event:"),
                    "description": extract[:SUMMARY_SOURCE_MAX], "url": url,
                    "date": event_date.isoformat(), "priority": min(7, 4 + relevance_boost(combined)),
                    "source": "Meta-Wiki Event namespace", "source_id": f"meta-event:{title}:{event_date.isoformat()}",
                    "morocco": morocco,
                })
        except Exception as exc:
            print(f"Event search {q} error: {exc}")
    return items

# =========================================================
# MOROCCO / WIKITECHMA META UPDATES
# =========================================================
def fetch_morocco_updates():
    """
    Fresh Morocco/WikiTechMa technical events and concrete updates only.
    Generic initiative-page edits are not treated as news.
    """
    items = []
    seen_titles = set()
    cutoff = now_utc() - timedelta(days=EVENT_SEARCH_EDIT_DAYS)

    queries = [
        '"WikiTechMa"',
        '"Wikimedia Morocco" hackathon',
        'Morocco MediaWiki',
        'Morocco Toolforge',
        'Morocco developer',
        'Morocco technical workshop',
    ]

    concrete_terms = [
        "hackathon", "technical", "developer", "developers", "mediawiki",
        "toolforge", "wikimedia cloud", "wikidata", "wikifunctions",
        "programming", "coding", "software", "api", "workshop", "event",
    ]

    for query in queries:
        try:
            data = mw_api(META_API, {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 15,
                "srsort": "last_edit_desc",
                "srprop": "timestamp|snippet",
            })

            for result in data.get("query", {}).get("search", []):
                title = clean_text(result.get("title", ""))

                if not title or title in seen_titles:
                    continue

                ts = parse_iso_datetime(result.get("timestamp"))
                if not ts or ts < cutoff:
                    continue

                if not (
                    title.startswith("Event:")
                    or has_keyword(title, concrete_terms)
                ):
                    continue

                page = mw_api(META_API, {
                    "action": "query",
                    "prop": "extracts",
                    "explaintext": 1,
                    "exchars": 2500,
                    "titles": title,
                    "redirects": 1,
                })

                pages = page.get("query", {}).get("pages", {})
                extract = (
                    clean_text(next(iter(pages.values())).get("extract", ""))
                    if pages else ""
                )

                combined = f"{title} {extract}"

                if not has_keyword(combined, MOROCCO_KEYWORDS):
                    continue

                if not (
                    has_keyword(title, TECH_KEYWORDS)
                    or "wikitechma" in title.lower()
                    or title.startswith("Event:")
                ):
                    continue

                seen_titles.add(title)

                url = (
                    "https://meta.wikimedia.org/wiki/"
                    + quote(title.replace(" ", "_"), safe="/:_")
                )

                items.append({
                    "kind": "morocco",
                    "title": title,
                    "original_title": title,
                    "description": extract[:SUMMARY_SOURCE_MAX],
                    "url": url,
                    "date": ts.date().isoformat(),
                    "priority": 7,
                    "source": "Meta-Wiki / Wikimedia Morocco",
                    "source_id": f"morocco-meta:{title}:{result.get('pageid','')}",
                    "morocco": True,
                })

        except Exception as exc:
            print(f"Morocco search {query} error: {exc}")

    return items[:4]

# =========================================================
# IMPORTANCE / FORMAT
# =========================================================
def importance_label(score):
    if score >= 7:
        return "Very high"
    if score >= 5:
        return "High"
    if score >= 4:
        return "Medium"
    return "Normal"


def why_important(item):
    text = f"{item.get('original_title','')} {item.get('description','')}"
    if item.get("morocco"):
        return "It has a direct or clear connection to Morocco or the Wikimedia technical community in Morocco, so it receives higher priority."
    if item["kind"] == "status":
        return "It is an official incident that may affect access to Wikipedia, editing, or Wikimedia services."
    if item["kind"] == "maintenance":
        return "It is scheduled maintenance that may temporarily affect Wikimedia sites or services."
    if item["kind"] == "toolforge":
        return "It is a direct Toolforge change that may affect bots, tools, and services hosted there."
    if item["kind"] == "mediawiki_release":
        return "It concerns a MediaWiki release, the core software that powers Wikipedia and most Wikimedia projects."
    if item["kind"] == "api_changelog" or has_keyword(text, ["api", "rest api"]):
        return "It affects Wikimedia APIs used by bots, tools, and technical applications."
    if has_keyword(text, ["security", "cybersecurity", "data breach"]):
        return "It concerns security or protection of Wikimedia infrastructure and data."
    if item["kind"] == "foundation":
        return "It is a major Wikimedia Foundation change that may affect leadership, strategy, governance, or technical priorities."
    if item["kind"] == "event":
        return "It is an upcoming technical event relevant to developers, bot operators, tool maintainers, and technical contributors."
    if item["kind"] == "tech_news":
        return "It is the official weekly summary of technical changes that may affect editors and developers."
    return "It is an official technical update related to Wikimedia software, tools, or infrastructure."


def icon_label(kind):
    return {
        "tech_news": ("💻", "Official Tech News"),
        "tech_article": ("🛠️", "Technical update"),
        "foundation": ("🏛️", "Major Wikimedia Foundation change"),
        "status": ("🚨", "Official technical incident"),
        "maintenance": ("🧰", "Upcoming maintenance"),
        "toolforge": ("☁️", "Toolforge update"),
        "api_changelog": ("🔌", "Wikimedia API update"),
        "mediawiki_release": ("📦", "MediaWiki release update"),
        "event": ("📅", "Upcoming technical event"),
        "morocco": ("🇲🇦", "Technical update relevant to Morocco"),
    }.get(kind, ("🔔", "Wikimedia update"))


def format_item(item):
    title = clean_text(item.get("original_title", item.get("title", "")))
    summary = clean_text(item.get("description", ""))

    # English-only mode: never publish Arabic content.
    if re.search(r"[\u0600-\u06FF]", title):
        return None
    if summary and re.search(r"[\u0600-\u06FF]", summary):
        return None

    if is_bad_text(title) or is_bad_text(summary):
        return None
    if len(summary) > SUMMARY_EN_MAX:
        summary = summary[:SUMMARY_EN_MAX - 3] + "..."

    icon, label = icon_label(item.get("kind"))
    lines = [f"{icon} {label}", title]

    if item.get("morocco"):
        lines.append("🇲🇦 Priority: relevant to Morocco")

    lines.append(f"⭐ Importance: {importance_label(item.get('priority', 4))}")

    if item.get("date"):
        lines.append(f"📆 {item['date']}")
    if item.get("source"):
        lines.append(f"📌 Source: {item['source']}")
    if summary:
        lines.append("\n📝 Summary:\n" + summary)

    lines.append("\n💡 Why it matters:\n" + why_important(item))
    lines.append("\n🔗 Original source:\n" + item.get("url", ""))
    return "\n".join(lines)

# =========================================================
# TELEGRAM
# =========================================================
def send_telegram(text):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(url, data={
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "disable_web_page_preview": True,
    }, timeout=30)
    if not r.ok:
        print(r.text)
    r.raise_for_status()


def split_messages(text, limit=3900):
    if len(text) <= limit:
        return [text]
    sep = "\n\n──────────────\n\n"
    parts, current = [], ""
    for section in text.split(sep):
        candidate = section if not current else current + sep + section
        if len(candidate) > limit:
            if current:
                parts.append(current)
            current = section
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts

# =========================================================
# WEEKLY SUMMARY
# =========================================================
def maybe_weekly_summary(state):
    now = datetime.now(TZ)
    if now.weekday() != 6:
        return
    year, week, _ = now.isocalendar()
    week_id = f"{year}-W{week:02d}"
    if state.get("last_weekly_summary") == week_id:
        return
    cutoff = now - timedelta(days=7)
    recent = []
    for h in state.get("history", []):
        dt = parse_iso_datetime(h.get("sent_at", ""))
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        if dt and dt >= cutoff:
            recent.append(h)
    if not recent:
        state["last_weekly_summary"] = week_id
        return
    recent.sort(key=lambda x: (bool(x.get("morocco")), x.get("priority", 0), x.get("sent_at", "")), reverse=True)
    lines = [f"📊 WikiTechMa Weekly Summary — {week_id}", "", "Top technical updates published during the last 7 days:"]
    for i, h in enumerate(recent[:7], 1):
        flag = " 🇲🇦" if h.get("morocco") else ""
        lines.append(f"{i}. {h.get('original_title') or h.get('title')}{flag}\n⭐ {importance_label(h.get('priority',4))}\n🔗 {h.get('url','')}")
    send_telegram("\n\n".join(lines))
    state["last_weekly_summary"] = week_id

# =========================================================
# MAIN
# =========================================================
def main():
    print("WikiTechMa News Bot v9")
    state = load_state()

    items = []
    collectors = [
        fetch_tech_news,
        fetch_rss_news,
        fetch_status_updates,
        fetch_toolforge_changelog,
        fetch_api_changelog,
        fetch_mediawiki_release_updates,
        fetch_calendar_events,
        fetch_event_namespace_search,
        fetch_morocco_updates,
    ]
    for fn in collectors:
        try:
            found = fn()
            print(f"{fn.__name__}: {len(found)}")
            items.extend(found)
        except Exception as exc:
            print(f"Collector {fn.__name__} failed: {exc}")

    # Same-run exact dedup.
    unique = {}
    for item in items:
        cid = canonical_id(item)
        if cid not in unique or item.get("priority", 0) > unique[cid].get("priority", 0):
            unique[cid] = item
    items = list(unique.values())

    # Morocco first, then importance, then date.
    items.sort(
        key=lambda x: (
            bool(x.get("morocco")),
            x.get("priority", 0),
            x.get("date", ""),
        ),
        reverse=True,
    )

    # Same-run semantic dedup across different official sources.
    semantic_unique = []

    for item in items:
        title = item.get("original_title") or item.get("title", "")
        duplicate_index = None

        for idx, existing in enumerate(semantic_unique):
            existing_title = (
                existing.get("original_title")
                or existing.get("title", "")
            )

            if titles_similar(title, existing_title):
                duplicate_index = idx
                break

        if duplicate_index is None:
            semantic_unique.append(item)
        else:
            existing = semantic_unique[duplicate_index]

            if item.get("priority", 0) > existing.get("priority", 0):
                semantic_unique[duplicate_index] = item

    items = semantic_unique

    source_caps = {
        "Wikimedia Diff": 2,
        "Wikimedia Foundation": 1,
        "Wikitech / Toolforge Changelog": 2,
        "Wikimedia Status": 2,
        "Meta-Wiki / Wikimedia Morocco": 2,
    }

    source_counts = {}
    selected = []

    for item in items:
        if is_duplicate(item, state):
            print(f"Duplicate skipped: {item.get('title')}")
            continue

        source = item.get("source", "")
        cap = source_caps.get(source, MAX_ITEMS_PER_DAY)

        if source_counts.get(source, 0) >= cap:
            print(f"Source cap skipped: {item.get('title')}")
            continue

        formatted = format_item(item)

        if not formatted:
            print(f"Formatting skipped: {item.get('title')}")
            continue

        selected.append((item, formatted))
        source_counts[source] = source_counts.get(source, 0) + 1

        if len(selected) >= MAX_ITEMS_PER_DAY:
            break

    if selected:
        today = datetime.now(TZ).strftime("%d/%m/%Y")
        header = (
            f"🌐 WikiTechMa Updates\n📆 {today}\n\n"
            "Official Wikimedia technical news, infrastructure and tool updates, incidents, releases, and upcoming technical events.\n"
            "🇲🇦 Updates relevant to Morocco receive higher priority."
        )
        sep = "\n\n──────────────\n\n"
        message = header + "\n\n" + sep.join(formatted for _, formatted in selected)
        for part in split_messages(message):
            send_telegram(part)
        for item, _ in selected:
            record_sent(item, state)
        print(f"Sent {len(selected)} items")
    else:
        print("No new relevant Wikimedia technical news.")

    maybe_weekly_summary(state)
    save_state(state)


if __name__ == "__main__":
    main()
