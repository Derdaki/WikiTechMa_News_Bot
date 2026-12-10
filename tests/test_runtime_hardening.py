import gzip
import json
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from bot import admin_alert
from config import Config
from deploy.toolforge import dispatch
from monitoring.schedule import due_modes
from publishers.telegram import DeliveryError, deliver
from storage.state import Store, migrate, queue_candidate, read_state, recover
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
