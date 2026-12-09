
import re
from dataclasses import dataclass
from datetime import timedelta

from config import TZ
from models import clean, instant, iso_datetime
from validators.evidence import trusted

TECH = re.compile(r"wikidata|wikifunctions|mediawiki|toolforge|cloud vps|wdqs|phabricator|"
                  r"openrefine|quickstatements|query service|visualeditor|parsoid|wikibase|"
                  r"\b(?:apis?|gadget|lua|script|software|database|developer|bots?|hackathon|"
                  r"technical|engineering|authentication|structured data|migration|deprecat\w*)\b|"
                  r"technique|logiciel|développ|requêtes|برنامج|تقني|برمج|هاكاثون|بوت|استعلام", re.I)
EFFECT = re.compile(r"migrat|deprecat|shutdown|removed|unavailab|disrupt|changed|supports?|"
                    r"release|upgrade|can now|no longer|starting|fixed|switched|launch|"
                    r"training|learn|build|hands.on|workshop|session|security|grant|fund|"
                    r"corrig|annonc|nouveau|atelier|formation|تحديث|إطلاق|ترقية|تدريب|ورشة", re.I)
AUDIENCE = re.compile(r"\b(?:editors?|contributors?|developers?|bot operators?|maintainers?|administrators?|"
                      r"users?|participants?|organizers?)\b|contributeurs?|développeurs?|مساهم|محرر|مطوّر", re.I)
MOROCCO = re.compile(r"wikitechma|wikimedia morocco|wikimedia ma\b|darija|tamazight|"
                     r"wikimédia maroc|wikimedia maroc|الدارجة|الأمازيغية|ويكيميديا المغرب|"
                     r"ᵜⴰⵎⴰⵣⵉⵖⵜ", re.I)
PRACTICAL = re.compile(r"\b(?:save|easier|new workflow|edit|editing|bot|service|query|upload|"
                       r"download|install|access|register|apply|workshop|learn|testing|publish)\b|"
                       r"utilis|modifier|inscrip|تسجيل|مشاركة|رفع|تعديل", re.I)
ROUTINE = re.compile(r"\b(?:dependency bump|typo fix|cosmetic edit|readme only|test-only|"
                     r"linting|routine commits?|status update on a ticket)\b", re.I)
INFO_ONLY = re.compile(r"fundrais|donat\w* to|publishing pause|community meetup|photo contest|"
                       r"celebrat\w+ .{0,35}birthday|chapter for .{0,30}schools|highlights from|"
                       r"weekly summary #|tech news 20\d{2}.*issue|opening ceremony|meet the team", re.I)
PUBLIC_CHANGE = re.compile(r"rest api|action api|toolforge|cloud vps|wdqs|query service|mediawiki|"
                           r"quickstatements|wikidata|wikifunctions|openrefine|visualeditor|gadget|parsoid|"
                           r"wikibase|authentication|uploadwizard|structured data on commons", re.I)
TECHNICAL_PROGRAMME = re.compile(
    r"hackathon|programming|software development|developer (?:training|workshop|conference)|"
    r"query language|sparql|wikibase|toolforge|openrefine|quickstatements|mediawiki|wikifunctions|"
    r"rest api|action api|structured data (?:tool|workflow|import|upload)|script(?:ing| development)|"
    r"atelier(?:s)? technique|formation(?:s)? technique|programme technique|programmation|développement logiciel|هاكاثون|برمج|استعلام|أدوات تقنية", re.I)
DAYS = {"tech-news": 8, "api-changelog": 7, "cloud-announce": 7}
EVENT_CATEGORIES = {"event", "opportunity"}


def event_like(item):
    return item.category in EVENT_CATEGORIES or bool(item.fields.get("event_discovery"))


def verified_event_access(item):
    fields = item.fields
    attendance = fields.get("ma_eligibility")
    if attendance == "Excluded":
        return 0
    if attendance == "Confirmed":
        return 20
    if item.category == "opportunity" or fields.get("remote_eligibility") == "Excluded":
        return 0
    if fields.get("verified_remote_work") is True or (
            fields.get("online") and fields.get("remote_eligibility") == "Confirmed"):
        return 16
    return 0


@dataclass(frozen=True)
class Decision:
    breakdown: dict
    reasons: list[str]
    accepted: bool
    bypass: bool = False

    @property
    def score(self):
        return sum(self.breakdown.values())

    @property
    def priority(self):
        return "critical" if self.bypass else "high" if self.score >= 80 else "normal" if self.accepted else "rejected"


def score(item, now, known_event=False):
    text = clean(f"{item.title} {item.text}")
    fields = item.fields
    technical = bool(TECH.search(f"{item.project} {text}") or item.source == "tech-news")
    effect = bool(EFFECT.search(text) or fields.get("impact") or fields.get("purpose") or fields.get("entries"))
    audience = bool(fields.get("audience") or AUDIENCE.search(text))
    practical = bool(PRACTICAL.search(text) or fields.get("action"))
    moroccan = bool(fields.get("morocco") or MOROCCO.search(text))
    event = event_like(item)
    status = fields.get("event_status", "")
    lifecycle = item.category in {"incident", "resolved", "maintenance"}
    priority = {}
    reasons = []
    blockers = []

    if not item.official or not trusted(item.url):
        blockers.append("unverified_source")
    if fields.get("discussion") and not fields.get("corroborated"):
        blockers.append("discussion_without_official_confirmation")
    if ROUTINE.search(item.title):
        blockers.append("routine_or_cosmetic_change")
    if item.source in {"diff", "foundation", "wikidata", "morocco", "abstract-wikipedia"} and not event:
        if INFO_ONLY.search(item.title):
            blockers.append("generic_announcement_or_existing_newsletter")
        if item.source in {"diff", "foundation"} and not (
            PUBLIC_CHANGE.search(item.title) or
            (item.category == "tool" and fields.get("tool_url")) or
            (fields.get("impact") and PUBLIC_CHANGE.search(text))
        ):
            blockers.append("official_announcement_lacks_specific_technical_change")
    if fields.get("corroboration_required"):
        blockers.append("incident_requires_official_corroboration")

    if lifecycle:
        bypass = bool(fields.get("confirmed") and fields.get("status") and not blockers)
        if not bypass:
            blockers.append("unconfirmed_incident")
        if item.category == "maintenance" and not fields.get("start"):
            blockers.append("maintenance_start_missing")
        return Decision({"technical_importance": 25, "practical_usefulness": 26,
                         "accessibility": 20, "freshness": 15, "reliability": 10},
                        blockers or ["official_service_status"], not blockers, bypass and not blockers)

    priority["technical_importance"] = (25 if technical and effect else 15 if technical else 0)
    priority["practical_usefulness"] = min(30, 8 * audience + 12 * practical + 6 * effect + 4 * moroccan)
    if audience:
        reasons.append("affected_audience_identified")
    if effect:
        reasons.append("concrete_change_or_activity")
    if moroccan:
        reasons.append("documented_moroccan_project_or_audience")
    if practical:
        reasons.append("practical_workflow_or_next_step")
    if not technical:
        blockers.append("technical_evidence_missing")
    if not effect or not (practical or audience):
        blockers.append("user_facing_value_missing")

    if event:
        eligibility = fields.get("ma_eligibility", "Unconfirmed")
        online = fields.get("online", False)
        access = verified_event_access(item)
        priority["accessibility"] = access
        correction = known_event and status in {"Cancelled", "Postponed"}
        if not (access or correction):
            blockers.append("no_verified_moroccan_participation_path")
        if access == 16:
            reasons.append("verified_public_remote_contribution")
        reasons.append(f"moroccan_eligibility_{eligibility.casefold()}")
        if eligibility == "Excluded" and not (known_event and status in {"Cancelled", "Postponed"}):
            blockers.append("moroccan_participation_excluded")
        if not fields.get("verified"):
            blockers.append("official_event_page_not_verified")
        if not TECHNICAL_PROGRAMME.search(text) and not (known_event and status in {"Cancelled", "Postponed"}):
            blockers.append("technical_programme_not_demonstrated")
        if not known_event and status in {"Cancelled", "Postponed"}:
            blockers.append("no_previously_published_event_to_correct")
        application = instant(fields.get("application_deadline"), TZ, end=True)
        registration = instant(fields.get("registration_deadline"), TZ, end=True)
        start = instant(fields.get("start"), TZ)
        end = instant(fields.get("end") or fields.get("start"), TZ, end=True)
        horizon = now + timedelta(days=366)
        if item.category == "opportunity":
            if not application or not fields.get("application_url"):
                blockers.append("verified_application_deadline_or_link_missing")
            elif application < now or application > horizon or fields.get("application_closed"):
                blockers.append("application_outside_open_window")
        elif not (known_event and status in {"Cancelled", "Postponed"}):
            if not start or start > horizon or not end or end < now or end < start:
                blockers.append("event_outside_monitored_window")
            if (fields.get("registration_closed") or (registration and registration < now)) and not online and not known_event:
                blockers.append("registration_closed")
        priority["freshness"] = 15 if not any(r.endswith("_window") for r in blockers) else 0
        priority["reliability"] = 10 if fields.get("verified") and not fields.get("verification_warnings") else 6
    else:
        priority["accessibility"] = 20 if technical and (item.project or audience) else 9
        when = iso_datetime(item.published)
        if not when or when < now - timedelta(days=DAYS.get(item.source, 7)) or when > now + timedelta(hours=24):
            blockers.append("announcement_date_missing_or_stale")
        priority["freshness"] = 15 if not any(r.endswith("_stale") for r in blockers) else 0
        priority["reliability"] = 10 if item.official and len(item.text) >= 70 else 5
    if item.category == "tool" and (not fields.get("tool_url") or not (fields.get("purpose") or effect)):
        blockers.append("official_tool_access_or_purpose_missing")

    confirmed_security = (item.category == "security" and item.source in
                          {"mediawiki-announce", "cloud-announce", "foundation"} and technical
                          and priority["freshness"] > 0 and len(item.text) >= 45 and item.official)
    bypass = confirmed_security and not any(reason in blockers for reason in
                                            ("unverified_source", "routine_or_cosmetic_change"))
    points = sum(priority.values())
    accepted = bypass or (not blockers and points >= 60 and bool(effect and (audience or practical)))
    if not accepted and not blockers:
        blockers.append("score_below_publication_threshold")
    return Decision(priority, reasons + blockers, accepted, bypass)
