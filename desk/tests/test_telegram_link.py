# Review source
'test telegram link'
import contextlib
import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from unittest import mock

from test_desk import TmpCase, call, desk

STUB = """import json, os, sys, time
from pathlib import Path
world = Path(os.environ["FAKE_HC"])
with open(world / "telegram.jsonl", "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "terminal_env": os.environ.get("HC_TERMINAL_ID")}) + "\\n")
mode = (world / "tg_mode").read_text().strip() if (world / "tg_mode").exists() else ""
if mode == "hang":
    time.sleep(10)
if mode == "fail":
    sys.exit("Error: herdr_telegram.py: error: unrecognized arguments: --terminal t1")
print(json.dumps({"lead": True, "topic": "lead"}))
"""











SYSTEMD_RUN = """import json, os, subprocess, sys, time
from pathlib import Path
world = Path(os.environ["FAKE_HC"])
args = sys.argv[1:]
with open(world / "systemd-run.jsonl", "a") as f:
    f.write(json.dumps(args) + "\\n")
mode = (world / "sdrun_mode").read_text().split() if (world / "sdrun_mode").exists() else []
if "nobus" in mode:
    sys.exit("Failed to connect to bus: No medium found")
if "refuse" in mode:
    sys.exit("Failed to start transient service unit: Access denied")
if "slow" in mode:
    time.sleep(30)
unit = next(a.split("=", 1)[1] for a in args if a.startswith("--unit="))
table = world / "units.json"
units = json.loads(table.read_text()) if table.exists() else {}
if units.get(unit) == "active":
    sys.exit(f"Failed to start transient service unit: Unit {unit}.service was already loaded or has a fragment file.")
units[unit] = "active"
table.write_text(json.dumps(units))
env = dict(os.environ, PATH=next(a.split("=", 2)[2] for a in args if a.startswith("--setenv=PATH=")))
subprocess.Popen(args[args.index("--") + 1:], env=env, stdin=subprocess.DEVNULL, start_new_session=True)
if "lostreply" in mode:
    sys.exit("Failed to start transient service unit: Connection timed out")
if "hang" in mode:
    time.sleep(30)
"""

SYSTEMCTL = """import json, os, sys, time
from pathlib import Path
world = Path(os.environ["FAKE_HC"])
mode = (world / "sdrun_mode").read_text().split() if (world / "sdrun_mode").exists() else []
if "nobus" in mode:
    sys.exit("Failed to connect to bus: No medium found")
if "slowctl" in mode or "slow" in mode:
    time.sleep(30)
assert sys.argv[1:3] == ["--user", "is-active"], sys.argv
table = world / "units.json"
units = json.loads(table.read_text()) if table.exists() else {}
state = units.get(sys.argv[3].removesuffix(".service"), "inactive")
print(state)
sys.exit(0 if state == "active" else 3)
"""


class LeadLinkTest(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.d = self.tmp / "desks" / "scratch" / "throwaway"
        call("init", str(self.d), "--space", "Scratch", "--title", "throwaway")
        self.tgbin = self.tmp / "tgbin"
        self.tgbin.mkdir()
        stub = self.tgbin / "herdr-telegram"
        stub.write_text(f"#!{sys.executable}\n" + STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        self.role("t1", "lead")
        patcher = mock.patch.object(desk, "agent_ancestors", return_value=1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def role(self, tid, role):
        path = self.world / "labels.json"
        labels = json.loads(path.read_text()) if path.exists() else {}
        labels.setdefault(tid, {})["role"] = role
        path.write_text(json.dumps(labels))

    def hook(self, source="startup", path=None, tid="t1"):
        env = {"HC_TERMINAL_ID": tid, "PATH": str(self.tgbin) if path is None else path, "FAKE_HC": str(self.world)}
        stdin = io.StringIO(json.dumps({"session_id": "s1", "cwd": str(self.d), "source": source}))
        out = io.StringIO()
        t0 = time.monotonic()
        code = desk.session_start_hook(stdin, out, env)
        self.assertEqual(code, 0)
        self.assertIn("SessionStart", out.getvalue())
        self.assertNotIn("herdr-telegram", out.getvalue())
        self.assertNotIn("telegram-link", out.getvalue())
        return time.monotonic() - t0

    def calls(self, wait=True):
        path = self.world / "telegram.jsonl"
        deadline = time.monotonic() + (5 if wait else 0)
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def log(self):
        f = desk.STATE_DIR / "hook.log"
        return f.read_text() if f.exists() else ""

    def test_a_lead_start_runs_link_lead_for_its_own_terminal(self):
        self.hook()
        self.assertEqual([c["argv"] for c in self.calls()], [["link", "--lead", "--terminal", "t1"]])
        self.assertIn("telegram-link started", self.log())

    def test_a_pending_lead_is_linked_by_its_proof_not_at_start(self):
        path = self.world / "labels.json"
        labels = json.loads(path.read_text())
        labels["t1"]["lead_proof"] = "pending"
        path.write_text(json.dumps(labels))
        self.hook()
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("telegram-link skipped: lead_proof=pending (its proof links it)", self.log())
        with mock.patch.dict(desk.os.environ, {"PATH": f"{self.tgbin}:{desk.os.environ.get('PATH', '')}"}):
            lines = desk.mark_lead_proven(self.d, "t1")
        self.assertIn("labelled t1 lead_proof=ok", lines)
        self.assertTrue(any(l.startswith("telegram-link started") for l in lines), lines)
        self.assertEqual([c["argv"] for c in self.calls()], [["link", "--lead", "--terminal", "t1"]])

    def test_a_worker_does_nothing(self):
        self.role("t1", "worker")
        self.hook()
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("telegram-link skipped: not a lead", self.log())

    def test_a_nested_agent_does_nothing(self):
        with mock.patch.object(desk, "agent_ancestors", return_value=2):
            self.hook()
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("telegram-link skipped: 2 agent processes above the hook", self.log())

    def test_compaction_does_not_link_again(self):
        self.hook()
        self.calls()
        (self.world / "telegram.jsonl").unlink()
        self.hook(source="compact")
        self.assertEqual(self.calls(wait=False), [])

    def test_a_renewal_in_progress_leaves_the_topic_to_desk_renew(self):
        (desk.STATE_DIR).mkdir(parents=True, exist_ok=True)
        (desk.STATE_DIR / desk.RENEW_STATE).write_text(json.dumps(
            {"pending": self.pending(self.d, "t1"), "desks": {}}))
        self.role("t41", "lead")
        self.hook(tid="t41")
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("renewal of this desk's lead is in progress", self.log())

    def test_an_unreadable_renewal_state_leaves_the_topic_alone(self):

        (desk.STATE_DIR).mkdir(parents=True, exist_ok=True)
        self.role("t41", "lead")
        for bad in ("{nope", "[]", json.dumps({"pending": {"desk": str(self.d)}, "desks": {}}),
                    json.dumps({"pending": None, "desks": None})):
            (desk.STATE_DIR / desk.RENEW_STATE).write_text(bad)
            self.assertTrue(desk.renewal_pending(self.d), bad)
            self.hook(tid="t41")
            self.assertEqual(self.calls(wait=False), [], bad)
        (desk.STATE_DIR / desk.RENEW_STATE).write_text(json.dumps({"pending": None, "desks": {}}))
        self.assertFalse(desk.renewal_pending(self.d))
        (desk.STATE_DIR / desk.RENEW_STATE).unlink()
        self.assertFalse(desk.renewal_pending(self.d), "no state file: no renewal")

    def test_a_state_root_that_is_a_file_holds_the_link_and_says_so(self):

        self.prove()
        desk.STATE_DIR.parent.mkdir(parents=True, exist_ok=True)
        desk.STATE_DIR.write_text("in the way")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.hook()
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("desk: telegram-link held: ", err.getvalue())
        self.assertIn("cannot read the renewal state (NotADirectoryError", err.getvalue())
        self.assertIn("terminal t1 is not linked; not recorded either", err.getvalue())

    @staticmethod
    def pending(where, old):

        return {"desk": str(where), "old": old, "old_ref": f"Scratch / lead (hub-node/{old})", "name": "lead-renew",
                "space": "Scratch", "why": "72 h old", "started_ms": 1, "old_turn": 3, "old_status_ms": 1,
                "old_live_id": None, "old_box": None, "new": "t41", "new_ids": ["lead-renew-t41", "renewal-t41"]}

    def test_a_renewal_elsewhere_does_not_stop_the_link(self):
        (desk.STATE_DIR).mkdir(parents=True, exist_ok=True)
        (desk.STATE_DIR / desk.RENEW_STATE).write_text(json.dumps(
            {"pending": self.pending(self.tmp / "desks" / "other", "t9"), "desks": {}}))
        self.hook()
        self.assertEqual(len(self.calls()), 1)

    def test_missing_command_is_skipped(self):
        took = self.hook(path=str(self.tmp / "empty"))
        self.assertLess(took, 2)
        self.assertIn("telegram-link skipped: no herdr-telegram", self.log())

    def test_a_hanging_command_does_not_hold_the_hook(self):
        (self.world / "tg_mode").write_text("hang")
        took = self.hook()
        self.assertLess(took, 2)
        self.assertEqual(len(self.calls()), 1)

    def test_a_failing_command_goes_to_the_hook_log_only(self):
        (self.world / "tg_mode").write_text("fail")
        took = self.hook()
        self.assertLess(took, 2)
        self.calls()
        deadline = time.monotonic() + 5
        while "unrecognized arguments" not in self.log() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("unrecognized arguments: --terminal", self.log())

    def fake_systemd_run(self, mode=""):
        env = {}
        for name, src, var in (("systemd-run", SYSTEMD_RUN, desk.SYSTEMD_RUN), ("systemctl", SYSTEMCTL, desk.SYSTEMCTL)):
            exe = self.tmp / "sdbin" / name
            exe.parent.mkdir(exist_ok=True)
            exe.write_text(f"#!{sys.executable}\n" + src)
            exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
            env[var] = str(exe)
        if mode:
            (self.world / "sdrun_mode").write_text(mode)
        patcher = mock.patch.dict("os.environ", env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def units(self):
        path = self.world / "systemd-run.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def sends(self):
        path = self.world / "sends.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def links_after_settling(self):

        self.calls()
        time.sleep(0.5)
        return [c["argv"] for c in self.calls(wait=False)]

    def test_the_link_runs_in_its_own_user_unit_where_systemd_run_exists(self):


        self.fake_systemd_run()
        self.hook()
        self.assertEqual([c["argv"] for c in self.calls()], [["link", "--lead", "--terminal", "t1"]])
        [argv] = self.units()
        log = desk.STATE_DIR / "hook.log"
        self.assertEqual(argv[:4], ["--user", "--collect", "--quiet", "--unit=desk-telegram-link-t1"])
        self.assertIn(f"--setenv=PATH={self.tgbin}", argv)
        self.assertIn(f"--property=StandardOutput=append:{log}", argv)
        self.assertIn(f"--property=StandardError=append:{log}", argv)
        self.assertEqual(argv[argv.index("--") + 1:], [str(self.tgbin / "herdr-telegram"), "link", "--lead", "--terminal", "t1"])
        self.assertIn("telegram-link started unit=desk-telegram-link-t1 terminal=t1", self.log())

    def test_a_repeat_while_the_link_runs_keeps_the_one_link(self):
        self.fake_systemd_run()
        self.hook()
        self.hook()
        self.assertEqual(self.links_after_settling(), [["link", "--lead", "--terminal", "t1"]])
        self.assertEqual(len(self.units()), 2)
        self.assertIn("telegram-link already running unit=desk-telegram-link-t1 state=active terminal=t1", self.log())
        self.assertEqual(self.sends(), [])

    def test_a_lost_reply_after_the_unit_started_runs_exactly_one_link(self):


        self.fake_systemd_run("lostreply")
        self.hook()
        self.assertEqual(self.links_after_settling(), [["link", "--lead", "--terminal", "t1"]])
        self.assertIn("telegram-link already running unit=desk-telegram-link-t1 state=active terminal=t1 "
                      "(systemd-run said: Failed to start transient service unit: Connection timed out)", self.log())
        self.assertNotIn("pid=", self.log())
        self.assertEqual(self.sends(), [])

    def test_a_systemd_run_that_times_out_after_starting_runs_exactly_one_link(self):

        self.fake_systemd_run("hang")
        self.assertLess(self.hook(), desk.HOOK_DEADLINE)
        self.assertEqual(self.links_after_settling(), [["link", "--lead", "--terminal", "t1"]])
        self.assertIn("telegram-link already running unit=desk-telegram-link-t1 state=active terminal=t1 "
                      "(systemd-run said: TimeoutExpired:", self.log())
        self.assertNotIn("pid=", self.log())

    def prove(self, tid="t1"):

        path = self.world / "labels.json"
        labels = json.loads(path.read_text())
        labels[tid].update({"lead_proof": "ok", "desk": str(self.d)})
        path.write_text(json.dumps(labels))
        (self.world / "get").mkdir(exist_ok=True)
        (self.world / "get" / f"{tid}.json").write_text(json.dumps({"id": tid, "state": "live"}))
        (self.world / "ls.json").write_text(json.dumps({"terminals": [{"address": tid, "state": "live"}]}))

    def test_a_refused_unit_is_reported_and_the_lead_told(self):


        self.fake_systemd_run("refuse")
        self.hook()
        self.assertEqual(self.calls(wait=False), [])
        time.sleep(0.3)
        self.assertEqual(self.calls(wait=False), [])
        self.assertIn("telegram-link refused: systemd-run could not start desk-telegram-link-t1 "
                      "(Failed to start transient service unit: Access denied) and the unit is inactive; "
                      "no link started", self.log())
        self.assertIn("; told the lead", self.log())
        [sent] = self.sends()
        self.assertEqual(sent["target"], "t1")
        self.assertTrue(sent["text"].startswith(f"{desk.WATCH_MARK} telegram-link refused:"), sent["text"])
        self.assertEqual(desk.prompt_sender(sent["text"]), "desk watch")

    def test_without_a_user_manager_the_outcome_is_unknown_not_none_started(self):

        self.fake_systemd_run("nobus")
        self.hook()
        self.assertIn("telegram-link unknown: systemd-run did not confirm desk-telegram-link-t1 "
                      "(Failed to connect to bus: No medium found) and its state could not be read; "
                      "a link may or may not run for terminal t1: check with "
                      "`systemctl --user status desk-telegram-link-t1.service`", self.log())
        self.assertNotIn("no link started", self.log())
        [sent] = self.sends()
        self.assertIn("`systemctl --user status desk-telegram-link-t1.service`", sent["text"])
        self.assertNotIn("no link started", sent["text"])

    def test_a_lost_reply_with_an_unreadable_state_runs_one_link_and_says_unknown(self):


        self.fake_systemd_run("lostreply slowctl")
        self.assertLess(self.hook(), desk.HOOK_DEADLINE)
        self.assertEqual(self.links_after_settling(), [["link", "--lead", "--terminal", "t1"]])
        self.assertIn("telegram-link unknown: systemd-run did not confirm desk-telegram-link-t1 "
                      "(Failed to start transient service unit: Connection timed out)", self.log())
        self.assertNotIn("no link started", self.log())
        [sent] = self.sends()
        self.assertNotIn("no link started", sent["text"])

    def test_slow_systemd_and_hc_still_leave_the_outcome_in_the_log(self):


        self.fake_systemd_run("slow")
        (self.world / "slow_send").write_text("30")
        self.assertLess(self.hook(), desk.HOOK_DEADLINE)
        self.assertNotIn("HookTimeout", self.log())
        self.assertIn("telegram-link unknown: systemd-run did not confirm desk-telegram-link-t1 (TimeoutExpired:",
                      self.log())
        self.assertIn("could not tell the lead: TimeoutExpired", self.log())

    def test_the_link_gets_only_the_time_the_hook_has_left(self):


        self.fake_systemd_run("slow")
        (self.world / "slow_send").write_text("30")
        labelled = desk.label_terminal

        def slow_label(*a, **k):
            time.sleep(1.5)
            return labelled(*a, **k)
        with mock.patch.object(desk, "label_terminal", slow_label):
            self.assertLess(self.hook(), desk.HOOK_DEADLINE)
        self.assertNotIn("HookTimeout", self.log())
        self.assertIn("telegram-link unknown: systemd-run did not confirm desk-telegram-link-t1", self.log())

    def test_each_failed_start_tells_the_lead_once_and_a_start_tells_it_nothing(self):



        self.fake_systemd_run("refuse")
        for n in range(1, 4):
            self.hook()
            self.assertEqual(len(self.sends()), n)
        self.assertEqual(self.log().count("telegram-link refused:"), 3)
        self.assertEqual(self.log().count("; told the lead"), 3)
        (self.world / "sdrun_mode").write_text("")
        self.hook()
        self.assertIn("telegram-link started unit=desk-telegram-link-t1", self.log())
        self.assertEqual(len(self.sends()), 3)
        self.assertEqual(sorted(p.name for p in desk.STATE_DIR.iterdir() if "alert" in p.name), [])

    def test_a_slow_hc_get_leaves_the_alert_its_time(self):

        self.fake_systemd_run()
        (self.world / "slow_get").write_text("30")
        t0 = time.monotonic()
        with mock.patch.object(desk, "hook_time_left", return_value=3.0):
            line = desk.start_lead_link(self.d, "t1", {"PATH": str(self.tgbin), "FAKE_HC": str(self.world)})
        self.assertLess(time.monotonic() - t0, 3.0 - desk.HOOK_MARGIN - desk.SEND_RESERVE + 0.1)
        self.assertRegex(line, r"^telegram-link skipped: `hc get t1` gave nothing in 2\.[0-9] s; terminal t1 is not linked; "
                               r"recorded for `desk check`$")
        self.assertEqual(self.units(), [])

    def linked_under_alarm(self, left):

        env = {"PATH": str(self.tgbin), "FAKE_HC": str(self.world)}
        with mock.patch.object(desk, "HOOK_DEADLINE", left):
            t0 = time.monotonic()
            desk.guarded(lambda payload, out, env: desk.hook_log(desk.start_lead_link(self.d, "t1", env)),
                         io.StringIO("{}"), io.StringIO(), env)
            return time.monotonic() - t0

    def test_every_start_not_live_tells_the_lead_once_within_the_alarm(self):




        self.prove()
        for mode in ("slow", "refuse"):
            for left in (3, 1.5, 0.7, 0.3, 0.1):
                with self.subTest(mode=mode, left=left):
                    for name in ("sends.jsonl", "units.json", "systemd-run.jsonl"):
                        (self.world / name).unlink(missing_ok=True)
                    desk.unlinked_path("t1").unlink(missing_ok=True)
                    (desk.STATE_DIR / "hook.log").unlink(missing_ok=True)
                    self.fake_systemd_run(mode)
                    took = self.linked_under_alarm(left)
                    self.assertLess(took, left)
                    log = self.log()
                    self.assertNotIn("HookTimeout", log)
                    [line] = [l for l in log.splitlines() if "telegram-link" in l]
                    sends = self.sends()
                    if line.endswith("; told the lead"):
                        self.assertEqual(len(sends), 1, line)
                        self.assertTrue(sends[0]["text"].startswith(f"{desk.WATCH_MARK} telegram-link "), sends)
                        self.assertFalse(desk.unlinked_path("t1").exists())
                    else:

                        self.assertLess(left, 0.7, line)
                        self.assertTrue(line.endswith("; recorded for `desk check`"), line)
                        self.assertLessEqual(len(sends), 1, line)
                        [warned] = [w for w in desk.lead_warnings(self.d) if "may have no Telegram link" in w]
                        self.assertIn(f"`desk lead-proven --desk {self.d} --terminal t1`", warned)
                    if left >= 0.7:
                        self.assertEqual(len(sends), 1, line)
                    if left < 1:
                        self.assertEqual(self.units(), [], line)
                        if sends:
                            self.assertIn("telegram-link skipped: no time to start the link", sends[0]["text"])

    def test_a_later_start_or_told_lead_clears_the_record(self):
        self.prove()
        self.fake_systemd_run("refuse")
        self.linked_under_alarm(0.1)
        self.assertTrue(desk.unlinked_path("t1").exists())
        (self.world / "sdrun_mode").write_text("")
        with mock.patch.dict("os.environ", {"PATH": f"{self.tgbin}:{os.environ['PATH']}", "FAKE_HC": str(self.world)}):
            self.assertIn("telegram-link started unit=desk-telegram-link-t1 terminal=t1",
                          desk.finish_lead_proof(self.d, "t1"))
        self.assertFalse(desk.unlinked_path("t1").exists())
        self.assertEqual([w for w in desk.lead_warnings(self.d) if "Telegram link" in w], [])

    def unlinked_warned(self):
        return [w for w in desk.lead_warnings(self.d) if "Telegram link" in w or "unlinked lead" in w]

    def test_a_record_that_cannot_be_read_still_warns_and_a_gone_terminal_is_kept_unnamed(self):

        self.prove()
        self.fake_systemd_run("refuse")
        (self.world / "refuse_send").write_text("hc: server down")
        self.linked_under_alarm(3)
        self.assertIn("could not tell the lead: hc: server down", self.log())
        self.assertTrue(desk.unlinked_path("t1").exists())
        for corrupt in ("{\"terminal\": \"t1\", \"de", "[]", "\xff\xfe"):
            with self.subTest(corrupt=corrupt):
                desk.unlinked_path("t1").write_bytes(corrupt.encode("latin-1"))
                [warned] = self.unlinked_warned()
                self.assertTrue(warned.startswith("unlinked lead t1 (record unreadable): "), warned)
                self.assertIn(f"`desk lead-proven --desk {self.d} --terminal t1`", warned)


        gone = desk.unlinked_path("t9")
        gone.write_text("not json")
        desk.unlinked_path("t8").write_text(json.dumps({"terminal": "t8", "desk": str(self.d), "line": "x"}))
        self.assertEqual(len(self.unlinked_warned()), 1)
        self.assertTrue(gone.exists())
        self.assertTrue(desk.unlinked_path("t8").exists())
        self.assertTrue(desk.unlinked_path("t1").exists())

    def test_a_record_of_a_terminal_not_yet_listed_is_named_next_time(self):



        self.prove()
        real = desk.local_terminals
        for where in ("folder", "log"):
            with self.subTest(where=where):
                tid = "t5" if where == "folder" else "t6"
                note = lambda: desk.note_unlinked(self.d, tid, "telegram-link refused: x; could not tell the lead")
                if where == "folder":
                    note()
                    listed = real
                else:
                    (desk.STATE_DIR / desk.UNLINKED).rename(desk.STATE_DIR / "unlinked-aside")
                    (desk.STATE_DIR / desk.UNLINKED).write_text("in the way")

                    def listed(*labels, **kw):
                        seen = real(*labels, **kw)
                        note()
                        return seen

                with mock.patch.object(desk, "local_terminals", listed):
                    self.assertEqual([w for w in desk.unlinked_warnings(self.d) if tid in w], [])
                ls = json.loads((self.world / "ls.json").read_text())
                ls["terminals"].append({"address": tid, "state": "live"})
                (self.world / "ls.json").write_text(json.dumps(ls))
                [warned] = [w for w in desk.unlinked_warnings(self.d) if f"--terminal {tid}`" in w]
                self.assertIn(f"({desk.machine_name()}/{tid}) may have no Telegram link", warned)

    def test_a_folder_that_cannot_take_the_record_falls_back_to_the_log_then_to_stderr(self):

        self.prove()
        self.fake_systemd_run("refuse")
        (self.world / "refuse_send").write_text("hc: server down")
        desk.STATE_DIR.mkdir(parents=True, exist_ok=True)
        blocker = desk.STATE_DIR / desk.UNLINKED
        blocker.write_text("in the way")
        self.linked_under_alarm(3)
        [line] = [l for l in self.log().splitlines() if "telegram-link" in l]
        self.assertTrue(line.endswith(f"; recorded for `desk check` in {desk.UNLINKED_LOG} "
                                      f"({desk.UNLINKED}/: FileExistsError)"), line)
        warned = self.unlinked_warned()
        self.assertEqual(len([w for w in warned if "may have no Telegram link" in w]), 1, warned)
        self.assertIn(f"`desk lead-proven --desk {self.d} --terminal t1`", warned[-1])
        self.assertTrue(any(f"{blocker} cannot be read" in w for w in desk.lead_warnings(self.d)))

        (self.world / "refuse_send").unlink()
        (self.world / "sdrun_mode").write_text("")
        with mock.patch.dict("os.environ", {"PATH": f"{self.tgbin}:{os.environ['PATH']}", "FAKE_HC": str(self.world)}):
            self.assertIn("telegram-link started unit=desk-telegram-link-t1 terminal=t1",
                          desk.finish_lead_proof(self.d, "t1"))
        self.assertEqual([w for w in desk.lead_warnings(self.d) if "may have no Telegram link" in w], [])

        (self.world / "units.json").unlink()
        (self.world / "sdrun_mode").write_text("refuse")
        (self.world / "refuse_send").write_text("hc: server down")
        (desk.STATE_DIR / desk.UNLINKED_LOG).unlink(missing_ok=True)
        (desk.STATE_DIR / desk.UNLINKED_LOG).mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.linked_under_alarm(3)
        self.assertIn("desk: telegram-link refused:", err.getvalue())
        self.assertIn(f"; not recorded either ({desk.UNLINKED}/: FileExistsError; "
                      f"{desk.UNLINKED_LOG}: IsADirectoryError)", err.getvalue())

    def test_a_send_that_fails_does_not_silence_the_next_failed_start(self):
        self.fake_systemd_run("refuse")
        (self.world / "refuse_send").write_text("hc: server down")
        self.hook()
        self.assertIn("could not tell the lead: hc: server down", self.log())
        (self.world / "refuse_send").unlink()
        self.hook()
        self.assertEqual(len(self.sends()), 1)

    def test_the_retry_the_lead_is_told_to_run_links_it(self):



        self.prove()
        self.fake_systemd_run("refuse")
        self.hook()
        [sent] = self.sends()
        [cmd] = [c for c in re.findall(r"`([^`]*)`", sent["text"]) if c.startswith("desk ")]
        argv = shlex.split(cmd)
        self.assertEqual(argv[:2], ["desk", "lead-proven"])
        (self.world / "sdrun_mode").write_text("")
        with mock.patch.dict("os.environ", {"PATH": f"{self.tgbin}:{os.environ['PATH']}", "FAKE_HC": str(self.world)}):
            code, out, err = call(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertIn("telegram-link started unit=desk-telegram-link-t1 terminal=t1", out)
        self.assertEqual([c["argv"] for c in self.calls()], [["link", "--lead", "--terminal", "t1"]])

    def test_desk_lead_proven_reports_the_refusal_to_its_caller(self):
        self.fake_systemd_run("refuse")
        self.prove()
        with mock.patch.dict("os.environ", {"PATH": f"{self.tgbin}:{os.environ['PATH']}", "FAKE_HC": str(self.world)}):
            lines = desk.lead_proven_here(self.d, "t1")
        [refused] = [l for l in lines if l.startswith("telegram-link")]
        self.assertTrue(refused.startswith("telegram-link refused: systemd-run could not start desk-telegram-link-t1"), refused)
        self.assertTrue(refused.endswith("; told the lead"), refused)
        self.assertEqual(self.calls(wait=False), [])

    def test_distinct_terminals_get_distinct_units(self):
        self.fake_systemd_run()
        self.role("t2", "lead")
        self.hook(tid="t1")
        self.hook(tid="t2")
        self.assertEqual(sorted(a[3] for a in self.units()), ["--unit=desk-telegram-link-t1", "--unit=desk-telegram-link-t2"])
        deadline = time.monotonic() + 5
        while len(self.calls(wait=False)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(sorted(c["argv"][-1] for c in self.calls(wait=False)), ["t1", "t2"])
        self.assertEqual(self.log().count("telegram-link started unit="), 2)

    def test_the_proof_of_a_resumed_lead_links_it_through_its_own_unit(self):



        self.fake_systemd_run()
        path = self.world / "labels.json"
        labels = json.loads(path.read_text())
        labels["t1"].update({"lead_proof": "ok", "desk": str(self.d)})
        path.write_text(json.dumps(labels))
        with mock.patch.dict("os.environ", {"PATH": f"{self.tgbin}:{os.environ['PATH']}", "FAKE_HC": str(self.world)}):
            lines = desk.lead_proven_here(self.d, "t1")
        self.assertIn("telegram-link started unit=desk-telegram-link-t1 terminal=t1", lines)
        self.assertEqual([c["argv"] for c in self.calls()], [["link", "--lead", "--terminal", "t1"]])

    def test_an_error_in_the_link_never_fails_the_hook(self):
        with mock.patch.object(desk, "telegram_lead_link", side_effect=RuntimeError("boom")):
            self.hook()
        self.assertIn("telegram-link error RuntimeError: boom", self.log())


if __name__ == "__main__":
    import unittest
    unittest.main()
