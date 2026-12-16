'test gather host'
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gather_host  # noqa: E402

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def sh(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env=GIT_ENV).stdout.strip()


def commit(cwd, name):
    (Path(cwd) / name).write_text(name)
    sh(cwd, "add", name)
    sh(cwd, "commit", "-qm", name)
    return sh(cwd, "rev-parse", "HEAD")


class RemoteReachability(unittest.TestCase):


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.origin, self.repo, self.other = root / "origin.git", root / "repo", root / "other"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env=GIT_ENV)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True, env=GIT_ENV,
                       capture_output=True)
        sh(self.repo, "checkout", "-qb", "main")
        commit(self.repo, "base")
        sh(self.repo, "push", "-q", "-u", "origin", "main")
        sh(self.repo, "remote", "set-head", "origin", "main")
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.other)], check=True, env=GIT_ENV,
                       capture_output=True)

    def tearDown(self):
        self.tmp.cleanup()

    def facts(self, path):
        cdir = gather_host.common_dir(str(self.repo))
        rows = gather_host.repo_facts(cdir, True)["worktrees"]
        return next(w for w in rows if os.path.realpath(w["path"]) == os.path.realpath(path))

    def test_branch_behind_its_upstream_with_remote_tip_known_locally(self):
        sh(self.repo, "checkout", "-qb", "feat")
        a = commit(self.repo, "a")
        commit(self.repo, "b")
        sh(self.repo, "push", "-q", "-u", "origin", "feat")
        sh(self.repo, "reset", "-q", "--hard", a)
        w = self.facts(self.repo)
        self.assertEqual(w["unpushed_count"], 0)
        self.assertEqual(w["remote_ref_containing"], "refs/heads/feat")

    def test_detached_tip_inside_another_pushed_branch(self):
        sh(self.repo, "checkout", "-qb", "feat")
        a = commit(self.repo, "a")
        commit(self.repo, "b")
        sh(self.repo, "push", "-q", "origin", "feat")
        wt = Path(self.tmp.name) / "wt"
        sh(self.repo, "worktree", "add", "-q", "--detach", str(wt), a)
        w = self.facts(wt)
        self.assertIsNone(w["branch"])
        self.assertEqual(w["unpushed_count"], 0)
        self.assertEqual(w["remote_ref_containing"], "refs/heads/feat")

    def test_remote_branch_moved_ahead_to_a_commit_this_clone_never_saw(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        sh(self.repo, "push", "-q", "-u", "origin", "feat")
        sh(self.repo, "update-ref", "-d", "refs/remotes/origin/feat")
        sh(self.other, "fetch", "-q", "origin", "feat:feat")
        sh(self.other, "checkout", "-q", "feat")
        newer = commit(self.other, "z")
        sh(self.other, "push", "-q", "origin", "feat")
        w = self.facts(self.repo)
        self.assertEqual(w["unpushed_count"], 1)
        self.assertIsNone(w["remote_ref_containing"])
        self.assertEqual(w["remote_tips_absent"], [{"ref": "refs/heads/feat", "sha": newer}])

    def test_local_only_commit_is_counted(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        w = self.facts(self.repo)
        self.assertEqual(w["unpushed_count"], 1)
        self.assertIsNone(w["remote_ref_containing"])
        self.assertEqual(w["remote_tips_absent"], [])

    def test_stale_tracking_ref_of_a_deleted_remote_branch_does_not_count(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        sh(self.repo, "push", "-q", "-u", "origin", "feat")
        sh(self.other, "push", "-q", "origin", "--delete", "feat")
        w = self.facts(self.repo)
        self.assertEqual(w["unpushed_count"], 1)
        self.assertIsNone(w["remote_ref_containing"])

    def test_ahead_and_behind_counts_against_the_local_tracking_ref(self):
        sh(self.repo, "checkout", "-qb", "feat")
        a = commit(self.repo, "a")
        commit(self.repo, "b")
        sh(self.repo, "push", "-q", "-u", "origin", "feat")
        sh(self.repo, "reset", "-q", "--hard", a)
        sh(self.other, "push", "-q", "origin", "--delete", "feat")
        w = self.facts(self.repo)
        self.assertEqual((w["upstream_ahead"], w["upstream_behind"]), (0, 1))
        self.assertEqual(w["unpushed_count"], 1)
        commit(self.repo, "c")
        self.assertEqual((self.facts(self.repo)["upstream_ahead"], self.facts(self.repo)["upstream_behind"]), (1, 1))

    def test_no_tracking_ref_gives_no_counts(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        w = self.facts(self.repo)
        self.assertIsNone(w["upstream_ahead"])
        self.assertIsNone(w["upstream_behind"])

    def test_unreadable_remote_gives_unknown_not_safe(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        sh(self.repo, "remote", "set-url", "origin", str(Path(self.tmp.name) / "gone.git"))
        w = self.facts(self.repo)
        self.assertIsNone(w["unpushed_count"])
        self.assertIsNone(w["remote_ref_containing"])

    def test_gathering_never_fetches(self):
        sh(self.repo, "checkout", "-qb", "feat")
        commit(self.repo, "a")
        sh(self.repo, "push", "-q", "-u", "origin", "feat")
        sh(self.other, "fetch", "-q", "origin", "feat:feat")
        sh(self.other, "checkout", "-q", "feat")
        newer = commit(self.other, "z")
        sh(self.other, "push", "-q", "origin", "feat")
        before = sh(self.repo, "for-each-ref")
        self.facts(self.repo)
        self.assertEqual(sh(self.repo, "for-each-ref"), before)
        r = subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", newer], env=GIT_ENV)
        self.assertNotEqual(r.returncode, 0)


class IgnoredExpansion(unittest.TestCase):
    def test_inspected_folders_are_listed_file_by_file_and_others_stay_collapsed(self):
        with tempfile.TemporaryDirectory() as d:
            for rel in ("app/.vercel/project.json", "app/.vercel/.env.production.local", "node_modules/x/index.js"):
                p = Path(d) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
            out = gather_host.expand_ignored(d, ["app/.vercel/", "node_modules/"], [".vercel"])
        self.assertEqual(sorted(out), ["app/.vercel/.env.production.local", "app/.vercel/project.json",
                                       "node_modules/"])

    def test_oversized_folder_stays_collapsed(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(5):
                p = Path(d) / ".terraform" / f"f{i}"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
            self.assertEqual(gather_host.expand_ignored(d, [".terraform/"], [".terraform"], limit=3), [".terraform/"])


class FinalMessage(unittest.TestCase):


    def write(self, records):
        fh = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
        fh.write("\n".join(json.dumps(r) for r in records) + "\n")
        fh.close()
        self.addCleanup(os.unlink, fh.name)
        return fh.name

    def test_claude_final_ignores_prompt_records_and_suggestions(self):
        path = self.write([
            {"type": "user", "message": {"role": "user", "content": "do it"}},
            {"type": "assistant", "isSidechain": False,
             "message": {"content": [{"type": "text", "text": "All done; PR #91 merged."}]}},
            {"type": "last-prompt", "lastPrompt": "Should I also deploy it to production?"},
            {"type": "system", "subtype": "away_summary", "content": "Want me to deploy?"},
            {"type": "assistant", "isSidechain": True,
             "message": {"content": [{"type": "text", "text": "Should I deploy?"}]}},
        ])
        self.assertEqual(gather_host.last_message_claude(path), "All done; PR #91 merged.")

    def test_codex_final_ignores_user_input(self):
        path = self.write([
            {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                  "content": [{"type": "output_text", "text": "Done."}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                  "content": [{"type": "input_text", "text": "Should I ship?"}]}},
        ])
        self.assertEqual(gather_host.last_message_codex(path), "Done.")


if __name__ == "__main__":
    unittest.main()
