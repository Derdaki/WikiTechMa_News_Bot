
from urllib.parse import urlsplit

from collectors import events, news
from collectors.http import SourceError
from models import Candidate, canonical_url
from monitoring import incidents, phabricator, wdqs
from validators.evidence import trusted


SOURCE_MODES = {
    "incidents": ("status", "maintenance", "mediawiki-announce", "cloud-announce", "wikitech-incidents", "phabricator"),
    "news": ("tech-news", "diff", "foundation", "mediawiki-announce", "cloud-announce", "wikidata",
             "morocco", "abstract-wikipedia", "wikifunctions", "commons", "incubator", "wdqs", "toolforge", "api-changelog",
             "quickstatements", "openrefine"),
    "events": ("event-center", "calendar-ical", "event-namespace", "hackathon", "technical-events",
               "wikitechma", "morocco", "diff"),
}


def run_source(source, http, now, data):
    detail = {}
    if source in incidents.STATUS_ENDPOINTS:
        items = incidents.status_candidates(http, source, now, data["incidents"])
    elif source in news.FEEDS:
        items = news.feed(http, source, now)
        if source == "cloud-announce":
            for item in items:
                incidents.cloud_incident(item)
    elif source == "calendar-ical":
        items, detail = events.ical_events(http, now)
    elif source in news.PROJECT_PAGES:
        items = news.project_page(http, source, now)
    elif source in {"hackathon", "wikitechma", "technical-events"}:
        items = events.event_links(http, source, now)
    elif source == "wikitech-incidents":
        urls = incidents.wikitech_incidents(http, now)
        items = []
        for url in urls:
            document = http.get(url, ttl=600, permitted=trusted)
            item = incidents.operator_incident(url, document, now)
            if item:
                items.append(item)
        detail["official_reports_found"] = len(urls)
    elif source == "phabricator":
        previous = data["source_health"].get(source, {}).get("public_incidents", {})
        observed, errors = phabricator.inspect(http, now, previous)
        detail.update(public_incidents=observed, task_read_errors=errors,
                      role="administrator evidence from significant Wikimedia-Incident records")
        if errors:
            detail["status"] = "degraded"
        items = []
    else:
        fn = {"tech-news": news.tech_news, "toolforge": news.toolforge, "api-changelog": news.api_changelog,
              "quickstatements": news.quickstatements, "openrefine": news.openrefine,
              "event-center": events.collaboration_list, "event-namespace": events.event_namespace}[source]
        items = fn(http, now)
    return items, detail


def collect(modes, http, now, data):
    rows, candidates = {}, []
    sources = dict.fromkeys(source for mode in modes for source in SOURCE_MODES.get(mode, ()))
    critical_categories = {"incident", "resolved", "security", "maintenance"}
    for source in sources:
        previous = data["source_health"].get(source, {})
        row = {"checked": now.isoformat(), "last_success": previous.get("last_success", ""),
               "discovered": 0, "status": "healthy", "consecutive_failures": 0}
        before = len(http.errors)
        try:
            items, detail = run_source(source, http, now, data)
        except SourceError as exc:
            row.update(status="degraded", error=exc.code, detail=str(exc),
                       consecutive_failures=previous.get("consecutive_failures", 0) + 1)
            if source == "phabricator":
                row["public_incidents"] = previous.get("public_incidents", {})
        except Exception as exc:
            row.update(status="degraded", error=type(exc).__name__,
                       consecutive_failures=previous.get("consecutive_failures", 0) + 1)
        else:
            row.update(discovered=len(items), **detail)
            if row["status"] == "healthy":
                row["last_success"] = now.isoformat()
            else:
                row["consecutive_failures"] = previous.get("consecutive_failures", 0) + 1
            if "news" not in modes and source in news.FEEDS:
                items = [item for item in items if item.category in critical_categories
                         or ("events" in modes and item.category in {"event", "opportunity"})]
            candidates.extend(items)
        row["http_errors"] = http.errors[before:]
        data["source_health"][source] = rows[source] = row
    if "incidents" in modes:
        wdqs.poll(http, now, data["observations"], incidents.observe)
        for source, url in incidents.PROBES.items():
            incidents.observe(http, source, url, now, data["observations"])
    return rows, candidates
