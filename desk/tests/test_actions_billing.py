'test actions billing'
import json
import os
import sys
from unittest import mock

from test_desk import NOW, TmpCase, call, desk


class ActionsBilling(TmpCase):
    def setUp(self):
        super().setUp()
        desk.write_json(self.tmp / "hc-world" / "ls.json", {"machines": [], "terminals": []})
        self.tooling = desk.DESK_ROOT / "tooling"
        self.assertEqual(call("init", str(self.tooling), "--space", "Tooling", "--title", "tooling")[0], 0)
        self.hq = self.tmp / "hq"
        self.hq.mkdir()
        self.registry = self.hq / "desks.json"
        desk.write_json(self.registry, {"desks": [{"machine": "hub-node", "path": str(self.tooling)}]})
        self.responses = self.tmp / "gh-responses.json"
        os.environ["FAKE_GH_RESPONSES"] = str(self.responses)
        gh = self.tmp / "bin" / "gh"
        gh.write_text(f"#!{sys.executable}\n" + """
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
assert args[:3] == ["api", "--method", "GET"], args
assert args[3:-1] in ([], ["--paginate", "--slurp"]), args
responses = json.loads(Path(os.environ["FAKE_GH_RESPONSES"]).read_text())
endpoint = args[-1]
if "/actions/runs?" in endpoint:
    result = responses.get(endpoint, {"workflow_runs": []})
else:
    result = responses[endpoint]
print(json.dumps(result))
""")
        gh.chmod(0o755)
        self.api = {}

    def job(self, repo, run, check, time, *, billing=False, started=False, attempt=1):
        base = f"repos/demo-org/{repo}"
        listing = self.api.setdefault(f"{base}/actions/runs?per_page=100", {"workflow_runs": []})
        workflows = listing["workflow_runs"]
        workflows[:] = [{"id": run, "run_attempt": attempt, "updated_at": desk.iso(time)}] + [
            item for item in workflows if item["id"] != run
        ]
        self.api[f"{base}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"] = [{"jobs": [{
            "name": desk.MERGE_REPOS[repo]["tests"][0], "conclusion": "failure",
            "status": "completed", "runner_id": 123 if started else 0,
            "started_at": desk.iso(time - 2_000), "completed_at": desk.iso(time),
            "check_run_url": f"https://api.github.com/{base}/check-runs/{check}",
        }]}]
        message = ("The job was not started because recent account payments have failed or your spending limit "
                   "needs to be increased. Please check the 'Billing & plans' section in your settings"
                   if billing else "Process completed with exit code 1.")
        self.api[f"{base}/check-runs/{check}/annotations?per_page=100"] = [[{
            "annotation_level": "failure", "message": message,
        }]]

    def watch(self, now, *, quiet=False):
        desk.write_json(self.responses, self.api)
        with mock.patch.object(desk, "alert_owner", return_value=desk.AlertResult(True)) as page, \
                mock.patch.object(desk, "in_quiet_hours", return_value=quiet), \
                mock.patch.object(desk, "report_personal_tooling_sessions", return_value=None):
            desk.watch(self.registry, self.hq, "hub-node", now=now)
        return desk.read_asks(self.tooling), page.call_args_list

    def test_refusals_across_repos_page_once_and_a_retry_resolves(self):
        self.job("demo-workspace-tools", 1, 11, NOW, billing=True)
        asks, pages = self.watch(NOW, quiet=True)
        ask, = asks
        self.assertEqual((ask["state"], ask["priority"], ask["kind"], ask["pause"]), ("open", 1, "hands", "money"))
        self.assertEqual(ask["urgent"]["reason"], "money")
        self.assertIn("/actions/runs/1/job/11", ask["question"])
        self.assertTrue(any(entry.args[1] == "down" for entry in pages))

        self.job("demo-quota", 2, 12, NOW + 5_000, billing=True)
        self.job("demo-interface", 3, 13, NOW + 6_000, billing=True)
        self.job("demo-workspace-tools", 4, 14, NOW + 7_000, billing=True)
        self.job("demo-meter", 5, 15, NOW + 8_000, started=True)
        self.assertEqual(self.watch(NOW + 8_000)[0], asks)

        self.job("demo-workspace-tools", 1, 16, NOW + 12_000, attempt=2, started=True)
        resolved, pages = self.watch(NOW + 12_000)
        self.assertEqual([(a["key"], a["state"]) for a in resolved], [(ask["key"], "withdrawn")])
        self.assertIn("ran a job again", resolved[0]["reason"])
        self.assertTrue(any(entry.args[1] == "up" for entry in pages))
        self.assertEqual(desk.status_ask_keys((self.tooling / "STATUS.md").read_text()), [])
        self.assertEqual(self.watch(NOW + 13_000)[0], resolved)

        self.job("demo-relay", 6, 17, NOW + 16_000, billing=True)
        asks, _ = self.watch(NOW + 16_000)
        self.assertCountEqual([a["state"] for a in asks], ["withdrawn", "open"])

    def test_ordinary_failure_never_pages(self):
        self.job("demo-workspace-tools", 1, 11, NOW, started=True)
        self.job("demo-quota", 2, 12, NOW)
        self.assertEqual(self.watch(NOW), ([], []))

    def test_recovery_checks_a_refused_run_outside_the_recent_page(self):
        self.job("demo-workspace-tools", 1, 11, NOW, billing=True)
        self.watch(NOW)

        self.job("demo-workspace-tools", 1, 12, NOW + 3_600_000, attempt=2, started=True)
        base = "repos/demo-org/demo-workspace-tools/actions/runs"
        workflows = self.api[f"{base}?per_page=100"]["workflow_runs"]
        self.api[f"{base}/1"] = workflows.pop()
        asks, pages = self.watch(NOW + 3_600_000)
        self.assertEqual([ask["state"] for ask in asks], ["withdrawn"])
        self.assertTrue(any(entry.args[1] == "up" for entry in pages))
