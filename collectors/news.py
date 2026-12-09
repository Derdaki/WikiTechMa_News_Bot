
import calendar
import hashlib
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlsplit

import feedparser
from bs4 import BeautifulSoup

from collectors.http import SourceError, mw_api
from models import UTC, Candidate, canonical_url, clean, digest, iso_datetime, normalized
from validators.evidence import document, explicit_dates, extract_fields, official_url, trusted

META = "https://meta.wikimedia.org"
MEDIAWIKI = "https://www.mediawiki.org"
WIKITECH = "https://wikitech.wikimedia.org"
MAILING = "https://lists.wikimedia.org/hyperkitty/list/"
FEEDS = {
    "diff": ("https://diff.wikimedia.org/feed/", ""),
    "foundation": ("https://wikimediafoundation.org/news/feed/", ""),
    "mediawiki-announce": (MAILING + "mediawiki-announce@lists.wikimedia.org/feed/", "MediaWiki"),
    "cloud-announce": (MAILING + "cloud-announce@lists.wikimedia.org/feed/", "Wikimedia Cloud Services"),
    "abstract-wikipedia": (MAILING + "abstract-wikipedia@lists.wikimedia.org/feed/", "Wikifunctions / Abstract Wikipedia"),
    "wikidata": (MAILING + "wikidata@lists.wikimedia.org/feed/", "Wikidata / WDQS"),
    "morocco": (MAILING + "wikimedia-ma@lists.wikimedia.org/feed/", "Wikimedia Morocco"),
}
PROJECT_PAGES = {
    "wikifunctions": ("https://www.wikifunctions.org/wiki/Wikifunctions:Status_updates", "Wikifunctions"),
    "commons": ("https://commons.wikimedia.org/wiki/Commons:Village_pump/Technical", "Wikimedia Commons"),
    "incubator": ("https://incubator.wikimedia.org/wiki/Incubator:Community_Portal", "Wikimedia Incubator"),
    "wdqs": ("https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/WDQS_backend_update", "Wikidata Query Service"),
}
TOOLFORGE = WIKITECH + "/wiki/Portal:Toolforge/Changelog"
API_LOG = MEDIAWIKI + "/wiki/API:REST_API/Changelog"
QUICKSTATEMENTS = "https://raw.githubusercontent.com/wikimediabrasil/quickstatements3/main/CHANGELOG.md"
OPENREFINE = "https://api.github.com/repos/OpenRefine/OpenRefine/releases?per_page=8"
HACKATHON = MEDIAWIKI + "/wiki/Wikimedia_Hackathon"
WIKITECHMA = META + "/wiki/WikiTechMa_%E2%80%94_Wikimedia_Morocco_Technical_Initiative"
EVENT_INDEX = MEDIAWIKI + "/wiki/Events"
SECURITY_TITLE = re.compile(r"security (?:and maintenance )?(?:pre-)?release|security (?:advisory|update|incident)|data breach|avis de sécurité|تحديث أمني", re.I)
EVENT_TITLE = re.compile(r"hackathon|workshop|technical summit|developer summit|atelier|هاكاثون|ورشة|wikidata (?:days|con)", re.I)
OPPORTUNITY = re.compile(r"scholarship|fellowship|call for (?:applications|proposals)|applications? (?:are )?open|apply for|bourses?|appel à candidatures|منح|باب الترشح", re.I)
NEW_TOOL = re.compile(r"\b(?:introducing|launch(?:ing|es)?|new)\b.{0,45}\b(?:tool|gadget|bot|extension)\b|nouvel outil|أداة جديدة", re.I)


def wiki_url(base, title):
    return base + "/wiki/" + quote(title.replace(" ", "_"), safe="/:")


def feed_entries(body):
    parsed = feedparser.parse(body)
    if parsed.bozo or not parsed.version:
        raise SourceError("malformed_feed", "RSS or Atom document could not be parsed")
    return parsed


def text_html(value):
    return clean(BeautifulSoup(value or "", "html.parser").get_text(" ", strip=True))


def rfc_date(entry):
    parts = entry.get("published_parsed") or entry.get("created_parsed")
    return datetime.fromtimestamp(calendar.timegm(parts), tz=UTC).isoformat() if parts else ""


def tags_of(entry):
    return " ".join(str(tag.get("term", "")) for tag in entry.get("tags", []))


def feed(http, source, now):
    url, project = FEEDS[source]
    parsed = feed_entries(http.get(url, ttl=480, permitted=trusted, validate=feed_entries))
    records = []
    for entry in parsed.entries[:30]:
        link = entry.get("link", "")
        title = text_html(entry.get("title"))
        title = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", title)
        if not title or not trusted(link) or re.match(r"^(?:re|fwd|aw|sv):", title, re.I):
            continue
        published = rfc_date(entry)
        when = iso_datetime(published)
        if not when or when < now - timedelta(days=10) or when > now + timedelta(hours=1):
            continue
        fragments = entry.get("content", [])
        summary = text_html(fragments[0].get("value")) if fragments else text_html(entry.get("summary"))
        tags = tags_of(entry)
        kind = "update"
        if source in {"mediawiki-announce", "cloud-announce", "foundation"} and SECURITY_TITLE.search(title):
            kind = "security"
        elif OPPORTUNITY.search(title):
            kind = "opportunity"
        elif EVENT_TITLE.search(title) and re.search(r"\b(?:registration|join|upcoming|save the date|will|coming|register|inscription|تسجيل)\b", f"{title} {summary[:700]}", re.I):
            kind = "event"
        elif NEW_TOOL.search(title):
            kind = "tool"
        elif source == "morocco":
            kind = "morocco"
        language = str(entry.get("language") or "").lower().split("-")[0]
        item = Candidate(source, canonical_url(link), title, canonical_url(link), kind, published,
                         summary[:6000], project, language, fields={
                             "tags": tags, "publisher": source, "feed_url": url,
                         }, legacy_ids=[f"rss:{link}"])
        if source == "mediawiki-announce" and re.search(r"releas|announc", title, re.I):
            item.fields.update(audience="MediaWiki administrators and extension maintainers",
                               affected="MediaWiki installations on the release branches listed in the announcement",
                               docs="https://www.mediawiki.org/wiki/Release_notes")
        records.append(item)
    return records


def tech_news(http, now):
    result = mw_api(http, META + "/w/api.php", action="parse", page="Tech/News/Latest",
                    prop="text", redirects=1, disableeditsection=1)
    try:
        page = result["parse"]
        title, html = page["title"], page["text"]
        year, week = map(int, re.fullmatch(r"Tech/News/(\d{4})/(\d{1,2})", title).groups())
        when = date.fromisocalendar(year, week, 1)
    except (AttributeError, ValueError, KeyError, TypeError):
        raise SourceError("tech_news_schema", "Latest Tech News did not resolve to an issue") from None
    if now.date() - when > timedelta(days=8):
        return []
    _, root = document(html)
    bullets = []
    active = False
    sections = ("updates for editors", "updates for technical contributors", "weekly highlight",
                "updates for volunteers", "in depth")
    for node in root.find_all(["h2", "h3", "h4", "p", "ul"]):
        label = clean(node.get_text(" ", strip=True)).casefold().rstrip(":")
        if node.name.startswith("h") or (node.name == "p" and node.find(["b", "strong"]) and len(label) < 65):
            active = any(label.startswith(section) for section in sections)
        elif active and node.name == "ul" and not node.find_parent("li"):
            for li in node.find_all("li", recursive=False):
                line = re.sub(r"\[\d+\]|^Image:\s*Recurrent item\s*", "", clean(li.get_text(" ", strip=True)))
                if len(line) >= 35 and line not in bullets:
                    bullets.append(line)
    if not bullets:
        raise SourceError("tech_news_schema", "No editorial Tech News sections found")
    actionable = re.compile(r"edit checks|templates|(?:api|bot|script)\b|labels?|password|search|deployment|deprecat", re.I)
    cosmetic = re.compile(r"updating the colors|styling|visual appearance|colour scheme", re.I)
    bullets = sorted(bullets, key=lambda line: (bool(cosmetic.search(line)), not bool(actionable.search(line))))
    return [Candidate("tech-news", title, f"Tech News: {year}-{week:02d}", wiki_url(META, title),
                      published=when.isoformat(), text="\n".join(bullets[:7]), project="Wikimedia",
                      language="en", fields={"rolling": True, "entries": bullets[:5],
                                             "audience": "Wikimedia editors and technical contributors"},
                      legacy_ids=[f"tech-news:{title}"])]


def toolforge(http, now):
    _, root = document(http.get(TOOLFORGE, ttl=600, permitted=trusted))
    entries = []
    recognized = False
    for term in root.find_all("dt"):
        dates = explicit_dates(term.get_text(" ", strip=True))
        if not dates:
            continue
        when = date.fromisoformat(dates[0])
        recognized = True
        if not now.date() - timedelta(days=7) <= when <= now.date():
            continue
        for line in term.find_next_siblings():
            if line.name != "dd":
                break
            value = clean(line.get_text(" ", strip=True))
            if len(value) < 25:
                continue
            links = [official_url(TOOLFORGE, a.get("href")) for a in line.select("a[href]")]
            tickets = [link for link in links if urlsplit(link).hostname == "phabricator.wikimedia.org"]
            uid = f"{when}:{digest(normalized(value))}"
            entries.append(Candidate("toolforge", uid, "Toolforge: " + value[:125], TOOLFORGE,
                                     published=str(when), text=value, project="Toolforge", language="en",
                                     fields={"rolling": True, "references": tickets,
                                             "audience": "Toolforge tool maintainers and bot operators"},
                                     legacy_ids=[f"toolforge:{when}:{hashlib.sha1(value.encode()).hexdigest()}"]))
    if not recognized:
        raise SourceError("changelog_schema", "No dated Toolforge sections found")
    return entries


def api_changelog(http, now):
    _, root = document(http.get(API_LOG, ttl=600, permitted=trusted))
    month_date = None
    entries = []
    for node in root.find_all(["h2", "h3", "h4", "li"]):
        if node.name != "li":
            label = clean(node.get_text(" ", strip=True))
            match = re.fullmatch(r"([A-Za-z]+) (20\d{2})", label)
            if match:
                try:
                    month_date = datetime.strptime(label, "%B %Y").date()
                except ValueError:
                    pass
            continue
        if not month_date or month_date != now.date().replace(day=1) or node.find("li"):
            continue
        value = clean(node.get_text(" ", strip=True))
        if len(value) < 35:
            continue
        uid = f"{month_date:%Y-%m}:{digest(normalized(value))}"
        entries.append(Candidate("api-changelog", uid, value[:125], API_LOG,
                                 published=now.date().isoformat(), text=value, project="Wikimedia APIs",
                                 language="en", fields={"rolling": True, "dated_section": str(month_date),
                                                         "audience": "API consumers, bot operators and tool maintainers"}))
    return entries


def project_page(http, source, now):
    url, project = PROJECT_PAGES[source]
    _, root = document(http.get(url, ttl=600, permitted=trusted))
    entries = []
    for node in root.find_all(["h2", "h3", "li"], limit=500):
        title = clean(node.get_text(" ", strip=True))
        if not 10 <= len(title) <= 160:
            continue
        if node.name == "li":
            links = node.find_all("a", href=True, recursive=True)
            if not links:
                continue
            anchor = links[0]
            link = official_url(url, anchor["href"])
            date_match = re.search(r"\b(20\d{2})[ -](\d{2})[ -](\d{2})\b", title)
            if source != "wikifunctions" or not date_match or not link:
                continue
            published = "-".join(date_match.groups())
            when = iso_datetime(published)
            if not when or not now - timedelta(days=9) <= when <= now:
                continue
            _, article = document(http.get(link, ttl=1800, permitted=trusted))
            lines = [clean(p.get_text(" ", strip=True)) for p in article.find_all(["p", "li"], limit=35)]
            summary = "\n".join(p for p in lines if 35 <= len(p) <= 600)[:2300]
        else:
            heading = node.parent if "mw-heading" in node.parent.get("class", []) else node
            fragments = []
            for sibling in heading.find_next_siblings(limit=7):
                if sibling.name in {"h2", "h3"} or "mw-heading" in sibling.get("class", []):
                    break
                fragments.append(clean(sibling.get_text(" ", strip=True)))
            summary = " ".join(fragments)[:3500]
            # The first signed/explicit date anchors a new section, not its latest reply.
            dates = explicit_dates(title) or explicit_dates(summary)
            published = dates[0] if dates else ""
            when = iso_datetime(published)
            if not when or not now - timedelta(days=7) <= when <= now:
                continue
            if not re.search(r"announc|launch|deprecat|migration|change|release|maintenance|outage|disabled", title, re.I):
                continue
            heading_id = node.get("id") or (node.find(id=True) or {}).get("id")
            link = url + "#" + heading_id if heading_id else url
        if summary:
            entries.append(Candidate(source, f"{published}:{normalized(title)}", title, link,
                                     published=published, text=summary, project=project, language="en",
                                     fields={"rolling": True, "discussion": source in {"commons", "incubator"}}))
        if len(entries) >= 7:
            break
    return entries


def permitted_release(url):
    return trusted(url) or url == QUICKSTATEMENTS


def quickstatements(http, now):
    body = http.get(QUICKSTATEMENTS, ttl=3600, permitted=permitted_release)
    entries = []
    for header, text in re.findall(r"(?m)^##\s+([^\n]+)\n([\s\S]*?)(?=^##\s|\Z)", body):
        dates = explicit_dates(header)
        when = iso_datetime(dates[0]) if dates else None
        if not when or when < now - timedelta(days=8) or when > now:
            continue
        version = re.search(r"\b\d+\.\d+(?:\.\d+)?\b", header)
        if not version:
            continue
        tag = version.group()
        entries.append(Candidate("quickstatements", tag, f"QuickStatements 3 {tag}",
                                 "https://github.com/wikimediabrasil/quickstatements3/blob/main/CHANGELOG.md",
                                 published=dates[0], text=text[:6000], project="QuickStatements", language="en",
                                 fields={"rolling": True, "audience": "Wikidata and Wikibase batch editors",
                                         "docs": META + "/wiki/QuickStatements_3.0/Documentation/User_guide"}))
    return entries


def openrefine(http, now):
    import json

    try:
        releases = json.loads(http.get(OPENREFINE, ttl=3600, permitted=trusted))
        if not isinstance(releases, list):
            raise ValueError
    except ValueError:
        raise SourceError("release_schema", "OpenRefine releases returned invalid JSON") from None
    items = []
    for release in releases:
        published = release.get("published_at")
        when = iso_datetime(published)
        if not when or when < now - timedelta(days=8) or when > now or release.get("prerelease"):
            continue
        lines = release.get("body", "").splitlines()
        related = [line for line in lines if re.search(r"wikidata|wikibase|wikimedia|commons|quickstatements", line, re.I)]
        if related and trusted(release.get("html_url", "")):
            items.append(Candidate("openrefine", str(release["id"]), f"OpenRefine {release['tag_name']}: Wikimedia changes",
                                   release["html_url"], published=published, text="\n".join(related),
                                   project="OpenRefine / Wikimedia", language="en",
                                   fields={"audience": "Contributors using OpenRefine for Wikimedia uploads",
                                           "docs": "https://openrefine.org/docs/manual/wikibase/overview"}))
    return items


def enrich_operator_announcement(item):
    text = clean(item.text)
    fields = item.fields
    if item.source == "cloud-announce" and re.search(r"push.to.deploy", item.title, re.I):
        if re.search(r"out of beta|promot\w+ it from the\s+beta status", text, re.I):
            fields.update(purpose="Toolforge has moved Push-to-Deploy out of beta and considers its current features and APIs stable.",
                          audience="Maintainers who build or deploy tools and jobs on Toolforge.",
                          why="Maintainers can use a Git push to build and deploy a tool with its configuration tracked in source control.",
                          action="See the deployment guide for setup. Existing users can continue using their current configuration.",
                          docs=WIKITECH + "/wiki/Help:Toolforge/Deploy_your_tool")
    elif item.source == "wikidata" and re.search(r"Wikidata Query Service v2", item.title, re.I):
        migration = "https://www.wikidata.org/wiki/Wikidata:SPARQL_query_service/WDQS_backend_update/Migrate"
        dated = re.search(r"The old service will start to degrade on ([^.]+) and will be switched off on ([^.]+)\.", text, re.I)
        if migration in text and dated:
            fields.update(purpose=f"Some example queries still fail on WDQS v2. WDQS v1 will begin to degrade on {dated[1]} and is scheduled to shut down on {dated[2]}.",
                          audience="Wikidata contributors who run SPARQL queries and maintain queries, tools, or bots.",
                          why="A query that runs on the new backend can still return different results.",
                          action="Test queries on WDQS v2, compare the results, and migrate dependent tools and bots using the guide.",
                          docs=migration)
    elif item.source == "mediawiki-announce" and re.search(r"security pre.release", item.title, re.I):
        if re.search(r"issuing a security and maintenance release", text, re.I):
            branches = re.findall(r"\b(\d+\.\d+)\.\d+\b", item.title)
            if branches:
                fields["affected"] = "MediaWiki " + ", ".join(f"{branch}.x" for branch in branches)
            fields["action"] = "Plan to upgrade your supported branch when its maintenance release is published."
            dates = re.search(r"aiming for \w+, ([A-Za-z]+ \d+)(?:st|nd|rd|th), at latest by \w+, ([A-Za-z]+ \d+)(?:st|nd|rd|th)", text, re.I)
            if dates:
                fields["release_window"] = f"Target {dates[1]} (fallback {dates[2]})"
            fields["docs"] = MEDIAWIKI + "/wiki/Version_lifecycle"


def enrich_article(http, item):
    body = http.get(item.url, ttl=1800, permitted=trusted)
    fields, soup, root = extract_fields(body, item.url)
    item.fields.update(fields)
    declared = (soup.html.get("lang", "").split("-")[0].lower() if soup.html else "")
    # The HyperKitty interface language may differ from its message.
    if declared != "en" and urlsplit(item.url).hostname != "lists.wikimedia.org":
        item.language = item.language or declared
    parts = [clean(p.get_text(" ", strip=True)) for p in root.find_all(["p", "li", "pre"], limit=100)]
    mailing = soup.select_one(".email-body") if urlsplit(item.url).hostname == "lists.wikimedia.org" else None
    if mailing:
        item.text = re.split(r"(?m)^--\s*$", mailing.get_text(" ", strip=True), maxsplit=1)[0][:8000]
        enrich_operator_announcement(item)
    elif urlsplit(item.url).hostname != "lists.wikimedia.org":
        attributable = [part for part in parts if 45 <= len(part) <= 800]
        if attributable:
            item.text = "\n".join(attributable)[:8000]
    if not item.fields.get("references"):
        refs = [official_url(item.url, a["href"]) for a in root.select("a[href]")]
        item.fields["references"] = list(dict.fromkeys(
            value for value in refs if re.search(r"^https://phabricator\.wikimedia\.org/T\d+$", value)
        ))[:8]
    return item
