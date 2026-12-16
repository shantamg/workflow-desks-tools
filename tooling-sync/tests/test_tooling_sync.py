import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tooling_sync as ts  # noqa: E402

CFG = ts.load_config('{\n  "host": "sync.invalid",\n  "mirrors": "mirrors",\n  "clones": "clones",\n  "hq_prefix": "tooling/",\n  "protected": [\n    "main",\n    "master",\n    "develop",\n    "trunk",\n    "release",\n    "release/*",\n    "gh-pages",\n    "production",\n    "staging"\n  ],\n  "repos": {\n    "demo-relay": "demo-org/demo-relay",\n    "demo-interface": "demo-org/demo-interface",\n    "demo-meter": "demo-org/demo-meter",\n    "demo-quota": "demo-org/demo-quota",\n    "demo-workspace": "demo-org/demo-workspace"\n  }\n}\n')


class Config(unittest.TestCase):
    def test_shipped_config_lists_the_five_repos(self):
        self.assertEqual(sorted(CFG["repos"]), ["demo-interface", "demo-meter", "demo-quota",
                                                "demo-relay", "demo-workspace"])

    def test_missing_key_and_bad_names_refused(self):
        with self.assertRaises(ts.SyncError):
            ts.load_config(json.dumps({"host": "h"}))
        bad = dict(CFG, repos={"../x": "~/x"})
        with self.assertRaises(ts.SyncError):
            ts.load_config(json.dumps(bad))


class Refs(unittest.TestCase):
    def test_github_slug(self):
        self.assertEqual(ts.github_slug("https://github.com/o/r.git\n"), "o/r")
        self.assertEqual(ts.github_slug("git@github.com:o/r"), "o/r")
        self.assertIsNone(ts.github_slug("ubuntu@hub-node:mirrors/r.git"))

    def test_origin_branches_drop_head(self):
        self.assertEqual(ts.origin_branches(["refs/remotes/origin/HEAD", "refs/remotes/origin/main",
                                             "refs/remotes/origin/feat/x", "refs/remotes/hq/tooling/y"]),
                         ["feat/x", "main"])

    def test_mirror_refspecs_force_github_prune_stale_keep_hq(self):
        specs = ts.mirror_refspecs(["main", "feat/x", "tooling/clash"],
                                   ["refs/heads/main", "refs/heads/old", "refs/heads/tooling/work"], "tooling/")
        self.assertEqual(specs, ["+refs/remotes/origin/main:refs/heads/main",
                                 "+refs/remotes/origin/feat/x:refs/heads/feat/x",
                                 ":refs/heads/old"])

    def test_ref_changes(self):
        self.assertEqual(ts.ref_changes({"a": "1", "b": "2", "c": "3"}, {"a": "1", "b": "9", "d": "4"}),
                         [("moved", "b", "2", "9"), ("gone", "c", "3", None), ("new", "d", None, "4")])
        self.assertEqual(ts.ref_changes({"a": "1"}, {"a": "1"}), [])

    def test_porcelain_counts(self):
        out = "To x\n*\trefs/a:refs/heads/a\t[new branch]\n+\tr:r\tforced\n-\t:refs/heads/o\t[deleted]\nDone\n"
        c = ts.porcelain_counts(out)
        self.assertEqual((c["*"], c["+"], c["-"]), (1, 1, 1))


class Publish(unittest.TestCase):
    def refuse(self, branch):
        return ts.publish_refusal(branch, "main", CFG["protected"], "tooling/")

    def test_refusals(self):
        self.assertIn("default", self.refuse("main"))
        self.assertIn("protected", self.refuse("master"))
        self.assertIn("protected", self.refuse("release/1.2"))
        self.assertIn("only tooling/", self.refuse("feat/x"))
        self.assertIn("not a branch", self.refuse("tooling/../main"))
        self.assertIn("not a branch", self.refuse("-f"))

    def test_default_other_than_main(self):
        self.assertIn("default", ts.publish_refusal("tooling/x", "tooling/x", [], "tooling/"))

    def test_allowed(self):
        self.assertIsNone(self.refuse("tooling/telegram-plan"))


def patch(path, *added):
    return "\n".join([f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", "@@ -1 +1 @@",
                      *("+" + a for a in added)]) + "\n"


class Scan(unittest.TestCase):

    AWS = "AKIA" + "Q" * 16
    GH = "gh" + "p_" + "a" * 36
    TG = "123456789:" + "AA" + "b" * 33
    KEY = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"

    def test_counts_and_paths_only(self):
        text = patch("cfg.py", f"key = '{self.AWS}'", f"t = '{self.GH}'", " context") + patch("k", self.KEY)
        found = ts.scan_patch(text)
        self.assertEqual(found[("aws-access-key", "cfg.py")], 1)
        self.assertEqual(found[("github-token", "cfg.py")], 1)
        self.assertEqual(found[("private-key", "k")], 1)
        for key in found:
            self.assertNotIn(self.AWS, key)

    def test_removed_and_context_lines_ignored(self):
        text = f"+++ b/x\n-{self.AWS}\n {self.TG}\n"
        self.assertFalse(ts.scan_patch(text))

    def test_telegram_and_assignment(self):
        found = ts.scan_patch(patch("a.json", f'"bot": "{self.TG}"', 'password = "hunter2hunter2"'))
        self.assertEqual(found[("telegram-bot-token", "a.json")], 1)
        self.assertEqual(found[("assigned-secret", "a.json")], 1)

    def test_secret_file_names(self):
        self.assertIn(("secret-file-name", "deploy/.env"), ts.scan_patch(patch("deploy/.env", "X=1")))
        self.assertFalse(ts.scan_patch(patch(".env.example", "X=1")))
        self.assertFalse(ts.scan_patch(patch("id_ed25519.pub", "ssh-ed25519 AAAA")))
        self.assertFalse(ts.scan_patch("+++ /dev/null\n+gone\n"))

    def test_plain_code_is_clean(self):
        self.assertFalse(ts.scan_patch(patch("x.py", "token = os.environ['TOKEN']", "password = get_password()")))


def sh(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)


class MirrorHook(unittest.TestCase):


    def test_hq_may_push_only_tooling_branches(self):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            proc = subprocess.run(["sh", "-s"], input=ts.prepare_script(CFG, ["r"]), env=env,
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            again = subprocess.run(["sh", "-s"], input=ts.prepare_script(CFG, ["r"]), env=env,
                                   capture_output=True, text=True)
            self.assertEqual(again.returncode, 0, again.stderr)
            mirror = Path(home, "mirrors", "r.git")
            work = Path(home, "w")
            ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
            sh(["git", "init", "-q", "-b", "main", str(work)], env=env)
            sh(["git", *ident, "-C", str(work), "commit", "-q", "--allow-empty", "-m", "c"], env=env)
            mac = sh(["git", "-C", str(work), "push", "-q", "-o", "tooling-sync", str(mirror), "main"], env=env)
            self.assertEqual(mac.returncode, 0, mac.stderr)
            hq_main = sh(["git", "-C", str(work), "push", "-q", str(mirror), "main:refs/heads/other"], env=env)
            self.assertNotEqual(hq_main.returncode, 0)
            self.assertIn("only refs/heads/tooling/*", hq_main.stderr)
            hq_tool = sh(["git", "-C", str(work), "push", "-q", str(mirror), "main:refs/heads/tooling/x"], env=env)
            self.assertEqual(hq_tool.returncode, 0, hq_tool.stderr)
            sh(["git", *ident, "-C", str(work), "commit", "-q", "--allow-empty", "-m", "d"], env=env)
            mac_tool = sh(["git", "-C", str(work), "push", "-q", "-o", "tooling-sync", str(mirror),
                           "main:refs/heads/tooling/x"], env=env)
            self.assertNotEqual(mac_tool.returncode, 0)
            self.assertIn("belongs to hub-node", mac_tool.stderr)


if __name__ == "__main__":
    unittest.main()
