# Review source
'test worker receipt'
import json
import os
import subprocess
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_ready_leads import World
from test_roles_decisions import SpawnBase


class WorkerReceipt(SpawnBase, World):
    def setUp(self):
        super().setUp()
        self.cd(self.d)
        self.term("t38", name="scratch-lead", role="lead", desk=str(self.d))
        os.environ["HC_TERMINAL_ID"] = "t38"
        call("status", "add", "--section", "Next", "--id", "kv4c", "--ready", "Queued work")

    def worker(self):
        return self.spawn("--role", "worker", "--agent", "codex", "--name", "receipt",
                          "--wait-capacity", "--item", "kv4c", "Build it")

    def startup(self, screen):
        (self.world / "spawn_screen").write_text(screen)
        (self.world / "spawn_get.json").write_text(json.dumps({
            "status": {"state": "idle"}, "turn": 0,
        }))

    def test_empty_worker_retries_only_once_and_leaves_item_unlinked(self):
        self.startup("› Ask Codex to do anything\n")
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, _, err = self.worker()
        self.assertEqual(code, 2)
        self.assertIn("not delivered", err)
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.sends()[0]["text"], self.spawns()[0][-1])
        self.assertNotIn("receipt-t41", (self.d / "STATUS.md").read_text())
        self.assertEqual(json.loads((self.d / "QUEUE.json").read_text())["workers"], {})

    def test_successful_retry_records_exactly_one_start(self):
        self.startup("› Ask Codex to do anything\n")
        (self.world / "show_sent_brief").touch()
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, out, err = self.worker()
        self.assertEqual(code, 0, err)
        self.assertIn("retried delivery once", out)
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(len(self.sends()), 1)
        queue = json.loads((self.d / "QUEUE.json").read_text())
        self.assertEqual([w["terminal"] for w in queue["workers"]["kv4c"]], ["hub-node/t41"])
        starts = [json.loads(line) for line in (self.d / desk.STATUS_JOURNAL).read_text().splitlines()]
        self.assertEqual([r["term"] for r in starts if r["cmd"] == "start"], ["t41"])

    def test_builder_verifier_uses_the_same_admission_and_receipt(self):
        self.term("t38", name="builder", role="worker", desk=str(self.d))
        self.get("t38", created_ms=123)
        head = subprocess.check_output(["git", "-C", self.repo, "rev-parse", "HEAD"], text=True).strip()
        self.startup("› Ask Codex to do anything\n")
        (self.world / "show_sent_brief").touch()
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, out, err = self.spawn("--role", "worker", "--agent", "codex",
                                        "--name", "verify-build", "--item", "kv4c", "--head", head,
                                        "Check the exact head")
        self.assertEqual(code, 0, err)
        self.assertIn("verified: t41", out)
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(self.spawns()[0][0], "--require-capacity")
        self.assertEqual(self.sends()[0]["if"], "idle")
        self.assertIn("desk verdict kv4c --verdict PASS", self.sends()[0]["text"])
        self.assertIn("report --outcome pass|fail|blocked|done|declined|gate-75|zero-tests", self.sends()[0]["text"])
        self.assertNotIn("hc send", self.sends()[0]["text"])
        self.assertIn("Do not write code", self.sends()[0]["text"])

    def test_generic_worker_header_does_not_prove_this_launch(self):
        self.startup("› [desk-brief:worker] receipt-some-other-run\n\n› Ask Codex to do anything\n")
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, _, err = self.worker()
        self.assertEqual(code, 2)
        self.assertIn("not delivered", err)
        self.assertEqual(self.sends(), [])

    def test_receipt_in_input_is_not_delivery_and_does_not_retry_into_draft(self):
        self.startup("› {brief_first_line}\n")
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, _, err = self.worker()
        self.assertEqual(code, 2)
        self.assertIn("not delivered", err)
        self.assertEqual(self.sends(), [])

    def test_received_brief_that_starts_slowly_is_not_resent(self):
        self.startup("› {brief_first_line}\n\n› Ask Codex to do anything\n")
        (self.world / "on_wait").mkdir()
        (self.world / "on_wait" / "t41.json").write_text(json.dumps({
            "get": {"t41": {"status": {"state": "working"}}},
        }))
        code, out, err = self.worker()
        self.assertEqual(code, 0, err)
        self.assertIn("verified: t41", out)
        self.assertEqual(self.sends(), [])
        self.assertIn("receipt-t41", (self.d / "STATUS.md").read_text())

    def test_delivered_but_idle_at_deadline_is_not_resent(self):
        self.startup("› {brief_first_line}\n\n› Ask Codex to do anything\n")
        with patch.object(desk, "WORKER_PROOF_S", 0):
            code, _, err = self.worker()
        self.assertEqual(code, 2)
        self.assertIn("delivered but work has not begun", err)
        self.assertEqual(self.sends(), [])

    def test_watch_flags_only_idle_workers_with_empty_transcripts_once(self):
        (self.world / "read").mkdir(exist_ok=True)
        sessions = []
        for tid, screen, minutes in (
            ("t30", "› Ask Codex to do anything\n", 15),
            ("t31", "› Ask Codex to do anything\n", 14),
            ("t32", "› [desk-brief:worker] receipt-example\n› Ask Codex to do anything\n", 16),
            ("t33", "› some unsent draft\n", 16),
        ):
            self.term(tid, role="worker", desk=str(self.d))
            self.get(tid, status={"state": "idle"}, status_ms=NOW - minutes * 60_000, turn=0)
            (self.world / "read" / f"{tid}.txt").write_text(screen)
            sessions.append({"role": "worker", "address": f"{desk.machine_name()}/{tid}",
                             "id": tid, "machine": desk.machine_name(), "desk": str(self.d),
                             "status": "idle", "status_ms": NOW - minutes * 60_000})
        state = {}
        events = desk.empty_worker_events({}, state, NOW, desk.machine_name(), set(), sessions)
        self.assertEqual(desk.empty_worker_events(state, {}, NOW, desk.machine_name(), set(), sessions), [])
        self.assertEqual([event["text"].split()[1] for event in events], [f"{desk.machine_name()}/t30"])

    def test_watch_does_not_repeat_an_alert_after_hc_get_is_unavailable(self):
        tid, idle_at = "t30", NOW - 15 * 60_000
        self.term(tid, role="worker", desk=str(self.d))
        self.get(tid, status={"state": "idle"}, status_ms=idle_at, created_ms=idle_at - 1, turn=0)
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / f"{tid}.txt").write_text("› Ask Codex to do anything\n")
        machine = desk.machine_name()
        sessions = [{"role": "worker", "address": f"{machine}/{tid}", "id": tid, "machine": machine,
                     "status": "idle", "status_ms": idle_at}]
        first, unavailable = {}, {}
        self.assertEqual(len(desk.empty_worker_events({}, first, NOW, machine, set(), sessions)), 1)
        with patch.object(desk, "terminal_info", return_value={}):
            self.assertEqual(desk.empty_worker_events(first, unavailable, NOW, machine, set(), sessions), [])
        self.assertEqual(desk.empty_worker_events(unavailable, {}, NOW, machine, set(), sessions), [])
