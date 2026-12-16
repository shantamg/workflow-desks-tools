# Review source
import datetime as dt
import json
import sys
from pathlib import Path
from unittest.mock import patch

import test_roles_decisions as fixtures
from test_desk import call, desk


class AccountRouting(fixtures.SpawnBase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "tooling"
        self.assertEqual(call("init", str(self.d), "--space", "Tooling", "--title", "tooling")[0], 0)
        self.home = Path.home()
        self.probes = self.tmp / "probes.json"
        self.signed()
        gate = self.tmp / "bin/gate"
        gate.write_text(f"#!{sys.executable}\nimport json, sys\n"
                        f"p = json.load(open({str(self.probes)!r}))\n"
                        "assert sys.argv[1] == 'account-status'\n"
                        "a = p[sys.argv[2]]\n"
                        "a['signed_in'] = a.get(sys.argv[3], a['signed_in'])\n"
                        "print(json.dumps(a))\n")
        gate.chmod(0o755)
        resume = self.tmp / "bin/herdr-resume"
        resume.write_text("#!/bin/sh\nexit 19\n")
        resume.chmod(0o755)

    def signed(self, *names):
        self.probes.write_text(json.dumps({
            a: {"home": str(self.home / a), "signed_in": a in names}
            for a in ("team", "sample", "personal")
        }))

    def policy(self, cutover):
        desk.write_json(desk.CONFIG_DIR / "accounts.json", {
            "desks": {"tooling": {"accounts": ["team", "sample"], "mode": "balance", "cutover": cutover}}
        })

    def worker(self, name, *args):
        return self.spawn("--role", "worker", "--name", name, *args, "work")

    def test_model_and_effort_keep_account_selection_and_label_the_request(self):
        self.policy(True)
        self.signed("sample")
        for agent, model in (("codex", "gpt-6.2-astra"), ("claude", "fable")):
            code, _, err = self.worker(agent, "--agent", agent, "--model", model, "--effort", "high")
            self.assertEqual((code, err), (0, ""))
            argv = self.spawns()[-1]
            for flag, value in (("--account", "sample"), ("--model", model), ("--effort", "high")):
                self.assertEqual(argv[argv.index(flag) + 1], value)
        for tid, model in (("t40", "gpt-6.2-astra"), ("t41", "fable")):
            self.assertEqual(self.labels(tid)["agent.model"], model)
            self.assertEqual(self.labels(tid)["agent.effort"], "high")
        self.assertIn("not allowed", self.worker("personal", "--account", "personal",
                                                 "--model", "fable")[2])
        self.assertEqual(len(self.spawns()), 2)

    def test_invalid_options_never_launch(self):
        for options in (("--agent", "claude", "--effort", "ultra"), ("--model", "two words"),
                        ("--model", "codex:gpt-6.2-astra")):
            self.assertEqual(self.worker("invalid", *options)[0], 2)
        code, _, err = self.spawn("--role", "lead", "--resume", "t40", "--model", "sonnet")
        self.assertEqual(code, 2)
        self.assertIn("--resume", err)
        self.assertEqual(self.spawns(), [])

    def test_cutover_refuses_an_unsigned_or_personal_launch(self):
        self.policy(False)
        self.assertEqual(self.worker("before")[0], 0)
        self.assertNotIn("--account", self.spawns()[0])
        self.policy(True)
        self.assertIn("no allowed claude account", self.worker("after")[2])
        refused = self.worker("attempt", "--account", "personal\x1b[2Jinjected")[2]
        self.assertIn("not allowed", refused)
        self.assertNotIn("personal", refused)
        self.assertNotIn("injected", refused)
        self.assertEqual(len(self.spawns()), 1)

    def test_fallback_counts_rotate_successful_launches(self):
        self.policy(True)
        self.signed("team", "sample")
        for name in ("first", "second", "third"):
            code, _, err = self.worker(name)
            self.assertEqual((code, err), (0, ""))
        self.assertEqual([argv[argv.index("--account") + 1] for argv in self.spawns()],
                         ["team", "sample", "team"])

    def test_one_login_and_an_explicit_override(self):
        self.policy(True)
        self.signed("sample")
        self.assertIn("no allowed claude account", self.worker("forced", "--account", "team")[2])
        self.assertEqual(self.worker("available")[0], 0)
        argv, = self.spawns()
        self.assertEqual(argv[argv.index("--account") + 1], "sample")

    def test_weekly_tokens_and_active_limits_override_local_counts(self):
        self.policy(True)
        self.signed("team", "sample")
        instant = int(dt.datetime(2026, 12, 3, 12, tzinfo=dt.timezone.utc).timestamp() * 1000)
        at = instant // 1000
        root = self.home / "desks/tooling/data/usage"
        root.mkdir(parents=True)
        rows = [dict(day="2026-12-02", folder="desks/tooling", provider="claude", model="invented",
                     account=name, input=tokens) for name, tokens in (("TEAM", 9), ("Sample", 2))]
        (root / "spend-hub-node-2026-12.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        limit = root / "limits-hub-node-2026-12.jsonl"
        with patch.object(desk, "now_ms", return_value=instant):
            self.assertEqual(self.worker("less-spend")[0], 0)
            limit.write_text(json.dumps(dict(account="Sample", provider="claude", window="5h",
                                            observed_at=at - 10, resets_at=at + 10, used_percent=100)) + "\n")
            self.assertEqual(self.worker("limit-fallback")[0], 0)
        self.assertEqual([argv[argv.index("--account") + 1] for argv in self.spawns()], ["sample", "team"])

    def test_counts_roll_over_on_the_dashboards_monday(self):
        sunday = int(dt.datetime(2026, 12, 7, 6, tzinfo=dt.timezone.utc).timestamp() * 1000)
        monday = sunday + 3 * 3600 * 1000
        desk.account_started(self.d, "claude", "team", sunday)
        names = ("team", "sample")
        self.assertEqual(desk.account_usage(self.d, "claude", names, sunday)[0], {"team": 1, "sample": 0})
        self.assertEqual(desk.account_usage(self.d, "claude", names, monday)[0], {"team": 0, "sample": 0})

    def test_resume_checks_the_transcript_home_not_the_account_label(self):
        self.policy(True)
        self.signed("team")
        old = {"agent.kind": "claude", "desk.account": "team"}
        with self.assertRaisesRegex(desk.DeskError, "cannot resume"):
            desk.check_resume_account(self.d, old, None)
        old["agent.config_dir"] = str(self.home / "team")
        desk.check_resume_account(self.d, old, None)
        with self.assertRaisesRegex(desk.DeskError, "cannot resume"):
            desk.check_resume_account(self.d, old, "sample")

    def test_status_does_not_print_homes_or_raw_cli_output(self):
        self.policy(False)
        self.signed("team")
        code, out, err = call("accounts", "status")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.splitlines(), ["sample claude: signed out", "sample codex: signed out",
                                            "team claude: signed in", "team codex: signed in"])

    def quota(self, rows):
        path = self.home / ".local/state/limits/quota.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        now = desk.now_ms() // 1000
        path.write_text(json.dumps({"readings": [
            {"account": account, "provider": provider, "observed_at": now - age,
             "five_hour": {"used_percent": five, "resets_at": now + 1000},
             "weekly": {"used_percent": weekly, "resets_at": now + 2000}}
            for account, provider, age, five, weekly in rows
        ]}))
        return path

    def test_quota_switch_records_reason_and_honors_explicit_agent(self):
        self.policy(True)
        self.signed("team")
        self.quota([("team", "claude", 10, 84, 50)])
        code, out, err = self.worker("hot")
        self.assertEqual((code, err), (0, ""))
        reason = "codex: claude team 84% five-hour"
        self.assertIn(reason, out)
        self.assertEqual(self.labels("t40")["agent.selection_reason"], reason)
        record = json.loads((desk.STATE_DIR / "account-starts.jsonl").read_text().splitlines()[0])
        self.assertEqual((record["account"], record["provider"], record["reason"]), ("team", "codex", reason))
        self.assertEqual(self.worker("explicit", "--agent", "claude")[0], 0)
        self.assertEqual([argv[argv.index("--agent") + 1] for argv in self.spawns()], ["codex", "claude"])

    def test_quota_switch_keeps_native_launch_options_on_the_requested_engine(self):
        self.policy(True)
        self.signed("team")
        self.quota([("team", "claude", 10, 84, 50)])
        for name, option, value in (("native-model", "--model", "fable"),
                                    ("native-effort", "--effort", "high")):
            code, _, err = self.worker(name, option, value)
            self.assertEqual((code, err), (0, ""))
            argv = self.spawns()[-1]
            self.assertEqual(argv[argv.index("--agent") + 1], "claude")
            self.assertEqual(argv[argv.index(option) + 1], value)

    def test_hot_claude_still_launches_when_codex_is_signed_out(self):
        self.policy(True)
        self.signed("team")
        probes = json.loads(self.probes.read_text())
        probes["team"]["codex"] = False
        self.probes.write_text(json.dumps(probes))
        self.quota([("team", "claude", 1, 76, 10)])
        code, out, err = self.worker("no-codex")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("codex: claude", out)
        argv, = self.spawns()
        self.assertEqual(argv[argv.index("--agent") + 1], "claude")
        self.assertEqual(argv[argv.index("--account") + 1], "team")

    def test_missing_unreadable_stale_and_threshold_keep_claude(self):
        self.policy(True)
        self.signed("team")
        self.assertEqual(self.worker("missing")[0], 0)
        path = self.quota([("team", "claude", 1801, 84, 92)])
        self.assertEqual(self.worker("stale")[0], 0)
        path.write_text("{bad")
        self.assertEqual(self.worker("unreadable")[0], 0)
        self.quota([("team", "claude", 1, 75, 65)])
        self.assertEqual(self.worker("threshold")[0], 0)
        self.assertEqual([argv[argv.index("--agent") + 1] for argv in self.spawns()], ["claude"] * 4)

    def test_claude_lead_does_not_switch_and_worker_uses_weekly(self):
        self.policy(True)
        self.signed("team")
        self.quota([("team", "claude", 1, 22, 79)])
        self.assertEqual(self.spawn("--role", "lead", "--name", "pinned", "work")[0], 0)
        self.assertIn("codex: claude team 79% weekly", self.worker("eligible")[1])
        self.assertEqual([argv[argv.index("--agent") + 1] for argv in self.spawns()], ["claude", "codex"])

    def test_hq_overflows_only_on_complete_fresh_provider_readings(self):
        self.d = self.tmp / "desks" / "hq"
        self.assertEqual(call("init", str(self.d), "--space", "HQ", "--title", "HQ")[0], 0)
        desk.write_json(desk.CONFIG_DIR / "accounts.json", {"desks": {
            "hq": {"accounts": ["personal", "team", "sample"], "mode": "overflow", "threshold": 80}
        }})
        self.signed("personal", "team", "sample")
        self.assertEqual(self.worker("missing", "--agent", "codex")[0], 0)
        rows = [("personal", "codex", 1, 12, 81), ("team", "codex", 1, 25, 94),
                ("sample", "codex", 1, 93, 55)]
        self.quota(rows)
        self.assertEqual(self.worker("both-hotter", "--agent", "codex")[0], 0)
        rows = [("personal", "codex", 1, 12, 85), rows[1], ("sample", "codex", 1, 40, 35)]
        self.quota(rows)
        self.assertEqual(self.worker("overflow", "--agent", "codex")[0], 0)
        self.assertEqual(self.worker("other-provider", "--agent", "claude")[0], 0)
        self.quota(rows[:2] + [("sample", "codex", 1801, 60, 55)])
        self.assertEqual(self.worker("stale-alt", "--agent", "codex")[0], 0)
        self.assertEqual([argv[argv.index("--account") + 1] for argv in self.spawns()],
                         ["personal", "personal", "sample", "personal", "personal"])
