# Review source
'test merge path'
import base64
import contextlib
import io
import json
import os
import random
import subprocess
from pathlib import Path
from unittest.mock import patch

from test_desk import TmpCase, call, desk

HEAD = "a" * 40
OTHER = "b" * 40
TOKEN = "ghs_SECRET_TOKEN_never_printed"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def answer(code, body):

    return f"HTTP/2.0 {code} X\r\nContent-Type: application/json\r\n\r\n{json.dumps(body)}"


class FakeGitHub:


    def __init__(self, repo="demo-workspace-tools"):
        self.repo = repo
        self.slug = f"demo-org/{repo}"
        self.pr = {"number": 7, "state": "open", "merged": False, "draft": True, "title": "Add a thing",
                   "body": "## Why\nBecause.\n\n## What\n- adds the thing\n- and tests it\n",
                   "html_url": f"https://github.com/demo-org/{repo}/pull/7", "head": {"sha": HEAD},
                   "base": {"ref": "main"}, "mergeable_state": "clean"}
        self.default_branch = "main"
        self.statuses = [{"context": "verify/review", "state": "success",
                          "creator": {"login": "demo-review[bot]"},
                          "description": "PASS by Tooling / verify-x (hub-node/t9)"}]

        self.check_runs = [{"name": name, "status": "completed", "conclusion": "success",
                            "app": {"id": 15368}, "started_at": "2026-12-05T10:00:00Z"}
                           for name in ("verify/tests", "verify/full-suite")]
        self.behind_by = 0
        self.review_decision = None
        self.refuse = None
        self.merge_sha = None
        self.calls, self.posted, self.grants, self.merges = [], [], [], []
        self.others = {}
        self.gh_repos = []

    def other(self, number, branch, state="open", merged_at=None):
        self.others[number] = {"number": number, "state": state, "merged_at": merged_at,
                               "merged": bool(merged_at), "head": {"ref": branch, "sha": OTHER}}

    def gh(self, args, input=None, repo=None):
        self.calls.append(args)
        self.gh_repos.append((args, repo))
        if args[:2] == ["api", "-i"]:
            code, body = self.rest(args[3], args[4], json.loads(input) if input else None)
            return (0 if code < 400 else 1), answer(code, body), "" if code < 400 else f"gh: (HTTP {code})"
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps({"reviewDecision": self.review_decision}), ""
        if args[:2] == ["pr", "ready"]:
            self.pr["draft"] = "--undo" in args
            return 0, "", ""
        return 1, "", "unexpected gh call"

    def rest(self, method, path, body):
        r = f"repos/{self.slug}"
        if method == "GET" and path == f"{r}/pulls/{self.pr['number']}":
            return 200, self.pr
        if method == "GET" and path == r:
            return 200, {"default_branch": self.default_branch}
        if method == "GET" and path.startswith(f"{r}/pulls?state=all&head=demo-org:"):
            branch = path.split("head=demo-org:")[1].split("&")[0]
            return 200, [p for p in self.others.values() if p["head"]["ref"] == branch]
        if method == "GET" and path.startswith(f"{r}/pulls/") and path.rsplit("/", 1)[1].isdigit() \
                and int(path.rsplit("/", 1)[1]) in self.others:
            return 200, self.others[int(path.rsplit("/", 1)[1])]
        if method == "GET" and path == f"{r}/compare/main...{HEAD}":
            return 200, {"behind_by": self.behind_by, "ahead_by": 1}
        if method == "GET" and path.startswith(f"{r}/commits/{HEAD}/statuses"):
            return 200, self.statuses
        if method == "GET" and path.startswith(f"{r}/commits/{self.pr['head']['sha']}/check-runs"):
            return 200, {"check_runs": self.check_runs}
        if method == "PUT" and path == f"{r}/pulls/{self.pr['number']}/merge":
            self.merges.append(body)
            if self.refuse:
                return self.refuse[0], {"message": self.refuse[1]}
            if self.pr["draft"]:
                return 405, {"message": "Pull Request is still a draft"}
            if body.get("sha") != self.pr["head"]["sha"]:
                return 409, {"message": "Head branch was modified. Review and try the merge again."}
            self.pr.update(state="closed", merged=True, merge_commit_sha=self.merge_sha)
            return 200, {"merged": True, "sha": self.merge_sha, "message": "Pull Request successfully merged"}
        return 404, {"message": "Not Found"}

    def http(self, method, path, token, body=None):
        self.calls.append((method, path))
        if path == "/app":
            return 200, {"slug": "hq-verifier"}
        if path == "/app/installations":
            return 200, [{"id": 42, "account": {"login": "demo-org"}}]
        if path == "/app/installations/42/access_tokens":
            self.grants.append(body)
            return 201, {"token": TOKEN}
        assert token == TOKEN, "a repo call must carry the installation token"
        if method == "POST" and path.startswith(f"/repos/demo-org/{self.repo}/statuses/"):
            self.posted.append((path.rsplit("/", 1)[1], body))
            return 201, {"id": 1}
        return 404, {"message": "Not Found"}


class MergePathCase(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.cd(self.d)
        self.gh = FakeGitHub()
        self._gh, self._http, self._jwt = desk.hq_gh, desk.github_http, desk.app_jwt
        desk.hq_gh, desk.github_http = self.gh.gh, self.gh.http
        desk.app_jwt = lambda app_id, key: "fake.jwt.sig"
        self.app = self.tmp / "verifier-app"
        self.app.mkdir()
        (self.app / "key.pem").write_text("not a real key\n")
        (self.app / "app-id").write_text("999\n")
        os.environ["DESK_VERIFIER_APP_DIR"] = str(self.app)

    def tearDown(self):
        desk.hq_gh, desk.github_http, desk.app_jwt = self._gh, self._http, self._jwt
        super().tearDown()

    def terminal(self, name, role):
        world = Path(os.environ["FAKE_HC"])
        (world / "get" / "t9.json").write_text(json.dumps({"name": name, "address": "t9"}))
        (world / "labels.json").write_text(json.dumps({"t9": {"role": role}}))
        os.environ["HC_TERMINAL_ID"] = "t9"

    def journal(self):
        path = self.d / desk.STATUS_JOURNAL
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class VerifyPost(MergePathCase):
    def post(self, sha=HEAD):
        return call("verify-post", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", sha)

    def test_a_verifier_posts_verify_review_on_the_exact_head_and_the_journal_names_it(self):
        self.terminal("verify-merge", "worker")
        code, out, err = self.post()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.gh.posted), 1)
        sha, body = self.gh.posted[0]
        self.assertEqual(sha, HEAD)
        self.assertEqual((body["state"], body["context"]), ("success", "verify/review"))
        self.assertIn("verify-merge", body["description"])
        self.assertEqual(self.gh.grants, [{"repositories": ["demo-workspace-tools"], "permissions": {"statuses": "write"}}])
        rec = [r for r in self.journal() if r.get("cmd") == "verify-post"]
        self.assertEqual(len(rec), 1)
        self.assertEqual((rec[0]["repo"], rec[0]["pr"], rec[0]["sha"]), ("demo-workspace-tools", 7, HEAD))
        self.assertIn("verify-merge", rec[0]["who"])
        self.assertNotIn(TOKEN, out + err + (self.d / desk.STATUS_JOURNAL).read_text())

    def test_refused_outside_a_verifier_terminal_and_says_it_is_only_an_accident_guard(self):
        for name, role in (("verify-merge", "lead"), ("merge-prep", "worker")):
            self.terminal(name, role)
            code, _, err = self.post()
            self.assertEqual(code, 2)
            self.assertIn("accident guard, not a security boundary", err)
        os.environ.pop("HC_TERMINAL_ID")
        code, _, err = self.post()
        self.assertEqual(code, 2)
        self.assertIn("no Herdr terminal", err)
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.journal(), [])

    def test_a_head_that_moved_since_the_test_is_refused(self):
        self.terminal("verify-merge", "worker")
        code, _, err = self.post(OTHER)
        self.assertEqual(code, 2)
        self.assertIn(f"its head is now {HEAD}", err)
        self.assertEqual(self.gh.posted, [])

    def test_a_short_sha_and_a_repo_off_the_path_are_refused(self):
        self.terminal("verify-merge", "worker")
        self.assertIn("full 40-character", self.post("abc1234")[2])
        code, _, err = call("verify-post", "--repo", "product", "--pr", "7", "--sha", HEAD)
        self.assertIn("not on the merge path", err)

    def test_full_suite_counts_are_attested_in_the_description_and_the_journal(self):
        self.terminal("verify-merge", "worker")
        counts = ",".join(str(least) for _, _, least in desk.VERIFY_SUITES["demo-workspace-tools"])
        code, out, err = call("verify-post", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD,
                              "--full-suite", counts)
        self.assertEqual(code, 0, err)
        self.assertIn(f"attesting the full suite (full-suite {counts})", out)
        ((_, body),) = self.gh.posted
        self.assertTrue(body["description"].startswith(f"full-suite {counts}; PASS by "))
        self.assertEqual(desk.full_suite_attested("demo-workspace-tools", body["description"]),
                         [int(n) for n in counts.split(",")])
        (rec,) = [r for r in self.journal() if r.get("cmd") == "verify-post"]
        self.assertEqual(rec["full_suite"], [int(n) for n in counts.split(",")])

    def test_a_focused_post_says_so_and_bad_counts_post_nothing(self):
        self.terminal("verify-merge", "worker")
        code, out, _ = self.post()
        self.assertIn("without a full-suite attestation (a focused check)", out)
        self.gh.posted.clear()
        suites = desk.VERIFY_SUITES["demo-workspace-tools"]
        low = ",".join(["0"] + [str(least) for _, _, least in suites[1:]])
        for counts, said in (("471,391", f"needs {len(suites)} test counts"), ("a,b", "needs"),
                             (low, "desk shard 1/5 ran 0, under")):
            with self.subTest(counts=counts):
                code, _, err = call("verify-post", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD,
                                    "--full-suite", counts)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
        self.assertEqual(self.gh.posted, [])
        code, _, err = call("verify-post", "--repo", "demo-interface", "--pr", "7", "--sha", HEAD, "--full-suite", "1")
        self.assertIn("no full suite is defined for demo-interface", err)

    def test_without_the_verifier_key_it_fails_clearly(self):
        self.terminal("verify-merge", "worker")
        os.environ["DESK_VERIFIER_APP_DIR"] = str(self.tmp / "nowhere")
        code, _, err = self.post()
        self.assertEqual(code, 2)
        self.assertIn("no HQ Tooling Verifier app on this machine", err)
        self.assertIn("key.pem and app-id", err)
        self.assertEqual(self.gh.posted, [])


class AppJwt(MergePathCase):
    def test_the_jwt_is_rs256_signed_by_the_key_and_names_the_app(self):
        desk.app_jwt = self._jwt
        key = self.tmp / "k.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], capture_output=True, check=True)
        head, payload, sig = desk.app_jwt("999", key).split(".")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertEqual(json.loads(pad(head))["alg"], "RS256")
        claims = json.loads(pad(payload))
        self.assertEqual(claims["iss"], "999")
        self.assertLessEqual(claims["exp"] - claims["iat"], 600)
        pub = self.tmp / "pub.pem"
        subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)], capture_output=True, check=True)
        (self.tmp / "sig").write_bytes(pad(sig))
        ok = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(self.tmp / "sig")],
                            input=f"{head}.{payload}".encode(), capture_output=True)
        self.assertEqual(ok.returncode, 0, ok.stdout)


class MergeFixture(MergePathCase):
    def setUp(self):
        super().setUp()

        origin, work = self.tmp / "origin.git", self.tmp / "work"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
        for k, v in (("user.email", "user3@example.invalid"), ("user.name", "t")):
            git(work, "config", k, v)
        git(work, "commit", "-q", "--allow-empty", "-m", "base")
        git(work, "remote", "add", "origin", str(origin))
        git(work, "push", "-q", "origin", "main")
        self.clone = self.tmp / "clone"
        subprocess.run(["git", "clone", "-q", str(origin), str(self.clone)], check=True)
        git(work, "commit", "-q", "--allow-empty", "-m", "Merge pull request #7")
        git(work, "push", "-q", "origin", "main")
        self.gh.merge_sha = git(work, "rev-parse", "HEAD")
        git(work, "checkout", "-q", "-b", "elsewhere", "HEAD~1")
        git(work, "commit", "-q", "--allow-empty", "-m", "never pushed to main")
        self.stray = git(work, "rev-parse", "HEAD")
        git(work, "push", "-q", "origin", "elsewhere")
        self._repos = desk.MERGE_REPOS
        desk.MERGE_REPOS = {**desk.MERGE_REPOS, "demo-workspace-tools": {**desk.MERGE_REPOS["demo-workspace-tools"],
                                                                     "clone": str(self.clone)}}
        self.terminal("tooling", "lead")
        clock = patch.object(desk, "now_ms", return_value=desk.iso_ms("2026-12-09T02:30:00Z"))
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def tearDown(self):
        desk.MERGE_REPOS = self._repos
        super().tearDown()

    def enable(self, verdict="Overall: PASS (iv pending: owner)"):
        (self.d / "projects" / "merge-path").mkdir(parents=True, exist_ok=True)
        (self.d / "projects" / "merge-path" / "VERIFY.md").write_text(f"# Verify\n\n{verdict}\n")
        (self.d / "MERGE.json").write_text(json.dumps({"enabled": True}))

    def merge(self, *extra, sha=HEAD):
        return call("merge", "--repo", "demo-workspace-tools", "--pr", str(self.gh.pr["number"]), "--sha", sha, "--asked-for",
                    "^ifcy / note d9c40b", "--awaiting", "desk push.sh to model-node", *extra)

    def merged(self):
        return bool(self.gh.merges)


class Merge(MergeFixture):
    def test_off_until_merge_json_is_on_and_verify_md_passes(self):
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn("MERGE.json does not exist", err)
        self.enable("Overall: FAIL")
        code, _, err = self.merge()
        self.assertIn('does not say "Overall: PASS"', err)
        (self.d / "MERGE.json").write_text(json.dumps({"enabled": False}))
        self.assertIn('lacks "enabled": true', self.merge()[2])
        self.assertFalse(self.merged())

    def test_green_checks_merge_on_the_head_confirm_the_base_and_send_hq_the_report(self):
        self.enable()
        code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.gh.merges, [{"sha": HEAD, "merge_method": "merge"}])
        self.assertFalse(any(c[:2] == ["pr", "merge"] or "--admin" in c for c in self.gh.calls if isinstance(c, list)))
        self.assertIn(["pr", "ready", "7", "-R", "demo-org/demo-workspace-tools"], self.gh.calls)
        self.assertIn("on origin/main", out)
        ask, = desk.read_asks(self.d)
        self.assertEqual(ask["key"], "merged-today-2026-12-08")
        s7 = self.gh.merge_sha[:7]
        rec = next(r for r in self.journal() if r.get("cmd") == "merge")
        report = rec["report"]
        self.assertIn(report, out)
        self.assertEqual(ask["question"], "Merged today\n- Add a thing https://github.com/demo-org/demo-workspace-tools/pull/7")
        self.assertEqual(report.splitlines()[0], "Merged demo-workspace-tools #7")
        for line in ("PR title: Add a thing", "What changed: adds the thing and tests it",
                     "Asked for: ^ifcy / note d9c40b",
                     f"PR: https://github.com/demo-org/demo-workspace-tools/pull/7  (merge commit {s7})",
                     "by Verifier session Tooling / verify-x (hub-node/t9)",
                     "Live: awaiting deploy: desk push.sh to model-node", f"Undo: git revert -m 1 {s7}"):
            self.assertIn(line, report)
        self.assertEqual(ask.get("kind"), "fyi")
        self.assertEqual((rec["head"], rec["merge"], rec["on_base"]), (HEAD, self.gh.merge_sha, True))

    def test_one_evening_summary_per_pacific_day(self):
        self.enable()
        original = dict(self.gh.pr)
        machine = desk.machine_name()

        def merge_at(number, stamp):
            self.clock.return_value = desk.iso_ms(stamp)
            self.gh.pr = dict(original, number=number, title=f"Change {number}",
                              html_url=f"https://github.com/demo-org/demo-workspace-tools/pull/{number}")
            code, _, err = self.merge()
            self.assertEqual(code, 0, err)

        def watch_at(stamp):
            self.clock.return_value = desk.iso_ms(stamp)
            snap = desk.gather_desk({"machine": machine, "path": str(self.d)}, machine)
            return desk.expire_fyis_pass([snap], machine, self.clock.return_value)

        merge_at(7, "2026-12-08T18:00:00Z")
        merge_at(8, "2026-12-09T00:00:00Z")
        watch_at("2026-12-09T01:59:00Z")
        self.assertEqual(desk.read_asks(self.d), [])

        watch_at("2026-12-09T02:00:00Z")
        first, = desk.read_asks(self.d)
        self.assertEqual(first["key"], "merged-today-2026-12-08")
        self.assertEqual(first["state"], "open")

        merge_at(9, "2026-12-09T04:00:00Z")
        updated, = desk.read_asks(self.d)
        self.assertEqual(updated["key"], first["key"])
        self.assertEqual(updated["asked_at"], first["asked_at"])
        self.assertEqual(updated["question"].splitlines(), ["Merged today", *[
            f"- Change {n} https://github.com/demo-org/demo-workspace-tools/pull/{n}" for n in (9, 8, 7)
        ]])

        merge_at(10, "2026-12-09T18:00:00Z")
        self.assertEqual(desk.read_asks(self.d), [updated])
        _, expired = watch_at("2026-12-10T02:00:00Z")
        old, new = desk.read_asks(self.d)
        self.assertEqual((old["key"], old["state"], old["reason"]),
                         (first["key"], "withdrawn", desk.FYI_EXPIRED))
        self.assertEqual((new["key"], new["state"]), ("merged-today-2026-12-09", "open"))
        self.assertEqual(len(expired), 1)
        self.assertEqual(watch_at("2026-12-10T02:01:00Z")[1], [])
        self.assertEqual(desk.read_asks(self.d), [old, new])

    def test_acknowledged_summary_still_gets_later_merges(self):
        self.enable()
        original = dict(self.gh.pr)
        code, _, err = self.merge()
        self.assertEqual(code, 0, err)
        first, = desk.read_asks(self.d)
        key = first["key"]
        stamp = desk.iso_ms("2026-12-09T03:00:00Z")
        ack = {"via": "portal", "id": "a" * 24, "key": key, "answer": "OK",
               "asked_at": first["asked_at"], "answered_at": desk.iso(stamp), "by": "owner"}
        desk.apply_answer(self.d, ack, stamp)
        closed, = desk.read_asks(self.d)
        self.assertEqual(closed["state"], "closed")

        for number, hour in ((8, "04"), (9, "05")):
            self.clock.return_value = desk.iso_ms(f"2026-12-09T{hour}:00:00Z")
            self.gh.pr = dict(original, number=number, title=f"Change {number}",
                              html_url=f"https://github.com/demo-org/demo-workspace-tools/pull/{number}")
            if number == 8:
                code, _, err = self.merge()
            else:
                with patch.object(desk, "write_ask", side_effect=OSError("ask store unavailable")):
                    code, out, err = self.merge()
                self.assertIn("daily merge summary is pending", out)
                machine = desk.machine_name()
                snap = desk.gather_desk({"machine": machine, "path": str(self.d)}, machine)
                desk.expire_fyis_pass([snap], machine, self.clock.return_value)
            self.assertEqual(code, 0, err)
            updated, = desk.read_asks(self.d)
            self.assertEqual(updated["question"].splitlines()[1],
                             f"- Change {number} https://github.com/demo-org/demo-workspace-tools/pull/{number}")
            self.assertEqual(updated, dict(closed, question=updated["question"], edited_at=desk.iso(self.clock.return_value)))
            self.assertNotIn(key, desk.status_ask_keys((self.d / "STATUS.md").read_text()))
        self.assertEqual(len(updated["question"].splitlines()), 4)

    def test_check_output_for_all_existing_repos(self):
        cases = {
            "demo-workspace-tools": ["verify/tests"],
            "demo-quota": ["verify/tests"],
            "demo-interface": ["verify/tests"],
            "demo-meter": ["verify/tests"],
            "demo-relay": ["Python 3.9 on macOS", "Python 3.13 on macOS"],
        }
        for repo, names in cases.items():
            with self.subTest(repo=repo):
                self.gh.slug = f"demo-org/{repo}"
                self.gh.check_runs = [dict(self.gh.check_runs[0], name=name)
                                      for name in names + ["verify/full-suite"]]
                code, out, err = call("merge", "--repo", self.gh.slug, "--pr", "7", "--sha", HEAD, "--check")
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, "\n".join([
                    f"{repo} #7 head aaaaaaa into main:",
                    "  verify/review: ok (success by demo-review[bot]: "
                    "PASS by Tooling / verify-x (hub-node/t9))",
                    *[f"  {name}: ok (success)" for name in names],
                    *(["  full suite: ok (hosted verify/full-suite success)"] if repo == "demo-workspace-tools" else []),
                    "ready to merge (--check: nothing merged)",
                    "",
                ]))
        self.assertFalse(self.merged())

    def test_report_shapes_pass_the_real_ask_validator(self):
        for repo, spec in desk.MERGE_REPOS.items():
            for deploy in ("yes, on hub-node", "awaiting deploy: desk push.sh", "nothing to deploy"):
                for title in ("Add a thing", "Build: use a cache", "Long title " * 25):
                    with self.subTest(repo=repo, deploy=deploy, title=title):
                        pr = dict(self.gh.pr, title=title)
                        report = desk.merge_report(repo, pr, self.gh.merge_sha, HEAD, spec["method"],
                                                   "^ifcy", "verify-x", deploy)
                        desk.check_ask_shape(report, [])
                        self.assertEqual(report.splitlines()[0], f"Merged {repo} #7")
                        self.assertIn(f"Live: {deploy}", report)

    def test_report_failure_is_recorded_and_retry_never_merges_again(self):
        self.enable()
        with patch.object(desk, "write_ask", side_effect=OSError("ask store unavailable")):
            code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertTrue(self.merged())
        self.assertIn("on origin/main", out)
        self.assertIn("ask store unavailable", out)
        self.assertIn("--retry-report", out)
        failure = next(r for r in self.journal() if r.get("cmd") == "merge-report-failed")
        self.assertEqual(failure["error"], "ask store unavailable")
        self.assertFalse(desk.read_asks(self.d))

        retry = ("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--retry-report", "--sha")
        calls_before = list(self.gh.calls)
        self.assertEqual(call(*retry, OTHER)[0], 2)
        for _ in range(2):
            code, _, err = call(*retry, HEAD)
            self.assertEqual(code, 0, err)
        self.assertEqual(self.gh.calls, calls_before)
        self.assertEqual(len(self.gh.merges), 1)
        ask, = desk.read_asks(self.d)
        self.assertEqual(ask["key"], "merged-today-2026-12-08")
        self.assertIn("Add a thing", ask["question"])
        self.assertIn("Live: awaiting deploy: desk push.sh to model-node", call(*retry, HEAD)[1])

    def test_retry_repairs_a_partly_filed_report_and_skips_bad_journal_rows(self):
        self.enable()
        with patch.object(desk, "status_update", side_effect=desk.DeskError("status store unavailable")):
            code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertIn("status store unavailable", out)
        ask, = desk.read_asks(self.d)
        key = ask["key"]
        self.assertNotIn(key, (self.d / "STATUS.md").read_text())

        valid = next(r for r in self.journal() if r.get("cmd") == "merge")
        rng = random.Random(76)
        with (self.d / desk.STATUS_JOURNAL).open("a") as journal:
            journal.write("{broken JSON\n")
            for _ in range(50):
                field = rng.choice(("cmd", "repo", "pr", "head", "on_base", "merge", "report"))
                value = rng.choice((None, [], {}, "not a SHA", 0))
                if field == "report" and isinstance(value, str):
                    value = " "
                journal.write(json.dumps(dict(valid, **{field: value})) + "\n")

        retry = ("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD, "--retry-report")
        code, _, err = call(*retry)
        self.assertEqual(code, 0, err)
        self.assertIn(key, (self.d / "STATUS.md").read_text())
        self.assertEqual(desk.read_asks(self.d), [ask])
        self.assertEqual(len(self.gh.merges), 1)

    def test_a_missing_or_foreign_check_blocks_the_merge(self):
        self.enable()
        cases = [
            ("statuses", [], "verify/review: NOT GREEN (missing)"),
            ("statuses", [{"context": "verify/review", "state": "success", "creator": {"login": "demo-automation[bot]"}}],
             "not demo-review[bot]"),
            ("check_runs", [{"name": "verify/tests", "status": "completed", "conclusion": "success",
                             "app": {"id": 1234568}}], "not from GitHub Actions"),
            ("check_runs", [{"name": "verify/tests", "status": "in_progress", "conclusion": None,
                             "app": {"id": 15368}}], "verify/tests: NOT GREEN (in_progress)"),
        ]
        for field, value, said in cases:
            saved = getattr(self.gh, field)
            setattr(self.gh, field, value)
            code, _, err = self.merge()
            setattr(self.gh, field, saved)
            self.assertEqual(code, 2, said)
            self.assertIn(said, err)
            self.assertIn("not merged", err)
        self.assertFalse(self.merged())

    def test_check_reads_without_the_flag_and_merges_nothing(self):
        code, out, err = call("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD, "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("verify/review: ok", out)
        self.assertIn("ready to merge (--check: nothing merged)", out)
        self.assertFalse(self.merged())

    def test_only_the_lead_merges_and_the_report_needs_its_fields(self):
        self.enable()
        self.terminal("verify-merge", "worker")
        self.assertIn("the lead's step", self.merge()[2])
        self.terminal("tooling", "lead")
        code, _, err = call("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD)
        self.assertIn("--asked-for", err)
        with self.assertRaises(SystemExit) as no_sha, contextlib.redirect_stderr(io.StringIO()) as usage:
            desk.main(["merge", "--repo", "demo-workspace-tools", "--pr", "7", "--asked-for", "^x", "--no-deploy"])
        self.assertEqual(no_sha.exception.code, 2)
        self.assertIn("--sha", usage.getvalue())
        self.assertFalse(self.merged())

    def test_a_merge_commit_not_on_the_base_sends_no_report(self):
        self.enable()
        self.gh.merge_sha = self.stray
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn("does not show it on origin/main", err)
        self.assertEqual(desk.read_asks(self.d), [])
        self.assertFalse(next(r for r in self.journal() if r.get("cmd") == "merge")["on_base"])

    def test_a_child_is_refused_while_its_parent_is_open(self):
        self.enable()
        self.gh.pr["base"]["ref"] = "tooling/parent"
        self.gh.other(5, "tooling/parent")
        for extra in ((), ("--check",)):
            code, _, err = self.merge(*extra)
            self.assertEqual(code, 2)
            self.assertIn("demo-workspace-tools #7 is a child of #5 (tooling/parent), which is still open: a child is not "
                          "merged while its parent is open. After #5 lands: retarget #7 to main "
                          "(`gh pr edit 7 -R demo-org/demo-workspace-tools --base main`), merge main into its branch, "
                          "and have the final head verified", err)
        self.assertFalse(self.merged())

    def test_after_the_parent_lands_a_child_is_told_what_is_still_owed(self):
        self.enable()
        self.gh.pr["base"]["ref"] = "tooling/parent"
        self.gh.other(5, "tooling/parent", state="closed", merged_at="2026-12-10T10:00:00Z")
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn("demo-workspace-tools #7 still targets tooling/parent, the branch of its parent #5, which has landed. "
                      "Still owed: retarget #7 to main", err)
        self.assertIn("merge main into its branch, and have the final head verified", err)
        self.assertFalse(self.merged())

    def test_a_base_that_is_no_pr_branch_is_refused_as_before(self):
        self.enable()
        self.gh.pr["base"]["ref"] = "release"
        self.gh.other(5, "tooling/parent")
        self.assertIn("demo-workspace-tools #7 targets release, not the default branch main", self.merge()[2])
        self.assertFalse(self.merged())

    def test_a_retargeted_child_waits_for_its_recorded_parent(self):
        self.enable()
        self.gh.pr["head"]["ref"] = "tooling/child"
        self.gh.other(5, "tooling/parent")
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:

            f.write(json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": 5, "branch": "tooling/child",
                                "sha": OTHER}).replace("child-of", "child\\u002dof") + "\n")
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn("demo-workspace-tools #7 is a child of #5 (recorded by `desk spawn --child-of`), which is still open",
                      err)
        self.assertFalse(self.merged())
        self.gh.other(5, "tooling/parent", state="closed", merged_at="2026-12-10T10:00:00Z")
        code, _, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertTrue(self.merged())

    def test_a_child_record_of_another_branch_changes_nothing(self):
        self.enable()
        self.gh.pr["head"]["ref"] = "tooling/child"
        self.gh.other(5, "tooling/parent")
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": 5, "branch": "tooling/else",
                                "sha": OTHER}) + "\n"
                    + json.dumps({"cmd": "child-of", "repo": "other-repo", "pr": 5, "branch": "tooling/child",
                                  "sha": OTHER}) + "\n"

                    + json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": [5], "branch": "tooling/else"})
                    + "\n" + json.dumps({"cmd": "child-of", "repo": "other-repo", "pr": 5, "branch": ["x"]}) + "\n")
        code, _, err = self.merge()
        self.assertEqual(code, 0, err)

    def test_unicode_line_separators_inside_a_journal_string_do_not_refuse_the_merge(self):
        self.enable()
        self.gh.pr["head"]["ref"] = "tooling/child"
        with open(self.d / desk.STATUS_JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps({"cmd": "status", "text": "a\u2028b\u2029c\x85d"}, ensure_ascii=False) + "\n")
        code, _, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertTrue(self.merged())

    def test_a_journal_line_that_may_be_this_branchs_record_and_cannot_be_read_refuses_the_merge(self):
        self.enable()
        self.gh.pr["head"]["ref"] = "tooling/child"
        bad = {"not JSON": "{not json", "blank": "  ",
               "nested too deeply": '{"cmd": "child-of", "branch": ' + "[" * 100000 + "]" * 100000 + "}",
               "child-of: branch is not a string": json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": 5,
                                                              "sha": OTHER, "branch": ["tooling/child"]}),
               "child-of: pr is not a number": json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": "5",
                                                          "sha": OTHER, "branch": "tooling/child"})}
        journal = self.d / desk.STATUS_JOURNAL
        for why, line in bad.items():
            with self.subTest(why=why):
                lines = journal.read_text().splitlines() if journal.exists() else []
                journal.write_text("\n".join(lines + [line]) + "\n")
                code, _, err = self.merge("--check")
                self.assertEqual(code, 2)
                self.assertIn(f"line {len(lines) + 1} of the desk's journal", err)
                self.assertIn("so it is not known whether this PR is a child of an open PR", err)
                journal.write_text("".join(f"{x}\n" for x in lines))
        self.assertFalse(self.merged())

    def test_a_recorded_parent_whose_state_is_not_known_refuses_the_merge(self):
        self.enable()
        self.gh.pr["head"]["ref"] = "tooling/child"
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"cmd": "child-of", "repo": "demo-workspace-tools", "pr": 99, "branch": "tooling/child",
                                "sha": OTHER}) + "\n")
        for extra in ((), ("--check",)):
            code, _, err = self.merge(*extra)
            self.assertEqual(code, 2)
            self.assertIn("demo-workspace-tools #7 is recorded as a child of #99 (`desk spawn --child-of`), and GitHub did "
                          "not give the state of #99: a child is not merged while its parent may be open.", err)
        self.assertFalse(self.merged())

    def test_a_journal_that_cannot_be_looked_for_refuses_the_merge(self):
        self.enable()
        journal = self.d / desk.STATUS_JOURNAL
        journal.touch()
        journal.chmod(0)
        self.addCleanup(journal.chmod, 0o644)
        code, _, err = self.merge("--check")
        self.assertEqual(code, 2)
        self.assertIn("could not be read (PermissionError), so it is not known whether this PR is a child", err)
        self.assertNotIn("Permission denied", err)
        self.assertFalse(self.merged())

    def test_a_desk_without_a_journal_merges_as_before(self):
        self.enable()
        journal = self.d / desk.STATUS_JOURNAL
        if journal.exists():
            journal.rename(self.d / "journal.kept")
        code, _, err = self.merge()
        self.assertEqual(code, 0, err)

    def test_a_journal_that_cannot_be_read_refuses_the_merge(self):
        self.enable()
        journal = self.d / desk.STATUS_JOURNAL
        kept = journal.read_text() if journal.is_file() else None
        if kept is not None:
            journal.rename(self.d / "journal.kept")
        journal.mkdir()
        try:
            for extra in ((), ("--check",)):
                code, _, err = self.merge(*extra)
                self.assertEqual(code, 2)
                self.assertIn("could not be read (IsADirectoryError), so it is not known whether this PR is a child "
                              "of an open PR", err)
                self.assertNotIn("Traceback", err)
            self.assertFalse(self.merged())
        finally:
            journal.rmdir()
            if kept is not None:
                (self.d / "journal.kept").rename(journal)

    def test_behind_base_or_a_moved_head_is_refused(self):
        self.enable()
        self.gh.behind_by = 2
        err = self.merge()[2]
        self.assertIn("behind main by 2 commits", err)
        self.assertIn("must be updated", err)
        self.assertIn("re-verified", err)
        self.gh.behind_by = 0
        self.assertIn(f"its head is {HEAD}, not {OTHER}", self.merge(sha=OTHER)[2])
        self.assertFalse(self.merged())

    def test_the_merge_step_never_touches_the_verifier_key(self):
        self.enable()
        os.environ["DESK_VERIFIER_APP_DIR"] = str(self.tmp / "nowhere")
        with patch.object(desk, "verifier_token", side_effect=AssertionError("merge requested a Verifier token")) as token:
            code, _, err = self.merge()
        token.assert_not_called()
        self.assertEqual(code, 0, err)
        for endpoint in ("statuses", "check-runs"):
            self.assertIn(["api", "-i", "-X", "GET",
                           f"repos/demo-org/demo-workspace-tools/commits/{HEAD}/{endpoint}?per_page=100"], self.gh.calls)
        self.assertEqual(self.gh.grants, [])
        self.assertFalse(any(isinstance(c, tuple) for c in self.gh.calls), "a REST call outside gh (Verifier)")

    def test_a_refusal_from_github_is_reported_in_its_own_words(self):
        self.enable()
        self.gh.refuse = (405, "Repository rule violations found\n\nRequired status check \"verify/review\" is expected.")
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn("GitHub refused the merge (HTTP 405): Repository rule violations found", err)
        self.assertIn('Required status check "verify/review" is expected.', err)
        self.assertNotIn("behind", err)
        self.assertEqual(desk.read_asks(self.d), [])
        self.assertIn(["pr", "ready", "--undo", "7", "-R", "demo-org/demo-workspace-tools"], self.gh.calls)
        self.assertIn("put back to draft", err)
        self.assertTrue(self.gh.pr["draft"])

    def test_all_checks_expected_from_github_says_update_and_reverify(self):
        self.enable()
        self.gh.refuse = (405, "Repository rule violations found\n\n2 of 2 required status checks are expected.")
        err = self.merge()[2]
        self.assertIn("(HTTP 405): Repository rule violations found 2 of 2 required status checks are expected.", err)
        self.assertIn('not "out of date"', err)
        self.assertIn("the branch is behind main: it must be updated", err)
        self.assertIn("re-verified and verify/review posted on it", err)


class Squash(MergePathCase):
    def test_telegram_control_squashes_and_its_undo_has_no_m(self):
        report = desk.merge_report("demo-relay", {"number": 3, "title": "t", "body": "Fix it."}, "c" * 40,
                                   HEAD, "squash", "^x", "v", "nothing to deploy")
        self.assertIn("Undo: git revert ccccccc", report)
        self.assertIn("Python 3.9 on macOS and Python 3.13 on macOS ✓", report)


class ConfiguredMerge(MergeFixture):
    slug = "sampleorg/sample"

    def setUp(self):
        super().setUp()
        self.enable()
        self.config = {
            "enabled": True, "verify": "projects/merge-path/VERIFY.md",
            "repos": {self.slug: {
                "login": "SampleBot", "method": "merge", "checks": ["CI Result"],
                "review_label": "codex-review:approved", "require_approval": True,
                "owner_login": "demo-org", "owner_paths": ["/demo-catalog/migrations/*/change.sql"],
                "release_step": "build_complete",
            }},
        }
        self.spec = self.config["repos"][self.slug]
        self.review_log = self.tmp / "review-log.md"
        self.release_dir = self.tmp / "releases"
        self.spec.update(machine=desk.machine_name(), clone=str(self.clone),
                         review_log=str(self.review_log), release_dir=str(self.release_dir))
        self.save_config()
        self.verdict(HEAD, "PASS")
        self.gh.slug = self.slug
        self.gh.pr.update(labels=[{"name": "codex-review:approved"}], user={"login": "SampleBot"},
                          html_url=f"https://github.com/{self.slug}/pull/7")
        self.gh.check_runs[0]["name"] = "CI Result"
        self.files = [{"filename": "docs/example.md"}]
        self.rules = []
        self.login = "SampleBot"
        self.reviews = []
        self.approve("reviewer")

        gh_rest = self.gh.rest

        def rest(method, path, body):
            if method == "GET":
                return {
                    "user": (200, {"login": self.login}),
                    f"repos/{self.slug}/rules/branches/main": (200, self.rules),
                    f"repos/{self.slug}/pulls/{self.gh.pr['number']}/files?per_page=100&page=1": (200, self.files),
                    f"repos/{self.slug}/pulls/{self.gh.pr['number']}/reviews?per_page=100&page=1": (200, self.reviews),
                }.get(path) or gh_rest(method, path, body)
            return gh_rest(method, path, body)

        self.gh.rest = rest

    def save_config(self):
        (self.d / "MERGE.json").write_text(json.dumps(self.config))

    def verdict(self, head, result):
        with self.review_log.open("a") as log:
            log.write(f"- 2026-12-07 10:03 UTC · #7 {head} · {result}; evidence\n")

    def approve(self, who, head=HEAD, state="APPROVED"):
        self.reviews.append({"user": {"login": who}, "state": state, "commit_id": head})

    def merge(self, *extra, sha=HEAD):
        return call("merge", "--repo", self.slug, "--pr", str(self.gh.pr["number"]), "--sha", sha,
                    "--asked-for", "owner accepted the change", *extra)

    def test_example_config_resolves_both_names_and_refuses_when_disabled(self):
        for repo in ("sample", self.slug, self.slug.lower()):
            args = ("merge", "--repo", repo, "--pr", "7", "--sha", HEAD,
                    "--asked-for", "owner accepted the change", "--no-deploy")
            with self.subTest(repo=repo, enabled=True):
                self.config["enabled"] = True
                self.save_config()
                self.assertIn("ready to merge", call(*args, "--check")[1])
            with self.subTest(repo=repo, enabled=False):
                self.config["enabled"] = False
                self.save_config()
                self.gh.calls.clear()
                code, _, err = call(*args)
                self.assertEqual(code, 2)
                self.assertIn('lacks "enabled": true', err)
                self.assertEqual(self.gh.calls, [])
                self.assertIn("ready to merge", call(*args, "--check")[1])
        self.assertFalse(self.merged())

    def test_configured_builtin_short_name_cannot_bypass_the_machine_pin(self):
        self.config["repos"]["demo-org/demo-workspace-tools"] = {
            **self.spec, "machine": "another-machine",
        }
        self.save_config()
        code, _, err = call("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD, "--check")
        self.assertEqual(code, 2)
        self.assertIn("demo-org/demo-workspace-tools must run on another-machine", err)
        self.assertEqual(self.gh.calls, [])

    def test_unknown_repository_is_refused_before_github(self):
        for repo in ("unknown", "another-owner/sample"):
            with self.subTest(repo=repo):
                code, _, err = call("merge", "--repo", repo, "--pr", "7", "--sha", HEAD, "--check")
                self.assertEqual(code, 2)
                self.assertIn("is not on the merge path", err)
        self.assertEqual(self.gh.calls, [])

    def test_ambiguous_short_name_requires_a_full_name(self):
        self.config["repos"]["another-owner/sample"] = self.spec
        self.save_config()
        code, _, err = call("merge", "--repo", "sample", "--pr", "7", "--sha", HEAD, "--check")
        self.assertEqual(code, 2)
        self.assertIn("ambiguous merge path for sample", err)
        self.assertEqual(self.gh.calls, [])
        self.assertIn("ready to merge", self.merge("--check")[1])

    def test_sample_check_output_for_the_two_reported_prs(self):
        self.config["enabled"] = False
        self.save_config()
        self.gh.pr["labels"] = []
        self.reviews.clear()
        with self.review_log.open("a") as log:
            log.write("- 2026-12-04 13:35 UTC · One-off owner review · "
                      "#1672 2222222222222222222222222222222222222222 · codex-review:changes · evidence\n")
        latest = self.release_dir / "111111111111-20261209T010641Z" / "summary.md"
        latest.parent.mkdir(parents=True)
        latest.write_text("# Gateway release 1111111111111111111111111111111111111111\n"
                          "- mode: auto\n- last step: build_complete\n")
        older = self.release_dir / "bbbbbbbbbbbb-20261208T195602Z" / "summary.md"
        older.parent.mkdir()
        older.write_text(f"# Gateway release {OTHER}\n- last step: validate\n")
        invalid = self.release_dir / "bbbbbbbbbbbb-20261210T195602Z" / "summary.md"
        invalid.parent.mkdir()
        invalid.write_text("no gateway release header\n- last step: validate\n")

        for number, sha, review in (
            (1707, "4444444444444444444444444444444444444444", "none for #1707"),
            (1672, "3333333333333333333333333333333333333333", "codex-review:changes at 222222222 (older head), none at 3333333"),
        ):
            with self.subTest(pr=number):
                self.gh.pr.update(number=number, head={"sha": sha})
                code, out, err = self.merge("--check", sha=sha)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, f"sampleorg/sample #{number} head {sha[:7]} into main:\n"
                                      "  codex-review:approved: NOT GREEN (missing)\n"
                                      "  CI Result: ok (success)\n"
                                      f"  review log: {review}\n"
                                      "  last gateway release 111111111111 build_complete\n"
                                      f"blocked: needs an approving review at {sha}\n")
        self.assertFalse(self.merged())

    def test_check_reports_current_verdict_and_unavailable_evidence(self):
        out = self.merge("--check")[1]
        self.assertIn("review log: pass at aaaaaaa", out)
        self.assertIn(f"last gateway release: no readable summary in {self.release_dir}", out)
        self.spec["review_log"] = str(self.tmp / "unavailable.md")
        self.save_config()
        out = self.merge("--check")[1]
        self.assertIn(f"review log: cannot read {self.spec['review_log']}", out)
        self.assertIn("not ready: codex-review:approved", out)

    def test_missing_verification_file_blocks_merge_with_its_path(self):
        self.config["verify"] = "missing/VERIFY.md"
        self.save_config()
        code, _, err = self.merge()
        self.assertEqual(code, 2)
        self.assertIn(f"verification file {self.d / 'missing/VERIFY.md'} is missing", err)
        self.assertFalse(self.merged())

    def test_latest_verdict_controls_even_when_the_label_still_exists(self):
        self.assertIn("ready to merge", self.merge("--check")[1])
        self.verdict(OTHER, "NEEDS OWNER")
        self.assertIn("latest verdict does not pass this head", self.merge("--check")[1])
        self.assertIn("not merged", self.merge()[2])
        self.assertFalse(self.merged())

    def test_missing_or_wrong_head_approval_blocks_check_and_merge(self):
        self.approve("reviewer", state="DISMISSED")
        self.approve("someone-else", OTHER)
        self.gh.pr["user"]["login"] = "PR-author"
        self.approve("PR-author")
        self.approve("SampleBot")
        blocked = f"blocked: needs an approving review at {HEAD}"
        self.assertIn(blocked, self.merge("--check")[1])
        self.assertIn(blocked, self.merge()[2])
        self.assertFalse(self.merged())

    def test_disabled_approval_still_requires_the_owner_on_a_protected_rename(self):
        self.spec["require_approval"] = False
        self.save_config()
        self.reviews.clear()
        self.assertIn("ready to merge", self.merge("--check")[1])
        self.files[0]["previous_filename"] = (
            "demo-catalog/migrations/001/change.sql")
        self.approve("reviewer")
        self.approve("demo-org", OTHER)
        self.assertIn("blocked: needs approval from demo-org", self.merge("--check")[1])
        self.approve("demo-org")
        self.assertIn("ready to merge", self.merge("--check")[1])
        self.assertFalse(self.merged())

    def test_disabling_the_local_approval_does_not_bypass_github_rules(self):
        self.spec["require_approval"] = False
        self.save_config()
        self.rules = [{"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]
        self.gh.review_decision = "REVIEW_REQUIRED"
        self.assertIn("blocked: needs approval under GitHub's ruleset", self.merge("--check")[1])
        self.assertFalse(self.merged())

    def test_wrong_login_or_forged_check_blocks_merge(self):
        self.login = "somebody-else"
        self.assertIn("must run as SampleBot", self.merge("--check")[2])
        self.login = "SampleBot"
        self.gh.check_runs[0]["app"]["id"] = 99
        self.assertIn("CI Result: NOT GREEN (not from GitHub Actions)", self.merge("--check")[1])
        self.assertFalse(self.merged())

    def app_token(self, viewer):

        self.login = None
        rest, self.viewer_asks, self.user_asks = self.gh.rest, [], []

        def app_rest(method, path, body):
            if (method, path) == ("GET", "user"):
                self.user_asks.append(path)
                return 403, {"message": "Resource not accessible by integration"}
            if (method, path) == ("POST", "graphql"):
                self.viewer_asks.append(body)
                return 200, {"data": {"viewer": {"login": viewer}}}
            return rest(method, path, body)

        self.gh.rest = app_rest

    def test_an_app_token_is_checked_by_its_bot_login_and_never_asks_user(self):
        self.spec["login"] = "exampleuser-personal-projects[bot]"
        self.save_config()
        self.app_token("exampleuser-personal-projects[bot]")
        self.assertIn("ready to merge", self.merge("--check")[1])
        self.assertEqual(self.viewer_asks, [{"query": "query { viewer { login } }"}])
        self.assertEqual(self.user_asks, [])

        self.assertIn((["api", "-i", "-X", "POST", "graphql", "--input", "-"], self.slug), self.gh.gh_repos)
        self.app_token("other-app[bot]")
        self.assertIn("must run as exampleuser-personal-projects[bot]", self.merge("--check")[2])
        self.assertEqual(self.user_asks, [])
        self.assertFalse(self.merged())

    def test_a_user_login_is_read_from_user_only_and_a_403_there_refuses(self):

        self.app_token(self.spec["login"])
        code, _, err = self.merge("--check")
        self.assertEqual(code, 2)
        self.assertIn("GET user answered HTTP 403", err)
        self.assertEqual(self.viewer_asks, [])
        self.assertFalse(self.merged())

    def test_uses_pinned_rest_merge_and_no_deploy_reaches_digest(self):
        code, out, err = self.merge("--no-deploy")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.gh.merges, [{"sha": HEAD, "merge_method": "merge"}])
        self.assertIn("Live: nothing to deploy\n", out)
        self.assertIn(f"https://github.com/{self.slug}/pull/7", self.journal()[-1]["digest_line"])
        self.assertFalse(any("--admin" in c for c in self.gh.calls))

    def test_live_after_a_completed_release_of_a_descendant(self):
        code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertIn("Live: awaiting gateway", out)
        work = self.tmp / "work"
        git(work, "checkout", "main")
        git(work, "commit", "-q", "--allow-empty", "-m", "A later merge")
        git(work, "push", "-q", "origin", "main")
        git(self.clone, "fetch", "-q", "origin", "main")
        released = git(work, "rev-parse", "HEAD")
        release = self.release_dir / "sample"
        release.mkdir(parents=True)
        (release / "summary.md").write_text(
            f"# Gateway release {released}\n\n- mode: auto\n- last step: build_complete\n")
        self.assertIn("Live: awaiting gateway", self.merge("--retry-report")[1])
        (release / "events.jsonl").write_text('{"step":"pipeline","status":"done"}\n')
        self.assertIn(f"Live: yes, gateway release {released[:12]} completed", self.merge("--retry-report")[1])
        self.assertEqual(len(self.gh.merges), 1)


class FullSuite(MergeFixture):


    def setUp(self):
        super().setUp()
        self.enable()

        self.gh.check_runs = [dict(self.gh.check_runs[0], name="verify/tests"),
                              dict(self.gh.check_runs[0], name="verify/full-suite", conclusion="skipped")]
        self.counts = ",".join(str(least) for _, _, least in desk.VERIFY_SUITES["demo-workspace-tools"])

    def review(self, description, creator="demo-review[bot]"):
        self.gh.statuses = [{"context": "verify/review", "state": "success", "creator": {"login": creator},
                             "description": description}]

    def test_a_verifier_attested_full_suite_merges_without_a_train(self):
        self.review(f"full-suite {self.counts}; PASS by Tooling / verify-x (hub-node/t9)")
        code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertIn(f"full suite: ok (attested in verify/review: {self.counts} tests)", out)
        self.assertIn("by Verifier session Tooling / verify-x (hub-node/t9)", out)
        self.assertTrue(self.merged())

    def test_a_hosted_full_suite_merges_a_focused_review(self):
        self.gh.check_runs[1]["conclusion"] = "success"
        code, out, err = self.merge()
        self.assertEqual(code, 0, err)
        self.assertIn("full suite: ok (hosted verify/full-suite success)", out)

    def test_a_focused_review_without_a_train_is_refused(self):
        low = ",".join(["3"] + self.counts.split(",")[1:])
        for description, creator in (("PASS by Tooling / verify-x (hub-node/t9)", "demo-review[bot]"),
                                     (f"full-suite {low}; PASS by x", "demo-review[bot]"),
                                     (f"full-suite {self.counts}; PASS by x", "demo-automation[bot]"),
                                     (f"full-suite {self.counts[:-2]}; PASS by x", "demo-review[bot]"),
                                     (f"PASS by x; full-suite {self.counts}; y", "demo-review[bot]")):
            with self.subTest(description=description, creator=creator):
                self.review(description, creator)
                code, out, err = call("merge", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", HEAD, "--check")
                self.assertEqual(code, 0, err)
                self.assertIn("  full suite: NOT GREEN (hosted verify/full-suite skipped", out)
                self.assertIn("not ready: ", out)
                code, _, err = self.merge()
                self.assertEqual(code, 2)
                self.assertIn("full suite not green on the head", err)
        self.assertFalse(self.merged())

    def test_other_repos_do_not_need_a_full_suite(self):
        self.gh.slug = "demo-org/demo-interface"
        self.gh.check_runs = [self.gh.check_runs[0]]
        code, out, err = call("merge", "--repo", "demo-interface", "--pr", "7", "--sha", HEAD, "--check")
        self.assertEqual(code, 0, err)
        self.assertNotIn("full suite", out)
        self.assertIn("ready to merge", out)
