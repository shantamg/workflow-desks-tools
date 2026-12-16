# Review source
'test alert test'
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_asks_watch as taw
from test_desk import call, desk

HOUR = 3_600_000


def load_tests(loader, tests, pattern):

    suite = unittest.TestSuite()
    for case in (RaiseTest, TestThroughHQ, Deadline):
        for name in sorted(n for n in vars(case) if n.startswith("test")):
            suite.addTest(case(name))
    return suite


class RaiseTest(taw.AskCommands):
    def asks(self):
        return [json.loads(p.read_text()) for p in sorted((self.d / "ASKS").glob("*.json"))]

    def test_raises_a_labelled_p1_down_ask_from_this_desk_and_machine(self):
        code, out, err = call("ask", "--priority", "1", "--test")
        self.assertEqual(code, 0, err)
        [ask] = self.asks()
        self.assertRegex(ask["key"], r"^alert-test-\d{8}-\d{6}$")
        self.assertEqual((ask["priority"], ask["urgent"]["reason"], ask["state"]), (1, "down", "open"))
        self.assertTrue(ask["question"].startswith("TEST · outage alert from planner\nNothing is down."))
        self.assertEqual(ask["test"], {"machine": "hub-node", "raised_at": ask["asked_at"]})
        self.assertIn(f"TEST alert `{ask['key']}` raised on hub-node", out)
        self.assertEqual(desk.ask_delivery_fields(ask)["test"], True)
        self.assertIn(ask["key"], (self.d / "STATUS.md").read_text())

    def test_at_most_one_an_hour_per_desk(self):
        start = desk.now_ms()
        with mock.patch.object(desk, "now_ms", lambda: start):
            self.assertEqual(call("ask", "--priority", "1", "--test")[0], 0)
        key = self.asks()[0]["key"]
        self.assertEqual(call("ask", "--withdraw", key, "--reason", "done by hand")[0], 0)
        with mock.patch.object(desk, "now_ms", lambda: start + HOUR - 1000):
            code, _, err = call("ask", "--priority", "1", "--test")
        self.assertEqual(code, 2)
        self.assertIn("at most one an hour", err)
        self.assertEqual(len(self.asks()), 1)
        with mock.patch.object(desk, "now_ms", lambda: start + HOUR):
            self.assertEqual(call("ask", "--priority", "1", "--test")[0], 0)
        self.assertEqual(len(self.asks()), 2)

    def test_refused_on_the_mac_which_hq_cannot_reach(self):

        os.environ["DESK_MACHINE"] = "mac"
        try:
            code, _, err = call("ask", "--priority", "1", "--test")
        finally:
            os.environ["DESK_MACHINE"] = "hub-node"
        self.assertEqual(code, 2)
        self.assertIn("refused: a TEST alert is raised on a machine HQ reaches (hub-node, model-node, lab-node)", err)
        self.assertEqual(self.asks(), [])

    def test_takes_only_priority_1(self):
        for argv in (["--test"], ["--priority", "2", "--test"], ["--priority", "1", "--test", "--key", "k"],
                     ["--priority", "1", "--test", "--reason", "down: x"],
                     ["--priority", "1", "--test", "--option", "A: x"]):
            with self.subTest(argv=argv):
                code, _, err = call("ask", *argv)
                self.assertEqual(code, 2)
                self.assertIn("--test goes with --priority 1 alone", err)
        self.assertFalse((self.d / "ASKS").exists() and any((self.d / "ASKS").iterdir()))

    def test_never_counts_as_an_owner_answer(self):
        call("ask", "--priority", "1", "--test")
        key = self.asks()[0]["key"]
        code, _, err = call("ask", "--close", key, "--answer", "OK")
        self.assertEqual(code, 2)
        self.assertIn("TEST alert, which never takes an owner answer", err)
        ask = self.asks()[0]
        answer = {"id": "a" * 24, "via": "portal", "ask_id": f"hub-node:{self.d}:{key}", "key": key,
                  "desk": str(self.d), "asked_at": ask["asked_at"], "question": ask["question"],
                  "answer": "Arrived on my phone", "answered_at": ask["asked_at"]}
        res = desk.apply_answer(self.d, answer, desk.now_ms())
        self.assertEqual(res["result"], "not_applied")
        self.assertIn("is a TEST alert", res["detail"])
        self.assertEqual(self.asks()[0]["state"], "open")
        self.assertFalse((self.d / desk.ANSWERS_DIR / f"{'a' * 24}.json").exists())

    def test_the_flag_is_in_the_asks_first_write(self):

        real = desk.hc_bin()
        snaps = Path(tempfile.mkdtemp(dir=self.tmp))
        bindir = Path(tempfile.mkdtemp(dir=self.tmp))
        hc = bindir / "hc"
        hc.write_text(f"""#!/bin/sh
if [ "$1" = label ]; then
  for f in {self.d}/ASKS/*.json; do [ -f "$f" ] && cp "$f" "{snaps}/$(ls {snaps} | wc -l).json"; done
fi
exec {real} "$@"
""")
        hc.chmod(0o755)
        os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"
        os.environ["DESK_ONLY_HC"] = str(hc)
        self.assertEqual(call("ask", "--priority", "1", "--test")[0], 0)
        seen = [json.loads(f.read_text()) for f in sorted(snaps.iterdir())]
        self.assertTrue(seen)
        self.assertEqual([(a["priority"], a["urgent"]["reason"], a.get("test", {}).get("machine")) for a in seen],
                         [(1, "down", "hub-node")] * len(seen))
        self.assertTrue(self.labels().get("needs-owner"))

    def test_bad_asked_at_ms_on_an_old_test_never_stops_the_next(self):
        call("ask", "--priority", "1", "--test")
        [path] = (self.d / "ASKS").glob("*.json")
        ask = json.loads(path.read_text())
        call("ask", "--withdraw", ask["key"], "--reason", "done by hand")
        path.write_text(json.dumps(dict(json.loads(path.read_text()), asked_at_ms="soon")))
        with mock.patch.object(desk, "now_ms", lambda: ask["asked_at_ms"] + 2000):
            code, _, err = call("ask", "--priority", "1", "--test")
        self.assertEqual(code, 0, err)

    def test_a_test_is_never_lowered(self):

        call("ask", "--priority", "1", "--test")
        ask = self.asks()[0]
        mark = {"id": "b" * 24, "via": "portal", "kind": "lower", "ask_id": f"hub-node:{self.d}:{ask['key']}",
                "key": ask["key"], "desk": str(self.d), "asked_at": ask["asked_at"], "to": 3, "blocks": None}
        res = desk.apply_answer(self.d, mark, desk.now_ms())
        self.assertEqual(res["result"], "not_applied")
        self.assertIn("is a TEST alert: it is never lowered", res["detail"])
        after = self.asks()[0]
        self.assertEqual((after["priority"], after["state"], after["urgent"]["reason"]), (1, "open", "down"))
        self.assertNotIn("portal_lower", after)


class TestThroughHQ(taw.WatchPasses):


    def setUp(self):
        super().setUp()
        portal = self.tmp / "portal-state"
        portal.mkdir()
        p = mock.patch.object(desk, "PORTAL_ANSWERS", portal / "answers.jsonl")
        p.start()
        self.addCleanup(p.stop)
        self.push_log = portal / "push-log.jsonl"
        desk.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (desk.CONFIG_DIR / desk.ALERT_CONFIG).write_text(json.dumps({"quiet_hours": "", "timezone": "UTC"}))

    def raise_test(self):
        os.environ["DESK_MACHINE"] = "model-node"
        try:
            desk.alert_test_open(self.s4, {}, desk.now_ms())
        finally:
            os.environ["DESK_MACHINE"] = "hub-node"
        [path] = (self.s4 / "ASKS").glob("alert-test-*.json")
        return path

    def subscribe(self, name, at="2026-12-01T00:00:00Z"):

        ep = f"https://web.push.apple.com/{name}"
        with open(self.push_log.parent / "push-subscriptions.jsonl", "a") as f:
            f.write(json.dumps({"type": "subscribe", "endpoint": ep, "at": at}) + "\n")
        return desk.hashlib.sha256(ep.encode()).hexdigest()[:12]

    def pushed(self, ask_id, asked_at, at="2026-12-05T10:00:05Z"):
        with open(self.push_log, "a") as f:
            for state in ("attempt", "sent"):
                f.write(json.dumps({"at": at, "kind": "p1", "key": f"p1:{ask_id}:{asked_at}", "sub": "s1",
                                    "state": state}) + "\n")

    def records(self):
        return json.loads((self.hq / "data" / desk.ALERT_TESTS).read_text())

    def alerts(self):
        f = self.world / "alerts.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_pushed_once_then_withdrawn_with_the_times_per_machine(self):
        path = self.raise_test()
        ask = json.loads(path.read_text())
        ask_id = f"model-node:{self.s4}:{ask['key']}"
        self.watch()
        [listed] = [a for a in json.loads((self.hq / "data" / "asks.json").read_text())["asks"] if a["id"] == ask_id]
        self.assertEqual((listed["priority"], listed["urgent"]["reason"], listed["test"]), (1, "down", True))
        rec = self.records()["latest"]["model-node"]
        self.assertEqual((rec["state"], rec["raised_at"], rec["pushed_at"]), ("raised", ask["asked_at"], None))
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        self.pushed(ask_id, ask["asked_at"])
        self.watch()
        done = json.loads(path.read_text())
        self.assertEqual(done["state"], "withdrawn")
        self.assertTrue(done["reason"].startswith("TEST delivered: pushed at 2026-12-05T10:00:05Z"))
        self.assertEqual(done["test"]["pushed_at"], "2026-12-05T10:00:05Z")
        self.assertEqual(done["test"]["withdrawn_at"], done["closed_at"])
        rec = self.records()["latest"]["model-node"]
        self.assertEqual((rec["state"], rec["desk"], rec["raised_at"], rec["pushed_at"], rec["withdrawn_at"]),
                         ("withdrawn", "Product / planner", ask["asked_at"], "2026-12-05T10:00:05Z",
                          done["closed_at"]))
        self.assertNotIn(ask["key"], (self.s4 / "STATUS.md").read_text())
        self.watch()
        self.assertEqual(self.records()["tests"], [rec])
        self.assertNotIn(ask_id, [a["id"] for a in json.loads((self.hq / "data" / "asks.json").read_text())["asks"]])
        self.assertFalse((self.s4 / desk.ANSWERS_DIR).exists() and any((self.s4 / desk.ANSWERS_DIR).iterdir()))
        self.assertEqual(self.alerts(), [])

    def test_in_quiet_hours_it_is_handled_like_a_down_alert(self):

        (desk.CONFIG_DIR / desk.ALERT_CONFIG).write_text(json.dumps({"quiet_hours": "00:00-23:59", "timezone": "UTC"}))
        path = self.raise_test()
        ask = json.loads(path.read_text())
        self.watch()
        self.assertNotIn("held for quiet hours", (desk.STATE_DIR / "watch.log").read_text())
        self.pushed(f"model-node:{self.s4}:{ask['key']}", ask["asked_at"])
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")

    def test_a_desk_that_cannot_be_reached_is_tried_again(self):
        path = self.raise_test()
        ask = json.loads(path.read_text())
        self.watch()
        self.pushed(f"model-node:{self.s4}:{ask['key']}", ask["asked_at"])
        (self.world / "unreachable").write_text("model-node\n")
        out = desk.alert_tests(self.hq, {"asks": [{"id": f"model-node:{self.s4}:{ask['key']}", "asked_at": ask["asked_at"],
                                                   "desk": {"label": "Product / planner"}, "test": True}]},
                               [{"machine": "model-node", "path": str(self.s4)}], "hub-node", desk.now_ms(), self.push_log)
        self.assertEqual(out, [])
        rec = self.records()["latest"]["model-node"]
        self.assertEqual(rec["state"], "pushed")
        self.assertIn("withdrawal not delivered yet", rec["detail"])
        (self.world / "unreachable").unlink()
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        self.assertEqual(self.records()["latest"]["model-node"]["state"], "withdrawn")

    def test_a_test_ask_hq_has_no_route_to_is_not_tracked(self):

        view = {"asks": [{"id": "mac:/opt/demo/s5:alert-test-1", "asked_at": "2026-12-05T10:00:00Z",
                          "desk": {"label": "Product / scheduler5"}, "test": True}]}
        log = desk.alert_tests(self.hq, view, [{"machine": "model-node", "path": str(self.s4)}], "hub-node",
                               desk.now_ms(), self.push_log)
        self.assertEqual((log, self.records()["tests"]), ([], []))

    def test_a_bad_asked_at_is_logged_once_not_every_pass(self):
        view = {"asks": [{"id": "lab-node:/d/y:alert-test-2", "asked_at": "yesterday", "desk": {"label": "L"},
                          "test": True}]}
        logs = [desk.alert_tests(self.hq, view, [], "hub-node", desk.now_ms(), self.push_log) for _ in range(3)]
        self.assertEqual([len(l) for l in logs], [1, 0, 0])
        self.assertEqual(desk.alert_tests(self.hq, {"asks": []}, [], "hub-node", desk.now_ms(), self.push_log), [])
        self.assertEqual(len(desk.alert_tests(self.hq, view, [], "hub-node", desk.now_ms(), self.push_log)), 1)

    def test_a_bad_asked_at_or_row_never_stops_the_other_tests(self):
        path = self.raise_test()
        ask = json.loads(path.read_text())
        ask_id = f"model-node:{self.s4}:{ask['key']}"
        (self.hq / "data").mkdir(exist_ok=True)
        (self.hq / "data" / desk.ALERT_TESTS).write_text(json.dumps({"tests": [
            {"id": "x:1", "machine": "lab-node", "raised_at": 17}, {"id": "x:2", "machine": "m", "raised_at": None},
            {"id": "x:3", "machine": "m", "raised_at": "2026-12-05T10:00:00Z", "state": "raised", "key": "k",
             "desk": "D", "pushed_at": None, "withdrawn_at": None}, "junk"]}))
        self.pushed(ask_id, ask["asked_at"])
        view = {"asks": [{"id": "lab-node:/d/x:alert-test-1", "asked_at": 17, "desk": {"label": "L"}, "test": True},
                         {"id": "lab-node:/d/y:alert-test-2", "asked_at": "yesterday", "desk": {"label": "L"},
                          "test": True},
                         {"id": ask_id, "asked_at": ask["asked_at"], "desk": {"label": "Product / planner"},
                          "test": True}]}
        log = desk.alert_tests(self.hq, view, [{"machine": "model-node", "path": str(self.s4)}], "hub-node",
                               desk.now_ms(), self.push_log)
        self.assertEqual(len([l for l in log if "is not a UTC time" in l]), 2)
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        self.assertEqual(sorted(t["id"] for t in self.records()["tests"]), sorted(["x:3", f"{ask_id}:{ask['asked_at']}"]))

    def test_an_old_desk_refusing_the_withdrawal_is_logged_in_watch_log_once(self):

        path = self.raise_test()
        ask = json.loads(path.read_text())
        ask_id = f"model-node:{self.s4}:{ask['key']}"
        self.pushed(ask_id, ask["asked_at"])
        old = {"id": "x", "result": "not_applied", "detail": "refused: not a portal answer", "at": ask["asked_at"]}
        with mock.patch.object(desk, "deliver_remote", lambda *a: old):
            self.watch()
            self.watch()
        lines = [l for l in (desk.STATE_DIR / "watch.log").read_text().splitlines()
                 if "not_applied: refused: not a portal answer" in l]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("roll out the desk there", lines[0])
        rec = self.records()["latest"]["model-node"]
        self.assertEqual(rec["state"], "pushed")
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")


class Deadline(TestThroughHQ):


    def inbox(self):
        return sorted((self.hq / "INBOX").glob("*alert-test-failed*.md"))

    def at(self, ms):
        return mock.patch.object(desk, "now_ms", lambda: ms)

    def test_not_pushed_in_ten_minutes_fails_and_is_withdrawn(self):
        t0 = desk.now_ms()
        with self.at(t0):
            path = self.raise_test()
            self.watch()
        ask = json.loads(path.read_text())
        with self.at(t0 + desk.ALERT_TEST_DEADLINE_MS - 2000):
            self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        self.assertEqual(self.inbox(), [])
        with self.at(t0 + desk.ALERT_TEST_DEADLINE_MS):
            self.watch()
        done = json.loads(path.read_text())
        self.assertEqual(done["state"], "withdrawn")
        self.assertTrue(done["reason"].startswith("TEST failed: push.py had not sent it 10 minutes"), done["reason"])
        self.assertEqual(done["test"]["withdrawn_at"], done["closed_at"])
        rec = self.records()["latest"]["model-node"]
        self.assertEqual((rec["state"], rec["pushed_at"], rec["withdrawn_at"]), ("failed", None, done["closed_at"]))
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertIn(f"alert test: FAILED model-node:{self.s4}:{ask['key']}:{ask['asked_at']}", log)
        [item] = self.inbox()
        self.assertIn("title: TEST outage alert failed on model-node", item.read_text())
        self.assertNotIn(ask["key"], (self.s4 / "STATUS.md").read_text())
        with self.at(t0 + desk.ALERT_TEST_DEADLINE_MS + 120_000):
            self.pushed(f"model-node:{self.s4}:{ask['key']}", ask["asked_at"])
            self.watch()
        self.assertEqual(self.records()["latest"]["model-node"]["state"], "failed")
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(log.count("FAILED"), (desk.STATE_DIR / "watch.log").read_text().count("FAILED"))

    def test_push_giving_up_fails_it_at_once(self):
        path = self.raise_test()
        ask = json.loads(path.read_text())
        key = f"p1:model-node:{self.s4}:{ask['key']}:{ask['asked_at']}"
        s1, s2 = self.subscribe("dev1"), self.subscribe("dev2")
        with open(self.push_log, "a") as f:
            for sub, states in ((s1, ["attempt", "gone"]), (s2, ["attempt", "failed"] * desk.PUSH_P1_TRIES)):
                for state in states:
                    f.write(json.dumps({"at": ask["asked_at"], "kind": "p1", "key": key, "sub": sub,
                                        "state": state}) + "\n")
        self.watch()
        done = json.loads(path.read_text())
        self.assertEqual(done["state"], "withdrawn")
        self.assertIn("push.py gave up", done["reason"])
        self.assertEqual(self.records()["latest"]["model-node"]["state"], "failed")
        self.assertEqual(len(self.inbox()), 1)

    def test_still_retrying_is_not_given_up(self):
        path = self.raise_test()
        ask = json.loads(path.read_text())
        key = f"p1:model-node:{self.s4}:{ask['key']}:{ask['asked_at']}"
        s1 = self.subscribe("dev1")
        with open(self.push_log, "a") as f:
            for state in ["attempt", "failed"] * (desk.PUSH_P1_TRIES - 1):
                f.write(json.dumps({"at": ask["asked_at"], "kind": "p1", "key": key, "sub": s1, "state": state}) + "\n")
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        self.assertEqual(self.records()["latest"]["model-node"]["state"], "raised")

    def test_a_device_subscribed_after_the_others_gave_up_is_still_tried(self):

        path = self.raise_test()
        ask = json.loads(path.read_text())
        key = f"p1:model-node:{self.s4}:{ask['key']}:{ask['asked_at']}"
        s1 = self.subscribe("dev1")

        def log(sub, *states):
            with open(self.push_log, "a") as f:
                for st in states:
                    f.write(json.dumps({"at": "2026-12-05T10:00:00Z", "kind": "p1", "key": key, "sub": sub,
                                        "state": st}) + "\n")

        log(s1, "attempt", "gone")
        s2 = self.subscribe("dev2", at="2026-12-05T10:00:01Z")
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        self.assertEqual(self.records()["latest"]["model-node"]["state"], "raised")
        log(s2, *["attempt", "failed"] * desk.PUSH_P1_TRIES)
        self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        self.assertEqual(self.records()["latest"]["model-node"]["detail"], "push.py gave up: no device accepted it")

    def test_hq_down_past_the_deadline_fails_it_on_the_first_pass_back(self):

        t0 = desk.now_ms()
        with self.at(t0):
            path = self.raise_test()
        with self.at(t0 + 15 * 60_000):
            self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        rec = self.records()["latest"]["model-node"]
        self.assertEqual((rec["state"], rec["pushed_at"]), ("failed", None))
        [item] = self.inbox()
        self.assertIn("HQ withdrew the ask.", item.read_text())

    def test_the_inbox_says_the_ask_is_still_open_when_the_withdrawal_is_pending(self):
        t0 = desk.now_ms()
        with self.at(t0):
            path = self.raise_test()
            self.watch()

        def down(*a):
            raise desk.DeliveryFailed("model-node: ssh timed out")

        with self.at(t0 + desk.ALERT_TEST_DEADLINE_MS), mock.patch.object(desk, "deliver_remote", down):
            self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "open")
        [item] = self.inbox()
        text = item.read_text()
        self.assertNotIn("HQ withdrew the ask", text)
        self.assertIn("The ask is still open: withdrawal not delivered yet: model-node: ssh timed out; "
                      "HQ tries again each pass", text)
        with self.at(t0 + desk.ALERT_TEST_DEADLINE_MS + 120_000):
            self.watch()
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        self.assertEqual(self.records()["latest"]["model-node"]["withdrawn_at"], json.loads(path.read_text())["closed_at"])

    def test_a_failed_test_withdraws_and_clears_the_label_on_this_machine(self):
        os.environ["HC_TERMINAL_ID"] = "t9"
        (self.world / "get" / "t9.json").write_text(json.dumps({"name": "probe"}))
        t0 = desk.now_ms()
        desk.alert_test_open(self.hq, os.environ, t0)
        [path] = (self.hq / "ASKS").glob("alert-test-*.json")
        ask = json.loads(path.read_text())
        labels = lambda: json.loads((self.world / "labels.json").read_text()).get("t9", {})
        self.assertEqual(labels().get("needs-owner"), ask["key"])
        view = {"asks": [{"id": f"hub-node:{self.hq}:{ask['key']}", "asked_at": ask["asked_at"],
                          "desk": {"label": "HQ / Headquarters"}, "test": True}]}
        log = desk.alert_tests(self.hq, view, [{"machine": "hub-node", "path": str(self.hq)}], "hub-node",
                               t0 + desk.ALERT_TEST_DEADLINE_MS, self.push_log)
        self.assertTrue(any(l.startswith("alert test: FAILED") for l in log), log)
        self.assertEqual(json.loads(path.read_text())["state"], "withdrawn")
        self.assertFalse(labels().get("needs-owner"))


if __name__ == "__main__":
    unittest.main()
