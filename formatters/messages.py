
import re
from datetime import datetime

from config import TZ
from models import clean, date_value, iso_datetime
from publishers.telegram import length

UNKNOWN = "Not announced"
NO_ACTION = "No action has been announced."
ACTION = re.compile(r"^(?:please|we recommend|users should|you can|you should|"
                    r"upgrade|update|switch|register|apply|enable|disable|avoid|"
                    r"retry|pause|use|check|review|plan|move|replace|download)\b", re.I)
CHANGE = re.compile(r"\b(?:will|can now|now supports|is now|is changing|no longer|"
                    r"release[ds]?|added|removed|replac\w+|fixed|launch\w*|improv\w*|"
                    r"deprecat\w*|started|supports?|changed|introduc\w*|disabled)\b", re.I)
CONSEQUENCE = re.compile(r"\b(?:means|allows|affects?|so (?:that|you)|reduces?|prevents?|"
                         r"lets? (?:you|users|editors)|no longer|can now|compatible|incompatible)\b", re.I)
SENSITIVE_SECURITY = re.compile(r"proof.of.concept|payload|attack steps|exploit code|"
                                r"\bcurl\b|https?://|\{\{|<script|wget|[;&|]\s*(?:bash|sh|cmd)\b", re.I)


def cap(text, maximum):
    text = str(text or "")
    if length(text) <= maximum:
        return text
    prefix = text.encode("utf-16-le")[:2 * (maximum - 1)].decode("utf-16-le", errors="ignore")
    head, _, tail = prefix.rpartition(" ")
    return (head if head and len(tail) < 35 else prefix).rstrip() + "…"


def dt_label(value):
    parsed = date_value(value)
    if isinstance(parsed, datetime):
        return parsed.astimezone(TZ).strftime("%d %b %Y, %H:%M Morocco time")
    return parsed.strftime("%d %b %Y") if parsed else UNKNOWN


def span(start, end):
    values = list(dict.fromkeys(dt_label(x) for x in (start, end) if date_value(x)))
    return " → ".join(values) or UNKNOWN


def duration(start, end):
    a, b = date_value(start), date_value(end)
    if not isinstance(a, datetime) or not isinstance(b, datetime) or b < a:
        return None
    seconds = (b - a).total_seconds()
    days, remainder = divmod(int(seconds // 60), 1440)
    hours, minutes = divmod(remainder, 60)
    return " ".join(f"{v} {noun}{'' if v == 1 else 's'}" for v, noun in
                    ((days, "day"), (hours, "hour"), (minutes, "minute")) if v) or "Less than 1 minute"


def passages(text):
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    cleaned = re.sub(r"https?://\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", "", cleaned)
    lines = re.split(r"[\n]+|(?<=[.!?])\s+(?=[A-Z])", cleaned)
    return list(dict.fromkeys(line for raw in lines
                             if 32 <= len(line := clean(raw.strip("*#• \t"))) <= 560))


def choose(lines, pattern, exclude=(), count=2):
    return " ".join(line for line in [p for p in lines if p not in exclude and pattern.search(p)][:count])


def facts(item):
    fields = item.fields
    parts = passages(item.text)
    actions = fields.get("action") or choose(parts, ACTION, count=1)
    change = fields.get("purpose") or choose(parts, CHANGE, (actions,))
    if fields.get("entries"):
        change = "\n".join("• " + cap(entry, 290) for entry in fields["entries"][:4])
    if not change:
        relevant = [part for part in parts if part not in {actions, item.title}]
        change = max(relevant, key=lambda line: len(set(re.findall(r"\b[A-Z][A-Za-z-]+\b|\d+", line))),
                     default="")
    consequence = fields.get("why") or choose(parts, CONSEQUENCE, (change, actions), count=1)
    if consequence and consequence in change:
        consequence = ""
    audience = fields.get("affected") or fields.get("audience")
    if not audience:
        audience = choose(parts, re.compile(r"\b(?:for|affects)\s+(?:editors|developers|operators|maintainers|contributors|users)\b", re.I), (change,), count=1)
    return change, consequence, audience, actions


class Message:
    def __init__(self, headline, title=""):
        self.body = [cap(headline, 150)]
        self.links = []
        if title:
            self.body.append(cap(title, 210))

    def field(self, label, value, *, optional=False):
        if value or not optional:
            self.body.append(f"{label}: {cap(clean(value) or UNKNOWN, 185)}")

    def section(self, label, value, limit=430):
        if value:
            self.body.append(f"\n{label}\n{cap(value, limit)}")

    def link(self, label, value):
        if value and length(value) <= 550 and value.startswith("https://"):
            self.links.append(f"🔗 {label}: {value}")

    def finish(self, tag):
        suffix = "\n".join(["", *self.links, "", f"#WikiTechMa #{tag}"])
        # Reserve room for complete source and registration URLs.
        return cap("\n".join(self.body), 4096 - length(suffix)) + suffix


def render(item, now):
    f = item.fields
    title = item.title
    kind = item.category
    change, why, audience, action = facts(item)
    summary = change or f.get("summary", "") or title
    service = f.get("services") or item.project or "Wikimedia"
    if kind == "incident":
        m = Message(f"🚨 SERVICE INCIDENT | {service}", title)
        m.field("🔴 Status", f.get("status", "").replace("_", " ").title())
        m.field("⚠️ Severity", f.get("severity", "").title())
        m.field("🖥️ Affected services", f.get("services"))
        m.field("🕒 Started", dt_label(f.get("started")))
        m.section("Impact", item.text or "The official status notice is still being updated.")
        m.section("Recommended action", f.get("action") or NO_ACTION)
        m.link("Official source", item.url)
        return m.finish("Incident")
    if kind == "resolved":
        m = Message(f"✅ SERVICE RESTORED | {service}", title)
        m.field("🟢 Status", "Resolved")
        m.field("🕒 Started", dt_label(f.get("started")))
        m.field("🕒 Resolved", dt_label(f.get("resolved")))
        m.field("⏱️ Duration", duration(f.get("started"), f.get("resolved")), optional=True)
        m.section("Resolution", item.text or "The official status notice marks this incident resolved.")
        m.link("Official source", item.url)
        return m.finish("Resolved")
    if kind == "maintenance":
        m = Message("⚠️ SCHEDULED MAINTENANCE", title)
        m.field("🔵 Status", f.get("status", "").replace("_", " ").title(), optional=True)
        m.field("🖥️ Affected services", f.get("services"))
        m.field("📅 Date", span(*(date_value(f.get(k)).astimezone(TZ).date().isoformat()
                                 if isinstance(date_value(f.get(k)), datetime) else f.get(k)
                                 for k in ("start", "end"))))
        m.field("🕒 Start", dt_label(f.get("start")))
        m.field("🕒 End", dt_label(f.get("end")))
        m.field("⏱️ Expected duration", duration(f.get("start"), f.get("end")), optional=True)
        m.section("Expected impact", f.get("impact") or "The announcement does not specify the expected interruption.")
        m.section("Preparation", f.get("action") or NO_ACTION)
        m.link("Official announcement", item.url)
        return m.finish("Maintenance")
    if kind == "event":
        m = Message("🌍 WIKIMEDIA TECHNICAL EVENT", title)
        m.field("📌 Event status", f.get("event_status"), optional=True)
        m.field("🏢 Organizer", f.get("organizer"), optional=True)
        location = ", ".join(dict.fromkeys(x for x in (f.get("location"), f.get("country")) if x))
        m.field("📍 Location", location or (f.get("format") if f.get("online") else ""))
        m.field("📅 Event dates", span(f.get("start"), f.get("end")))
        opens = dt_label(f["registration_open"]) if f.get("registration_open") else f.get("registration_note")
        m.field("🗓️ Registration opens", opens, optional=True)
        m.field("⏳ Registration deadline", dt_label(f.get("registration_deadline")))
        m.field("💰 Participation fees", f.get("fees"))
        m.field("🎓 Scholarships", f.get("scholarship"))
        if not f.get("scholarship_closed"):
            m.field("⏳ Scholarship deadline", dt_label(f.get("scholarship_deadline")))
        m.field("🇲🇦 Moroccan eligibility", f.get("ma_eligibility") or "Unconfirmed")
        m.field("💻 Format", f.get("format"))
        m.field("🗣️ Language", f.get("language"))
        m.section("About the event", summary, 500)
        audience_text = f.get("requirements") or audience
        if not audience_text or audience_text in summary or summary in audience_text:
            audience_text = f.get("audience") if f.get("audience") != summary else ""
        m.section("Who should participate?", audience_text or UNKNOWN)
        relevance = why or (f.get("eligibility") if f.get("ma_eligibility") == "Confirmed" else "")
        if f.get("verified_remote_work"):
            m.section("Remote contribution", "The organizer invites remote contributors to work on public tasks and use the event channels. The in-person programme is separate.")
        if not relevance:
            programmes = (
                (r"mediawiki", "The programme covers MediaWiki development or how its tools work. That knowledge is applicable to maintaining Wikimedia sites and tools used by Moroccan contributors."),
                (r"wikidata|wikibase|sparql", "The programme covers Wikidata or Wikibase workflows that contributors can apply to Wikimedia projects in Morocco."),
                (r"toolforge|cloud vps", "The programme covers services that Moroccan bot and tool maintainers can use to run and maintain their projects."),
                (r"wikifunctions", "The programme covers reusable functions, which contributors can apply when building multilingual Wikimedia content."),
            )
            relevance = next((detail for pattern, detail in programmes
                              if re.search(pattern, item.text, re.I)), "")
        if not relevance and f.get("online"):
            relevance = "The organizer lists an online option for this technical programme."
        m.section("Why it matters to Moroccan contributors", relevance)
        m.link("Official event page", item.url)
        if f.get("event_status") not in {"Cancelled", "Postponed"}:
            if f.get("verified_remote_work"):
                m.link("Remote contribution workboard", f.get("remote_workboard"))
            if not f.get("registration_closed"):
                m.link("Registration", f.get("registration_url"))
            if not f.get("scholarship_closed"):
                m.link("Scholarship application", f.get("scholarship_url"))
        return m.finish("Event")
    if kind == "opportunity":
        m = Message("🎓 TECHNICAL OPPORTUNITY", title)
        m.field("🏢 Organizer", f.get("organizer"))
        m.field("📍 Location", f.get("location") or f.get("country"))
        m.field("⏳ Application deadline", dt_label(f.get("application_deadline")))
        m.field("💰 Funding", f.get("funding"))
        m.field("🇲🇦 Moroccan eligibility", f.get("ma_eligibility") or "Unconfirmed")
        m.field("💻 Participation format", f.get("format"))
        m.field("🗣️ Required language", f.get("language"))
        m.section("Requirements", f.get("requirements") or UNKNOWN)
        m.section("Benefits", f.get("benefits") or summary)
        m.link("Official application", f.get("application_url") or item.url)
        if f.get("application_url") and f["application_url"] != item.url:
            m.link("Programme details", item.url)
        return m.finish("Opportunity")
    if kind == "security":
        m = Message("🔐 SECURITY ALERT", title)
        m.field("⚠️ Severity", f.get("severity"))
        versions = ", ".join(dict.fromkeys(re.findall(r"\b\d+\.\d+(?:\.\d+)*\b", title)))
        m.field("🖥️ Affected software", f.get("affected") or clean(f"{item.project} {versions}"))
        m.field("📅 Published", dt_label(item.published))
        m.field("🗓️ Planned release window", f.get("release_window"), optional=True)
        risk = f.get("risk", "")
        remediation = f.get("action") or action
        if risk and SENSITIVE_SECURITY.search(risk):
            risk = ""
        if remediation and SENSITIVE_SECURITY.search(remediation):
            remediation = ""
        advance = bool(re.search(r"pre-release|(?:upcoming|advance) security", title, re.I))
        fallback = ("The maintainer has published advance notice of a security release."
                    if advance else "The publisher has announced a security fix. See the official notice for affected versions and impact.")
        default_action = ("Check the official release schedule and prepare to upgrade your supported branch."
                          if advance else "Review the official remediation and upgrade instructions for your release branch.")
        m.section("Risk", risk or fallback)
        m.section("Recommended action", remediation or default_action)
        m.link("Security announcement", item.url)
        if f.get("docs"):
            m.link("Supported versions", f["docs"])
        return m.finish("Security")
    if kind == "tool":
        m = Message("🧰 NEW WIKIMEDIA TOOL", title)
        m.section("Purpose", f.get("purpose") or summary)
        m.section("Useful for", audience or UNKNOWN)
        m.section("Supported projects and languages", f.get("supported") or UNKNOWN)
        m.section("How to use it", f.get("instructions") or action or "Open the tool and consult the linked documentation.")
        m.link("Access the tool", f.get("tool_url"))
        m.link("Documentation", f.get("docs") or item.url)
        return m.finish("Tools")
    if kind == "morocco":
        m = Message("🇲🇦 WIKIMEDIA MOROCCO | TECH NEWS", title)
        m.field("📌 Status", f.get("event_status"), optional=True)
        m.field("🏢 Organizer", f.get("organizer"))
        m.field("📍 Location", f.get("location"))
        m.field("📅 Date", span(f.get("start") or item.published, f.get("end")))
        m.field("👥 Target participants", audience)
        m.section("About the initiative", summary)
        m.section("How to participate", action or NO_ACTION)
        m.link("Official source", item.url)
        if f.get("event_status") not in {"Cancelled", "Postponed"}:
            m.link("Registration", f.get("registration_url"))
        return m.finish("Morocco")
    if kind == "reminder":
        m = Message("⏰ APPLICATION DEADLINE REMINDER", title)
        parsed = date_value(f.get("deadline"))
        label = dt_label(f.get("deadline"))
        if parsed and not isinstance(parsed, datetime):
            label += " (closing time not announced)"
        m.field("📅 " + f.get("deadline_label", "Deadline"), label)
        remaining = duration(now.isoformat(), f.get("deadline"))
        m.field("⌛ Time remaining", remaining or f'{f["days"]} calendar day(s)')
        m.field("🇲🇦 Eligibility", f.get("ma_eligibility") or "Unconfirmed")
        m.field("💰 Funding", f.get("funding"))
        m.link("Apply", item.url)
        return m.finish("Reminder")
    if kind == "digest":
        m = Message("📊 WIKITECHMA WEEKLY DIGEST", f["range"])
        used = length("\n".join(m.body)) + 30
        for label, rows in f["groups"].items():
            if not rows:
                continue
            lines = []
            used += length(label) + 4
            for row in rows:
                line = f"• {cap(row['title'], 100)} — {cap(row['summary'], 85)}\n{row['url']}"
                if used + length(line) + 2 >= 4096:
                    break
                used += length(line) + 2
                lines.append(line)
            if lines:
                m.section(label, "\n".join(lines), 1100)
        return m.finish("Digest")

    m = Message(f"🛠️ TECHNICAL UPDATE | {item.project or 'Wikimedia'}", title)
    m.field("📅 Effective date", dt_label(f.get("effective")), optional=not f.get("effective"))
    m.section("What changed?", summary, 1050)
    m.section("Who is affected?", audience or (f"Contributors using {item.project}." if item.project else UNKNOWN))
    if why:
        m.section("Why it matters", why)
    m.section("Action required", action or NO_ACTION)
    m.link("Documentation", f.get("docs") or item.url)
    if f.get("docs") and f["docs"] != item.url:
        m.link("Official announcement", item.url)
    return m.finish("TechnicalUpdate")
