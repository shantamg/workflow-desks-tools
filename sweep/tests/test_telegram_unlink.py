'test telegram unlink'
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from world import sweep  # noqa: E402
from test_verdicts import NOW, term  # noqa: E402

FAKE_HC = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps(["hc", *args]) + "\n")
data = json.load(open(os.environ["FAKE_HC_DATA"]))
if args[0] == "get":
    print(json.dumps(data["get"][args[1]]))
elif args[0] in ("kill", "rm"):
    print("{}")
elif args[0] == "exec":
    m = args[args.index("--on") + 1]
    if m not in data["connected"]:
        print(json.dumps({"error": {"kind": "machine_unknown", "message": f"unknown machine \"{m}\""}}))
        sys.exit(4)
    r = subprocess.run(args[args.index("--") + 1:], stdin=subprocess.DEVNULL)
    sys.exit(r.returncode)
else:
    sys.exit(1)
'''
FAKE_HERDR_TELEGRAM = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps(["herdr-telegram", *sys.argv[1:]]) + "\n")
if os.environ.get("FAKE_HUB") == "old" and sys.argv[1:2] == ["prune"]:
    sys.stderr.write("usage: herdr_telegram.py [-h] {link,reply,teardown,end-session,relay} ...\n"
                     "herdr_telegram.py: error: argument command: invalid choice: 'prune'\n")
    sys.exit(2)
print(json.dumps({"revoked": []}))
'''


class ApplyLinked(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        bin_ = root / "bin"
        bin_.mkdir()
        for name, body in (("hc", FAKE_HC), ("herdr-telegram", FAKE_HERDR_TELEGRAM)):
            (bin_ / name).write_text(body)
            (bin_ / name).chmod(0o755)
        self.linked = term("model-node/t7", telegram_link="Product / t7", status_ms=NOW - 24 * 3600_000)
        self.plain = term("hub-node/t2", status_ms=NOW - 24 * 3600_000)
        get = {addr: {"state": "live", "created_ms": t["created_ms"], "status_ms": t["status_ms"],
                      "status": {"state": "done"}}
               for addr, t in (("model-node/t7", self.linked), ("t2", self.plain))}
        self.data = root / "data.json"
        self.log = root / "log"
        self.record = root / "CLOSED-2026-12-03.md"
        self.saved_env = dict(os.environ)
        self.saved = (sweep.LOCAL, sweep.TELEGRAM_HUB)
        os.environ.update({"PATH": f"{bin_}:{os.environ['PATH']}", "FAKE_LOG": str(self.log),
                           "FAKE_HC_DATA": str(self.data)})
        sweep.LOCAL, sweep.TELEGRAM_HUB = "hub-node", "lab-node"
        self.get = get

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        sweep.LOCAL, sweep.TELEGRAM_HUB = self.saved
        self.tmp.cleanup()

    def apply(self, connected=("model-node", "lab-node"), hub="new"):
        self.data.write_text(json.dumps({"get": self.get, "connected": list(connected)}))
        os.environ["FAKE_HUB"] = hub
        g = {"terminals": [self.linked, self.plain]}
        verdicts = [{"id": t["id"], "kind": "close"} for t in g["terminals"]]
        rc = sweep.apply_terminals(g, verdicts, str(self.record))
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        return rc, calls, self.record.read_text()

    def test_linked_terminal_closed_then_pruned(self):
        rc, calls, record = self.apply()
        self.assertEqual(rc, 0)
        kill = calls.index(["hc", "kill", "model-node/t7", "--json"])
        prune_one = calls.index(["herdr-telegram", "prune", "--address", "model-node/t7"])
        self.assertIn(["hc", "rm", "model-node/t7", "--json"], calls)
        self.assertLess(kill, prune_one)
        self.assertEqual([c for c in calls if c[:2] == ["herdr-telegram", "prune"]],
                         [["herdr-telegram", "prune", "--address", "model-node/t7"], ["herdr-telegram", "prune"]])
        hub_exec = [c for c in calls if c[:2] == ["hc", "exec"]]
        self.assertTrue(all(c[c.index("--on") + 1] == "lab-node" for c in hub_exec))
        self.assertIn(["hc", "exec", "--on", "lab-node", "--timeout", "5", "--", "herdr-telegram", "prune",
                       "--address", "model-node/t7"], calls)
        self.assertNotIn(["herdr-telegram", "prune", "--address", "hub-node/t2"], calls)
        self.assertNotIn("link left", record)

    def test_unreachable_hub_still_closes_and_records_link_left(self):
        rc, calls, record = self.apply(connected=("model-node",))
        self.assertEqual(rc, 0)
        self.assertIn(["hc", "kill", "model-node/t7", "--json"], calls)
        self.assertIn(["hc", "rm", "model-node/t7", "--json"], calls)
        self.assertNotIn("herdr-telegram", [c[0] for c in calls])
        self.assertIn("- model-node/t7 (Product / t7): Telegram link left; next prune removes it (rc 4", record)

    def test_old_hub_without_prune_still_closes_and_records_link_left(self):
        rc, calls, record = self.apply(hub="old")
        self.assertEqual(rc, 0)
        self.assertIn(["hc", "rm", "model-node/t7", "--json"], calls)
        self.assertIn("- model-node/t7 (Product / t7): Telegram link left; next prune removes it "
                      "(lab-node's herdr-telegram has no prune)", record)


if __name__ == "__main__":
    unittest.main()
