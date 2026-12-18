# Review source
'test digests'
import datetime as dt
import json
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

import test_asks_watch as taw
from test_desk import IsolatedCase, call, desk

HOUR = 3_600_000
LA = ZoneInfo("America/Tijuana")


def at(day, h, m=0):

    return int(dt.datetime(2026, 12, day, h, m, tzinfo=LA).timestamp() * 1000)


def load_tests(loader, tests, pattern):

    suite = unittest.TestSuite()
    for case in (Slots, Digests):
        for name in sorted(n for n in vars(case) if n.startswith("test")):
            suite.addTest(case(name))
    return suite


class Slots(IsolatedCase):
    def test_slots_in_the_owners_zone(self):
        cfg = {}
        cur, nxt = desk.digest_slots(at(8, 9), cfg, "daily")
        self.assertEqual((cur.hour, cur.day, nxt.hour, nxt.day), (8, 8, 17, 8))
        cur, nxt = desk.digest_slots(at(8, 7, 59), cfg, "daily")
        self.assertEqual((cur.hour, cur.day, nxt.hour), (17, 7, 8))
        cur, nxt = desk.digest_slots(at(9, 12), cfg, "weekly")
        self.assertEqual((cur.day, cur.hour, nxt.day), (7, 8, 14))
        cur, _ = desk.digest_slots(at(8, 12), {"digest_daily": ["12:30"], "timezone": "UTC"}, "daily")
        self.assertEqual((cur.hour, cur.minute, str(cur.tzinfo)), (12, 30, "UTC"))

    def test_report_text_is_cleaned_and_bounded(self):
        r = desk.digest_report({"id": "x-1", "period": "weekly", "title": "Ask\x1b[31m review‮" + "t" * 300,
                                "summary": "line\none\x00" + "s" * 900, "link": "https://a.example/r",
                                "added_at": "2026-12-07T10:00:00Z"})
        self.assertNotRegex(r["title"] + r["summary"], "[\x00-\x1f‮]")
        self.assertTrue(r["title"].startswith("Ask [31m review"))
        self.assertEqual((len(r["title"]), len(r["summary"])), (desk.DIGEST_TITLE_MAX, desk.DIGEST_SUMMARY_MAX))
        self.assertIsNone(desk.digest_report(dict(r, link="javascript:alert(1)")))


class Digests(taw.WatchPasses):
    def setUp(self):
        super().setUp()
        desk.owner_digests = self._digests
        self.config(quiet_hours="", portal_url="https://hq.example/portal")
        self.clock = at(7, 7, 30)
        self.pushed = []
        patch = mock.patch.object(desk, "now_ms", lambda: self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        portal = mock.patch.object(desk, "PORTAL_ANSWERS", self.tmp / "portal-state" / "answers.jsonl")
        portal.start()
        self.addCleanup(portal.stop)
        self.push_log = self.tmp / "portal-state" / "push-log.jsonl"
        self.push_log.parent.mkdir()

    def config(self, **cfg):
        desk.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (desk.CONFIG_DIR / desk.ALERT_CONFIG).write_text(json.dumps(cfg))

    def put(self, key, priority, hours_ago=1, question=None, needed_by=None):
        level = {"priority": priority} | ({"blocks": "Now #1"} if priority == 2 else {})
        ask = desk.new_ask(key, question or f"Question {key}?", ["A: yes", "B: no"], self.clock - hours_ago * HOUR,
                           self.s4, {"label": "Product / probe (model-node/t9)", "machine": "model-node", "terminal": "t9"},
                           meta=dict(desk.ask_meta(["A: yes", "B: no"], priority=priority),
                                     level=level, needed_by=needed_by))
        (self.s4 / "ASKS").mkdir(exist_ok=True)
        (self.s4 / "ASKS" / f"{key}.json").write_text(json.dumps(ask))

    def watch_at(self, ms, delivered=True):

        self.clock = ms
        out = self.watch()
        for d in self.digest_json()["due"]:
            if d["key"] not in [k for k, _ in self.pushed]:
                self.pushed.append((d["key"], d["body"]))
                with open(self.push_log, "a") as f:
                    for state in ("attempt", "sent" if delivered else "failed"):
                        f.write(json.dumps({"kind": "digest", "key": f"digest:{d['key']}", "sub": "s1",
                                            "state": state}) + "\n")
        return out

    def digest_json(self):
        return json.loads((self.hq / "data" / "digest.json").read_text())

    def add_report(self, title, period="weekly"):
        code, _, err = call("digest", "add", "--desk", str(self.s4), "--title", title, "--link",
                            "https://product.example/r", "--period", period)
        self.assertEqual(code, 0, err)

    def sent(self):
        self.assertEqual(self.calls(), [])
        return list(self.pushed)

    def calls(self):
        f = self.world / "alerts.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_one_digest_per_slot(self):
        self.put("pick-db", 2)
        self.watch_at(at(7, 7, 30))
        self.assertEqual(self.sent(), [])
        for minute in (0, 2, 4, 30, 58):
            self.watch_at(at(7, 8, minute))
        self.watch_at(at(7, 12))
        self.assertEqual([k for k, _ in self.sent()], ["digest-daily-2026-12-07-0800"])
        text = self.sent()[0][1]
        self.assertEqual(text, "1 blocking: Question pick-db?.")
        due = json.loads((self.hq / "data" / "digest.json").read_text())["due"]
        self.assertEqual([(d["title"], d["slot"], d["until"]) for d in due],
                         [("HQ daily digest", "2026-12-07T08:00-08:00", "2026-12-07T18:00:00Z")])
        self.watch_at(at(7, 17, 1))
        self.watch_at(at(7, 17, 3))
        self.assertEqual([k for k, _ in self.sent()],
                         ["digest-daily-2026-12-07-0800", "digest-daily-2026-12-07-1700"])
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertEqual(log.count("owner digest: digest-daily-2026-12-07-0800 released (1 asks, 0 reports)"), 1)
        self.assertIn("released 2026-12-08T01:01:00Z to the portal's push", (self.hq / "MASTER.md").read_text())

    def test_quiet_hours_hold_the_digest_until_they_end(self):
        self.config(quiet_hours="07:00-09:00")
        self.put("pick-db", 2)
        self.watch_at(at(7, 8, 0))
        self.watch_at(at(7, 8, 30))
        self.assertEqual(self.sent(), [])
        self.assertEqual((desk.STATE_DIR / "watch.log").read_text()
                         .count("owner digest: digest-daily-2026-12-07-0800 held for quiet hours"), 1)
        self.watch_at(at(7, 9, 0))
        self.watch_at(at(7, 9, 2))
        self.assertEqual([k for k, _ in self.sent()], ["digest-daily-2026-12-07-0800"])

    def test_nothing_open_sends_nothing(self):
        self.put("fyi", 3)
        (self.s4 / "ASKS" / "fyi.json").write_text(json.dumps(
            dict(json.loads((self.s4 / "ASKS" / "fyi.json").read_text()), kind="fyi")))
        self.watch_at(at(7, 8, 1))
        self.watch_at(at(7, 8, 3))
        self.assertEqual(self.sent(), [])
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertIn("digest-daily-2026-12-07-0800 empty, not sent", log)
        self.assertIn("digest-weekly-2026-12-07-0800 empty, not sent", log)
        self.assertTrue(json.loads((self.hq / "data" / "digest.json").read_text())["next"]["daily"]["empty"])

    def test_timed_asks_use_only_portal_push_even_after_they_are_missed(self):
        self.put("timed-p1", 1, needed_by=desk.iso(at(7, 8, 5)))
        self.put("timed-p2", 2, needed_by=desk.iso(at(7, 8, 5)))
        self.put("timed-p3", 3, needed_by=desk.iso(at(7, 8, 5)))
        self.watch_at(at(7, 8, 0))
        self.watch_at(at(7, 17, 0))
        self.watch_at(at(14, 8, 0))
        self.assertEqual(self.sent(), [])

    def test_a_p2_open_three_days_goes_first_with_its_age(self):
        self.put("fresh", 2, hours_ago=2, question="Fresh one?")
        self.put("old", 2, hours_ago=24 * 4 + 1, question="Old one?")
        self.put("mid", 2, hours_ago=30, question="Mid one?")
        self.watch_at(at(7, 8, 1))
        text = self.sent()[0][1]
        self.assertIn("3 blocking: [4d old] Old one?; ", text)
        self.assertLess(text.index("Old one?"), text.index("Fresh one?"))
        self.assertNotIn("old] Mid", text)
        preview = json.loads((self.hq / "data" / "digest.json").read_text())["next"]["daily"]
        self.assertEqual(preview["at"], "2026-12-07T17:00-08:00")
        self.assertEqual([(a["key"], a["aged"]) for a in preview["asks"]],
                         [("old", True), ("mid", False), ("fresh", False)])

    def test_an_app_report_joins_the_next_digest_of_its_period(self):
        self.clock = at(6, 12)
        code, out, err = call("digest", "add", "--desk", str(self.s4), "--title", "Ask Product review\x07",
                              "--summary", "12 questions, 2 unanswered", "--link", "https://product.example/r/1",
                              "--period", "weekly")
        self.assertEqual(code, 0, err)
        self.assertIn("joins the next weekly digest", out)
        stored = json.loads((self.s4 / "DIGEST.json").read_text())["reports"]
        self.assertEqual(stored[0]["title"], "Ask Product review")
        self.assertEqual(call("digest", "add", "--desk", str(self.s4), "--title", "x", "--link", "ftp://x")[0], 2)
        self.put("pick-db", 2)
        self.watch_at(at(6, 17, 1))
        self.assertNotIn("Ask Product review", self.sent()[-1][1])
        master = (self.hq / "MASTER.md").read_text()
        self.assertIn("## Next digests", master)
        self.assertIn("report: Ask Product review (Product / planner): 12 questions, 2 unanswered "
                      "https://product.example/r/1", master)
        self.watch_at(at(7, 8, 1))
        weekly = [t for k, t in self.sent() if k.startswith("digest-weekly")]
        self.assertEqual(len(weekly), 1)
        self.assertEqual("Reports: Ask Product review (planner).", weekly[0])
        due = json.loads((self.hq / "data" / "digest.json").read_text())["due"]
        self.assertEqual([r["link"] for d in due if d["period"] == "weekly" for r in d["reports"]],
                         ["https://product.example/r/1"])
        self.assertNotIn("Ask Product", [t for k, t in self.sent() if k.startswith("digest-daily")][-1])
        self.watch_at(at(14, 8, 1))
        self.assertEqual(len([k for k, _ in self.sent() if k.startswith("digest-weekly")]), 1)
        self.assertEqual(json.loads((self.hq / "data" / "digest.json").read_text())["next"]["weekly"]["reports"], [])

    def test_a_restart_mid_slot_sends_nothing_more(self):
        self.put("pick-db", 2)
        self.watch_at(at(7, 8, 1))

        self.put("second", 2)
        due = json.loads((self.hq / "data" / "digest.json").read_text())["due"]
        self.watch_at(at(7, 8, 3))
        self.watch_at(at(7, 10))
        self.assertEqual(len(self.sent()), 1)

        self.assertEqual(json.loads((self.hq / "data" / "digest.json").read_text())["due"], due)
        self.assertEqual(due[0]["body"], "1 blocking: Question pick-db?.")


        (desk.STATE_DIR / desk.DIGEST_STATE).unlink()
        self.watch_at(at(7, 10, 2))
        self.assertEqual([k for k, _ in self.sent()], ["digest-daily-2026-12-07-0800"])

    def test_a_slot_missed_by_hours_is_skipped(self):
        self.put("pick-db", 3)
        self.watch_at(at(9, 12))
        self.assertEqual(self.sent(), [])
        self.assertIn("digest-weekly-2026-12-07-0800 skipped", (desk.STATE_DIR / "watch.log").read_text())

    def test_a_weekly_report_goes_once_however_many_weeks_pass(self):

        carried = []
        for week in range(14):
            monday = at(7, 8, 1) + week * 7 * 24 * HOUR
            self.clock = monday - HOUR
            self.add_report(f"Weekly review {week}")
            self.watch_at(monday)
            carried.append([r["title"] for d in self.digest_json()["due"] if d["period"] == "weekly"
                            for r in d["reports"]])
        self.assertEqual(carried, [[f"Weekly review {w}"] for w in range(14)])
        stored = json.loads((self.s4 / "DIGEST.json").read_text())["reports"]
        self.assertEqual(len(stored), 5)
        state = json.loads((desk.STATE_DIR / desk.DIGEST_STATE).read_text())
        self.assertLessEqual(len(state["sent"]), 9)

    def test_a_digest_no_device_got_leaves_its_reports_for_the_next(self):
        self.clock = at(7, 7)
        self.add_report("Night report", "daily")
        self.watch_at(at(7, 8, 1), delivered=False)
        self.watch_at(at(7, 17, 1))
        self.assertEqual([t for _, t in self.sent()], ["Reports: Night report (planner)."] * 2)
        self.watch_at(at(8, 8, 1))
        self.assertEqual(len(self.sent()), 2)

    def test_one_desk_puts_at_most_five_reports_in_a_digest(self):
        self.clock = at(7, 8, 30)
        for i in range(7):
            self.add_report(f"R{i}", "daily")
        warnings = desk.check_warnings(self.s4)
        self.assertIn("DIGEST.json: 7 daily reports since the last daily digest; one digest carries at most 5 "
                      "of a desk, so 2 wait for later ones", "\n".join(warnings))
        self.watch_at(at(7, 17, 1))
        self.assertIn("released (0 asks, 5 reports, 2 more reports wait)", (desk.STATE_DIR / "watch.log").read_text())
        self.watch_at(at(8, 8, 1))
        bodies = [t for _, t in self.sent()]
        self.assertEqual(bodies, ["Reports: " + "; ".join(f"R{i} (planner)" for i in range(5)) + ".",
                                  "Reports: R5 (planner); R6 (planner)."])

    def note(self, kind, what, check="desk check ✓ on each", link="https://github.example/pr/85", *more):
        return call("digest", "note", kind, "--desk", str(self.s4), "--what", what, "--check", check,
                    "--link", link, *more)

    def test_a_policy_line_joins_the_next_daily_digest_and_what_happened_with_its_policy(self):
        self.clock = at(7, 7)
        code, out, err = self.note("live", "desk portal-flow, on hub-node, model-node", "desk check ✓ on each",
                                   "https://github.example/pr/85", "--asked-by", "note 855ec8")
        self.assertEqual(code, 0, err)
        self.assertIn("P2 Live: desk portal-flow, on hub-node, model-node; asked by note 855ec8; checked by desk "
                      "check ✓ on each https://github.example/pr/85", out)
        code, _, err = self.note("tidied", "closed 4 finished sessions (t57, t9m, t3h, t58); kept 1 (unpushed)",
                                 "last turn ended, work on a branch")
        self.assertEqual(code, 0, err)
        self.watch_at(at(7, 7, 30))
        happened = self.digest_json()["happened"]
        self.assertEqual([(h["policy"], h["sent"], h["desk"]["machine"], h["desk"]["path"]) for h in happened],
                         [("P4", False, "model-node", str(self.s4)), ("P2", False, "model-node", str(self.s4))])
        self.assertEqual(happened[1]["line"], "Live: desk portal-flow, on hub-node, model-node; asked by note 855ec8; "
                                              "checked by desk check ✓ on each")
        self.assertIn("  - P2 Live: desk portal-flow", (self.hq / "MASTER.md").read_text())
        self.watch_at(at(7, 8, 1))
        daily = [b for k, b in self.sent() if k.startswith("digest-daily")]
        self.assertEqual(len(daily), 1)
        self.assertTrue(daily[0].startswith("What happened: P2 ×1, P4 ×1. P2 Live: desk portal-flow"), daily[0])
        self.assertIn("(planner); P4 Tidied: closed 4 finished sessions", daily[0])
        weekly = [b for k, b in self.sent() if k.startswith("digest-weekly")]
        self.assertEqual(weekly, [])
        due = [d for d in self.digest_json()["due"] if d["period"] == "daily"][0]
        self.assertEqual([h["policy"] for h in due["happened"]], ["P2", "P4"])
        self.assertIn("released (0 asks, 0 reports, 2 policy lines)", (desk.STATE_DIR / "watch.log").read_text())
        self.watch_at(at(7, 17, 1))
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual([h["sent"] for h in self.digest_json()["happened"]], [True, True])
        self.watch_at(at(10, 17, 1))
        self.assertEqual(self.digest_json()["happened"], [])

    def test_each_kind_carries_its_policy_and_p5_p6_have_none(self):
        self.clock = at(7, 7)
        for kind, extra in (("fixed", ["--asked-by", "ask sample-6688"]), ("live", ["--asked-by", "855ec8"]),
                            ("rolled-out", []), ("tidied", [])):
            self.assertEqual(self.note(kind, f"{kind} thing", "CI ✓", "https://x.example/1", *extra)[0], 0)
        stored = json.loads((self.s4 / "DIGEST.json").read_text())["reports"]
        self.assertEqual([(r["kind"], r["policy"]) for r in stored],
                         [("fixed", "P1"), ("live", "P2"), ("rolled-out", "P3"), ("tidied", "P4")])
        for kind in ("merged", "released", "P5", "P6"):
            with self.assertRaises(SystemExit, msg=kind), mock.patch("sys.stderr"):
                self.note(kind, "x")
        with self.assertRaisesRegex(desk.DeskError, "P5 and P6 are not approved"):
            desk.digest_note(self.s4, "merged", "x", "y", "https://x.example/1")
        for kind in ("fixed", "live"):
            code, _, err = self.note(kind, "x")
            self.assertEqual(code, 2, kind)
            self.assertIn("--asked-by is empty", err)
        code, _, err = self.note("tidied", "x", "   ")
        self.assertEqual(code, 2)
        self.assertIn("--check is empty", err)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            call("digest", "note", "tidied", "--desk", str(self.s4), "--what", "x", "--link", "https://x.example/1")

        r = dict(stored[0], id="hand-1")
        for bad in (dict(r, kind="merged", policy="P5"), dict(r, kind="released", policy="P6"),
                    dict(r, policy="P2"), dict(r, period="weekly"), dict(r, check=""),
                    dict(r, kind=[]), dict(r, kind={})):
            self.assertIsNone(desk.digest_report(bad), bad)

    def test_policy_lines_are_not_held_by_the_five_report_cap(self):
        self.clock = at(7, 7)
        for i in range(7):
            self.assertEqual(self.note("rolled-out", f"change {i} to hub-node")[0], 0)
        self.assertEqual(desk.check_warnings(self.s4), [w for w in desk.check_warnings(self.s4)
                                                        if "DIGEST.json" not in w])
        self.watch_at(at(7, 8, 1))
        body = [b for k, b in self.sent() if k.startswith("digest-daily")][0]
        self.assertTrue(body.startswith("What happened: P3 ×7."), body)

    def test_a_digest_is_never_tried_again_in_quiet_hours(self):
        self.config(quiet_hours="22:00-07:00", digest_daily=["21:30"])
        self.put("late", 2)
        self.watch_at(at(7, 21, 31))
        self.assertEqual([d["until"] for d in self.digest_json()["due"]], ["2026-12-08T06:00:00Z"])


if __name__ == "__main__":
    unittest.main()
