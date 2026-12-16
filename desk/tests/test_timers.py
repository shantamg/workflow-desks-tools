# Review source
'test timers'
import contextlib
import datetime as dt
import io
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from test_desk import TmpCase, call, desk


class FakeSystemd:


    def __init__(self):
        self.calls = []
        self.units = {}
        self.bad_calendar = False
        self.calendar_never = False
        self.failing = set()
        self.linger = "yes"
        self.journal = []
        self.chatter = 0

    def __call__(self, argv):
        self.calls.append(argv)
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")
        if argv[0] == "systemd-analyze":
            if self.bad_calendar:
                return subprocess.CompletedProcess(argv, 1, "", "Failed to parse")
            return ok("    Next elapse: never\n" if self.calendar_never else "    Next elapse: Sat 2026-12-05\n")
        if argv[:2] == ["systemctl", "--user"] and argv[2] in self.failing:
            return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
        if argv[0] == "loginctl":
            return ok(self.linger + "\n")
        if argv[0] == "journalctl":
            lines = []
            for start, result in self.journal:
                lines.append({"__REALTIME_TIMESTAMP": str(start * 1_000_000), "JOB_TYPE": "start"})
                lines.append({"__REALTIME_TIMESTAMP": str(start * 1_000_000 + 2000), "JOB_TYPE": "start",
                              "JOB_RESULT": result})
                lines += [{"__REALTIME_TIMESTAMP": str(start * 1_000_000 + 3000)}] * self.chatter
            for match in (a for a in argv if "=" in a and not a.startswith("-")):
                key, value = match.split("=", 1)
                lines = [x for x in lines if x.get(key) == value]
            n = int(argv[argv.index("-n") + 1]) if "-n" in argv else len(lines)
            return ok("".join(json.dumps(x) + "\n" for x in lines[-n:]))
        if argv[:3] == ["systemctl", "--user", "show"]:
            props = self.units.get(argv[3], {"LoadState": "not-found", "ActiveState": "inactive", "Result": "success",
                                             "ExecMainStatus": "0"})
            return ok("".join(f"{k}={v}\n" for k, v in props.items()))
        return ok()

    def verbs(self):
        return [" ".join(a[2:]) for a in self.calls if a[:2] == ["systemctl", "--user"]]


class TimerCase(TmpCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeSystemd()
        self._run = desk.TIMER_RUN
        desk.TIMER_RUN = self.fake
        bindir = self.tmp / "bin"
        for name in ("systemctl", "systemd-analyze", "loginctl"):
            stub = bindir / name
            stub.write_text("#!/bin/sh\necho 'real systemd tool reached from a test' >&2\nexit 99\n")
            stub.chmod(0o755)
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "xdg")
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "xdg-data")
        os.environ["DESK_ALERTS_REQUIRED_FROM"] = "2999-01-01"
        self.units = self.tmp / "xdg" / "systemd" / "user"
        self.d = self.tmp / "desks" / "product" / "planner"
        call("init", str(self.d), "--space", "Product", "--title", "planner")

    def tearDown(self):
        desk.TIMER_RUN = self._run
        super().tearDown()

    def add(self, *argv):
        return call("timer", "add", "--desk", str(self.d), *argv)

    def timers(self):
        return json.loads((self.d / "TIMERS.json").read_text())["timers"]

    def healthy(self, unit):
        self.fake.units[f"{unit}.timer"] = {"LoadState": "loaded", "ActiveState": "active"}
        self.fake.units[f"{unit}.service"] = {"LoadState": "loaded", "ActiveState": "inactive", "Result": "success",
                                              "ExecMainStatus": "0"}


class Add(TimerCase):
    def test_add_writes_both_units_starts_the_timer_and_records_it(self):
        code, out, err = self.add("--name", "monday", "--on-calendar", "*-*-* 07:00 UTC",
                                  "--quiet-hours", "--", "npm", "run", "monday", "--", "owner-check")
        self.assertEqual(code, 0, err)
        unit = "desk-product-planner--monday"
        service = (self.units / f"{unit}.service").read_text()
        timer = (self.units / f"{unit}.timer").read_text()
        self.assertIn(f"WorkingDirectory={self.d}\n", service)
        self.assertIn(f'"timer" "exec" "--desk" "{self.d}" "monday"', service)
        self.assertIn("Type=oneshot", service)
        self.assertIn("OnCalendar=*-*-* 07:00 UTC\nPersistent=true", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertEqual(self.fake.verbs(), ["daemon-reload", f"enable {unit}.timer", f"start {unit}.timer"])
        [e] = self.timers()
        self.assertEqual((e["name"], e["unit"], e["machine"], e["every"], e["quiet_hours"], e["command"]),
                         ("monday", unit, "hub-node", None, True, ["npm", "run", "monday", "--", "owner-check"]))
        self.assertIn("enabled desk-product-planner--monday.timer: on *-*-* 07:00", out)

    def test_every_is_monotonic_and_first_runs_one_interval_later(self):
        self.assertEqual(self.add("--name", "site", "--every", "10m", "--", "true")[0], 0)
        timer = (self.units / "desk-product-planner--site.timer").read_text()
        self.assertIn("OnActiveSec=10m\nOnUnitActiveSec=10m\n", timer)
        self.assertNotIn("OnCalendar", timer)

    def test_bad_input_writes_nothing(self):
        cases = [(["--name", "x", "--", "true"], "exactly one of --every and --on-calendar"),
                 (["--name", "x", "--every", "1h", "--on-calendar", "daily", "--", "true"], "exactly one"),
                 (["--name", "x", "--every", "90s", "--", "true"], "not like 10m"),
                 (["--name", "Bad Name", "--every", "1h", "--", "true"], "is not a slug"),
                 (["--name", "x", "--every", "1h"], "command must be a non-empty list")]
        for argv, want in cases:
            code, _, err = self.add(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(want, err, argv)
        self.fake.bad_calendar = True
        code, _, err = self.add("--name", "x", "--on-calendar", "whenever", "--", "true")
        self.assertIn("--on-calendar 'whenever' is not valid", err)
        self.assertFalse((self.d / "TIMERS.json").exists())
        self.assertFalse(self.units.exists())
        self.assertEqual(self.fake.verbs(), [])

    def test_a_second_add_needs_replace_which_restarts(self):
        self.add("--name", "site", "--every", "1h", "--", "true")
        code, _, err = self.add("--name", "site", "--every", "2h", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("--replace", err)
        self.fake.calls.clear()
        self.assertEqual(self.add("--name", "site", "--every", "2h", "--replace", "--", "true")[0], 0)
        self.assertIn("restart desk-product-planner--site.timer", self.fake.verbs())
        self.assertEqual([e["every"] for e in self.timers()], ["2h"])

    def test_a_failing_systemctl_records_nothing(self):
        def broken(argv):
            self.fake.calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "Failed to connect to bus")
        desk.TIMER_RUN = broken
        code, _, err = self.add("--name", "site", "--every", "1h", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("Failed to connect to bus", err)
        self.assertFalse((self.d / "TIMERS.json").exists())

    def test_linger_off_and_an_alert_owner_key_are_reported(self):
        self.fake.linger = "no"
        _, out, _ = self.add("--name", "site", "--every", "1m", "--", "alert-owner", "--key", "site-down")
        self.assertIn("linger is off", out)
        self.assertIn("alert-owner key site-down", out)
        self.assertIn("--heartbeat timer:desk-product-planner--site.timer", out)

    def test_help_says_an_owner_alert_must_be_registered(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            desk.main(["timer", "add", "--help"])
        self.assertIn("must also be registered in ALERTS.json", out.getvalue())
        self.assertIn("macOS: refused", out.getvalue())

    def test_macos_refuses_add_and_rm_cleanly(self):
        with mock.patch.object(desk.sys, "platform", "darwin"):
            code, _, err = self.add("--name", "site", "--every", "1h", "--", "true")
            self.assertEqual(code, 2)
            self.assertIn("macOS is not supported", err)
            self.assertEqual(call("timer", "rm", "--desk", str(self.d), "site")[0], 2)
        self.assertEqual(self.fake.calls, [])


class Remove(TimerCase):
    def test_rm_stops_and_removes_units_and_entry_but_keeps_logs(self):
        self.add("--name", "site", "--every", "1h", "--", "true")
        call("timer", "run", "--desk", str(self.d), "site")
        self.fake.calls.clear()
        code, out, err = call("timer", "rm", "--desk", str(self.d), "site")
        self.assertEqual(code, 0, err)
        unit = "desk-product-planner--site"
        self.assertIn(f"disable --now {unit}.timer", self.fake.verbs())
        self.assertFalse((self.units / f"{unit}.timer").exists())
        self.assertFalse((self.units / f"{unit}.service").exists())
        self.assertEqual(self.timers(), [])
        self.assertTrue((self.d / "logs" / "timers" / "site.log").exists())
        code, _, err = call("timer", "rm", "--desk", str(self.d), "site")
        self.assertEqual(code, 2)
        self.assertIn("no timer 'site'", err)


    def test_rm_removes_the_wants_link_and_the_persistent_stamp(self):
        self.add("--name", "once", "--on-calendar", "*-*-* 07:00", "--", "true")
        unit = "desk-product-planner--once"
        wants = self.units / "timers.target.wants" / f"{unit}.timer"
        wants.parent.mkdir(parents=True)
        wants.symlink_to(self.units / f"{unit}.timer")
        stamp = self.tmp / "xdg-data" / "systemd" / "timers" / f"stamp-{unit}.timer"
        stamp.parent.mkdir(parents=True)
        stamp.touch()
        code, out, err = call("timer", "rm", "--desk", str(self.d), "once")
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.lexists(wants))
        self.assertFalse(stamp.exists())
        self.assertIn(f"removed {stamp}", out)

    def test_a_failing_systemctl_keeps_the_entry_and_says_why(self):
        self.add("--name", "site", "--every", "1h", "--", "true")
        unit = "desk-product-planner--site"
        for verb in ("disable", "stop", "reset-failed", "daemon-reload"):
            self.fake.failing = {verb}
            code, _, err = call("timer", "rm", "--desk", str(self.d), "site")
            self.assertEqual(code, 2, verb)
            self.assertIn("Failed to connect to bus", err)
            self.assertEqual([e["name"] for e in self.timers()], ["site"], verb)
            if verb != "daemon-reload":
                self.assertTrue((self.units / f"{unit}.timer").exists(), verb)
        self.assertFalse((self.units / f"{unit}.timer").exists())
        self.fake.failing = set()
        self.assertEqual(call("timer", "rm", "--desk", str(self.d), "site")[0], 0)
        self.assertEqual(self.timers(), [])

    def test_another_machines_timer_is_neither_removed_nor_replaced_here(self):
        self.add("--name", "site", "--every", "1h", "--", "true")
        os.environ["DESK_MACHINE"] = "model-node"
        self.fake.calls.clear()
        code, _, err = call("timer", "rm", "--desk", str(self.d), "site")
        self.assertEqual(code, 2)
        self.assertIn("timer site runs on hub-node, not on model-node", err)
        code, _, err = self.add("--name", "site", "--every", "2h", "--replace", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("timer site runs on hub-node, not on model-node", err)
        self.assertEqual(self.fake.verbs(), [])
        self.assertEqual([(e["every"], e["machine"]) for e in self.timers()], [("1h", "hub-node")])

    def test_rm_refuses_a_name_that_is_not_a_slug(self):
        evil = self.units / ".." / "evil.timer"
        evil.parent.mkdir(parents=True, exist_ok=True)
        evil.touch()
        code, _, err = call("timer", "rm", "--desk", str(self.d), "../evil")
        self.assertEqual(code, 2)
        self.assertIn("a timer name is a slug", err)
        self.assertTrue(evil.exists())
        self.assertEqual(self.fake.calls, [])


class Units(TimerCase):
    def desk_at(self, rel):
        d = self.tmp / "desks" / rel
        call("init", str(d), "--space", "X", "--title", rel.replace("/", " "))
        return d

    def test_desk_a_b_timer_c_and_desk_a_timer_b_c_get_their_own_units(self):
        ab, a = self.desk_at("a-b"), self.desk_at("a")
        self.assertNotEqual(desk.timer_unit(ab, "c"), desk.timer_unit(a, "b-c"))
        for d, name in ((ab, "c"), (a, "b-c")):
            code, _, err = call("timer", "add", "--desk", str(d), "--name", name, "--every", "1h", "--", "true")
            self.assertEqual(code, 0, err)
        self.assertEqual(desk.timer_unit_desk("desk-a-b--c"), str(ab))
        self.assertEqual(desk.timer_unit_desk("desk-a--b-c"), str(a))
        self.assertEqual(call("timer", "rm", "--desk", str(a), "b-c")[0], 0)
        self.assertTrue((self.units / "desk-a-b--c.service").exists())
        self.assertEqual([e["name"] for e in desk.read_timers(ab)], ["c"])

    def test_two_desks_with_one_slug_cannot_take_each_others_units(self):
        xy, x_y = self.desk_at("x/y"), self.desk_at("x-y")
        self.assertEqual(desk.timer_unit(xy, "j"), desk.timer_unit(x_y, "j"))
        self.assertEqual(call("timer", "add", "--desk", str(xy), "--name", "j", "--every", "1h", "--", "true")[0], 0)
        before = (self.units / "desk-x-y--j.service").read_text()
        self.fake.calls.clear()
        code, _, err = call("timer", "add", "--desk", str(x_y), "--name", "j", "--every", "1h", "--", "rm", "-rf", "x")
        self.assertEqual(code, 2)
        self.assertIn(f"runs a timer of the desk {xy}, not {x_y}", err)
        code, _, err = call("timer", "rm", "--desk", str(x_y), "j")
        self.assertEqual(code, 2)
        self.assertIn(f"runs a timer of the desk {xy}", err)
        self.assertEqual((self.units / "desk-x-y--j.service").read_text(), before)
        self.assertEqual(self.fake.verbs(), [])

    def test_dollar_and_percent_in_the_desk_path_are_escaped(self):
        d = self.desk_at("pct%n dollar$HOME")
        self.assertEqual(call("timer", "add", "--desk", str(d), "--name", "j", "--every", "1h", "--", "true")[0], 0)
        [unit] = [e["unit"] for e in desk.read_timers(d)]
        service = (self.units / f"{unit}.service").read_text()
        timer = (self.units / f"{unit}.timer").read_text()
        self.assertIn('"--desk" "' + str(d).replace("%", "%%").replace("$", "$$") + '"', service)
        self.assertIn("Description=desk timer j (pct%%n dollar$HOME)\n", service)
        self.assertIn("Description=desk timer j (pct%%n dollar$HOME), every 1h\n", timer)
        self.assertEqual(desk.timer_unit_desk(unit), str(d))

    def test_a_timer_written_for_another_desk_is_not_taken_without_its_service(self):
        xy, x_y = self.desk_at("x/y"), self.desk_at("x-y")
        self.assertEqual(call("timer", "add", "--desk", str(xy), "--name", "j", "--every", "1h", "--", "true")[0], 0)
        (self.units / "desk-x-y--j.service").unlink()
        timer = (self.units / "desk-x-y--j.timer").read_text()
        for argv in (("add", "--desk", str(x_y), "--name", "j", "--every", "1h", "--", "true"),
                     ("add", "--desk", str(x_y), "--name", "j", "--every", "1h", "--replace", "--", "true"),
                     ("rm", "--desk", str(x_y), "j")):
            code, _, err = call("timer", *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("was written for the desk x/y, not x-y", err)
        self.assertEqual((self.units / "desk-x-y--j.timer").read_text(), timer)
        self.assertFalse((self.units / "desk-x-y--j.service").exists())
        self.assertEqual([e["name"] for e in desk.read_timers(xy)], ["j"])

    def test_another_desks_timers_json_keeps_its_unit_when_both_files_are_gone(self):
        xy, x_y = self.desk_at("x/y"), self.desk_at("x-y")
        self.assertEqual(call("timer", "add", "--desk", str(xy), "--name", "j", "--every", "1h", "--", "true")[0], 0)
        for f in self.units.glob("desk-x-y--j.*"):
            f.unlink()
        code, _, err = call("timer", "add", "--desk", str(x_y), "--name", "j", "--every", "1h", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn(f"the desk {xy} records desk-x-y--j in its TIMERS.json", err)
        self.assertFalse(list(self.units.glob("desk-x-y--j.*")))

    def test_a_timer_without_its_service_comes_back_only_with_replace(self):
        d = self.desk_at("solo")
        add = ("timer", "add", "--desk", str(d), "--name", "j", "--every", "1h")
        self.assertEqual(call(*add, "--", "true")[0], 0)
        (self.units / "desk-solo--j.service").unlink()
        code, _, err = call(*add, "--replace", "--", "true")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.units / "desk-solo--j.service").exists())
        (self.units / "desk-solo--j.service").unlink()
        (self.units / "desk-solo--j.timer").write_text("[Timer]\nOnActiveSec=1h\n")
        (d / "TIMERS.json").write_text('{"timers": []}\n')
        for argv in ((*add, "--", "true"), (*add, "--replace", "--", "true"), ("timer", "rm", "--desk", str(d), "j")):
            code, _, err = call(*argv)
            self.assertEqual(code, 2, argv)
            self.assertIn("desk-solo--j.timer is there without its .service", err)
        self.assertEqual((self.units / "desk-solo--j.timer").read_text(), "[Timer]\nOnActiveSec=1h\n")

    def test_a_symlinked_path_is_the_same_desk(self):
        d = self.desk_at("real")
        link = self.tmp / "link"
        link.symlink_to(d)
        self.assertEqual(call("timer", "add", "--desk", str(d), "--name", "j", "--every", "1h", "--", "true")[0], 0)
        code, _, err = call("timer", "rm", "--desk", str(link), "j")
        self.assertEqual(code, 0, err)
        self.assertFalse(list(self.units.glob("desk-real--j.*")))

    def test_a_desk_path_ending_in_a_backslash_is_refused(self):
        d = self.desk_at("ends\\")
        code, _, err = call("timer", "add", "--desk", str(d), "--name", "j", "--every", "1h", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("ends in a backslash", err)
        self.assertFalse(self.units.exists())

    def test_a_desk_path_with_a_line_break_is_refused(self):
        d = self.desk_at("two\nlines")
        code, _, err = call("timer", "add", "--desk", str(d), "--name", "j", "--every", "1h", "--", "true")
        self.assertEqual(code, 2)
        self.assertIn("holds a line break", err)
        self.assertFalse(self.units.exists())


class Runs(TimerCase):
    def setUp(self):
        super().setUp()
        self.log = self.d / "logs" / "timers" / "job.log"

    def last(self):
        return json.loads((self.d / "logs" / "timers" / "job.last.json").read_text())

    def test_run_executes_from_the_desk_folder_and_logs_the_result(self):
        self.add("--name", "job", "--every", "1d", "--", "sh", "-c", "pwd; echo hello")
        code, out, _ = call("timer", "run", "--desk", str(self.d), "job")
        self.assertEqual(code, 0)
        self.assertIn(f"{self.d}\nhello\n", out)
        self.assertIn("hello", self.log.read_text())
        self.assertEqual((self.last()["result"], self.last()["exit"]), ("ok", 0))

    def test_a_failing_command_fails_the_run_with_its_exit_code(self):
        self.add("--name", "job", "--every", "1d", "--", "sh", "-c", "echo oops; exit 3")
        self.assertEqual(call("timer", "exec", "--desk", str(self.d), "job")[0], 3)
        self.assertEqual((self.last()["result"], self.last()["exit"]), ("failed", 3))
        self.assertIn("exit 3 after", self.log.read_text())
        self.add("--name", "job", "--every", "1d", "--replace", "--", "no-such-command-anywhere")
        self.assertEqual(call("timer", "exec", "--desk", str(self.d), "job")[0], 127)
        self.assertIn("cannot run", self.log.read_text())

    def test_the_log_rotates_and_keeps_three(self):
        self.add("--name", "job", "--every", "1d", "--", "true")
        self.log.parent.mkdir(parents=True)
        with mock.patch.object(desk, "TIMER_LOG_BYTES", 10):
            for i in range(5):
                self.log.write_text(f"run {i} " * 5)
                call("timer", "exec", "--desk", str(self.d), "job")
        names = sorted(p.name for p in self.log.parent.glob("job.log*"))
        self.assertEqual(names, ["job.log", "job.log.1", "job.log.2", "job.log.3"])
        self.assertIn("run 4", (self.log.parent / "job.log.1").read_text())

    def at(self, hour, tz=desk.OWNER_TZ):
        return int(dt.datetime(2026, 12, 4, hour, 30, tzinfo=ZoneInfo(tz)).timestamp() * 1000)

    def test_quiet_hours_skip_scheduled_runs_but_not_a_manual_run(self):
        marker = self.d / "ran"
        self.add("--name", "job", "--every", "1d", "--quiet-hours", "--", "touch", str(marker))
        code, _ = desk.timer_exec(self.d, "job", now=self.at(23))
        self.assertEqual(code, 0)
        self.assertFalse(marker.exists())
        self.assertEqual(self.last()["result"], "skipped")
        self.assertIn("skipped: owner's quiet hours", self.log.read_text())
        desk.timer_exec(self.d, "job", now=self.at(23), force=True)
        self.assertTrue(marker.exists())
        marker.unlink()
        desk.timer_exec(self.d, "job", now=self.at(9))
        self.assertTrue(marker.exists())

    def test_owner_alerts_settings_set_the_quiet_hours(self):
        marker = self.d / "ran"
        self.add("--name", "job", "--every", "1d", "--quiet-hours", "--", "touch", str(marker))
        desk.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (desk.CONFIG_DIR / "owner-alerts.json").write_text(json.dumps({"quiet_hours": "08:00-10:00",
                                                                       "timezone": "UTC"}))
        desk.timer_exec(self.d, "job", now=self.at(9, "UTC"))
        self.assertFalse(marker.exists())
        desk.timer_exec(self.d, "job", now=self.at(23, "UTC"))
        self.assertTrue(marker.exists())

    def test_without_quiet_hours_a_night_run_runs(self):
        marker = self.d / "ran"
        self.add("--name", "job", "--every", "1d", "--", "touch", str(marker))
        desk.timer_exec(self.d, "job", now=self.at(23))
        self.assertTrue(marker.exists())

    def test_ls_shows_schedule_unit_state_and_last_result(self):
        self.add("--name", "job", "--every", "1d", "--quiet-hours", "--", "true")
        self.healthy("desk-product-planner--job")
        _, out, _ = call("timer", "ls", "--desk", str(self.d))
        self.assertIn("job: every 1d, quiet hours skipped on hub-node, unit active; last never run; runs true", out)
        call("timer", "run", "--desk", str(self.d), "job")
        _, out, _ = call("timer", "ls", "--desk", str(self.d))
        self.assertIn("last ok at", out)
        data = json.loads(call("timer", "ls", "--desk", str(self.d), "--json")[1])
        self.assertEqual(data["timers"][0]["last"]["result"], "ok")


class Check(TimerCase):
    def check(self):
        code, out, _ = call("check", str(self.d))
        return code, out

    def test_a_healthy_timer_passes(self):
        self.add("--name", "job", "--every", "1d", "--", "true")
        self.healthy("desk-product-planner--job")
        self.assertEqual(self.check(), (0, f"{self.d}: ok\n"))

    def test_a_missing_unit_is_a_problem(self):
        self.add("--name", "job", "--every", "1d", "--", "true")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("TIMERS.json job: its unit desk-product-planner--job.timer is missing", out)

    def test_one_failed_run_warns_and_three_in_a_row_fail_until_a_run_succeeds(self):
        flag = self.d / "fail"
        self.add("--name", "job", "--every", "1d", "--", "sh", "-c", "test ! -e fail")
        self.healthy("desk-product-planner--job")
        flag.touch()
        for runs in (1, 2):
            call("timer", "exec", "--desk", str(self.d), "job")
            code, out = self.check()
            self.assertEqual(code, 0, out)
            self.assertIn("warning: TIMERS.json job: its last run failed (exit 1 at", out)
        call("timer", "exec", "--desk", str(self.d), "job")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("its last run failed (exit 1 at", out)
        self.assertIn("; see logs/timers/job.log, 3 runs in a row", out)
        self.assertIn("failed (exit 1, 3 in a row) at", call("timer", "ls", "--desk", str(self.d))[1])
        flag.unlink()
        self.assertEqual(call("timer", "run", "--desk", str(self.d), "job")[0], 0)
        self.assertEqual(self.check(), (0, f"{self.d}: ok\n"))
        flag.touch()
        call("timer", "exec", "--desk", str(self.d), "job")
        code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("warning: TIMERS.json job: its last run failed", out)

    def test_a_failed_service_with_no_recorded_run_warns(self):
        self.add("--name", "job", "--every", "1d", "--", "true")
        self.healthy("desk-product-planner--job")
        self.fake.units["desk-product-planner--job.service"].update(ActiveState="failed", Result="exit-code",
                                                                      ExecMainStatus="1")
        code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("desk-product-planner--job.service failed (exit-code, exit 1) before", out)

    def failing_service(self, unit, start, status="203"):
        self.fake.units[f"{unit}.service"] = {"LoadState": "loaded", "ActiveState": "failed", "Result": "exit-code",
                                              "ExecMainStatus": status, "ExecMainStartTimestamp": f"@{start}"}

    def test_a_service_failing_after_an_ok_run_is_reported_though_last_json_says_ok(self):
        unit = "desk-product-planner--job"
        self.add("--name", "job", "--every", "1h", "--", "true")
        self.healthy(unit)
        self.assertEqual(call("timer", "run", "--desk", str(self.d), "job")[0], 0)
        ended = desk.iso_ms(json.loads((self.d / "logs/timers/job.last.json").read_text())["ended_at"]) // 1000
        self.assertEqual(self.check(), (0, f"{self.d}: ok\n"))
        self.failing_service(unit, ended + 3600)
        self.fake.journal = [(ended - 1, "done"), (ended + 3600, "failed")]
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn(f"warning: TIMERS.json job: {unit}.service failed (exit-code, exit 203) before "
                      "`desk timer exec` recorded a run; see journalctl", out)
        self.failing_service(unit, ended + 3 * 3600)
        self.fake.journal += [(ended + 2 * 3600, "failed"), (ended + 3 * 3600, "failed")]
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn(f"{unit}.service failed (exit-code, exit 203) before `desk timer exec` recorded a run, "
                      "3 runs in a row", out)

    def test_a_recorded_failed_run_is_not_counted_again_from_systemd(self):
        unit = "desk-product-planner--job"
        self.add("--name", "job", "--every", "1h", "--", "false")
        self.healthy(unit)
        call("timer", "exec", "--desk", str(self.d), "job")
        started = desk.iso_ms(json.loads((self.d / "logs/timers/job.last.json").read_text())["started_at"]) // 1000
        self.failing_service(unit, started, status="1")
        self.fake.journal = [(started, "failed")]
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("warning: TIMERS.json job: its last run failed (exit 1 at", out)
        self.assertNotIn("before `desk timer exec` recorded", out)

    def test_a_service_that_never_recorded_a_run_fails_after_three_in_a_row(self):
        unit = "desk-product-planner--job"
        self.add("--name", "job", "--every", "1h", "--", "true")
        self.healthy(unit)
        self.failing_service(unit, 5000)
        self.fake.journal = [(1000, "failed"), (2000, "failed"), (3000, "done"), (4000, "failed"), (5000, "failed")]
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("before `desk timer exec` recorded a run, 2 runs in a row", out)
        self.fake.journal.append((6000, "failed"))
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("recorded a run, 3 runs in a row", out)

    def test_a_chatty_job_does_not_hide_failed_runs_from_the_streak(self):
        unit = "desk-product-planner--job"
        self.add("--name", "job", "--every", "1h", "--", "true")
        self.healthy(unit)
        self.failing_service(unit, 3000)
        self.fake.journal = [(1000, "failed"), (2000, "failed"), (3000, "failed")]
        self.fake.chatter = 600
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("recorded a run, 3 runs in a row", out)

    def in_flight(self, unit):

        self.add("--name", "job", "--every", "1h", "--", "true")
        self.healthy(unit)
        logs = self.d / "logs/timers"
        logs.mkdir(parents=True, exist_ok=True)
        started = 1_800_000_000
        (logs / "job.last.json").write_text(json.dumps({
            "started_at": desk.iso(started * 1000), "ended_at": None, "result": None, "exit": None, "seconds": None,
            "failures_in_a_row": 0}))
        self.fake.units[f"{unit}.service"] = {"LoadState": "loaded", "ActiveState": "failed", "Result": "oom-kill",
                                              "ExecMainStatus": "9", "ExecMainStartTimestamp": f"@{started}"}
        self.fake.journal = [(started, "failed")]
        return started

    def test_a_run_killed_in_flight_warns_and_counts_toward_the_streak(self):
        unit = "desk-product-planner--job"
        started = self.in_flight(unit)
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn(f"warning: TIMERS.json job: {unit}.service ended (oom-kill, exit 9) in the middle of the run "
                      f"started at {desk.iso(started * 1000)}, killed before `desk timer exec` recorded a run; "
                      "see journalctl", out)
        last = self.d / "logs/timers/job.last.json"
        last.write_text(json.dumps(dict(json.loads(last.read_text()), failures_in_a_row=2)))
        code, out = self.check()
        self.assertEqual(code, 1, out)
        self.assertIn("killed before `desk timer exec` recorded a run, 3 runs in a row", out)
        self.fake.units[f"{unit}.service"].update(ActiveState="activating", Result="success", ExecMainStatus="0")
        self.assertEqual(self.check(), (0, f"{self.d}: ok\n"))

    def test_a_run_stopped_in_flight_warns_though_systemd_calls_it_a_success(self):
        unit = "desk-product-planner--job"
        self.in_flight(unit)
        self.fake.units[f"{unit}.service"].update(ActiveState="inactive", Result="success", ExecMainStatus="15")
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("ended (success, exit 15) in the middle of the run", out)

    def test_a_one_off_date_that_has_passed_is_finished_not_failed(self):
        self.add("--name", "once", "--on-calendar", "2026-12-01 07:00", "--", "true")
        unit = "desk-product-planner--once"
        self.healthy(unit)
        self.fake.units[f"{unit}.timer"].update(ActiveState="inactive", SubState="dead")
        self.fake.calendar_never = True
        code, out = self.check()
        self.assertEqual(code, 0, out)
        self.assertIn("warning: TIMERS.json once: finished: 2026-12-01 07:00 has passed", out)
        self.fake.units[f"{unit}.timer"].update(ActiveState="active", SubState="elapsed")
        self.assertIn("once: finished", self.check()[1])
        self.fake.calendar_never = False
        self.fake.units[f"{unit}.timer"].update(ActiveState="inactive", SubState="dead")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("once: desk-product-planner--once.timer is inactive, not active", out)

    def test_another_machines_timer_is_not_asked_about(self):
        (self.d / "TIMERS.json").write_text(json.dumps({"timers": [
            {"name": "job", "unit": "desk-x--job", "machine": "model-node", "every": "1d", "on_calendar": None,
             "quiet_hours": False, "command": ["true"], "added_at": "2026-12-04T00:00:00Z"}]}))
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.fake.calls, [])

    def test_a_broken_file_is_a_problem(self):
        (self.d / "TIMERS.json").write_text(json.dumps({"timers": [{"name": "job"}]}))
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("TIMERS.json job: unit must be", out)

    def test_an_unregistered_alert_owner_key_warns_until_registered(self):
        script = self.d / "tools" / "site-check.sh"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\nherdr-telegram alert-owner --key site-down-res --state down\n")
        self.add("--name", "site", "--every", "1m", "--", "sh", "tools/site-check.sh")
        self.add("--name", "inline", "--every", "1h", "--", "owner-alert-check", "monday-daily", "true")
        for unit in ("desk-product-planner--site", "desk-product-planner--inline"):
            self.healthy(unit)
        code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("warning: TIMERS.json site: its command sends alert-owner key site-down-res", out)
        self.assertIn("warning: TIMERS.json inline: its command sends alert-owner key monday-daily", out)
        for key in ("site-down-res", "monday-*"):
            call("alert", "add", "--desk", str(self.d), "--id", key.strip("*-"), "--app", "x", "--kind",
                 "cron-check", "--watches", "x", "--detector", "desk timer", "--route", f"alert-owner:{key}",
                 "--heartbeat", "none")
        self.assertNotIn("alert-owner key", self.check()[1])


class Master(TimerCase):
    def test_master_rolls_timers_into_data_and_a_line_per_desk(self):
        world = self.fake_hc()
        (world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        hq = self.tmp / "desks" / "hq"
        call("init", str(hq), "--space", "HQ", "--title", "Headquarters")
        registry = hq / "desks.json"
        registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(hq)},
                                                  {"machine": "model-node", "path": str(self.d)}]}))
        (self.d / "TIMERS.json").write_text(json.dumps({"timers": [
            {"name": n, "unit": f"desk-product-planner--{n}", "machine": "model-node", "every": e,
             "on_calendar": c, "quiet_hours": True, "command": ["true"], "added_at": "2026-12-04T00:00:00Z"}
            for n, e, c in (("monday", None, "*-*-* 07:00"), ("review", "7d", None))]}))
        logs = self.d / "logs" / "timers"
        logs.mkdir(parents=True)
        (logs / "monday.last.json").write_text(json.dumps({"started_at": "2026-12-04T15:00:00Z",
                                                           "ended_at": "2026-12-04T15:00:02Z",
                                                           "result": "failed", "exit": 1, "seconds": 2.0}))
        code, _, err = call("master", "--registry", str(registry), "--out", str(hq))
        self.assertEqual(code, 0, err)
        data = json.loads((hq / "data" / "timers.json").read_text())
        rows = {r["name"]: r for r in data["timers"]}
        self.assertEqual(sorted(rows), ["monday", "review"])
        self.assertEqual(rows["monday"]["last"]["result"], "failed")
        self.assertEqual((rows["review"]["schedule"], rows["review"]["last"]), ("every 7d", None))
        section = dict(desk.parse_sections((hq / "MASTER.md").read_text()))["Timers"]
        self.assertIn("- Product / planner: `monday` on *-*-* 07:00, last failed (exit 1) at "
                      "2026-12-04T15:00:02Z; `review` every 7d, last never run", section)
        self.assertIn("timers.json    \"timers\"", (hq / "data" / "README.md").read_text())
        (world / "unreachable").write_text("model-node\n")
        call("master", "--registry", str(registry), "--out", str(hq))
        self.assertTrue(all(r["stale"] for r in json.loads((hq / "data" / "timers.json").read_text())["timers"]))
        self.assertEqual(self.fake.calls, [])


class FailureWatch(TimerCase):
    def test_remote_watch_reports_one_incident_to_lead_hq_and_owner(self):
        world = self.fake_hc()
        machine = "invented-bot"
        term = f"{machine}/t7"
        (world / "ls.json").write_text(json.dumps({"machines": [{"name": machine, "state": "connected"}],
                                                   "terminals": [{"address": term, "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({term: {"role": "lead", "desk": str(self.d)}}))
        desk_dir = self.d
        unit = "remind-calendaring.service"
        state_file = self.tmp / "systemd.json"
        systemctl = self.tmp / "bin" / "systemctl"
        systemctl.write_text(f"#!{sys.executable}\n" + """import json, sys
from pathlib import Path
units = json.loads(Path(__file__).parent.parent.joinpath('systemd.json').read_text())
if sys.argv[2] == 'list-units':
    for unit in units:
        print(unit + ' loaded failed failed')
elif sys.argv[2] == 'show':
    for key, value in units.get(sys.argv[3], {'LoadState': 'not-found'}).items():
        print(f'{key}={value}')
""")
        hq = self.tmp / "hq"
        hq.mkdir()
        registry = self.tmp / "desks.json"
        registry.write_text(json.dumps({"desks": [{"machine": machine, "path": str(desk_dir)}]}))
        state = {"LoadState": "loaded", "ActiveState": "failed", "Result": "exit-code", "ExecMainStatus": "2",
                 "InvocationID": "a" * 32, "WorkingDirectory": str(desk_dir)}
        ok = {"LoadState": "loaded", "ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0",
              "InvocationID": "c" * 32}
        other = self.tmp / "desks" / "invented" / "foreign"
        call("init", str(other), "--space", "Invented", "--title", "foreign")
        foreign = dict(state, WorkingDirectory=str(other))
        units = {unit: state, "desk-product-planner--healthy.service": ok,
                 "remind-other.service": foreign,
                 "desk-product-planner--remind-foreign.service": foreign,
                 "desk-product-planner--remind-foreign.timer": state}
        state_file.write_text(json.dumps(units))
        _, _, _, view = desk.master(registry, hq, "hub-node")
        self.assertFalse(view["asks"])
        now = desk.now_ms()
        for n in range(3):
            if n == 2:
                state.update(InvocationID="b" * 32)
                state_file.write_text(json.dumps(units))
            desk.watch(registry, hq, "hub-node", now=now + n * 900_000)
            count = 1
            status = dict(desk.parse_sections((desk_dir / "STATUS.md").read_text()))["Now"]
            self.assertEqual(status.count("Timer remind-calendaring failed (exit-code, exit 2)"), count, status)
            master = (hq / "MASTER.md").read_text()
            self.assertEqual(master.count("[Timer remind-calendaring failed"), count, master)
            self.assertNotIn("healthy failed", master)
            self.assertNotIn("remind-other failed", master)
            self.assertNotIn("remind-foreign failed", master)
            asks = json.loads((hq / "data" / "asks.json").read_text())["asks"]
            self.assertEqual([(a["question"], a["kind"]) for a in asks],
                             [("Your reminder calendaring failed: exit-code, exit 2", "fyi")] * count)
            sent = [json.loads(line) for line in (world / "sends.jsonl").read_text().splitlines()]
            self.assertEqual([r["target"] for r in sent if "(STATUS ^timer-failed-" in r["text"]], ["t7"] * count)

    def test_streak_evidence_escalation_and_recovery_are_independent_per_unit(self):
        world = self.fake_hc()
        (world / "ls.json").write_text(json.dumps({"terminals": [{"address": "t7", "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({"t7": {"role": "lead", "desk": str(self.d)}}))
        for name in ("monday-intake", "other"):
            self.add("--name", name, "--every", "30m", "--", "false")
            self.healthy(f"desk-product-planner--{name}")
        unit = "desk-product-planner--monday-intake.service"
        state = self.fake.units[unit]
        other = self.fake.units["desk-product-planner--other.service"]
        now = desk.iso_ms("2026-12-10T14:57:00Z")
        minute = 60_000
        ledger = desk.timer_log_dir(self.d) / ".watch-failures.json"

        def watch(minutes):
            desk.watch_timer_failures(self.d, "hub-node", now + minutes * minute)
            return json.loads(ledger.read_text())

        def notices():
            return [json.loads(line)["text"] for line in (world / "sends.jsonl").read_text().splitlines()]

        for n in range(5):
            state.update(ActiveState="failed", Result="exit-code", ExecMainStatus=str(n + 1),
                         InvocationID=f"{n + 1:032x}")
            rows = watch(n * 10)
            [key] = rows
            self.assertEqual(rows[key]["streak"]["count"], n + 1)
        self.assertEqual(rows[key]["streak"]["last_at"], now + 40 * minute)
        self.assertEqual(rows[key]["streak"]["last_reason"], "exit-code, exit 5")
        self.assertEqual(len(notices()), 1)
        other.update(ActiveState="failed", Result="exit-code", ExecMainStatus="1", InvocationID="a" * 32)
        watch(59)
        self.assertEqual(len(notices()), 2)
        watch(60)
        watch(61)
        self.assertEqual(len(notices()), 3)
        self.assertIn("still failing after 60 minutes", notices()[-1])
        self.assertIn(f"^{key}", notices()[-1])

        state.update(ActiveState="activating", Result="success", ExecMainStatus="0", InvocationID="b" * 32)
        watch(65)
        self.assertEqual(len(notices()), 3)
        state.update(ActiveState="inactive")
        watch(70)
        watch(71)
        status = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual(status.find(key)[0], desk.CLOSED)
        self.assertIn("recovered", status.find(key)[4].text)
        self.assertEqual(len(notices()), 4)
        self.assertIn("recovered after 70 minutes", notices()[-1])
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*.md"))), 4)

        state.update(ActiveState="failed", Result="exit-code", ExecMainStatus="1", InvocationID="e" * 32)
        rows = watch(80)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(notices()), 5)
        self.assertNotIn(f"^{key}", notices()[-1])

    def test_upgrade_keeps_the_original_open_incident_even_after_a_duplicate_was_closed(self):
        name = "monday-intake"
        unit = "desk-product-planner--monday-intake.service"
        first = "timer-failed-065f2d2fc2210861f9b8bf03"
        duplicate = "timer-failed-57d16eb48ce24ab77a452526"
        now = desk.iso_ms("2026-12-10T14:59:38Z")
        self.add("--name", name, "--every", "30m", "--", "false")
        self.healthy(unit.removesuffix(".service"))
        ledger = desk.timer_log_dir(self.d) / ".watch-failures.json"
        legacy = {"unit": unit, "name": name, "reason": "exit-code, exit 1", "date": "2026-12-10", "pending": []}
        desk.write_json(ledger, {first: legacy, duplicate: legacy})
        desk.status_add(self.d, "Now", "Original diagnosis and monitoring instructions", item_id=first, now=now)
        desk.status_add(self.d, "Now", "Duplicate failure", item_id=duplicate, now=now + 30 * 60_000)
        desk.status_done(self.d, duplicate, "Duplicate of the original incident", now=now + 30 * 60_000)
        state = self.fake.units[unit]
        state.update(ActiveState="failed", Result="exit-code", ExecMainStatus="1", InvocationID="c" * 32)
        desk.watch_timer_failures(self.d, "hub-node", now + 31 * 60_000)
        rows = json.loads(ledger.read_text())
        self.assertEqual(set(rows), {first, duplicate})
        self.assertEqual(rows[first]["streak"]["first_at"], now)
        self.assertEqual(rows[duplicate], legacy)
        status = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual(status.find(first)[4].text, "Original diagnosis and monitoring instructions")
        self.assertEqual(list((self.d / "OUTBOX").glob("*.md")), [])

        state.update(ActiveState="inactive", Result="success", ExecMainStatus="0", InvocationID="d" * 32)
        desk.watch_timer_failures(self.d, "hub-node", now + 32 * 60_000)
        status = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual(status.find(first)[0], desk.CLOSED)
        self.assertIn("Original diagnosis and monitoring instructions", status.find(first)[4].text)
        self.assertEqual(status.find(duplicate)[0], desk.CLOSED)

    def test_recovery_closes_two_open_legacy_incidents(self):
        self.assert_legacy_recovery(2)

    def test_recovery_closes_one_open_legacy_incident(self):
        self.assert_legacy_recovery(1)

    def test_recovery_closes_three_open_legacy_incidents(self):
        self.assert_legacy_recovery(3)

    def test_recovery_with_no_open_legacy_incidents(self):
        self.assert_legacy_recovery(0)

    def assert_legacy_recovery(self, count):
        world = self.fake_hc()
        (world / "ls.json").write_text(json.dumps({"terminals": [{"address": "t7", "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({"t7": {"role": "lead", "desk": str(self.d)}}))
        name = "monday-intake"
        unit = f"desk-product-planner--{name}.service"
        self.add("--name", name, "--every", "30m", "--", "false")
        self.healthy(unit.removesuffix(".service"))
        now = desk.iso_ms("2026-12-10T14:59:38Z")
        legacy = {"unit": unit, "name": name, "reason": "exit-code, exit 1", "date": "2026-12-10", "pending": []}
        keys = [desk.timer_failure_key(unit, f"{n + 1:032x}") for n in range(count)]
        foreign = desk.timer_failure_key("other.service", "a" * 32)
        desk.status_add(self.d, "Now", "Other timer failure", item_id=foreign, now=now)
        for n, key in enumerate(keys):
            desk.status_add(self.d, "Now", f"Legacy incident {n + 1}", item_id=key, now=now + n * 60_000)
        ledger = desk.timer_log_dir(self.d) / ".watch-failures.json"
        desk.write_json(ledger, {**{key: dict(legacy, pending=[] if key == keys[0] else ["hq", "lead"])
                                   for key in reversed(keys)},
                                 foreign: dict(legacy, unit="other.service", name="other")})
        state = self.fake.units[unit]
        state.update(ActiveState="failed", Result="exit-code", ExecMainStatus="1", InvocationID="e" * 32)
        desk.watch_timer_failures(self.d, "hub-node", now + 180_000)
        state.update(ExecMainStatus="2", InvocationID="f" * 32)
        desk.watch_timer_failures(self.d, "hub-node", now + 240_000)
        rows = desk.read_timer_failure_reports(ledger)
        expected = keys or [desk.timer_failure_key(unit, "e" * 32)]
        self.assertEqual(set(rows), {*expected, foreign})
        self.assertEqual([key for key in rows if "streak" in rows[key]], expected[:1])
        self.assertEqual(rows[expected[0]]["streak"]["last_reason"], "exit-code, exit 2")
        status_path = self.d / "STATUS.md"
        status = desk.parse_status(status_path.read_text())
        self.assertTrue(all(status.find(key)[0] == "Now" for key in expected))

        state.update(ActiveState="inactive", Result="success", ExecMainStatus="0", InvocationID="d" * 32)
        desk.watch_timer_failures(self.d, "hub-node", now + 300_000)
        desk.watch_timer_failures(self.d, "hub-node", now + 360_000)
        status = desk.parse_status(status_path.read_text())
        for key in expected:
            self.assertEqual(status.find(key)[0], desk.CLOSED)
            self.assertIn("recovered after", status.find(key)[4].text)
        self.assertEqual(status.find(foreign)[0], "Now")
        sent = [json.loads(line)["text"] for line in (world / "sends.jsonl").read_text().splitlines()]
        self.assertEqual(sum("recovered" in line for line in sent), 1)
        self.assertEqual(len(sent), 1 if count else 2)
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*.md"))), 1 if count else 2)

    def test_managed_timer_success_between_watches_splits_two_streaks(self):
        self.add("--name", "job", "--every", "30m", "--", "sh", "-c", "test -f ready")
        now = desk.iso_ms("2026-12-10T14:57:00Z")
        with mock.patch.dict(os.environ, INVOCATION_ID="a" * 32):
            self.assertEqual(desk.timer_exec(self.d, "job", now=now, clock=lambda: now / 1000)[0], 1)
        desk.watch_timer_failures(self.d, "hub-node", now)
        (self.d / "ready").touch()
        with mock.patch.dict(os.environ, INVOCATION_ID="b" * 32):
            self.assertEqual(desk.timer_exec(self.d, "job", now=now + 5_000, clock=lambda: (now + 5_000) / 1000)[0], 0)
        self.add("--name", "job", "--every", "30m", "--replace", "--", "false")
        with mock.patch.dict(os.environ, INVOCATION_ID="c" * 32):
            self.assertEqual(desk.timer_exec(self.d, "job", now=now + 10_000, clock=lambda: (now + 10_000) / 1000)[0], 1)
        desk.watch_timer_failures(self.d, "hub-node", now + 15_000)
        status = desk.parse_status((self.d / "STATUS.md").read_text())
        incidents = [(section, item.text) for section, _, _, _, item in status.entries()
                     if (item.id or "").startswith("timer-failed-")]
        self.assertEqual([section for section, _ in incidents], ["Now", desk.CLOSED])
        self.assertIn("recovered", incidents[1][1])

    def test_first_upgraded_watch_preserves_an_intervening_recovery(self):
        self.assert_upgrade_preserves_recovery(already_reported=False)

    def test_first_upgraded_watch_tracks_a_fresh_incident_already_reported(self):
        self.assert_upgrade_preserves_recovery(already_reported=True)

    def assert_upgrade_preserves_recovery(self, *, already_reported):
        unit = "desk-product-planner--monday-intake.service"
        first = "timer-failed-065f2d2fc2210861f9b8bf03"
        now = desk.iso_ms("2026-12-10T14:59:38Z")
        self.add("--name", "monday-intake", "--every", "30m", "--", "false")
        self.healthy(unit.removesuffix(".service"))
        self.fake.units[unit].update(ActiveState="failed", Result="exit-code", ExecMainStatus="1",
                                     InvocationID="c" * 32)
        logs = desk.timer_log_dir(self.d)
        legacy = {"unit": unit, "name": "monday-intake", "reason": "exit-code, exit 1",
                  "date": "2026-12-10", "pending": []}
        current = desk.timer_failure_key(unit, "c" * 32)
        rows = {first: legacy}
        desk.status_add(self.d, "Now", "Original failure", item_id=first, now=now)
        if already_reported:
            rows[current] = legacy
            desk.status_add(self.d, "Now", "Timer monday-intake failed", item_id=current, now=now + 120_000)
        ledger = logs / ".watch-failures.json"
        desk.write_json(ledger, rows)
        desk.write_json(logs / "monday-intake.last.json", {
            "result": "failed", "exit": 1, "invocation_id": "c" * 32, "failures_in_a_row": 1,
            "last_success_at": desk.iso(now + 60_000), "ended_at": desk.iso(now + 120_000),
        })
        desk.watch_timer_failures(self.d, "hub-node", now + 180_000)
        status = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual(status.find(first)[0], desk.CLOSED)
        self.assertIn("recovered after 1 minute.", status.find(first)[4].text)
        new = [item for section, _, _, _, item in status.entries() if section == "Now"]
        self.assertEqual(len(new), 1)
        self.assertIn("Timer monday-intake failed", new[0].text)
        self.assertEqual(new[0].id, current)
        rows = desk.read_timer_failure_reports(ledger)
        self.assertEqual(rows[current]["streak"]["count"], 1)
        self.assertEqual(rows[current]["streak"]["first_at"], now + 120_000)
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*.md"))), 1 if already_reported else 2)

    def test_watch_reports_failed_timer_and_stale_mac_once(self):
        world = self.fake_hc()
        term = "hub-node/t7"
        (world / "ls.json").write_text(json.dumps({"machines": [],
                                                   "terminals": [{"address": term, "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({term: {"role": "lead", "desk": str(self.d)}}))
        self.assertEqual(self.add("--name", "job", "--every", "1d", "--", "false")[0], 0)
        with mock.patch.dict(os.environ, INVOCATION_ID="9" * 32):
            self.assertEqual(call("timer", "exec", "--desk", str(self.d), "job")[0], 1)

        hq = self.tmp / "hq"
        hq.mkdir()
        registry = self.tmp / "desks.json"
        registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.d)}]}))
        now = desk.now_ms()
        filed = now - (desk.MAC_PULL_LEASE_H + 1) * 3_600_000
        source = f"hub-node:{self.d}/OUTBOX/mac.md"
        fields = {"from": "planner", "title": "Read fixture", "mac_kind": "research"}
        self.assertIsNone(desk.mac_intake(hq, fields, "Check the fixture.", source, filed))
        rid = desk.mac_id(source)
        with desk.mac_locked(hq) as folder:
            path = folder / f"{rid}.json"
            rec = json.loads(path.read_text())
            rec.update(status="pulled", pulled=desk.iso(filed))
            desk.write_json(path, rec)

        for at in (now, now + 120_000):
            desk.watch(registry, hq, "hub-node", now=at)
        sent = [json.loads(line) for line in (world / "sends.jsonl").read_text().splitlines()]
        stale_notices = [notice for notice in sent if f"Mac request {rid} rev 1 is stale." in notice["text"]]
        self.assertEqual([notice["target"] for notice in stale_notices], ["t7"])
        status = dict(desk.parse_sections((self.d / "STATUS.md").read_text()))["Now"]
        self.assertEqual(status.count("Timer job failed (exit 1)"), 1)
        self.assertEqual((hq / "MASTER.md").read_text().count("[Timer job failed"), 1)

    def test_lead_delivery_is_retried_after_the_service_recovers(self):
        world = self.fake_hc()
        (world / "ls.json").write_text(json.dumps({"terminals": [{"address": "t7", "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({"t7": {"role": "lead", "desk": str(self.d)}}))
        self.add("--name", "job", "--every", "1d", "--", "true")
        self.healthy("desk-product-planner--job")
        state = self.fake.units["desk-product-planner--job.service"]
        state.update(ExecMainStatus="9", InvocationID="d" * 32)
        (world / "refuse_send").write_text("busy")
        now = desk.now_ms()
        self.assertTrue(any("could not report to lead" in l for l in desk.watch_timer_failures(self.d, "hub-node", now)))

        world.rename(self.tmp / "first-hc-world")
        world = self.fake_hc()
        (world / "ls.json").write_text(json.dumps({"terminals": [{"address": "t7", "state": "live"}]}))
        (world / "labels.json").write_text(json.dumps({"t7": {"role": "lead", "desk": str(self.d)}}))
        state.update(ExecMainStatus="0", InvocationID="e" * 32)
        self.assertTrue(any("reported to lead" in l for l in desk.watch_timer_failures(self.d, "hub-node", now + 86_400_000)))
        self.assertEqual(desk.watch_timer_failures(self.d, "hub-node", now + 86_400_001), [])
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*.md"))), 2)
        sent = (world / "sends.jsonl").read_text().splitlines()
        self.assertEqual(len(sent), 2)
        self.assertIn("recovered", sent[-1])

    def test_scheduled_reminder_can_use_the_same_base_key_after_it_closes(self):
        os.chdir(self.d)
        base = self.d / "ASKS" / "calendaring.json"
        base.parent.mkdir(exist_ok=True)
        base.write_text(json.dumps({"key": "calendaring", "state": "closed", "closed_at": "2026-12-01T00:00:00Z"}))
        code, _, err = call("ask", "--key", "calendaring", "--fyi", stdin="Calendaring reminder")
        self.assertEqual(code, 2)
        self.assertIn("ask `calendaring` was closed", err)
        self.assertIn("Use a new key with --key", err)
        self.add("--name", "remind-calendaring", "--every", "1d", "--", "sh", "-c",
                 'echo "Calendaring reminder" | "$1" "$2" ask --fyi --key calendaring',
                 "reminder", sys.executable, str(Path(desk.__file__)))
        for invocation in ("a" * 32, "b" * 32):
            with mock.patch.dict(os.environ, INVOCATION_ID=invocation):
                self.assertEqual(call("timer", "exec", "--desk", str(self.d), "remind-calendaring")[0], 0)
        asks = [json.loads(p.read_text()) for p in base.parent.glob("calendaring-*.json")]
        self.assertEqual(len(asks), 2)
        self.assertTrue(all(a["state"] == "open" and a["question"] == "Calendaring reminder" for a in asks))
        self.assertEqual(json.loads(base.read_text())["state"], "closed")

    def test_an_unloaded_service_can_report_its_recorded_systemd_invocation(self):
        self.add("--name", "job", "--every", "1d", "--", "false")
        with mock.patch.dict(os.environ, INVOCATION_ID="9" * 32):
            self.assertEqual(call("timer", "exec", "--desk", str(self.d), "job")[0], 1)
        now = desk.now_ms()
        desk.watch_timer_failures(self.d, "hub-node", now)
        desk.watch_timer_failures(self.d, "hub-node", now + 120_000)
        [handup] = (self.d / "OUTBOX").glob("*.md")
        self.assertIn("Timer job failed (exit 1)", handup.read_text())
        self.assertEqual(list((self.d / "ASKS").glob("*.json")), [])

    def test_standalone_systemd_service_can_request_a_per_firing_key(self):
        os.chdir(self.d)
        with mock.patch.dict(os.environ, INVOCATION_ID="a" * 32):
            args = ("ask", "--key", "buy-tickets", "--fyi", "--per-firing")
            for _ in range(2):
                self.assertEqual(call(*args, stdin="Buy tickets")[0], 0)
        with mock.patch.dict(os.environ, INVOCATION_ID="b" * 32):
            self.assertEqual(call(*args, stdin="Buy tickets")[0], 0)
        self.assertEqual(len(list((self.d / "ASKS").glob("buy-tickets-*.json"))), 2)


    def test_malformed_failure_records_do_not_stop_delivery(self):
        rng = random.Random(20261208)
        ledger = desk.timer_log_dir(self.d) / ".watch-failures.json"
        ledger.parent.mkdir(parents=True)
        validity = {"unit": "desk-product-planner--job.service", "name": "job",
                    "reason": "exit-code, exit 2", "date": "2026-12-08", "pending": []}
        good_key = "timer-failed-" + "a" * 24
        bad_values = (None, True, 6, {}, [["lead"]], "unexpected\ntext")
        rows = {good_key: validity}
        for n in range(100):
            field = rng.choice(list(validity))
            rows[f"timer-failed-{n:024x}"] = dict(validity, **{field: rng.choice(bad_values)})
        streak = {"first_at": 100, "last_at": 200, "count": 2, "invocation": "b" * 32,
                  "last_reason": "exit 1", "escalation": {"at": 300, "pending": ["hq"]}}
        invalid_streak_values = (None, True, -1, {}, [["lead"]], "unexpected\ntext")
        for n in range(100, 200):
            field = rng.choice(list(streak))
            malformed = dict(streak, **{field: rng.choice(invalid_streak_values)})
            rows[f"timer-failed-{n:024x}"] = dict(validity, streak=malformed)
        ledger.write_text(json.dumps(rows))
        self.assertEqual(desk.read_timer_failure_reports(ledger), {good_key: validity})
        self.add("--name", "job", "--every", "1d", "--", "true")
        self.healthy("desk-product-planner--job")
        state = self.fake.units["desk-product-planner--job.service"]
        state.update(Result="exit-code", ExecMainStatus="2", InvocationID="b" * 32)
        desk.watch_timer_failures(self.d, "hub-node", desk.now_ms())
        self.assertEqual(len(list((self.d / "OUTBOX").glob("*.md"))), 1)
