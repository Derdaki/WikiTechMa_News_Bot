
"""Public Wikimedia-Incident records. Ordinary Maniphest task activity is out of scope."""

import re
from datetime import timedelta

from bs4 import BeautifulSoup

from collectors.http import SourceError
from models import clean, iso_datetime
from validators.evidence import explicit_dates

HOST = "https://phabricator.wikimedia.org"
INCIDENT_PROJECT = "/tag/wikimedia-incident/"
# The incident workboard's own Open Tasks link. No authenticated Conduit or broad activity feed.
INCIDENT_QUERY = (HOST + "/maniphest/?project=PHID-PROJ-jpysj5rksyrh25knsg4n"
                  "&statuses=open()&group=none&order=newest")
SIGNIFICANT = {"/tag/incident_severity_1/": "Sev1", "/tag/incident_severity_2/": "Sev2"}
IMPACT = re.compile(r"\b(?:outage|unavailable|packet loss|degrad\w*|timeouts?|"
                    r"\dxx|elevated errors|service disruption|power loss|read.only)\b", re.I)
RESTORED = re.compile(r"\b(?:service|traffic|editing|queries|replication|connectivity|errors?)\b"
                     r".{0,55}\b(?:restored|returned to normal|recovered|back to normal)\b", re.I)


def phab_only(url):
    return url.startswith(HOST + "/")


def links_with_tags(row):
    return {a["href"] for a in row.select('a.phui-tag-view[href^="/tag/"]')}


def shortlist(html):
    page = BeautifulSoup(html, "html.parser")
    form = page.find("form", action=re.compile(r"^/maniphest/(?:query/|$)"))
    rows = page.select('li[data-sigil~="maniphest-task"]')
    if not (rows or (form and "No tasks found." in page.get_text(" ", strip=True))):
        raise SourceError("phabricator_schema", "Public incident query did not return a Maniphest task list")
    for row in rows:
        anchor = row.select_one('a.phui-oi-link[href]')
        if not anchor or not re.fullmatch(r"/T\d+", anchor["href"]):
            continue
        tags = links_with_tags(row)
        severity = next((level for tag, level in SIGNIFICANT.items() if tag in tags), None)
        if INCIDENT_PROJECT in tags and severity:
            yield anchor["href"][1:]


def task_observation(html, task, now, previous=None):
    page = BeautifulSoup(html, "html.parser")
    header = page.select_one(".phui-header-subheader")
    title = page.select_one(".phui-header-header")
    body = page.select_one(".phabricator-remarkup")
    tags = links_with_tags(page.select_one(".phui-property-list-view") or page)
    if not tags.intersection(SIGNIFICANT):
        tags = links_with_tags(page)
    severity = next((level for tag, level in SIGNIFICANT.items() if tag in tags), None)
    if not all((header, title, body, severity)) or INCIDENT_PROJECT not in tags:
        return None
    details = clean(header.get_text(" ", strip=True))
    if not re.search(r"\bPublic\b", details):
        return None
    description = clean(body.get_text(" ", strip=True))
    if not (IMPACT.search(description) or IMPACT.search(title.get_text(" ", strip=True))):
        return None

    # Use explicit incident/timeline dates or the original creation event.
    # Modification dates often reflect postmortem work months after restoration.
    dated_sections = [clean(node.get_text(" ", strip=True)) for node in body.find_all(["h2", "h3", "h4", "p"])]
    dates = [value for line in dated_sections if
             re.match(r"^(?:incident date|timeline|incident started|started(?: at| on)?|date started)\b", line, re.I)
             for value in explicit_dates(line)]
    if not dates:
        for event in page.select(".phui-timeline-event-view"):
            if not re.search(r"\bcreated this task\b", event.get_text(" ", strip=True), re.I):
                continue
            stamp = event.select_one(".phui-timeline-extra-information")
            dates = explicit_dates(clean(stamp.get_text(" ", strip=True))) if stamp else []
            break
    previous = previous or {}
    started = min(dates, default=previous.get("incident_date", ""))
    when = iso_datetime(started)
    state = ""
    if re.search(r"\bin progress\b", details, re.I) and not RESTORED.search(description):
        if when and now - timedelta(hours=48) <= when <= now + timedelta(hours=6):
            state = "active_investigation"
    elif previous.get("status") in {"active_investigation", "restored"} and (
            RESTORED.search(description) or re.search(r"\bclosed,\s*resolved\b", details, re.I)):
        state = "restored" if RESTORED.search(description) else "task_closed_restoration_unconfirmed"
    if not state:
        return None
    return {"task": task, "title": clean(title.get_text(" ", strip=True)), "url": f"{HOST}/{task}",
            "severity": severity, "status": state, "incident_date": started, "checked": now.isoformat()}


def inspect(http, now, previous):
    # The 10-minute HTTP cache and three-task ceiling keep this source bounded.
    html = http.get(INCIDENT_QUERY, ttl=570, permitted=phab_only)
    active = [task for task, row in previous.items() if row.get("status") == "active_investigation"]
    tasks = list(dict.fromkeys([*active[:2], *shortlist(html)]))[:3]
    observed, errors = {}, {}
    for task in tasks:
        try:
            body = http.get(f"{HOST}/{task}", ttl=570, permitted=phab_only)
        except SourceError as exc:
            errors[task] = exc.code
            if task in previous:
                observed[task] = previous[task]
            continue
        row = task_observation(body, task, now, previous.get(task))
        if row:
            observed[task] = row
    return observed, errors
