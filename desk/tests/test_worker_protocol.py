# Review source
'test worker protocol'
import json
import os
import subprocess
from unittest.mock import Mock, patch

from test_desk import call, desk
from test_ready_leads import World, set_workers
from test_roles_decisions import SpawnBase



EVERYONE_RULES = ("Never execute a tool or script to see whether it loads, `--help` included: compile-check a copy.",
                  "Run no probe with the real HOME or on a live state file.",
                  "Never start a long-lived process through `hc exec`: use `systemd-run --user` or a real unit.",
                  "Read the clock (`date -u`) before writing a time.",
                  "In a script or a runner with its own PATH, use `grep -r`, not `rg`: "
                  "some hosts have rg only on an agent's own PATH.")
BUILDER_RULES = ("Send it its brief once and nothing after.",
                 "Before the first round, replay real data, not invented fixtures.",
                 "Before each push, run every suite the change touches.",
                 "After a second failed round, write in the PR the class of the finding and what you checked "
                 "beyond the reported case.",
                 "PASS needs hosted CI green, verify/review on the exact head and `desk merge --check` saying ready.",
                 "Deploy only a commit that is on main.")
VERIFIER_RULES = (
    "If you are stuck, tell the desk's lead, not the builder.",

    "If the diff touches a file under .github/workflows, check each changed line against the workflow-edit rule: "
    "the edit must change no functionality, make nothing less safe and unblock work. FAIL it, naming the line, "
    "if it does any of the 'less safe' things listed in the desk-ask skill's approval.md, or if no owner report "
    "exists for the push (an ask on the desk with the urgent reason acted that names this push); such an edit "
    "goes to the owner instead.")


class WorkerProtocol(SpawnBase, World):
    def setUp(self):
        super().setUp()
        self.term("t30", name="builder", desk=str(self.d), role="worker", space="Scratch")
        self.get("t30", created_ms=123)
        self.worker_row("t30", "builder")
        self.head = subprocess.check_output(["git", "-C", self.repo, "rev-parse", "HEAD"], text=True).strip()
        code, _, err = call("status", "add", "--section", "Now", "--desk", str(self.d), "--id", "build", "Build PR #7")
        self.assertEqual(code, 0, err)
        os.environ["HC_TERMINAL_ID"] = "t30"

    def verifier(self, *args):
        return self.spawn("--role", "worker", "--agent", "codex", "--name", "verify-build",
                          "--item", "build", "--head", self.head, *args, "Check PR #7")

    def test_builder_brief_owns_verification_and_reports_pass(self):
        code, _, err = self.spawn("--role", "worker", "--name", "other-build", "Build it")
        self.assertEqual(code, 0, err)
        brief = self.spawns()[0][-1]
        for phrase in ("--agent codex --name verify-", "desk wait", "never verify your own work",
                       "report --outcome pass|fail|blocked|done|declined|gate-75|zero-tests", "--went-wrong", "--worth-sharing", "3 failed rounds",
                       "Never merge, deploy or approve for the owner", "`timeout N`", "`while true`"):
            self.assertIn(phrase, brief)

    def test_builder_brief_carries_every_incident_rule_once(self):
        code, _, err = self.spawn("--role", "worker", "--name", "other-build", "Build it")
        self.assertEqual(code, 0, err)
        brief = self.spawns()[0][-1]
        for rule in EVERYONE_RULES + BUILDER_RULES:
            self.assertEqual(brief.count(rule), 1, rule)
        for rule in VERIFIER_RULES:
            self.assertNotIn(rule, brief)
        self.assertLess(brief.index(BUILDER_RULES[-1]), brief.index("\n\nTask: "))

    def test_verifier_brief_carries_its_subset_of_the_incident_rules(self):
        code, _, err = self.verifier()
        self.assertEqual(code, 0, err)
        brief = self.spawns()[0][-1]
        for rule in EVERYONE_RULES + VERIFIER_RULES:
            self.assertEqual(brief.count(rule), 1, rule)
        for rule in BUILDER_RULES:
            self.assertNotIn(rule, brief)
        self.assertLess(brief.index(VERIFIER_RULES[-1]), brief.index("\n\nTask: "))

    def test_verifier_reports_to_builder_with_no_write_role(self):
        code, _, err = self.verifier()
        self.assertEqual(code, 0, err)
        brief = self.spawns()[0][-1]
        self.assertIn("desk verdict build --verdict PASS", brief)
        self.assertIn("report --outcome pass|fail|blocked|done|declined|gate-75|zero-tests", brief)
        self.assertIn("sends it to your parent", brief)
        self.assertNotIn("hc send", brief)
        self.assertIn("Do not write code", brief)
        for sentence in ("Never run a production tool for real.", "A scratch config must fail closed.",
                         "Before using a tool in a test, check that it refuses a bad or missing config."):
            self.assertIn(sentence, brief)
        self.assertNotIn("never verify your own work", brief)
        self.assertNotIn("report to the lead at PASS", brief)

    def test_numeric_worker_limit_counts_the_builder(self):
        set_workers(self.d, 1)
        code, _, err = self.verifier("--worktree", "tooling/verify")
        self.assertEqual(code, 2)
        self.assertIn("the only slot is occupied by the builder", err)
        self.assertIn("report this decision to your lead instead of waiting", err)
        self.assertIn("do not verify your own work", err)
        self.assertFalse(self.spawns())
        self.assertFalse((self.d / "worktrees" / "tooling-verify").exists())

    def test_capacity_max_counts_existing_verifiers_too(self):
        set_workers(self.d, "capacity\nmax_workers: 2")
        self.term("t31", name="verify-other", desk=str(self.d), role="worker")
        self.worker_row("t31", "verify-other")
        code, _, err = self.verifier()
        self.assertEqual(code, 2)
        self.assertIn("wait for a worker slot", err)
        self.assertFalse(self.spawns())

    def test_builder_can_spawn_verifier_after_gate_workers_were_closed(self):
        set_workers(self.d, "capacity\nmax_workers: 2")
        for tid, name in (("t1bv", "gate-meeting-notes"), ("t1bw", "verify-gate-proto-d")):
            self.term(tid, name=name, desk=str(self.d), role="worker")
            self.get(tid, status={"state": "done"})
            self.worker_row(tid, name, desk.CLOSED)
        code, out, err = self.verifier("--wait-capacity")
        self.assertEqual(code, 0, err)
        self.assertIn("started Scratch / verify-build", out)
        self.assertTrue(desk.terminal_live("t1bv"))
        self.assertTrue(desk.terminal_live("t1bw"))

    def test_slots_require_both_open_worker_rows_and_active_terminals(self):
        set_workers(self.d, "capacity\nmax_workers: 2")
        for tid, name, state, section in (
            ("t31", "finished", "done", "Live sessions"),
            ("t32", "closed-row", "working", desk.CLOSED),
            ("t33", "untracked", "working", None),
            ("t34", "working", "working", "Live sessions"),
        ):
            self.term(tid, name=name, desk=str(self.d), role="worker")
            self.get(tid, status={"state": state})
            if section:
                self.worker_row(tid, name, section)
        for flags in ((), ("--wait-capacity",)):
            code, _, err = self.verifier(*flags)
            self.assertEqual(code, 2)
            self.assertIn("slots held by builder (t30), working (t34)", err)
            for tid in ("t31", "t32", "t33"):
                self.assertNotIn(tid, err)
        self.assertFalse(self.spawns())

    def test_capacity_max_one_also_needs_a_lead_decision(self):
        set_workers(self.d, "capacity\nmax_workers: 1")
        code, _, err = self.verifier()
        self.assertEqual(code, 2)
        self.assertIn("report this decision to your lead instead of waiting", err)
        self.assertFalse(self.spawns())

    def test_worker_verifier_must_use_codex(self):
        code, _, err = self.spawn("--role", "worker", "--agent", "claude", "--name", "verify-build", "Check the PR")
        self.assertEqual(code, 2)
        self.assertIn("--agent codex", err)
        self.assertFalse(self.spawns())

    def journal(self, cmd):
        path = self.d / desk.STATUS_JOURNAL
        return [r for r in map(json.loads, path.read_text().splitlines()) if r.get("cmd") == cmd]

    def claude_verifier(self, *args, name="verify-build-2", item="build"):
        return self.spawn("--role", "worker", "--agent", "claude", "--name", name,
                          "--item", item, "--head", self.head, *args, "Check PR #7")

    def declined(self):
        set_workers(self.d, 4)
        code, _, err = self.verifier()
        self.assertEqual(code, 0, err)
        return self.journal("verifier-start")[-1]

    def test_claude_verifier_without_a_decline_is_refused(self):
        self.declined()
        code, _, err = self.claude_verifier()
        self.assertEqual(code, 2)
        self.assertIn("--agent codex", err)
        self.assertIn("--after-decline", err)
        self.assertEqual(len(self.spawns()), 1)
        self.assertFalse(self.journal("verifier-fallback"))

    def test_claude_verifier_follows_a_declined_codex_verifier_and_is_logged(self):
        pin = self.declined()
        self.assertEqual(pin["agent"], "codex")
        code, out, err = self.claude_verifier("--after-decline", pin["terminal"])
        self.assertEqual(code, 0, err)
        self.assertIn(f"Claude verifier after the Codex verifier verify-build ({pin['terminal']}) declined on ^build", out)
        argv = self.spawns()[-1]
        self.assertEqual(argv[argv.index("--agent") + 1], "claude")
        self.assertIn("desk verdict build --verdict PASS", argv[-1])
        start = self.journal("verifier-start")[-1]
        self.assertEqual((start["name"], start["agent"], start["item"], start["head"]),
                         ("verify-build-2", "claude", "build", self.head))
        (log,) = self.journal("verifier-fallback")
        self.assertEqual({k: log[k] for k in ("name", "item", "head", "agent", "terminal", "attempt", "after_decline",
                                              "declined_name", "declined_head", "declined_attempt")},
                         {"name": "verify-build-2", "item": "build", "head": self.head, "agent": "claude",
                          "terminal": start["terminal"], "attempt": start["attempt"], "after_decline": pin["terminal"],
                          "declined_name": "verify-build", "declined_head": self.head,
                          "declined_attempt": pin["attempt"]})
        tid = start["terminal"].split("/")[1]
        self.assertEqual(self.labels(tid)["verify.after_decline"], pin["terminal"])
        self.assertEqual(desk.verifier_attempts(self.d)[start["attempt"]]["terminal"], start["terminal"])

    def test_after_decline_takes_a_bare_terminal_and_a_pin_from_before_agents_were_recorded(self):
        pin = self.declined()
        path = self.d / desk.STATUS_JOURNAL
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            row.pop("agent", None)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        code, _, err = self.claude_verifier("--after-decline", pin["terminal"].split("/")[1])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.journal("verifier-fallback")[0]["after_decline"], pin["terminal"])

    def refused(self, phrase, *args, **kw):
        before = len(self.spawns())
        code, _, err = self.claude_verifier(*args, **kw)
        self.assertEqual(code, 2)
        self.assertIn(phrase, err)
        self.assertEqual(len(self.spawns()), before)
        self.assertFalse(self.journal("verifier-fallback"))

    def test_after_decline_must_name_a_verifier_attempt_of_this_desk(self):
        self.declined()
        self.refused("no verifier attempt of this desk", "--after-decline", "t30")
        self.refused("no verifier attempt of this desk", "--after-decline", "elsewhere/t40")
        self.refused("names a terminal", "--after-decline", "verify-build")

    def test_after_decline_must_be_on_the_same_item(self):
        pin = self.declined()
        code, _, err = call("status", "add", "--section", "Now", "--desk", str(self.d), "--id", "other", "Other PR #8")
        self.assertEqual(code, 0, err)
        self.refused("was for ^build, not ^other", "--after-decline", pin["terminal"], item="other")

    def test_after_decline_refuses_a_verifier_that_gave_a_verdict(self):
        pin = self.declined()
        desk.verifier_event(self.d, pin, "verifier-verdict", 1, event="a" * 32, verdict="CHANGES", note="#7")
        self.refused("gave a verdict", "--after-decline", pin["terminal"])

    def test_after_decline_must_follow_codex_not_another_claude_verifier(self):
        pin = self.declined()
        code, _, err = self.claude_verifier("--after-decline", pin["terminal"])
        self.assertEqual(code, 0, err)
        claude = self.journal("verifier-start")[-1]
        before = len(self.spawns())
        code, _, err = self.claude_verifier("--after-decline", claude["terminal"], name="verify-build-3")
        self.assertEqual(code, 2)
        self.assertIn("not a Codex verify-* worker", err)
        self.assertEqual(len(self.spawns()), before)
        self.assertEqual(len(self.journal("verifier-fallback")), 1)

    def test_after_decline_is_only_for_a_claude_verifier(self):
        pin = self.declined()
        for argv in (("--role", "worker", "--agent", "codex", "--name", "verify-build-2", "--item", "build",
                      "--head", self.head),
                     ("--role", "worker", "--agent", "claude", "--name", "other-build", "--item", "build"),
                     ("--role", "worker", "--name", "verify-build-2", "--item", "build", "--head", self.head)):
            code, _, err = self.spawn(*argv, "--after-decline", pin["terminal"], "Check PR #7")
            self.assertEqual(code, 2)
            self.assertIn("--after-decline is for a verify-* worker with --agent claude", err)
        self.assertEqual(len(self.spawns()), 1)

    def test_configured_claude_cap_does_not_count_codex(self):
        set_workers(self.d, "capacity\nmax_claude_workers: 1\nclaude_workers_until: 2099-01-01T00:00:00Z")
        code, _, err = self.spawn("--role", "worker", "--name", "other-build", "Build it")
        self.assertEqual(code, 2)
        self.assertIn("max_claude_workers", err)
        code, _, err = self.verifier()
        self.assertEqual(code, 0, err)

    def test_temporary_claude_cap_expires(self):
        set_workers(self.d, "capacity\nmax_claude_workers: 1\nclaude_workers_until: 2000-01-01T00:00:00Z")
        code, _, err = self.spawn("--role", "worker", "--name", "other-build", "Build it")
        self.assertEqual(code, 0, err)

    def test_worker_verifier_waits_on_host_refusal_and_retries(self):
        actual = subprocess.run
        attempts = []
        def refuse_once(argv, **kw):
            if str(argv[0]).endswith("/herdr-spawn"):
                attempts.append(argv)
                if len(attempts) == 1:
                    return subprocess.CompletedProcess(argv, 75, "", "CPU pressure")
            return actual(argv, **kw)
        with patch.object(desk.subprocess, "run", side_effect=refuse_once), patch.object(desk, "spawn_queue_sleep"):
            code, out, err = self.verifier()
        self.assertEqual(code, 0, err)
        self.assertIn("desk slots held by builder (t30)", err)
        self.assertEqual(len(attempts), 2)
        self.assertIn("started Scratch / verify-build", out)

    def test_existing_lead_ticket_gets_the_host_slot_first(self):
        self.term("t32", name="tooling-lead", desk=str(self.d), role="lead")
        set_workers(self.d, "capacity")
        with desk.spawn_queue_lock(self.d) as path:
            desk.atomic_write(path, json.dumps([["lead-ticket", desk.time.time() + 60]]))

        def let_lead_go_first(delay):
            self.assertEqual(delay, desk.SPAWN_QUEUE_POLL)
            self.assertEqual(self.spawns(), [])
            tickets = json.loads(path.read_text())
            self.assertEqual(len(tickets), 2)
            self.assertEqual(tickets[0][0], "lead-ticket")
            desk.atomic_write(path, json.dumps(tickets[1:]))

        with patch.object(desk, "spawn_queue_sleep", side_effect=let_lead_go_first) as wait:
            code, out, err = self.verifier()
        wait.assert_called_once()
        self.assertEqual(code, 0, err)
        self.assertIn("started Scratch / verify-build", out)
        self.assertEqual(json.loads(path.read_text()), [])

    def test_lead_can_wait_in_the_same_fifo(self):
        self.term("t32", name="tooling-lead", desk=str(self.d), role="lead")
        os.environ["HC_TERMINAL_ID"] = "t32"
        actual = subprocess.run
        attempts = []

        def refuse_once(argv, **kw):
            if str(argv[0]).endswith("/herdr-spawn"):
                attempts.append(argv)
                if len(attempts) == 1:
                    return subprocess.CompletedProcess(argv, 75, "", "CPU pressure")
            return actual(argv, **kw)

        with patch.object(desk.subprocess, "run", side_effect=refuse_once), patch.object(desk, "spawn_queue_sleep"):
            code, _, err = self.spawn("--role", "worker", "--name", "other-build", "--wait-capacity", "Build it")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(attempts), 2)
        self.assertIn("--require-capacity", attempts[0])

    def test_does_not_retry_an_ambiguous_spawn_failure(self):
        actual = subprocess.run
        attempts = []

        def time_out(argv, **kw):
            if str(argv[0]).endswith("/herdr-spawn"):
                attempts.append(argv)
                return subprocess.CompletedProcess(argv, 124, "", "timed out")
            return actual(argv, **kw)

        with patch.object(desk.subprocess, "run", side_effect=time_out):
            code, _, err = self.verifier()
        self.assertEqual(code, 2)
        self.assertIn("exit 124", err)
        self.assertEqual(len(attempts), 1)

    def test_lead_keeps_decisions_and_checks_evidence(self):
        code, _, err = self.spawn("--role", "lead", "--name", "lead-protocol", "Plan it")
        self.assertEqual(code, 0, err)
        for text in (self.spawns()[0][-1], (self.d / "DESK.md").read_text(), desk.lead_verify_denial(self.d)):
            for phrase in ("priorities", "owner asks", "merge handoffs", "deploys", "root or security",
                           "watching that workers work"):
                self.assertIn(phrase, text)
