
"""WikiTechMa News Bot 10.0."""
import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from filelock import Timeout as LockBusy

from classifiers.relevance import event_like, score, verified_event_access
from collectors.events import EVENT_TERMS
from collectors.http import Http, SourceError
from collectors.news import enrich_article
from config import Config, TZ
from formatters.messages import facts, render
from models import UTC, Candidate, canonical_url, instant, iso_datetime
from monitoring.collection import collect
from monitoring.incidents import incident_version, official_corroboration
from monitoring.schedule import (active_deadlines, digest_candidate, due_modes, overdue_collections,
                                 reminder_candidates, reminder_window)
from publishers.telegram import DeliveryError, Telegram, deliver, in_cooldown, ordered_pending, record_cooldown
from storage.state import (Store, atomic_json, duplicate, event_identity, event_version, legacy_duplicate,
                           mark_sent, publication_key, queue_candidate, read_state, recover)
from validators.evidence import trusted, verify_event
from validators.translation import Translator, detect_language


def utc_now():
    return datetime.now(UTC)


def decision_row(item, reason, decision=None, outcome="rejected"):
    result = {"source": item.source, "id": item.uid, "title": item.title, "url": item.url,
              "category": item.category, "outcome": outcome, "reasons": [reason] if reason else []}
    if decision:
        result.update(score=decision.score, breakdown=decision.breakdown, priority=decision.priority)
        result["reasons"] += decision.reasons
    if item.fields.get("translation_key"):
        result["translation_key"] = item.fields["translation_key"]
    if item.fields.get("verification_warnings"):
        result["verification_warnings"] = item.fields["verification_warnings"]
    return result


def candidate_order(item):
    return (item.category not in {"incident", "resolved", "maintenance", "security"},
            not item.fields.get("tracking_refresh"), item.source not in {"hackathon", "wikitechma"},
            item.source not in {"calendar-ical", "event-center"}, item.source == "event-namespace")


def cancel_pending(data, matcher, reason):
    for row in data["queue"].values():
        if row["state"] == "pending" and matcher(row):
            row.update(state="superseded", failure=reason)


def record_incident(data, item, now):
    current = data["incidents"].get(item.base_id, {})
    version = incident_version(item)
    previous_date = iso_datetime(current.get("published")) or datetime.min.replace(tzinfo=UTC)
    observed_date = iso_datetime(item.published) or now
    if observed_date < previous_date:
        return False
    revision = current.get("revision", 0)
    changed = current.get("version") != version
    item.fields["lifecycle_revision"] = revision + int(changed)
    existing = data["incidents"].get(item.base_id, {}).get("status")
    if existing == "resolved" and item.fields.get("status") != "resolved" and observed_date == previous_date:
        return False
    if changed:
        cancel_pending(data, lambda row: (f"{row['item']['source']}:{row['item']['uid']}" == item.base_id
                                          and row["category"] in {"incident", "resolved", "maintenance"}),
                       "newer_official_incident_update")
    data["incidents"][item.base_id] = {"title": item.title, "url": item.url,
                                      "status": item.fields.get("status"), "version": version,
                                      "severity": item.fields.get("severity"), "published": item.published,
                                      "revision": item.fields["lifecycle_revision"],
                                      "checked": now.isoformat()}
    return changed


def record_event(data, item, key, now, approved):
    previous = data["events"].get(key, {})
    version = event_version(item)
    revision = previous.get("revision", 0) + int(previous.get("version") != version)
    item.fields["event_revision"] = revision
    if previous.get("version") != version:
        cancel_pending(data, lambda row: row["item"]["fields"].get("event_key") == key,
                       "event_or_deadline_changed")
    data["events"][key] = {"item": item.serialize(), "version": version, "revision": revision,
                           "checked": now.isoformat(), "eligible_for_reminders": approved,
                           "announced": previous.get("announced", False),
                           "aliases": list(dict.fromkeys(previous.get("aliases", []) + [canonical_url(item.url)]))}
    return previous.get("version") != version


def verify_candidates(candidates, http, data, config, now):
    translator = Translator(config)
    decisions, handled_events, article_reads, event_reads = [], set(), 0, 0
    for item in sorted(candidates, key=candidate_order):
        if item.fields.get("corroboration_required"):
            official_corroboration(http, item)
        is_event = event_like(item)
        event_key = ""
        known = False
        if is_event:
            event_key = event_identity(item, data["events"])
            previous = data["events"].get(event_key, {})
            known = bool(previous.get("announced"))
            target = canonical_url(item.url)
            if target in handled_events or not trusted(item.url):
                decisions.append(decision_row(item, "same_official_event_page", outcome="duplicate"))
                continue
            if item.source in {"calendar-ical", "event-center", "event-namespace", "technical-events", "hackathon", "wikitechma"} and not EVENT_TERMS.search(f"{item.title} {item.text}") and not previous:
                decisions.append(decision_row(item, "technical_event_discovery_evidence_missing"))
                continue
            if event_reads >= 19:
                decisions.append(decision_row(item, "event_verification_budget", outcome="held"))
                # Rediscoverable sources and known events will be revisited.
                continue
            event_reads += 1
            # Previously verified fields are evidence only until the official page is rechecked.
            if item.fields.get("tracking_refresh"):
                for key in ("registration_deadline", "application_deadline", "scholarship_deadline",
                            "event_status", "ma_eligibility", "verified", "verification_warnings"):
                    item.fields.pop(key, None)
            try:
                verify_event(http, item)
            except SourceError as exc:
                decisions.append(decision_row(item, f"event_page_{exc.code}", outcome="held"))
                if previous:
                    previous["eligible_for_reminders"] = False
                continue
            handled_events.add(target)
            event_key = event_identity(item, data["events"])
            known = data["events"].get(event_key, {}).get("announced", known)
            item.fields["event_key"] = event_key
            previous = data["events"].get(event_key, {})
            if previous and item.fields.get("event_status") not in {"Cancelled", "Postponed"}:
                before = previous["item"]["fields"]
                if item.fields.get("start") and before.get("start") and item.fields["start"] != before["start"]:
                    item.fields["event_status"] = "Rescheduled"
                elif before.get("event_status") == "Rescheduled" and not item.fields.get("event_status"):
                    item.fields["event_status"] = "Rescheduled"

        preliminary = score(item, now, known)
        if (not is_event and item.source in {"diff", "foundation", "mediawiki-announce", "morocco", "cloud-announce", "wikidata"}
                and (preliminary.accepted or item.category in {"tool", "security"}) and article_reads < 11):
            article_reads += 1
            try:
                enrich_article(http, item)
            except SourceError as exc:
                item.fields["verification_warnings"] = [f"official_article: {exc.code}"]
        language = detect_language(item)
        translated = language == "en" or translator.translate(item)
        verdict = score(item, now, known)
        if not translated and (verdict.accepted or is_event or
                                (language and language != "en" and item.source in
                                 {"morocco", "diff", "wikifunctions", "abstract-wikipedia"})):
            decisions.append(decision_row(item, "english_translation_unavailable", verdict, "held"))
            continue
        if not verdict.accepted and not (is_event and known and item.fields.get("event_status") in {"Cancelled", "Postponed"}):
            decisions.append(decision_row(item, "", verdict))
            if is_event and event_key in data["events"]:
                row = data["events"][event_key]
                row["eligible_for_reminders"] = False
                if "application_outside_open_window" in verdict.reasons or "event_outside_monitored_window" in verdict.reasons:
                    cancel_pending(data, lambda pending: pending["item"]["fields"].get("event_key") == event_key,
                                   "event_no_longer_actionable")
            continue
        item.score = verdict.score
        item.fields["summary"] = facts(item)[0] or item.title
        lifecycle = item.category in {"incident", "resolved", "maintenance"}
        legacy = legacy_duplicate(item, data)
        if lifecycle and not record_incident(data, item, now):
            decisions.append(decision_row(item, "unchanged_or_older_official_incident", verdict, "duplicate"))
            continue
        if is_event:
            previous = data["events"].get(event_key, {})
            changed = record_event(data, item, event_key, now, verdict.accepted and not item.fields.get("verification_warnings"))
            if legacy and not previous:
                data["events"][event_key]["announced"] = True
            if previous and not changed:
                decisions.append(decision_row(item, "no_material_event_change", verdict, "duplicate"))
                continue
            if previous and changed:
                legacy = False
        key = publication_key(item)
        if legacy or duplicate(item, key, data, now):
            decisions.append(decision_row(item, "legacy_history_or_existing_publication", verdict, "duplicate"))
            continue
        queue_candidate(data, item, render(item, now), now, verdict.bypass)
        decisions.append(decision_row(item, "", verdict, "accepted"))
    return decisions


def tracked_events(data, now):
    items = []
    def refresh_priority(event):
        fields = event["item"]["fields"]
        deadlines = [instant(fields.get(key), TZ, end=True) for key in
                     ("application_deadline", "registration_deadline", "scholarship_deadline")]
        imminent = any(value and now < value <= now + timedelta(days=8) for value in deadlines)
        return not imminent, event.get("checked", "")

    for event in sorted(data["events"].values(), key=refresh_priority):
        item = Candidate(**event["item"])
        fields = item.fields
        date = instant(fields.get("end") or fields.get("start") or fields.get("application_deadline"), TZ, end=True)
        if date and date < now - timedelta(days=2):
            continue
        cleaned_fields = {k: v for k, v in fields.items() if k in {
            "event_discovery", "morocco", "calendar_confirmed", "original_title", "original_language",
        }}
        item.title = cleaned_fields.get("original_title", item.title)
        item.language = cleaned_fields.get("original_language", item.language)
        item.fields = {**cleaned_fields, "tracking_refresh": True}
        items.append(item)
    return items


def expire_queue(data, now):
    for row in data["queue"].values():
        if row["state"] != "pending":
            continue
        item = Candidate(**row["item"])
        fields = item.fields
        age = now - (iso_datetime(row["queued_at"]) or now)
        if item.category == "reminder":
            event = data["events"].get(fields.get("event_key"), {})
            current = event.get("item", {}).get("fields", {})
            when = instant(fields.get("deadline"), TZ, end=True)
            kind = fields.get("kind")
            eligibility = current.get("scholarship_eligibility" if kind == "scholarship_deadline"
                                      else "ma_eligibility")
            stale = (not when or when <= now or age > timedelta(days=1)
                     or current.get(kind) != fields.get("deadline")
                     or eligibility != "Confirmed"
                     or not event.get("eligible_for_reminders"))
        elif event_like(item):
            ending = fields.get("end") or fields.get("start") or fields.get("application_deadline")
            deadline = instant(ending, TZ, end=True)
            correction = fields.get("event_status") in {"Cancelled", "Postponed"}
            stale = not correction and (not verified_event_access(item) or bool(deadline and deadline < now))
        elif item.category == "maintenance":
            deadline = instant(fields.get("end"), TZ)
            stale = bool(deadline and deadline < now and fields.get("status") != "completed")
        elif item.category in {"incident", "resolved"}:
            stale = age > timedelta(days=2) and item.category == "resolved"
        else:
            stale = age > timedelta(days=2)
        if stale:
            row.update(state="expired", failure="publication_window_ended")


def seed_daily_history(data, now):
    if data.get("legacy_daily_migrated"):
        return
    day = now.astimezone(TZ).date().isoformat()
    counts = data["counts"].setdefault(day, {})
    sources = {"Wikimedia Diff": "diff", "Wikimedia Foundation": "foundation",
               "Wikitech / Toolforge Changelog": "toolforge", "Meta-Wiki / Wikimedia Morocco": "morocco"}
    for old in data["history"]:
        when = iso_datetime(old.get("sent_at"))
        if not when or when.astimezone(TZ).date().isoformat() != day:
            continue
        if old.get("kind") in {"status", "maintenance"} or old.get("key"):
            continue
        counts["ordinary"] = counts.get("ordinary", 0) + 1
        source = sources.get(old.get("source"))
        if source:
            counts["source:" + source] = counts.get("source:" + source, 0) + 1
    data["legacy_daily_migrated"] = True


def admin_alert(data, report, sender, store, now):
    if not sender.admin or in_cooldown(data, utc_now()):
        return
    degraded = sorted(name for name, source in data["source_health"].items() if source["status"] == "degraded")
    network = sorted(name for name, observation in data["observations"].items()
                     if observation.get("consecutive_failures", 0) >= 2)
    queue = report["queue"]
    phab = data["source_health"].get("phabricator", {}).get("public_incidents", {})
    phab_states = {task: row["status"] for task, row in phab.items()}
    state = {"degraded": degraded, "network": network, "phabricator": phab_states,
             "uncertain": queue.get("uncertain", 0),
             "delivery": sorted({row["code"] for row in report["delivery_errors"]})}
    if not any(state.values()):
        if data["admin"].get("signature"):
            data["admin"].clear()
            store.save(data)
        return
    previous = iso_datetime(data["admin"].get("last_attempt"))
    if state == data["admin"].get("signature") and previous and now - previous < timedelta(hours=12):
        return
    data["admin"].update(signature=state, last_attempt=now.isoformat())
    store.save(data)
    text = "WikiTechMa V10 administration"
    if degraded:
        text += "\nDegraded collection: " + ", ".join(degraded)
    if network:
        text += "\nRepeated single-runner connectivity errors: " + ", ".join(network)
    if phab_states:
        text += "\nPublic production incident records:"
        for task, status in phab_states.items():
            row = phab[task]
            text += f"\n{task} {row['severity']} {status.replace('_', ' ')}: {row['url']}"
    if state["uncertain"]:
        text += f'\nUncertain Telegram deliveries: {state["uncertain"]}'
    if state["delivery"]:
        text += "\nDelivery errors: " + ", ".join(state["delivery"])
    try:
        sender.notify_admin(text)
    except DeliveryError as exc:
        report["administrator_alert_error"] = exc.code
        if exc.code == "telegram_rate_limited":
            record_cooldown(data, exc, utc_now())
            store.save(data)


def run(config, mode="auto", clock=utc_now, http_factory=Http):
    store = Store(config)
    with store.lock():
        data = read_state(config.state_path, require_existing=not config.dry_run)
        now = clock()
        recovered = recover(data)
        seed_daily_history(data, now)
        modes, sunday = due_modes(config, data, now, mode == "all")
        if mode not in {"all", "auto"}:
            modes = [mode]
        overdue = overdue_collections(config, data["runs"], modes, now)
        http = http_factory(config.user_agent, data["http_cache"])
        try:
            sources, candidates = collect(modes, http, now, data)
            if "events" in modes or "reminders" in modes:
                tracked = tracked_events(data, now)
                candidates = tracked[:14] + candidates
            decisions = verify_candidates(candidates, http, data, config, now)
            http.prune()
        finally:
            http.close()

        for name in {"incidents", "news", "events"} & set(modes):
            data["runs"][name] = now.isoformat()
        if "reminders" in modes:
            through, last_reminder = reminder_window(config, data["runs"], now)
            if mode != "auto":
                through, last_reminder = now.astimezone(TZ).date(), None
            data["runs"]["reminders"] = str(through)
            for item in reminder_candidates(data["events"], now, through=through, after=last_reminder):
                key = publication_key(item)
                if key not in data["sent"] and key not in data["queue"]:
                    queue_candidate(data, item, render(item, now), now)
        if "digest" in modes:
            item = digest_candidate(data, now, sunday)
            if item and publication_key(item) not in data["sent"] and publication_key(item) not in data["queue"]:
                queue_candidate(data, item, render(item, now), now)
            data["runs"]["digest"] = str(sunday)

        expire_queue(data, now)
        data["decisions"].extend({"at": now.isoformat(), **entry} for entry in decisions)
        data["decisions"] = data["decisions"][-2500:]
        store.save(data)
        published, errors = [], []
        sender = None
        if not config.dry_run:
            sender = Telegram(config)
            published, errors = deliver(data, config, store.save, sender, clock)
        totals = Counter(entry["outcome"] for entry in decisions)
        queue = Counter(row["state"] for row in data["queue"].values())
        degraded = sorted(name for name, row in sources.items() if row["status"] == "degraded")
        report = {
            "version": "10.0", "at": now.isoformat(), "dry_run": config.dry_run, "modes": modes, "overdue_modes": overdue,
            "status": "degraded_collection" if degraded else "delivery_attention" if errors or queue["uncertain"]
                      else "published" if published else "collected_with_pending" if queue["pending"]
                      else "successful_no_news",
            "degraded_sources": degraded, "sources": data["source_health"],
            "http": {"requests": http.requests, "cache_hits": http.hits, "errors": http.errors},
            "single_runner_observations": data["observations"],
            "candidates": {"discovered": len(candidates), **totals},
            "rejection_reasons": Counter(reason for row in decisions if row["outcome"] != "accepted"
                                         for reason in row["reasons"]),
            "decisions": decisions, "published": published, "queue": dict(queue), "recovered": recovered,
            "delivery_errors": errors,
            "upcoming_deadlines": list(active_deadlines(data["events"], now)),
            "active_incidents": [row for row in data["incidents"].values() if row["status"] not in {"resolved", "completed"}],
            "daily_counts": data["counts"].get(now.astimezone(TZ).date().isoformat(), {}),
        }
        if config.dry_run:
            report["preview"] = [{"key": key, "text": row["message"]} for key, row in ordered_pending(data)]
        if sender:
            admin_alert(data, report, sender, store, now)
        if config.report_path:
            if config.report_path.resolve() == config.state_path.resolve():
                raise ValueError("Report path conflicts with production state")
            if config.git_checkpoint and config.report_path.resolve().parent != config.state_path.resolve().parent:
                raise ValueError("Production report must stay in the private runtime repository")
            atomic_json(config.report_path, report)
            if config.git_checkpoint:
                store.git_save(config.report_path)
        return report


def reconcile(config, key, outcome, telegram_id):
    if config.dry_run:
        raise ValueError("Reconciliation requires DRY_RUN=false")
    store = Store(config)
    with store.lock():
        data = read_state(config.state_path, require_existing=True)
        row = data["queue"].get(key)
        if not row or row["state"] not in {"uncertain", "sending"}:
            raise ValueError("Queue entry is not awaiting delivery reconciliation")
        now = utc_now()
        if outcome == "sent":
            if not telegram_id or telegram_id <= 0:
                raise ValueError("Confirmed delivery requires the Telegram message ID")
            mark_sent(data, key, telegram_id, now)
        else:
            when = row.pop("reserved_day", None)
            if when:
                counts = data["counts"][when]
                counts["ordinary"] -= 1
                counts["source:" + row["source"]] -= 1
            row.update(state="pending", failure="operator_confirmed_not_delivered", retry_at="")
        store.save(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("auto", "all", "incidents", "news", "events", "reminders", "digest"), default="auto")
    parser.add_argument("--dry-run", action="store_true", help="Read sources and preview results in memory")
    parser.add_argument("--quiet", action="store_true", help="Emit totals and source names only")
    parser.add_argument("--reconcile")
    parser.add_argument("--outcome", choices=("sent", "retry"))
    parser.add_argument("--message-id", type=int)
    args = parser.parse_args()
    try:
        config = Config.environment(args.dry_run)
        if config.report_path and config.report_path.resolve() == config.state_path.resolve():
            raise ValueError("Report path conflicts with production state")
        if args.reconcile:
            if not args.outcome:
                parser.error("--reconcile requires --outcome")
            reconcile(config, args.reconcile, args.outcome, args.message_id)
            return 0
        report = run(config, args.mode)
    except LockBusy:
        print("WikiTechMa V10 skipped an overlapping run.", file=sys.stderr)
        return 0
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"WikiTechMa V10 stopped ({type(exc).__name__}). Check configuration and durable state.", file=sys.stderr)
        return 1
    allowed = ["version", "at", "status", "dry_run", "modes", "overdue_modes", "candidates", "degraded_sources", "queue"]
    result = {k: report[k] for k in allowed} if args.quiet else report
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
