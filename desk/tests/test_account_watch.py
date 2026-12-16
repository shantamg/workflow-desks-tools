import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from test_desk import TmpCase, desk


NOW = 1796688000000
DAY = 86_400_000


class AccountWatch(TmpCase):
    def setUp(self):
        super().setUp()
        self.out = self.tmp / "hq"
        (self.out / "data").mkdir(parents=True)
        self.owner = str(self.tmp / "desks/tooling")
        self.snaps = [{"machine": "hub-node", "path": self.owner, "ok": True}]
        self.config = desk.CONFIG_DIR / "accounts.json"
        self.config.parent.mkdir(parents=True, exist_ok=True)

    def policy(self, cutover, at=NOW):
        self.config.write_text(json.dumps({"desks": {"tooling": {
            "accounts": ["team", "sample"], "mode": "balance", "cutover": cutover,
        }}}))
        os.utime(self.config, ns=(at * 1_000_000,) * 2)

    def term(self, n, created):
        identity = f"session-{n}"
        return {"machine": "hub-node", "address": f"hub-node/t{n}", "state": "live",
                "created_ms": created, "labels": {"desk": self.owner, "agent.kind": "codex",
                                                "agent.session": identity, "agent.personal_home": identity}}

    def report(self, terms, now=NOW):
        sessions = desk.personal_tooling_sessions(self.snaps, terms)
        desk.report_personal_tooling_sessions(sessions, self.snaps, self.out, now)

    def test_only_live_tooling_sessions_with_matching_personal_evidence_count(self):
        term = self.term(1, NOW)
        labels = term["labels"]
        terms = [term, {**term, "labels": {**labels, "desk": str(self.tmp / "desks/other")}},
                 {**term, "labels": {**labels, "agent.session": "session-2"}},
                 {**term, "labels": {**labels, "agent.personal_home": ""}},
                 {**term, "state": "finished"}]
        self.assertEqual(desk.personal_tooling_sessions(self.snaps, terms),
                         [(("hub-node", self.owner), "codex", "session-1", "hub-node/t1", NOW)])

    @patch.object(desk, "snap_lead", return_value="lead")
    @patch.object(desk, "hq_session", return_value="hq")
    @patch.object(desk, "run", return_value=subprocess.CompletedProcess([], 0))
    def test_45_sessions_get_one_daily_summary_without_login_or_list(self, run, hq, lead):
        self.policy(False)
        profile = Path.home() / ".config/ai-accounts/accounts/team/codex"
        profile.mkdir(parents=True)
        terms = [self.term(n, NOW - DAY + n * 1000) for n in range(45)]
        self.report(terms)
        self.report(terms + [self.term(46, NOW + 1000)], NOW + 1000)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["hc", "send", "lead",
            f"{desk.WATCH_MARK} 45 Tooling sessions on Personal ({desk.iso(NOW - DAY)}..): "
            "expected until the TEAM/Sample sign-ins"])
        self.report(terms, NOW + DAY)
        self.assertEqual(run.call_count, 2)

    @patch.object(desk, "snap_lead", return_value="lead")
    @patch.object(desk, "run", return_value=subprocess.CompletedProcess([], 0))
    def test_cutover_lists_old_sessions_and_batches_only_new_session_alerts(self, run, lead):
        self.policy(True)
        self.report([])
        run.assert_not_called()
        self.policy(True, NOW + 1500)
        old = self.term(1, NOW - DAY)
        unknown = self.term(2, None)
        initial = self.term(3, NOW + 1000)
        self.report([old, unknown, initial], NOW + 2000)
        run.assert_called_once()
        message = run.call_args.args[0][3]
        self.assertIn("needs moving", message)
        self.assertIn("- hub-node/t1 (codex)", message)
        self.assertIn("- hub-node/t2 (codex)", message)
        self.assertIn("Tooling session hub-node/t3", message)

        self.policy(True, NOW + 5000)
        terms = [old, unknown, initial, self.term(4, NOW + 3000), self.term(5, NOW + 4000)]
        self.report(terms, NOW + 6000)
        self.assertEqual(run.call_count, 2)
        message = run.call_args.args[0][3]
        self.assertIn("Tooling session hub-node/t4", message)
        self.assertIn("Tooling session hub-node/t5", message)
        self.assertEqual(len(message.splitlines()), 2)
        self.report(terms, NOW + 6000)
        self.assertEqual(run.call_count, 2)

    @patch.object(desk, "snap_lead", return_value=None)
    @patch.object(desk, "hq_session", return_value="hq")
    @patch.object(desk, "run", side_effect=[subprocess.CompletedProcess([], 1),
                                         subprocess.CompletedProcess([], 0)])
    def test_failed_send_retries_on_the_next_pass(self, run, hq, lead):
        terms = [self.term(1, NOW)]
        for _ in range(3):
            self.report(terms)
        self.assertEqual([call.args[0][2] for call in run.call_args_list], ["hq", "hq"])
