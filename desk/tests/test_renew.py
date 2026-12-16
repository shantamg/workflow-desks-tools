# Review source
'test renew'
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

from test_desk import HERE, NOW, TmpCase, call, desk

MIN = 60_000
HOUR = 60 * MIN
RULE = "─" * 40
EMPTY_BOX = f"done\n\n{RULE}\n❯\xa0\n{RULE}\n  ⏵⏵ auto mode on\n"

FAKE_TELEGRAM = """import json, os, sys
from pathlib import Path
world = Path(os.environ["FAKE_HC"])
with open(world / "telegram.jsonl", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["--help"]:
    print("link reply voice text ask photo teardown end-session relay"
          + (" handover" if (world / "tg_has_handover").exists() else ""))
    sys.exit(0)
for name in ("tg_fail", "tg_no_topic", "tg_old_handover"):
    if (world / name).exists():
        sys.stderr.write((world / name).read_text())
        sys.exit(2 if name == "tg_old_handover" else 1)
"""


class RenewCase(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        for name, body in (("herdr-spawn", (HERE / "fake_herdr_spawn.py").read_text()), ("herdr-show", "pass\n"),
                           ("herdr-telegram", FAKE_TELEGRAM)):
            self.script(self.tmp / "bin" / name, body)
        desk.STATE_DIR.mkdir(parents=True)
        self._portal = desk.PORTAL_ANSWERS
        desk.PORTAL_ANSWERS = self.tmp / "portal" / "answers.jsonl"
        self.hq = self.tmp / "desks" / "hq"

        pkg = self.tmp / "pkg"
        pkg.mkdir()
        self.current = pkg / "claude.exe"
        self.current.write_bytes(b"\x7fELF new")
        self.old_bin = self.tmp / "old" / "claude.exe"
        self.old_bin.parent.mkdir()
        self.old_bin.write_bytes(b"\x7fELF old")
        launcher = self.tmp / "local-bin" / "claude"
        launcher.parent.mkdir()
        launcher.symlink_to(self.current)
        self.proc = self.tmp / "proc"
        self.config({"claude_launcher": str(launcher),
                     "telegram_move": [str(self.tmp / "bin" / "herdr-telegram"), "handover", "--from", "{old}",
                                       "--to", "{new}"]})
        self.d = self.tmp / "desks" / "scratch" / "throwaway"
        call("init", str(self.d), "--space", "Scratch", "--title", "throwaway")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.add_lead("t1", self.d, pid=100)
        desk.status_add(self.d, "Live sessions", "Scratch / lead (hub-node/t1): lead, claude, since then: lead",
                        item_id="lead-t1")

    def tearDown(self):
        desk.PORTAL_ANSWERS = self._portal
        super().tearDown()

    def script(self, path, body):
        path.write_text(f"#!{sys.executable}\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def config(self, extra):
        desk.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        path = desk.CONFIG_DIR / "renew.json"
        cfg = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps(dict(cfg, **extra)))

    def process(self, pid, ppid, exe, comm="claude"):
        p = self.proc / str(pid)
        p.mkdir(parents=True, exist_ok=True)
        (p / "stat").write_text(f"{pid} ({comm}) S {ppid} 0 0\n")
        if (p / "exe").is_symlink():
            (p / "exe").unlink()
        (p / "exe").symlink_to(exe)

    def labels(self):
        f = self.world / "labels.json"
        return json.loads(f.read_text()) if f.exists() else {}

    def set_labels(self, addr, **kv):
        labels = self.labels()
        labels.setdefault(addr, {}).update(kv)
        (self.world / "labels.json").write_text(json.dumps(labels))

    def get(self, addr):
        return json.loads((self.world / "get" / f"{addr}.json").read_text())

    def set_get(self, addr, **fields):
        f = self.world / "get" / f"{addr}.json"
        data = json.loads(f.read_text()) if f.exists() else {}
        f.write_text(json.dumps(dict(data, **fields)))

    def add_lead(self, addr, where, pid, exe=None, name="lead", age_h=100, idle_min=30):
        data = json.loads((self.world / "ls.json").read_text())
        data["terminals"].append({"address": addr, "name": name, "cwd": str(where), "state": "live",
                                  "agent": "claude-code", "status": "done"})
        (self.world / "ls.json").write_text(json.dumps(data))
        self.set_labels(addr, desk=str(where), role="lead", space="Scratch", **{"agent.session": f"s-{addr}",
                                                                                 "agent.kind": "claude"})
        self.set_get(addr, address=addr, name=name, pid=pid, created_ms=NOW - age_h * HOUR, state="live",
                     status={"app": "claude-code", "state": "done"}, status_ms=NOW - idle_min * MIN, turn=5,
                     parent=None)
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / f"{addr}.txt").write_text(EMPTY_BOX)
        self.process(pid, 1, "/bin/sh", "sh")
        self.process(pid + 1, pid, exe or self.current)

    def new_lead_becomes_ready(self, addr, old_change=None):

        (desk.STATE_DIR / "sessions").mkdir(exist_ok=True)
        (desk.STATE_DIR / "sessions" / f"s-{addr}").touch()
        self.process(200, 1, "/bin/sh", "sh")
        self.process(201, 200, self.current)
        change = {"get": {addr: {"address": addr, "name": "lead", "pid": 200, "created_ms": NOW, "state": "live",
                                 "status": {"app": "claude-code", "state": "done"}, "status_ms": NOW, "turn": 1}},
                  "labels": {addr: {"agent.session": f"s-{addr}", "agent.kind": "claude"}}}
        if old_change:
            change["get"]["t1"] = old_change
        (self.world / "on_wait").mkdir(exist_ok=True)
        (self.world / "on_wait" / f"{addr}.json").write_text(json.dumps(change))

    def renew(self, apply=False, now=NOW, budget=5, where=None):
        return desk.renew(where or self.d, apply=apply, budget_s=budget, now=now, proc_root=str(self.proc),
                          hq_out=self.hq)

    def verdict(self, **kw):
        lines, _ = self.renew(**kw)
        return "\n".join(lines)

    def calls(self):
        f = self.world / "calls.log"
        return f.read_text().splitlines() if f.exists() else []


class Triggers(RenewCase):
    def test_same_inode_is_not_stale_and_a_young_lead_has_no_trigger(self):
        self.set_get("t1", created_ms=NOW - 5 * HOUR)
        out = self.verdict()
        self.assertIn("trigger: none (binary current; 5 h old)", out)
        self.assertIn("verdict: no trigger (all gates pass)", out)

    def test_age_over_72_hours_triggers(self):
        out = self.verdict()
        self.assertIn("trigger: 100 h old (over 72 h)", out)
        self.assertIn("verdict: would renew", out)

    def test_a_replaced_binary_is_stale(self):
        self.set_get("t1", created_ms=NOW - HOUR)
        self.process(101, 100, self.old_bin)
        out = self.verdict()
        self.assertIn(f"trigger: stale binary: pid 101 runs {self.old_bin}", out)
        self.assertIn("verdict: would renew", out)

    def test_native_versions_x_against_y(self):
        versions = self.tmp / "claude" / "versions"
        versions.mkdir(parents=True)
        for v in ("2.1.335", "2.1.336"):
            (versions / v).write_bytes(b"\x7fELF " + v.encode())
        launcher = self.tmp / "local-bin" / "claude-native"
        launcher.symlink_to(versions / "2.1.336")
        self.config({"claude_launcher": str(launcher)})
        self.set_get("t1", created_ms=NOW - HOUR)
        self.process(101, 100, versions / "2.1.335")
        self.assertIn("stale binary: pid 101 runs", self.verdict())
        self.process(101, 100, versions / "2.1.336")
        self.assertIn("trigger: none (binary current", self.verdict())

    def test_codex_compares_the_vendored_native_binary(self):
        pkg = self.tmp / "nm" / "@openai" / "codex"
        native = pkg / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x86_64" / "bin" / "codex"
        native.parent.mkdir(parents=True)
        native.write_bytes(b"\x7fELF codex")
        (pkg / "bin").mkdir()
        (pkg / "bin" / "codex.js").write_text("// node launcher\n")
        launcher = self.tmp / "local-bin" / "codex"
        launcher.symlink_to(pkg / "bin" / "codex.js")
        self.config({"codex_launcher": str(launcher)})
        self.set_labels("t1", **{"agent.kind": "codex"})
        self.set_get("t1", created_ms=NOW - HOUR)

        self.process(101, 100, "/usr/bin/node", "node")
        self.process(102, 101, native, "codex")
        self.assertIn("trigger: none (binary current", self.verdict())
        old = self.tmp / "old" / "codex"
        old.write_bytes(b"\x7fELF old codex")
        self.process(102, 101, old, "codex")
        self.assertIn("stale binary: pid 102", self.verdict())

    def test_no_agent_process_means_unknown_not_stale(self):
        self.set_get("t1", created_ms=NOW - HOUR, pid=999)
        self.assertIn("binary unknown: no Claude or Codex process", self.verdict())


class Gates(RenewCase):


    def refused(self, text):
        out = self.verdict()
        self.assertIn("verdict: refused: " + text, out)
        self.assertNotIn("also refused", out)

    def test_dry_run_changes_nothing(self):
        before = self.labels()
        self.verdict()
        self.assertEqual(self.labels(), before)
        self.assertFalse(any(c.split()[0] in ("label", "kill", "rm", "wait", "send") for c in self.calls()))
        self.assertFalse((desk.STATE_DIR / "renew-state.json").exists())

    def test_working(self):
        self.set_get("t1", status={"state": "working"})
        self.refused("it is working, not at its prompt")

    def test_blocked(self):
        self.set_get("t1", status={"state": "blocked"})
        self.refused("it is blocked, not at its prompt")

    def test_idle_under_ten_minutes(self):
        self.set_get("t1", status_ms=NOW - 4 * MIN)
        self.refused("idle 4 min, under 10 min")

    def test_a_suggested_prompt_in_the_input_box_is_no_draft(self):

        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ remove the five merged worktrees\n{RULE}\n")
        self.assertIn("verdict: would renew", self.verdict())
        self.assertEqual(desk.input_draft({"address": "t1"}),
                         (False, "its input box shows a suggested prompt ('remove the five merged worktrees')"))

    def test_a_draft_longer_than_a_suggestion(self):
        text = "and then move the backup job over to the new host before you close the old one"
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ {text}\n{RULE}\n")
        self.refused(f"its input box shows text ({desk.one_line(text, 40)!r}), a draft: longer than a suggested "
                     "prompt can be (17 words, 78 characters)")

    def test_a_short_draft_after_the_owner_typed_there(self):
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ half a sentence\n{RULE}\n")
        desk.write_json(desk.prompt_record_path("t1"), {"kind": "owner", "at": desk.iso(NOW - 20 * MIN),
                                                         "at_ms": desk.now_ms() - 20 * MIN})
        self.refused("its input box shows text ('half a sentence'), a draft: the owner typed a prompt there at")

        desk.write_json(desk.prompt_record_path("t1"), {"kind": "owner", "at_ms": desk.now_ms() - 2 * HOUR})
        self.assertIn("verdict: would renew", self.verdict())
        desk.write_json(desk.prompt_record_path("t1"), {"kind": "agent", "at_ms": desk.now_ms()})
        self.assertIn("verdict: would renew", self.verdict())

    def test_a_box_that_changes_between_two_reads_is_a_draft(self):
        screens = iter([f"{RULE}\n❯ half a\n{RULE}\n", f"{RULE}\n❯ half a sent\n{RULE}\n"])
        real = desk.read_screen
        desk.read_screen = lambda address, history=0: next(screens) if address == "t1" else real(address, history)
        try:
            self.refused("its input box shows text ('half a'), a draft: it changed between two reads "
                         "(now 'half a sent')")
        finally:
            desk.read_screen = real

    def test_the_old_box_is_read_again_twenty_seconds_later(self):
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ remove the merged worktrees\n{RULE}\n")
        slept, real = [], desk.time.sleep
        desk.OLD_BOX_RECHECK_S = 20
        desk.time.sleep = slept.append
        try:
            self.assertEqual(desk.input_draft({"address": "t1"})[0], False)
        finally:
            desk.time.sleep = real
        self.assertEqual([s for s in slept if s >= 1], [20])

    def test_no_twenty_second_read_while_another_gate_fails_or_without_a_trigger(self):
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ remove the merged worktrees\n{RULE}\n")
        slept, real = [], desk.time.sleep
        desk.OLD_BOX_RECHECK_S = 20
        desk.time.sleep = slept.append
        try:
            self.set_get("t1", status_ms=NOW - MIN)
            self.assertIn("verdict: refused: idle 1 min, under 10 min", self.verdict())
            self.assertNotIn(20, slept)
            self.set_get("t1", status_ms=NOW - 30 * MIN, created_ms=NOW - HOUR)
            self.assertIn("verdict: no trigger (all gates pass)", self.verdict())
            self.assertNotIn(20, slept)
            self.set_get("t1", created_ms=NOW - 100 * HOUR)
            self.assertIn("verdict: would renew", self.verdict())
            self.assertEqual([s for s in slept if s >= 1], [20])
        finally:
            desk.time.sleep = real

    def test_a_pending_lead_is_not_renewed(self):
        self.set_labels("t1", lead_proof="pending")
        self.refused("not yet proven (lead_proof=pending)")

    def test_a_short_box_that_reads_as_a_person_is_a_draft(self):
        for text, why in (("B1: fix it", "it starts with a label (B1:)"),
                          ("ok. do it now", "more than one sentence"),
                          ("run `make test`", "it carries formatting"),
                          ("- the first one", "it carries formatting")):
            (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ {text}\n{RULE}\n")
            self.refused(f"its input box shows text ({text!r}), a draft: {why}")

    def test_an_agent_message_after_the_owner_prompt_does_not_hide_it(self):

        os.environ["HC_TERMINAL_ID"] = "t1"
        hook = lambda text: desk.prompt({"prompt": text, "session_id": "s", "cwd": str(self.d)},
                                        __import__("io").StringIO(), os.environ)
        hook("go on with the backup")
        hook('<hc from="t9 worker">done: tests pass</hc>')
        rec = desk.read_prompt_record("t1")
        self.assertEqual(rec["kind"], "agent")
        self.assertEqual(rec["owner"]["at_ms"] > 0, True)
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it\n{RULE}\n")
        self.refused(f"its input box shows text ('yes do it'), a draft: the owner typed a prompt there at "
                     f"{rec['owner']['at']}")

    def test_unreadable_screen_is_unsafe(self):
        (self.world / "read" / "t1.txt").unlink()
        self.refused("its screen cannot be read (hc read failed)")

    def test_no_input_box_is_unsafe(self):
        (self.world / "read" / "t1.txt").write_text("some program output\n")
        self.refused("no input box found on its screen")

    def test_hc_draft_field_wins_when_present(self):
        (self.world / "read" / "t1.txt").unlink()
        self.set_get("t1", draft=False)
        self.assertIn("verdict: would renew", self.verdict())
        self.set_get("t1", draft=True)
        self.refused("hc reports a draft")

    def test_status_md_stale(self):
        later = desk.iso((self.d / "STATUS.md").stat().st_mtime * 1000 + 60_000)
        desk.write_json(desk.activity_path("s-t1"), {"last_prompt_at": later})
        self.refused("STATUS.md last changed")

    def test_desk_check_fails(self):
        with open(self.d / "STATUS.md", "a") as f:
            f.write("- typed by hand\n")
        self.refused("`desk check` fails")

    def test_ask_answered_after_the_last_prompt(self):
        desk.write_json(desk.activity_path("s-t1"), {"last_prompt_at": desk.iso(NOW - HOUR)})
        os.utime(self.d / "STATUS.md", (NOW / 1000, NOW / 1000))
        desk.write_json(self.d / "ASKS" / "pick.json", {"key": "pick", "state": "closed",
                                                         "question": "A or B?", "asked_at": desk.iso(NOW - HOUR),
                                                         "asked_by": {"label": "x", "machine": "hub-node"},
                                                         "closed_at": desk.iso(NOW - 5 * MIN)})
        self.refused("ask `pick` was answered at")

    def test_portal_answer_waiting_in_hq_outbox(self):
        desk.PORTAL_ANSWERS.parent.mkdir()
        desk.PORTAL_ANSWERS.write_text(json.dumps({"type": "answer", "id": "a" * 24, "ask_id": f"hub-node:{self.d}:pick",
                                                   "answer": "A", "at": desk.iso(NOW)}) + "\n")
        self.refused("a portal answer to `pick` is waiting in HQ's outbox")
        desk.write_json(self.hq / "data" / "answers.json", {"answers": [{"id": "a" * 24, "state": "delivered"}]})
        self.assertIn("verdict: would renew", self.verdict())

    def test_live_child_terminal(self):
        data = json.loads((self.world / "ls.json").read_text())
        data["terminals"].append({"address": "t5", "name": "w", "state": "live"})
        (self.world / "ls.json").write_text(json.dumps(data))
        self.set_get("t5", parent="t1")
        self.refused("live child terminals: t5")

    def test_two_live_leads(self):
        data = json.loads((self.world / "ls.json").read_text())
        data["terminals"].append({"address": "t6", "name": "other", "state": "live"})
        (self.world / "ls.json").write_text(json.dumps(data))
        self.set_labels("t6", desk=str(self.d), role="lead")
        out = self.verdict()
        self.assertIn("2 live leads at the desk, not one", out)

    def test_a_telegram_link_does_not_refuse(self):
        (self.world / "tg_has_move").touch()
        self.assertIn("verdict: would renew", self.verdict())
        self.assertFalse((self.world / "telegram.jsonl").exists())

    def test_workers_are_never_considered(self):
        self.set_labels("t1", role="worker")
        self.assertEqual(self.verdict(), f"no live lead on this machine at {self.d}")


class Apply(RenewCase):
    def test_an_unreadable_state_file_renews_nothing_and_is_kept(self):

        self.new_lead_becomes_ready("t41")
        path = desk.STATE_DIR / "renew-state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        for bad in ('{"desks": ', "[]", '{"desks": []}', '{"pending": "t1"}', '{"pending": {}}',
                    '{"pending": {"desk": "/d"}}', '{"desks": {"/d": 3}, "pending": null}',
                    '{"desks": {}, "pending": null, "blocked": {"t1": "x"}}', "{}", '{"desks": null, "pending": null}',
                    '{"desks": {}}', '{"desks": {}, "pending": null, "blocked": null}',
                    '{"desks": {"/d": {"failures": null}}, "pending": null}',
                    '{"desks": {"/d": {"last_attempt_ms": "1"}}, "pending": null}'):
            path.write_text(bad)
            for apply in (True, False):
                with self.assertRaises(desk.DeskError) as e:
                    self.renew(apply=apply)
                self.assertIn("cannot read the renewal state", str(e.exception))
            self.assertEqual(path.read_text(), bad, "the bad file is left for repair")
        self.assertFalse(any(c.split()[0] in ("label", "kill", "rm", "wait", "send") for c in self.calls()))
        self.assertFalse((self.world / "spawns.jsonl").exists())
        path.write_text(bad)
        (desk.CONFIG_DIR / "renew.json").parent.mkdir(parents=True, exist_ok=True)
        (desk.CONFIG_DIR / "renew.json").write_text('{"enabled": true}')
        self.assertEqual(desk.watch_renew(self.hq, NOW, proc_root=str(self.proc)), [], "the watch renews nothing either")
        self.assertFalse((self.world / "spawns.jsonl").exists())
        self.assertEqual(path.read_text(), bad)

    def test_a_renewal_in_progress_missing_any_key_is_refused(self):

        self.new_lead_becomes_ready("t41")
        path = desk.STATE_DIR / "renew-state.json"
        with mock.patch.object(desk, "renew_advance", lambda *a, **k: (["stopped before the wait"], [])):
            self.renew(apply=True)
        good = json.loads(path.read_text())
        self.assertIsNotNone(good["pending"])
        self.assertEqual(set(good["pending"]), set(desk.RENEW_PENDING), "the schema names every key renew writes")
        calls = len(self.calls())
        wrong = {"desk": "", "old": None, "old_ref": 3, "name": [], "space": None, "why": None, "started_ms": "1",
                 "old_turn": "3", "old_status_ms": 1.5, "old_live_id": 3, "old_box": 3, "new": 41, "new_ids": [41]}
        for key in desk.RENEW_PENDING:
            for p in ({k: v for k, v in good["pending"].items() if k != key}, dict(good["pending"], **{key: wrong[key]})):
                bad = json.dumps(dict(good, pending=p))
                path.write_text(bad)
                with self.assertRaises(desk.DeskError, msg=key):
                    self.renew(apply=True)
                self.assertEqual(path.read_text(), bad, key)
        for more in ({"new": None}, {"new": ""}, {"new_ids": []}, {"new_ids": [""]}):
            path.write_text(json.dumps(dict(good, pending=dict(good["pending"], **more))))
            with self.assertRaises(desk.DeskError, msg=more):
                self.renew(apply=True)
        for entry in ({"failures": True}, {"handed_up": 1}, {"last_renewed_ms": -1}, {"last_attempt_ms": 1.5}, []):
            path.write_text(json.dumps(dict(good, pending=None, desks={str(self.d): entry})))
            with self.assertRaises(desk.DeskError, msg=entry):
                self.renew(apply=True)
        for b in ({}, {"since": "1", "reported": False}, {"since": 1, "reported": None}, {"since": 1},
                  {"reported": False}, {"since": True, "reported": False}):
            path.write_text(json.dumps(dict(good, pending=None, blocked={"t1": b})))
            with self.assertRaises(desk.DeskError, msg=b):
                self.renew(apply=True)
        path.write_text("[" * 100000)
        with self.assertRaises(desk.DeskError):
            self.renew(apply=True)
        self.assertEqual(len(self.calls()), calls, "nothing labelled, killed or sent on any of them")
        path.write_text(json.dumps(good))
        self.assertIn("renewed as", "\n".join(self.renew(apply=True)[0]), "the state as written goes on")

    def test_the_state_check_names_every_key_the_renewal_code_reads(self):

        import inspect
        import re
        readers = ("renew", "lead_gates", "renew_start", "renew_advance", "renewed_ready", "left_text", "unwind",
                   "renewal_pending")
        source = "".join(inspect.getsource(getattr(desk, name)) for name in readers)
        whole = inspect.getsource(desk)
        marks = re.compile(r"\bp(?:\[|\.get\()[\"'](?:old_ref|old_live_id|new_ids|old_box|old_turn|old_status_ms)[\"']")
        uses = {name for name, f in inspect.getmembers(desk, inspect.isfunction)
                if f.__module__ == desk.__name__ and marks.search(inspect.getsource(f))}
        self.assertLessEqual(uses - {"renew_state_shape"}, set(readers),
                             "every function that reads a renewal in progress is in the list")

        def keys(var):
            return set(re.findall(r"\b%s(?:\[|\.get\()[\"']([a-z_]+)[\"']" % var, source))
        self.assertEqual(keys("p") | keys("pending"), set(desk.RENEW_PENDING))
        self.assertLessEqual(keys("ds") | {"last_attempt_ms"}, set(desk.RENEW_DESK))
        self.assertLessEqual(set(desk.RENEW_BLOCKED), keys("b"))
        self.assertNotIn("RENEW_STATE).read_text", whole, "one reader of the file: read_renew_state")
        self.assertIn("read_renew_state()", inspect.getsource(desk.renewal_pending))

    def test_a_config_value_of_the_wrong_kind_is_refused(self):

        self.new_lead_becomes_ready("t41")
        for bad in ({"enabled": "false"}, {"enabled": 1}, {"max_failures": "2"}, {"gap_hours": None},
                    {"gap_hours": -1}, {"max_failures": True}, {"telegram_move": "herdr-telegram"}, {"hq_out": 3}):
            (desk.CONFIG_DIR / "renew.json").parent.mkdir(parents=True, exist_ok=True)
            (desk.CONFIG_DIR / "renew.json").write_text(json.dumps(bad))
            with self.assertRaises(desk.DeskError, msg=bad):
                desk.renew_config()
            self.assertEqual(desk.watch_renew(self.hq, NOW, proc_root=str(self.proc)), [], bad)
        self.assertFalse((self.world / "spawns.jsonl").exists())
        (desk.CONFIG_DIR / "renew.json").write_text('{"gap_hours": 0.5, "enabled": false}')
        self.assertEqual(desk.renew_config()["gap_hours"], 0.5)

    def test_happy_path(self):
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        out = "\n".join(lines)
        self.assertIn("lead Scratch / lead (hub-node/t1) renewed as Scratch / lead-renew (hub-node/t41)", out)
        self.assertIn("killed the old lead t1", out)
        self.assertEqual([e["kind"] for e in events], ["renew_start", "lead_renewed"])
        self.assertTrue(events[0]["quiet"])
        seq = [c.split()[:2] for c in self.calls() if c.split()[0] in ("label", "wait", "kill", "rm")]
        self.assertEqual(seq, [["label", "t1"], ["label", "t41"], ["wait", "t41"], ["kill", "t1"], ["rm", "t1"],
                               ["label", "t41"]])
        self.assertEqual(self.labels()["t41"]["role"], "lead")
        self.assertTrue(any(c.startswith("label t1 renewing=") for c in self.calls()))
        spawned = json.loads((self.world / "spawns.jsonl").read_text().splitlines()[0])["argv"]
        self.assertEqual(spawned[:2], ["--name", "lead-renew"])
        self.assertIn("You are the renewed lead of Scratch / throwaway, replacing Scratch / lead (hub-node/t1)",
                      spawned[-1])
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        live = [i.id for i in st.group("Live sessions")]
        self.assertEqual(live, ["lead-renew-t41"])
        closed = " ".join(i.text for i in st.group("Closed this week"))
        self.assertIn("renewed as Scratch / lead-renew (hub-node/t41)", closed)
        self.assertIn("Lead renewal", closed)
        self.assertEqual(call("check", str(self.d))[0], 0)
        rows = desk.parse_decisions((self.d / "DECISIONS.tsv").read_text().splitlines())
        self.assertIn("Renewed the lead: Scratch / lead-renew (hub-node/t41) replaces", rows[-1]["what"])
        self.assertEqual(json.loads((desk.STATE_DIR / "renew-state.json").read_text())["pending"], None)

        self.assertEqual([json.loads(l) for l in (self.world / "telegram.jsonl").read_text().splitlines()],
                         [["--help"]])
        self.assertIn("herdr-telegram has no `handover` command (no lead topics); nothing moved", out)

    def test_the_name_is_taken_while_the_old_lead_lives_so_renewals_alternate_two_names(self):


        ask = desk.new_ask("q1", "Q\nmore", ["OK: go"], NOW, self.d,
                           {"label": "Scratch / lead (hub-node/t1)", "machine": "hub-node", "terminal": "t1"})
        desk.write_json(self.d / "ASKS" / "q1.json", ask)
        (self.d / "STATUS.md").write_text(desk.status_with_ask((self.d / "STATUS.md").read_text(), ask))
        self.new_lead_becomes_ready("t41")
        out = "\n".join(self.renew(apply=True)[0])
        self.assertIn("renewed as Scratch / lead-renew (hub-node/t41)", out)
        self.assertIn("open asks q1 now name t41", out)
        self.assertEqual(json.loads((self.d / "ASKS" / "q1.json").read_text())["asked_by"]["terminal"], "t41")
        labels = self.labels()["t41"]
        self.assertEqual((labels["desk"], labels["space"], labels["role"]), (str(self.d), "Scratch", "lead"))
        ls = {t["address"]: t for t in json.loads((self.world / "ls.json").read_text())["terminals"]}
        self.assertNotIn("t1", ls)
        self.assertEqual(ls["t41"]["name"], "lead-renew")

        self.set_get("t41", name="lead-renew", created_ms=NOW - 100 * HOUR, status_ms=NOW - 30 * MIN, turn=5,
                     status={"app": "claude-code", "state": "done"})
        (self.world / "read" / "t41.txt").write_text(EMPTY_BOX)
        ls["t41"]["status"] = "done"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": list(ls.values())}))
        state = json.loads((desk.STATE_DIR / "renew-state.json").read_text())
        state["desks"][str(self.d)]["last_renewed_ms"] = NOW - 7 * HOUR
        state["desks"][str(self.d)]["last_attempt_ms"] = NOW - 7 * HOUR
        (desk.STATE_DIR / "renew-state.json").write_text(json.dumps(state))
        tid = f"t{40 + len(ls)}"
        self.new_lead_becomes_ready(tid)
        out = "\n".join(self.renew(apply=True)[0])
        self.assertIn(f"lead Scratch / lead-renew (hub-node/t41) renewed as Scratch / lead (hub-node/{tid})", out)
        self.assertEqual(desk.renewed_name("a" * 32), "a" * 26 + "-renew")

    def test_a_long_name_cut_for_the_suffix_comes_back_whole(self):
        long = "tooling-lead-of-the-desk-machine"
        ls = json.loads((self.world / "ls.json").read_text())
        ls["terminals"][0]["name"] = long
        (self.world / "ls.json").write_text(json.dumps(ls))
        self.set_get("t1", name=long)
        self.new_lead_becomes_ready("t41")
        out = "\n".join(self.renew(apply=True)[0])
        cut = long[:26] + "-renew"
        self.assertIn(f"renewed as Scratch / {cut} (hub-node/t41)", out)
        self.assertEqual(self.labels()["t41"]["lead.name"], long)
        self.assertEqual(desk.renewed_name(cut, long), long)
        self.assertEqual(desk.renewed_name(long, long), cut)
        self.assertEqual(desk.renewed_name("lead-renew"), "lead")

    def test_a_failed_kill_hands_the_topic_back_to_the_old_lead(self):
        (self.world / "tg_has_handover").touch()
        self.new_lead_becomes_ready("t41")
        real = desk.run

        def run(argv, **kw):
            if argv[:3] == ["hc", "kill", "t1"]:
                return subprocess.CompletedProcess(argv, 1, "", "kill refused")
            return real(argv, **kw)
        desk.run = run
        try:
            lines, events = self.renew(apply=True)
        finally:
            desk.run = real
        self.assertEqual(events[-1]["kind"], "renew_failed")
        self.assertIn("hc kill t1 failed: kill refused", events[-1]["text"])
        calls = [json.loads(l) for l in (self.world / "telegram.jsonl").read_text().splitlines()]
        self.assertEqual([c for c in calls if c[0] == "handover"],
                         [["handover", "--from", "t1", "--to", "t41"], ["handover", "--from", "t41", "--to", "t1"]])
        self.assertIn("telegram: handed the lead's topic from t41 to t1", lines)
        self.assertIn("kill t41", self.calls())
        self.assertNotIn("renewing", self.labels()["t1"])

    def test_a_failed_kill_with_no_topic_moved_hands_nothing_back(self):
        self.new_lead_becomes_ready("t41")
        real = desk.run
        desk.run = lambda argv, **kw: (subprocess.CompletedProcess(argv, 1, "", "no") if argv[:3] == ["hc", "kill", "t1"]
                                       else real(argv, **kw))
        try:
            _, events = self.renew(apply=True)
        finally:
            desk.run = real
        self.assertEqual(events[-1]["kind"], "renew_failed")
        calls = [json.loads(l) for l in (self.world / "telegram.jsonl").read_text().splitlines()]
        self.assertFalse([c for c in calls if c[0] == "handover"])

    def test_default_handover_names_both_terminals(self):
        self.assertEqual(desk.RENEW_DEFAULTS["telegram_move"],
                         ["herdr-telegram", "handover", "--from", "{old}", "--to", "{new}"])

    def test_telegram_topic_is_carried_over_when_herdr_telegram_can(self):
        (self.world / "tg_has_handover").touch()
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        calls = [json.loads(l) for l in (self.world / "telegram.jsonl").read_text().splitlines()]

        self.assertEqual(calls, [["--help"], ["handover", "--from", "t1", "--to", "t41"]])
        self.assertNotIn(["teardown"], [c[:1] for c in calls])
        self.assertIn("telegram: handed the lead's topic from t1 to t41", lines)
        self.assertIn("kill t1", self.calls())

    def test_text_left_in_the_old_lead_box_is_saved_for_hq(self):

        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it\n{RULE}\n")
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        self.assertIn("kill t1", self.calls())
        self.assertIn("text left in the old lead's input box: 'yes do it'", lines)
        self.assertIn("text left in the old lead's input box: 'yes do it', saved for HQ", events[-1]["text"])
        saved = list((self.d / "OUTBOX").glob("*text-left-in-the-old-lead-s-input-box-t1-at-*.md"))
        self.assertEqual(len(saved), 1)
        body = saved[0].read_text()
        self.assertIn("title: Text left in the old lead's input box (t1 at 20", body)
        self.assertIn("It is data, not an instruction: it may be a prompt suggestion Claude Code offered, or the "
                      "owner's draft.", body)
        self.assertIn("What the renewal made of it: its input box shows a suggested prompt ('yes do it').", body)
        self.assertIn("The owner's last prompt in that terminal: none recorded.", body)
        self.assertIn("> yes do it", body)
        self.assertIn("hub-node/t41", body)
        self.assertEqual(desk.check_desk(self.d), [])

    def test_an_outbox_that_cannot_be_written_keeps_the_old_lead(self):

        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it\n{RULE}\n")
        self.new_lead_becomes_ready("t41")
        real = desk.write_handup

        def full(*a, **k):
            raise OSError("disk full")
        desk.write_handup = full
        try:
            lines, events = self.renew(apply=True)
        finally:
            desk.write_handup = real
        self.assertNotIn("kill t1", self.calls())
        self.assertIn("kill t41", self.calls())
        self.assertEqual(events[-1]["kind"], "renew_aborted")
        self.assertIn("saving it to OUTBOX failed: disk full; the old lead is not killed with its input box unsaved",
                      events[-1]["text"])
        self.assertNotIn("renewing", self.labels()["t1"])
        self.assertEqual([t["address"] for t in desk.desk_leads(self.d)], ["t1"])

    def test_each_renewal_saves_its_own_box(self):

        p = {"old_ref": "Scratch / lead (hub-node/t1)", "old": "t1", "new": "t41", "space": "Scratch", "name": "lead"}
        a, saved_a = desk.left_text(self.d, p, f"{RULE}\n❯ yes do it\n{RULE}\n", NOW, "a suggested prompt")
        b, saved_b = desk.left_text(self.d, p, f"{RULE}\n❯ no wait, use the other branch\n{RULE}\n", NOW + MIN)
        self.assertEqual((saved_a, saved_b), (True, True))
        files = sorted((self.d / "OUTBOX").glob("*input-box-t1-at-*.md"))
        self.assertEqual(len(files), 2)
        body = "".join(f.read_text() for f in files)
        self.assertIn("> yes do it", body)
        self.assertIn("> no wait, use the other branch", body)
        again, saved = desk.left_text(self.d, p, f"{RULE}\n❯ yes do it\n{RULE}\n", NOW)
        self.assertTrue(saved)
        self.assertIn("already saved for HQ", again[-1])
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*input-box-t1-at-*.md"))), 2)

    def test_an_old_box_that_changed_since_the_gates_keeps_the_old_lead(self):
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it\n{RULE}\n")
        self.new_lead_becomes_ready("t41")
        lines, _ = self.renew(apply=True, budget=0)
        self.assertIn("in progress", "\n".join(lines))
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it now\n{RULE}\n")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "renew_aborted")
        self.assertIn("the old lead's input box changed since the gates read it ('yes do it', now 'yes do it now')",
                      events[-1]["text"])
        self.assertNotIn("kill t1", self.calls())

    def test_the_old_box_is_read_twenty_seconds_apart_once_per_renewal(self):
        (self.world / "read" / "t1.txt").write_text(f"{RULE}\n❯ yes do it\n{RULE}\n")
        self.new_lead_becomes_ready("t41")
        slept, real = [], desk.time.sleep
        desk.OLD_BOX_RECHECK_S = 20
        desk.time.sleep = slept.append
        try:
            lines, events = self.renew(apply=True)
        finally:
            desk.time.sleep = real
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        self.assertEqual([s for s in slept if s >= 1], [20])

    def test_an_empty_old_box_saves_nothing(self):
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        self.assertFalse(list((self.d / "OUTBOX").glob("*input-box*")))

    def test_a_failed_topic_move_keeps_the_old_lead(self):
        (self.world / "tg_has_handover").touch()
        (self.world / "tg_fail").write_text("Error: The Telegram hub could not be reached.\n")
        self.new_lead_becomes_ready("t41")
        _, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "renew_failed")
        self.assertIn("handover --from t1 --to t41 failed: Error: The Telegram hub", events[-1]["text"])
        self.assertNotIn("kill t1", self.calls())
        self.assertIn("kill t41", self.calls())
        self.assertNotIn("renewing", self.labels()["t1"])

    def test_an_older_handover_without_to_abandons_the_renewal(self):
        (self.world / "tg_has_handover").touch()
        (self.world / "tg_old_handover").write_text(
            "herdr_telegram.py: error: unrecognized arguments: --to t41\n")
        self.new_lead_becomes_ready("t41")
        _, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "renew_failed")
        self.assertIn("unrecognized arguments: --to", events[-1]["text"])
        self.assertNotIn("kill t1", self.calls())

    def test_an_old_lead_without_a_topic_is_still_renewed(self):
        (self.world / "tg_has_handover").touch()
        (self.world / "tg_no_topic").write_text("Error: No Telegram topic is linked to terminal t1.\n")
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        self.assertIn("telegram: t1 had no topic; nothing moved", lines)
        self.assertIn("kill t1", self.calls())

    def test_no_herdr_telegram_renews_without_telegram(self):
        self.config({"telegram_move": [str(self.tmp / "nowhere" / "herdr-telegram"), "handover", "--from",
                                       "{old}", "--to", "{new}"]})
        self.new_lead_becomes_ready("t41")
        lines, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "lead_renewed")
        self.assertTrue(any("not found; nothing moved" in l for l in lines))

    def test_old_lead_becomes_busy_before_the_kill_aborts(self):
        self.new_lead_becomes_ready("t41", old_change={"status": {"state": "working"}, "turn": 6})
        lines, events = self.renew(apply=True)
        self.assertEqual([e["kind"] for e in events], ["renew_start", "renew_aborted"])
        self.assertIn("the old lead became busy (working, turn 6)", events[-1]["text"])
        self.assertIn("kill t41", self.calls())
        self.assertNotIn("kill t1", self.calls())
        self.assertNotIn("renewing", self.labels()["t1"])
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual([i.id for i in st.group("Live sessions")], ["lead-t1"])
        state = json.loads((desk.STATE_DIR / "renew-state.json").read_text())
        self.assertEqual(state["desks"][str(self.d)].get("failures"), None)
        self.assertEqual(state["pending"], None)

    def test_a_draft_typed_into_the_old_lead_meanwhile_aborts(self):
        self.new_lead_becomes_ready("t41")
        orig = (self.world / "read" / "t1.txt")

        reads = []

        def typed(*a, **k):
            reads.append(1)
            if len(reads) > 1:
                orig.write_text(f"{RULE}\n❯ wait, one more thing: before you go, move the backup job to the "
                                f"new host as well\n{RULE}\n")
            return real(*a, **k)

        real = desk.input_draft
        desk.input_draft = typed
        try:
            _, events = self.renew(apply=True)
        finally:
            desk.input_draft = real
        self.assertEqual(events[-1]["kind"], "renew_aborted")
        self.assertIn("wait, one more thing", events[-1]["text"])
        self.assertNotIn("kill t1", self.calls())

    def test_spawn_fails_twice_then_hands_up_and_stops(self):
        (self.world / "refuse_spawn").touch()
        _, events = self.renew(apply=True)
        self.assertEqual(events[-1]["kind"], "renew_failed")
        self.assertNotIn("renewing", self.labels()["t1"])
        self.assertNotIn("kill t1", self.calls())
        out = self.verdict(now=NOW + HOUR)
        self.assertIn("a renewal was attempted here at", out)
        _, events = self.renew(apply=True, now=NOW + 7 * HOUR)
        self.assertEqual(events[-1]["kind"], "renew_failed")
        handups = list((self.d / "OUTBOX").glob("*.md"))
        self.assertEqual(len(handups), 1)
        self.assertIn("Lead renewal failed 2 times", handups[0].read_text())
        out = self.verdict(now=NOW + 20 * HOUR)
        self.assertIn("verdict: refused: 2 failed renewals here: stopped, handed up", out)
        _, events = self.renew(apply=True, now=NOW + 20 * HOUR)
        self.assertEqual(events, [])
        self.assertEqual(len((self.world / "spawns.jsonl").read_text().splitlines()), 2)

    def test_new_lead_never_idle_fails_after_the_verify_timeout(self):
        self.config({"verify_timeout_s": 300})
        lines, events = self.renew(apply=True, budget=1)
        self.assertEqual([e["kind"] for e in events], ["renew_start"])
        self.assertIn("in progress: the new lead has not finished its first turn", "\n".join(lines))
        self.assertTrue(self.labels()["t1"]["renewing"])
        self.assertIn("renewal in progress", self.verdict(now=NOW + MIN))
        _, events = self.renew(apply=True, now=NOW + 2 * MIN, budget=1)
        self.assertEqual(events, [])
        _, events = self.renew(apply=True, now=NOW + 6 * MIN, budget=1)
        self.assertEqual([e["kind"] for e in events], ["renew_failed"])
        self.assertIn("kill t41", self.calls())
        self.assertNotIn("kill t1", self.calls())
        self.assertNotIn("renewing", self.labels()["t1"])

    def test_a_later_pass_finishes_a_renewal_in_progress(self):
        self.renew(apply=True, budget=1)
        self.new_lead_becomes_ready("t41")
        _, events = self.renew(apply=True, now=NOW + 2 * MIN)
        self.assertEqual([e["kind"] for e in events], ["lead_renewed"])
        self.assertIn("kill t1", self.calls())


class RateLimits(RenewCase):
    def setUp(self):
        super().setUp()
        self.d2 = self.tmp / "desks" / "scratch" / "second"
        call("init", str(self.d2), "--space", "Scratch", "--title", "second")
        self.add_lead("t2", self.d2, pid=300, name="second")

    def test_one_renewal_per_pass(self):
        self.new_lead_becomes_ready("t42")
        lines, events = desk.renew(apply=True, budget_s=5, now=NOW, proc_root=str(self.proc), hq_out=self.hq)
        self.assertEqual([e["kind"] for e in events], ["renew_start", "lead_renewed"])
        self.assertEqual(len((self.world / "spawns.jsonl").read_text().splitlines()), 1)
        self.assertIn("would renew (one renewal per pass; later)", "\n".join(lines))

    def test_none_within_six_hours_at_the_same_desk(self):
        self.new_lead_becomes_ready("t42")
        self.renew(apply=True)

        self.set_get("t42", created_ms=NOW - 100 * HOUR, status_ms=NOW - HOUR)
        (self.world / "read" / "t42.txt").write_text(EMPTY_BOX)
        out = self.verdict(now=NOW + 5 * HOUR)
        self.assertIn("a renewal was attempted here at", out)
        self.assertIn("verdict: would renew", self.verdict(now=NOW + 7 * HOUR))

    def test_a_stale_lead_refused_for_a_day_is_reported_once(self):
        self.set_get("t2", status={"state": "working"})
        self.process(301, 300, self.old_bin)
        self.config({"max_age_hours": 1000})
        _, events = desk.renew(self.d2, apply=True, now=NOW, proc_root=str(self.proc))
        self.assertEqual(events, [])
        _, events = desk.renew(self.d2, apply=True, now=NOW + 25 * HOUR, proc_root=str(self.proc))
        self.assertEqual([e["kind"] for e in events], ["lead_renew_blocked"])
        self.assertIn("it is working", events[0]["text"])
        _, events = desk.renew(self.d2, apply=True, now=NOW + 26 * HOUR, proc_root=str(self.proc))
        self.assertEqual(events, [])


class WatchHook(RenewCase):
    def test_disabled_by_default(self):
        (desk.CONFIG_DIR / "renew.json").unlink()
        self.assertEqual(desk.watch_renew(self.hq, NOW, proc_root=str(self.proc)), [])
        self.assertEqual(self.calls(), [])

    def test_enabled_renews_and_reports(self):
        self.config({"enabled": True})
        self.new_lead_becomes_ready("t41")
        events = desk.watch_renew(self.hq, NOW, proc_root=str(self.proc))
        self.assertEqual([e["kind"] for e in events], ["renew_start", "lead_renewed"])
        self.assertIn("renew: ", (desk.STATE_DIR / "watch.log").read_text())

    def test_a_bad_config_does_not_stop_the_watch(self):
        (desk.CONFIG_DIR / "renew.json").write_text("{nope")
        self.assertEqual(desk.watch_renew(self.hq, NOW, proc_root=str(self.proc)), [])
        self.assertIn("renew: DeskError", (desk.STATE_DIR / "watch.log").read_text())

    def test_hq_session_skips_a_lead_being_renewed(self):
        data = json.loads((self.world / "ls.json").read_text())
        data["terminals"].append({"address": "t9", "name": "hq", "state": "live", "agent": "claude-code"})
        data["terminals"].append({"address": "t10", "name": "hq", "state": "live", "agent": "claude-code"})
        (self.world / "ls.json").write_text(json.dumps(data))
        self.set_labels("t9", desk=str(self.hq), renewing="2026-12-04T00:00:00Z")
        self.set_labels("t10", desk=str(self.hq))
        self.assertEqual(desk.hq_session(self.hq), "t10")


class Cli(RenewCase):
    def test_cli_dry_run_by_default(self):
        code, out, err = call("renew", "--desk", str(self.d))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Scratch / lead (hub-node/t1)", out)
        self.assertIn("verdict:", out)
        self.assertNotIn("label t1", self.calls())
        with self.assertRaises(SystemExit):
            call("renew", "--dry-run", "--apply")
