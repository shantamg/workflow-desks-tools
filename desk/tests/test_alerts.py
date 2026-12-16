# Review source
'test alerts'
import json
import os
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from test_desk import HERE, IsolatedCase, TmpCase, call, desk




def entry(**over):
    e = {"id": "site-up", "app": "Site", "desk": "demo/site", "machine": "model-node", "kind": "uptime",
         "watches": "HTTPS / returns 200", "detector": "user timer site-check.timer -> check-site.sh",
         "urgent": "down / up", "digest": "none", "route": "alert-owner:site-down", "quiet_hours": "break",
         "state": "live", "heartbeat": None, "last_checked": None}
    e.update(over)
    return e


def doc(*entries):
    return json.dumps({"sources": list(entries)})


class Schema(IsolatedCase):
    def test_an_empty_list_and_a_full_entry_are_valid(self):
        self.assertEqual(desk.parse_alerts('{"sources": []}'), ([], []))
        entries, problems = desk.parse_alerts(doc(entry(interval_minutes=1, note="x")))
        self.assertEqual((len(entries), problems), (1, []))

    def test_each_rule_names_its_field(self):
        cases = {
            "not readable JSON": "{",
            '"sources" list': '{"src": []}',
            "unknown top-level field 'extra'": json.dumps({"sources": [], "extra": 1}),
            "missing route, heartbeat": doc({k: v for k, v in entry().items() if k not in ("route", "heartbeat")}),
            "unknown field colour": doc(entry(colour="red")),
            "is not a slug": doc(entry(id="Site Up")),
            "app must be non-empty": doc(entry(app=" ")),
            "kind 'pager'": doc(entry(kind="pager")),
            "quiet_hours 'never'": doc(entry(quiet_hours="never")),
            "state 'on'": doc(entry(state="on")),
            "route 'email'": doc(entry(route="email")),
            "route 'alert-owner:Bad Key'": doc(entry(route="alert-owner:Bad Key")),
            "never by hand": doc(entry(last_checked="2026-12-04T00:00:00Z")),
            "interval_minutes must be a positive": doc(entry(interval_minutes=0)),
            "machine 'demo bot'": doc(entry(machine="demo bot")),
            "appears more than once": doc(entry(), entry()),
            "only for a hosted detector": doc(entry(heartbeat="external:uptimerobot")),
            "is not external:<service>": doc(entry(kind="sentry", heartbeat="external:")),
        }
        for want, text in cases.items():
            problems = desk.parse_alerts(text)[1]
            self.assertTrue(any(want in p for p in problems), (want, problems))

    def test_an_external_heartbeat_is_for_hosted_kinds_only(self):
        for kind, service in (("cloudwatch", "cloudwatch"), ("sentry", "sentry"), ("ci", "github-actions")):
            self.assertEqual(desk.parse_alerts(doc(entry(kind=kind, heartbeat=f"external:{service}")))[1], [], kind)
        for kind in ("uptime", "cron-check", "host", "ask", "other"):
            problems = desk.parse_alerts(doc(entry(kind=kind, heartbeat="external:cloudwatch")))[1]
            self.assertTrue(any("only for a hosted detector" in p for p in problems), (kind, problems))

    def test_the_four_route_forms_and_key_families(self):
        for route in ("alert-owner:site-down-reservations", "alert-owner:ask-*", "desk-ask", "digest",
                      "team:slack #bot-ops"):
            self.assertEqual(desk.parse_alerts(doc(entry(route=route)))[1], [], route)
        self.assertEqual(desk.alert_route_key("alert-owner:ask-*"), "ask-*")
        self.assertIsNone(desk.alert_route_key("digest"))
        self.assertTrue(desk.key_registered("ask-od-11", ["ask-*"]))
        self.assertTrue(desk.key_registered("site-down", [None, "site-down"]))
        self.assertFalse(desk.key_registered("site-down-x", ["site-down"]))

        self.assertFalse(desk.key_registered("bot-report-4ca26b5b2913c5a3", []))

    def test_retired_routes_are_optional_and_a_malformed_one_is_reported(self):
        ok = [{"route": "alert-owner:site-down-old", "until": "2026-12-05T16:00:00Z"}]
        self.assertEqual(desk.parse_alerts(doc(entry(route="desk-ask", retired_routes=ok)))[1], [])
        self.assertEqual(desk.parse_alerts(doc(entry()))[1], [])
        cases = {
            "retired_routes must be a list": "alert-owner:x",
            "must be an object with exactly route and until": [{"route": "alert-owner:x"}],
            "route 'desk-ask' is not alert-owner:<key>": [{"route": "desk-ask", "until": "2026-12-05T16:00:00Z"}],
            "until '2026-12-05' is not a UTC time": [{"route": "alert-owner:x", "until": "2026-12-05"}],
            "is retired more than once": ok + ok,
            "is both live and retired": [{"route": "alert-owner:site-down", "until": "2026-12-05T16:00:00Z"}],
            "(a family is not retired)": [{"route": "alert-owner:site-down-*", "until": "2026-12-05T16:00:00Z"}],
            "is in the future": [{"route": "alert-owner:x", "until": "2099-01-01T00:00:00Z"}],
            "until '2026-12-05T16:00:00+00:00' is not": [{"route": "alert-owner:x", "until": "2026-12-05T16:00:00+00:00"}],
            "until '2026-12-05T8:0:0Z' is not": [{"route": "alert-owner:x", "until": "2026-12-05T8:0:0Z"}],
        }
        for want, value in cases.items():
            problems = desk.parse_alerts(doc(entry(retired_routes=value)))[1]
            self.assertTrue(any(want in p for p in problems), (want, problems))

    def test_an_until_up_to_five_minutes_ahead_is_clock_skew_and_later_is_refused(self):
        soon = [{"route": "alert-owner:x", "until": desk.iso(desk.now_ms() + 4 * 60_000)}]
        late = [{"route": "alert-owner:x", "until": desk.iso(desk.now_ms() + 6 * 60_000)}]
        self.assertEqual(desk.parse_alerts(doc(entry(route="desk-ask", retired_routes=soon)))[1], [])
        self.assertTrue(any("in the future" in p for p in desk.parse_alerts(doc(entry(route="desk-ask",
                                                                                      retired_routes=late)))[1]))

class AlertCommands(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "demo" / "site"
        call("init", str(self.d), "--space", "DEMO", "--title", "site")

    def add(self, *extra):
        return call("alert", "add", "--desk", str(self.d), "--id", "site-up", "--app", "Site", "--kind", "uptime",
                    "--watches", "HTTPS / returns 200", "--detector", "check-site.sh",
                    "--route", "alert-owner:site-down", *extra)

    def test_init_makes_an_empty_file_new_desks_have_one_and_init_keeps_it(self):
        self.assertEqual(json.loads((self.d / "ALERTS.json").read_text()), {"sources": []})
        (self.d / "ALERTS.json").unlink()
        code, out, _ = call("alert", "init", "--desk", str(self.d))
        self.assertEqual((code, out.split()[0]), (0, "created"))
        code, out, _ = call("alert", "init", "--desk", str(self.d))
        self.assertEqual(out.split()[0], "kept")

    def test_add_fills_defaults_list_and_remove(self):
        code, out, err = self.add("--heartbeat", "none")
        self.assertEqual(code, 0, err)
        e = json.loads((self.d / "ALERTS.json").read_text())["sources"][0]
        self.assertEqual((e["desk"], e["machine"], e["urgent"], e["digest"], e["quiet_hours"], e["state"],
                          e["heartbeat"], e["last_checked"]),
                         ("demo/site", "hub-node", "none", "none", "n/a", "live", None, None))
        code, _, err = self.add()
        self.assertEqual(code, 2)
        self.assertIn("--replace", err)
        code, out, _ = self.add("--replace", "--state", "planned", "--interval-minutes", "5")
        self.assertIn("replaced site-up", out)
        e = json.loads((self.d / "ALERTS.json").read_text())["sources"][0]
        self.assertEqual((e["state"], e["interval_minutes"]), ("planned", 5.0))
        code, out, _ = call("alert", "list", "--desk", str(self.d))
        self.assertIn("site-up: Site (uptime, hub-node) -> alert-owner:site-down, planned", out)
        self.assertEqual(json.loads(call("alert", "list", "--desk", str(self.d), "--json")[1])["sources"][0]["id"],
                         "site-up")
        self.assertEqual(call("alert", "remove", "--desk", str(self.d), "site-up")[0], 0)
        self.assertEqual(call("alert", "remove", "--desk", str(self.d), "site-up")[0], 2)
        self.assertEqual(json.loads((self.d / "ALERTS.json").read_text()), {"sources": []})

    def test_retire_route_records_the_end_moves_it_and_add_replace_keeps_it(self):
        self.assertEqual(self.add()[0], 0)
        retire = lambda *a: call("alert", "retire-route", "--desk", str(self.d), *a)
        code, _, err = retire("site-up", "alert-owner:site-down")
        self.assertEqual(code, 2)
        self.assertIn("live route", err)
        self.assertEqual(self.add("--route", "desk-ask", "--replace")[0], 0)
        self.assertIn("only an alert-owner route", retire("site-up", "digest")[2])
        for bad in ("today", "", " now", "NOW", "2026-12-05T16:00:00+00:00", "2026-13-05T16:00:00Z"):
            self.assertIn("is not now or a UTC time", retire("site-up", "alert-owner:site-down", "--until", bad)[2])
        code, _, err = retire("site-up", "alert-owner:site-down", "--until", desk.iso(desk.now_ms() + 3600_000))
        self.assertEqual(code, 2)
        self.assertIn("is in the future", err)
        code, _, err = retire("site-up", "alert-owner:site-*")
        self.assertEqual(code, 2)
        self.assertIn("a key family", err)
        self.assertNotIn("retired_routes", (self.d / "ALERTS.json").read_text())
        self.assertIn("no source 'nope'", retire("nope", "alert-owner:site-down")[2])
        code, out, err = retire("site-up", "alert-owner:site-down")
        self.assertEqual(code, 0, err)
        self.assertIn("retired alert-owner:site-down from site-up", out)
        e = json.loads((self.d / "ALERTS.json").read_text())["sources"][0]
        self.assertIsNotNone(desk.iso_ms(e["retired_routes"][0]["until"]))
        retire("site-up", "alert-owner:site-down", "--until", "2026-12-05T16:00:00Z")
        self.assertEqual(self.add("--route", "desk-ask", "--replace", "--state", "planned")[0], 0)
        e = json.loads((self.d / "ALERTS.json").read_text())["sources"][0]
        self.assertEqual((e["state"], e["retired_routes"]),
                         ("planned", [{"route": "alert-owner:site-down", "until": "2026-12-05T16:00:00Z"}]))
        self.assertIn("retired alert-owner:site-down until 2026-12-05T16:00:00Z",
                      call("alert", "list", "--desk", str(self.d))[1])
        before = (self.d / "ALERTS.json").read_text()
        code, _, err = self.add("--replace")
        self.assertEqual(code, 2)
        self.assertIn("both live and retired", err)
        self.assertEqual((self.d / "ALERTS.json").read_text(), before)

    def test_retire_route_stores_until_as_iso_writes_it(self):
        self.assertEqual(self.add("--route", "desk-ask")[0], 0)
        code, _, err = call("alert", "retire-route", "--desk", str(self.d), "site-up", "alert-owner:site-down",
                            "--until", "2026-12-05T8:0:0Z")
        self.assertEqual(code, 0, err)
        e = json.loads((self.d / "ALERTS.json").read_text())["sources"][0]
        self.assertEqual(e["retired_routes"], [{"route": "alert-owner:site-down", "until": "2026-12-05T08:00:00Z"}])
        self.assertEqual(desk.parse_alerts((self.d / "ALERTS.json").read_text())[1], [])

    def test_remove_warns_that_the_retired_routes_go_with_the_entry(self):
        self.assertEqual(self.add("--route", "desk-ask")[0], 0)
        code, _, err = call("alert", "remove", "--desk", str(self.d), "site-up")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.add("--route", "desk-ask")[0], 0)
        call("alert", "retire-route", "--desk", str(self.d), "site-up", "alert-owner:site-down",
             "--until", "2026-12-05T08:00:00Z")
        code, out, err = call("alert", "remove", "--desk", str(self.d), "site-up")
        self.assertEqual(code, 0, err)
        self.assertIn("removed site-up", out)
        self.assertIn("warning: site-up's retired routes went with it (alert-owner:site-down)", err)

    def test_a_bad_value_or_a_broken_file_writes_nothing(self):
        before = (self.d / "ALERTS.json").read_text()
        code, _, err = self.add("--route", "pager")
        self.assertEqual(code, 2)
        self.assertIn("route 'pager'", err)
        self.assertEqual((self.d / "ALERTS.json").read_text(), before)
        (self.d / "ALERTS.json").write_text('{"sources": [{"id": "x"}]}')
        code, _, err = self.add()
        self.assertEqual(code, 2)
        self.assertIn("fails its schema", err)
        self.assertEqual(call("alert", "init", "--desk", str(self.d))[0], 0)

    def test_add_finds_the_desk_from_the_current_directory(self):
        self.cd(self.d)
        code, out, err = call("alert", "add", "--id", "ci", "--app", "CI", "--kind", "ci", "--watches", "tests",
                              "--detector", ".github/workflows/ci.yml", "--route", "team:GitHub mail")
        self.assertEqual(code, 0, err)
        self.assertIn(str(self.d / "ALERTS.json"), out)


class CheckRollout(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "old"
        call("init", str(self.d), "--space", "Old", "--title", "desk")
        (self.d / "ALERTS.json").unlink()

    def test_missing_file_is_a_warning_before_the_date_and_a_problem_after(self):
        os.environ["DESK_ALERTS_REQUIRED_FROM"] = "2999-01-01"
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0, out)
        self.assertIn("warning: missing ALERTS.json", out)
        self.assertIn("required from 2999-01-01", out)
        self.assertTrue(out.rstrip().endswith(": ok"))
        os.environ["DESK_ALERTS_REQUIRED_FROM"] = "2000-01-01"
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn(f"{self.d}: missing ALERTS.json", out)
        self.assertNotIn("warning: missing", out)

    def test_migrate_reports_it_and_never_writes_it(self):
        _, out, _ = call("migrate", str(self.d))
        self.assertIn("missing ALERTS.json: run `desk alert init`", out)
        self.assertFalse((self.d / "ALERTS.json").exists())

    def test_an_invalid_file_fails_check(self):
        (self.d / "ALERTS.json").write_text(doc(entry(), entry()))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("id 'site-up' appears more than once", out)

    def test_a_live_source_here_whose_heartbeat_stopped_fails(self):
        beat = self.tmp / "beat"
        beat.write_text("")
        old = time.time() - 3600
        os.utime(beat, (old, old))
        (self.d / "ALERTS.json").write_text(doc(entry(machine="hub-node", heartbeat=str(beat), interval_minutes=5)))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("the detector has stopped", out)
        os.utime(beat)
        self.assertEqual(call("check", str(self.d))[0], 0)

        (self.d / "ALERTS.json").write_text(doc(entry(machine="model-node", heartbeat=str(self.tmp / "nope"),
                                                      interval_minutes=5)))
        self.assertEqual(call("check", str(self.d))[0], 0)

        (self.tmp / "key.json").write_text("{}")
        self.assertEqual(desk.heartbeat_ms(str(self.tmp / "key")) is not None, True)

    def test_a_timer_heartbeat_reads_either_form_systemctl_prints(self):
        at = 1796414625
        for out in (f"@{at}\n",
                    "Fri 2026-12-04 20:03:45 UTC\n",
                    "Fri 2026-12-04 20:03:45.123456 GMT\n"):
            seen = []

            def run(argv, **kw):
                seen.append((argv, kw.get("env", {}).get("TZ")))
                return subprocess.CompletedProcess(argv, 0, out, "")
            self.assertEqual(desk.heartbeat_ms("timer:x.timer", run_cmd=run), at * 1000, out)
            self.assertEqual(desk.heartbeat_ms("system-timer:x.timer", run_cmd=run), at * 1000, out)
            self.assertEqual(seen[0], (["systemctl", "--user", "show", "x.timer", "-p", "LastTriggerUSec", "--value",
                                        "--timestamp=unix"], "UTC"))
            self.assertEqual(seen[1][0][:3], ["systemctl", "show", "x.timer"])

        for code, out in ((0, "\n"), (0, "n/a\n"), (0, "Fri 2026-12-04 12:03:45 XYZT\n"), (1, f"@{at}\n")):
            run = lambda argv, **kw: subprocess.CompletedProcess(argv, code, out, "")
            self.assertIsNone(desk.heartbeat_ms("timer:x.timer", run_cmd=run), out)

    def test_systemd_ms_reads_the_local_zone_too(self):
        try:
            with mock.patch.dict(os.environ, {"TZ": desk.OWNER_TZ}):
                time.tzset()
                self.assertEqual(desk.systemd_ms("Fri 2026-12-04 12:03:45 PST"), 1796414625000)
        finally:
            time.tzset()

    def test_the_gather_script_carries_the_parser(self):
        ns = {}
        exec(desk.GATHER_SCRIPT.split("\nimport json, os, subprocess, sys")[0], ns)
        self.assertEqual(ns["systemd_ms"]("Fri 2026-12-04 20:03:45 UTC"), 1796414625000)

    def test_live_with_no_heartbeat_is_a_warning(self):
        (self.d / "ALERTS.json").write_text(doc(entry()))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0)
        self.assertIn("warning: ALERTS.json site-up: live with no heartbeat", out)

    def test_a_hosted_source_needs_no_heartbeat_and_never_stops(self):
        (self.d / "ALERTS.json").write_text(doc(entry(machine="hub-node", kind="cloudwatch",
                                                      heartbeat="external:cloudwatch", interval_minutes=5)))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0, out)
        self.assertNotIn("heartbeat", out)

    def test_add_refuses_an_external_heartbeat_for_a_detector_on_our_machines(self):
        base = ("alert", "add", "--desk", str(self.d), "--watches", "w", "--detector", "d", "--route", "digest",
                "--app", "A", "--heartbeat")
        call("alert", "init", "--desk", str(self.d))
        code, _, err = call(*base, "external:sentry", "--id", "up", "--kind", "uptime")
        self.assertEqual(code, 2)
        self.assertIn("only for a hosted detector", err)
        code, _, err = call(*base, "external:sentry", "--id", "errs", "--kind", "sentry")
        self.assertEqual(code, 0, err)
        code, _, err = call(*base, "external:github-actions", "--id", "nightly", "--kind", "ci",
                            "--machine", "gh-runner")
        self.assertEqual(code, 0, err)
        code, _, err = call(*base, "timer:x.timer", "--id", "beat", "--kind", "cron-check", "--machine", "hosted")
        self.assertEqual(code, 2)
        self.assertIn("machine hosted has no files or timers", err)
        sources = json.loads((self.d / "ALERTS.json").read_text())["sources"]
        got = {e["id"]: (e["machine"], e["heartbeat"]) for e in sources}
        self.assertEqual(got, {"errs": ("hosted", "external:sentry"),
                               "nightly": ("gh-runner", "external:github-actions")})

    def test_a_hosted_source_is_never_checked_here_even_on_a_machine_named_hosted(self):
        os.environ["DESK_MACHINE"] = "hosted"
        (self.d / "ALERTS.json").write_text(doc(entry(machine="hosted", kind="sentry", heartbeat="external:sentry",
                                                      interval_minutes=1)))
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertEqual(call("setup", "--machine", "hosted")[0], 2)


class RepoSignals(TmpCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "checkout"
        files = {
            "Gemfile": "gem 'rails'\ngem 'sentry-ruby'\n",
            "infra/lib/monitor.ts": "const a = new cloudwatch.Alarm(this, 'Up', {});\n",
            "terraform/main.tf": 'resource "aws_sns_topic" "alerts" {}\n',
            ".github/workflows/monitor.yml": "on:\n  schedule:\n    - cron: '0 6 * * *'\npermissions:\n  issues: write\n",
            ".github/workflows/ci.yml": "on: push\n",
            "bin/check.sh": "herdr-telegram alert-owner --key site-down-x --state down\n",
            "bin/post.sh": "./slack-post.sh '#bot-ops' hi\n",
            "systemd/site-check.service": "ExecStart=%h/.local/bin/owner-alert-check site-down-y %h/check.sh\n",
            "tests/test_x.py": "sentry_sdk.init(dsn='')\n",
            "docs/ops.md": "alert-owner --key doc-only\n",
            "node_modules/x/package.json": '{"@sentry/node": "1"}',
        }
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text)
        self.d = self.tmp / "desks" / "app"
        call("init", str(self.d), "--space", "App", "--title", "app", "--repo", str(self.repo))

    def warnings(self):
        return [w for w in desk.check_warnings(self.d) if w.startswith("unregistered")]

    def test_each_kind_is_found_once_and_tests_and_vendored_code_are_not_read(self):
        found = self.warnings()
        joined = "\n".join(found)
        for want in ("Sentry SDK in checkout/Gemfile:2", "CloudWatch alarm or SNS topic in checkout/infra/lib/monitor.ts:1",
                     "checkout/terraform/main.tf", "scheduled workflow that opens issues in checkout/.github/workflows/monitor.yml",
                     "alert-owner call key site-down-x in checkout/bin/check.sh:1", "Slack post in checkout/bin/post.sh",
                     "alert-owner call key site-down-y in checkout/systemd/site-check.service:1"):
            self.assertIn(want, joined)
        self.assertEqual(len(found), 7, joined)
        self.assertNotIn("ci.yml", joined)
        self.assertNotIn("tests/", joined)
        self.assertNotIn("node_modules", joined)
        self.assertNotIn("doc-only", joined)

    def test_entries_claim_signals_and_the_check_exit_is_unchanged(self):
        (self.d / "ALERTS.json").write_text(doc(
            entry(id="errors", kind="sentry", route="digest", heartbeat="x"),
            entry(id="alarms", kind="cloudwatch", route="digest", heartbeat="x"),
            entry(id="monitor", kind="ci", detector="monitor.yml", route="digest", heartbeat="x"),
            entry(id="site", route="alert-owner:site-down-*", heartbeat="x"),
            entry(id="ops", kind="cron-check", route="team:slack #bot-ops", heartbeat="x")))
        self.assertEqual(self.warnings(), [])
        (self.d / "ALERTS.json").write_text('{"sources": []}')
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("warning: unregistered alert signal"), 7)

    def test_the_scan_warns_only_when_its_time_runs_out(self):
        warnings = desk.unregistered_signals(self.d, [], seconds=0)
        self.assertIn("scan stopped at its 0 s budget", warnings[-1])
        self.assertLessEqual(len(warnings), 2)

    def test_a_big_tree_is_read_to_the_end_past_generated_and_big_files(self):

        for i in range(6000):
            f = self.repo / "app" / f"m{i // 100}" / f"f{i}.ts"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("export const x = 1;\n")
        (self.repo / "app" / "m59" / "zz_last.ts").write_text("Sentry.init({dsn: ''});\n")
        for skipped in (".venv/lib/x.py", "venv/lib/y.py", "dist/out.js", "build/b.js", "vendor/v.rb",
                        "app/__generated__/g.ts", "target/t.sh", "app/m1/a.test.ts", "app/test_a.py",
                        "app/catalog.generated.json", "app/package-lock.json"):
            (self.repo / skipped).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / skipped).write_text("alert-owner --key generated-x\n")
        (self.repo / "app" / "big.js").write_text("alert-owner --key big-x\n" + "x" * desk.SCAN_MAX_BYTES)
        start = time.monotonic()
        joined = "\n".join(desk.unregistered_signals(self.d, []))
        self.assertLess(time.monotonic() - start, desk.SCAN_SECONDS)
        self.assertNotIn("stopped", joined)
        self.assertIn("checkout/app/m59/zz_last.ts", joined)
        self.assertNotIn("generated-x", joined)
        self.assertNotIn("big-x", joined)

    def test_a_git_checkout_is_scanned_by_its_tracked_files(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "Gemfile"], check=True)
        joined = "\n".join(self.warnings())
        self.assertIn("Gemfile", joined)
        self.assertNotIn("monitor.ts", joined)


class Rollup(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.site = self.tmp / "remote" / "site"
        call("init", str(self.site), "--space", "DEMO", "--title", "site")
        self.old = self.tmp / "remote" / "old"
        call("init", str(self.old), "--space", "DEMO", "--title", "old")
        (self.old / "ALERTS.json").unlink()
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.hq)}, {"machine": "model-node", "path": str(self.site)},
            {"machine": "model-node", "path": str(self.old)}]}))
        self.state = self.tmp / "state-home"
        os.environ["XDG_STATE_HOME"] = str(self.state)
        os.environ["DESK_ALERTS_REQUIRED_FROM"] = "2999-01-01"
        self.beat = self.tmp / "beat"
        self.beat.write_text("")
        (self.site / "ALERTS.json").write_text(doc(
            entry(heartbeat=str(self.beat), interval_minutes=1),
            entry(id="errors", kind="sentry", machine="sentry", route="digest", heartbeat=None),
            entry(id="alarms", kind="cloudwatch", machine="hosted", route="digest", heartbeat="external:cloudwatch",
                  interval_minutes=5)))
        (self.hq / "ALERTS.json").write_text(doc(entry(id="p1-asks", kind="ask", machine="hub-node",
                                                       route="alert-owner:ask-*", heartbeat=None, state="planned")))

    def watch(self):
        code, out, err = call("watch", "--registry", str(self.registry), "--out", str(self.hq))
        self.assertEqual(code, 0, err)
        return out

    def data(self):
        return json.loads((self.hq / "data" / "alerts.json").read_text())

    def test_sources_of_every_desk_with_last_checked_and_a_master_section(self):
        self.watch()
        data = self.data()
        by_id = {a["id"]: a for a in data["alerts"]}
        self.assertEqual(sorted(by_id), ["alarms", "errors", "p1-asks", "site-up"])
        self.assertEqual((by_id["alarms"]["hosted"], by_id["alarms"]["last_checked"], by_id["alarms"]["stopped"]),
                         ("cloudwatch", None, None))
        self.assertIsNone(by_id["site-up"]["hosted"])
        self.assertEqual(by_id["site-up"]["desk_ref"]["label"], "DEMO / site")
        self.assertIsNotNone(by_id["site-up"]["last_checked"])
        self.assertIsNone(by_id["errors"]["last_checked"])
        self.assertFalse(by_id["site-up"]["stale"])
        regs = {r["desk"]["label"]: r["state"] for r in data["registries"]}
        self.assertEqual(regs, {"HQ / Headquarters": "ok", "DEMO / site": "ok", "DEMO / old": "missing"})
        master = (self.hq / "MASTER.md").read_text()
        section = dict(desk.parse_sections(master))["Alert sources"]
        self.assertIn("No ALERTS.json yet: DEMO / old.", section)
        self.assertIn("- DEMO / site: `site-up` Site (uptime, model-node, live) -> alert-owner:site-down; last checked", section)
        self.assertIn("- DEMO / site: `alarms` Site (cloudwatch, hosted, live) -> digest; hosted (cloudwatch)\n",
                      section + "\n")
        self.assertIn("alerts.json    the alert-source registry", (self.hq / "data" / "README.md").read_text())

    def test_an_unreachable_desk_keeps_its_last_copy_marked_stale(self):
        self.watch()
        (self.world / "unreachable").write_text("model-node\n")
        self.watch()
        data = self.data()
        by_id = {a["id"]: a for a in data["alerts"]}
        self.assertTrue(by_id["site-up"]["stale"])
        self.assertFalse(by_id["p1-asks"]["stale"])
        self.assertIn("(stale copy: desk unreachable)", (self.hq / "MASTER.md").read_text())
        self.assertTrue(all(r["stale"] for r in data["registries"] if r["desk"]["machine"] == "model-node"))

    def test_a_sent_key_no_registry_names_is_a_failing_check_until_registered(self):
        keys = self.state / "demo-relay" / "owner-alerts"
        keys.mkdir(parents=True)
        (keys / "site-down.json").write_text("{}")
        (keys / "ask-od-11.json").write_text("{}")
        (keys / ".overall.json").write_text("{}")
        self.watch()
        (keys / "resv-rogue.json").write_text("{}")
        out = self.watch()
        self.assertIn("desk_check_failing", out)
        self.assertIn("alert-owner key resv-rogue was used on model-node", out)
        data = self.data()
        self.assertEqual({(u["machine"], u["key"]) for u in data["unregistered_keys"]},
                         {("hub-node", "resv-rogue"), ("model-node", "resv-rogue")})
        self.assertIn("- resv-rogue on model-node", (self.hq / "MASTER.md").read_text())
        self.assertNotIn("checks", data)
        self.assertEqual(self.watch(), "")
        add = call("alert", "add", "--desk", str(self.site), "--id", "rogue", "--app", "R", "--kind", "uptime",
                   "--watches", "w", "--detector", "d", "--route", "alert-owner:resv-rogue", "--machine", "model-node")
        self.assertEqual(add[0], 0, add[2])
        out = self.watch()
        self.assertIn("desk_check_ok", out)
        self.assertEqual(self.data()["unregistered_keys"], [])

    def test_a_page_desk_filed_is_its_own_key_and_any_other_bot_report_key_fails(self):
        keys = self.state / "demo-relay" / "owner-alerts"
        keys.mkdir(parents=True)
        (keys / "ask-od-11.json").write_text("{}")
        self.watch()
        real = "bot-report-4ca26b5b2913c5a3"
        (keys / f"{real}.json").write_text("{}")


        reports = {"ask-sample-acted-sample-pr6725-20261212t002902": {
            "id": "lab-node:/opt/demo/desks/sample/sample:acted-sample-pr6725-20261212t002902",
            "page": real, "paged_at": "2026-12-12T00:30:33Z"}}
        for n in range(600):
            reports[f"ask-x-acted-x-pr{n}-20261212t010000"] = {
                "id": f"x-bot:/opt/demo/desks/x/x:acted-x-pr{n}-20261212t010000",
                "page": f"bot-report-{n:016x}", "paged_at": "2026-12-12T01:00:00Z"}

        reports["ask-x-acted-x-odd"] = {"id": "x-bot:/x:acted-x-odd", "page": "bot-report-unregistered",
                                        "paged_at": "2026-12-12T01:00:00Z"}
        pending = "bot-report-fedcba9876543210"
        (keys / f"{pending}.json").write_text("{}")
        (self.state / "desk").mkdir(parents=True, exist_ok=True)
        (self.state / "desk" / "owner-alerts.json").write_text(json.dumps({"acted": {"reports": reports, "pages": {
            pending: {"reports": [], "places": [], "text": "x", "at": "2026-12-12T01:00:00Z", "sent_at": None}}}}))
        out = self.watch()
        self.assertNotIn("desk_check_failing", out)
        self.assertEqual(self.data()["unregistered_keys"], [])
        self.assertNotIn("bot-report-", (self.hq / "MASTER.md").read_text())

        for rogue in ("bot-report-unregistered", "bot-report-0123456789abcdef", "bot-report-4CA26B5B2913C5A3",
                      "resv-rogue"):
            (keys / f"{rogue}.json").write_text("{}")
        self.assertIn("desk_check_failing", self.watch())
        self.assertEqual(sorted({u["key"] for u in self.data()["unregistered_keys"]}),
                         ["bot-report-0123456789abcdef", "bot-report-4CA26B5B2913C5A3", "bot-report-unregistered",
                          "resv-rogue"])

        (self.state / "desk" / "owner-alerts.json").write_text("not json")
        for rogue in ("bot-report-unregistered", "bot-report-0123456789abcdef", "bot-report-4CA26B5B2913C5A3",
                      "resv-rogue"):
            (keys / f"{rogue}.json").unlink()
        self.watch()
        self.assertEqual(sorted({u["key"] for u in self.data()["unregistered_keys"]}), [real, pending])

    def test_a_retired_key_passes_up_to_until_and_fails_after_it(self):
        keys = self.state / "demo-relay" / "owner-alerts"
        keys.mkdir(parents=True)
        sent = keys / "site-down-old.json"
        sent.write_text("{}")
        until = desk.iso_ms("2026-12-05T16:00:00Z") / 1000
        os.utime(sent, (until - 3600, until - 3600))
        (self.site / "ALERTS.json").write_text(doc(entry(route="desk-ask", retired_routes=[
            {"route": "alert-owner:site-down-old", "until": "2026-12-05T16:00:00Z"}])))
        self.watch()


        self.assertEqual([(u["machine"], u["key"]) for u in self.data()["unregistered_keys"]],
                         [("hub-node", "site-down-old")])
        self.assertNotIn("retired_until", self.data()["unregistered_keys"][0])
        os.utime(sent, (until + 60, until + 60))
        out = self.watch()
        self.assertIn("desk_check_failing", out)
        self.assertIn("alert-owner key site-down-old was used on model-node at 2026-12-05T16:01:00Z, after its route "
                      "alert-owner:site-down-old was retired (2026-12-05T16:00:00Z)", out)
        self.assertIn("- site-down-old on model-node, last sent 2026-12-05T16:01:00Z, after its route was retired "
                      "(2026-12-05T16:00:00Z)", (self.hq / "MASTER.md").read_text())

    def retired_old_key(self, **fields):
        keys = self.state / "demo-relay" / "owner-alerts"
        keys.mkdir(parents=True, exist_ok=True)
        sent = keys / "site-down-old.json"
        sent.write_text("{}")
        t = desk.iso_ms("2026-12-05T15:00:00Z") / 1000
        os.utime(sent, (t, t))
        return entry(**dict(dict(route="desk-ask", retired_routes=[
            {"route": "alert-owner:site-down-old", "until": "2026-12-05T16:00:00Z"}]), **fields))

    def demo_keys(self):
        self.watch()
        return [u["key"] for u in self.data()["unregistered_keys"] if u["machine"] == "model-node"]

    def test_a_retired_key_passes_only_on_the_desks_machine_and_its_senders(self):
        def unregistered(m):
            self.watch()
            return [u["key"] for u in self.data()["unregistered_keys"] if u["machine"] == m]

        (self.hq / "ALERTS.json").write_text(doc(self.retired_old_key(machine="hub-node")))
        self.assertEqual((unregistered("model-node"), unregistered("hub-node")), (["site-down-old"], []))
        (self.hq / "ALERTS.json").write_text(doc(self.retired_old_key(machine="model-node")))
        self.assertEqual((unregistered("model-node"), unregistered("hub-node")), ([], []))
        (self.hq / "ALERTS.json").write_text(doc(entry(id="p1-asks", kind="ask", machine="hub-node",
                                                       route="alert-owner:ask-*", heartbeat=None)))
        (self.site / "ALERTS.json").write_text(doc(self.retired_old_key(machine="lab-node")))
        self.assertEqual((unregistered("model-node"), unregistered("hub-node")), ([], ["site-down-old"]))
        (self.site / "ALERTS.json").write_text(doc(self.retired_old_key(
            kind="cloudwatch", machine="hosted", heartbeat="external:cloudwatch")))
        self.assertEqual((unregistered("model-node"), unregistered("hub-node")), ([], ["site-down-old"]))

    def test_an_invalid_file_retires_nothing(self):
        e = self.retired_old_key()
        (self.site / "ALERTS.json").write_text(doc(e))
        self.assertEqual(self.demo_keys(), [])
        (self.site / "ALERTS.json").write_text(doc(e, entry(id="bad", kind="nope")))
        self.assertEqual(self.demo_keys(), ["site-down-old"])
        self.assertEqual([r["state"] for r in self.data()["registries"] if r["desk"]["path"] == str(self.site)],
                         ["invalid"])
        self.assertEqual(next(a for a in self.data()["alerts"] if a["id"] == "site-up")["retired_routes"], None)

    def test_a_stopped_heartbeat_shows_in_master(self):
        old = time.time() - 3600
        os.utime(self.beat, (old, old))
        self.watch()
        self.assertTrue({a["id"]: a for a in self.data()["alerts"]}["site-up"]["stopped"])
        self.assertIn("STOPPED", (self.hq / "MASTER.md").read_text())


if __name__ == "__main__":
    unittest.main()
