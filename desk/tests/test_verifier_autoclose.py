# Review source
'test verifier autoclose'
import ast
import inspect
import json
import os
import random
import re
import subprocess
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_ready_leads import World, set_workers
from test_roles_decisions import SpawnBase

MIN = 60_000


class VerifierLifecycle(SpawnBase, World):
    def setUp(self):
        super().setUp()
        resume = self.tmp / "bin" / "herdr-resume"
        resume.write_text("#!/bin/sh\nexit 99\n")
        resume.chmod(0o755)
        self.clock = NOW
        self.head = subprocess.check_output(["git", "-C", self.repo, "rev-parse", "HEAD"], text=True).strip()
        self.term("t30", name="builder", role="worker", desk=str(self.d))
        self.worker_row("t30", "builder")
        self.term("t31", name="lead", role="lead", desk=str(self.d))
        self.get("t30", created_ms=NOW - MIN)
        self.get("t31", status={"state": "idle"}, status_ms=NOW - 10 * MIN)
        code, _, err = call("status", "add", "--section", "Now", "--desk", str(self.d), "--id", "build", "Build PR #7")
        self.assertEqual(code, 0, err)
        self.registry = self.tmp / "registry.json"
        self.registry.write_text(json.dumps({"desks": [{"path": str(self.d), "machine": "hub-node"}]}))

    def spawn_verifier(self, name="verify-build", head=None):
        os.environ["HC_TERMINAL_ID"] = "t30"
        code, out, err = self.spawn("--role", "worker", "--agent", "codex", "--name", name,
                                    "--item", "^build", "--head", head or self.head, "Check PR #7")
        self.assertEqual(code, 0, err)
        tid = re.search(rf"\({re.escape(desk.machine_name())}/(t\w+)\)", out)[1]
        self.get(tid, pid=4242, status={"state": "idle"}, status_ms=self.clock, draft=False)
        return tid

    def verdict(self, tid, verdict="PASS"):
        self.cd(self.repo)
        os.environ["HC_TERMINAL_ID"] = tid
        with patch.object(desk, "process_ancestors", return_value=[4242]), patch.object(desk, "now_ms", return_value=self.clock):

            return call("verdict", "^build", "--verdict", verdict, "--note", "#7 42 tests",
                        *(("--repo", "sample") if verdict == "PASS" else ()))

    def prompt(self, message, tid="t30", now=NOW + MIN):
        os.environ["HC_TERMINAL_ID"] = tid
        with patch.object(desk, "agent_ancestors", return_value=1), patch.object(desk, "now_ms", return_value=now):
            self.assertEqual(call("hook", "prompt", stdin=json.dumps(
                {"prompt": message, "cwd": str(self.d), "session_id": "parent"}))[0], 0)

    def watch(self, now):
        os.environ.pop("HC_TERMINAL_ID", None)
        with patch.object(desk, "now_ms", return_value=now):
            code, _, err = call("watch", "--registry", str(self.registry), "--out", str(self.tmp / "hq"))
        self.assertEqual(code, 0, err)

    def done(self, item="build", now=NOW + 10 * MIN):
        with patch.object(desk, "now_ms", return_value=now):
            code, out, err = call("status", "done", item, "--desk", str(self.d))
        self.assertEqual(code, 0, err)
        return out

    def assert_live(self, tid, expected=True):
        self.assertEqual(desk.terminal_live(tid), expected, tid)

    def test_spawn_requires_pin_and_does_not_repin_an_existing_terminal(self):
        os.environ["HC_TERMINAL_ID"] = "t30"
        args = ("--role", "worker", "--agent", "codex", "--name", "verify-build")
        self.assertEqual(self.spawn(*args, "Check PR #7")[0], 2)
        self.assertFalse(self.spawns())
        tid = self.spawn_verifier()
        code, out, err = self.spawn(*args, "--item", "build", "--head", self.head, "Check PR #7")
        self.assertEqual(code, 0, err)
        self.assertIn("already running", out)
        self.assertEqual(self.spawn(*args, "--item", "build", "--head", "a" * 40, "Check PR #7")[0], 2)
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(self.verdict(tid)[0], 0)

    def test_done_before_verdict_and_sent_without_receipt_do_not_close(self):
        tid = self.spawn_verifier()
        self.assertIn("no verdict", self.done())
        self.assert_live(tid)
        self.assertEqual(self.verdict(tid)[0], 0)
        self.assertIn("has not receipted", self.done())
        self.assert_live(tid)
        self.watch(NOW + 10 * MIN)
        self.assert_live(tid)

    def test_closing_reported_verifier_row_still_requires_pinned_receipt(self):
        tid = self.spawn_verifier()
        self.get(tid, parent="t30", status={"state": "done"})
        self.assertEqual(self.verdict(tid)[0], 0)
        message = self.sends()[-1]["text"]
        code, _, err = call("report", "--outcome", "pass", "--summary", "Checked PR #7",
                            "--went-wrong", "none", "--worth-sharing", "none",
                            "--pr", "7", "--sha", self.head, "--counts", "42 tests")
        self.assertEqual(code, 0, err)
        row = f"verify-build-{tid}"
        self.assertIn("has not receipted", self.done(row))
        self.assert_live(tid)
        self.prompt(message)
        self.assertIn(f"`hc kill {tid}`", self.done(row))
        self.assert_live(tid)

    def test_done_keeps_committed_success_when_verifier_listing_fails(self):
        self.spawn_verifier()
        self.cd(self.d)
        (self.world / "refuse_ls").write_text("daemon unavailable")
        code, out, err = call("status", "done", "build", "--desk", str(self.d))
        self.assertEqual(desk.parse_status((self.d / "STATUS.md").read_text()).find("build")[0], desk.CLOSED)
        self.assertEqual(code, 0, err)
        self.assertIn("moved `build`", out)
        self.assertIn("reconciliation unavailable: hc ls failed: daemon unavailable", err)

    def test_done_does_not_list_herdr_for_an_unrelated_verifier_pin(self):
        self.spawn_verifier()
        self.cd(self.d)
        self.assertEqual(call("status", "add", "--section", "Now", "--id", "other", "Unrelated work")[0], 0)
        log = self.world / "calls.log"
        before = len(log.read_text().splitlines())
        out = self.done("other")
        self.assertIn("moved `other`", out)
        self.assertFalse(any(line.startswith("ls ") for line in log.read_text().splitlines()[before:]))

    def test_malformed_rows_and_receipts_for_another_head_cannot_finish(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        path = self.d / desk.STATUS_JOURNAL
        verdict = next(r for r in map(json.loads, path.read_text().splitlines())
                       if r.get("cmd") == "verifier-verdict")
        wrong_head = dict(verdict, cmd="verifier-receipt", parent="hub-node/t30", head="a" * 40)
        good_shape = dict(wrong_head, head=self.head)
        rng = random.Random(0b1011)
        with path.open("a") as journal:
            journal.write("[unclosed JSON\n")
            for row in (wrong_head, dict(good_shape, event="f" * 32), dict(good_shape, parent="hub-node/t31")):
                journal.write(json.dumps(row) + "\n")
            for _ in range(100):
                field = rng.choice(["cmd", "attempt", "item", "head", "terminal", "event", "parent", "at_ms"])
                row = dict(good_shape, **{field: rng.choice([None, [], {}, False, 1.5])})
                journal.write(json.dumps(row) + "\n")
        self.assertIn("has not receipted", self.done())
        self.assert_live(tid)
        self.prompt(self.sends()[0]["text"])
        self.assertIn(f"`hc kill {tid}`", self.done())

    def test_verdict_from_other_head_is_refused(self):
        tid = self.spawn_verifier(head="a" * 40)
        code, _, err = self.verdict(tid)
        self.assertEqual(code, 2)
        self.assertIn("pinned head", err)
        self.assertFalse(self.sends())
        self.assertIn("no verdict", self.done())
        self.assert_live(tid)

    def test_receipt_is_for_the_parent_and_exact_verdict_and_done_reevaluates_idle(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        message = self.sends()[-1]["text"]
        self.prompt(message, tid="t31")
        self.prompt(message.replace(self.head, "a" * 40))
        self.assertIn("has not receipted", self.done())
        self.prompt(f'<hc from="{tid} verifier" reach="reply">{message}</hc>')
        self.assertIn("under 10 min", self.done(now=NOW + 10 * MIN - 1))
        self.assert_live(tid)
        self.assertIn(f"`hc kill {tid}`", self.done())
        self.assert_live(tid)
        self.watch(NOW + 10 * MIN)
        self.assert_live(tid, False)

    def test_watch_retries_delivery_then_escalates_at_30_minutes(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid, "CHANGES")[0], 0)
        message = self.sends()[-1]["text"]
        self.watch(NOW + 29 * MIN)
        self.assertIn({"target": "t30", "text": message}, self.sends()[1:])
        self.assertFalse(any(s["target"] == "t31" for s in self.sends()))
        self.watch(NOW + 30 * MIN)
        self.assertTrue(any(s["target"] == "t31" and "has not receipted" in s["text"] for s in self.sends()))
        self.assert_live(tid)
        os.environ["HC_TERMINAL_ID"] = "t30"
        self.assertEqual(call("wait", "--on", tid, "--for", "verdict")[0], 0)
        self.prompt(message, now=NOW + 31 * MIN)
        self.assertNotIn("waiting-on", self.labels_of("t30"))
        self.watch(NOW + 32 * MIN)
        self.assert_live(tid, False)

    def test_unreceipted_verdict_is_retried_even_if_verifier_exits(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        message = self.sends()[-1]["text"]
        self.term(tid, state="exited")
        self.watch(NOW + 29 * MIN)
        self.assertIn({"target": "t30", "text": message}, self.sends()[1:])
        self.watch(NOW + 30 * MIN)
        self.assertTrue(any(s["target"] == "t31" and "has not receipted" in s["text"] for s in self.sends()))
        self.prompt(message, now=NOW + 31 * MIN)
        deliveries = self.sends()
        self.watch(NOW + 40 * MIN)
        self.assertEqual(self.sends(), deliveries)

    def remote_attempt(self, receipted):
        machine = "model-node"
        self.clock = desk.now_ms() - 35 * MIN
        with patch.dict(os.environ, {"DESK_MACHINE": machine}):
            tid = self.spawn_verifier()
            self.assertEqual(self.verdict(tid)[0], 0)
            message = self.sends()[-1]["text"]
            if receipted:
                self.prompt(message, now=self.clock + MIN)
            else:
                self.term(tid, state="exited")

        ls = self.world / "ls.json"
        listed = json.loads(ls.read_text())
        for t in listed["terminals"]:
            bare = t["address"]
            t["address"] = f"{machine}/{bare}"
            (self.world / "get" / f"{bare}.json").rename(self.world / "get" / f"{machine}_{bare}.json")
        ls.write_text(json.dumps(listed))
        labels = self.world / "labels.json"
        labels.write_text(json.dumps({f"{machine}/{k}": v for k, v in json.loads(labels.read_text()).items()}))
        self.registry.write_text(json.dumps({"desks": [{"path": str(self.d), "machine": machine}]}))
        return f"{machine}/{tid}", message

    def test_hq_watch_closes_the_receipted_verifier_on_the_remote_host(self):
        address, _ = self.remote_attempt(receipted=True)
        self.term(address.split("/")[1], name="unrelated-local", role="worker", desk=str(self.d))
        self.assert_live(address)
        with patch.object(desk, "REMOTE_DESK", desk.__file__):
            self.watch(self.clock + 35 * MIN)
        self.assert_live(address, False)
        self.assert_live(address.split("/")[1])

    def test_hq_watch_retries_and_escalates_an_exited_remote_verifier(self):
        address, message = self.remote_attempt(receipted=False)
        with patch.object(desk, "REMOTE_DESK", desk.__file__):
            self.watch(self.clock + 35 * MIN)
        self.assertIn({"target": "model-node/t30", "text": message}, self.sends())
        self.assertTrue(any(s["target"] == "model-node/t31" and address in s["text"]
                            and "has not receipted" in s["text"] for s in self.sends()))

    def test_degraded_verifier_host_cannot_spend_the_watch_deadline(self):
        slow = [{"path": str(self.tmp / f"demo-desk-{i}"), "machine": "model-node"} for i in range(8)]
        healthy = {"path": str(self.tmp / "sample-desk"), "machine": "zz-sample"}
        self.registry.write_text(json.dumps({"desks": [*slow, healthy]}))
        calls = []
        elapsed = 0
        deliver = desk.deliver_answers
        master = desk.master
        write = desk.write_json
        run = desk.run

        def track_delivery(*args, **kwargs):
            calls.append("deliver")
            return deliver(*args, **kwargs)

        def track_master(*args, **kwargs):
            nonlocal elapsed
            calls.append("master")
            result = master(*args, **kwargs)
            elapsed += 218
            return result

        def track_write(path, data):
            if path.name == desk.WATCH_STATE:
                calls.append("state")
            write(path, data)

        def remote(argv, timeout=90):
            nonlocal elapsed
            if "verifier-reconcile" not in argv:
                return run(argv, timeout=timeout)
            host = argv[argv.index("--on") + 1]
            desks = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--desk"]
            calls.append((host, desks, timeout))
            if host == "model-node":
                elapsed += timeout
                raise subprocess.TimeoutExpired(argv, timeout)
            return subprocess.CompletedProcess(argv, 0, "[]", "")

        with patch.multiple(desk, deliver_answers=track_delivery, master=track_master,
                            write_json=track_write, run=remote), patch.object(
                                desk.time, "monotonic", side_effect=lambda: elapsed):
            self.watch(NOW)
        self.assertEqual(calls[:3], ["deliver", "master", "state"])
        attempted = calls[3:]
        self.assertEqual([(host, paths) for host, paths, _ in attempted],
                         [("model-node", [e["path"] for e in slow]), ("zz-sample", [healthy["path"]])])
        self.assertLessEqual(sum(timeout for _, _, timeout in attempted), 12)

    def test_remote_cli_charges_transport_time_to_the_same_watch_deadline(self):
        address, _ = self.remote_attempt(receipted=True)
        wall_ns = desk.time.time_ns()
        capture = self.tmp / "remote-hc-timeouts"
        logs = []
        master = desk.master
        original_runner = desk.DESK_RUNNER
        elapsed = 0

        def late_master(*args, **kwargs):
            nonlocal elapsed
            result = master(*args, **kwargs)
            elapsed = 218
            return result

        for delay in (11, 13):
            with self.subTest(delay=delay):
                elapsed = 0
                logs.clear()
                remote_entry = f"""
import runpy, subprocess, sys, time
from pathlib import Path
if sys.argv[2] != 'verifier-reconcile':
    exec({original_runner!r})
else:
    real_main = runpy.run_path(sys.argv[1])['main']
    time.time_ns = lambda: {wall_ns + delay * 1_000_000_000}

    def slow_hc(argv, timeout):
        if argv[:2] != ['hc', 'ls']:
            raise AssertionError(argv)
        with Path({str(capture)!r}).open('a') as trace:
            print(timeout, file=trace)
        raise subprocess.TimeoutExpired(argv, timeout)

    real_main.__globals__['run'] = slow_hc
    sys.exit(real_main(sys.argv[2:]))
"""
                with patch.multiple(desk, master=late_master, REMOTE_DESK=desk.__file__,
                                    DESK_RUNNER=remote_entry, watch_log=logs.append), patch.multiple(
                        desk.time, monotonic=lambda: elapsed, time_ns=lambda: wall_ns):
                    self.watch(self.clock + 35 * MIN)
                (granted,) = [float(line) for line in capture.read_text().splitlines()]
                self.assertGreater(granted, 0)
                self.assertLessEqual(granted, 1)
                if delay == 13:
                    self.assertTrue(any("reconciliation deferred" in line and "budget exhausted" in line
                                        for line in logs))
                self.assert_live(address)

    def test_watch_local_list_cannot_run_past_the_remaining_deadline(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        self.prompt(self.sends()[-1]["text"])
        elapsed = 0
        written = False
        timeouts = []
        master, write, run = desk.master, desk.write_json, desk.run

        def late_master(*args, **kwargs):
            nonlocal elapsed
            result = master(*args, **kwargs)
            elapsed = 229
            return result

        def record_state(path, value):
            nonlocal written
            result = write(path, value)
            if path.name == desk.WATCH_STATE:
                written = True
            return result

        def slow_hc(argv, timeout=90):
            nonlocal elapsed
            if not written:
                return run(argv, timeout=timeout)
            self.assertEqual(argv[:2], ["hc", "ls"])
            timeouts.append(timeout)
            elapsed += timeout
            raise subprocess.TimeoutExpired(argv, timeout)

        with patch.multiple(desk, master=late_master, write_json=record_state, run=slow_hc), patch.object(
                desk.time, "monotonic", side_effect=lambda: elapsed):
            self.watch(NOW + 10 * MIN)
        self.assertTrue(written)
        self.assertEqual(timeouts, [1])
        self.assertEqual(elapsed, 230)
        self.assert_live(tid)

    def test_runner_uses_own_cap_then_remaining_time_then_refuses(self):
        runner = desk.VerifierSubprocesses(deadline=105)
        with patch.object(desk.time, "monotonic", side_effect=[100, 104, 105]), patch.object(desk, "run") as run:
            runner(["hc", "get", "t30"], timeout=2)
            runner(["hc", "ls"], timeout=30)
            with self.assertRaises(desk.VerifierDeadline):
                runner(["hc", "kill", "t30"], timeout=30)
        self.assertEqual([(c.args[0][1], c.kwargs["timeout"]) for c in run.call_args_list],
                         [("get", 2), ("ls", 1)])

    def test_only_the_deadline_runner_can_launch_reconciliation_processes(self):
        routing = {
            desk.verifier_watch: {"machine_json"},
            desk.verifier_watch_here: set(),
            desk.verifier_pass: {"local_terminals", "terminal_info", "nudge_lead"},
            desk.verifier_scratch_notes: {"nudge_lead"},
            desk.verifier_parent: {"terminal_info"},
            desk.verifier_close: {"terminal_info"},
            desk.verifier_send: set(),
        }
        adapters = {
            desk.nudge_lead: {"desk_leads", "local_terminals", "newest"},
            desk.desk_leads: {"local_terminals"},
            desk.newest: {"terminal_info"},
            desk.machine_json: set(),
            desk.local_terminals: set(),
            desk.terminal_info: set(),
        }
        launchers = set().union(*routing.values(), *adapters.values())
        for fn, forwarded in (routing | adapters).items():
            with self.subTest(fn=fn.__name__):
                seen = set()
                source = ast.parse(inspect.getsource(fn))
                for call in (n for n in ast.walk(source) if isinstance(n, ast.Call)):
                    target = ast.unparse(call.func)
                    self.assertNotIn(target, {"run", "Popen", "system", "machine_json", *launchers} - forwarded)
                    self.assertFalse(target.startswith(("subprocess.", "os.exec", "os.spawn", "os.system")))
                    if target in forwarded:
                        seen.add(target)
                        expected = "processes" if fn in routing else "run_process"
                        self.assertIn(("run_process", expected), [(arg.arg, ast.unparse(arg.value)) for arg in call.keywords])
                self.assertEqual(seen, forwarded)

    def test_close_rechecks_the_terminal_and_refuses_a_live_turn(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        self.prompt(self.sends()[-1]["text"])
        lookup = desk.terminal_info
        calls = 0

        def wake_up(addr, *, run_process=None):
            nonlocal calls
            if addr == tid:
                calls += 1
                if calls == 2:
                    self.get(tid, status={"state": "working"}, status_ms=NOW + 10 * MIN)
            return lookup(addr, run_process=run_process)

        with patch.object(desk, "terminal_info", side_effect=wake_up):
            self.assertIn("not at its prompt", self.done())
        self.assert_live(tid)

    def test_both_entrypoints_obey_the_same_close_check(self):
        tid = self.spawn_verifier()
        self.assertEqual(self.verdict(tid)[0], 0)
        self.prompt(self.sends()[-1]["text"])
        with patch.object(desk, "verifier_close_reason", return_value="synthetic gate refusal") as gate:
            self.assertIn("synthetic gate refusal", self.done())
            self.watch(NOW + 10 * MIN)
            self.assertGreaterEqual(gate.call_count, 2)
        self.assert_live(tid)
        self.watch(NOW + 11 * MIN)
        self.assert_live(tid, False)

    def test_twelve_receipted_verifiers_free_capacity_without_touching_other_roles(self):
        set_workers(self.d, "capacity\nmax_workers: 13")
        verifiers = [self.spawn_verifier(f"verify-b{i}") for i in range(12)]
        self.term("t32", name="verify-unpinned", role="worker", desk=str(self.d))
        for tid in verifiers:
            self.assertEqual(self.verdict(tid)[0], 0)
            self.prompt(self.sends()[-1]["text"])
        code, _, err = self.spawn("--role", "worker", "--name", "next-build", "Build PR #8")
        self.assertEqual(code, 2, err)
        for tid in ("t30", "t31", "t32"):
            self.get(tid, status={"state": "idle"}, status_ms=NOW)
        self.watch(NOW + 10 * MIN)
        for tid in verifiers:
            self.assert_live(tid, False)
        for tid in ("t30", "t31", "t32"):
            self.assert_live(tid)
        code, _, err = self.spawn("--role", "worker", "--name", "next-build", "Build PR #8")
        self.assertEqual(code, 0, err)
