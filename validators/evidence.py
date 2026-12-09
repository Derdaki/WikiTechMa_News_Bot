
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit

import dateparser
from bs4 import BeautifulSoup

from collectors.http import SourceError
from models import UTC, canonical_url, clean, date_value

OFFICIAL_HOSTS = {
    "wikimedia.org", "wikimediafoundation.org", "mediawiki.org", "wikidata.org", "wikifunctions.org",
    "wikipedia.org", "wikisource.org", "wikimediastatus.net", "toolforge.org", "openrefine.org",
    "wmnobrasil.org", "wikimedia.statuspage.io", "stspg.co", "stspg.io", "wikimedia.eventyay.com",
}
REPOSITORIES = ("/openrefine/openrefine", "/wikimediabrasil/quickstatements3",
                "/wikimovimentobrasil/quickstatements3")
ARTICLE_ROOT = ".mw-parser-output, .entry-content, article, main, .email-body, #mw-content-text"
SIGNALS = {
    "registration_deadline": r"registration (?:deadline|closes|ends)|deadline to register|fin des inscriptions|date limite d.inscription|آخر موعد للتسجيل|الموعد النهائي للتسجيل",
    "application_deadline": r"(?:application|submission) deadline|applications? clos(?:e|es)|apply (?:by|before)|date limite de candidature|fin des candidatures|آخر أجل للتقديم|آخر موعد للتقديم",
    "scholarship_deadline": r"scholarship (?:application )?deadline|scholarship applications? (?:clos(?:e|es)|are accepted until)|date limite[^:]*bourses?|آخر موعد.{0,20}المنح",
    "registration_open": r"registration (?:opens|opening)|ouverture des inscriptions|فتح التسجيل",
    "start": r"event (?:dates?|starts?|start date)|workshop (?:takes place|dates?)|^dates?(?: de l.événement)?\s*:|date de début|تاريخ (?:الفعالية|البداية)",
    "end": r"event (?:ends?|end date)|^end date|date de fin|تاريخ النهاية",
    "effective": r"effective (?:date|on|from)|takes effect|starting on|à partir du|ابتداء من",
}
FIELD_LABELS = {
    "organizer": r"organi[sz]ers?|organisé par|organisateur|المنظم",
    "location": r"location|venue|lieu|المكان",
    "country": r"country|pays|البلد",
    "format": r"(?:participation )?format|mode de participation|صيغة المشاركة",
    "language": r"(?:required |event )?languages?|langues?|اللغة",
    "fees": r"(?:participation |registration )?fees?|(?:registration )?cost|tarifs?|frais(?: d.inscription)?|رسوم المشاركة",
    "funding": r"funding|financement|التمويل",
    "scholarship": r"scholarships?|bourses?|المنح",
    "requirements": r"eligibility(?: criteria)?|requirements?|who (?:can|should) (?:apply|participate)|admissibilité|conditions|الأهلية|الشروط",
    "eligibility": r"(?:moroccan |geographic )?eligibility|eligible (?:countries|participants)|"
                   r"(?:remote|online) (?:eligibility|participants|participation)|admissibilité|الأهلية",
    "audience": r"target audience|participants?|public cible|الفئة المستهدفة",
    "benefits": r"benefits?|avantages?|الفوائد",
    "action": r"recommended action|action required|preparation|mitigation|workaround|remediation|how to participate|next steps",
    "impact": r"impact|expected impact|what is affected",
    "affected": r"affected (?:software|versions|users|services)|who is affected",
    "risk": r"risk|security impact",
    "purpose": r"purpose|what (?:it does|changed)|overview",
    "supported": r"supported (?:projects|languages|platforms)",
}
MONTH = (r"jan(?:uary|vier)?|feb(?:ruary)?|févr(?:ier)?|mar(?:ch|s)?|apr(?:il)?|avril|may|mai|"
         r"jun(?:e)?|juin|jul(?:y)?|juillet|aug(?:ust)?|août|sep(?:t(?:ember|embre)?)?|"
         r"oct(?:ober|obre)?|nov(?:ember|embre)?|dec(?:ember)?|déc(?:embre)?|"
         r"يناير|فبراير|مارس|أبريل|مايو|يونيو|يوليو|أغسطس|سبتمبر|أكتوبر|نوفمبر|ديسمبر")
CLOCK = r"(?:[ T](?:at\s+|à\s+)?\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:UTC|GMT|Z|[+-]\d{2}:?\d{2}))?)?"
DATES = re.compile(
    rf"\b(?:20\d{{2}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:{MONTH})\s+20\d{{2}}|"
    rf"(?:{MONTH})\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+20\d{{2}}){CLOCK}", re.I)
RANGE = re.compile(rf"\b(\d{{1,2}})\s*[–—-]\s*(\d{{1,2}}\s+(?:{MONTH})\s+20\d{{2}})\b", re.I)
REVERSE_RANGE = re.compile(rf"\b({MONTH})\s+(\d{{1,2}})\s*[–—-]\s*(\d{{1,2}}),?\s+(20\d{{2}})\b", re.I)


def trusted(url):
    try:
        parsed = urlsplit(url)
        path = parsed.path.casefold()
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.port not in {None, 443} or parsed.username or parsed.password:
            return False
    except ValueError:
        return False
    if host in {"github.com", "api.github.com"}:
        path = path.removeprefix("/repos")
        return any(path == repo or path.startswith(repo + "/") for repo in REPOSITORIES)
    return any(host == name or host.endswith("." + name) for name in OFFICIAL_HOSTS)


def official_url(base, value):
    url = urljoin(base, str(value or ""))
    return canonical_url(url, fragment=True) if value and trusted(url) else ""


def document(html):
    soup = BeautifulSoup(html, "html.parser")
    root = soup.select_one(ARTICLE_ROOT) or soup
    for tag in root.select("nav, footer, .mw-editsection, .navbox, .reference, .catlinks, .mw-jump-link, .mw-translate-fuzzy"):
        tag.decompose()
    return soup, root


def language_of(soup):
    explicit = soup.select_one(".mw-parser-output[lang], article[lang], .entry-content[lang]")
    if explicit:
        return explicit["lang"].split("-")[0].lower()
    if soup.html and soup.html.get("lang"):
        return soup.html["lang"].split("-")[0].lower()
    return ""


def explicit_dates(text):
    text = REVERSE_RANGE.sub(r"\1 \2, \4 / \1 \3, \4", text)
    range_match = RANGE.search(text)
    if range_match:
        first, last = range_match.groups()
        text = text[:range_match.start()] + first + " " + last.split(" ", 1)[1] + " / " + last + text[range_match.end():]
    values = []
    for match in DATES.finditer(text):
        raw = match.group()
        try:
            parsed = date_value(raw)
            if parsed is None:
                parsed = dateparser.parse(raw, languages=["en", "fr", "ar"],
                                          settings={"STRICT_PARSING": True})
                if parsed and parsed.tzinfo is None:
                    if ":" in raw:  # Ambiguous local clock time cannot become an exact deadline.
                        continue
                    parsed = parsed.date()
            if parsed:
                values.append(parsed.isoformat())
        except (ValueError, OverflowError):
            continue
    return values


def event_status(value):
    if re.search(r"not cancelled|not canceled|pas annul", value, re.I):
        return ""
    if re.search(r"eventcancel|cancel(?:l)?ed|annul[ée]e?|ملغ", value, re.I):
        return "Cancelled"
    if re.search(r"eventrescheduled|rescheduled|reprogramm[ée]|أعيدت جدولة", value, re.I):
        return "Rescheduled"
    if re.search(r"eventpostponed|postponed|report[ée]e?|مؤجل", value, re.I):
        return "Postponed"
    return ""


def eligibility(evidence):
    text = clean(evidence)
    if not text:
        return "Unconfirmed"
    if re.search(r"\b(?:subject to confirmation|eligibility (?:is )?unconfirmed|may be eligible|might be eligible)\b", text, re.I):
        return "Unconfirmed"
    if re.search(r"(?:morocc(?:o|an)|maroc|المغرب).{0,32}(?:ineligible|excluded|cannot|not eligible|غير مؤهل)|(?:excludes?|except|excluding|sauf|باستثناء)\s+(?:morocc|maroc|المغرب)", text, re.I):
        return "Excluded"
    if re.search(r"\b(?:only|exclusively|uniquement|exclusivement)\b|فقط", text, re.I):
        if re.search(r"\b(?:morocc(?:o|an)|maroc)\b|المغرب", text, re.I):
            if re.search(r"\b(?:residents? of Morocco|Moroccan (?:citizens|residents|contributors))\b", text, re.I):
                return "Confirmed"
            return "Unconfirmed"
        return "Excluded" if re.search(r"(?:residen|citizen|national|based in|countries|pays|مقيم)", text, re.I) else "Unconfirmed"
    if re.search(r"\b(?:open to (?:all countries|everyone|anyone|all Wikimedia contributors)|"
                 r"all nationalities|any country|worldwide eligibility|no geographic(?:al)? restrictions|"
                 r"ouvert à (?:tous les pays|tout le monde)|جميع الجنسيات|جميع البلدان)\b", text, re.I):
        return "Confirmed"
    if re.search(r"(?:(?:open to|eligible[: ]|accepts?)\s+(?:moroccan (?:participants|applicants|residents|contributors))|"
                 r"(?:eligible countries|open to|admissibilité)\s*[:\-]?\s*[^.]{0,110}(?:morocco|maroc|المغرب)|"
                 r"(?:moroccans|moroccan citizens|المغاربة)\s+(?:are eligible|can apply|sont admissibles|مؤهلون))", text, re.I):
        return "Confirmed" if not re.search(r"\b(?:may be|might|pending|subject to confirmation|unconfirmed|unclear)\b", text, re.I) else "Unconfirmed"
    return "Unconfirmed"


FUNDING_CONTEXT = re.compile(r"\b(?:scholarships?|funding|grants?|sponsorship|bourses?|financement)\b|منح|تمويل", re.I)
ACCESS_LANGUAGE = re.compile(r"\b(?:open to|country restrictions|all nationalities|eligible countries|moroccans are eligible)\b|ouvert à|جميع البلدان", re.I)
REMOTE_WELCOME = re.compile(r"\b(?:remote|online) (?:attendees|participants|contributors) (?:are welcome to|can|may) (?:join|work|contribute|participate)\b", re.I)


def remote_workboard(root, url):
    # An explicit invitation plus an official task board is actionable even when
    # in-person attendance and full remote attendance are separate questions.
    for node in root.select("h2,h3,h4"):
        if clean(node.get_text(" ", strip=True)).casefold() not in {"online participation", "remote participation"}:
            continue
        heading = node.parent if "mw-heading" in node.parent.get("class", []) else node
        content = []
        for sibling in heading.find_next_siblings(limit=10):
            if sibling.name in {"h2", "h3", "h4"} or "mw-heading" in sibling.get("class", []):
                break
            content.append(sibling)
        if not REMOTE_WELCOME.search(" ".join(clean(tag.get_text(" ", strip=True)) for tag in content)):
            continue
        for tag in content:
            for anchor in tag.select("a[href]"):
                link = official_url(url, anchor["href"])
                if (urlsplit(link).hostname == "phabricator.wikimedia.org"
                        and re.search(r"work[- ]?board|tasks?", anchor.get_text(" ", strip=True), re.I)):
                    return link
    return ""


def extract_fields(html, url, role=None):
    soup, root = document(html)
    fields = {}
    keys = {
        "name": "verified_title", "startDate": "start", "endDate": "end",
        "eventStatus": "event_status", "inLanguage": "language", "datePublished": "announcement",
    }
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            raw = json.loads(script.string or "")
        except ValueError:
            continue
        nodes = raw if isinstance(raw, list) else [raw]
        for entry in nodes:
            if not isinstance(entry, dict):
                continue
            graph = entry.get("@graph", [entry])
            if not isinstance(graph, list):
                continue
            for node in graph:
                if not isinstance(node, dict) or "Event" not in str(node.get("@type", "")):
                    continue
                for original, key in keys.items():
                    value = node.get(original)
                    if not isinstance(value, str):
                        continue
                    if key in {"start", "end", "announcement"} and not date_value(value):
                        continue
                    if key == "event_status":
                        value = event_status(value)
                    if value:
                        fields[key] = value
                organizer = node.get("organizer", {})
                if isinstance(organizer, dict) and organizer.get("name"):
                    fields["organizer"] = clean(organizer["name"])
                location = node.get("location", {})
                if isinstance(location, dict):
                    if "VirtualLocation" in str(location.get("@type", "")):
                        fields["format"] = "Online"
                    address = location.get("address", {})
                    if isinstance(address, dict):
                        parts = [location.get("name"), address.get("addressLocality"), address.get("addressRegion")]
                        fields["country"] = clean(address.get("addressCountry"))
                        fields["location"] = ", ".join(dict.fromkeys(clean(x) for x in parts if x))
                    elif location.get("name"):
                        fields["location"] = clean(location.get("name"))
                mode = str(node.get("eventAttendanceMode", ""))
                for code, label in (("Mixed", "Hybrid"), ("Online", "Online"), ("Offline", "In-person")):
                    if code in mode:
                        fields["format"] = label
                offers = node.get("offers", {})
                if isinstance(offers, dict):
                    if offers.get("price") is not None:
                        fields["fees"] = clean(f"{offers['price']} {offers.get('priceCurrency', '')}")
                    if official_url(url, offers.get("url")):
                        fields["registration_url"] = official_url(url, offers.get("url"))

    registration = soup.select_one(".ext-campaignevents-events-details, .ext-campaignevents-eventpage-header")
    if registration:
        times = [tag.get("datetime") for tag in registration.select("time[datetime]")]
        for key, value in zip(("start", "end"), times):
            if date_value(value):
                fields.setdefault(key, value)
        timerange = registration.select_one(".ext-campaignevents-time-range")
        if timerange:
            for key in ("start", "end"):
                value = timerange.get("data-mw-" + key)
                if date_value(value):
                    fields[key] = value
        pin = registration.select_one(".ext-campaignevents-textwithicon-widget-icon-map-pin")
        if pin:
            display = pin.parent.select_one(".ext-campaignevents-textwithicon-widget-content")
            if display:
                parts = list(display.stripped_strings)
                formats = {"Online and in-person event": "Hybrid", "Online event": "Online",
                           "In-person event": "In-person"}
                if parts and parts[-1] in formats:
                    fields["format"] = formats[parts.pop()]
                address = display.select_one(".ext-campaignevents-eventpage-header-address")
                if address and "..." not in address.get_text(strip=True):
                    fields.setdefault("location", clean(address.get_text(" ", strip=True)))
                if parts and (address is None or len(parts) > 1):
                    fields.setdefault("country", clean(parts[-1]))
    deadline_keys = [key for key in SIGNALS if key.endswith("_deadline")]
    # The official Hackathon site exposes a dedicated location/date subtitle.
    subtitle = root.select_one(".hackathon-subtitle")
    if subtitle:
        text = clean(subtitle.get_text(" ", strip=True))
        place, separator, _ = text.partition(" – ")
        dates = explicit_dates(text)
        if len(dates) >= 2:
            fields.setdefault("start", dates[0])
            fields.setdefault("end", dates[1])
        if separator and dates:
            city, _, country = place.partition(", ")
            fields.setdefault("location", city)
            if country:
                fields.setdefault("country", country)
    sections = root.find_all(["h2", "h3", "h4", "p", "li", "dt", "dd", "tr"])
    for element in sections[:350]:
        if element.name in {"h2", "h3", "h4", "dt"}:
            following = element.find_next_sibling()
            label = clean(element.get_text(" ", strip=True))
            value = clean(following.get_text(" ", strip=True)) if following and following.name in {"p", "dd", "ul", "ol"} else ""
            line = f"{label}: {value}" if value and len(value) <= 500 else label
        else:
            line = clean(element.get_text(" ", strip=True))
        if len(line) > 560:
            continue
        status = event_status(line)
        if status and re.search(r"^(?:(?:this |the )?(?:event|workshop|hackathon) (?:is |has been )?|status[:\s]+|update[:\s]+)?(?:cancel|postpon|rescheduled|annul|reporté|مؤجل|ملغ)", line, re.I):
            fields.setdefault("event_status", status)
        if re.search(r"\b(?:scholarship|sponsorship)\b.{0,90}\b(?:applications?|requests?) (?:are )?(?:now )?closed\b", line, re.I):
            fields["scholarship"] = "Applications closed"
            fields["scholarship_closed"] = True
        if re.search(r"\b(?:registration is (?:now )?closed|registration has closed)\b", line, re.I):
            fields["registration_closed"] = True
        if re.search(r"\b(?:applications? are (?:now )?closed|applications? have closed)\b", line, re.I) and not re.search(r"scholarship|sponsorship", line, re.I):
            fields["application_closed"] = True
        if re.match(r"^(?:general )?registration (?:will open|opens)\b", line, re.I) and not explicit_dates(line):
            fields.setdefault("registration_note", line)
        if re.search(r"\b(?:hackathon|event|workshop|conference)\b.{0,60}\b(?:will take place|will be held|took place)\b", line, re.I):
            dates = explicit_dates(line)
            if dates:
                fields.setdefault("start", dates[0])
                if len(dates) > 1:
                    fields.setdefault("end", dates[1])
            attendance = re.search(r"\b(?:will take place|will be held) (in[- ]person|online|in a hybrid format)\b", line, re.I)
            if attendance:
                label = attendance.group(1).casefold()
                fields.setdefault("format", "Online" if label == "online" else "Hybrid" if "hybrid" in label else "In-person")
        organiser = re.search(r"\b(?:organized|organised) by (.{3,150}?)(?=\.|$)", line, re.I)
        if organiser:
            fields.setdefault("organizer", organiser.group(1))
        for key, labels in SIGNALS.items():
            match = re.search(labels, line, re.I)
            if not match or (key in {"start", "end"} and any(re.search(SIGNALS[x], line, re.I) for x in deadline_keys)):
                continue
            tail = line[match.end():]
            boundary = re.search(r";|\b(?:deadline|(?:registration|scholarship|application) (?:opens|closes|ends)|published)\b", tail, re.I)
            tail = tail[:boundary.start()] if boundary else tail
            dates = explicit_dates(tail)
            if dates:
                fields.setdefault(key, dates[0])
                if key == "start" and len(dates) == 2:
                    fields.setdefault("end", dates[1])
        if role in deadline_keys and re.match(r"^(?:deadline|closing date|date limite)\s*:", line, re.I):
            dates = explicit_dates(line)
            if dates:
                fields.setdefault(role, dates[0])
        funding_scope = role == "scholarship_deadline" or bool(FUNDING_CONTEXT.search(line))
        remote_scope = bool(re.search(r"\b(?:online|remote) (?:participation|attendees|participants|eligibility|registration)\b", line, re.I))
        eligibility_key = ("scholarship_eligibility_evidence" if funding_scope
                           else "remote_eligibility_evidence" if remote_scope else "eligibility")
        for key, labels in FIELD_LABELS.items():
            match = re.match(rf"^(?:{labels})\s*[:–—]\s*(.+)$", line, re.I)
            if match:
                value = match.group(1).strip()
                is_navigation = re.search(r"^(?:a voluntary and editable list|photos and maps|information on|details about)", value, re.I)
                if not is_navigation:
                    if key in {"eligibility", "requirements"} and (funding_scope or remote_scope):
                        fields.setdefault(eligibility_key, value)
                    else:
                        fields.setdefault(key, value)
        if ACCESS_LANGUAGE.search(line):
            prior = fields.get(eligibility_key, "")
            if not prior or eligibility(line) == "Excluded":
                fields[eligibility_key] = line
        if re.search(r"^the target audience of .{1,100} is experienced developers\b", line, re.I):
            fields.setdefault("audience", "Experienced contributors who know the Wikimedia technical environment")
    for anchor in soup.select("a[href]"):
        label = clean(anchor.get_text(" ", strip=True))
        target = official_url(url, anchor["href"])
        if not target or canonical_url(target) == canonical_url(url):
            continue
        if not root in anchor.parents and "special:registerforevent" not in target.lower():
            continue
        for key, pattern in {
            "scholarship_url": r"^(?:apply for (?:a |the )?scholarship|scholarship applications?|scholarships?|demander une bourse|المنح)",
            "registration_url": r"^(?:participants?\s*&\s*registration|register(?: now| here| for\b.*)?|registration(?: form)?|sign up|s.inscrire|inscription|سجل|التسجيل)$",
            "application_url": r"^(?:application(?: form)?|apply(?: now| here)?|postuler|التقديم)$",
            "docs": r"^(?:documentation|user guide|release notes)$",
            "tool_url": r"^(?:try (?:it|the tool)|access the tool|use it|open the tool)$",
        }.items():
            if re.search(pattern, label, re.I):
                fields.setdefault(key, target)
        if "special:registerforevent" in target.lower():
            fields.setdefault("registration_url", target)
    if not fields.get("format") and fields.get("location"):
        where = fields["location"].casefold()
        if where in {"online", "virtual", "en ligne", "عن بعد"}:
            fields["format"] = "Online"
    if fields.get("format", "").casefold() in {"online", "virtual", "en ligne", "عن بعد"}:
        fields["format"] = "Online"
        fields["online"] = True
    if fields.get("format", "").casefold() == "hybrid":
        fields["online"] = True
    remote = remote_workboard(root, url)
    if remote:
        fields["remote_workboard"] = remote
    return fields, soup, root


def verify_event(http, item):
    html = http.get(item.url, ttl=1800, permitted=trusted)
    fields, soup, root = extract_fields(html, item.url)
    item.language = item.language or language_of(soup)
    for key in ("start", "end"):
        if fields.get(key) and not isinstance(date_value(fields[key]), datetime):
            original = date_value(item.fields.get(key))
            if isinstance(original, datetime) and original.date() == date_value(fields[key]):
                fields[key] = item.fields[key]
    item.fields.update(fields)
    item.title = fields.get("verified_title") or item.title
    evidence = []
    for role, link in (("registration_deadline", "registration_url"),
                       ("scholarship_deadline", "scholarship_url"),
                       ("application_deadline", "application_url")):
        target = item.fields.get(link)
        if not target:
            continue
        try:
            details, _, _ = extract_fields(http.get(target, ttl=3600, permitted=trusted), target, role)
        except SourceError as exc:
            evidence.append(f"{link}: {exc.code}")
            # A failed dedicated page must not make a new deadline look verified.
            if link != "registration_url" or "special:registerforevent" not in target.lower():
                item.fields.pop(role, None)
            continue
        for key in (role, "scholarship_deadline", "registration_open", "registration_note", "fees",
                    "funding", "scholarship", "registration_closed", "scholarship_closed", "application_closed",
                    "scholarship_eligibility_evidence", "remote_eligibility_evidence", "remote_workboard"):
            if role == "scholarship_deadline" and key in {"remote_eligibility_evidence", "remote_workboard"}:
                continue
            if details.get(key):
                item.fields[key] = details[key]
        if role != "scholarship_deadline":
            for key in ("requirements", "audience"):
                if details.get(key):
                    item.fields[key] = details[key]
            # An explicit restriction anywhere on an official participation page
            # takes precedence over general promotional language.
            if details.get("eligibility") and eligibility(item.fields.get("eligibility")) != "Excluded":
                item.fields["eligibility"] = details["eligibility"]
    item.fields["ma_eligibility"] = eligibility(item.fields.get("eligibility") or item.fields.get("requirements"))
    item.fields["scholarship_eligibility"] = eligibility(item.fields.get("scholarship_eligibility_evidence"))
    item.fields["remote_eligibility"] = eligibility(item.fields.get("remote_eligibility_evidence"))
    remote = item.fields.get("remote_workboard")
    if remote and item.fields["remote_eligibility"] != "Excluded" and item.category != "opportunity":
        try:
            http.get(remote, ttl=3600, permitted=trusted)
        except SourceError as exc:
            evidence.append(f"remote_workboard: {exc.code}")
        else:
            item.fields["verified_remote_work"] = True
    item.fields["verification_warnings"] = evidence
    item.fields["verified"] = True
    # Choose passages by purpose, audience, and practical activity evidence.
    passages = [clean(tag.get_text(" ", strip=True)) for tag in root.find_all(["p", "li", "dd"], limit=100)]
    def programme_evidence(passage):
        activity = re.findall(r"\b(?:participants?|workshop|training|learn|develop\w*|tools?|"
                              r"programme|program|contribute|session|atelier|formation)\b", passage, re.I)
        technical = re.findall(r"mediawiki|toolforge|wikidata|wikifunctions|software|\bapi\b|"
                               r"technical community|openrefine|query|script|wikibase", passage, re.I)
        return len(set(activity)) + 2 * len(set(technical))

    ranked = sorted((p for p in passages if 45 <= len(p) <= 540), key=programme_evidence, reverse=True)
    if ranked:
        item.text = "\n".join(dict.fromkeys(ranked[:4]))
        if programme_evidence(ranked[0]) >= 3:
            item.fields.setdefault("purpose", ranked[0])
        audience = next((p for p in ranked if p != item.fields.get("purpose") and re.search(
            r"\b(?:developers|contributors|maintainers|editors)\b.{0,85}\b(?:will work|are invited|can participate|can apply)\b",
            p, re.I)), "")
        if audience:
            item.fields.setdefault("audience", audience)
    if item.category == "opportunity" and item.fields.get("application_deadline") and not item.fields.get("application_url"):
        if item.fields.get("registration_url"):
            item.fields["application_url"] = item.fields["registration_url"]
    item.published = item.fields.get("announcement") or item.published
    return item
