
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from bot import record_event, record_incident, run, verify_candidates
from classifiers.relevance import score
from collectors.events import parse_calendar
from collectors.http import Http, SourceError, mw_api, retry_after
from collectors.news import feed_entries
from config import Config, TZ
from formatters.messages import render
from models import Candidate, canonical_url, digest
from monitoring.incidents import status_candidates
from monitoring.schedule import due_modes, reminder_candidates
from publishers.telegram import DeliveryError, Telegram, deliver, length
from storage.state import (Store, duplicate, event_identity, legacy_duplicate, migrate, publication_key,
                           queue_candidate, read_state, recover)
from validators.evidence import eligibility, explicit_dates, extract_fields, verify_event
from validators.translation import Translator, translation_key

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
BASE = "https://meta.wikimedia.org/wiki/Event:Example"
EVENT = """
<html lang="en"><article><h1>Developer hackathon</h1>
<p>Published: 8 December 2026</p><p>Event dates: 20–22 March 2027</p>
<p>Registration deadline: 15 February 2027 at 14:00 UTC</p><p>Scholarship deadline: 1 February 2027</p>
<p>Organizer: Wikimedia affiliate</p><p>Location: Tokyo</p><p>Country: Japan</p>
<p>Format: Hybrid</p><p>Language: English</p><p>Fees: Free</p>
<p>Eligibility: Open to all Wikimedia contributors.</p>
<p>Developers and tool maintainers will build MediaWiki tools during hands-on workshops.</p>
<a href="/wiki/Event:Example/Registration">Register now</a>
<a href="/wiki/Event:Example/Scholarships">Apply for a scholarship</a>
</article></html>
"""


class Response:
    def __init__(self, status, body="", **headers):
        self.status_code = status
        self.text = body
        self.headers = headers
        self.is_redirect = status == 302
        self.url = "https://meta.wikimedia.org/w/api.php"

    def json(self):
        return json.loads(self.text)


def session(*responses):
    fake = Mock()
    fake.headers = {}
    fake.get.side_effect = responses
    fake.post.side_effect = responses
    return fake


def item(uid="1", *, source="diff", title="MediaWiki changes the editing API", category="update", **fields):
    return Candidate(source, uid, title, BASE + "/" + uid, category, NOW.isoformat(),
                     "Editors and bot operators can now use the updated MediaWiki editing API to save drafts.",
                     "MediaWiki", "en", fields=fields, score=85)


class HttpTests(unittest.TestCase):
    def test_429_honors_retry_after_and_reuses_session(self):
        client = session(Response(429, **{"Retry-After": "2"}), Response(200, "good", ETag="abc"),
                         Response(304))
        sleeper = Mock()
        http = Http("test", {}, session=client, sleep=sleeper, clock=lambda: NOW, host_spacing=0)
        self.assertEqual(http.get(BASE), "good")
        sleeper.assert_called_once_with(2)
        self.assertEqual(http.get(BASE), "good")
        self.assertEqual(client.get.call_args.kwargs["headers"], {"If-None-Match": "abc"})

    def test_retry_after_http_date_and_durable_cooldown(self):
        state = {}
        header = "Wed, 09 Dec 2026 12:01:00 GMT"
        self.assertEqual(retry_after(header, NOW), 60)
        fake = session(Response(429, **{"Retry-After": header}))
        http = Http("test", state, session=fake, clock=lambda: NOW, host_spacing=0)
        with self.assertRaisesRegex(SourceError, "429"):
            http.get(BASE)
        with self.assertRaisesRegex(SourceError, "deferred"):
            Http("test", state, session=fake, clock=lambda: NOW, host_spacing=0).get(BASE + "/next")
        self.assertEqual(fake.get.call_count, 1)

    def test_backoff_and_mediawiki_errors(self):
        fake = session(Response(200, '{"error":{"code":"maxlag"}}'), Response(503),
                       Response(200, '{"query":{"pages":[]}}'), Response(200, '{"error":{"code":"badtitle"}}'))
        sleeper = Mock()
        with patch("collectors.http.random.random", return_value=0):
            http = Http("test", {}, session=fake, sleep=sleeper, clock=lambda: NOW, host_spacing=0)
            self.assertEqual(mw_api(http, BASE, action="query")["query"]["pages"], [])
            self.assertEqual([call.args[0] for call in sleeper.call_args_list], [1, 2])
            with self.assertRaisesRegex(SourceError, "badtitle"):
                mw_api(http, BASE, action="parse")
        self.assertEqual(fake.get.call_args.kwargs["params"]["maxlag"], 5)

    def test_malformed_feed_raises(self):
        with self.assertRaisesRegex(SourceError, "RSS or Atom"):
            feed_entries("<html>Rate limited</html>")
        valid = '<rss version="2.0"><channel><title>Empty</title></channel></rss>'
        self.assertEqual(feed_entries(valid).entries, [])

    def test_untrusted_redirect_is_never_followed(self):
        fake = session(Response(302, **{"Location": "https://127.0.0.1/private"}))
        http = Http("test", {}, session=fake, host_spacing=0)
        with self.assertRaisesRegex(SourceError, "outside approved"):
            http.get(BASE, permitted=lambda url: url.startswith("https://meta.wikimedia.org/"))
        self.assertEqual(fake.get.call_count, 1)


class EvidenceTests(unittest.TestCase):
    def test_calendar_duration_repair_only_touches_properties(self):
        text = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0",
                            "REFRESH-INTERVAL;VALUE=DURATION:P1H", "BEGIN:VEVENT",
                            "UID:1", "DTSTART:20270320T090000Z", "DURATION:P1H",
                            "SUMMARY:An event with P1H in its name", "END:VEVENT", "END:VCALENDAR"])
        parsed, repairs = parse_calendar(text)
        event = parsed.walk("VEVENT")[0]
        self.assertEqual(repairs, 2)
        self.assertEqual(event.decoded("DURATION"), timedelta(hours=1))
        self.assertEqual(str(event["SUMMARY"]), "An event with P1H in its name")

    def test_labeled_event_dates_and_separate_deadlines(self):
        fields, _, _ = extract_fields(EVENT, BASE)
        self.assertEqual(fields["start"], "2027-03-20")
        self.assertEqual(fields["end"], "2027-03-22")
        self.assertEqual(fields["registration_deadline"], "2027-02-15T14:00:00+00:00")
        self.assertEqual(fields["scholarship_deadline"], "2027-02-01")
        self.assertNotIn("announcement", fields)
        self.assertEqual(explicit_dates("22 mars 2027"), ["2027-03-22"])
        self.assertEqual(explicit_dates("2027-03-22 at 14:00"), [])

    def test_hackathon_official_subtitle_dates_and_closed_scholarship(self):
        page = """<main><div class="hackathon-subtitle">Tirana, Albania – April 9 - 11, 2027</div>
        <dl><dd>The Wikimedia Hackathon will take place in-person in Tirana.</dd></dl>
        <p>Scholarship applications are now closed.</p>
        <a href="/wiki/Hackathon/Participants">Participants &amp; Registration</a></main>"""
        fields, _, _ = extract_fields(page, BASE)
        self.assertEqual(fields["start"], "2027-04-09")
        self.assertEqual(fields["end"], "2027-04-11")
        self.assertEqual(fields["country"], "Albania")
        self.assertEqual(fields["format"], "In-person")
        self.assertTrue(fields["scholarship_closed"])
        self.assertIn("Hackathon/Participants", fields["registration_url"])

    def test_eventcenter_machine_times_and_format(self):
        page = """<div class="ext-campaignevents-eventpage-header">
        <div><span class="ext-campaignevents-textwithicon-widget-icon-map-pin"></span>
        <span class="ext-campaignevents-textwithicon-widget-content"><div>Japan</div>Online and in-person event</span></div>
        <span class="ext-campaignevents-time-range" data-mw-start="2027-03-20T08:00:00Z"
        data-mw-end="2027-03-20T10:00:00Z"></span></div>"""
        fields, _, _ = extract_fields(page, BASE)
        self.assertEqual(fields["start"], "2027-03-20T08:00:00Z")
        self.assertEqual(fields["format"], "Hybrid")
        self.assertEqual(fields["country"], "Japan")

    def test_moroccan_eligibility_requires_positive_evidence(self):
        self.assertEqual(eligibility("International event with online participation"), "Unconfirmed")
        self.assertEqual(eligibility("Open to all Wikimedia contributors"), "Confirmed")
        self.assertEqual(eligibility("Open to all countries except Morocco"), "Excluded")
        self.assertEqual(eligibility("For residents of Japan only"), "Excluded")
        self.assertEqual(eligibility("Moroccan participants may be eligible"), "Unconfirmed")
        self.assertEqual(eligibility("Open to Moroccan participants"), "Confirmed")

    def test_international_event_can_score_high_and_links_are_fetched(self):
        event = Candidate("calendar", "event", "Developer hackathon", BASE, "event")
        fake = Mock()
        fake.get.side_effect = [EVENT,
                                "<article><p>Deadline: 16 February 2027</p><p>Open to all Wikimedia contributors.</p></article>",
                                "<article><p>Deadline: 1 February 2027</p><p>Funding: travel grants</p></article>"]
        verify_event(fake, event)
        self.assertEqual(fake.get.call_count, 3)
        self.assertEqual(event.fields["registration_deadline"], "2027-02-16")
        self.assertEqual(event.fields["ma_eligibility"], "Confirmed")
        self.assertTrue(score(event, NOW).accepted)
        self.assertGreaterEqual(score(event, NOW).score, 80)
        event.fields["ma_eligibility"] = "Excluded"
        self.assertFalse(score(event, NOW).accepted)

    def test_generic_blog_post_with_incidental_technical_terms_rejects(self):
        generic = item(title="Reasons to donate to Wikipedia")
        self.assertFalse(score(generic, NOW).accepted)

    def test_wikidata_editing_campaign_is_not_a_technical_programme(self):
        event = Candidate("event-namespace", "campaign", "Improving the visibility of scientists on Wikidata",
                          BASE, "event", text="Participants will learn to edit Wikidata items during this local workshop. Biographies cover influential research techniques.")
        event.fields.update(verified=True, online=True, ma_eligibility="Unconfirmed", start="2027-01-02")
        verdict = score(event, NOW)
        self.assertFalse(verdict.accepted)
        self.assertIn("technical_programme_not_demonstrated", verdict.reasons)

    def test_generic_event_and_returned_old_story_reject(self):
        generic = Candidate("calendar", "generic", "Local photo walk", BASE, "event", text="A photo walk for residents.")
        generic.fields.update(verified=True, start="2027-01-04")
        self.assertFalse(score(generic, NOW).accepted)
        stale = item()
        stale.published = "2026-10-01"
        self.assertIn("announcement_date_missing_or_stale", score(stale, NOW).reasons)

    def test_multilingual_candidates_can_use_reviewed_translation(self):
        french = item(title="Nouvel outil de requêtes Wikidata")
        french.text = "Les développeurs peuvent utiliser le nouvel outil pour une formation de requêtes Wikidata."
        french.language = "fr"
        arabic = item("2", title="تحديث تقني لواجهة MediaWiki")
        arabic.text = "أداة برمجية جديدة تساعد المطورين على تدريب المساهمين."
        arabic.language = "ar"
        translator = Translator(Config())
        for candidate in (french, arabic):
            self.assertTrue(score(candidate, NOW).accepted)
            self.assertFalse(translator.translate(candidate))
            key = translation_key(candidate)
            translator.manual[key] = {"title": "MediaWiki query tool", "text": "Developers can use the new query tool for training."}
            self.assertTrue(translator.translate(candidate))
            self.assertEqual(candidate.language, "en")


class StateTests(unittest.TestCase):
    def test_legacy_migration_preserves_both_old_formats_and_errors_on_corruption(self):
        old = {"seen_ids": [digest("legacy")], "stories": {"old": {"url": BASE}}, "history": [{"title": "Past"}]}
        state = migrate(old)
        self.assertEqual(state["stories"], old["stories"])
        self.assertEqual(state["history"], old["history"])
        self.assertEqual(migrate(["older"])["legacy_seen"], ["older"])
        candidate = item()
        candidate.legacy_ids = ["legacy"]
        self.assertTrue(legacy_duplicate(candidate, state))
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "seen.json"
            state_file.write_text("{bad")
            with self.assertRaises(ValueError):
                read_state(state_file)

    def test_cross_source_dedup_and_recurring_changelog(self):
        state = migrate({})
        first = item()
        queue_candidate(state, first, "first", NOW)
        copy = item("copy", source="wikidata")
        self.assertTrue(duplicate(copy, publication_key(copy), state, NOW))
        a = item("tf1", source="toolforge", rolling=True)
        a.title = "Toolforge adds versioned runtimes"
        b = item("tf2", source="toolforge", rolling=True)
        b.title = a.title
        a.url = b.url = "https://wikitech.wikimedia.org/wiki/Portal:Toolforge/Changelog"
        b.published = (NOW + timedelta(days=1)).isoformat()
        queue_candidate(state, a, "first toolforge", NOW)
        self.assertFalse(duplicate(b, publication_key(b), state, NOW))
        self.assertEqual(canonical_url(BASE + "/?utm_source=other"), BASE)

    def test_official_incident_lifecycle_dedup_and_resolution(self):
        state = migrate({})
        raw = {"id": "id", "name": "Wikipedia editing unavailable", "impact": "major",
               "shortlink": "https://stspg.co/example", "updated_at": NOW.isoformat(),
               "created_at": (NOW - timedelta(hours=1)).isoformat(),
               "components": [{"name": "Editing"}], "incident_updates": [{"body": "Edits returned errors."}]}
        fake = Mock()
        keys = []
        for step, phase in enumerate(("investigating", "identified", "monitoring", "resolved"), 1):
            raw["status"] = phase
            raw["updated_at"] = (NOW + timedelta(minutes=step)).isoformat()
            if phase == "resolved":
                raw["resolved_at"] = raw["updated_at"]
            fake.get.return_value = json.dumps({"incidents": [raw]})
            event = status_candidates(fake, "status", NOW, state["incidents"])[0]
            self.assertTrue(score(event, NOW).bypass)
            self.assertTrue(record_incident(state, event, NOW))
            keys.append(publication_key(event))
            self.assertFalse(record_incident(state, event, NOW))
        self.assertEqual(len(set(keys)), 4)
        self.assertEqual(event.category, "resolved")
        self.assertIn("⏱️ Duration", render(event, NOW))

    def test_changed_deadline_new_publication_and_reminders(self):
        state = migrate({})
        parent = item("event", category="event", start="2026-12-28", registration_deadline="2026-12-16",
                      registration_url=BASE, ma_eligibility="Confirmed")
        key = event_identity(parent, state["events"])
        parent.fields["event_key"] = key
        record_event(state, parent, key, NOW, True)
        old_key = queue_candidate(state, parent, "old", NOW)
        self.assertEqual(reminder_candidates(state["events"], NOW)[0].fields["days"], 7)
        parent.fields["registration_deadline"] = "2026-12-10"
        record_event(state, parent, key, NOW, True)
        self.assertNotEqual(old_key, publication_key(parent))
        self.assertEqual(state["queue"][old_key]["state"], "superseded")
        self.assertEqual(reminder_candidates(state["events"], NOW)[0].fields["days"], 1)

    def test_schedules_check_morocco_and_deduplicate_week(self):
        state = migrate({})
        sunday_early = datetime(2026, 12, 13, 17, 59, tzinfo=TZ)
        sunday_on_time = sunday_early + timedelta(minutes=1)
        self.assertNotIn("digest", due_modes(Config(), state, sunday_early, False)[0])
        modes, sunday = due_modes(Config(), state, sunday_on_time, False)
        self.assertIn("digest", modes)
        self.assertEqual(sunday, date(2026, 12, 13))
        state["runs"]["digest"] = str(sunday)
        self.assertNotIn("digest", due_modes(Config(), state, sunday_on_time, False)[0])

    def test_dry_run_never_instantiates_telegram_or_changes_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "seen.json"
            original = '{"legacy_seen":["old"]}\n'
            state_path.write_text(original)
            env = Config(dry_run=True, state_path=state_path, token="123:ignored")
            with patch("bot.collect", return_value=({}, [item()])), patch("bot.Telegram") as sender:
                report = run(env, "news", clock=lambda: NOW)
            self.assertEqual(state_path.read_text(), original)
            self.assertFalse((Path(tmp) / "seen.json.lock").exists())
            sender.assert_not_called()
            self.assertTrue(report["preview"])
            self.assertFalse(report["published"])


class TelegramTests(unittest.TestCase):
    def test_message_length_and_url_survive(self):
        message = render(item(title="🌍" * 5000, audience="🚧" * 8000,
                              purpose="🛠️" * 9000, action="📢" * 2000, why="🔧" * 1000), NOW)
        self.assertLessEqual(length(message), 4096)
        self.assertIn(BASE, message)
        self.assertTrue(message.endswith("#WikiTechMa #TechnicalUpdate"))

    def test_response_timeout_and_rate_limit_classifications(self):
        fake = session(requests.ReadTimeout("token must not be echoed"),
                       Response(429, '{"ok":false,"error_code":429,"parameters":{"retry_after":7}}'),
                       Response(200, '{"ok":true,"result":{"message_id":3}}'))
        sender = Telegram(Config(dry_run=False, token="123:token", chat="-123"), fake)
        with self.assertRaises(DeliveryError) as error:
            sender.send("message")
        self.assertTrue(error.exception.uncertain)
        self.assertNotIn("token", str(error.exception))
        with self.assertRaises(DeliveryError) as error:
            sender.send("message")
        self.assertEqual(error.exception.delay, 7)
        self.assertFalse(error.exception.uncertain)
        self.assertEqual(sender.send("message"), 3)

    def test_admin_alias_cannot_post_to_same_public_chat(self):
        fake = session(Response(200, '{"ok":true,"result":{"id":123}}'),
                       Response(200, '{"ok":true,"result":{"id":123}}'))
        sender = Telegram(Config(dry_run=False, token="123:token", chat="@news", admin_chat="123"), fake)
        with self.assertRaisesRegex(DeliveryError, "destination_unverified"):
            sender.notify_admin("private report")
        self.assertEqual(fake.post.call_count, 2)
        self.assertTrue(all(call.args[0].endswith("/getChat") for call in fake.post.call_args_list))

    def test_partial_delivery_persists_success_and_quarantines_uncertainty(self):
        data = migrate({})
        candidate_keys = [queue_candidate(data, item(str(i)), f"message {i}", NOW) for i in range(3)]
        one, two, three = candidate_keys
        snapshots = []
        fake = Mock()
        fake.send.side_effect = [8, DeliveryError("timeout", uncertain=True), 9]
        cfg = Config(daily_limit=3, source_caps={})
        save = lambda value: snapshots.append(json.loads(json.dumps(value)))
        published, errors = deliver(data, cfg, save, fake, lambda: NOW)
        self.assertEqual([x["message_id"] for x in published], [8])
        self.assertEqual(errors[0]["state"], "uncertain")
        self.assertEqual(snapshots[0]["queue"][one]["state"], "sending")
        self.assertEqual(data["sent"][one]["telegram_message_id"], 8)
        self.assertEqual(data["queue"][two]["state"], "uncertain")
        self.assertEqual(data["queue"][three]["state"], "pending")
        recover(data)
        published, _ = deliver(data, cfg, save, fake, lambda: NOW)
        self.assertEqual([x["message_id"] for x in published], [9])
        self.assertEqual(fake.send.call_count, 3)

    def test_daily_limit_persists_between_runs_and_resets_at_local_midnight(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            cfg = Config(dry_run=False, state_path=path, daily_limit=1, source_caps={})
            store, sender = Store(cfg), Mock()
            sender.send.side_effect = [1, 2]
            state = migrate({})
            for i in range(2):
                queue_candidate(state, item(str(i)), f"message {i}", NOW)
            deliver(state, cfg, store.save, sender, lambda: NOW)
            deliver(read_state(path), cfg, store.save, sender, lambda: NOW + timedelta(hours=1))
            self.assertEqual(sender.send.call_count, 1)
            deliver(read_state(path), cfg, store.save, sender, lambda: NOW + timedelta(days=1))
            self.assertEqual(sender.send.call_count, 2)

    def test_recovery_after_durable_intent_blocks_replay(self):
        data = migrate({})
        key = queue_candidate(data, item(), "message", NOW)
        data["queue"][key]["state"] = "sending"
        self.assertEqual(recover(data), 1)
        self.assertEqual(data["queue"][key]["state"], "uncertain")
        sender = Mock()
        deliver(data, Config(), Mock(), sender, lambda: NOW)
        sender.send.assert_not_called()

    def test_rate_limit_does_not_consume_daily_slot(self):
        data = migrate({})
        key = queue_candidate(data, item(), "message", NOW)
        sender = Mock()
        sender.send.side_effect = DeliveryError("429", delay=60)
        deliver(data, Config(), Mock(), sender, lambda: NOW)
        self.assertEqual(data["counts"][NOW.astimezone(TZ).date().isoformat()]["ordinary"], 0)
        self.assertEqual(data["queue"][key]["state"], "pending")


if __name__ == "__main__":
    unittest.main()
