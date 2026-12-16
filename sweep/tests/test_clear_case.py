'test clear case'
import datetime as dt
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from world import sweep  # noqa: E402
from test_verdicts import HOUR, NOW, ctx, ids, term, wt  # noqa: E402

DAY = 24 * HOUR

FAKE_HC = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HC_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
data = json.load(open(os.environ["FAKE_HC_DATA"]))
if args[0] == "ls":
    print(json.dumps(data["ls"]))
elif args[0] == "get":
    print(json.dumps(dict(data["get"][args[1].removeprefix("hub-node/")], state="live")))
elif args[0] == "label":
    labels = data["get"][args[1].removeprefix("hub-node/")]["labels"]
    labels.update(pair.split("=", 1) for pair in args[2:])
    with open(os.environ["FAKE_HC_DATA"], "w") as fh:
        json.dump(data, fh)
elif args[0] in ("send", "kill", "rm"):
    print("{}")
elif args[0] == "exec":
    m = args[args.index("--on") + 1]
    if m not in [p["name"] for p in data["ls"].get("machines", []) if p["state"] == "connected"]:
        sys.exit(4)
    cmd = args[args.index("--") + 1:]
    sys.exit(subprocess.run(cmd, env=dict(os.environ, DESK_MACHINE=m),
                            stdin=None if "-i" in args else subprocess.DEVNULL).returncode)
else:
    sys.exit(1)
'''
FAKE_GH = '''#!/bin/sh
[ "$1 $2" = "pr list" ] && { echo "[]"; exit 0; }
exit 1
'''


def cctx(**kw):
    c = ctx(**kw)
    c.update(clear_days=3, unreachable=set())
    return c


def clear(terminals, c=None):
    return {v["id"]: v for v in sweep.judge_terminals(terminals, c or cctx(), sweep.CLEAR_CHECKS)}


def old(qid, **kw):

    return term(qid, status_ms=NOW - 5 * DAY, **kw)



def utc_day():

    return dt.datetime.now(dt.timezone.utc).date().isoformat()

class ClearCase(unittest.TestCase):
    def test_quiet_for_n_days_closes_and_the_threshold_is_the_configs(self):
        self.assertEqual(clear([old("hub-node/t1")])["hub-node/t1"]["kind"], "close")
        v = clear([term("hub-node/t1", status_ms=NOW - 2 * DAY)])["hub-node/t1"]
        self.assertEqual(ids(v), ["C2"])
        c = cctx()
        c["clear_days"] = 1.5
        self.assertEqual(clear([term("hub-node/t1", status_ms=NOW - 2 * DAY)], c)["hub-node/t1"]["kind"], "close")
        self.assertEqual(ids(clear([old("hub-node/t1", state="working")])["hub-node/t1"]), ["C2"])

    def test_wording_does_not_keep_in_the_clear_case_but_structure_does(self):
        asking = old("hub-node/t1", final="Done. Want me to open the PR? Let me know.")
        self.assertEqual(ids(sweep.judge_terminals([asking], cctx())[0]), ["T5"])
        self.assertEqual(clear([asking])["hub-node/t1"]["kind"], "close")
        cases = {
            "C3": old("hub-node/t1", labels={"role": "lead"}),
            "T9": old("hub-node/t1", labels={"needs-owner": "k"}),
            "C5": old("hub-node/t1", labels={"waiting-on": "hub-node/t9", "waiting-for": "go"}),
            "C7": old("hub-node/t1", telegram_link="Tooling topic"),
        }
        for check, t in cases.items():
            self.assertEqual(ids(clear([t])["hub-node/t1"]), [check], check)
        t = old("hub-node/t1", open_asks=[{"key": "q", "desk": "/d", "machine": "hub-node"}])
        self.assertEqual(ids(clear([t])["hub-node/t1"]), ["T9"])

    def test_telegram_unknown_or_open_asks_unknown_keep(self):
        self.assertEqual(ids(clear([old("hub-node/t1")], dict(cctx(), telegram_ok=False))["hub-node/t1"]), ["C7"])
        self.assertEqual(ids(clear([old("hub-node/t1")], dict(cctx(), asks_unknown={"hub-node"}))["hub-node/t1"]), ["T9"])
        self.assertEqual(clear([old("model-node/t1")], dict(cctx(), asks_unknown={"hub-node"}))["model-node/t1"]["kind"], "close")

    def test_unsaved_work_keeps_but_an_open_pr_does_not(self):
        rows = [wt("/w/dirty", machine="hub-node", dirty_count=2),
                wt("/w/ahead", machine="hub-node", ancestor_of_default=False, remote_ref_containing=None,
                   unpushed_count=3),
                wt("/w/pr", machine="hub-node", prs_by_branch=[{"number": 7, "state": "OPEN", "url": "u"}]),
                wt("/w/main", machine="hub-node", is_main=True, dirty_count=1)]
        c = cctx(worktrees=rows)
        got = clear([old("hub-node/t1", cwd="/w/dirty"), old("hub-node/t2", cwd="/w/ahead/src"),
                     old("hub-node/t3", cwd="/w/pr"), old("hub-node/t4", cwd="/w/main")], c)
        self.assertEqual(ids(got["hub-node/t1"]), ["C6"])
        self.assertEqual(ids(got["hub-node/t2"]), ["C6"])
        self.assertEqual(got["hub-node/t3"]["kind"], "close")
        self.assertEqual(got["hub-node/t4"]["kind"], "close")
        self.assertEqual(ids(clear([old("lab-node/t1")], dict(c, unreachable={"lab-node"}))["lab-node/t1"]),
                         ["C6"])

    def test_protected_and_a_staying_child_keep(self):
        c = cctx(protected={"hub-node/t1": "This is the sweeping session's own terminal."})
        self.assertEqual(ids(clear([old("hub-node/t1")], c)["hub-node/t1"]), ["T4"])
        got = clear([old("hub-node/t1"), old("hub-node/t2", parent_id="hub-node/t1", labels={"role": "lead"})])
        self.assertEqual(ids(got["hub-node/t1"]), ["T6"])


class JudgedOnItsOwnMachine(unittest.TestCase):
    def test_mac_terminals_are_judged_on_the_mac_only(self):
        saved = sweep.LOCAL
        try:
            sweep.LOCAL = "hub-node"
            c = dict(cctx(), judged_elsewhere={"mac"})
            [v] = sweep.judge_terminals([old("mac/t1")], c)
            self.assertEqual(ids(v), ["T0"])
            self.assertIn("Judged on the Mac", v["reasons"][0]["why"])
            self.assertEqual(ids(clear([old("mac/t1")], c)["mac/t1"]), ["T0"])
            self.assertEqual(clear([old("model-node/t1")], c)["model-node/t1"]["kind"], "close")
        finally:
            sweep.LOCAL = saved


class DeskGroups(unittest.TestCase):
    def lead(self, qid, desk):
        return term(qid, labels={"role": "lead", "desk": desk})

    def test_project_folders_go_to_the_desks_lead_on_the_same_machine(self):
        terms = [self.lead("model-node/t162", "/d/product/planner"),
                 term("model-node/t53", labels={"desk": "/d/product/planner/projects/plate-counter"}),
                 term("model-node/t54", labels={"desk": "/d/product/planner"}),
                 term("lab-node/t2", labels={"desk": "/d/product/planner"}),
                 term("model-node/t55"),
                 term("model-node/t56", app="python3", labels={"desk": "/d/product/planner"}),
                 term("mac/t9", labels={"desk": "/d/x"})]
        groups = sweep.desk_groups(terms, skip={"mac"})
        self.assertEqual([(g["machine"], g["desk"], (g["lead"] or {}).get("id")) for g in groups],
                         [("lab-node", "/d/product/planner", None),
                          ("model-node", "/d/product/planner", "model-node/t162")])
        self.assertEqual(sorted(t["id"] for t in groups[1]["members"]), ["model-node/t162", "model-node/t53", "model-node/t54"])

    def test_deepest_lead_wins(self):
        terms = [self.lead("hub-node/t1", "/d/a"), self.lead("hub-node/t2", "/d/a/sub"),
                 term("hub-node/t3", labels={"desk": "/d/a/sub/p"})]
        [a, sub] = sweep.desk_groups(terms)
        self.assertEqual([t["id"] for t in sub["members"]], ["hub-node/t2", "hub-node/t3"])

    def test_a_proven_lead_beats_a_pending_one_and_a_retired_one_leads_nothing(self):

        terms = [term("hub-node/t1", labels={"role": "lead", "desk": "/d/a", "lead_proof": "retired"}),
                 term("hub-node/t2", labels={"role": "lead", "desk": "/d/a", "lead_proof": "pending"}),
                 term("hub-node/t3", labels={"role": "lead", "desk": "/d/a", "lead_proof": "ok"}),
                 term("hub-node/t4", labels={"desk": "/d/a"})]
        [g] = sweep.desk_groups(terms)
        self.assertEqual(g["lead"]["id"], "hub-node/t3")
        self.assertEqual(sorted(t["id"] for t in g["members"]), ["hub-node/t1", "hub-node/t2", "hub-node/t3", "hub-node/t4"])
        [g] = sweep.desk_groups(terms[:2] + terms[3:])
        self.assertEqual(g["lead"]["id"], "hub-node/t2")
        [g] = sweep.desk_groups(terms[:1] + terms[3:])
        self.assertIsNone(g["lead"])

    def test_notice_text_and_sending(self):
        terms = [self.lead("hub-node/t1", "/d/a"), old("hub-node/t3", labels={"desk": "/d/a"}),
                 term("hub-node/t4", labels={"desk": "/d/a", "needs-owner": "k"}, status_ms=NOW - 5 * DAY),
                 old("model-node/t5", labels={"desk": "/d/b"}),
                 old("hub-node/t6", app="bash", labels={"desk": "/d/a"})]
        vs = sweep.judge_terminals(terms, cctx(), sweep.CLEAR_CHECKS)
        g = {"terminals": terms, "judged_elsewhere": []}
        meta = {"date": "2026-12-04", "mode": "report only", "days": 3, "applied": False, "outcomes": {}}
        notices = sweep.lead_notices(g, vs, meta, "/r/terminals.md")
        [a, b] = notices
        self.assertTrue(a["text"].startswith("[desk sweep] Sweep 2026-12-04 on "), a["text"])
        self.assertIn("desk /d/a (hub-node), 3 live terminal(s)", a["text"])
        self.assertIn("Would close (1): Product / t3-name (t3).", a["text"])
        self.assertIn("t4-name (t4): open ask", a["text"])
        self.assertIn("t1-name (t1): not quiet long enough, lead", a["text"])
        self.assertIsNone(b["lead"])
        calls, saved = [], sweep.run
        sweep.run = lambda cmd, **kw: calls.append(cmd) or (0, "", "")
        try:
            sweep.send_notices(notices)
        finally:
            sweep.run = saved
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ["hc", "send", "hub-node/t1"] if sweep.LOCAL != "hub-node" else ["hc", "send", "t1"])
        self.assertEqual(a["sent"], "sent")
        text = "\n".join(sweep.render_notices(notices, True))
        self.assertIn("## No lead to tell (1)", text)
        self.assertIn("- /d/b (model-node): Product / t5-name (model-node t5)", text)
        line = sweep.digest_line(dict(g, unreachable=["archive-node"], judged_elsewhere=["mac"]), vs, meta, notices, "/r/t.md")
        self.assertTrue(line.startswith("Sweep 2026-12-04 on "), line)
        self.assertIn("2 to close, 2 kept (idle 3+ days, nothing open) [hub-node 1/3, model-node 1/1]", line)
        self.assertIn("1 desk lead(s) told; 1 desk(s) with no lead to tell; mac judged on the Mac; unreachable: archive-node",
                      line)


class Config(unittest.TestCase):
    def test_defaults_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = sweep.load_config(Path(d) / "none.json")
            self.assertEqual((cfg["apply_enabled"], cfg["clear_idle_days"]), (False, 3))
            bad = Path(d) / "bad.json"
            bad.write_text('{"apply_enabled": "yes"}')
            with self.assertRaises(SystemExit):
                sweep.load_config(bad)
            bad.write_text('{"clear_idle_days": 0}')
            with self.assertRaises(SystemExit):
                sweep.load_config(bad)

    def test_digest_needs_the_hq_data_folder(self):
        with tempfile.TemporaryDirectory() as d:
            path, note = sweep.write_digest("x", f"{d}/hq/data/digest", "2026-12-04")
            self.assertIsNone(path)
            self.assertIn("does not exist", note)
            (Path(d) / "hq/data").mkdir(parents=True)
            path, _ = sweep.write_digest("line one", f"{d}/hq/data/digest", "2026-12-04")
            sweep.write_digest("line two", f"{d}/hq/data/digest", "2026-12-04")
            self.assertEqual(path, Path(d) / "hq/data/digest/sweep-2026-12-04.txt")
            self.assertEqual(path.read_text(), "line two\n")


class ScheduledRunOnHqBot(unittest.TestCase):


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root, self.home, bin_ = root, root / "home", root / "bin"
        bin_.mkdir()
        (self.home / ".config/desk").mkdir(parents=True)
        (self.home / ".config/desk/machine").write_text("hub-node\n")
        (self.home / "desks/hq/data").mkdir(parents=True)
        tg = self.home / ".config/telegram-bridge"
        tg.mkdir(parents=True)
        db = sqlite3.connect(tg / "controller.sqlite3")
        db.execute("create table surface_bindings (binding_id, display_name, target_id, target_type, state, created_at)")
        db.execute("create table callback_actions (operation_id, payload_json, expires_at, action_type, state)")
        db.commit()
        db.close()
        for name, text in (("hc", FAKE_HC), ("gh", FAKE_GH)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        now = int(time.time() * 1000)
        quiet = now - 5 * DAY

        def rec(state, ms, **labels):
            return {"name": "x", "cwd": "/nowhere", "status": {"app": "claude-code", "state": state},
                    "status_ms": ms, "created_ms": now - 10 * DAY, "labels": labels}
        get = {"t2": rec("working", now, role="lead", desk="/d/tooling"),
               "t3": rec("idle", quiet, desk="/d/tooling/projects/x"),
               "t4": rec("done", now - DAY, desk="/d/tooling"),
               "model-node/t7": rec("idle", quiet, desk="/d/product"),
               "mac/t9": rec("idle", quiet, role="lead", desk="/opt/demo/desks/x")}
        data = {"ls": {"machines": [{"name": m, "state": "connected"} for m in ("model-node", "lab-node", "mac")],
                       "terminals": [{"address": a, "state": "live"} for a in get]},
                "get": get}
        (root / "data.json").write_text(json.dumps(data))
        self.log = root / "hc.log"
        self.env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(self.home), "FAKE_HC_LOG": str(self.log),
                    "FAKE_HC_DATA": str(root / "data.json"), "LANG": "C.UTF-8"}

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, **kw):
        (self.home / ".config/sweep").mkdir(parents=True, exist_ok=True)
        (self.home / ".config/sweep/config.json").write_text(json.dumps(kw))

    def sweep(self, *extra, rc=0):
        out = self.root / "terminals.md"
        r = subprocess.run([sys.executable, str(HERE / "tests/world.py"), "terminals", "--out", str(out),
                            "--record", str(self.root / "closed.md"), *extra],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, rc, r.stderr + r.stdout)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return (out.read_text() if out.exists() else ""), calls, r

    def scheduled(self):
        return self.sweep("--clear-only", "--apply-when-enabled", "--notify-leads", "--digest")

    def test_digest_is_named_by_the_utc_day_whatever_the_tz(self):


        self.env["TZ"] = "XXX24"
        folder = self.home / "desks/hq/data/digest"
        for _ in range(2):
            day = utc_day()
            self.scheduled()
            if utc_day() == day:
                break
            shutil.rmtree(folder)
        self.assertEqual(sorted(p.name for p in folder.glob("sweep-*.txt")), [f"sweep-{day}.txt"])

    def test_routed_ask_release_requires_matching_closed_records(self):
        desk = HERE.parent / "desk" / "tests" / "local_cli.py"
        command = self.root / "bin/desk"
        command.write_text(f'#!/bin/sh\nexec python3 "{desk}" "$@"\n')
        command.chmod(0o755)
        remote_desk = self.home / ".local/bin/desk"
        remote_desk.parent.mkdir(parents=True)
        remote_desk.symlink_to(desk)
        registry = self.home / "desks/hq/desks.json"
        data_path = self.root / "data.json"
        base = json.loads(data_path.read_text())
        self.config(apply_enabled=True)
        origin = "Tooling / x (hub-node/t3)"
        cases = [
            ("open", "record is not closed"),
            ("implicit-offline", "destination host or record check unreachable"),
            ("offline", "destination host or record check unreachable"),
            ("unreadable", "record unreadable"),
            ("unparsable", "record unparsable"),
            ("unregistered", "destination path is not registered"),
            ("missing", "record missing"),
            ("outside", "destination is outside ~/desks"),
            ("legacy", "marker does not name an ask"),
            ("wrong-origin", "record does not match the routed ask"),
            ("another-open", "record is not closed"),
            ("closed", None),
        ]
        for case, why in cases:
            with self.subTest(case=case):
                target = (self.root / "remote" if case == "outside" else self.home / "desks") / case
                init = subprocess.run([sys.executable, str(desk), "init", str(target),
                                       "--space", "Work", "--title", "Calendar"],
                                      env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(init.returncode, 0, init.stderr)
                entries = [{"machine": "lab-node", "path": str(target)}]
                registry.write_text(json.dumps({"desks": entries}))
                data_path.write_text(json.dumps(base))

                def file_ask(key, title="Which release slot?"):
                    implicit = case == "implicit-offline"
                    ask = subprocess.run([sys.executable, str(desk), "ask", "--desk", case,
                                          "--key", key, "--kind", "decision",
                                          *([] if implicit else ["--for", origin])],
                                         env=dict(self.env, HC_TERMINAL_ID="t3" if implicit else "t2"), cwd=self.root,
                                         input=f"{title}\nThe original date moved.\n",
                                         capture_output=True, text=True, timeout=60)
                    self.assertEqual(ask.returncode, 0, ask.stderr)
                    return target / f"ASKS/{key}.json"

                record_path = file_ask("release")
                record = json.loads(record_path.read_text())
                self.assertEqual(record["asked_by"]["terminal"], "t3")
                self.assertEqual(record["asked_by"]["machine"], "hub-node")
                if case != "implicit-offline":
                    self.assertEqual(record["asked_by"]["label"], origin)
                self.assertIs(record["cross_desk"], True)
                if case == "another-open":
                    file_ask("other-release", "Which other release slot?")
                data = json.loads(data_path.read_text())
                self.assertNotIn("needs-owner-hosts", data["get"]["t2"]["labels"])
                self.assertIn("needs-owner-hosts", data["get"]["t3"]["labels"])
                if case.endswith("offline"):
                    for peer in data["ls"]["machines"]:
                        if peer["name"] == "lab-node":
                            peer["state"] = "disconnected"
                if case == "legacy":
                    data["get"]["t3"]["labels"]["needs-owner-hosts"] = "lab-node"
                data_path.write_text(json.dumps(data))
                if case == "unregistered":
                    registry.write_text(json.dumps({"desks": [
                        {"machine": "lab-node", "path": str(self.home / "desks/wrong")},
                    ]}))
                if case in {"missing", "unreadable"}:
                    record_path.rename(record_path.with_suffix(".saved"))
                    if case == "unreadable":
                        record_path.mkdir()
                elif case == "unparsable":
                    record_path.write_text("{incomplete")
                elif case in {"closed", "wrong-origin", "another-open"}:
                    record["state"] = "closed"
                    if case == "wrong-origin":
                        record["asked_by"]["terminal"] = "t2"
                    record_path.write_text(json.dumps(record))

                self.log.write_text("")
                report, calls, _ = self.scheduled()
                target.rename(self.root / f"finished-{case}")
                killed = any(c[:2] in (["kill", "t3"], ["rm", "t3"]) for c in calls)
                self.assertEqual(killed, why is None, report)
                if why:
                    self.assertIn(why, report)

    def test_desk_watch_logs_the_same_routed_hold(self):
        desk = HERE.parent / "desk" / "tests" / "local_cli.py"
        registry = self.home / "desks/hq/desks.json"
        target = self.home / "desks/calendar"
        registry.write_text(json.dumps({"desks": [{"machine": "lab-node", "path": str(target)}]}))
        data_path = self.root / "data.json"
        data = json.loads(data_path.read_text())
        data["get"]["t3"]["labels"]["needs-owner-hosts"] = json.dumps([
            ["lab-node", str(target), "release", 123],
        ])
        data_path.write_text(json.dumps(data))
        watch = subprocess.run(
            [sys.executable, str(desk), "watch", "--registry", str(registry), "--out", str(registry.parent)],
            env=dict(self.env, DESK_MACHINE="hub-node"), capture_output=True, text=True, timeout=60)
        self.assertEqual(watch.returncode, 0, watch.stderr)
        log = self.home / ".local/state/desk/watch.log"
        self.assertIn(f"cross-desk ask holds hub-node/t3: lab-node:{target}/ASKS/release.json: record missing",
                      log.read_text())

    def test_report_only_until_apply_enabled(self):
        report, calls, _ = self.scheduled()
        self.assertFalse([c for c in calls if c[0] in ("kill", "rm")])
        self.assertEqual({c[c.index("--on") + 1] for c in calls if c[0] == "exec"}, {"model-node", "lab-node"})
        self.assertIn("## Clear case (report only)", report)
        self.assertIn("apply_enabled is off", report)
        self.assertIn("| hub-node | 1 | 2 |", report)
        self.assertIn("| model-node | 1 | 0 |", report)
        self.assertIn("## Judged on its own machine (1)", report)
        self.assertIn("mac t9): Judged on the Mac", report)
        sends = [c for c in calls if c[0] == "send"]
        self.assertEqual([c[1] for c in sends], ["t2"])
        self.assertIn("desk /d/tooling (hub-node)", sends[0][2])
        self.assertIn("Would close (1): ? / x (t3)", sends[0][2])
        self.assertIn("## No lead to tell (1)", report)
        self.assertIn("- /d/product (model-node)", report)
        [path] = (self.home / "desks/hq/data/digest").glob("sweep-*.txt")
        digest = path.read_text()
        self.assertTrue(digest.startswith("Sweep "), digest)
        self.assertIn("on hub-node (report only): 2 to close, 2 kept", digest)
        self.assertIn("mac judged on the Mac", digest)
        self.assertEqual(digest.count("\n"), 1)

    def test_apply_clear_only_refuses_without_the_flag_and_gathers_nothing(self):
        self.config(apply_enabled=False)
        _, calls, r = self.sweep("--apply", "--clear-only", rc=2)
        self.assertIn("apply_enabled is not true", r.stderr)
        self.assertEqual(calls, [])

    def test_with_apply_enabled_only_the_clear_case_closes(self):
        self.config(apply_enabled=True, clear_idle_days=3)
        report, calls, _ = self.scheduled()
        closed = sorted(c[1] for c in calls if c[0] == "kill")
        self.assertEqual(closed, ["model-node/t7", "t3"])
        self.assertEqual(sorted(c[1] for c in calls if c[0] == "rm"), ["model-node/t7", "t3"])
        self.assertIn("## Clear case (applied)", report)
        self.assertIn("Closed (1): ? / x (t3)", [c for c in calls if c[0] == "send"][0][2])
        self.assertEqual((self.root / "closed.md").read_text().count("<!-- sweep-record"), 2)

