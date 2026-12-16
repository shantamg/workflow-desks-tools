'test local machine'
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from world import sweep  # noqa: E402
from test_verdicts import ctx, term  # noqa: E402

FAKE_HC = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HC_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
data = json.load(open(os.environ["FAKE_HC_DATA"]))
if args[0] == "ls":
    print(json.dumps(data["ls"]))
elif args[0] == "get":
    print(json.dumps(data["get"][args[1]]))
elif args[0] == "exec":
    m = args[args.index("--on") + 1]
    if m not in [p["name"] for p in data["ls"].get("machines", []) if p["state"] == "connected"]:
        print(json.dumps({"error": {"kind": "machine_unknown", "message": f"unknown machine \"{m}\""}}))
        sys.exit(4)
    cmd = args[args.index("--") + 1:]
    r = subprocess.run(cmd, stdin=None if "-i" in args else subprocess.DEVNULL)
    sys.exit(r.returncode)
else:
    sys.exit(1)
'''
FAKE_GH = '''#!/bin/sh
[ "$1 $2" = "pr list" ] && { echo "[]"; exit 0; }
exit 1
'''


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class LocalMachineName(unittest.TestCase):
    def test_desk_machine_env_wins(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "desk").mkdir()
            (Path(d) / "desk/machine").write_text("hub-node\n")
            self.assertEqual(sweep.local_machine_name({"DESK_MACHINE": "x"}, d), "x")

    def test_config_file_as_desk_setup_writes_it(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "desk").mkdir()
            (Path(d) / "desk/machine").write_text("hub-node\n")
            self.assertEqual(sweep.local_machine_name({}, d), "hub-node")
            self.assertEqual(sweep.local_machine_name({"XDG_CONFIG_HOME": d}), "hub-node")

    def test_hostname_last(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sweep.local_machine_name({}, d), sweep.socket.gethostname().split(".")[0])


class Fleet(unittest.TestCase):
    HQ_PEERS = [{"name": "model-node", "state": "connected"}, {"name": "lab-node", "state": "connected"}]

    def test_hq_bot_reaches_its_peers_and_not_the_mac(self):
        reach, gone = sweep.split_fleet("hub-node", self.HQ_PEERS)
        self.assertEqual(reach, ["lab-node", "model-node", "hub-node"])
        self.assertEqual(gone, ["mac", "archive-node"])

    def test_disconnected_peer_is_unreachable(self):
        reach, gone = sweep.split_fleet("hub-node", [{"name": "model-node", "state": "disconnected"}])
        self.assertEqual((reach, gone), (["hub-node"], ["mac", "lab-node", "archive-node", "model-node"]))

    def test_mac_as_today(self):
        peers = [{"name": m, "state": "connected"} for m in ("lab-node", "archive-node", "model-node", "hub-node")]
        self.assertEqual(sweep.split_fleet("mac", peers), (sweep.MACHINES, []))
        self.assertEqual(sweep.split_fleet("mac", None), (sweep.MACHINES, []))


class Addresses(unittest.TestCase):
    def setUp(self):
        self.saved = sweep.LOCAL

    def tearDown(self):
        sweep.LOCAL = self.saved

    def test_bare_ids_are_local(self):
        sweep.LOCAL = "hub-node"
        self.assertEqual(sweep.qualify("t2"), "hub-node/t2")
        self.assertEqual(sweep.qualify("model-node/t2"), "model-node/t2")
        self.assertEqual(sweep.hc_address("hub-node/t2"), "t2")
        self.assertEqual(sweep.hc_address("mac/t2"), "mac/t2")
        self.assertTrue(sweep.resume_command(term("mac/t1", session="s", kind="claude")).startswith("(on mac)"))
        self.assertFalse(sweep.resume_command(term("hub-node/t1", session="s", kind="claude")).startswith("(on"))

    def test_mac_default_unchanged(self):
        self.assertEqual(sweep.LOCAL, "mac")
        self.assertEqual(sweep.qualify("t5j"), "mac/t5j")
        self.assertEqual(sweep.hc_address("mac/t5j"), "t5j")

    def test_unreachable_machine_terminal_is_kept_by_t7(self):
        sweep.LOCAL = "hub-node"
        c = dict(ctx(), unreachable={"mac"})
        [v] = sweep.judge_terminals([term("mac/t1")], c)
        self.assertEqual(v["kind"], "keep")
        self.assertEqual([r["id"] for r in v["reasons"]], ["T7"])
        self.assertIn("unreachable from hub-node", v["reasons"][0]["why"])
        [v] = sweep.judge_terminals([term("hub-node/t1")], c)
        self.assertEqual(v["kind"], "close")


class OnMachine(unittest.TestCase):


    def setUp(self):
        self.saved = (sweep.LOCAL, sweep.run)
        self.calls = []
        sweep.run = lambda cmd, **kw: self.calls.append(cmd) or (0, "", "")

    def tearDown(self):
        sweep.LOCAL, sweep.run = self.saved

    def test_on_hq_bot(self):
        sweep.LOCAL = "hub-node"
        sweep.on_machine("hub-node", ["true"])
        sweep.on_machine("mac", ["true"])
        self.assertEqual(self.calls[0], ["true"])
        self.assertEqual(self.calls[1][:4], ["hc", "exec", "--on", "mac"])

    def test_on_mac(self):
        sweep.LOCAL = "mac"
        sweep.on_machine("mac", ["true"])
        sweep.on_machine("hub-node", ["true"])
        self.assertEqual(self.calls[0], ["true"])
        self.assertEqual(self.calls[1][:4], ["hc", "exec", "--on", "hub-node"])


class EndToEndOnHqBot(unittest.TestCase):


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home, bin_ = root / "home", root / "bin"
        bin_.mkdir()
        self.home.mkdir()
        (bin_ / "hc").write_text(FAKE_HC)
        (bin_ / "gh").write_text(FAKE_GH)
        for f in ("hc", "gh"):
            (bin_ / f).chmod(0o755)
        (self.home / ".config/desk").mkdir(parents=True)
        (self.home / ".config/desk/machine").write_text("hub-node\n")
        repo = self.home / "src/repo"
        repo.mkdir(parents=True)
        git("init", "-q", "-b", "main", cwd=repo)
        git("-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x", cwd=repo)
        git("worktree", "add", "-q", "-b", "feat", str(self.home / "src/wt"), cwd=repo)
        now = 1_800_000_000_000
        get = {"t2": {"name": "lead", "cwd": str(self.home), "status": {"app": "claude-code", "state": "done"},
                      "status_ms": now, "created_ms": now, "labels": {}},
               "model-node/t7": {"name": "w", "cwd": "/nowhere", "status": {"app": "claude-code", "state": "idle"},
                              "status_ms": now, "created_ms": now, "labels": {}}}
        data = {"ls": {"machines": [{"name": "model-node", "state": "connected"},
                                    {"name": "lab-node", "state": "connected"}],
                       "terminals": [{"address": a, "state": "live"} for a in get]},
                "get": get}
        (root / "data.json").write_text(json.dumps(data))
        self.log = root / "hc.log"
        self.env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(self.home), "FAKE_HC_LOG": str(self.log),
                    "FAKE_HC_DATA": str(root / "data.json"), "LANG": "C.UTF-8"}
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def sweep(self, what, *extra):
        out = self.root / f"{what}.md"
        r = subprocess.run([sys.executable, str(HERE / "tests/world.py"), what, "--out", str(out), *extra],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return out.read_text(), calls

    def exec_targets(self, calls):
        return {c[c.index("--on") + 1] for c in calls if c[0] == "exec"}

    def test_terminals(self):
        report, calls = self.sweep("terminals")
        self.assertIn("Run on hub-node. Unreachable from hub-node: archive-node", report)
        self.assertIn("mac: judged on the Mac (its own report)", report)
        self.assertIn("hub-node t2)", report)
        self.assertNotIn("mac t2", report)
        self.assertIn("model-node t7)", report)
        self.assertEqual(self.exec_targets(calls), {"model-node", "lab-node"})

    def test_worktrees(self):
        report, calls = self.sweep("worktrees")
        self.assertIn(f"hub-node `{self.home}/src/wt` [feat]", report)
        self.assertNotIn("| mac |", report)
        self.assertEqual(self.exec_targets(calls), {"model-node", "lab-node"})

    def test_override_flag(self):
        report, _ = self.sweep("terminals", "--local-machine", "lab-node")
        self.assertIn("Run on lab-node. Unreachable from lab-node: archive-node", report)
        self.assertIn("lab-node t2)", report)


