'test inventory'
import contextlib
import io
import random
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_gather_host import gather_host as host, sh
from test_verdicts import ctx, ids, sweep, wt


def scan(result):
    with patch.object(host, "git", return_value=result):
        return host.ignored_inventory("/unused", sweep.INSPECT_IGNORED_DIRS)


class Inventory(unittest.TestCase):
    def setUp(self):
        self.row = wt("/w")
        self.close = sweep.judge_worktree(self.row, ctx())
        self.calls = self.enter_mock(patch.object(sweep, "on_machine", return_value=(0, "", "")))
        self.fresh = self.enter_mock(patch.object(sweep, "python_on", return_value=self.row))

    def enter_mock(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def apply(self, row, verdict):
        with contextlib.redirect_stdout(io.StringIO()):
            return sweep.apply_worktrees({"worktrees": [row]}, [verdict])

    def assert_kept(self, report):
        row = {k: v for k, v in self.row.items() if not k.startswith("ignored_")}
        row.update(report)
        verdict = sweep.judge_worktree(row, ctx())
        self.assertEqual((verdict["kind"], ids(verdict)), ("keep", ["W7"]))
        self.apply(row, verdict)
        self.apply(row, self.close)
        self.apply(self.row, dict(self.close, evidence=report))
        self.fresh.return_value = report
        self.assertEqual(self.apply(self.row, self.close), 1)
        self.calls.assert_not_called()

    def test_git_failure_warning_partial_or_malformed_output(self):
        for result in [(128, "", "failed"), (99, "!! a.log\0", "timeout"), (0, "", "permission denied"),
                       (0, None, ""), (0, "!! a.log", ""), (0, "!! a.log\0bad\0", ""), (0, "!! \0", ""),
                       (0, "!! a.log\0\0", ""), (0, "?? new\0", ""), (0, "!! .env\nb.log\0", ""),
                       (0, "!! a.log\0!! a.log\0", ""), (0, "!! .env\0", "")]:
            with self.subTest(result=result):
                self.assert_kept(scan(result))

    def test_git_timeout_and_decode_error(self):
        for error in [subprocess.TimeoutExpired("git", 30), UnicodeError(), OSError()]:
            with patch.object(host.subprocess, "run", side_effect=error):
                self.assert_kept(host.ignored_inventory("/unused", []))

    def test_missing_legacy_inconsistent_or_malformed_report(self):
        valid = scan((0, "!! x.log\0", ""))
        self.assert_kept({})
        for key in valid:
            self.assert_kept({k: v for k, v in valid.items() if k != key})
        for update in [dict(ignored_count=True), dict(ignored_count=0), dict(ignored_ok=1),
                       dict(ignored_truncated=0), dict(ignored_truncated=True), dict(ignored_all=[]),
                       dict(ignored_sample=[".env"]), dict(ignored_all="x.log")]:
            self.assert_kept(dict(valid, **update))
        for bad in ["", " ", "/x.log", "../x.log", "a//x.log", "a\0.log", None, {}, [], 5]:
            self.assert_kept(dict(valid, ignored_sample=[bad], ignored_all=[bad]))

    def test_seeded_bad_field_types(self):
        rng = random.Random(73)
        valid = scan((0, "", ""))
        for _ in range(100):
            key = rng.choice(list(valid))
            value = rng.choice([None, 2.5, {}, "false", ["x.log", None]])
            self.assert_kept(dict(valid, **{key: value}))

    def test_truncated_even_if_every_listed_path_is_allowed(self):
        data = "".join(f"!! {i}.log\0" for i in range(host.INVENTORY_LIMIT + 1))
        report = scan((0, data, ""))
        self.assertTrue(report["ignored_truncated"])
        self.assert_kept(report)

    def test_expansion_missing_partial_unreadable_or_oversized(self):
        for error in [PermissionError(), FileNotFoundError(), RecursionError()]:
            with patch.object(host, "inspected_files", side_effect=error):
                self.assert_kept(scan((0, "!! .vercel/\0", "")))

        def partial(*args):
            yield ".vercel/project.json"
            raise PermissionError()

        with patch.object(host, "inspected_files", partial):
            self.assert_kept(scan((0, "!! .vercel/\0", "")))
        for paths in [[], [".vercel/project.json"] * (host.EXPAND_LIMIT + 1)]:
            with patch.object(host, "inspected_files", return_value=paths):
                self.assert_kept(scan((0, "!! .vercel/\0", "")))

    def test_failed_recheck_or_missing_verdict_evidence(self):
        for error in [RuntimeError(), ValueError(), OSError(), subprocess.TimeoutExpired("python3", 60)]:
            self.fresh.side_effect = error
            self.assertEqual(self.apply(self.row, self.close), 1)
        self.fresh.side_effect = None
        for bad in [None, [], True, ""]:
            self.fresh.return_value = bad
            self.assertEqual(self.apply(self.row, self.close), 1)
        self.fresh.return_value = self.row
        self.assertEqual(self.apply(self.row, dict(self.close, evidence=None)), 1)
        self.calls.assert_not_called()

    def test_real_git_linked_worktree_and_changed_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, linked = root / "repo", root / "linked"
            sh(root, "init", "-qb", "main", str(repo))
            (repo / ".gitignore").write_text("*.log\n.env\n.vercel/\n")
            sh(repo, "add", ".gitignore")
            sh(repo, "commit", "-qm", "base")
            sh(repo, "remote", "add", "origin", str(repo))
            sh(repo, "worktree", "add", "-qb", "feature", str(linked))

            def gather():
                facts = host.repo_facts(str(repo / ".git"), True, sweep.INSPECT_IGNORED_DIRS)
                return sweep.flatten_worktrees({"mac": {"repos": [facts]}}, {}, {})[1]

            self.fresh.side_effect = lambda m, script, req, **kw: host.ignored_inventory(
                req["inventory_path"], req["expand_ignored"])
            for name in [None, "build report.log", ".vercel/project.json", ".vercel/README.txt"]:
                if name:
                    (linked / name).parent.mkdir(exist_ok=True)
                    (linked / name).write_text("build")
                row = gather()
                close = sweep.judge_worktree(row, ctx())
                self.assertEqual(close["kind"], "close")
                self.assertEqual(self.apply(row, close), 0)
                self.assertIn("remove", self.calls.call_args_list[0].args[1])
                self.calls.reset_mock()

            (linked / ".env").write_text("keep")
            self.assertEqual(self.apply(row, close), 1)
            self.assertEqual(ids(sweep.judge_worktree(gather(), ctx())), ["W7"])
            git = host.git

            def fail_ignored(path, *args, **kwargs):
                if path == row["path"] and "--ignored=traditional" in args:
                    return 128, "", "failed"
                return git(path, *args, **kwargs)

            with patch.object(host, "git", fail_ignored):
                failed = gather()
                self.assertEqual(ids(sweep.judge_worktree(failed, ctx())), ["W7"])
                self.assertEqual(self.apply(failed, close), 1)
                self.assertEqual(self.apply(row, close), 1)
            self.calls.assert_not_called()
