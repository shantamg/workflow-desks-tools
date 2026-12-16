# Review source
'test ci actions'
import contextlib
import json
import os
import stat
import subprocess
from pathlib import Path
from unittest import mock

from test_desk import TmpCase, call, desk

HEAD = "a" * 40
OTHER = "b" * 40
REPO = "demo-org/sample-project"
WF = ".github/workflows/ci.yml"
SEED = "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n    steps:\n      - run: make test\n"


def safe(minutes):

    return SEED.replace("timeout-minutes: 10", f"timeout-minutes: {minutes}")


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def answer(code, body):

    return f"HTTP/2.0 {code} X\r\nContent-Type: application/json\r\n\r\n{json.dumps(body) if body is not None else ''}"


@contextlib.contextmanager
def started():

    procs, real = [], subprocess.Popen

    class Recording(real):
        def __init__(self, args, *a, **kw):
            env = kw.get("env") if kw.get("env") is not None else os.environ
            procs.append(([str(x) for x in args] if isinstance(args, (list, tuple)) else [str(args)],
                          env.get(desk.WORKFLOW_PUSH_ENV)))
            super().__init__(args, *a, **kw)

    with mock.patch.object(subprocess, "Popen", Recording):
        yield procs


class FakeGitHub:


    def __init__(self, case):
        self.case = case
        self.prs = {7: {"number": 7, "state": "open", "merged": False, "html_url": f"https://github.com/{REPO}/pull/7",
                        "head": {"sha": HEAD, "ref": "fix-ci"}},
                    8: {"number": 8, "state": "open", "merged": False, "html_url": f"https://github.com/{REPO}/pull/8",
                        "head": {"sha": OTHER, "ref": "other"}}}
        self.runs = {}
        self.refuse = None
        self.lost = None
        self.die = None
        self.during = None
        self.reruns, self.calls = [], []
        self.pr_list = []

    def run(self, rid, pr=7, status="completed", conclusion="failure", attempt=1):
        self.runs[rid] = {"id": rid, "status": status, "conclusion": conclusion, "run_attempt": attempt,
                          "head_sha": self.prs[pr]["head"]["sha"],
                          "html_url": f"https://github.com/{REPO}/actions/runs/{rid}"}

    def gh(self, args, input=None, repo=None):
        self.calls.append(args)
        if args[:2] == ["api", "-i"]:
            said = self.rest(args[3], args[4])
            if said is None:
                return 1, "", "error connecting to api.github.com: connection reset by peer"
            code, body = said
            return (0 if code < 400 else 1), answer(code, body), "" if code < 400 else f"gh: (HTTP {code})"
        if args[:2] == ["pr", "list"]:
            return 0, json.dumps(self.pr_list), ""
        return 1, "", "unexpected gh call"

    def rest(self, method, path):
        r = f"repos/{REPO}"
        for n, pr in self.prs.items():
            if method == "GET" and path == f"{r}/pulls/{n}":
                return 200, pr
        for rid, run in self.runs.items():
            if method == "GET" and path == f"{r}/actions/runs/{rid}":
                return 200, run
            if method == "POST" and path == f"{r}/actions/runs/{rid}/rerun-failed-jobs":

                self.reruns.append((rid, [(a["key"], a["state"], a["priority"], a["urgent"]["reason"])
                                          for a in self.case.asks() if desk.ACTED_KEY_PREFIX in a["key"]]))
                if self.during:
                    during, self.during = self.during, None
                    during()
                if "before" in (self.lost, self.die):
                    if self.die:
                        raise KeyboardInterrupt
                    return None
                if self.refuse:
                    return self.refuse[0], {"message": self.refuse[1]}
                run.update(status="queued", conclusion=None, run_attempt=run["run_attempt"] + 1)
                if self.die == "after":
                    raise KeyboardInterrupt
                return None if self.lost == "after" else (201, None)
        return 404, {"message": "Not Found"}


class CiCase(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.cd(self.d)
        self.gh = FakeGitHub(self)
        self.addCleanup(setattr, desk, "hq_gh", desk.hq_gh)
        desk.hq_gh = self.gh.gh

    def asks(self):
        return [json.loads(p.read_text()) for p in sorted((self.d / "ASKS").glob("*.json"))] \
            if (self.d / "ASKS").is_dir() else []

    def acted(self):
        return [a for a in self.asks() if a["key"].startswith(desk.ACTED_KEY_PREFIX)]

    def journal(self):
        path = self.d / desk.STATUS_JOURNAL
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def rerun(self, rid=101, pr=7, why="the network dropped mid-install"):
        return call("ci", "rerun", "--repo", REPO, "--pr", str(pr), "--run", str(rid), "--why", why)

    def terminal(self, tid, role):
        world = Path(os.environ["FAKE_HC"])
        (world / "get" / f"{tid}.json").write_text(json.dumps({"name": f"n-{tid}", "address": tid}))
        labels = json.loads((world / "labels.json").read_text()) if (world / "labels.json").exists() else {}
        labels[tid] = {"role": role, "desk": str(self.d)}
        (world / "labels.json").write_text(json.dumps(labels))
        (world / "ls.json").write_text(json.dumps({"terminals": [{"address": t, "name": f"n-{t}"} for t in labels]}))

    def object_to(self, key, choice="Object"):

        ask = json.loads((self.d / "ASKS" / f"{key}.json").read_text())
        option = next(o for o in ask["options"] if desk.option_label(o) == choice)
        res = desk.apply_answer(self.d, {"id": "c" * 24, "via": "portal", "ask_id": f"hub-node:{self.d}:{key}",
                                         "key": key, "desk": str(self.d), "asked_at": ask["asked_at"],
                                         "question": ask["question"], "choice": choice, "text": None,
                                         "answer": option, "answered_at": ask["asked_at"]}, desk.now_ms())
        self.assertEqual(res["result"] in ("delivered", "asker_gone"), True, res)
        return res


class Rerun(CiCase):
    def test_the_report_is_filed_before_the_rerun_and_says_what_was_done(self):
        self.gh.run(101)
        code, out, err = self.rerun()
        self.assertEqual(code, 0, err)
        (rid, seen), = self.gh.reruns
        (key, state, priority, reason), = seen
        self.assertEqual((rid, state, priority, reason), (101, "open", 1, "acted"))
        ask, = self.acted()
        self.assertEqual(ask["key"], key)
        self.assertRegex(key, r"^acted-sample-project-pr7-\d{8}t\d{6}$")
        self.assertTrue(desk.ASK_KEY.fullmatch(key))
        self.assertEqual(ask["options"], ["OK: seen", "Object: stop and wait for me"])
        title, line, undo = ask["question"].split("\n")
        self.assertEqual(title, f"Re-ran the failed tests on {REPO} pull request #7")
        self.assertEqual(undo, "Nothing to undo: it only ran the same tests again")
        for part in ("Why: the network dropped mid-install", f"https://github.com/{REPO}/actions/runs/101",
                     f"https://github.com/{REPO}/pull/7"):
            self.assertIn(part, line)
        self.assertEqual(ask["urgent"], {"reason": "acted", "why": "the network dropped mid-install"})
        self.assertEqual([e["state"] for e in ask["acted"]["actions"]], ["done"])
        self.assertIn(f"- Ask `{key}`", (self.d / "STATUS.md").read_text())
        self.assertEqual(call("check", str(self.d))[0], 0)
        row, = [r for r in self.journal() if r.get("cmd") == "ci-rerun"]
        self.assertEqual((row["result"], row["ask"], row["action"]), ("done", key, "rerun:101:a1"))
        self.assertIn("done: re-ran the failed tests", out)

        self.assertFalse(desk.is_fyi_ask(ask))
        self.assertEqual(desk.ask_delivery_fields(ask)["urgent"]["reason"], "acted")

    def test_refusals_file_nothing_and_rerun_nothing(self):
        cases = [(dict(status="in_progress", conclusion=None), "is in_progress"),
                 (dict(conclusion="success"), "is completed (success)"),
                 (dict(pr=8), "but the head of")]
        for n, (run, said) in enumerate(cases):
            with self.subTest(said=said):
                self.gh.run(200 + n, **run)
                code, _, err = self.rerun(200 + n, pr=7)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
        self.gh.prs[7].update(state="closed")
        self.gh.run(300)
        code, _, err = self.rerun(300)
        self.assertEqual(code, 2)
        self.assertIn("is not open", err)
        self.assertEqual((self.gh.reruns, self.acted()), ([], []))

    def test_a_refusal_from_github_withdraws_the_report_with_its_reason(self):
        self.gh.run(101)
        self.gh.refuse = (403, "Resource not accessible by integration")
        code, _, err = self.rerun()
        self.assertEqual(code, 2)
        self.assertIn("not done: GitHub answered HTTP 403: Resource not accessible by integration", err)
        self.assertEqual(len(self.gh.reruns), 1)
        ask, = self.acted()
        self.assertEqual(ask["state"], "withdrawn")
        self.assertEqual(ask["reason"], "not done: GitHub answered HTTP 403: Resource not accessible by integration")
        self.assertNotIn(ask["key"], (self.d / "STATUS.md").read_text())
        self.assertEqual(self.journal()[-1]["result"], "not done")

        self.gh.refuse = None
        self.assertEqual(self.rerun()[0], 0)
        self.assertEqual(sorted(a["state"] for a in self.acted()), ["open", "withdrawn"])

    def test_a_repeat_call_neither_reruns_nor_reports_twice(self):
        self.gh.run(101)
        self.assertEqual(self.rerun()[0], 0)
        code, out, _ = self.rerun()
        self.assertEqual(code, 0)
        self.assertIn("already re-ran run 101 (attempt 1)", out)
        self.assertEqual((len(self.gh.reruns), len(self.acted()), len(self.acted()[0]["acted"]["actions"])), (1, 1, 1))

    def test_no_answer_keeps_the_report_says_so_and_a_repeat_call_finds_it_done(self):
        self.gh.run(101)
        self.gh.lost = "after"
        code, _, err = self.rerun()
        self.assertEqual(code, 2)
        run = f"https://github.com/{REPO}/actions/runs/101"
        self.assertIn(f"not known whether it happened: gh api POST", err)
        self.assertIn(f"look at {run}", err)
        ask, = self.acted()
        entry, = ask["acted"]["actions"]
        self.assertEqual((ask["state"], entry["state"]), ("open", "unknown"))
        self.assertIn("gave no HTTP answer", entry["error"])
        title, line, _ = ask["question"].split("\n")
        self.assertEqual(title, "Outcome not known: tried to re-run the failed tests on sample-project pull request #7")
        self.assertTrue(line.startswith(f"Not known if it happened (gh api POST"), line)
        self.assertIn(f"look at {run}", line)
        self.assertIn(f"- Ask `{ask['key']}`", (self.d / "STATUS.md").read_text())
        self.assertEqual(self.journal()[-1]["result"], "unknown")

        self.gh.lost = None
        code, out, err = self.rerun()
        self.assertEqual(code, 0, err)
        self.assertIn("already re-ran run 101 (attempt 1)", out)
        ask, = self.acted()
        self.assertEqual(([e["state"] for e in ask["acted"]["actions"]], len(self.gh.reruns)), (["done"], 1))
        self.assertTrue(ask["question"].startswith(f"Re-ran the failed tests on {REPO} pull request #7\n"))

    def test_a_server_error_from_github_keeps_the_report_as_not_known(self):
        self.gh.run(101)
        self.gh.refuse = (502, "Bad Gateway")
        code, _, err = self.rerun()
        self.assertEqual(code, 2)
        ask, = self.acted()
        entry, = ask["acted"]["actions"]
        self.assertEqual((ask["state"], entry["state"]), ("open", "unknown"))
        self.assertIn("502", entry["error"])

    def test_no_answer_before_github_took_it_is_taken_again_in_the_same_report(self):
        self.gh.run(101)
        self.gh.lost = "before"
        self.assertEqual(self.rerun()[0], 2)
        self.assertEqual(self.acted()[0]["acted"]["actions"][0]["state"], "unknown")
        self.gh.lost = None
        code, out, err = self.rerun()
        self.assertEqual(code, 0, err)
        self.assertIn("its outcome was not known: asking GitHub", out)
        ask, = self.acted()
        self.assertEqual(([e["state"] for e in ask["acted"]["actions"]], len(self.gh.reruns)), (["done"], 2))

    def test_a_refused_retry_after_an_unknown_first_try_keeps_the_report_open_saying_both(self):

        self.gh.run(101)
        self.gh.lost = "before"
        self.assertEqual(self.rerun()[0], 2)
        self.gh.lost = None
        self.gh.refuse = (403, "Resource not accessible by integration")
        code, _, err = self.rerun()
        self.assertEqual(code, 2)
        self.assertIn("not known whether it happened", err)
        self.assertIn("GitHub answered HTTP 403: Resource not accessible by integration", err)
        ask, = self.acted()
        entry, = ask["acted"]["actions"]
        self.assertEqual((ask["state"], entry["state"]), ("open", "unknown"))
        self.assertEqual([a["outcome"] for a in entry["attempts"]], ["unknown", "refused"])
        title, line, _ = ask["question"].split("\n")
        self.assertTrue(title.startswith("Outcome not known: tried to re-run"), title)
        self.assertIn("gave no HTTP answer", line)
        self.assertIn("a retry was refused: GitHub answered HTTP 403: Resource not accessible by integration", line)
        self.assertIn(f"look at https://github.com/{REPO}/actions/runs/101", line)
        self.assertIn(f"- Ask `{ask['key']}`", (self.d / "STATUS.md").read_text())
        self.assertEqual(self.journal()[-1]["result"], "unknown")

        self.gh.refuse = None
        self.gh.runs[101]["run_attempt"] = 2
        self.gh.runs[101].update(status="queued", conclusion=None)
        self.assertEqual(self.rerun()[0], 0)
        ask, = self.acted()
        self.assertEqual((ask["state"], ask["acted"]["actions"][0]["state"]), ("open", "done"))
        self.assertNotIn("refused", ask["question"])

    def test_a_second_call_while_the_first_is_acting_refuses_and_acts_not(self):
        self.gh.run(101)
        second = []
        self.gh.during = lambda: second.append(self.rerun())
        code, out, err = self.rerun()
        self.assertEqual(code, 0, err)
        (code2, _, err2), = second
        self.assertEqual(code2, 2)
        self.assertIn("refused: another call is taking this action now (rerun:101:a1)", err2)
        ask, = self.acted()
        self.assertEqual(([e["state"] for e in ask["acted"]["actions"]], len(self.gh.reruns)), (["done"], 1))

    def test_a_call_that_died_is_settled_or_taken_over_by_the_next(self):
        for rid, when, reruns in ((101, "after", 1), (102, "before", 2)):
            with self.subTest(when):
                self.gh.run(rid)
                self.gh.die = when
                with self.assertRaises(KeyboardInterrupt):
                    self.rerun(rid)
                self.gh.die = None
                entry = next(e for a in self.acted() for e in a["acted"]["actions"] if e["id"] == f"rerun:{rid}:a1")
                self.assertEqual(entry["state"], "pending")
                code, out, err = self.rerun(rid)
                self.assertEqual(code, 0, err)
                entry = next(e for a in self.acted() for e in a["acted"]["actions"] if e["id"] == f"rerun:{rid}:a1")
                self.assertEqual((entry["state"], sum(1 for r, _ in self.gh.reruns if r == rid)), ("done", reruns))

    def test_each_action_files_its_own_report(self):
        self.gh.run(101)
        self.gh.run(102)
        self.assertEqual(self.rerun(101)[0], 0)
        self.assertEqual(self.rerun(102, why="a runner went away")[0], 0)
        first, second = sorted(self.acted(), key=lambda a: a["acted"]["actions"][0]["run"])
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual([len(a["acted"]["actions"]) for a in (first, second)], [1, 1])
        self.assertIn("actions/runs/101", first["question"])
        self.assertNotIn("actions/runs/102", first["question"])
        self.assertEqual(second["urgent"]["why"], "a runner went away")

        self.object_to(first["key"], "OK")
        self.assertEqual(sorted(a["state"] for a in self.acted()), ["closed", "open"])

    def test_hqs_watch_pages_the_first_at_once_and_holds_the_next_on_that_pull_request(self):
        start = desk.now_ms()

        def watch_pass(minute):

            at = start + minute * 60_000
            snap = desk.gather_desk({"machine": desk.machine_name(), "path": str(self.d), "local": True},
                                    desk.machine_name())
            desk.owner_alerts(desk.build_view([snap], [], [], at), at, {"quiet_hours": ""})
            f = Path(os.environ["FAKE_HC"]) / "alerts.jsonl"
            sent = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
            return [a["text"] for a in sent if a["sent"]]

        self.gh.run(101)
        self.gh.run(102)
        self.assertEqual(self.rerun(101)[0], 0)
        page, = watch_pass(0)
        self.assertIn("re-ran the failed tests of run 101", page)
        self.assertIn(f"{REPO} pull request #7", page)
        self.assertNotIn("acted", page)
        self.assertEqual(self.rerun(102, why="a runner went away")[0], 0)
        self.assertEqual(len(watch_pass(2)), 1)
        first, second = watch_pass(10)
        self.assertIn("run 102", second)
        self.assertEqual(len(watch_pass(12)), 2)

    def test_a_person_cannot_file_an_acted_ask_by_hand(self):
        code, _, err = call("ask", "--key", "fake", "--priority", "1", "--reason", "acted: re-ran it", stdin="Re-ran\nx")
        self.assertEqual(code, 2)
        self.assertIn('--priority 1 needs --reason "security|money|down', err)
        self.gh.run(101)
        self.rerun()
        key = self.acted()[0]["key"]
        code, _, err = call("ask", "--key", key, "--kind", "decision", stdin="Reworded\nby hand")
        self.assertEqual(code, 2)
        self.assertIn("kept for the reports `desk ci` files", err)

    def test_no_session_withdraws_a_report_by_hand(self):
        self.gh.run(101)
        self.assertEqual(self.rerun()[0], 0)
        key = self.acted()[0]["key"]
        code, _, err = call("ask", "--withdraw", key, "--reason", "moot")
        self.assertEqual(code, 2)
        self.assertIn(f"refused to withdraw `{key}`: it is a bot's report of what it did", err)
        with self.assertRaises(desk.DeskError):
            desk.ask_withdraw(self.d, key, "moot", {}, desk.now_ms())
        code, _, err = call("ask", "--close", key, "--answer", "OK")
        self.assertEqual(code, 2)
        self.assertEqual(self.acted()[0]["state"], "open")

    def label(self, tid, at):

        self.terminal(tid, "worker")
        labels_file = Path(os.environ["FAKE_HC"]) / "labels.json"
        labels = json.loads(labels_file.read_text())
        labels[tid]["desk"] = str(at)
        labels_file.write_text(json.dumps(labels))
        os.environ["HC_TERMINAL_ID"] = tid

    def test_neither_the_filing_desk_nor_hq_nor_another_desk_withdraws_a_report(self):

        hq = self.tmp / "desks" / "hq"
        call("init", str(hq), "--space", "HQ", "--title", "Headquarters")
        other = self.tmp / "desks" / "other"
        call("init", str(other), "--space", "Other", "--title", "other")
        self.gh.run(101)
        self.assertEqual(self.rerun()[0], 0)
        key = self.acted()[0]["key"]
        callers = (("filing desk's folder", self.d, None), ("filing desk's terminal", self.tmp, ("t6", self.d)),
                   ("HQ's folder", hq, None), ("HQ's terminal", self.tmp, ("t7", hq)),
                   ("another desk's folder", other, None), ("another desk's terminal", self.d, ("t8", other)))
        for who, cwd, term in callers:
            with self.subTest(who=who):
                os.environ.pop("HC_TERMINAL_ID", None)
                self.cd(cwd)
                if term:
                    self.label(*term)
                code, _, err = call("ask", "--withdraw", key, "--reason", "taken back", "--desk", str(self.d))
                self.assertEqual(code, 2)
                self.assertIn(f"refused to withdraw `{key}`: it is a bot's report of what it did", err)
                self.assertEqual(json.loads((self.d / "ASKS" / f"{key}.json").read_text())["state"], "open")
        os.environ.pop("HC_TERMINAL_ID", None)
        self.cd(self.d)

    def test_unanswered_it_ends_only_by_hqs_word_never_by_the_desks_fyi_expiry(self):
        self.gh.run(101)
        self.rerun()
        ask, = self.acted()
        asked, hour = ask["asked_at_ms"], 3600 * 1000

        self.assertEqual(desk.asks_expire(self.d, asked + 48 * hour), [])
        self.assertEqual(self.acted()[0]["state"], "open")

        self.assertEqual(desk.acted_expire(self.d, [ask["key"]], asked + 23 * hour), [])
        self.assertEqual(self.acted()[0]["state"], "open")
        lines = desk.acted_expire(self.d, [ask["key"], "no-such-key"], asked + 26 * hour)
        self.assertEqual(lines[0], f"{ask['key']}: withdrawn, expired FYI (24 h after the owner was paged)")
        self.assertEqual(self.acted()[0]["state"], "withdrawn")

    def test_hqs_expiry_pass_ends_only_the_reports_it_paged_a_day_ago(self):
        self.gh.run(101)
        self.gh.run(102, pr=8)
        self.rerun(101)
        self.rerun(102, pr=8)
        paged, unpaged = sorted(self.acted(), key=lambda a: a["acted"]["pr"])
        me = desk.machine_name()
        at = paged["asked_at_ms"]
        desk.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (desk.STATE_DIR / desk.ALERT_STATE).write_text(json.dumps({"acted": {"reports": {
            "k1": {"id": f"{me}:{self.d}:{paged['key']}", "page": "p", "paged_at": desk.iso(at)},
            "k2": {"id": f"{me}:{self.d}:{unpaged['key']}", "page": "q", "paged_at": None}}, "pages": {}}}))
        snap = desk.gather_desk({"machine": me, "path": str(self.d), "local": True}, me)
        desk.expire_fyis_pass([snap], me, at + 23 * 3600 * 1000)
        self.assertEqual([a["state"] for a in (self.ask(paged), self.ask(unpaged))], ["open", "open"])
        snap = desk.gather_desk({"machine": me, "path": str(self.d), "local": True}, me)
        desk.expire_fyis_pass([snap], me, at + 72 * 3600 * 1000)
        self.assertEqual([a["state"] for a in (self.ask(paged), self.ask(unpaged))], ["withdrawn", "open"])

    def test_no_command_line_ends_a_report_however_its_caller_looks(self):

        self.gh.run(101)
        self.rerun()
        key = self.acted()[0]["key"]
        for tid in ("t9", None):
            with self.subTest(terminal=tid):
                if tid:
                    os.environ["HC_TERMINAL_ID"] = tid
                else:
                    os.environ.pop("HC_TERMINAL_ID", None)
                with self.assertRaises(SystemExit) as refused:
                    call("asks", "expire", "--acted-paged", f"{key}=0")
                self.assertEqual(refused.exception.code, 2)
                self.assertEqual(call("asks", "expire")[0], 0)
                self.assertEqual(self.acted()[0]["state"], "open")

    def test_hq_ends_a_report_on_another_machine_by_its_key_alone(self):
        self.gh.run(101)
        self.gh.run(102, pr=8)
        self.rerun(101)
        self.rerun(102, pr=8)

        at = desk.now_ms() - 72 * 3600 * 1000
        for a in self.acted():
            path = self.d / "ASKS" / f"{a['key']}.json"
            path.write_text(json.dumps(dict(a, asked_at=desk.iso(at), asked_at_ms=at)))
        paged, unpaged = sorted(self.acted(), key=lambda a: a["acted"]["pr"])
        self.addCleanup(setattr, desk, "REMOTE_DESK", desk.REMOTE_DESK)
        desk.REMOTE_DESK = str(Path(desk.__file__).resolve())
        desk.STATE_DIR.mkdir(parents=True, exist_ok=True)
        (desk.STATE_DIR / desk.ALERT_STATE).write_text(json.dumps({"acted": {"reports": {
            "k1": {"id": f"model-node:{self.d}:{paged['key']}", "page": "p", "paged_at": desk.iso(at + 2 * 3600 * 1000)},
            "k2": {"id": f"model-node:{self.d}:{unpaged['key']}", "page": "q", "paged_at": None}}, "pages": {}}}))
        snap = {"ok": True, "machine": "model-node", "path": str(self.d), "asks": self.acted()}
        lines, events = desk.expire_fyis_pass([snap], desk.machine_name(), desk.now_ms())
        self.assertEqual([a["state"] for a in (self.ask(paged), self.ask(unpaged))], ["withdrawn", "open"], lines)
        self.assertEqual([e["id"] for e in events], [f"fyi_expired:model-node:{self.d}:{paged['key']}"])

    def ask(self, a):
        return json.loads((self.d / "ASKS" / f"{a['key']}.json").read_text())


class Objection(CiCase):
    def test_ok_closes_it_and_stops_nothing(self):
        self.gh.run(101)
        self.rerun()
        self.object_to(self.acted()[0]["key"], "OK")
        self.assertEqual(self.acted()[0]["state"], "closed")
        self.gh.run(102)
        self.assertEqual(self.rerun(102)[0], 0)

    def test_object_stops_that_kind_in_that_repo_until_the_lead_clears_it(self):
        self.terminal("t5", "lead")
        self.gh.run(101)
        self.rerun()
        key = self.acted()[0]["key"]
        self.object_to(key)

        sends = [json.loads(l) for l in (Path(os.environ["FAKE_HC"]) / "sends.jsonl").read_text().splitlines()]
        self.assertTrue(any(s["target"] == "t5" and key in s["text"] and "Object" in s["text"] for s in sends))
        self.gh.run(102)
        code, _, err = self.rerun(102)
        self.assertEqual(code, 2)
        self.assertIn(f"the owner tapped Object on the report `{key}`", err)
        self.assertIn(f"desk ci clear --repo {REPO} --action rerun", err)
        self.assertEqual((len(self.gh.reruns), len(self.acted())), (1, 1))

        os.environ["HC_TERMINAL_ID"] = "t9"
        self.terminal("t9", "worker")
        code, _, err = call("ci", "clear", "--repo", REPO, "--action", "rerun", "--why", "agreed with him")
        self.assertEqual(code, 2)
        self.assertIn("desk lead's step", err)
        os.environ["HC_TERMINAL_ID"] = "t5"
        code, out, err = call("ci", "clear", "--repo", REPO, "--action", "workflow-push", "--why", "x")
        self.assertEqual(code, 2)
        self.assertIn("no stop on workflow-push", err)
        code, out, err = call("ci", "clear", "--repo", REPO, "--action", "rerun", "--why", "agreed with him")
        self.assertEqual(code, 0, err)
        cleared = self.acted()[0]["acted"]["cleared"]["rerun"]
        self.assertEqual((cleared["why"], "t5" in cleared["by"]), ("agreed with him", True))
        self.assertEqual(self.journal()[-1]["cmd"], "ci-clear")
        self.assertEqual(self.rerun(102)[0], 0)

    def test_hq_hears_of_an_objection(self):
        rec = {"type": "answer", "choice": "Object", "answer": "Object: stop and wait for me"}
        self.assertTrue(desk.acted_objection("acted-x-pr1-20261210t000000", rec))
        self.assertFalse(desk.acted_objection("acted-x-pr1-20261210t000000", dict(rec, choice="OK", answer="OK: seen")))
        self.assertFalse(desk.acted_objection("other-key", rec))
        self.assertFalse(desk.acted_objection("acted-x-pr1-20261210t000000", dict(rec, type="lower")))


class PushWorkflow(CiCase):
    def setUp(self):
        super().setUp()
        self.origin = self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        seed = self.tmp / "seed"
        git(self.tmp, "init", "-q", "-b", "main", str(seed))
        self.commit(seed, "README.md", "hello\n")
        self.commit(seed, WF, SEED)
        git(seed, "push", "-q", str(self.origin), "main")

        self.wt = self.d / "worktrees" / "wf"
        git(self.tmp, "clone", "-q", str(self.origin), str(self.wt))
        git(self.wt, "remote", "set-url", "origin", f"https://github.com/{REPO}.git")
        self.addCleanup(setattr, desk, "CI_TEST_PUSH_URL", None)
        desk.CI_TEST_PUSH_URL = str(self.origin)
        git(self.wt, "checkout", "-q", "-b", "fix-ci")
        self.cd(self.wt)

    def commit(self, repo, path, text):
        f = Path(repo) / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        git(repo, "add", path)
        git(repo, "-c", "user.name=t", "-c", "user.email=user3@example.invalid", "commit", "-q", "-m", f"edit {path}")
        return git(repo, "rev-parse", "HEAD")

    def hook(self, body):

        h = self.origin / "hooks" / "pre-receive"
        h.write_text("#!/bin/sh\n" + body)
        h.chmod(h.stat().st_mode | stat.S_IEXEC)

    def push(self, branch="fix-ci", *more):
        return call("ci", "push-workflow", "--repo", REPO, f"--branch={branch}", "--why", "pin the runner image", *more)

    def remote(self, branch):
        return git(self.origin, "rev-parse", "--verify", "-q", f"refs/heads/{branch}") \
            if subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
                              capture_output=True).returncode == 0 else None

    def test_it_reports_then_pushes_the_branch(self):
        head = self.commit(self.wt, WF, safe(20))

        self.hook(f'ls {self.d}/ASKS/acted-*.json >/dev/null 2>&1 || {{ echo "no report" >&2; exit 1; }}\n')
        code, out, err = self.push()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.remote("fix-ci"), head)
        ask, = self.acted()
        title, line, undo = ask["question"].split("\n")
        self.assertEqual(title, f"Pushed a change to GitHub's test set-up files on {REPO} branch fix-ci")
        self.assertEqual(undo, f"To undo: revert commit {head[:7]} on branch fix-ci: https://github.com/{REPO}/commit/{head}")
        for part in ("Why: pin the runner image", "Files: ci.yml", "No pull request yet",
                     f"https://github.com/{REPO}/commit/{head}"):
            self.assertIn(part, line)
        self.assertRegex(ask["key"], r"^acted-sample-project-fix-ci-\d{8}t\d{6}$")
        self.assertEqual(ask["acted"]["actions"][0]["state"], "done")

        code, out, _ = self.push()
        self.assertEqual(code, 0)
        self.assertIn("already at", out)
        self.assertEqual(len(self.acted()), 1)

    def only_the_push_has_the_flag(self, inherited):

        flag = desk.WORKFLOW_PUSH_ENV
        head = self.commit(self.wt, WF, safe(20))
        seen = self.tmp / "pre-push-env"
        h = self.wt / ".git" / "hooks" / "pre-push"
        h.write_text(f'#!/bin/sh\necho "${{{flag}-unset}}" >> "{seen}"\n')
        h.chmod(h.stat().st_mode | stat.S_IEXEC)
        parent = {k: v for k, v in os.environ.items() if k != flag}
        if inherited is not None:
            parent[flag] = inherited
        with mock.patch.dict(os.environ, parent, clear=True), started() as procs:
            self.assertEqual(self.push()[0], 0)
            self.assertNotIn(flag, os.environ)
        self.assertEqual(self.remote("fix-ci"), head)
        self.assertEqual(seen.read_text(), "1\n")
        self.assertEqual([(argv[0], argv[3], v) for argv, v in procs if v is not None], [("git", "push", "1")])
        self.assertTrue({"ls-remote", "fetch", "rev-parse"} <= {argv[3] for argv, _ in procs if argv[:1] == ["git"]},
                        procs)

        git(self.wt, "push", "-q", str(self.origin), "HEAD:refs/heads/plain")
        self.assertEqual(seen.read_text(), "1\nunset\n")

    def test_only_the_push_asks_the_credential_helper_for_workflow_write(self):
        self.only_the_push_has_the_flag(None)

    def test_an_inherited_flag_reaches_only_the_push(self):
        self.only_the_push_has_the_flag("1")

    def test_an_inherited_flag_of_another_value_reaches_nothing(self):
        self.only_the_push_has_the_flag("0")

    def test_any_desk_command_drops_an_inherited_flag(self):
        flag = desk.WORKFLOW_PUSH_ENV
        with mock.patch.dict(os.environ, {flag: "1"}), started() as procs:
            call("check", str(self.d))
            self.assertNotIn(flag, os.environ)
        self.assertTrue(procs)
        self.assertEqual([argv for argv, v in procs if v is not None], [])

    def test_with_a_pull_request_it_names_it(self):
        head = self.commit(self.wt, WF, safe(20))
        self.gh.pr_list = [{"number": 7, "url": f"https://github.com/{REPO}/pull/7"}]
        self.assertEqual(self.push()[0], 0)
        ask, = self.acted()
        self.assertTrue(ask["question"].startswith(f"Pushed a change to GitHub's test set-up files on {REPO} "
                                                   "pull request #7\n"))
        self.assertIn(f"Pull request: https://github.com/{REPO}/pull/7", ask["question"])
        self.assertIn(f"Commit: https://github.com/{REPO}/commit/{head}", ask["question"])

    def test_refusals_file_nothing_and_push_nothing(self):
        code, _, err = self.push()
        self.assertEqual(code, 2)
        self.assertIn("nothing under .github/workflows changed since origin/main: push it with git", err)
        self.commit(self.wt, "README.md", "changed\n")
        self.assertIn("nothing under .github/workflows", self.push()[2])
        self.commit(self.wt, WF, safe(20))
        for branch in ("main", "master"):
            code, _, err = self.push(branch)
            self.assertEqual(code, 2)
            self.assertIn("default branch (or main or master)", err)
        (self.wt / ".github/workflows/ci.yml").write_text("dirty\n")
        self.assertIn("not committed", self.push()[2])
        git(self.wt, "checkout", "-q", "--", ".")
        code, _, err = call("ci", "push-workflow", "--repo", "demo-org/other", "--branch", "fix-ci", "--why", "x")
        self.assertEqual(code, 2)
        self.assertIn(f"origin is https://github.com/{REPO}.git, not github.com/demo-org/other", err)
        self.assertEqual((self.acted(), self.remote("fix-ci"), self.remote("master")), ([], None, None))

    def test_the_push_goes_only_to_the_repo_named_or_is_refused(self):
        self.commit(self.wt, WF, safe(20))
        elsewhere = self.tmp / "elsewhere.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(elsewhere))
        settings = [("remote.origin.pushurl", str(elsewhere)), ("remote.origin.push", "HEAD:refs/heads/main"),
                    (f"url.{elsewhere}.insteadOf", f"https://github.com/{REPO}.git"),
                    (f"url.{elsewhere}.pushInsteadOf", "https://github.com/"),
                    (f"remote.https://github.com/{REPO}.git.url", str(elsewhere))]
        for name, value in settings:
            with self.subTest(name):
                git(self.wt, "config", name, value)
                code, _, err = self.push()
                git(self.wt, "config", "--unset", name)
                self.assertEqual(code, 2)
                self.assertIn("could send the push somewhere other than "
                              f"https://github.com/{REPO}.git: {name.lower() if name.startswith('remote.origin') else ''}",
                              err)
                self.assertEqual((self.acted(), self.remote("fix-ci")), ([], None))
                self.assertEqual(git(elsewhere, "for-each-ref"), "")

        self.assertEqual(self.push()[0], 0)
        self.assertEqual(self.remote("fix-ci"), git(self.wt, "rev-parse", "HEAD"))

    def test_a_push_that_git_calls_done_but_the_branch_is_not_at_head_stays_not_known(self):
        self.commit(self.wt, WF, safe(20))
        real = desk.git_in
        self.addCleanup(setattr, desk, "git_in", real)
        desk.git_in = lambda cwd, *args, **kw: (subprocess.CompletedProcess(args, 0, "", "") if args[0] == "push"
                                               else real(cwd, *args, **kw))
        code, _, err = self.push()
        self.assertEqual(code, 2)
        self.assertIn("git push said done, but fix-ci at", err)
        ask, = self.acted()
        self.assertEqual((ask["state"], ask["acted"]["actions"][0]["state"]), ("open", "unknown"))

    def test_a_commit_made_after_the_check_is_not_pushed(self):

        checked = self.commit(self.wt, WF, safe(20))
        real = desk.git_in
        self.addCleanup(setattr, desk, "git_in", real)
        moved = []

        def git_in(cwd, *args, **kw):
            if args[0] == "push" and not moved:
                moved.append(self.commit(self.wt, WF, SEED.replace("on: push", "on: pull_request_target")
                                         + "      - run: echo ${{ secrets.DEPLOY_KEY }}\n"))
            return real(cwd, *args, **kw)

        desk.git_in = git_in
        code, out, err = self.push()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(moved), 1)
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), moved[0])
        self.assertEqual(self.remote("fix-ci"), checked)
        ask, = self.acted()
        entry, = ask["acted"]["actions"]
        self.assertEqual((entry["head"], entry["state"]), (checked, "done"))
        self.assertIn(checked, ask["question"])
        self.assertNotIn(moved[0], ask["question"])

    def test_a_branch_name_is_checked_before_anything_is_filed(self):
        self.commit(self.wt, WF, safe(20))
        git(self.wt, "checkout", "-q", "-b", "other")
        git(self.wt, "checkout", "-q", "fix-ci")
        for branch in ("@{-1}", "fix-ci@{1}", "HEAD", "-x", "--force", "a b", "a..b", "x.lock", "refs/heads/x", "",
                       "caf\u00e9", "a~1", "a^", "a:b"):
            with self.subTest(branch):
                code, _, err = self.push(branch)
                self.assertEqual(code, 2)
                self.assertIn("refused:", err)
                self.assertIn("branch name", err)
        self.assertEqual((self.acted(), self.gh.calls), ([], []))
        self.assertEqual(git(self.origin, "for-each-ref", "refs/heads/"), git(self.origin, "for-each-ref", "refs/heads/main"))

    def test_a_failed_push_withdraws_the_report_with_gits_error(self):
        self.commit(self.wt, WF, safe(20))
        self.hook('echo "pushes are closed today" >&2\nexit 1\n')
        code, _, err = self.push()
        self.assertEqual(code, 2)
        ask, = self.acted()
        self.assertEqual(ask["state"], "withdrawn")
        self.assertTrue(ask["reason"].startswith("not done: "), ask["reason"])
        self.assertNotIn("\n", ask["reason"])
        self.assertIn("pre-receive hook declined", ask["reason"])
        self.assertIsNone(self.remote("fix-ci"))

    def test_a_push_that_timed_out_keeps_the_report_and_a_repeat_call_settles_it(self):
        real = desk.git_in
        self.addCleanup(setattr, desk, "git_in", real)

        def timing_out(landed):
            def git_in(cwd, *args, **kw):
                if args[0] == "push":
                    if landed:
                        real(cwd, *args, **kw)
                    raise subprocess.TimeoutExpired(["git", "push"], kw.get("timeout"))
                return real(cwd, *args, **kw)
            return git_in

        for landed in (True, False):
            with self.subTest(landed=landed):
                head = self.commit(self.wt, WF, safe(20 if landed else 15))
                desk.git_in = timing_out(landed)
                code, _, err = self.push()
                self.assertEqual(code, 2)
                self.assertIn("not known whether it happened", err)
                self.assertIn(f"look at https://github.com/{REPO}/commits/fix-ci", err)
                ask, = [a for a in self.acted() if a["acted"]["actions"][0]["head"] == head]
                entry = ask["acted"]["actions"][-1]
                self.assertEqual((ask["state"], entry["state"]), ("open", "unknown"))
                self.assertIn(f"look at https://github.com/{REPO}/commits/fix-ci", ask["question"])
                self.assertEqual(self.remote("fix-ci") == head, landed)
                desk.git_in = real
                code, out, err = self.push()
                self.assertEqual(code, 0, err)
                ask, = [a for a in self.acted() if a["acted"]["actions"][0]["head"] == head]
                self.assertEqual(ask["acted"]["actions"][-1]["state"], "done")
                self.assertEqual(self.remote("fix-ci"), head)
                self.assertNotIn("not known", ask["question"])

    def test_a_change_not_on_the_list_is_refused_files_nothing_and_pushes_nothing(self):
        self.commit(self.wt, WF, SEED.replace("on: push", "on: pull_request_target")
                    + "      - run: echo ${{ secrets.DEPLOY_KEY }}\n")
        code, _, err = self.push()
        self.assertEqual(code, 2)
        self.assertIn("refused: desk ci pushes only blank lines added or removed, whole-line comments added, removed "
                      "or changed, a job's or a step's own `timeout-minutes:` value lowered, or raised to at most 20, a "
                      "step's GitHub `actions/...` action moved to a higher version; any other change to .github/workflows goes to the owner as an "
                      "ask", err)
        self.assertIn(f"\n  {WF}: line 1: `on: pull_request_target`: not on the list of edits a bot may push unasked "
                      "(it looks like 3 triggers)", err)
        self.assertIn(f"\n  {WF}: line 8: `- run: echo ${{{{ secrets.DEPLOY_KEY }}}}`: not on the list", err)
        self.assertEqual((self.acted(), self.asks(), self.remote("fix-ci"), self.gh.calls), ([], [], None, []))

        self.commit(self.wt, WF, safe(45))
        self.assertIn("raises `timeout-minutes` past 20", self.push()[2])

        head = self.commit(self.wt, WF, safe(15))
        self.assertEqual(self.push()[0], 0)
        self.assertEqual(self.remote("fix-ci"), head)
        self.assertEqual(len(self.acted()), 1)

    def test_the_diff_is_its_own_function_with_the_texts(self):
        base = git(self.wt, "rev-parse", "HEAD")
        self.commit(self.wt, WF, safe(20))
        self.commit(self.wt, ".github/workflows/new.yml", "on: pull_request\n")
        head = git(self.wt, "rev-parse", "HEAD")
        diff = desk.workflow_diff(self.wt, base, head)
        self.assertEqual([(d["path"], d["status"], d["old"], d["new"]) for d in diff],
                         [(WF, "M", SEED, safe(20)), (".github/workflows/new.yml", "A", None, "on: pull_request\n")])
        self.assertEqual(desk.workflow_edit_problems(diff),
                         [".github/workflows/new.yml: adds a workflow file: not on the list of edits a bot may push "
                          "unasked"])
        self.assertEqual(desk.workflow_edit_problems(diff[:1]), [])
