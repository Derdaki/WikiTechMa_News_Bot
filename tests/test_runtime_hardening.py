import gzip
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from bot import admin_alert, record_event
from config import Config, TZ
from deploy.toolforge import dispatch
from monitoring.schedule import (due_modes, has_scheduled_work, overdue_collections,
                                 reminder_candidates, reminder_window)
from publishers.telegram import DeliveryError, deliver
from storage.state import Store, migrate, publication_key, queue_candidate, read_state, recover
from storage.state_access import verify_anonymous_access
from tests.test_v10 import NOW, item


class CheckpointTests(unittest.TestCase):
    @patch("storage.state.time.sleep")
    @patch("storage.state.subprocess.run")
    def test_retry_a_transient_push_without_changing_the_commit(self, git, sleep):
        git.side_effect = [subprocess.TimeoutExpired("git", 45),
                           subprocess.CompletedProcess([], 1, stderr="Connection reset"),
                           subprocess.CompletedProcess([], 0, stderr="")]
        Store(Config())._push_checkpoint({})
        self.assertEqual([call.args[0] for call in git.call_args_list], [["git", "push", "origin", "HEAD"]] * 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 3])

    @patch("storage.state.subprocess.run")
    def test_ref_conflict_is_never_retried_or_logged_raw(self, git):
        git.return_value = subprocess.CompletedProcess([], 1, stderr="non-fast-forward: sensitive remote details")
        with self.assertRaisesRegex(RuntimeError, "^Unable to push the private state checkpoint$"):
            Store(Config())._push_checkpoint({})
        git.assert_called_once()

    def test_lost_receipt_checkpoint_quarantines_delivery_after_restart(self):
        data = migrate({})
        key = queue_candidate(data, item(), "message", NOW)
        sender = Mock()
        sender.send.return_value = 77
        checkpoints = []

        def save(state):
            if key in state["sent"]:
                raise RuntimeError("Remote unavailable")
            checkpoints.append(json.loads(json.dumps(state)))

        with self.assertRaisesRegex(RuntimeError, "Remote unavailable"):
            deliver(data, Config(), save, sender, lambda: NOW)
        restarted = checkpoints[-1]
        self.assertEqual(restarted["queue"][key]["state"], "sending")
        recover(restarted)
        self.assertEqual(deliver(restarted, Config(), save, sender, lambda: NOW), ([], []))
        sender.send.assert_called_once()


class CooldownTests(unittest.TestCase):
    def test_telegram_429_blocks_every_pending_item_and_admin_across_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seen.json"
            config = Config(dry_run=False, state_path=path, daily_limit=5, source_caps={})
            store = Store(config)
            sender = Mock(admin="private")
            sender.send.side_effect = [DeliveryError("telegram_rate_limited", delay=900), 71, 72]
            data = migrate({})
            for number in range(2):
                queue_candidate(data, item(str(number)), f"message {number}", NOW)

            deliver(data, config, store.save, sender, lambda: NOW)
            restarted = read_state(path)
            retry = NOW + timedelta(minutes=10)
            self.assertEqual(deliver(restarted, config, store.save, sender, lambda: retry), ([], []))
            self.assertEqual(sender.send.call_count, 1)
            restarted["source_health"]["sample"] = {"status": "degraded"}
            with patch("bot.utc_now", return_value=retry):
                admin_alert(restarted, {"queue": {}, "delivery_errors": []}, sender, store, retry)
            sender.notify_admin.assert_not_called()
            self.assertEqual(restarted["admin"], {})
            published, errors = deliver(restarted, config, store.save, sender, lambda: NOW + timedelta(minutes=15))
            self.assertEqual([x["message_id"] for x in published], [71, 72])
            self.assertEqual(errors, [])


class IncidentScheduleTests(unittest.TestCase):
    def test_two_triggers_share_an_incident_slot_and_allow_runner_jitter(self):
        state = migrate({"runs": {"incidents": (NOW + timedelta(minutes=1)).isoformat()}})
        self.assertNotIn("incidents", due_modes(Config(), state, NOW + timedelta(minutes=9), False)[0])
        self.assertIn("incidents", due_modes(Config(), state, NOW + timedelta(minutes=10), False)[0])
        state["runs"]["incidents"] = (NOW + timedelta(minutes=3)).isoformat()
        self.assertNotIn("incidents", due_modes(Config(), state, NOW + timedelta(minutes=10), False)[0])
        self.assertIn("incidents", due_modes(Config(), state, NOW + timedelta(minutes=13), False)[0])


class AnonymousPrivacyTests(unittest.TestCase):
    def test_transient_api_failures_use_an_independent_git_privacy_check(self):
        probe = Mock(side_effect=[403, 429, 401])
        message = verify_anonymous_access("owner/state", "main", probe)
        self.assertIn("HTTP 401", message)
        self.assertEqual(probe.call_args.args,
                         ("GET", "https://github.com/owner/state.git/info/refs?service=git-upload-pack"))

    def test_any_public_api_or_git_response_stops_the_publisher(self):
        for statuses in ([200], [404, 200], [403, 404, 200], [404, 429, 503]):
            with self.subTest(statuses=statuses):
                probe = Mock(side_effect=statuses)
                with self.assertRaises(ValueError):
                    verify_anonymous_access("owner/state", "main", probe)
                self.assertEqual(probe.call_count, len(statuses))

    def test_api_404s_require_no_extra_probe(self):
        probe = Mock(side_effect=[404, 404])
        self.assertIn("HTTP 404", verify_anonymous_access("owner/state", "private/runtime", probe))
        self.assertTrue(probe.call_args.args[1].endswith("ref=private%2Fruntime"))
        self.assertEqual(probe.call_count, 2)


class GitHubRecoveryTests(unittest.TestCase):
    def test_multiple_missed_ticks_each_schedule_one_collection(self):
        morning = datetime(2026, 12, 10, 8, tzinfo=TZ)
        yesterday = morning - timedelta(days=1)
        state = migrate({"runs": {"incidents": yesterday.isoformat(), "news": yesterday.isoformat(),
                                  "events": yesterday.isoformat(), "reminders": "2026-12-08"}})
        config = Config()
        modes, _ = due_modes(config, state, morning, False)
        self.assertEqual(modes, ["incidents", "news", "events", "reminders"])
        self.assertEqual(overdue_collections(config, state["runs"], modes, morning),
                         ["incidents", "news", "events"])
        through, previous = reminder_window(config, state["runs"], morning)
        self.assertEqual(str(through), "2026-12-09")
        self.assertEqual(str(previous), "2026-12-08")

    def test_idle_gate_allows_due_work_and_queued_delivery_recovery(self):
        state = migrate({"runs": {name: NOW.isoformat() for name in ("incidents", "news", "events")}})
        state["runs"]["reminders"] = str(NOW.astimezone(TZ).date())
        self.assertFalse(has_scheduled_work(Config(), state, NOW))
        key = queue_candidate(state, item(), "message", NOW)
        for status, expected in (("pending", True), ("sending", True), ("uncertain", False)):
            state["queue"][key]["state"] = status
            self.assertEqual(has_scheduled_work(Config(), state, NOW), expected)
        self.assertTrue(has_scheduled_work(Config(), state, NOW + timedelta(hours=2)))

    def test_sunday_digest_recovers_on_tuesday_once_then_expires(self):
        state = migrate({})
        tuesday = datetime(2026, 12, 15, 17, 30, tzinfo=TZ)
        modes, digest_day = due_modes(Config(), state, tuesday, False)
        self.assertIn("digest", modes)
        self.assertEqual(str(digest_day), "2026-12-13")
        state["runs"]["digest"] = str(digest_day)
        self.assertNotIn("digest", due_modes(Config(), state, tuesday, False)[0])
        state["runs"]["digest"] = "2026-12-06"
        self.assertNotIn("digest", due_modes(Config(), state, tuesday + timedelta(hours=1), False)[0])

    def test_deadline_recovery_preserves_notice_identity_and_stays_current(self):
        state = migrate({})
        parent = item("event", category="event", registration_deadline=(NOW + timedelta(days=7)).isoformat(),
                      registration_url="https://meta.wikimedia.org/wiki/Event:Example", ma_eligibility="Confirmed")
        record_event(state, parent, "event", NOW, True)
        original = reminder_candidates(state["events"], NOW)[0]
        next_day = NOW + timedelta(days=1)
        record_event(state, parent, "event", next_day, True)
        due = next_day.astimezone(TZ).date()
        missed = reminder_candidates(state["events"], next_day, through=due, after=due - timedelta(days=2))
        self.assertEqual(len(missed), 1)
        self.assertEqual(missed[0].fields["days"], 6)
        self.assertEqual(publication_key(missed[0]), publication_key(original))
        self.assertEqual(reminder_candidates(state["events"], next_day, through=due,
                                             after=due - timedelta(days=1)), [])

    def test_day_of_recovery_requires_a_confirmed_future_closing_time(self):
        until = NOW + timedelta(hours=3)
        today = NOW.astimezone(TZ).date()
        state = migrate({})
        parent = item("event", category="event", registration_deadline=until.isoformat(),
                      registration_url="https://meta.wikimedia.org/wiki/Event:Example", ma_eligibility="Confirmed")
        record_event(state, parent, "event", NOW, True)
        self.assertEqual(len(reminder_candidates(state["events"], NOW, through=today,
                                                 after=today - timedelta(days=2))), 1)
        self.assertEqual(reminder_candidates(state["events"], until, through=today,
                                             after=today - timedelta(days=2)), [])
        parent.fields["registration_deadline"] = str(today)
        record_event(state, parent, "event", NOW, True)
        self.assertEqual(reminder_candidates(state["events"], NOW, through=today,
                                             after=today - timedelta(days=2)), [])


class DispatchTests(unittest.TestCase):
    now = int(NOW.timestamp())

    def run_tick(self, journal, github, now=None, persist=None):
        return dispatch.run_slot(journal, persist or Mock(), github, now or self.now, Mock())

    @patch("deploy.toolforge.dispatch.build_opener")
    def test_reads_compressed_github_runs(self, opener):
        response = MagicMock()
        response.status = 200
        response.headers = {"Content-Encoding": "gzip"}
        response.read.return_value = gzip.compress(b'{"workflow_runs":[]}')
        opener.return_value.open.return_value.__enter__.return_value = response
        self.assertEqual(dispatch.api("fixture-token", dispatch.RECENT_RUNS), {"workflow_runs": []})
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")
        self.assertTrue(request.full_url.endswith(dispatch.RECENT_RUNS))

    def test_pending_or_successful_native_run_avoids_an_external_dispatch(self):
        for status, conclusion in [("queued", None), ("completed", "success")]:
            github = Mock(return_value={"workflow_runs": [{
                "id": 1, "status": status, "conclusion": conclusion, "event": "schedule",
                "display_title": "WikiTechMa scheduled collection", "created_at": NOW.isoformat(),
            }]})
            self.assertTrue(self.run_tick({}, github))
            github.assert_called_once_with(dispatch.RECENT_RUNS)

    def test_dispatch_timeout_is_not_replayed_within_the_same_slot(self):
        state = {}
        persisted = []
        github = Mock(side_effect=[{"workflow_runs": []}, dispatch.UnknownResponse, {"workflow_runs": []},
                                   {"workflow_runs": []}, None])
        persist = lambda data: persisted.append(json.loads(json.dumps(data)))
        self.assertFalse(self.run_tick(state, github, persist=persist))
        self.assertTrue(self.run_tick(state, github, self.now + 60))
        self.assertEqual(github.call_count, 3)
        tick = NOW.strftime("%Y%m%dT%H%MZ")
        self.assertEqual(persisted[-2]["slots"][tick]["outcome"], "intent")
        self.assertEqual(state["slots"][tick]["outcome"], "unknown")
        self.assertTrue(self.run_tick(state, github, self.now + 600))
        self.assertEqual(github.call_count, 5)

    def test_secondary_api_rate_limit_persists_until_reset(self):
        state = {}
        github = Mock(side_effect=[{"workflow_runs": []}, dispatch.RateLimit(self.now + 900)])
        self.assertFalse(self.run_tick(state, github))
        self.assertEqual(state["slots"], {})
        self.assertEqual(state["cooldown_until"], self.now + 900)
        self.assertTrue(self.run_tick(state, github, self.now + 600))
        self.assertEqual(github.call_count, 2)
        self.assertEqual(dispatch.retry_until({"Retry-After": "15"}, b"", self.now), self.now + 15)
        self.assertEqual(dispatch.retry_until({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "123"},
                                              b"", 100), 123)
        self.assertEqual(dispatch.retry_until({}, b"secondary rate limit", self.now), self.now + 60)

    def test_an_existing_tick_is_recognized_without_local_state(self):
        github = Mock(return_value={"workflow_runs": [{
            "id": 2, "status": "completed", "conclusion": "failure", "event": "workflow_dispatch",
            "display_title": dispatch.TICK_TITLE + NOW.strftime("%Y%m%dT%H%MZ"), "created_at": NOW.isoformat(),
        }]})
        state = {}
        self.assertFalse(self.run_tick(state, github))
        self.assertTrue(self.run_tick(state, github))
        self.assertEqual(state["alerted_run"], 2)
        self.assertEqual(github.call_count, 2)
