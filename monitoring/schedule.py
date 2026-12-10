
from datetime import datetime, time, timedelta

from config import TZ
from models import Candidate, date_value, instant, iso_datetime

INTERVALS = {"incidents": "incident_minutes", "news": "news_minutes", "events": "event_minutes"}


def reminder_window(config, runs, now):
    local = now.astimezone(TZ)
    through = local.date() - timedelta(days=local.hour < config.reminder_hour)
    previous = date_value(runs.get("reminders"))
    if isinstance(previous, datetime):
        previous = previous.astimezone(TZ).date()
    return through, previous


def due_modes(config, data, now, force):
    runs = data["runs"]
    local = now.astimezone(TZ)
    due = []
    for mode, attr in INTERVALS.items():
        last = iso_datetime(runs.get(mode))
        minutes = getattr(config, attr)
        if force or not last:
            due.append(mode)
            continue
        elapsed = now - last
        # Two triggers may land in the same slot. Allow runner jitter across slots
        # while spacing the default incident checks at least eight minutes apart.
        if mode == "incidents" and minutes == 10:
            new_slot = int(now.timestamp()) // 600 > int(last.timestamp()) // 600
            if new_slot and elapsed >= timedelta(minutes=8):
                due.append(mode)
        elif elapsed >= timedelta(minutes=minutes, seconds=-20):
            due.append(mode)
    through, last_reminder = reminder_window(config, runs, now)
    if force or (through > last_reminder if last_reminder else through == local.date()):
        due.append("reminders")
    sunday = local.date() - timedelta(days=(local.weekday() + 1) % 7)
    digest_at = datetime.combine(sunday, time(config.digest_hour), TZ)
    if (force or timedelta() <= local - digest_at <= timedelta(days=2)) and runs.get("digest") != str(sunday):
        due.append("digest")
    return due, sunday


def has_scheduled_work(config, data, now):
    modes, _ = due_modes(config, data, now, False)
    return bool(modes) or any(row["state"] in {"pending", "sending"} for row in data["queue"].values())


def overdue_collections(config, runs, modes, now):
    overdue = []
    for mode in modes:
        if mode in INTERVALS:
            last = iso_datetime(runs.get(mode))
            if last and now - last >= timedelta(minutes=2 * getattr(config, INTERVALS[mode])):
                overdue.append(mode)
    return overdue


DEADLINES = (
    ("application_deadline", "application_url", "Application deadline"),
    ("registration_deadline", "registration_url", "Registration deadline"),
    ("scholarship_deadline", "scholarship_url", "Scholarship deadline"),
)


def active_deadlines(events, now):
    for identity, row in events.items():
        if not row.get("eligible_for_reminders", False):
            continue
        item = row["item"]
        fields = item["fields"]
        if fields.get("event_status") in {"Cancelled", "Postponed"}:
            continue
        for deadline_key, url_key, label in DEADLINES:
            if fields.get(deadline_key.replace("_deadline", "_closed")):
                continue
            raw, url = fields.get(deadline_key), fields.get(url_key)
            when = instant(raw, TZ, end=True)
            if not when or not url or when <= now:
                continue
            eligibility = (fields.get("scholarship_eligibility") if deadline_key == "scholarship_deadline"
                           else fields.get("ma_eligibility"))
            if eligibility != "Confirmed":
                continue
            yield {"event_key": identity, "title": item["title"], "deadline": raw, "kind": deadline_key,
                   "deadline_label": label, "url": url, "ma_eligibility": eligibility,
                   "funding": fields.get("funding") or fields.get("scholarship")}


def reminder_candidates(events, now, *, through=None, after=None):
    today = now.astimezone(TZ).date()
    through = through or today
    first = max(after + timedelta(days=1), through - timedelta(days=1)) if after else through
    result = []
    for row in active_deadlines(events, now):
        parsed = instant(row["deadline"], TZ)
        deadline_day = parsed.astimezone(TZ).date()
        days = (deadline_day - today).days
        if days == 0 and not isinstance(date_value(row["deadline"]), datetime):
            continue
        notice = next((lead for lead in (1, 7)
                       if first <= deadline_day - timedelta(days=lead) <= through), None)
        if notice is None:
            continue
        event = events[row["event_key"]]
        checked = iso_datetime(event.get("checked"))
        if not checked or now - checked > timedelta(hours=18):
            continue
        key = f'{row["event_key"]}|{row["kind"]}|{row["deadline"]}|{notice}'
        result.append(Candidate("reminder", key, row["title"], row["url"], "reminder",
                                score=89, language="en", fields={**row, "days": days}))
    return result


DIGEST_GROUP = {
    "incident": "🚨 Major technical incidents",
    "resolved": "🚨 Major technical incidents",
    "maintenance": "🚨 Major technical incidents",
    "security": "🛠️ Important technical changes",
    "update": "🛠️ Important technical changes",
    "tool": "🛠️ Important technical changes",
    "event": "🌍 Upcoming technical events",
    "opportunity": "🎓 Open opportunities and scholarships",
    "morocco": "🇲🇦 Moroccan technical activities",
}
LEGACY_GROUPS = {"tech_news": "update", "tech_article": "update", "mediawiki_release": "update",
                 "api_changelog": "update", "toolforge": "update", "status": "incident"}


def digest_candidate(data, now, sunday):
    start = sunday - timedelta(days=6)
    week = sunday.isocalendar()
    if data.get("last_weekly_summary") == f"{week.year}-W{week.week:02d}":
        return None
    groups = {heading: [] for heading in dict.fromkeys(DIGEST_GROUP.values())}
    candidates = []
    for h in data["history"]:
        date = iso_datetime(h.get("sent_at"))
        kind = h.get("category") or LEGACY_GROUPS.get(h.get("kind"), h.get("kind"))
        score = h.get("score", h.get("priority", 0) * 13)
        if (not date or not start <= date.astimezone(TZ).date() <= sunday
                or kind not in DIGEST_GROUP or kind in {"event", "opportunity"}
                or score < 75):
            continue
        candidates.append((kind, score, h))
    for event in data["events"].values():
        item = event["item"]
        fields = item["fields"]
        kind = item["category"]
        if kind not in {"event", "opportunity", "morocco"} or fields.get("event_status") in {"Cancelled", "Postponed"}:
            continue
        when = instant(fields.get("application_deadline") if kind == "opportunity" else fields.get("start"), TZ, end=True)
        if event.get("eligible_for_reminders") and when and now <= when <= now + timedelta(days=45):
            candidates.append((kind, item["score"], {**item, "summary": fields.get("summary", "")}))
    for kind, _, h in sorted(candidates, key=lambda triple: triple[1], reverse=True):
        group = groups[DIGEST_GROUP[kind]]
        url = h.get("url", "")
        if not url or len(url) > 300 or any(row["url"] == url for row in group) or len(group) >= 2:
            continue
        group.append({"title": h["title"], "url": url, "summary": h.get("summary") or "Official details"})
    if not any(groups.values()):
        return None
    return Candidate("digest", str(sunday), "Weekly digest", "", "digest", language="en", score=85,
                     fields={"range": f"{start:%d %b %Y} – {sunday:%d %b %Y}", "groups": groups})
