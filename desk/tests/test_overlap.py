# Review source
'test overlap'
import json
import os
import subprocess
import sys
import time
from unittest.mock import patch

from test_desk import call, desk
from test_roles_decisions import SpawnBase

FAKE_GH = r'''
import json, os, sys, time
mode = os.environ.get("OVERLAP_GH", "ok")
with open(os.environ["OVERLAP_CALLS"], "a") as log:
    print(" ".join(sys.argv[1:]), file=log)
if mode == "down":
    print("error connecting to api.github.com", file=sys.stderr)
    sys.exit(1)
if mode == "slow":
    time.sleep(5)
if mode == "lag":
    time.sleep(float(os.environ["OVERLAP_LAG"]))
print(open(os.environ["OVERLAP_PRS"]).read())
'''
REVIEWED, MOVED = "a" * 40, "b" * 40


def pr(number, title, branch, files, head="c" * 40, base="main", statuses=()):
    return {"number": number, "title": title, "headRefName": branch, "headRefOid": head, "baseRefName": base,
            "files": [{"path": f} for f in files],
            "statusCheckRollup": [{"__typename": "CheckRun", "name": "desk (1/5)", "conclusion": "SUCCESS"},
                                  *({"__typename": "StatusContext", "context": c, "state": s} for c, s in statuses)]}


class Overlap(SpawnBase):
    def setUp(self):
        super().setUp()
        self.cd(self.d)
        fake = self.tmp / "bin" / "gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake.chmod(0o755)
        self.calls = self.tmp / "gh-calls"
        os.environ.update(OVERLAP_CALLS=str(self.calls), OVERLAP_PRS=str(self.tmp / "prs.json"), OVERLAP_GH="ok")
        self.git("remote", "add", "origin", "https://github.com/owner/project.git")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.prs(pr(7, "Close finished verifier terminals", "tooling/sweep-close", ["sweep/sweep.py", "desk/desk.py"]),
                 pr(8, "Show the reminder badge", "tooling/badge", ["portal/app.js", "desk/desk.py"], head=MOVED),
                 *(pr(20 + i, f"Unrelated change {i}", f"tooling/other-{i}", ["desk/desk.py"]) for i in range(5)))

    def git(self, *argv, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), "-c", "user.email=t@t", "-c", "user.name=t", *argv],
                              check=True, capture_output=True, text=True).stdout.strip()

    def prs(self, *rows):
        (self.tmp / "prs.json").write_text(json.dumps(rows))

    def journal(self, **record):
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"at": "2026-12-10T10:00:00Z", **record}) + "\n")

    def counted(self):
        path = self.d / desk.STATUS_JOURNAL
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if r.get("cmd") == "overlap"]

    def overlap(self, *terms):
        code, out, err = call("overlap", *terms)
        self.assertEqual((code, err), (0, ""))
        return out

    def test_a_changed_file_matches_its_pr_and_a_file_most_prs_change_does_not(self):
        out = self.overlap("sweep/sweep.py", "desk/desk.py")
        self.assertIn("overlap: 1 credible match in ", out)
        self.assertIn("(7 open PRs of owner/project, 0 worktrees without one, 0 Now items)", out)
        self.assertIn("- PR #7 tooling/sweep-close: Close finished verifier terminals: "
                      "open for changes (no verifier yet); matched sweep/sweep.py\n", out)
        self.assertNotIn("#8", out)
        self.assertNotIn("#20", out)
        self.assertIn("pr list -R owner/project --state open", self.calls.read_text())

    def test_a_short_spelling_and_a_folder_name_the_changed_files(self):
        self.assertIn("- PR #7 ", self.overlap("sweep.py"))
        out = self.overlap("portal/")
        self.assertIn("- PR #8 ", out)
        self.assertIn("matched portal/app.js", out)

    def test_title_words_match_and_unrelated_words_do_not(self):
        self.assertIn("- PR #8 tooling/badge: Show the reminder badge", self.overlap("reminder", "badge"))
        self.assertIn("overlap: no credible match in ", self.overlap("quantum", "banana"))

    def test_posted_review_freezes_the_pr_at_the_reviewed_head(self):
        self.journal(cmd="verify-post", repo="project", pr=8, sha=REVIEWED)
        out = self.overlap("portal/app.js")
        self.assertIn(f"in review at {REVIEWED[:7]} (verify/review posted; its head is now {MOVED[:7]})", out)

    def test_a_review_github_shows_on_the_head_puts_the_pr_in_review_without_a_journal_record(self):
        self.prs(pr(8, "Show the reminder badge", "tooling/badge", ["portal/app.js"], head=MOVED,
                    statuses=[("verify/review", "SUCCESS")]),
                 pr(9, "Badge colours", "tooling/colours", ["portal/app.css"], statuses=[("verify/review", "PENDING"),
                                                                                         ("other", "SUCCESS")]))
        self.journal(cmd="verify-post", repo="project", pr=8, sha=REVIEWED)
        out = self.overlap("portal/")
        self.assertIn(f"- PR #8 tooling/badge: Show the reminder badge: in review at {MOVED[:7]} "
                      "(verify/review posted);", out)
        self.assertIn("- PR #9 tooling/colours: Badge colours: open for changes (no verifier yet);", out)

    def test_a_pr_with_more_files_than_github_lists_is_said(self):
        self.prs(pr(9, "Big move", "tooling/move", [f"moved/f{i}.py" for i in range(100)]))
        out = self.overlap("moved/f1.py")
        self.assertEqual(out.splitlines()[0], "overlap: only the first 100 changed files were checked of #9")
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_a_missing_status_file_is_said(self):
        (self.d / "STATUS.md").rename(self.d / "STATUS.away")
        out = self.overlap("sweep/sweep.py")
        self.assertIn(f"overlap: {self.d / 'STATUS.md'} was not read, so no Now items were checked\n", out)
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_a_started_verifier_names_no_pr_so_its_head_is_told_as_unclear(self):
        self.journal(cmd="verifier-start", item="kv4c", head=MOVED)
        out = self.overlap("portal/app.js")
        self.assertIn(f"- PR #8 tooling/badge: Show the reminder badge: review state unclear: a verifier started on "
                      f"{MOVED[:7]} for ^kv4c;", out)
        self.assertNotIn("in review", out)

    def test_a_verifier_on_another_head_does_not_put_the_pr_in_review(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Sweep closing, on tooling/sweep-close, see #7")
        self.journal(cmd="verifier-start", item="kv4c", head=REVIEWED)
        self.assertIn("- PR #7 tooling/sweep-close: Close finished verifier terminals: "
                      "open for changes (no verifier yet)", self.overlap("sweep/sweep.py"))

    def test_now_items_match_by_words_with_their_state(self):
        call("status", "add", "--section", "Now", "--id", "ab12", "Telegram voice notes must survive a restart")
        call("status", "add", "--section", "Now", "--id", "cd34", "Rotate the uptime probe keys")
        call("status", "add", "--section", "Next", "--id", "ef56", "Telegram voice transcripts, later")
        self.journal(cmd="verifier-start", item="cd34", head=REVIEWED)
        out = self.overlap("telegram", "voice")
        self.assertIn("- Now ^ab12: Telegram voice notes must survive a restart: open for changes (no verifier yet); "
                      "matched ", out)
        self.assertNotIn("ef56", out)
        self.assertIn(f"- Now ^cd34: Rotate the uptime probe keys: in review at {REVIEWED[:7]} (a verifier started)",
                      self.overlap("uptime", "probe"))

    def test_a_worktree_without_a_pr_matches_by_what_it_changes(self):
        wt = self.d / "worktrees" / "tooling-links"
        self.git("worktree", "add", "-q", "-b", "tooling/links", str(wt))
        (wt / "links").mkdir()
        (wt / "links" / "resolve.py").write_text("x = 1\n")
        self.git("add", "links/resolve.py", cwd=wt)
        self.git("commit", "-q", "-m", "links", cwd=wt)
        merged = self.d / "worktrees" / "tooling-old"
        self.git("worktree", "add", "-q", "-b", "tooling/old-links", str(merged))
        verifier = self.d / "worktrees" / "verify-links"
        self.git("worktree", "add", "-q", "-b", "verify-links", str(verifier), "tooling/links")
        out = self.overlap("links/resolve.py")
        self.assertIn("1 worktrees without one", out)
        self.assertIn(f"- worktree {wt} on tooling/links, no open PR: open for changes (no verifier yet); "
                      "matched links/resolve.py\n", out)
        self.assertNotIn("old-links", out)
        self.assertNotIn(str(verifier), out)

    def test_odd_journal_records_are_passed_over(self):
        self.journal(cmd="verify-post", repo=["project"], pr={"n": 8}, sha=REVIEWED)
        self.journal(cmd="verify-post", repo="project", pr="8", sha=REVIEWED)
        self.journal(cmd="verifier-start", item=["kv4c"], head=7)
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write('"verify-post"\n{"cmd": "verify-post"\n')
        self.assertIn("- PR #8 tooling/badge: Show the reminder badge: open for changes (no verifier yet)",
                      self.overlap("portal/app.js"))

    def test_a_repo_without_a_fetched_default_branch_is_said_to_be_read_in_part(self):
        wt = self.d / "worktrees" / "tooling-links"
        self.git("worktree", "add", "-q", "-b", "tooling/links", str(wt))
        (wt / "unique.py").write_text("x = 1\n")
        self.git("add", "unique.py", cwd=wt)
        self.git("commit", "-q", "-m", "unique", cwd=wt)
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        out = self.overlap("unique.py")
        self.assertIn("overlap: the worktrees were not all read", out)
        self.assertIn("1 worktrees without one", out)
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_local_git_reads_end_at_their_limit(self):
        wt = self.d / "worktrees" / "tooling-links"
        self.git("worktree", "add", "-q", "-b", "tooling/links", str(wt))
        with patch.object(desk, "OVERLAP_GIT_S", 0):
            out = self.overlap("tooling", "links", "sweep/sweep.py")
        self.assertIn("overlap: the worktrees were not all read (a local git read failed or passed 0 s); "
                      "the rest was\n", out)
        self.assertIn("0 worktrees without one", out)
        self.assertIn("- PR #7 ", out)
        self.assertIs(self.counted()[-1]["partial"], True)
        self.assertNotIn("were not all read", self.overlap("sweep/sweep.py"))
        self.assertNotIn("partial", self.counted()[-1])

    def test_a_hanging_origin_read_leaves_the_now_items_checked(self):
        call("status", "add", "--section", "Now", "--id", "ab12", "Telegram voice notes must survive a restart")
        with patch.object(desk, "github_origin_repo", side_effect=subprocess.TimeoutExpired("git", 1)):
            out = self.overlap("telegram", "voice")
        self.assertEqual(out.splitlines()[0], f"overlap: the open PRs were not checked (the origin of {self.repo} "
                                              "was not read in 1 s); the rest was")
        self.assertIn("- Now ^ab12", out)
        self.assertFalse(self.calls.exists())
        self.assertIs(self.counted()[-1]["partial"], True)
        self.assertIn("1 not fully checked", call("overlap", "--stats")[1])

    def test_a_failed_local_git_read_is_said_and_a_removed_worktree_is_not(self):
        wt = self.d / "worktrees" / "tooling-links"
        self.git("worktree", "add", "-q", "-b", "tooling/links", str(wt))
        self.git("commit", "-q", "--allow-empty", "-m", "ahead", cwd=wt)
        (wt / ".git").write_text("gitdir: /nowhere\n")
        out = self.overlap("sweep/sweep.py")
        self.assertIn("overlap: the worktrees were not all read", out)
        self.assertIs(self.counted()[-1]["partial"], True)
        import shutil
        shutil.rmtree(wt)
        out = self.overlap("sweep/sweep.py")
        self.assertNotIn("were not all read", out)
        self.assertIn("0 worktrees without one", out)

    def test_control_characters_in_a_changed_path_are_not_printed(self):
        self.prs(pr(9, "Badge", "tooling/badge", ["portal/a\x1b[2Jpp.js"]))
        out = self.overlap("portal/")
        self.assertIn("matched portal/a [2Jpp.js", out)
        self.assertNotIn("\x1b", out)

    def test_spawn_starts_the_worker_when_the_lookup_cannot_be_counted(self):
        real = desk.journal_append

        def refuse(folder, record):
            if record.get("cmd") == "overlap":
                raise TypeError("not serializable")
            return real(folder, record)

        with patch.object(desk, "journal_append", side_effect=refuse):
            code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/x", "build it")
        self.assertEqual(code, 0, err)
        self.assertIn("overlap: this lookup could not be counted in the journal", out)
        self.assertEqual(len(self.spawns()), 1)

    def test_github_down_is_one_line_and_the_rest_is_still_checked(self):
        os.environ["OVERLAP_GH"] = "down"
        call("status", "add", "--section", "Now", "--id", "ab12", "Telegram voice notes must survive a restart")
        out = self.overlap("telegram", "voice")
        self.assertEqual(out.splitlines()[0],
                         "overlap: the open PRs of owner/project were not checked (gh exit 1); the rest was")
        self.assertIn("- Now ^ab12", out)
        self.assertNotIn("api.github.com", out)
        self.assertEqual(self.counted()[-1]["github"], "gh exit 1")
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_a_slow_github_is_given_up_at_the_lookups_deadline(self):
        os.environ["OVERLAP_GH"] = "slow"
        with patch.object(desk, "OVERLAP_S", 0.5):
            out = self.overlap("sweep/sweep.py")
        self.assertRegex(out, r"were not checked \(GitHub did not answer in 0\.[2-4] s\)")
        self.assertLess(self.counted()[-1]["seconds"], 1)
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_sources_inside_their_own_limits_still_share_one_deadline(self):


        def slow_origin(cwd=None, *, timeout=None):
            time.sleep(0.5)
            return "owner/project"

        os.environ.update(OVERLAP_GH="lag", OVERLAP_LAG="0.5")
        with patch.object(desk, "OVERLAP_S", 0.8), patch.object(desk, "github_origin_repo", side_effect=slow_origin):
            t0 = time.monotonic()
            out = self.overlap("sweep/sweep.py")
            took = time.monotonic() - t0
        self.assertRegex(out, r"overlap: the open PRs of owner/project were not checked "
                              r"\(GitHub did not answer in 0\.[12] s\); the rest was")
        self.assertLess(took, 1.1)
        self.assertLess(self.counted()[-1]["seconds"], 1)
        self.assertIs(self.counted()[-1]["partial"], True)
        os.environ["OVERLAP_LAG"] = "0.1"
        with patch.object(desk, "OVERLAP_S", 2), patch.object(desk, "github_origin_repo", side_effect=slow_origin):
            out = self.overlap("sweep/sweep.py")
        self.assertIn("- PR #7 ", out)
        self.assertNotIn("partial", self.counted()[-1])

    def test_a_deadline_used_up_before_github_skips_it_and_says_so(self):
        def slow_origin(cwd=None, *, timeout=None):
            time.sleep(0.4)
            return "owner/project"

        call("status", "add", "--section", "Now", "--id", "ab12", "Telegram voice notes must survive a restart")
        with patch.object(desk, "OVERLAP_S", 0.3), patch.object(desk, "github_origin_repo", side_effect=slow_origin):
            out = self.overlap("telegram", "voice")
        self.assertIn("overlap: the open PRs of owner/project were not checked (the lookup's 0.3 s were used up "
                      "before GitHub was asked); the rest was\n", out)
        self.assertIn("overlap: the worktrees were not all read", out)
        self.assertIn("- Now ^ab12", out)
        self.assertFalse(self.calls.exists())
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_only_a_record_that_names_the_pr_puts_it_in_review(self):
        self.prs(pr(8, "Show the reminder badge", "tooling/badge", ["portal/app.js"], head=MOVED),
                 pr(9, "Badge colours", "tooling/colours", ["portal/app.css"], head=MOVED),
                 pr(10, "Badge sizes", "tooling/sizes", ["portal/size.css"], head=REVIEWED))
        self.journal(cmd="verifier-start", item="kv4c", head=MOVED)
        out = self.overlap("portal/")
        for line in (f"- PR #8 tooling/badge: Show the reminder badge: review state unclear: a verifier started on "
                     f"{MOVED[:7]} for ^kv4c;",
                     f"- PR #9 tooling/colours: Badge colours: review state unclear: a verifier started on "
                     f"{MOVED[:7]} for ^kv4c;",
                     "- PR #10 tooling/sizes: Badge sizes: open for changes (no verifier yet);"):
            self.assertIn(line, out)
        self.assertNotIn("in review", out)
        self.journal(cmd="verify-post", repo="project", pr=9, sha=MOVED)
        out = self.overlap("portal/")
        self.assertIn(f"- PR #9 tooling/colours: Badge colours: in review at {MOVED[:7]} (verify/review posted);", out)
        self.assertIn("- PR #8 tooling/badge: Show the reminder badge: review state unclear", out)

    def test_a_worktree_on_a_head_a_verifier_started_on_is_not_called_in_review(self):
        head = self.git("rev-parse", "HEAD")
        wt = self.d / "worktrees" / "tooling-child"
        self.git("worktree", "add", "-q", "-b", "tooling/child", str(wt))
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.journal(cmd="verifier-start", item="kv4c", head=head)
        out = self.overlap("child")
        self.assertIn(f"- worktree {wt} on tooling/child, no open PR: review state unclear: a verifier started on "
                      f"{head[:7]} for ^kv4c;", out)
        self.assertNotIn("in review", out)

    def test_a_desk_without_a_github_repo_checks_its_now_items(self):
        self.git("remote", "remove", "origin")
        out = self.overlap("sweep/sweep.py")
        self.assertEqual(out.splitlines()[0], f"overlap: no PRs to check ({self.repo} has no GitHub origin)")
        self.assertIn("overlap: the worktrees were not all read", out)
        self.assertIn("overlap: no credible match in ", out)
        self.assertFalse(self.calls.exists())
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_a_desk_without_a_repo_says_only_its_now_items_were_checked(self):
        (self.d / "repo").unlink()
        call("status", "add", "--section", "Now", "--id", "ab12", "Telegram voice notes must survive a restart")
        out = self.overlap("telegram", "voice")
        self.assertEqual(out.splitlines()[0],
                         "overlap: no PRs to check (the desk has no repo link and no --repo was named)")
        self.assertIn("- Now ^ab12", out)
        self.assertNotIn("partial", self.counted()[-1])

    def test_each_lookup_is_counted_and_stats_adds_them_up(self):
        self.assertEqual(call("overlap", "--stats")[1], "overlap: no lookups counted yet\n")
        self.overlap("sweep/sweep.py")
        self.overlap("quantum", "banana")
        first, second = self.counted()
        self.assertEqual((first["source"], first["matches"], first["refs"], first["prs"], first["github"]),
                         ("cli", 1, ["PR #7 tooling/sweep-close"], 7, "ok"))
        self.assertEqual(second["matches"], 0)
        self.assertIn("overlap: 2 lookups since ", call("overlap", "--stats")[1])
        self.assertIn("(0 before a start), 1 with a credible match, 1 matches, 0 not fully checked",
                      call("overlap", "--stats")[1])

    def test_stats_pass_over_odd_counts(self):
        self.journal(cmd="overlap", source="spawn", matches="many", seconds=[1])
        self.journal(cmd="overlap", source="spawn", matches=2, seconds=1.5)
        out = call("overlap", "--stats")[1]
        self.assertIn("overlap: 2 lookups since 2026-12-10T10:00:00Z (2 before a start), 1 with a credible match, "
                      "2 matches, 0 not fully checked", out)
        self.assertIn("added before a start: 1.5 s in all", out)

    def test_a_wrong_repo_is_said_plainly(self):
        code, _, err = call("overlap", "--repo", "nowhere", "sweep.py")
        self.assertEqual(code, 2)
        self.assertIn("--repo 'nowhere': no git checkout at", err)

    def test_words_or_stats_are_required(self):
        code, _, err = call("overlap")
        self.assertEqual(code, 2)
        self.assertIn("give the paths or words to look up, or --stats", err)

    def test_spawn_prints_the_matches_and_starts_the_worker(self):
        call("status", "add", "--section", "Now", "--id", "kv4c", "Close finished verifier terminals in sweep/sweep.py")
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/sweep-idle",
                                    "--item", "kv4c", "Close idle verifier terminals: sweep/sweep.py")
        self.assertEqual(code, 0, err)
        self.assertIn("overlap: 1 credible match in ", out)
        self.assertIn("- PR #7 tooling/sweep-close", out)
        self.assertNotIn("^kv4c:", out)
        self.assertIn("started Scratch / w-1 (hub-node/t40) as worker", out)
        self.assertEqual(len(self.spawns()), 1)
        (row,) = self.counted()
        self.assertEqual((row["source"], row["item"], row["name"], row["matches"]), ("spawn", "kv4c", "w-1", 1))
        self.assertIn("(1 before a start)", call("overlap", "--stats")[1])
        self.assertIn("added before a start: ", call("overlap", "--stats")[1])

    def test_spawn_leaves_out_the_pr_and_the_line_of_its_own_branch(self):
        call("status", "add", "--section", "Now", "--id", "kv4c", "Sweep idle closing on tooling/sweep-close")
        call("status", "add", "--section", "Now", "--id", "mn78", "Sweep idle closing on tooling/sweep-close.v2")
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/sweep-close",
                                    "Sweep idle closing: sweep/sweep.py")
        self.assertEqual(code, 0, err)
        self.assertNotIn("PR #7", out)
        self.assertNotIn("^kv4c:", out)
        self.assertIn("- Now ^mn78:", out)

    def test_a_repo_with_more_prs_than_are_read_says_so(self):
        with patch.object(desk, "OVERLAP_PRS", 7):
            out = self.overlap("sweep/sweep.py")
        self.assertEqual(out.splitlines()[0],
                         "overlap: owner/project has more open PRs than the 7 read; the newest were checked")
        self.assertIn("--limit 7 ", self.calls.read_text())
        self.assertIs(self.counted()[-1]["partial"], True)

    def test_control_characters_in_a_title_are_not_printed(self):
        self.prs(pr(9, "Clear\x1b[2J the reminder\nbadge", "tooling/badge", ["portal/app.js"]))
        out = self.overlap("portal/app.js")
        self.assertIn("- PR #9 tooling/badge: Clear [2J the reminder badge: open for changes", out)
        self.assertNotIn("\x1b", out)

    def test_spawn_does_not_call_a_pr_in_review_for_a_verifier_on_the_workers_own_branch(self):
        head = self.git("rev-parse", "HEAD")
        self.git("worktree", "add", "-q", "-b", "tooling/mine", str(self.d / "worktrees" / "tooling-mine"))
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.prs(pr(8, "Show the reminder badge", "tooling/badge", ["portal/app.js"], head=head))
        self.journal(cmd="verifier-start", item="kv4c", head=head)
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/mine",
                                    "Badge work: portal/app.js")
        self.assertEqual(code, 0, err)
        self.assertIn(f"- PR #8 tooling/badge: Show the reminder badge: review state unclear: a verifier started on "
                      f"{head[:7]} for ^kv4c;", out)
        self.assertNotIn("in review at", out)
        self.assertNotIn("on tooling/mine, no open PR", out)

    def test_spawn_starts_the_worker_when_github_is_down(self):
        os.environ["OVERLAP_GH"] = "down"
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/x", "sweep/sweep.py")
        self.assertEqual(code, 0, err)
        self.assertIn("overlap: the open PRs of owner/project were not checked (gh exit 1); the rest was", out)
        self.assertEqual(len(self.spawns()), 1)

    def test_spawn_starts_the_worker_when_the_lookup_breaks(self):
        with patch.object(desk, "overlap_lookup", side_effect=RuntimeError("boom")):
            code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "tooling/x", "build it")
        self.assertEqual(code, 0, err)
        self.assertIn("overlap: not checked (RuntimeError)\n", out)
        self.assertNotIn("boom", out)
        (row,) = self.counted()
        self.assertEqual((row["failed"], row["partial"], row["matches"]), ("RuntimeError", True, 0))
        self.assertNotIn("boom", (self.d / desk.STATUS_JOURNAL).read_text())
        self.assertEqual(len(self.spawns()), 1)

    def test_a_lead_start_does_no_lookup(self):
        code, out, err = self.spawn("--role", "lead", "--name", "lead-1", "plan sweep/sweep.py")
        self.assertEqual(code, 0, err)
        self.assertNotIn("overlap:", out)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self.counted(), [])
