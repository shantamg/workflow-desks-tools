# Review source
'test uptime'
import http.server
import json
import os
import sys
import threading
import time

from test_desk import call, desk
from test_timers import TimerCase

HOUR = 3_600_000
T0 = 1_796_000_000_000


class Site:


    def __init__(self):
        self.status, self.body, self.hits = 200, b"<title>Reservations</title> ok", 0
        self.queue = []
        self.paths = {}
        self.delay, self.location = 0, None
        self.drip = 0
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.hits += 1
                time.sleep(site.delay)
                status, body = site.paths.get(self.path.split("?")[0], (site.status, site.body))
                status = site.queue.pop(0) if site.queue else status
                self.send_response(status)
                if site.location and 300 <= status < 400:
                    self.send_header("Location", site.location)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    for i in range(len(body)) if site.drip else [None]:
                        self.wfile.write(body if i is None else body[i:i + 1])
                        self.wfile.flush()
                        time.sleep(site.drip)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.url = self.base + "/health"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class UptimeCase(TimerCase):
    def setUp(self):
        super().setUp()
        self.site = Site()
        self.addCleanup(self.site.close)
        os.environ.pop("HC_TERMINAL_ID", None)

    def up(self, *argv, d=None):
        return call("uptime", *argv[:1], "--desk", str(d or self.d), *argv[1:])

    def check(self, name, at, d=None):
        return desk.uptime_check(d or self.d, name, now=at)

    def asks(self, d=None):
        folder = (d or self.d) / "ASKS"
        return {p.stem: json.loads(p.read_text()) for p in folder.glob("*.json")} if folder.is_dir() else {}

    def open_asks(self, d=None):
        return {k: a for k, a in self.asks(d).items() if a["state"] == "open"}

    def other_desk(self):
        d = self.tmp / "desks" / "demo" / "reservations"
        call("init", str(d), "--space", "DEMO", "--title", "reservations")
        return d


class Add(UptimeCase):
    def test_add_records_the_check_its_timer_and_its_alert_source(self):
        code, out, err = self.up("add", "--name", "product", "--url", self.site.url, "--expect-text", "ok",
                                 "--failures", "2", "--every", "1m", "--app", "Product production")
        self.assertEqual(code, 0, err)
        [c] = json.loads((self.d / "UPTIME.json").read_text())["checks"]
        self.assertEqual((c["name"], c["app"], c["failures"], c["every"]), ("product", "Product production", 2, "1m"))
        [t] = c["targets"]
        self.assertEqual((t["url"], t["expect_text"], t["expect_status"]), (self.site.url, ["ok"], 200))
        [t] = self.timers()
        unit = "desk-product-planner--uptime-product"
        self.assertEqual((t["name"], t["every"], t["command"], t["quiet_hours"]),
                         ("uptime-product", "1m", ["desk", "uptime", "check", "product"], False))
        self.assertTrue((self.units / f"{unit}.timer").is_file())
        text = (self.d / "ALERTS.json").read_text()
        self.assertEqual(desk.parse_alerts(text)[1], [])
        [a] = json.loads(text)["sources"]
        self.assertEqual((a["id"], a["app"], a["kind"], a["route"], a["quiet_hours"], a["heartbeat"],
                          a["interval_minutes"], a["machine"]),
                         ("uptime-product", "Product production", "uptime", "desk-ask", "break",
                          f"timer:{unit}.timer", 1, "hub-node"))
        self.assertIn(self.site.url, a["watches"])
        self.assertIn("down after 2 failed runs", a["watches"])

    def test_defaults_are_every_5m_and_3_failures(self):
        self.assertEqual(self.up("add", "--name", "site", "--url", self.site.url)[0], 0)
        [c] = desk.read_uptime(self.d)
        self.assertEqual((c["every"], c["failures"], c["timeout"], c["retries"], c["follow_redirects"], c["app"]),
                         ("5m", 3, 10.0, 0, True, "site"))
        [t] = c["targets"]
        self.assertEqual((t["expect_status"], t["expect_text"], t["expect_json"], t["expect_regex"]),
                         (200, [], [], []))

    def test_bad_arguments_are_refused_and_write_nothing(self):
        for argv, why in (
                (["--url", "ftp://x/"], "not an http(s) URL"),
                (["--url", "notaurl"], "not an http(s) URL"),
                (["--url", self.site.url, "--expect-text", "a", "--expect-json", "k=v"], "not both"),
                (["--url", self.site.url, "--expect-json", "novalue"], "KEY=VALUE"),
                (["--url", self.site.url, "--failures", "0"], "1 to 100"),
                (["--url", self.site.url, "--every", "5s"], "not like")):
            code, _out, err = self.up("add", "--name", "x", *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(why, err)
        code, _out, err = self.up("add", "--name", "a" * 34, "--url", self.site.url)
        self.assertIn("at most 33", err)
        self.assertFalse((self.d / "UPTIME.json").exists())
        self.assertFalse((self.d / "TIMERS.json").exists())

    def test_a_second_add_needs_replace_which_keeps_retired_routes(self):
        self.up("add", "--name", "resv", "--url", self.site.url)
        code, _out, err = self.up("add", "--name", "resv", "--url", self.site.url)
        self.assertIn("--replace", err)
        until = desk.iso(desk.now_ms() - 60_000)
        self.assertEqual(call("alert", "retire-route", "--desk", str(self.d), "uptime-resv",
                              "alert-owner:site-down-reservations", "--until", until)[0], 0)
        code, _out, err = self.up("add", "--name", "resv", "--url", self.site.url, "--every", "1m", "--replace")
        self.assertEqual(code, 0, err)
        [a] = json.loads((self.d / "ALERTS.json").read_text())["sources"]
        self.assertEqual(a["interval_minutes"], 1)
        self.assertEqual(a["retired_routes"], [{"route": "alert-owner:site-down-reservations", "until": until}])
        self.assertEqual(len(self.timers()), 1)


class Outage(UptimeCase):
    def setUp(self):
        super().setUp()
        self.up("add", "--name", "product", "--url", self.site.url, "--expect-text", "ok", "--failures", "2")

    def test_one_p1_ask_per_outage_withdrawn_on_recovery(self):
        self.site.status = 503
        code, lines = self.check("product", T0)
        self.assertEqual(code, 0)
        self.assertIn("failure 1/2, not yet an outage: HTTP 503", lines[0])
        self.assertEqual(self.asks(), {})
        code, lines = self.check("product", T0 + 60_000)
        self.assertEqual(code, 0, lines)
        [(key, ask)] = self.open_asks().items()
        stamp = desk.dt.datetime.fromtimestamp((T0 + 60_000) / 1000, desk.dt.timezone.utc)
        self.assertEqual(key, "product-" + stamp.strftime("%Y%m%dt%H%M%Sz"))
        self.assertEqual(key, key.lower())
        self.assertEqual(ask["priority"], 1)
        self.assertEqual(ask["urgent"]["reason"], "down")
        self.assertIn(self.site.url, ask["urgent"]["why"])
        self.assertTrue(ask["question"].startswith("product is down\n"))
        self.assertIn(key, (self.d / "STATUS.md").read_text())
        for i in range(2, 5):
            self.assertEqual(self.check("product", T0 + i * 60_000)[0], 0)
        self.assertEqual(list(self.asks()), [key])
        self.site.status = 200
        code, lines = self.check("product", T0 + 10 * 60_000)
        self.assertEqual(code, 0, lines)
        self.assertIn("RECOVERED", lines[0])
        self.assertEqual(self.asks()[key]["state"], "withdrawn")
        self.assertNotIn(key, (self.d / "STATUS.md").read_text())
        state = json.loads((self.d / "logs/uptime/product.json").read_text())
        self.assertEqual((state["down"], state["key"], state["consecutive_failures"]), (False, None, 0))

        self.site.status = 500
        self.check("product", T0 + HOUR)
        self.check("product", T0 + HOUR + 60_000)
        [new] = self.open_asks()
        self.assertNotEqual(new, key)
        self.assertEqual(len(self.asks()), 2)

    def test_one_failure_then_a_pass_sends_nothing(self):
        self.site.status = 502
        self.check("product", T0)
        self.site.status = 200
        self.check("product", T0 + 60_000)
        self.site.status = 502
        self.check("product", T0 + 120_000)
        self.assertEqual(self.asks(), {})

    def test_missing_text_and_no_answer_are_failures(self):
        self.site.body = b"maintenance"
        self.assertIn("HTTP 200 without 'ok'", self.check("product", T0)[1][0])
        self.site.close()
        self.assertIn("connection failed", self.check("product", T0 + 60_000)[1][0])
        self.assertEqual(len(self.open_asks()), 1)

    def test_an_ask_withdrawn_by_hand_mid_outage_is_raised_again(self):
        self.site.status = 503
        self.check("product", T0)
        self.check("product", T0 + 60_000)
        [key] = self.open_asks()
        self.cd(self.d)
        self.assertEqual(call("ask", "--withdraw", key, "--reason", "by hand")[0], 0)
        self.check("product", T0 + 120_000)
        [again] = self.open_asks()
        self.assertNotEqual(again, key)

    def test_an_answered_ask_is_not_raised_again_while_down(self):
        self.site.status = 503
        self.check("product", T0)
        self.check("product", T0 + 60_000)
        [key] = self.open_asks()
        path = self.d / "ASKS" / f"{key}.json"
        ask = json.loads(path.read_text())
        ask.update(state="closed", answer="OK, looking")
        path.write_text(json.dumps(ask))
        self.check("product", T0 + 120_000)
        self.assertEqual(list(self.asks()), [key])
        self.site.status = 200
        code, lines = self.check("product", T0 + 180_000)
        self.assertEqual(code, 0)
        self.assertIn("is closed; nothing to withdraw", "\n".join(lines))

    def test_an_ask_that_cannot_be_written_fails_the_run_and_is_tried_again(self):
        self.site.status = 503
        self.check("product", T0)
        status = (self.d / "STATUS.md").read_text()
        (self.d / "STATUS.md").rename(self.d / "STATUS.md.away")
        code, lines = self.check("product", T0 + 60_000)
        self.assertEqual(code, 1)
        self.assertIn("the next run tries again", lines[-1])
        self.assertEqual(self.asks(), {})
        (self.d / "STATUS.md").write_text(status)
        self.assertEqual(self.check("product", T0 + 120_000)[0], 0)
        self.assertEqual(len(self.open_asks()), 1)


class Expect(UptimeCase):
    def test_expect_json(self):
        self.up("add", "--name", "api", "--url", self.site.url, "--expect-json", "status=ready",
                "--expect-json", "db=ok", "--failures", "1")
        self.site.body = b'{"status": "ready", "db": "ok"}'
        self.assertEqual(self.check("api", T0)[1], ["api: up: " + self.site.url])
        self.site.body = b'{"status": "draining", "db": "ok"}'
        self.assertIn("status='draining', expected 'ready'", self.check("api", T0 + 1)[1][0])
        self.site.body = b"<html>"
        self.assertIn("not JSON", self.check("api", T0 + 2)[1][0])

    def test_every_expect_text_must_be_there(self):
        self.up("add", "--name", "ready", "--url", self.site.url, "--expect-text", '"db":"ok"',
                "--expect-text", '"migrations":"ok"')
        self.site.body = b'{"db":"ok","migrations":"ok"}'
        self.assertEqual(self.check("ready", T0)[1], ["ready: up: " + self.site.url])
        self.site.body = b'{"db":"ok","migrations":"pending"}'
        self.assertIn('without \'"migrations":"ok"\'', self.check("ready", T0 + 1)[1][0])


class Dedupe(UptimeCase):
    def setUp(self):
        super().setUp()
        self.d2 = self.other_desk()
        self.up("add", "--name", "api", "--url", self.site.url, "--failures", "2")
        self.up("add", "--name", "sample-api", "--url", self.site.url, "--failures", "2", d=self.d2)

    def down(self, at):
        for i, d in enumerate((self.d, self.d2, self.d, self.d2)):
            self.check("api" if d == self.d else "sample-api", at + i, d=d)

    def test_the_same_url_on_two_desks_pages_once(self):
        self.site.status = 503
        self.down(T0)
        [key] = self.open_asks()
        self.assertEqual(self.asks(self.d2), {})
        state = json.loads((self.d2 / "logs/uptime/sample-api.json").read_text())
        self.assertEqual(state["covered_by"], {"desk": str(self.d), "check": "api", "key": key})
        self.assertIn("covered by", "\n".join(desk.uptime_list_lines(self.d2)))
        self.site.status = 200
        self.check("sample-api", T0 + 60_000, d=self.d2)
        self.check("api", T0 + 60_001)
        self.assertEqual(self.asks()[key]["state"], "withdrawn")
        self.assertEqual(self.asks(self.d2), {})
        state = json.loads((self.d2 / "logs/uptime/sample-api.json").read_text())
        self.assertEqual((state["down"], state["covered_by"]), (False, None))

    def test_a_desk_takes_over_when_the_covering_check_is_removed(self):
        self.site.status = 503
        self.down(T0)
        [key] = self.open_asks()
        code, out, err = self.up("remove", "api")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asks()[key]["state"], "withdrawn")
        self.check("sample-api", T0 + 60_000, d=self.d2)
        [mine] = self.open_asks(self.d2)
        self.assertTrue(mine.startswith("sample-api-"))
        self.site.status = 200
        self.check("sample-api", T0 + 120_000, d=self.d2)
        self.assertEqual(self.open_asks(self.d2), {})

    def test_a_different_url_is_not_deduplicated(self):
        self.up("add", "--name", "other", "--url", self.site.url + "?x", "--failures", "1", d=self.d2)
        self.site.status = 503
        self.check("api", T0)
        self.check("api", T0 + 1)
        self.check("other", T0 + 2, d=self.d2)
        self.assertEqual(len(self.open_asks()), 1)
        self.assertEqual(len(self.open_asks(self.d2)), 1)


class ListRemove(UptimeCase):
    def test_list_shows_each_check_and_its_state(self):
        self.assertIn("no uptime checks", self.up("list")[1])
        self.up("add", "--name", "web", "--url", self.site.url, "--expect-text", "ok", "--failures", "1")
        self.assertIn("never run", self.up("list")[1])
        self.site.status = 500
        self.check("web", T0)
        out = self.up("list")[1]
        self.assertIn(f"web: {self.site.url} text 'ok', every 5m, down after 1; DOWN since", out)
        [key] = self.open_asks()
        self.assertIn(f"ask `{key}`", out)
        data = json.loads(self.up("list", "--json")[1])
        self.assertEqual(data["checks"][0]["state"]["key"], key)

    def test_remove_withdraws_and_takes_out_timer_entry_and_source(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status = 500
        self.check("web", T0)
        [key] = self.open_asks()
        code, out, err = self.up("remove", "web")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asks()[key]["state"], "withdrawn")
        self.assertEqual(self.timers(), [])
        self.assertFalse((self.units / "desk-product-planner--uptime-web.timer").exists())
        self.assertEqual(desk.read_uptime(self.d), [])
        self.assertEqual(json.loads((self.d / "ALERTS.json").read_text())["sources"], [])
        self.assertTrue((self.d / "logs/uptime/web.json").is_file())
        self.assertIn("no uptime check", self.up("remove", "web")[2])


class TimerRun(UptimeCase):
    def test_the_timer_runs_the_check_through_desk_on_path(self):
        shim = self.tmp / "bin" / "desk"
        shim.write_text(f"#!/bin/sh\nexec {sys.executable} {desk.__file__} \"$@\"\n")
        shim.chmod(0o755)
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "xdg-state")
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        code, out, err = call("timer", "run", "--desk", str(self.d), "uptime-web")
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"web: up: {self.site.url}", out)
        self.assertEqual(self.site.hits, 1)
        self.site.status = 503
        self.assertEqual(call("timer", "run", "--desk", str(self.d), "uptime-web")[0], 0)
        [ask] = self.open_asks().values()
        self.assertEqual(ask["priority"], 1)


class Check(UptimeCase):
    def test_desk_check_finds_nothing_wrong_with_a_check(self):
        self.up("add", "--name", "web", "--url", self.site.url)
        self.healthy("desk-product-planner--uptime-web")

        (self.tmp / "bin" / "systemctl").write_text(f"#!/bin/sh\necho @{int(desk.time.time())}\n")
        code, out, err = call("check", str(self.d))
        self.assertNotIn("uptime", out + err)

    def test_a_check_run_from_an_agent_terminal_files_the_ask_for_no_terminal(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status = 500
        desk.uptime_check(self.d, "web", now=T0, env={**os.environ, "HC_TERMINAL_ID": "t99"})
        [ask] = self.open_asks().values()
        self.assertIsNone(ask["asked_by"]["terminal"])
        self.assertIn("(no terminal)", ask["asked_by"]["label"])


class CrashSafe(UptimeCase):


    def setUp(self):
        super().setUp()
        self.up("add", "--name", "product", "--url", self.site.url, "--failures", "2")
        self.site.status = 503
        self.check("product", T0)
        real = desk.write_json

        def killed(path, data):
            if str(path).endswith("logs/uptime/product.json"):
                raise KeyboardInterrupt("killed before the state was saved")
            return real(path, data)

        desk.write_json = killed
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.check("product", T0 + 60_000)
        finally:
            desk.write_json = real
        [self.key] = self.open_asks()

    def assert_one_ask_then_withdrawn(self):
        code, lines = self.check("product", T0 + 120_000)
        self.assertEqual(code, 0, lines)
        self.assertIn(f"adopted `{self.key}`", "\n".join(lines))
        self.check("product", T0 + 180_000)
        self.assertEqual(list(self.asks()), [self.key])
        self.site.status = 200
        self.check("product", T0 + 240_000)
        self.assertEqual(self.asks()[self.key]["state"], "withdrawn")

    def test_the_next_run_adopts_the_ask_named_by_the_record(self):
        self.assert_one_ask_then_withdrawn()

    def test_the_next_run_adopts_the_ask_from_its_key_without_the_record(self):
        for p in (desk.STATE_DIR / "uptime").glob("*.json"):
            p.unlink()
        self.assert_one_ask_then_withdrawn()

    def test_recovery_withdraws_the_ask_of_the_killed_run(self):
        self.site.status = 200
        self.check("product", T0 + 120_000)
        self.assertEqual(self.asks()[self.key]["state"], "withdrawn")


class StatusLineRepair(UptimeCase):


    def setUp(self):
        super().setUp()
        self.up("add", "--name", "product", "--url", self.site.url, "--failures", "1")
        self.site.status = 503
        real = desk.status_update

        def locked(folder, change, *a, **k):
            raise desk.DeskError("STATUS.md is locked")

        desk.status_update = locked
        try:
            code, lines = self.check("product", T0)
        finally:
            desk.status_update = real
        self.assertEqual(code, 1, lines)
        [self.key] = self.open_asks()
        self.assertNotIn(self.key, (self.d / "STATUS.md").read_text())

    def test_the_next_run_adopts_the_ask_and_adds_its_status_line(self):
        code, lines = self.check("product", T0 + 60_000)
        self.assertEqual(code, 0, lines)
        self.assertIn(f"adopted `{self.key}`", "\n".join(lines))
        self.assertIn(self.key, (self.d / "STATUS.md").read_text())
        self.assertEqual(list(self.asks()), [self.key])

    def test_a_run_with_the_key_in_its_state_adds_the_line_too(self):
        self.check("product", T0 + 60_000)
        text = (self.d / "STATUS.md").read_text()
        (self.d / "STATUS.md").write_text("\n".join(l for l in text.splitlines() if self.key not in l) + "\n")
        code, lines = self.check("product", T0 + 120_000)
        self.assertEqual(code, 0, lines)
        self.assertNotIn("adopted", "\n".join(lines))
        self.assertIn(self.key, (self.d / "STATUS.md").read_text())

    def test_a_run_that_lost_its_state_adds_the_line_before_the_outage_counts_again(self):
        (self.d / "logs/uptime/product.json").unlink()
        self.up("add", "--name", "product", "--url", self.site.url, "--failures", "3", "--replace")
        code, lines = self.check("product", T0 + 60_000)
        self.assertEqual(code, 0, lines)
        self.assertIn("failure 1/3", "\n".join(lines))
        self.assertIn(self.key, (self.d / "STATUS.md").read_text())

    def test_a_listed_ask_is_left_as_it_is(self):
        self.check("product", T0 + 60_000)
        before = ((self.d / "STATUS.md").read_text(), self.asks())
        self.check("product", T0 + 120_000)
        self.assertEqual(((self.d / "STATUS.md").read_text(), self.asks()), before)


class AppRunbook(UptimeCase):
    def test_the_ask_names_the_app_since_when_the_error_the_desk_and_the_runbook(self):
        code, _out, err = self.up("add", "--name", "resv", "--url", self.site.url, "--failures", "1",
                                  "--app", "Reservations site", "--runbook", "docs/RUNBOOK.md#site-down")
        self.assertEqual(code, 0, err)
        [c] = json.loads((self.d / "UPTIME.json").read_text())["checks"]
        self.assertEqual((c["app"], c["runbook"]), ("Reservations site", "docs/RUNBOOK.md#site-down"))
        self.site.status = 503
        self.check("resv", T0)
        [ask] = self.open_asks().values()
        q = ask["question"]
        self.assertTrue(q.startswith("Reservations site is down\n"), q)
        self.assertIn(f"Reservations site ({self.site.url})", q)
        self.assertIn("since 2026-11-29 16:53 PST (2026-11-30 00:53 UTC) (1 failed check in a row).", q)
        self.assertIn("Last error: HTTP 503", q)
        self.assertIn(desk.desk_label((self.d / "DESK.md").read_text(), self.d) + f" ({self.d}) owns", q)
        self.assertIn("Runbook: docs/RUNBOOK.md#site-down", q)
        self.assertIn("(Reservations site)", self.up("list")[1])


class AlertFirst(UptimeCase):
    def test_nothing_is_written_when_the_alert_source_cannot_be_registered(self):
        real = desk.alert_add

        def refuse(*a, **k):
            raise desk.DeskError("not added: ALERTS.json is locked")

        desk.alert_add = refuse
        try:
            code, _out, err = self.up("add", "--name", "web", "--url", self.site.url)
        finally:
            desk.alert_add = real
        self.assertNotEqual(code, 0)
        self.assertIn("not added", err)
        self.assertFalse((self.d / "TIMERS.json").exists())
        self.assertFalse((self.units / "desk-product-planner--uptime-web.timer").exists())
        self.assertFalse((self.d / "UPTIME.json").exists())
        self.assertEqual(self.up("add", "--name", "web", "--url", self.site.url)[0], 0)


class NormalisedDedupe(UptimeCase):
    def test_case_and_trailing_slash_do_not_split_the_dedupe(self):
        d2 = self.other_desk()
        variant = self.site.url.replace("http://", "HTTP://") + "/"
        self.assertEqual(desk.uptime_record_path(self.site.url), desk.uptime_record_path(variant))
        self.assertEqual(desk.uptime_record_path("https://Example.COM:443/a/"),
                         desk.uptime_record_path("https://example.com/a"))
        self.assertNotEqual(desk.uptime_record_path("https://example.com/a"),
                            desk.uptime_record_path("https://example.com/A"))
        self.up("add", "--name", "api", "--url", self.site.url, "--failures", "1")
        self.up("add", "--name", "api", "--url", variant, "--failures", "1", d=d2)
        self.site.status = 503
        self.check("api", T0)
        self.check("api", T0 + 1, d=d2)
        self.assertEqual(len(self.open_asks()), 1)
        self.assertEqual(self.asks(d2), {})


class Options(UptimeCase):
    def add(self, name, *argv):
        code, _out, err = self.up("add", "--name", name, "--failures", "1", *argv)
        self.assertEqual(code, 0, err)

    def test_retries_within_one_run(self):
        self.add("resv", "--url", self.site.url, "--retries", "2", "--retry-delay", "0.01")
        self.site.queue = [503, 503]
        self.assertEqual(self.check("resv", T0)[1], ["resv: up: " + self.site.url])
        self.assertEqual(self.site.hits, 3)
        self.site.queue = [503, 503, 503]
        self.check("resv", T0 + 60_000)
        self.assertEqual(self.site.hits, 6)
        [ask] = self.open_asks().values()
        self.assertIn("(1 failed check in a row, each 3 tries).", ask["question"])
        self.assertIn("3 tries 0.01 s apart", json.loads((self.d / "ALERTS.json").read_text())["sources"][0]["watches"])

    def test_timeout(self):
        self.add("slow", "--url", self.site.url, "--timeout", "0.2")
        self.site.delay = 0.6
        self.assertIn("timeout after 0.2s", self.check("slow", T0)[1][0])

    def test_expect_status(self):
        self.add("gate", "--url", self.site.url, "--expect-status", "401")
        self.site.status = 401
        self.assertEqual(self.check("gate", T0)[1], ["gate: up: " + self.site.url])
        self.site.status = 200
        self.assertIn("HTTP 200, expected 401", self.check("gate", T0 + 1)[1][0])

    def test_redirects_are_followed_unless_no_follow_redirects(self):
        self.site.paths = {"/health": (302, b"")}
        self.site.location = "/ok"
        self.add("follow", "--url", self.site.url, "--expect-text", "ok")
        self.add("stay", "--url", self.site.url, "--no-follow-redirects", "--expect-status", "302")
        self.add("strict", "--url", self.site.url + "?s", "--no-follow-redirects")
        self.assertEqual(self.check("follow", T0)[1], ["follow: up: " + self.site.url])
        self.assertEqual(self.check("stay", T0)[1], ["stay: up: " + self.site.url])
        self.assertIn("HTTP 302", self.check("strict", T0)[1][0])

    def test_expect_regex_is_case_insensitive(self):
        self.add("web", "--url", self.site.url, "--expect-regex", "<title>[^<]*sample")
        self.site.body = b"<html><TITLE>SAMPLE AI</TITLE>"
        self.assertEqual(self.check("web", T0)[1], ["web: up: " + self.site.url])
        self.site.body = b"<title>Error</title> sample"
        self.assertIn("without a match of /<title>[^<]*sample/i", self.check("web", T0 + 1)[1][0])
        code, _out, err = self.up("add", "--name", "bad", "--url", self.site.url, "--expect-regex", "(")
        self.assertIn("not a regular expression", err)

    def test_the_sample_title_regex_on_the_shapes_of_its_page(self):
        self.add("web", "--url", self.site.url, "--expect-regex", r"<title[^>]*>\s*Sample\s*</title>")
        for n, page in enumerate([b"<!DOCTYPE html><html><head><title>Sample</title></head>",
                                  b'<head><meta charset="utf-8"><title data-next-head="">\n  Sample </title>',
                                  b"<HTML><TITLE>SAMPLE</TITLE>"]):
            self.site.body = page
            self.assertEqual(self.check("web", T0 + n)[1], ["web: up: " + self.site.url], page)
        for n, page in enumerate([b"<title>Sample is down</title>", b"<title>502 Bad Gateway</title>",
                                  b"<title>Samplex</title>"]):
            self.site.body = page
            self.assertIn("without a match", self.check("web", T0 + 10 + n)[1][0], page)

    def test_a_posix_class_is_refused(self):
        code, _out, err = self.up("add", "--name", "web", "--url", self.site.url,
                                  "--expect-regex", "<title[^>]*>[[:space:]]*Sample[[:space:]]*</title>")
        self.assertNotEqual(code, 0)
        self.assertIn("POSIX class", err)

    def test_an_expectation_goes_after_its_url(self):
        code, _out, err = call("uptime", "add", "--desk", str(self.d), "--name", "x", "--expect-text", "a",
                               "--url", self.site.url)
        self.assertEqual(code, 2)
        self.assertIn("goes after the --url", err)

    def test_several_urls_are_one_check_and_one_outage(self):
        site, ready = self.site.url, self.site.base + "/ready"
        self.add("product", "--url", site, "--expect-text", "<title>Product</title>",
                 "--url", ready, "--expect-text", '"db":"ok"', "--expect-text", '"migrations":"ok"')
        [c] = desk.read_uptime(self.d)
        self.assertEqual([(t["url"], t["expect_text"]) for t in c["targets"]],
                         [(site, ["<title>Product</title>"]), (ready, ['"db":"ok"', '"migrations":"ok"'])])
        self.site.paths = {"/health": (200, b"<title>Product</title>"), "/ready": (200, b'{"db":"ok","migrations":"ok"}')}
        self.assertEqual(self.check("product", T0)[1], [f"product: up: {site}, {ready}"])
        self.site.paths = {"/health": (503, b""), "/ready": (503, b"")}
        code, lines = self.check("product", T0 + 60_000)
        self.assertIn(f"{site}: HTTP 503; {ready}: HTTP 503", lines[0])
        [key] = self.open_asks()
        self.site.paths["/health"] = (200, b"<title>Product</title>")
        self.check("product", T0 + 120_000)
        self.assertEqual(list(self.asks()), [key])
        self.site.paths["/ready"] = (200, b'{"db":"ok","migrations":"ok"}')
        self.check("product", T0 + 180_000)
        self.assertEqual(self.asks()[key]["state"], "withdrawn")


class RemoveRace(UptimeCase):
    def test_remove_stops_the_timer_before_it_withdraws(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status = 500
        self.check("web", T0)
        [key] = self.open_asks()
        real = desk.ask_withdraw

        def crash(*a, **k):
            raise KeyboardInterrupt("killed between stopping the timer and withdrawing")

        desk.ask_withdraw = crash
        try:
            with self.assertRaises(KeyboardInterrupt):
                desk.uptime_remove(self.d, "web")
        finally:
            desk.ask_withdraw = real
        self.assertEqual(self.timers(), [])
        self.assertEqual([c["name"] for c in desk.read_uptime(self.d)], ["web"])
        code, _out, err = self.up("remove", "web")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.open_asks(), {})
        self.assertEqual(self.asks()[key]["state"], "withdrawn")

    def test_remove_waits_for_a_run_in_flight(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status, self.site.delay = 500, 0.8
        run = threading.Thread(target=self.check, args=("web", T0))
        run.start()
        time.sleep(0.3)
        code, _out, err = self.up("remove", "web")
        run.join()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.open_asks(), {})

    def test_remove_finishes_a_removal_killed_after_uptime_json(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        desk.write_uptime(self.d, [])
        code, out, err = self.up("remove", "web")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.timers(), [])
        self.assertNotIn("uptime-web", (self.d / "ALERTS.json").read_text())
        code, _out, err = self.up("remove", "web")
        self.assertNotEqual(code, 0)
        self.assertIn("no uptime check", err)

    def test_remove_clears_the_url_record_when_only_the_record_knows_the_url(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status = 500
        self.check("web", T0)
        [key] = self.open_asks()
        (self.d / "logs/uptime/web.json").unlink()
        desk.write_uptime(self.d, [])
        code, _out, err = self.up("remove", "web")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.asks()[key]["state"], "withdrawn")
        self.assertIsNone(desk.uptime_load(desk.uptime_record_path(self.site.url)).get("outage"))

    def test_remove_clears_the_url_record_of_an_ask_withdrawn_by_hand(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.site.status = 500
        self.check("web", T0)
        [key] = self.open_asks()
        desk.ask_withdraw(self.d, key, "by hand", dict(os.environ), T0 + 1)
        (self.d / "logs/uptime/web.json").unlink()
        desk.write_uptime(self.d, [])
        code, _out, err = self.up("remove", "web")
        self.assertEqual(code, 0, err)
        self.assertIsNone(desk.uptime_load(desk.uptime_record_path(self.site.url)).get("outage"))

    def test_a_run_after_remove_raises_nothing(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1")
        self.up("remove", "web")
        self.site.status = 500
        with self.assertRaises(desk.DeskError):
            self.check("web", T0)
        self.assertEqual(self.asks(), {})


class Deadline(UptimeCase):
    def test_the_timeout_is_a_total_deadline_a_drip_cannot_hold(self):
        code, _out, err = self.up("add", "--name", "drip", "--url", self.site.url, "--timeout", "0.5",
                                  "--failures", "1")
        self.assertEqual(code, 0, err)
        self.site.body, self.site.drip = b"x" * 30, 0.1
        started = time.monotonic()
        code, lines = self.check("drip", T0)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertIn("timeout after 0.5s", lines[0])

    def test_the_unit_stops_a_run_only_after_its_bound_plus_headroom(self):
        self.up("add", "--name", "web", "--url", self.site.url, "--url", self.site.base + "/a", "--every", "2m",
                "--timeout", "20", "--retries", "1", "--retry-delay", "5")
        bound = desk.UPTIME_STARTUP + 2 * (2 * 20 + 5) + desk.UPTIME_WAITS
        service = (self.units / "desk-product-planner--uptime-web.service").read_text()
        self.assertIn(f"TimeoutStartSec={bound + desk.UPTIME_HEADROOM}\n", service)
        self.up("add", "--name", "web", "--url", self.site.url, "--every", "2m", "--timeout", "5", "--replace")
        service = (self.units / "desk-product-planner--uptime-web.service").read_text()
        self.assertIn(f"TimeoutStartSec={desk.UPTIME_STARTUP + 5 + desk.UPTIME_WAITS + desk.UPTIME_HEADROOM}\n",
                      service)

    def test_timers_json_keeps_only_the_fields_every_released_desk_reads(self):


        released = {"name", "unit", "machine", "every", "on_calendar", "quiet_hours", "command", "added_at"}
        self.up("add", "--name", "web", "--url", self.site.url)
        call("timer", "add", "--desk", str(self.d), "--name", "plain", "--every", "1h", "--", "true")
        for t in self.timers():
            self.assertLessEqual(set(t), released, t["name"])
        plain = (self.units / "desk-product-planner--plain.service").read_text()
        self.assertNotIn("TimeoutStartSec", plain)

    def test_a_run_whose_bound_does_not_fit_within_every_is_refused(self):
        code, _out, err = self.up("add", "--name", "web", "--url", self.site.url, "--every", "1m",
                                  "--timeout", "30", "--retries", "1")
        self.assertNotEqual(code, 0)
        self.assertIn("85 s", err)
        self.assertFalse((self.d / "UPTIME.json").exists())
        code, _out, err = self.up("add", "--name", "web", "--url", self.site.url, "--every", "1m",
                                  "--timeout", "15", "--retries", "1", "--retry-delay", "1")
        self.assertNotEqual(code, 0)
        self.assertIn("56 s", err)
        code, _out, err = self.up("add", "--name", "web", "--url", self.site.url, "--every", "1m",
                                  "--timeout", "15", "--retries", "1")
        self.assertEqual(code, 0, err)

    def test_a_failed_timer_leaves_uptime_json_as_it_was(self):
        self.fake.failing = {"enable"}
        code, _out, _err = self.up("add", "--name", "web", "--url", self.site.url)
        self.assertNotEqual(code, 0)
        self.assertEqual(desk.read_uptime(self.d), [])

    def test_every_lock_wait_of_a_run_ends_inside_its_bound(self):
        import fcntl
        self.up("add", "--name", "web", "--url", self.site.url, "--failures", "1", "--timeout", "0.3")
        self.site.status = 503
        waits = desk.UPTIME_WAITS
        desk.UPTIME_WAITS = 0.5
        self.addCleanup(setattr, desk, "UPTIME_WAITS", waits)
        path = desk.uptime_record_path(self.site.url)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(".lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started = time.monotonic()
            code, lines = self.check("web", T0)
            self.assertLess(time.monotonic() - started, 0.3 + 0.5 + 0.5)
        self.assertEqual(code, 1)
        self.assertIn("held by another check", lines[-1])
        lock = desk.uptime_state_path(self.d, "web").with_suffix(".lock")
        with open(lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            started = time.monotonic()
            with self.assertRaisesRegex(desk.DeskError, "still in flight"):
                self.check("web", T0 + 60_000)
            self.assertLess(time.monotonic() - started, 0.3 + 0.5 + 0.5)


class OutageScope(UptimeCase):
    def setUp(self):
        super().setUp()
        self.d2 = self.other_desk()

    def test_a_closed_ask_covers_only_its_own_outage(self):
        self.up("add", "--name", "api", "--url", self.site.url, "--failures", "1", "--every", "1h")
        self.up("add", "--name", "sample-api", "--url", self.site.url, "--failures", "1", d=self.d2)
        self.site.status = 503
        self.check("api", T0)
        [key] = self.open_asks()
        path = self.d / "ASKS" / f"{key}.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), state="closed", answer="OK, looking")))
        self.check("sample-api", T0 + 1, d=self.d2)
        self.assertEqual(self.asks(self.d2), {})
        self.site.status = 200
        self.check("sample-api", T0 + 300_000, d=self.d2)
        self.site.status = 503
        self.check("sample-api", T0 + 600_000, d=self.d2)
        self.assertEqual(len(self.open_asks(self.d2)), 1)

    def test_one_page_per_url_not_per_url_set(self):
        u1, u2 = self.site.url, self.site.base + "/ready"
        self.up("add", "--name", "product", "--url", u1, "--url", u2, "--failures", "1")
        self.up("add", "--name", "site", "--url", u1, "--failures", "1", d=self.d2)
        self.site.paths = {"/health": (503, b""), "/ready": (200, b"ok")}
        self.check("product", T0)
        self.check("site", T0 + 1, d=self.d2)
        self.assertEqual(len(self.open_asks()) + len(self.open_asks(self.d2)), 1)
        self.site.paths = {"/health": (200, b"ok"), "/ready": (200, b"ok")}
        self.check("product", T0 + 60_000)
        self.check("site", T0 + 60_001, d=self.d2)
        self.assertEqual(self.open_asks(), {})
        self.assertEqual(self.open_asks(self.d2), {})

    def test_a_url_that_fails_later_in_an_outage_is_covered_too(self):
        u1, u2 = self.site.url, self.site.base + "/ready"
        self.up("add", "--name", "product", "--url", u1, "--url", u2, "--failures", "1")
        self.up("add", "--name", "ready", "--url", u2, "--failures", "1", d=self.d2)
        self.site.paths = {"/health": (503, b""), "/ready": (200, b"ok")}
        self.check("product", T0)
        self.site.paths["/ready"] = (503, b"")
        self.check("product", T0 + 60_000)
        self.check("ready", T0 + 60_001, d=self.d2)
        self.assertEqual(len(self.open_asks()), 1)
        self.assertEqual(self.asks(self.d2), {})
