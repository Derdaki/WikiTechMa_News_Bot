
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from bot import expire_queue
from classifiers.relevance import score
from collectors.http import SourceError
from collectors.news import enrich_operator_announcement
from config import TZ
from formatters.messages import render
from models import Candidate
from monitoring.incidents import status_candidates
from monitoring.phabricator import shortlist, task_observation
from monitoring.schedule import active_deadlines
from monitoring.wdqs import ENDPOINTS, poll, validate_result
from storage.state import legacy_duplicate, migrate, queue_candidate, read_state
from validators.evidence import extract_fields, verify_event

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
EVENT_URL = "https://meta.wikimedia.org/wiki/Event:Developer_workshop"
BOARD = "https://phabricator.wikimedia.org/tag/developer-workshop/"


def event(**fields):
    return Candidate("event-center", "demo", "Wikimedia MediaWiki developer workshop",
                     EVENT_URL, "event", text="Developers will work together to build and test MediaWiki tools.",
                     language="en", fields={"verified": True, "start": "2027-01-04", **fields})


def query_body(stamp=NOW):
    return json.dumps({"head": {"vars": ["checked"]},
                       "results": {"bindings": [{"checked": {"type": "literal", "value": stamp.isoformat()}}]}})


class EligibilityTests(unittest.TestCase):
    def test_funding_language_does_not_establish_event_eligibility(self):
        html = "<main><p>Travel scholarships are open to all Wikimedia contributors.</p></main>"
        parsed, _, _ = extract_fields(html, EVENT_URL)
        self.assertIn("scholarship_eligibility_evidence", parsed)
        self.assertNotIn("eligibility", parsed)
        for candidate in (event(scholarship="Travel grants available"), event(funding="Travel funded", online=True)):
            verdict = score(candidate, NOW)
            self.assertEqual(verdict.breakdown["accessibility"], 0)
            self.assertIn("no_verified_moroccan_participation_path", verdict.reasons)
            self.assertFalse(verdict.accepted)

    def test_organizer_public_workboard_qualifies_limited_remote_access(self):
        page = f"""<main> <p>Event dates: 4 January 2027</p>
        <p>Format: In-person</p><h2>Online participation</h2>
        <p>Remote attendees are welcome to join and work on the tasks in the
        <a href="{BOARD}">main work-board</a>.</p></main>"""
        fake = Mock()
        fake.get.side_effect = [page, "<html>Public task board</html>"]
        candidate = event()
        verify_event(fake, candidate)
        self.assertEqual(fake.get.call_count, 2)
        self.assertEqual(candidate.fields["ma_eligibility"], "Unconfirmed")
        self.assertEqual(candidate.fields["format"], "In-person")
        self.assertTrue(candidate.fields["verified_remote_work"])
        self.assertTrue(score(candidate, NOW).accepted)
        text = render(candidate, NOW)
        self.assertIn("Remote contribution workboard", text)
        self.assertIn("Moroccan eligibility: Unconfirmed", text)

    def test_remote_exclusion_and_inaccessible_route_hold(self):
        page = f"""<main><p>Event dates: 4 January 2027</p>
        <p>Remote participants: For residents of Japan only.</p>
        <h2>Online participation</h2><p>Remote participants can work on
        <a href="{BOARD}">tasks</a>.</p></main>"""
        fake = Mock()
        fake.get.return_value = page
        candidate = event()
        verify_event(fake, candidate)
        self.assertFalse(candidate.fields.get("verified_remote_work"))
        self.assertFalse(score(candidate, NOW).accepted)
        fake.get.side_effect = [page.replace("<p>Remote participants: For residents of Japan only.</p>", ""),
                                SourceError("403", "Blocked")]
        candidate = event()
        verify_event(fake, candidate)
        self.assertFalse(score(candidate, NOW).accepted)

    def test_deadlines_use_scope_and_already_closed_scholarships_are_omitted(self):
        data = {"event": {"eligible_for_reminders": True, "item": event(
            ma_eligibility="Confirmed", scholarship_eligibility="Unconfirmed", registration_url=EVENT_URL,
            registration_deadline="2026-12-16", scholarship_url=EVENT_URL,
            scholarship_deadline="2026-12-16").serialize()}}
        self.assertEqual([row["kind"] for row in active_deadlines(data, NOW)], ["registration_deadline"])
        candidate = event(scholarship="Applications closed", scholarship_closed=True, scholarship_deadline="2026-10-30")
        self.assertNotIn("Scholarship deadline", render(candidate, NOW))


class FunctionalMonitoringTests(unittest.TestCase):
    def test_wdqs_rejects_html_empty_results_and_stale_graph_execution(self):
        for body in ("<p>Welcome</p>", '{"head":{"vars":["checked"]},"results":{"bindings":[]}}',
                     query_body(NOW - timedelta(hours=1))):
            with self.subTest(body=body), self.assertRaises(SourceError):
                validate_result(body, NOW)
        self.assertEqual(validate_result(query_body(), NOW), NOW)

    def test_wdqs_report_distinguishes_reachability_execution_and_rate_limit(self):
        fake = Mock()
        fake.clock.return_value = NOW
        fake.get.side_effect = [query_body(), SourceError("429", "Too many requests")]
        observations = {}
        reachability = Mock()
        poll(fake, NOW, observations, reachability)
        self.assertEqual(reachability.call_count, 2)
        self.assertEqual(observations["WDQS v2 SPARQL"]["status"], "query_executed")
        self.assertEqual(observations["WDQS v1 SPARQL"]["status"], "rate_limited")
        self.assertEqual(observations["WDQS v1 SPARQL"]["consecutive_failures"], 0)
        self.assertTrue(all(call.kwargs["attempts"] == 1 for call in fake.get.call_args_list))
        poll(fake, NOW + timedelta(minutes=9), observations, reachability)
        self.assertEqual(fake.get.call_count, 2)
        fake.get.side_effect = None
        fake.get.return_value = query_body(NOW + timedelta(minutes=10))
        fake.clock.return_value = NOW + timedelta(minutes=10)
        poll(fake, NOW + timedelta(minutes=10), observations, reachability)
        self.assertEqual(fake.get.call_count, 3)
        self.assertEqual(reachability.call_count, 3)
        self.assertEqual(len(ENDPOINTS), 2)


class PhabricatorTests(unittest.TestCase):
    def task(self, date, status, body="Requests are returning 503 during a Wikimedia API outage."):
        return f"""<div class="phui-header-subheader">{status} Public</div>
        <span class="phui-header-header">Wikimedia API outage</span>
        <a class="phui-tag-view" href="/tag/wikimedia-incident/">Incident</a>
        <a class="phui-tag-view" href="/tag/incident_severity_2/">Sev2</a>
        <div class="phabricator-remarkup"><h3>Timeline {date}</h3><p>{body}</p></div>"""

    def test_public_incident_list_skips_routine_and_low_severity(self):
        def row(task_id, tag):
            return f"""<li data-sigil="maniphest-task">
            <a class="phui-oi-link" href="/T{task_id}">task</a>
            <a class="phui-tag-view" href="{tag}">project</a>
            <a class="phui-tag-view" href="/tag/wikimedia-incident/">incident</a></li>"""
        html = "<ul>" + row(1, "/tag/incident_severity_2/") + row(2, "/tag/incident_severity_3/") + row(3, "/tag/wikimedia-production-error/") + "</ul>"
        self.assertEqual(list(shortlist(html)), ["T1"])
        with self.assertRaises(SourceError):
            list(shortlist("<p>Log In</p>"))

    def test_old_in_progress_postmortem_and_task_closure_are_not_outage_evidence(self):
        self.assertIsNone(task_observation(self.task("2026-09-23", "Open, In Progress"), "T1", NOW))
        live = task_observation(self.task("2026-12-09", "Open, In Progress"), "T2", NOW)
        self.assertEqual(live["status"], "active_investigation")
        closed = task_observation(self.task("2026-12-09", "Closed, Resolved"), "T2", NOW, live)
        self.assertEqual(closed["status"], "task_closed_restoration_unconfirmed")
        restored = task_observation(self.task("2026-12-09", "Closed, Resolved",
                                              "The service has been restored after the outage."), "T2", NOW, live)
        self.assertEqual(restored["status"], "restored")
        private = self.task("2026-12-09", "Open, In Progress").replace(" Public", " Restricted")
        self.assertIsNone(task_observation(private, "T3", NOW))


class PublicationSafetyTests(unittest.TestCase):
    def test_live_runtime_requires_authoritative_seed(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "seen.json"
            with self.assertRaisesRegex(ValueError, "Production state is missing"):
                read_state(state, require_existing=True)
            state.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Production state is empty"):
                read_state(state, require_existing=True)
            state.write_text('{"history":[{"title":"Published"}]}')
            self.assertEqual(read_state(state, require_existing=True)["history"], [{"title": "Published"}])

    def test_pending_events_from_older_builds_must_meet_current_access_policy(self):
        state = migrate({})
        candidate = event(funding="Travel grants", event_key="legacy-event")
        key = queue_candidate(state, candidate, "older prepared post", NOW)
        expire_queue(state, NOW)
        self.assertEqual(state["queue"][key]["state"], "expired")

    def test_legacy_history_alone_still_blocks_the_same_official_story(self):
        old = migrate({"history": [{"url": EVENT_URL + "/?utm_source=news", "title": "Old headline"}]})
        self.assertTrue(legacy_duplicate(event(), old))

    def test_archived_status_candidates_expire_and_direct_shortlink_stays_official(self):
        row = {"id": "old", "name": "Wikimedia API is unavailable", "impact": "major",
               "status": "resolved", "shortlink": "https://stspg.io/d9gg8wz3dczc",
               "created_at": "2026-10-28T04:55:47Z", "resolved_at": "2026-10-28T06:41:15Z",
               "incident_updates": [{"body": "Editing errors have subsided."}]}
        http = Mock()
        http.get.return_value = json.dumps({"incidents": [row]})
        self.assertFalse(status_candidates(http, "status", NOW, {}))
        sample = status_candidates(http, "status", datetime(2026, 10, 28, 7, tzinfo=timezone.utc), {})[0]
        self.assertEqual(sample.url, row["shortlink"])
        self.assertIn(row["shortlink"], render(sample, NOW))

    def test_announcement_templates_prioritize_verified_changes_and_actions(self):
        cloud = Candidate("cloud-announce", "cloud", "Update on Toolforge Push-to-Deploy features",
                          "https://wikitech.wikimedia.org/wiki/Help:Toolforge/Deploy_your_tool",
                          text="Push-to-Deploy features are out of beta. Support for pre-built images will come later.")
        enrich_operator_announcement(cloud)
        message = render(cloud, NOW)
        self.assertIn("out of beta", message)
        self.assertNotIn("pre-built images", message)
        self.assertIn("Maintainers who build or deploy tools", message)
        release = Candidate("mediawiki-announce", "security", "Security pre-release announcement: 1.43.14",
                            "https://www.mediawiki.org/wiki/Release_notes", "security", NOW.isoformat(),
                            "Next week (aiming for Tuesday, December 15th, at latest by Wednesday, December 16th) we will be issuing a security and maintenance release.")
        enrich_operator_announcement(release)
        message = render(release, NOW)
        self.assertIn("December 15", message)
        self.assertIn("advance notice", message)
        self.assertNotIn("remediation has been released", message)
