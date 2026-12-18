import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import isolation
from isolation import guard, temporary_home

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
spec = importlib.util.spec_from_file_location("desk", HERE.parent / "desk.py")
desk = importlib.util.module_from_spec(spec)
with temporary_home():
    spec.loader.exec_module(desk)

NOW = 1796400000000



os.environ["DESK_ONLY_HC"] = "/nonexistent/hc"

os.environ["DESK_ALERT_CMD"] = "/nonexistent/herdr-telegram"
os.environ.pop("HC_TERMINAL_ID", None)

os.environ.pop("INVOCATION_ID", None)
os.environ.pop("DESK_REMINDER_FIRING", None)


def call(*argv, stdin=""):

    out, err = io.StringIO(), io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = desk.main(list(argv))
    finally:
        sys.stdin = old_stdin
    return code, out.getvalue(), err.getvalue()


class IsolatedCase(unittest.TestCase):
    def run(self, result=None):
        cwd = os.getcwd()
        with guard() as violations, temporary_home() as self.tmp:
            home = Path.home()
            answer_etc = self.tmp / "etc-hq-answer"
            with mock.patch.multiple(
                desk,
                DESK_ROOT=self.tmp / "desks",
                STATE_DIR=self.tmp / "state",
                CONFIG_DIR=self.tmp / "config",
                PORTAL_ANSWERS=home / ".local/state/hq-portal/answers.jsonl",
                SOFTWARE_DIR=home / "Software",
                CLAUDE_HOME=home / ".claude",
                APPROVAL_PATHS=(desk.APPROVAL_PATHS[0], *(
                    home / suffix / "desk-ask" / desk.APPROVAL_FILE
                    for suffix in (".local/share/desk-src/skills", ".agents/skills")
                )),
                REMOTE_DESK=str(HERE.parent / "desk.py"),
                ANSWER_ETC=answer_etc,
                ANSWER_ALLOWED_SIGNERS=answer_etc / "allowed_signers",
                ANSWER_MODE_FILE=answer_etc / "mode",
                ANSWER_SINCE_FILE=answer_etc / "since",
                ANSWER_EXEMPT_FILE=answer_etc / "exempt",
                ANSWER_VERIFY_PY=self.tmp / "usr-local-lib-hq-answer" / "verify.py",
                ANSWER_VERIFY_BUNDLED=(desk.ANSWER_VERIFY_BUNDLED[0],
                                       home / ".local/share/desk-src/hq-answer/verify.py"),
                BOUNDARY_SIGNING_KEY=self.tmp / "var/lib/hq-portal/sign/portal_ed25519",
                BOUNDARY_SOCKETS=(self.tmp / "run/hq-portal/portal.sock",
                                  self.tmp / f"run/user/{os.getuid()}/hq-portal/portal.sock"),
                BOUNDARY_MAC_SERVE=self.tmp / "usr/local/bin/desk-mac-serve",
                BOUNDARY_PROC=self.tmp / "proc",
            ):
                self.addCleanup(self.assertEqual, violations, [], "attempted live filesystem access")
                try:
                    return super().run(result)
                finally:
                    os.chdir(cwd)


class IsolationChecks(IsolatedCase):
    def test_executable_lookup_ignores_inherited_home_config_path(self):
        runner_home = self.tmp / "runner-home"
        composer_bin = runner_home / ".config/composer/vendor/bin"
        composer_bin.mkdir(parents=True)

        class LooksUpGit(IsolatedCase):
            def runTest(self):
                self.assertIsNotNone(shutil.which("git"))

        env = {"HOME": str(runner_home), "PATH": f"{composer_bin}:{os.environ['PATH']}"}
        with mock.patch.dict(os.environ, env), mock.patch.object(
            isolation, "LIVE", {*isolation.LIVE, str(runner_home / ".config")}
        ):
            result = LooksUpGit().run()
        self.assertEqual(result.testsRun, 1)
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)

    def test_environment_and_cached_desk_paths_are_temporary(self):
        paths = [Path(os.environ[name]) for name in
                 ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "DESK_ROOT")]
        paths += [desk.PORTAL_ANSWERS, desk.CONFIG_DIR, desk.STATE_DIR, desk.DESK_ROOT,
                  desk.CLAUDE_HOME, desk.SOFTWARE_DIR, *desk.APPROVAL_PATHS[1:],
                  desk.ANSWER_MODE_FILE, desk.ANSWER_VERIFY_PY, desk.ANSWER_VERIFY_BUNDLED[1],
                  desk.BOUNDARY_SIGNING_KEY, *desk.BOUNDARY_SOCKETS, desk.BOUNDARY_MAC_SERVE,
                  desk.BOUNDARY_PROC]
        for path in paths:
            self.assertTrue(path.is_relative_to(self.tmp), path)

    def test_tool_lookup_ignores_live_config_path_entries(self):
        live = self.tmp / "runner" / ".config"
        composer = live / "composer/vendor/bin"
        tools = self.tmp / "safe-bin"
        composer.mkdir(parents=True)
        tools.mkdir()
        path = os.pathsep.join(map(str, (composer, tools, "/usr/bin")))
        with mock.patch.object(isolation, "LIVE", {str(live)}), mock.patch.dict(os.environ, PATH=path):
            with guard() as violations, temporary_home():
                self.assertEqual(os.get_exec_path(), ["/usr/bin", "/bin", "/usr/sbin", "/sbin"])
                self.assertIsNotNone(shutil.which("sh"))
            self.assertEqual(violations, [])

    def test_reads_and_writes_are_blocked_before_touching_protected_state(self):
        live = self.tmp / "pretend-live"
        live.mkdir()
        ready = live / "ready"
        ready.write_text("keep")
        alias = self.tmp / "alias"
        alias.symlink_to(live, target_is_directory=True)
        with mock.patch.object(isolation, "LIVE", {str(live)}), guard() as violations:
            for action in ((alias / "ready").read_text, ready.stat, lambda: list(live.iterdir()),
                           ready.unlink, lambda: ready.write_text("wrong")):
                with self.assertRaisesRegex(AssertionError, "live path"):
                    action()
        self.assertEqual(len(violations), 5)
        self.assertEqual(ready.read_text(), "keep")

    def test_swallowing_a_live_access_error_still_fails_the_case(self):
        live = self.tmp / "pretend-live"
        live.mkdir()

        class SwallowsAccessError(IsolatedCase):
            def runTest(self):
                with contextlib.suppress(AssertionError):
                    (live / "answers.jsonl").read_text()

        with mock.patch.object(isolation, "LIVE", {str(live)}):
            result = SwallowsAccessError().run()
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(len(result.failures), 1)
        self.assertIn("attempted live filesystem access", result.failures[0][1])


class TmpCase(IsolatedCase):
    def setUp(self):
        self.addCleanup(setattr, desk, "LEAD_SETTLE_S", desk.LEAD_SETTLE_S)
        desk.LEAD_SETTLE_S = 0
        for name in ("BOX_RECHECK_S", "OLD_BOX_RECHECK_S"):
            self.addCleanup(setattr, desk, name, getattr(desk, name))
            setattr(desk, name, 0)
        os.environ["DESK_MACHINE"] = "hub-node"
        os.environ.pop("HC_TERMINAL_ID", None)
        self.fake_hc()

        self._digests = desk.owner_digests
        self.addCleanup(setattr, desk, "owner_digests", self._digests)
        desk.owner_digests = lambda *a, **k: []

    def cd(self, path):
        os.chdir(path)
        os.environ["PWD"] = str(path)

    def fake_hc(self):

        world = self.tmp / "hc-world"
        (world / "get").mkdir(parents=True, exist_ok=True)
        bindir = self.tmp / "bin"
        bindir.mkdir(exist_ok=True)
        hc = bindir / "hc"
        hc.write_text(f"#!{sys.executable} -S\n" + (HERE / "fake_hc.py").read_text())
        hc.chmod(hc.stat().st_mode | stat.S_IEXEC)


        tg = bindir / "herdr-telegram"
        tg.write_text("#!/bin/sh\nexit 0\n")
        tg.chmod(0o755)

        cron = bindir / "crontab"
        cron.write_text('#!/bin/sh\nf="$FAKE_HC/crontab"\n[ -f "$f" ] && exec cat "$f"\necho "no crontab for test" >&2\nexit 1\n')
        cron.chmod(0o755)
        os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"
        os.environ["FAKE_HC"] = str(world)
        os.environ["DESK_ONLY_HC"] = str(hc)

        os.environ["DESK_GH"] = str(bindir / "gh")
        tg = bindir / "herdr-telegram"
        tg.write_text(f"#!{sys.executable}\n" + (HERE / "fake_herdr_telegram.py").read_text())
        tg.chmod(tg.stat().st_mode | stat.S_IEXEC)
        os.environ["DESK_ALERT_CMD"] = str(tg)
        return world


def make_repo_with_worktree(root):

    repo, wt = root / "product", root / "product-wt"
    (repo / ".git" / "worktrees" / "product-wt").mkdir(parents=True)
    (repo / "frontend").mkdir()
    (wt / "frontend").mkdir(parents=True)
    gitdir = repo / ".git" / "worktrees" / "product-wt"
    (gitdir / "commondir").write_text("../..\n")
    (wt / ".git").write_text(f"gitdir: {gitdir}\n")
    return repo, wt





desk.OWNER_TZ = 'America/Tijuana'
desk.GITHUB_OWNER = "demo-org"
desk.VERIFIER_BOT = "demo-review[bot]"
desk.MERGE_REPOS = {
    "demo-workspace-tools": {"clone": "~/Software/demo-workspace", "tests": ["verify/tests"], "method": "merge"},
    "demo-quota": {"clone": "~/Software/demo-quota", "tests": ["verify/tests"], "method": "merge"},
    "demo-interface": {"clone": "~/Software/demo-interface", "tests": ["verify/tests"], "method": "merge"},
    "demo-meter": {"clone": "~/Software/demo-meter", "tests": ["verify/tests"], "method": "merge"},
    "demo-relay": {"clone": "~/Software/demo-relay",
                         "tests": ["Python 3.9 on macOS", "Python 3.13 on macOS"], "method": "squash"},
}
desk.VERIFY_SUITES = {"demo-workspace-tools": desk.DESK_SUITES}
desk.ALERT_MACHINE = "lab-node"
desk.VERIFY_HOST = "model-node"
desk.VERIFY_FALLBACK = "hub-node"
desk.TOOLING_ACCOUNTS = ("team", "sample")
desk.HQ_MACHINE = "hub-node"
desk.FINDS_TOOLING_REPOS = ("demo-org/demo-workspace-tools", "demo-org/demo-relay", "demo-org/demo-quota",
                       "demo-org/demo-interface", "demo-org/demo-meter")
