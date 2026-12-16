# Review source
'test child of'
import json
import os
import subprocess
import sys
from unittest.mock import patch

from test_desk import call, desk
from test_roles_decisions import SpawnBase

FAKE_GH = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["CHILD_CALLS"], "a") as log:
    print(" ".join(args), file=log)
if args[:2] == ["pr", "view"]:
    view = json.load(open(os.environ["CHILD_PRS"])).get(args[2])
    if view is None:
        print("no pull requests found", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(view))
else:
    print("[]")
'''


class ChildOf(SpawnBase):
    def setUp(self):
        super().setUp()
        self.cd(self.d)
        fake = self.tmp / "bin" / "gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake.chmod(0o755)
        os.environ.update(CHILD_CALLS=str(self.tmp / "gh-calls"), CHILD_PRS=str(self.tmp / "prs.json"))

        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(self.origin)], check=True)
        self.git("remote", "add", "origin", str(self.origin))
        self.git("fetch", "-q", "origin")
        self.git("checkout", "-q", "-b", "tooling/parent")
        self.reviewed = self.commit("parent.txt", "reviewed\n")
        self.moved = self.commit("parent.txt", "reviewed\nfixed in review\n")
        self.git("push", "-q", "origin", "tooling/parent", "HEAD:refs/pull/7/head")
        self.git("checkout", "-q", "main")
        self.git("branch", "-q", "-D", "tooling/parent")
        self.pr(7, head=self.moved)
        patcher = patch.object(desk, "github_origin_repo", return_value="owner/project")
        patcher.start()
        self.addCleanup(patcher.stop)
        call("status", "add", "--section", "Now", "--id", "kv4c", "Reply links off hub-node")

    def git(self, *argv, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), "-c", "user.email=t@t", "-c", "user.name=t", *argv],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def pr(self, number, head, state="OPEN", branch="tooling/parent"):
        path = self.tmp / "prs.json"
        rows = json.loads(path.read_text()) if path.exists() else {}
        rows[str(number)] = {"number": number, "state": state, "headRefName": branch, "headRefOid": head}
        path.write_text(json.dumps(rows))

    def journal(self, **record):
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"at": "2026-12-10T10:00:00Z", **record}) + "\n")

    def records(self):
        rows = [json.loads(line) for line in (self.d / desk.STATUS_JOURNAL).read_text().splitlines()]
        return [r for r in rows if r.get("cmd") == "child-of"]

    def child(self, *extra, branch="tooling/child", pr="7", name="w-1"):
        return self.spawn("--role", "worker", "--name", name, "--worktree", branch, "--child-of", pr, *extra,
                          "Fix the reply link")

    def head(self, branch="tooling/child"):
        return self.git("rev-parse", branch)

    def line(self):
        return desk.parse_status((self.d / "STATUS.md").read_text()).find("kv4c")[4].text

    def test_the_branch_starts_from_the_head_whose_review_was_posted(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=self.reviewed)
        code, out, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.reviewed)
        self.assertIn(f"child of PR #7 (tooling/parent) from {self.reviewed}, its reviewed head "
                      f"(verify/review posted; the PR head is now {self.moved[:7]})", out)
        self.assertIn(f"recorded on ^kv4c: Depends on #7 at {self.reviewed}", out)
        self.assertEqual(self.line(), f"Reply links off hub-node Depends on #7 at {self.reviewed}.")
        (row,) = self.records()
        self.assertEqual((row["item"], row["branch"], row["repo"], row["pr"], row["sha"], row["parent_branch"]),
                         ("kv4c", "tooling/child", "project", 7, self.reviewed, "tooling/parent"))
        self.assertEqual(row["terminal"], "t40")
        brief = self.spawns()[0][-1]
        self.assertIn(f"This branch is a child of PR #7 (branch tooling/parent): it starts from that PR's commit "
                      f"{self.reviewed}, not from main.", brief)
        self.assertIn("`gh pr create --base tooling/parent`", brief)
        self.assertIn(f"`Depends on #7 at {self.reviewed}`", brief)
        self.assertEqual(self.labels("t40")["child_of"], f"7@{self.reviewed}")

    def test_a_started_verifier_names_no_pr_and_freezes_nothing(self):
        self.journal(cmd="verifier-start", item="zzzz", head=self.reviewed)
        code, out, err = self.child("--item", "kv4c", pr="#7")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)
        self.assertIn("its head now (no review of it is recorded at this desk yet)", out)

    def test_a_verifier_started_on_the_head_now_is_told(self):
        self.journal(cmd="verifier-start", item="zzzz", head=self.moved)
        code, out, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)
        self.assertIn("its head now (a verifier started on it; no review of it is posted yet)", out)

    def test_an_older_posted_review_is_used_when_the_newest_is_no_longer_in_the_pr(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=self.reviewed)
        self.journal(cmd="verify-post", repo="project", pr=7, sha="a" * 40)
        self.journal(cmd="verify-post", repo="project", pr=8, sha=self.moved)
        code, out, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.reviewed)
        self.assertIn(f"from {self.reviewed}, its reviewed head (verify/review posted; the PR head is now", out)

    def test_a_dependency_the_item_names_at_another_commit_is_corrected(self):
        desk.status_edit(self.d, "kv4c", f"Reply links off hub-node Depends on #7 at {self.reviewed}.")
        code, out, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)
        self.assertIn(f"corrected on ^kv4c: Depends on #7 at {self.moved}", out)
        self.assertEqual(self.line(), f"Reply links off hub-node Depends on #7 at {self.moved}.")

    def test_without_a_review_it_starts_from_the_head_now_and_says_so(self):
        code, out, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)
        self.assertIn("its head now (no review of it is recorded at this desk yet)", out)

    def test_a_reviewed_head_the_pr_no_longer_holds_is_not_used(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha="a" * 40)
        code, _, err = self.child("--item", "kv4c")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)

    def test_the_same_start_again_changes_nothing(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=self.reviewed)
        self.assertEqual(self.child("--item", "kv4c")[0], 0)
        code, out, err = self.child("--item", "kv4c", name="w-2")
        self.assertEqual(code, 0, err)
        self.assertIn("reused worktree", out)
        self.assertEqual(self.head(), self.reviewed)
        self.assertEqual(self.line().count("Depends on #7"), 1)

    def test_an_existing_branch_ahead_of_the_reviewed_head_records_the_commit_it_holds(self):
        self.assertEqual(self.child("--item", "kv4c")[0], 0)
        self.assertEqual(self.head(), self.moved)
        self.journal(cmd="verify-post", repo="project", pr=7, sha=self.reviewed)
        code, out, err = self.child("--item", "kv4c", name="w-2")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.head(), self.moved)
        self.assertIn(f"child of PR #7 (tooling/parent) from {self.moved}, the newest commit of the PR this existing "
                      "branch already holds", out)
        self.assertNotIn(f"from {self.reviewed}", out)
        self.assertEqual(self.line(), f"Reply links off hub-node Depends on #7 at {self.moved}.")
        self.assertEqual(self.records()[-1]["sha"], self.moved)
        self.assertIn(f"`Depends on #7 at {self.moved}`", self.spawns()[-1][-1])

    def test_a_fetch_that_times_out_starts_nothing(self):
        real = desk.git

        def slow(cwd, *argv, check=True):
            if argv[:1] == ("fetch",):
                raise subprocess.TimeoutExpired("git", 120)
            return real(cwd, *argv, check=check)

        with patch.object(desk, "git", side_effect=slow):
            code, _, err = self.child("--item", "kv4c")
        self.assertEqual(code, 2)
        self.assertIn("could not fetch the commits of owner/project PR #7", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.spawns(), [])
        self.assertFalse((self.d / "worktrees" / "tooling-child").exists())
        self.assertEqual(self.line(), "Reply links off hub-node")

    def test_a_parent_pushed_over_between_the_read_and_the_fetch_starts_nothing(self):

        self.git("checkout", "-q", "-b", "tooling/other", self.reviewed)
        other = self.commit("parent.txt", "reviewed\nwritten again\n")
        self.git("push", "-q", "-f", "origin", "HEAD:refs/pull/7/head")
        self.git("checkout", "-q", "main")
        code, _, err = self.child("--item", "kv4c")
        self.assertEqual(code, 2)
        self.assertIn(f"the head of owner/project PR #7 moved while it was read ({self.moved[:7]}, then {other[:7]}); "
                      "nothing started, run it again", err)
        self.assertEqual(self.spawns(), [])
        self.assertFalse((self.d / "worktrees" / "tooling-child").exists())
        self.assertEqual(self.line(), "Reply links off hub-node")
        self.assertEqual(self.records(), [])

    def test_a_branch_that_does_not_hold_the_parent_is_refused(self):
        self.git("branch", "-q", "tooling/child", "main")
        code, _, err = self.child("--item", "kv4c")
        self.assertEqual(code, 2)
        self.assertIn(f"the branch tooling/child exists and does not hold the parent's head {self.moved[:7]}", err)
        self.assertEqual(self.spawns(), [])
        self.assertFalse((self.d / "worktrees" / "tooling-child").exists())

    def test_a_pr_that_is_not_open_is_refused(self):
        self.pr(7, head=self.moved, state="MERGED")
        code, _, err = self.child("--item", "kv4c")
        self.assertEqual(code, 2)
        self.assertIn("owner/project PR #7 is merged, not open; start from main without --child-of", err)
        self.assertEqual(self.spawns(), [])

    def test_an_unknown_pr_or_github_down_is_refused_before_anything_starts(self):
        code, _, err = self.child("--item", "kv4c", pr="9")
        self.assertEqual(code, 2)
        self.assertIn("could not read owner/project PR #9 from GitHub (nothing started)", err)
        self.assertNotIn("no pull requests found", err)
        self.assertEqual(self.spawns(), [])
        self.assertFalse((self.d / "worktrees" / "tooling-child").exists())

    def test_commits_that_cannot_be_fetched_are_refused(self):
        self.pr(8, head="b" * 40)
        code, _, err = self.child("--item", "kv4c", pr="8")
        self.assertEqual(code, 2)
        self.assertIn("could not fetch the commits of owner/project PR #8", err)
        self.assertEqual(self.spawns(), [])

    def test_only_a_worker_with_a_worktree_takes_it(self):
        for argv in (("--role", "worker", "--name", "w-1", "--child-of", "7", "t"),
                     ("--role", "lead", "--name", "lead-1", "--child-of", "7", "t"),
                     ("--role", "worker", "--name", "w-1", "--worktree", "b", "--child-of", "seven", "t")):
            code, _, err = self.spawn(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("--child-of", err)
        self.assertEqual(self.spawns(), [])

    def test_without_an_item_the_dependency_is_still_in_the_journal(self):
        code, out, err = self.child()
        self.assertEqual(code, 0, err)
        self.assertIn(f"no STATUS.md line to record the dependency on; add `Depends on #7 at {self.moved}`", out)
        (row,) = self.records()
        self.assertNotIn("item", row)
        self.assertEqual(row["sha"], self.moved)
