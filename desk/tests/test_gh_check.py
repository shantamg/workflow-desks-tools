'test gh check'
import os
import subprocess
import sys

from test_desk import TmpCase, call, desk

FAKE_GH = r'''
import os
import sys

args = sys.argv[1:]
with open(os.environ["CHECK_CALLS"], "a") as log:
    print(" ".join(args), file=log)
mode = os.environ["CHECK_MODE"]
if args == ["api", "/installation/repositories", "--jq", ".total_count"]:
    if mode in ("app", "empty-app"):
        print("5" if mode == "app" else "0")
    elif mode == "no-login":
        print("To get started with GitHub CLI, please run:  gh auth login", file=sys.stderr)
        sys.exit(4)
    else:
        status = 401 if mode == "lost" else 403
        print(f"gh: request refused (HTTP {status})", file=sys.stderr)
        print("untrusted diagnostic", file=sys.stderr)
        sys.exit(1)
elif len(args) == 4 and args[0] == "api" and args[1].startswith("repos/") and args[2:] == ["--jq", ".permissions.push"]:
    print("false" if mode == "read-only" else "true")
else:
    sys.exit(99)
'''


class GhCheck(TmpCase):
    def setUp(self):
        super().setUp()
        self.calls = self.tmp / "calls"
        fake = self.tmp / "fake-gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake.chmod(0o755)
        os.environ.update(DESK_GH=str(fake), CHECK_CALLS=str(self.calls))
        os.chdir(self.tmp)

    def check(self, mode, status, line, *args):
        os.environ["CHECK_MODE"] = mode
        self.assertEqual(call("gh-check", *args), (status, line + "\n", ""))

    def test_app_does_not_need_a_repo(self):
        self.check("app", 0, "GitHub App installation token ok (5 accessible repositories)")
        self.assertEqual(self.calls.read_text().splitlines(), [
            "api /installation/repositories --jq .total_count",
        ])

    def test_user_403_checks_push_access(self):
        self.check("user", 0, "GitHub user login ok (can push to owner/project)", "--repo", "owner/project")
        self.assertEqual(self.calls.read_text().splitlines(), [
            "api /installation/repositories --jq .total_count",
            "api repos/owner/project --jq .permissions.push",
        ])

    def test_user_host_without_wrapper_uses_gh_on_path(self):
        fake = self.tmp / "bin" / "gh"
        (self.tmp / "fake-gh").rename(fake)
        os.environ.pop("DESK_GH")
        self.check("user", 0, "GitHub user login ok (can push to owner/project)", "--repo", "owner/project")

    def test_app_without_repositories_is_not_ok(self):
        self.check("empty-app", 1, "GitHub App installation token not ok (0 accessible repositories)")

    def test_user_without_push_is_not_ok(self):
        self.check("read-only", 1, "GitHub user login not ok (no push access to owner/project)",
                   "--repo", "owner/project")

    def test_lost_login_does_not_expose_gh_output(self):
        self.check("lost", 1, "GitHub login unknown not ok (authentication rejected, HTTP 401)")
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_missing_login_has_a_safe_diagnostic(self):
        self.check("no-login", 1, "GitHub login unknown not ok (no GitHub CLI login found)")

    def test_default_uses_desk_repository(self):
        (self.tmp / "DESK.md").write_text(
            "# My desk\n\n## Repositories\n\n| Name | GitHub |\n| --- | --- |\n| project | owner/project |\n"
        )
        self.check("user", 0, "GitHub user login ok (can push to owner/project)")

    def test_default_uses_worktree_origin(self):
        subprocess.run(["git", "init", "-q"], check=True)
        subprocess.run(["git", "remote", "add", "origin", "git@github.com:owner/project.git"], check=True)
        self.check("user", 0, "GitHub user login ok (can push to owner/project)")

    def test_default_uses_linked_checkout_origin(self):
        (self.tmp / "DESK.md").touch()
        clone = self.tmp / "clone"
        clone.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=clone, check=True)
        subprocess.run(["git", "remote", "add", "origin", "https://github.com/owner/project.git"],
                       cwd=clone, check=True)
        (self.tmp / "repo").symlink_to(clone)
        self.check("user", 0, "GitHub user login ok (can push to owner/project)")

    def test_user_without_default_gets_repo_hint(self):
        self.check("user", 1, "GitHub user login not ok (no default repository, pass --repo owner/name)")

    def test_worker_preamble_points_to_check(self):
        brief = desk.role_preamble("worker", self.tmp, "Test", self.tmp)
        self.assertIn("check gh access with 'desk gh-check'", brief)
