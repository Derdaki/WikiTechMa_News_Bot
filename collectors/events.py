
import re
from datetime import datetime, timedelta

from icalendar import Calendar

from collectors.http import SourceError, mw_api
from collectors.news import EVENT_INDEX, HACKATHON, META, WIKITECHMA, wiki_url
from config import TZ
from models import Candidate, canonical_url, clean, date_value, instant
from validators.evidence import document, explicit_dates, official_url, trusted

ICAL = META + "/wiki/Events_calendar/ICalendar?action=raw&templates=expand"
EVENT_CENTER = META + "/wiki/Special:AllEvents"
EVENT_TERMS = re.compile(
    r"hackathon|technical|developer|engineering|toolforge|mediawiki|wikidata|wikifunctions|openrefine|"
    r"query service|wikitechma|datathon|tech safari|scholarship|fellowship|programmation|technique|"
    r"développ|bourses?|هاكاثون|تقني|برمج|منح|ᵜⴰⵎⴰⵣⵉⵖⵜ", re.I)


def parse_calendar(text):
    # Correct only complete, malformed time-only duration properties from the upstream calendar.
    repaired, count = re.subn(
        r"(?im)^((?:DURATION|REFRESH-INTERVAL|X-PUBLISHED-TTL)(?:;[^:\r\n]+)?):([+-]?)P(\d+H(?:\d+M)?(?:\d+S)?|\d+M(?:\d+S)?|\d+S)(?=\r?$)",
        r"\1:\2PT\3", text)
    try:
        return Calendar.from_ical(repaired), count
    except (ValueError, TypeError, KeyError):
        raise SourceError("invalid_calendar", "Unable to parse calendar data") from None


def calendar_date(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.date().isoformat()
    return value.isoformat()


def ical_events(http, now):
    body = http.get(ICAL, ttl=1200, permitted=trusted)
    calendar, repairs = parse_calendar(body)
    result, malformed = [], 0
    for row in calendar.walk("VEVENT"):
        try:
            title, description = clean(row.get("SUMMARY")), clean(row.get("DESCRIPTION"))
            start = row.decoded("DTSTART")
            if not title or not EVENT_TERMS.search(f"{title} {description[:350]}"):
                continue
            raw_end = row.get("DTEND")
            end = row.decoded("DTEND") if raw_end else None
            if end and not isinstance(end, datetime):
                end -= timedelta(days=1)  # RFC 5545 all-day DTEND is exclusive.
            if not end and row.get("DURATION"):
                end = start + row.decoded("DURATION")
            state = str(row.get("STATUS", "")).upper()
            when = instant(calendar_date(end or start), TZ, end=True)
            link = official_url(ICAL, row.get("URL"))
            if not link or not when or when > now + timedelta(days=366):
                continue
            if when < now and state != "CANCELLED":
                continue
            uid = str(row.get("UID") or f"{title}:{calendar_date(start)}")
            item = Candidate("calendar-ical", uid, title, link, "event", text=description, fields={
                "start": calendar_date(start), "end": calendar_date(end) if end else "",
                "location": clean(row.get("LOCATION")), "calendar_confirmed": True,
                "event_status": "Cancelled" if state == "CANCELLED" else "",
            }, legacy_ids=[f"calendar:{uid}"])
            result.append(item)
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            malformed += 1
    return result, {"durations_repaired": repairs, "invalid_calendar_entries": malformed}


def collaboration_list(http, now):
    local = now.astimezone(TZ).date()
    base_params = {"wpStartDate": str(local), "wpEndDate": str(local + timedelta(days=366))}
    entries = []
    links = set()
    for term in ("", "hackathon", "Wikidata"):
        params = {**base_params, "wpSearch": term} if term else base_params
        _, root = document(http.get(EVENT_CENTER, params=params, ttl=1200, permitted=trusted))
        if not root.select_one("#ext-campaignevents-allevents-form"):
            raise SourceError("event_center_schema", "Event Center form unavailable")
        for a in root.select("a.ext-campaignevents-events-list-link[href]"):
            title = clean(a.get_text(" ", strip=True))
            if not EVENT_TERMS.search(title):
                continue
            link = official_url(EVENT_CENTER, a["href"])
            if not link or link in links:
                continue
            details = a.find_parent(class_="ext-campaignevents-events-list-details")
            heading = details.find("strong") if details else None
            dates = explicit_dates(clean(heading.get_text(" ", strip=True))) if heading else []
            latest = instant(dates[-1], TZ, end=True) if dates else None
            if not latest or not now - timedelta(days=1) <= latest <= now + timedelta(days=366):
                continue
            fields = {"listed_date": dates[0]}
            entries.append(Candidate("event-center", canonical_url(link), title, link, "event",
                                     fields=fields))
            links.add(link)
    return entries


def event_namespace(http, now):
    # One index query replaces V9's per-keyword searches and page-by-page API extracts.
    search = '(hackathon OR "technical workshop" OR scholarship OR WikiTechMa OR هاكاثون OR technique) prefix:Event:'
    api = META + "/w/api.php"
    result = mw_api(http, api, action="query", list="search", srsearch=search, srlimit=20,
                    srsort="last_edit_desc", srprop="timestamp|snippet")
    rows = result.get("query", {}).get("search")
    if not isinstance(rows, list):
        raise SourceError("search_schema", "Event namespace search returned no result array")
    candidates = []
    for row in rows:
        link = wiki_url(META, row["title"])
        title = row["title"].removeprefix("Event:")
        if title == row["title"] or not EVENT_TERMS.search(title) or re.search(r"/[a-z]{2,3}(?:-[a-z]+)?$", title):
            continue
        when = instant(row.get("timestamp"), TZ)
        if when and when < now - timedelta(days=150):
            continue
        candidates.append(Candidate("event-namespace", str(row["pageid"]), title, link, "event"))
    return candidates


def event_links(http, source, now):
    base = {"hackathon": HACKATHON, "wikitechma": WIKITECHMA, "technical-events": EVENT_INDEX}[source]
    soup, root = document(http.get(base, ttl=1800, permitted=trusted))
    if source == "hackathon":
        # The named landing page is an archive. MediaWiki's event index links current editions.
        index, _ = document(http.get(EVENT_INDEX, ttl=1800, permitted=trusted))
        root = index
    rows = []
    seen = set()
    for a in root.select("a[href]"):
        title = clean(a.get_text(" ", strip=True)) or a.get("title", "")
        url = official_url(base, a["href"])
        if source == "hackathon" and not re.search(r"Wikimedia_Hackathon_20\d\d$", url):
            continue
        if (not title or not url or canonical_url(url) == canonical_url(base) or url in seen
                or not re.search(r"wiki/", url)):
            continue
        if not EVENT_TERMS.search(title + " " + url.replace("_", " ")) or not re.search(rf"\b(?:{now.year}|{now.year + 1})\b", f"{title} {url}".replace("_", " ")):
            continue
        if re.search(r"/(?:report|proceedings|archive)(?:/|$)|[#?]", url, re.I):
            continue
        if source == "hackathon":
            title = url.rsplit("/", 1)[-1].replace("_", " ")
        category = "morocco" if source == "wikitechma" else "event"
        rows.append(Candidate(source, canonical_url(url), title, url, category,
                              fields={"event_discovery": True, "morocco": source == "wikitechma"}))
        seen.add(url)
    return sorted(rows, key=lambda row: str(now.year + 1) not in row.url)[:12]
