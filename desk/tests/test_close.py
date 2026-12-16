# Review source
'test close'
import json
import os
import subprocess
from unittest.mock import patch

from test_desk import TmpCase, call, desk
from test_ready_leads import World

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
       "-c", "init.defaultBranch=main"]


def git(cwd, *argv):
    return subprocess.run([*GIT, "-C", str(cwd), *argv], check=True, capture_output=True, text=True).stdout


class CloseCase(TmpCase, World):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.d = self.tmp / "desks" / "pond"
        call("init", str(self.d), "--space", "Pond", "--title", "pond")
        self.cd(self.d)
        self.term("t40", name="lead", desk=str(self.d), role="lead", space="Pond")
        self.get("t40", created_ms=1000, status={"state": "done"})
        os.environ["HC_TERMINAL_ID"] = "t40"
        (self.world / "read").mkdir(exist_ok=True)

    def session(self, tid, name=None, state="done", cwd=None, screen="last line on the screen\n", **labels):
        self.term(tid, name=name or f"{tid}-name", space="Pond", **labels)
        self.get(tid, created_ms=5000, status_ms=6000, cwd=str(cwd or self.d), status={"state": state})
        if screen is not None:
            (self.world / "read" / f"{tid}.txt").write_text(screen)

    def live(self, tid):
        return next(t["state"] for t in json.loads((self.world / "ls.json").read_text())["terminals"]
                    if t["address"] == tid)

    def saved(self):
        folder = self.d / "reports" / "closed"
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def kills(self):
        return [l for l in (self.world / "calls.log").read_text().splitlines() if l.startswith("kill")]

    def refused(self, tid, *words, argv=()):
        code, out, err = call("close", tid, *argv)
        self.assertEqual(code, 2, out + err)
        self.assertIn("refused, nothing closed", err)
        for w in words:
            self.assertIn(w, err)
        self.assertEqual(self.live(tid.rpartition("/")[2]), "live")
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.saved(), [])
        return err


class Closes(CloseCase):
    def test_closes_an_idle_session_saves_its_screen_and_ends_the_terminal(self):
        self.session("t50", name="owner-chat", desk=str(self.d), screen="line one\nthe last thing it said\n")
        code, out, err = call("close", "t50", "--reason", "finished, nothing unsaved")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.live("t50"), "exited")
        self.assertEqual(self.kills(), ["kill t50"])
        day = desk.dt.datetime.now(desk.dt.timezone.utc).strftime("%Y-%m-%d")
        self.assertEqual(self.saved(), [f"{day}-t50.txt"])
        text = (self.d / "reports" / "closed" / f"{day}-t50.txt").read_text()
        self.assertIn("Session: Pond / owner-chat (hub-node/t50)", text)
        self.assertIn("by Pond / lead (hub-node/t40) with `desk close`", text)
        self.assertIn("Reason: finished, nothing unsaved", text)
        self.assertTrue(text.endswith("line one\nthe last thing it said\n"), text)
        self.assertIn("closed Pond / owner-chat (hub-node/t50): finished, nothing unsaved", out)
        self.assertIn(f"last screen saved to {self.d}/reports/closed/{day}-t50.txt", out)
        self.assertIn("names it: nothing to mark", out)

    def test_accepts_the_machine_id_and_the_full_session_label(self):
        self.session("t50", desk=str(self.d))
        self.session("t51", name="chat", desk=str(self.d))
        self.assertEqual(call("close", "hub-node/t50")[0], 0)
        self.assertEqual(call("close", "Pond / chat (hub-node/t51)")[0], 0)
        self.assertEqual(self.kills(), ["kill t50", "kill t51"])

    def test_a_reported_worker_has_its_live_sessions_line_marked_done(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        self.get("t42", parent="t40")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")
        os.environ["HC_TERMINAL_ID"] = "t42"
        code, _, err = call("report", "--outcome", "done", "--summary", "Checked",
                            "--went-wrong", "none", "--worth-sharing", "none")
        self.assertEqual(code, 0, err)
        self.get("t42", status={"state": "done"})
        os.environ["HC_TERMINAL_ID"] = "t40"
        code, out, err = call("close", "t42", "--reason", "verdict read")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("its Live sessions line `verify-pond-t42` is marked done", out)
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        section, _n, _items, _i, item = st.find("verify-pond-t42")
        self.assertEqual(section, desk.CLOSED)
        self.assertIn("closed with desk close: verdict read", item.text)
        self.assertEqual(self.live("t42"), "exited")

    def test_a_worker_with_no_report_takes_the_lead_and_a_reason(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        self.session("t43", name="other", desk=str(self.d), role="worker")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")
        self.refused("t42", "worker with no valid report", "--reason")
        os.environ["HC_TERMINAL_ID"] = "t43"
        self.refused("t42", "only this desk's lead closes it", argv=("--reason", "lost"))
        os.environ["HC_TERMINAL_ID"] = "t40"
        code, out, err = call("close", "t42", "--reason", "it hung before reporting")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(desk.parse_status((self.d / "STATUS.md").read_text()).find("verify-pond-t42")[0], desk.CLOSED)
        self.assertIn("worker closed without a report", (self.d / "WENT-WRONG.md").read_text())

    def test_a_second_close_of_the_same_id_that_day_keeps_the_first_file(self):
        self.session("t50", desk=str(self.d), screen="first\n")
        self.assertEqual(call("close", "t50")[0], 0)
        self.session("t50", desk=str(self.d), screen="second\n")
        self.assertEqual(call("close", "t50")[0], 0)
        first, second = self.saved()
        self.assertTrue(first.endswith("-t50-2.txt") or second.endswith("-t50-2.txt"), self.saved())
        texts = sorted((self.d / "reports" / "closed" / n).read_text().splitlines()[-1] for n in self.saved())
        self.assertEqual(texts, ["first", "second"])

    def test_a_token_on_the_screen_is_not_saved(self):
        token = "ghs_" + "A1b2" * 9
        self.session("t50", desk=str(self.d), screen=f"token {token} end\n")
        self.assertEqual(call("close", "t50")[0], 0)
        text = (self.d / "reports" / "closed" / self.saved()[0]).read_text()
        self.assertNotIn(token, text)
        self.assertIn("token ghs_[redacted] end", text)

    def test_a_session_with_no_desk_label_is_recorded_at_the_callers_desk_or_desk_option(self):
        other = self.tmp / "desks" / "lake"
        call("init", str(other), "--space", "Lake", "--title", "lake")
        self.session("t50", cwd=self.tmp)
        self.session("t51", cwd=self.tmp)
        self.assertEqual(call("close", "t50")[0], 0)
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(call("close", "t51", "--desk", str(other))[0], 0)
        self.assertEqual(len(list((other / "reports" / "closed").iterdir())), 1)
        self.cd(self.tmp)
        self.session("t52", cwd=self.tmp)
        code, _, err = call("close", "t52")
        self.assertEqual(code, 2)
        self.assertIn("--desk", err)
        self.assertEqual(self.live("t52"), "live")


class Refuses(CloseCase):
    def test_never_a_lead_by_label_or_by_its_live_sessions_line(self):
        self.session("t41", name="lead-2", desk=str(self.d), role="lead")
        self.refused("t41", "it is a lead")
        self.session("t44", name="old-lead", desk=str(self.d))
        call("status", "add", "--section", "Live sessions", "--id", "old-lead-t44",
             "Pond / old-lead (hub-node/t44): lead, claude, since 2026-12-07T10:00:00Z")
        self.refused("t44", "it is a lead")

    def test_never_the_owners_session_nor_itself(self):
        self.session("t61", name="chat", desk=str(self.d), role="owner")
        self.refused("t61", "the owner's own session")
        err = self.refused("t40", "it is this session")
        self.assertIn("it is a lead", err)

    def test_never_a_working_session(self):
        self.session("t50", desk=str(self.d), role="worker", state="working")
        self.refused("t50", "it is working (mid-turn)")

    def test_never_a_session_a_live_session_waits_on(self):
        self.session("t50", name="builder", desk=str(self.d), role="worker")
        self.session("t51", name="verifier", desk=str(self.d), role="worker",
                     **{"waiting-on": "hub-node/t50", "waiting-for": "the fix", "waiting-on-created-ms": "5000"})
        self.refused("t50", "Pond / verifier (hub-node/t51) is `desk wait`ing on it for \"the fix\"")

    def test_a_bare_waiting_on_label_counts_and_a_remote_bare_one_does_not(self):
        self.session("t50", desk=str(self.d), role="worker")
        self.session("t51", name="w", desk=str(self.d), role="worker", **{"waiting-on": "t50"})
        self.refused("t50", "(hub-node/t51) is `desk wait`ing on it")
        self.session("t51", name="w", desk=str(self.d), role="worker")
        ls = json.loads((self.world / "ls.json").read_text())
        ls["terminals"].append({"address": "model-node/t7", "name": "far", "state": "live"})
        (self.world / "ls.json").write_text(json.dumps(ls))
        labels = json.loads((self.world / "labels.json").read_text())
        labels["model-node/t7"] = {"waiting-on": "t50"}
        (self.world / "labels.json").write_text(json.dumps(labels))
        self.assertEqual(call("close", "t50")[0], 0)

    def test_a_wait_on_an_earlier_terminal_with_the_id_or_by_an_ended_session_does_not_hold(self):
        self.session("t50", desk=str(self.d), role="worker")
        self.session("t51", desk=str(self.d), role="worker",
                     **{"waiting-on": "hub-node/t50", "waiting-on-created-ms": "123"})
        self.session("t52", desk=str(self.d), role="worker", **{"waiting-on": "hub-node/t50"})
        self.term("t52", state="exited", name="t52-name", **{"waiting-on": "hub-node/t50"})
        self.assertEqual(call("close", "t50", "--reason", "done")[0], 0)

    def test_unknown_waiters_refuse(self):
        self.session("t50", desk=str(self.d), role="worker")
        (self.world / "refuse_ls").write_text("hc is down")
        self.refused("t50", "cannot be ruled out")

    def test_every_reason_is_listed_at_once(self):
        self.session("t50", desk=str(self.d), role="worker", state="working")
        self.session("t51", desk=str(self.d), role="worker", **{"waiting-on": "hub-node/t50"})
        err = self.refused("t50", "it is working", "is `desk wait`ing on it")
        self.assertEqual(err.count("\n  - "), 2, err)

    def test_an_unreadable_screen_refuses(self):
        self.session("t50", desk=str(self.d), screen=None)
        self.refused("t50", "cannot be read")

    def test_reason_ending_with_item_reference_refuses_a_reported_worker(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        self.get("t42", parent="t40")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")
        os.environ["HC_TERMINAL_ID"] = "t42"
        code, _, err = call("report", "--outcome", "done", "--summary", "Checked",
                            "--went-wrong", "none", "--worth-sharing", "none")
        self.assertEqual(code, 0, err)
        self.get("t42", status={"state": "done"})
        os.environ["HC_TERMINAL_ID"] = "t40"
        before = (self.d / "STATUS.md").read_text()
        self.refused("t42", "must not end", argv=("--reason", "done, see ^hkkv"))
        self.assertEqual((self.d / "STATUS.md").read_text(), before)

    def test_no_report_requires_an_explanation_before_closing(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")
        before = (self.d / "STATUS.md").read_text()
        self.refused("t42", "no-report", argv=("--reason", "n/a"))
        self.assertEqual((self.d / "STATUS.md").read_text(), before)
        self.assertFalse((self.d / "WENT-WRONG.md").exists())

    def test_a_line_moved_during_checks_leaves_the_terminal_alive(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")

        def move_line(*_):
            code, _, err = call("status", "move", "verify-pond-t42", "--section", "Notes")
            self.assertEqual(code, 0, err)
            return []

        with patch.object(desk, "sessions_waiting_on", side_effect=move_line):
            self.refused("t42", "moved out of Live sessions", argv=("--reason", "hung"))
        self.assertFalse((self.d / "WENT-WRONG.md").exists())

    def test_a_terminal_that_is_gone_or_on_another_machine_refuses(self):
        code, _, err = call("close", "t99")
        self.assertEqual(code, 2)
        self.assertIn("hub-node/t99 is not a live terminal here", err)
        self.session("t50", desk=str(self.d))
        self.term("t50", state="exited", name="t50-name")
        self.assertEqual(call("close", "t50")[0], 2)
        code, _, err = call("close", "model-node/t50")
        self.assertEqual(code, 2)
        self.assertIn("run `desk close t50` on model-node", err)
        self.assertEqual(call("close", "not a session")[0], 2)
        self.assertEqual(self.kills(), [])

    def test_a_failed_kill_says_so_and_marks_nothing(self):
        self.session("t42", name="verify-pond", desk=str(self.d), role="worker")
        call("status", "add", "--section", "Live sessions", "--id", "verify-pond-t42",
             "Pond / verify-pond (hub-node/t42): worker, codex, since 2026-12-07T10:00:00Z")
        (self.world / "refuse_kill").write_text("permission denied")
        code, out, err = call("close", "t42", "--reason", "hung")
        self.assertEqual(code, 2, out)
        self.assertIn("not closed: `hc kill t42` failed (permission denied)", err)
        self.assertIn("still live", err)
        self.assertEqual(self.live("t42"), "live")
        self.assertEqual(desk.parse_status((self.d / "STATUS.md").read_text()).find("verify-pond-t42")[0],
                         "Live sessions")
        self.assertFalse((self.d / "WENT-WRONG.md").exists())


class Worktrees(CloseCase):
    def setUp(self):
        super().setUp()
        self.origin, self.main, self.wt = self.tmp / "origin.git", self.tmp / "repo", self.tmp / "repo-wt"
        subprocess.run([*GIT, "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run([*GIT, "init", "-q", "-b", "main", str(self.main)], check=True)
        (self.main / "a.txt").write_text("a\n")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "first")
        git(self.main, "remote", "add", "origin", str(self.origin))
        git(self.main, "push", "-q", "origin", "main")
        git(self.main, "worktree", "add", "-q", "-b", "topic", str(self.wt), "origin/main")
        self.session("t50", name="builder", desk=str(self.d), role="worker", cwd=self.wt)

    def test_uncommitted_or_untracked_files_refuse(self):
        (self.wt / "new.txt").write_text("x\n")
        self.refused("t50", f"its worktree {self.wt} has 1 uncommitted or untracked file(s)")
        (self.wt / "new.txt").unlink()
        (self.wt / "a.txt").write_text("changed\n")
        self.refused("t50", "uncommitted or untracked")

    def test_unpushed_commits_refuse_and_pushed_ones_close_with_the_worktree_and_branch_kept(self):
        (self.wt / "b.txt").write_text("b\n")
        git(self.wt, "add", "b.txt")
        git(self.wt, "commit", "-q", "-m", "second")
        self.refused("t50", f"its worktree {self.wt} has 1 commit(s) on no remote branch")
        git(self.wt, "push", "-q", "origin", "topic")
        head = git(self.wt, "rev-parse", "HEAD")
        code, out, err = call("close", "t50", "--reason", "pushed")
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.live("t50"), "exited")
        self.assertTrue((self.wt / "b.txt").is_file())
        self.assertEqual(git(self.wt, "rev-parse", "HEAD"), head)
        self.assertIn("topic", git(self.main, "branch", "--list", "topic"))
        self.assertIn(str(self.wt), git(self.main, "worktree", "list"))
        self.assertIn(f"nothing was deleted: its folder {self.wt}", out)

    def test_the_worktree_its_live_sessions_line_names_is_checked_too(self):
        self.session("t51", name="mover", desk=str(self.d), role="worker", cwd=self.tmp)
        call("status", "add", "--section", "Live sessions", "--id", "mover-t51",
             f"Pond / mover (hub-node/t51): worker, claude, since 2026-12-07T10:00:00Z, worktree {self.wt} on topic "
             f"for ^ab12: task")
        (self.wt / "new.txt").write_text("x\n")
        self.refused("t51", "uncommitted or untracked", argv=("--reason", "moved away"))

    def test_a_main_checkout_is_shared_and_does_not_hold(self):
        (self.main / "stray.txt").write_text("the checkout's, not the session's\n")
        self.session("t51", desk=str(self.d), cwd=self.main)
        self.assertEqual(call("close", "t51")[0], 0)
        self.assertTrue((self.main / "stray.txt").is_file())

    def test_a_worktree_git_cannot_read_refuses(self):
        (self.wt / ".git").write_text("gitdir: /nonexistent/place\n")
        self.refused("t50", "cannot be ruled out")



class VerifierScratch(CloseCase):


    def setUp(self):
        super().setUp()
        self.root = self.tmp / "scratch-root"
        self.root.mkdir()
        for name, value in (("VERIFY_SCRATCH_ROOT", self.root), ("VERIFY_SCRATCH_WAIT", 0.5)):
            patcher = patch.object(desk, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.origin = self.tmp / "origin.git"
        git(self.tmp, "init", "-q", "--bare", str(self.origin))
        self.repo = self.tmp / "repo"
        git(self.tmp, "clone", "-q", str(self.origin), str(self.repo))
        (self.repo / ".gitignore").write_text("build/\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.attempt = "a" * 32
        self.scratch = desk.verifier_scratch(self.attempt)
        self.scratch.mkdir(mode=0o700)
        for empty in ("home/.cache/pip", "home/.config", "tmp"):
            (self.scratch / empty).mkdir(parents=True)

    def pin(self, tid="t42", scratch=None, verdict=True):
        row = {"name": "verify-pond", "item": "pond", "head": "b" * 40, "attempt": self.attempt,
               "terminal": f"{desk.machine_name()}/{tid}"}
        desk.journal_append(self.d, dict(row, cmd="verifier-start", parent=f"{desk.machine_name()}/t40",
                                         parent_created_ms=1000, scratch=str(scratch or self.scratch)))
        if verdict:
            desk.journal_append(self.d, dict(row, cmd="verifier-verdict", event="c" * 32, verdict="CHANGES",
                                             note="x", at_ms=2000))

    def close(self, reason="verdict read", tid="t42", name="verify-pond"):
        self.session(tid, name=name, desk=str(self.d), role="worker", verify__attempt=self.attempt)
        code, out, err = call("close", tid, "--reason", reason)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def kept(self, out, why):
        self.assertIn(f"kept the verifier scratch folder {self.scratch} of {desk.machine_name()}/t42 (", out)
        self.assertIn(why, out)
        self.assertIn("told the desk's lead", out)
        self.assertNotIn("removed", out)
        self.assertTrue(any(line.startswith("nothing was deleted: its folder") for line in out.splitlines()), out)
        told = [s for s in self.sends() if s["target"] == "t40" and str(self.scratch) in s["text"]]
        self.assertEqual(len(told), 1, told)
        self.assertTrue(told[0]["text"].startswith(desk.WATCH_MARK))
        self.assertNotIn("\n", told[0]["text"])
        self.assertTrue(self.scratch.is_dir())

    def worktree(self, name="checkout"):
        checkout = self.scratch / name
        git(self.repo, "worktree", "add", "-q", "--detach", str(checkout), "HEAD")
        return checkout

    def clone(self, where="clone"):
        clone = self.scratch / where
        clone.parent.mkdir(parents=True, exist_ok=True)
        git(self.tmp, "clone", "-q", str(self.origin), str(clone))
        return clone

    def worktrees(self):
        return git(self.repo, "worktree", "list", "--porcelain")

    def test_an_all_empty_scratch_is_removed_and_the_summary_says_so(self):
        self.pin()
        out = self.close()
        self.assertIn(f"removed the empty verifier scratch folder {self.scratch} and the 5 empty folder(s) in it "
                      "(rmdir)", out)
        self.assertIn(f"apart from the empty scratch folder {self.scratch}, nothing was deleted: its folder", out)
        self.assertFalse(self.scratch.exists())
        self.assertTrue(self.root.is_dir())
        self.assertEqual([s for s in self.sends() if str(self.scratch) in s["text"]], [])

    def test_a_removal_that_stops_part_way_says_what_went_and_what_stayed(self):
        self.pin()
        real, calls = os.rmdir, []

        def busy(path, *a, **k):
            calls.append(path)
            if len(calls) == 2:
                raise OSError(16, "Device or resource busy")
            return real(path, *a, **k)

        with patch.object(desk.os, "rmdir", side_effect=busy):
            out = self.close()
        self.assertIn(f"kept the verifier scratch folder {self.scratch} of {desk.machine_name()}/t42 (", out)
        self.assertIn(f"removed 1 empty folder(s) in {self.scratch}, then stopped: ", out)
        self.assertIn("would not go (Device or resource busy)", out)
        self.assertIn(f"apart from 1 empty folder(s) in {self.scratch}, nothing was deleted", out)
        self.assertFalse(any(line.startswith("nothing was deleted") for line in out.splitlines()), out)
        self.assertTrue(self.scratch.is_dir())

    def test_without_a_verdict_only_a_stopped_close_removes_it(self):
        self.pin(verdict=False)
        self.kept(self.close("hung"), "no verdict is recorded and the close reason does not say stopped")
        self.assertTrue((self.scratch / "home" / ".cache" / "pip").is_dir())
        out = self.close("stopped by the lead: head changed")
        self.assertIn(f"removed the empty verifier scratch folder {self.scratch}", out)
        self.assertFalse(self.scratch.exists())

    def test_a_live_process_inside_keeps_it(self):
        self.pin()
        sleeper = subprocess.Popen(["sleep", "30"], cwd=self.scratch / "tmp")
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        self.kept(self.close(), f"a live process is inside it (pid {sleeper.pid}")

    def test_a_symlink_in_its_place_is_kept_and_its_target_untouched(self):
        elsewhere = self.tmp / "elsewhere"
        self.scratch.rename(elsewhere)
        self.scratch.symlink_to(elsewhere)
        self.pin()
        out = self.close()
        self.assertIn("its scratch folder is not a real folder (a link or a file)", out)
        self.assertIn("(not counted)", out)
        self.assertTrue((elsewhere / "home" / ".cache" / "pip").is_dir())
        self.assertTrue(self.scratch.is_symlink())

    def test_a_folder_desk_did_not_record_for_this_attempt_is_kept(self):
        for case, pin in (("another path", dict(scratch=self.tmp / "other")), ("another terminal", dict(tid="t49")),
                          ("no pin", None)):
            with self.subTest(case=case):
                (self.d / desk.STATUS_JOURNAL).unlink(missing_ok=True)
                if pin is not None:
                    self.pin(**pin)
                out = self.close()
                self.assertIn("it is not the scratch folder desk recorded for this verifier attempt", out)
                self.assertTrue((self.scratch / "tmp").is_dir())

    def test_any_file_or_link_keeps_the_folder_and_another_worker_removes_nothing(self):
        (self.scratch / "tmp" / "notes.md").write_text("findings\n")
        self.pin()
        self.kept(self.close(), f"it holds {self.scratch / 'tmp' / 'notes.md'}; desk removes only a folder of "
                                "nothing but empty folders")
        self.assertEqual((self.scratch / "tmp" / "notes.md").read_text(), "findings\n")
        (self.scratch / "tmp" / "notes.md").unlink()
        (self.scratch / "tmp" / "dangling").symlink_to(self.tmp / "nowhere")
        out = self.close()
        self.assertIn(f"it holds {self.scratch / 'tmp' / 'dangling'}", out)
        self.assertTrue((self.scratch / "tmp" / "dangling").is_symlink())
        out = self.close(tid="t43", name="builder")
        self.assertNotIn("scratch", out)

    def test_a_link_to_a_folder_elsewhere_is_kept_and_its_target_untouched(self):
        sibling = self.tmp / "sibling"
        git(self.repo, "worktree", "add", "-q", "--detach", str(sibling / "checkout"), "HEAD")
        (self.scratch / "via").symlink_to(sibling)
        self.pin()
        self.kept(self.close(), f"it holds {self.scratch / 'via'}")
        self.assertTrue((sibling / "checkout" / ".gitignore").is_file())
        self.assertIn(str(sibling / "checkout"), self.worktrees())



    def test_round2_a_nested_clone_with_its_only_untracked_file_is_kept(self):
        clone = self.clone("deep/down/clone")
        (clone / "only_copy.py").write_text("print('nowhere else')\n")
        self.pin()
        out = self.close()
        self.assertEqual((clone / "only_copy.py").read_text(), "print('nowhere else')\n")
        self.kept(out, "it holds")

    def test_round2_a_nested_clone_whose_only_copy_its_own_gitignore_hides_is_kept(self):
        clone = self.clone("deep/clone")
        (clone / ".git" / "info" / "exclude").write_text(".env\n")
        (clone / ".env").write_text("TOKEN=only-here\n")
        self.pin()
        out = self.close()
        self.assertEqual((clone / ".env").read_text(), "TOKEN=only-here\n")
        self.kept(out, "it holds")

    def test_round3_a_clone_whose_only_new_commit_is_under_a_tag_is_kept(self):
        clone = self.clone()
        git(clone, "commit", "-q", "--allow-empty", "-m", "tagged only")
        git(clone, "tag", "kept-by-tag")
        tagged = git(clone, "rev-parse", "kept-by-tag").strip()
        git(clone, "reset", "-q", "--hard", "origin/main")
        self.pin()
        out = self.close()
        self.assertEqual(git(clone, "rev-parse", "kept-by-tag").strip(), tagged)
        self.kept(out, "it holds")

    def test_round3_a_clean_worktree_is_kept_and_no_worktree_metadata_is_pruned(self):
        checkout = self.worktree()
        unrelated = self.tmp / "unrelated"
        git(self.repo, "worktree", "add", "-q", "--detach", str(unrelated), "HEAD")
        (self.tmp / "moved-away").mkdir()
        unrelated.rename(self.tmp / "moved-away" / "unrelated")
        self.pin()
        out = self.close()
        self.assertTrue((checkout / ".gitignore").is_file())
        listed = self.worktrees()
        self.assertIn(str(checkout), listed)
        self.assertIn(str(unrelated), listed)
        self.kept(out, "it holds")

    def test_round3_one_locked_worktree_beside_a_clean_one_keeps_both_and_says_nothing_went(self):
        locked = self.worktree("locked")
        git(self.repo, "worktree", "lock", str(locked))
        clean = [self.worktree(f"clean-{n}") for n in range(3)]
        self.pin()
        out = self.close()
        listed = self.worktrees()
        for checkout in (locked, *clean):
            self.assertTrue((checkout / ".gitignore").is_file(), checkout)
            self.assertIn(str(checkout), listed)
        self.kept(out, "it holds")

    def test_round3_a_detached_worktree_with_an_unpushed_commit_is_kept(self):
        checkout = self.worktree()
        (checkout / "fix.py").write_text("x = 1\n")
        git(checkout, "add", "fix.py")
        git(checkout, "commit", "-q", "-m", "local only")
        self.pin()
        out = self.close()
        self.assertTrue((checkout / "fix.py").is_file())
        self.kept(out, "it holds")
