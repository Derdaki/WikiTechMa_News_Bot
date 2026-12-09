
import re
import time
from datetime import timedelta

from collectors.http import SourceError, json_object
from models import Candidate, canonical_url, clean, digest, iso_datetime, normalized
from validators.evidence import document, official_url, trusted

STATUS = "https://www.wikimediastatus.net"
STATUS_ENDPOINTS = {
    "status": (STATUS + "/api/v2/incidents.json", "incidents"),
    "maintenance": (STATUS + "/api/v2/scheduled-maintenances.json", "scheduled_maintenances"),
}
WIKITECH_INCIDENTS = "https://wikitech.wikimedia.org/wiki/Incident_documentation"
PROBES = {
    "Wikipedia": "https://en.wikipedia.org/wiki/Main_Page",
    "MediaWiki Action API": "https://en.wikipedia.org/w/api.php?action=query&meta=siteinfo&format=json",
    "Wikidata": "https://www.wikidata.org/wiki/Wikidata:Main_Page",
    "WDQS": "https://query.wikidata.org/",
    "Wikimedia Commons": "https://commons.wikimedia.org/wiki/Main_Page",
    "Toolforge": "https://toolforge.org/",
    "Cloud VPS": "https://openstack-browser.toolforge.org/",
    "Phabricator": "https://phabricator.wikimedia.org/",
    "Wikifunctions": "https://www.wikifunctions.org/wiki/Wikifunctions:Main_Page",
    "Wikisource": "https://wikisource.org/wiki/Main_Page",
    "Incubator": "https://incubator.wikimedia.org/wiki/Incubator:Main_Page",
    "Wikimedia login": "https://login.wikimedia.org/wiki/Special:CentralLogin",
}
PHAB_BOARD = "https://phabricator.wikimedia.org/tag/wikimedia-production-error/"
TERMINAL = {"resolved", "postmortem", "completed"}
IMPORTANT = {"critical", "major"}


def impact_fields(body):
    paragraphs = [clean(p) for p in re.split(r"\n+", str(body or "")) if clean(p)]
    instructions = re.compile(r"^(?:please |we recommend |users should |affected users should )"
                              r"|^(?:avoid|retry|upgrade|update|pause|check|use|refrain|reschedule)\b", re.I)
    actions = [line for line in paragraphs if instructions.search(line)]
    return " ".join(line for line in paragraphs if line not in actions), " ".join(actions)


def status_candidates(http, source, now, known):
    url, key = STATUS_ENDPOINTS[source]
    data = json_object(http.get(url, ttl=45, permitted=trusted, validate=json_object))
    if not isinstance(data.get(key), list):
        raise SourceError("status_schema", f"Missing status array {key}")
    candidates = []
    for row in data[key]:
        uid, title = row.get("id"), clean(row.get("name"))
        if not uid or not title:
            continue
        status = str(row.get("status", "")).lower()
        if status not in {"investigating", "identified", "monitoring", "resolved", "postmortem",
                          "scheduled", "in_progress", "verifying", "completed"}:
            raise SourceError("status_schema", "Unknown official incident lifecycle state")
        impact = str(row.get("impact", "")).lower()
        started = row.get("started_at") or row.get("created_at") or ""
        start, end = row.get("scheduled_for"), row.get("scheduled_until")
        resolution = row.get("resolved_at") or ""
        when = iso_datetime(resolution or row.get("updated_at"))
        if source == "status" and status in TERMINAL:
            tracked = known.get(f"{source}:{uid}", {})
            if not tracked and (impact not in IMPORTANT or not when or when < now - timedelta(hours=12)):
                continue
        if source == "maintenance":
            start_at, end_at = iso_datetime(start), iso_datetime(end)
            tracked = known.get(f"{source}:{uid}")
            if not start_at or start_at > now + timedelta(days=7):
                continue
            if not tracked and ((end_at and end_at < now) or status == "completed"):
                continue
        updates = sorted(row.get("incident_updates") or [],
                         key=lambda u: iso_datetime(u.get("display_at") or u.get("created_at")) or
                         (now - timedelta(days=366)), reverse=True)
        updates = [u for u in updates if u.get("body")]
        body, action = impact_fields(updates[0]["body"] if updates else "")
        keys = ("name",)
        components = sorted({clean(c[k]) for c in row.get("components") or []
                             for k in keys if c.get(k)})
        shortlink = row.get("shortlink", "")
        link = canonical_url(shortlink) if shortlink and trusted(shortlink) else STATUS + "/history"
        fields = {"status": "resolved" if status == "postmortem" else status,
                  "severity": impact, "services": ", ".join(components), "started": started,
                  "resolved": resolution, "start": start or "", "end": end or "", "action": action,
                  "impact": body if source == "maintenance" else "",
                  "confirmed": True, "source_url_is_listing": not bool(shortlink and trusted(shortlink))}
        if source == "maintenance":
            start_at = iso_datetime(start)
            legacy = [f"status-maint:{uid}:{start_at.isoformat()}"] if status == "scheduled" else []
            kind = "maintenance"
        else:
            kind = "resolved" if status in TERMINAL else "incident"
            legacy = [f"status-incident:{uid}:{fields['status']}"]
        candidates.append(Candidate(source, str(uid), title, link, kind,
                                    row.get("updated_at") or started, body, ", ".join(components),
                                    "en", fields=fields, legacy_ids=legacy))
    return candidates


def incident_version(item):
    fields = item.fields
    return digest("|".join(str(fields.get(k, "")) for k in
                           ("status", "severity", "services", "start", "end", "resolved")))


def cloud_incident(item):
    # The cloud-announce list is moderated, but only a direct operator bulletin is an incident.
    title = item.title
    if not re.search(r"\b(?:toolforge|cloud vps|wikimedia cloud services|wmcs)\b", title, re.I):
        return
    if re.search(r"\b(?:outage|downtime|disruption|elevated errors|service degradation)\b", title, re.I):
        if not re.search(r"\b(?:ongoing|currently|investigat|identified|resolved|restored|monitoring)\w*", f"{title} {item.text[:450]}", re.I):
            return
        text = f"{title} {item.text[:450]}"
        lifecycle = (("resolved", r"resolved|restored"), ("monitoring", r"monitoring"),
                     ("identified", r"identified"), ("investigating", r"ongoing|currently|investigat"))
        status = next((status for status, pattern in lifecycle if re.search(r"\b(?:" + pattern + r")\b", title, re.I)), None)
        status = status or next((status for status, pattern in lifecycle if re.search(r"\b(?:" + pattern + r")\b", text, re.I)), None)
        refs = re.findall(r"(?:https://wikitech\.wikimedia\.org/wiki/Incidents/[\w/%.-]+|https://phabricator\.wikimedia\.org/T\d+)", item.text)
        if not status or not refs:
            return
        reference = canonical_url(refs[0])
        item.category = "resolved" if status == "resolved" else "incident"
        item.uid = reference
        item.text, action = impact_fields(item.text)
        item.fields.update(status=status, services=item.project, action=action,
                           confirmed=True, severity="", started="", resolved="",
                           references=[reference], corroboration_required=True)


def wikitech_incidents(http, now):
    _, root = document(http.get(WIKITECH_INCIDENTS, ttl=600, permitted=trusted))
    links = []
    for a in root.select('a[href*="/wiki/Incidents/"]'):
        link = official_url(WIKITECH_INCIDENTS, a["href"])
        match = re.search(r"/Incidents/(20\d{2}-\d{2}-\d{2})[^/]*$", link)
        when = iso_datetime(match.group(1)) if match else None
        if when and now - timedelta(days=3) <= when <= now and link not in links:
            links.append(link)
    return links[:4]


def official_corroboration(http, item):
    references = item.fields.get("references", [])
    for reference in references:
        try:
            _, root = document(http.get(reference, ttl=600, permitted=trusted))
        except SourceError:
            continue
        text = clean(root.get_text(" ", strip=True))
        status = item.fields["status"]
        pattern = {
            "resolved": r"\b(?:resolved|restored|recovered|closed, resolved)\b",
            "monitoring": r"\b(?:monitoring|watching)\b",
            "identified": r"\b(?:identified|root cause)\b",
            "investigating": r"\b(?:incident|outage|investigating|downtime)\b",
        }.get(status, r"\bincident\b")
        if re.search(r"\b(?:toolforge|cloud vps|wmcs)\b", text, re.I) and re.search(pattern, text, re.I):
            item.fields["corroboration_required"] = False
            return


def operator_incident(url, html, now):
    _, root = document(html)
    raw = clean(root.get_text(" ", strip=True))
    if not re.search(r"\b(?:incident|outage|unavailable|disruption)\b", raw, re.I):
        return None
    when = re.search(r"/Incidents/(20\d{2}-\d{2}-\d{2})[_-](.+)", url)
    if not when:
        return None
    _, text = document(html)
    paragraphs = [clean(p.get_text(" ", strip=True)) for p in text.find_all("p", limit=15)]
    notice = next((p for p in paragraphs if 55 <= len(p) <= 1200 and re.search(
        r"\b(?:incident|outage|unavailable|disruption)\b", p, re.I)), "")
    if not notice:
        return None
    status_match = re.search(r"\b(?:status|incident status)\s*:?\s*(investigating|identified|monitoring|resolved)\b", raw, re.I)
    if not status_match:
        return None
    status = status_match.group(1).lower()
    service = re.search(r"\b(?:Toolforge|Cloud VPS|WDQS|Wikidata Query Service|MediaWiki API|Wikipedia|"
                        r"Wikimedia Commons|Phabricator|Wikifunctions|Wikisource|Incubator|authentication)\b",
                        notice, re.I)
    if not service:
        return None
    service = service.group()
    return Candidate("wikitech-incidents", canonical_url(url), when.group(2).replace("_", " "), url,
                     "resolved" if status == "resolved" else "incident",
                     now.isoformat(), notice, service, "en",
                     fields={"status": status, "services": service, "confirmed": True,
                             "references": [canonical_url(url)]})


def observe(http, source, url, now, history):
    started = time.monotonic()
    previous = history.get(source, {})
    row = {"checked": now.isoformat(), "scope": "single-runner observation",
           "last_success": previous.get("last_success", ""), "url": url}
    try:
        body = http.get(url, permitted=trusted, ttl=0, cache=False)
        if source == "MediaWiki Action API" and "query" not in json_object(body):
            raise SourceError("api", "Action API response missing query payload")
    except SourceError as exc:
        row.update(status="connectivity_or_request_error", code=exc.code,
                   consecutive_failures=previous.get("consecutive_failures", 0) + 1)
    else:
        elapsed = time.monotonic() - started
        row.update(status="slow_response" if elapsed >= 8 else "reachable",
                   last_success=now.isoformat(), latency_seconds=round(elapsed, 2),
                   consecutive_failures=0)
    history[source] = row
    return row
