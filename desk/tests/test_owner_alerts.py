# Review source
'test owner alerts'
import datetime as dt
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import test_asks_watch as taw
from test_desk import NOW, IsolatedCase, TmpCase, call, desk

HOUR = 3_600_000


def load_tests(loader, tests, pattern):

    suite = unittest.TestSuite()
    for case in (LevelRules, AskLevels, P1Alerts, PortalAcks, ActedAlerts):
        for name in sorted(n for n in vars(case) if n.startswith("test")):
            suite.addTest(case(name))
    return suite


class LevelRules(IsolatedCase):
    def test_each_level_needs_its_own_field(self):
        level, _ = desk.ask_level([], 1, "down: the reservations site answers 502")
        self.assertEqual(level, {"priority": 1, "urgent": {"reason": "down",
                                                           "why": "the reservations site answers 502"}})
        self.assertEqual(desk.ask_level([], 1, "security a key is in a public repo")[0]["urgent"]["reason"],
                         "security")
        self.assertEqual(desk.ask_level([], 2, blocks="Now #3 release")[0], {"priority": 2, "blocks": "Now #3 release"})
        self.assertEqual(desk.ask_level([])[0], {"priority": 3})
        for args, said in [(([], 1), "--priority 1 needs --reason"), (([], 1, "down"), "--priority 1 needs --reason"),
                           (([], 1, "boring: x"), "--priority 1 needs --reason"),
                           (([], 2), "--priority 2 needs --blocks"), (([], 2, None, "  "), "--priority 2 needs --blocks"),
                           (([], 3, "down: x"), "--reason goes with --priority 1"),
                           (([], 1, "down: x", "item"), "--blocks goes with --priority 2"),
                           ((["A: x"], None, None, None, True), "--fyi asks offer only"),
                           (([], 1, "down: x", None, True), "--fyi is its own level")]:
            with self.subTest(args=args), self.assertRaises(desk.DeskError) as cm:
                desk.ask_level(*args)
            self.assertIn(said, str(cm.exception))

    def test_fyi_gets_ok_and_object(self):
        level, options = desk.ask_level([], fyi=True)
        self.assertEqual((level, [desk.option_label(o) for o in options]), ({"priority": 3, "kind": "fyi"}, ["OK", "Object"]))
        self.assertEqual(desk.ask_level(["OK", "Object"])[0], {"priority": 3, "kind": "fyi"})

    def test_old_asks_read_as_before(self):
        old = {"key": "k", "question": "q", "options": [], "recommend": None, "state": "open",
               "asked_at": "2026-12-01T00:00:00Z", "asked_by": {"label": "a"}}
        self.assertEqual(desk.ask_delivery_fields(old), {})
        pushed = desk.pushable_ask(old)
        self.assertEqual((pushed["priority"], set(pushed) & {"urgent", "blocks", "kind"}), (2, set()))
        self.assertEqual(desk.ask_sort_key(old)[0], 2)

    def test_quiet_hours(self):
        at = lambda h, m=0: int(dt.datetime(2026, 12, 4, h, m, tzinfo=dt.timezone.utc).timestamp() * 1000)
        cfg = {"timezone": "UTC"}
        self.assertEqual([desk.in_quiet_hours(at(h), cfg) for h in (21, 22, 3, 6, 7, 12)],
                         [False, True, True, True, False, False])
        self.assertTrue(desk.in_quiet_hours(at(12, 30), {"timezone": "UTC", "quiet_hours": "12-13"}))
        self.assertFalse(desk.in_quiet_hours(at(3), {"timezone": "UTC", "quiet_hours": ""}))
        la = {"timezone": "America/Tijuana"}
        self.assertEqual((desk.in_quiet_hours(at(6), la), desk.in_quiet_hours(at(15), la)), (True, False))

    def test_alert_keys_fit_alert_owner(self):
        self.assertEqual(desk.alert_key("hub-node:/opt/demo/desks/tooling:pick-db"), "ask-tooling-pick-db")
        long = desk.alert_key("mac:/x/" + "d" * 40 + ":" + "k" * 60)
        self.assertRegex(long, r"^ask-[0-9a-f]{8}-k+$")
        self.assertLessEqual(len(long), 64)


class AskLevels(taw.AskCommands):
    def test_cli_refusals_default_and_stored_fields(self):
        code, _, err = call("ask", "--key", "p1", "--priority", "1", stdin="Site down?")
        self.assertEqual(code, 2)
        self.assertIn("--priority 1 needs --reason", err)
        code, _, err = call("ask", "--kind", "decision", "--key", "p2", "--priority", "2", stdin="Which DB?")
        self.assertEqual(code, 2)
        self.assertIn("--priority 2 needs --blocks", err)
        self.assertFalse((self.d / "ASKS").exists() and any((self.d / "ASKS").iterdir()))
        self.assertEqual(call("ask", "--kind", "hands", "--key", "p1", "--priority", "1", "--reason",
                              "money: card payments fail since 06:00", stdin="Inspect the billing alert\n```sh\nprintf billing-alert\n```")[0], 0)
        self.assertEqual(call("ask", "--kind", "decision", "--key", "p2", "--priority", "2", "--blocks", "Now: release 1.4",
                              stdin="Which DB?\nPostgres or SQLite.")[0], 0)
        self.assertEqual(call("ask", "--kind", "decision", "--key", "p3", stdin="Rename it?\nThe old name clashes.")[0], 0)
        self.assertEqual(call("ask", "--key", "fy", "--fyi", stdin="I will rotate the key tonight")[0], 0)
        read = lambda k: json.loads((self.d / "ASKS" / f"{k}.json").read_text())
        self.assertEqual(read("p1")["urgent"], {"reason": "money", "why": "card payments fail since 06:00"})
        self.assertEqual((read("p2")["priority"], read("p2")["blocks"]), (2, "Now: release 1.4"))
        self.assertEqual((read("p3")["priority"], "urgent" in read("p3"), "blocks" in read("p3")), (3, False, False))
        fy = read("fy")
        self.assertEqual((fy["priority"], fy["kind"], fy["recommend"], len(fy["options"])), (3, "fyi", "OK", 2))
        self.assertEqual(call("ask", "--withdraw", "p3", "--reason", "moot")[0], 0)

    def owner_note(self, nid, routed_to=None, hq=None, nonce=None):
        inbox = (hq or desk.DESK_ROOT / "hq") / "INBOX"
        folder = inbox / "triaged" if routed_to else inbox
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"2026-12-04-owner-fix-the-banner-{nid}.md").write_text(
            "---\ntitle: Fix the banner\nfrom: owner\nvia: portal\n" + (f"nonce: {nonce}\n" if nonce else "")
            + (f"routed_to: {routed_to}\n" if routed_to else "") + "---\nFix the banner\n")

    def test_a_reply_that_reads_like_a_p2_notice_gets_the_hint_naming_the_note(self):
        self.owner_note("3f9a1c", "Product / probe (hub-node/t9)")
        code, _, err = call("ask", "--key", "rl", "--reply-to", "3f9a1c", stdin="Portal flow is live on all three bots\n")
        self.assertEqual(code, 0)
        self.assertIn("hint: this reads like a notice standing policy P2 covers", err)
        self.assertIn('--asked-by "note 3f9a1c"', err)
        code, _, err = call("ask", "--key", "rq", "--reply-to", "3f9a1c", stdin="Which banner do you mean?\n")
        self.assertEqual((code, err), (0, ""))
        code, _, err = call("ask", "--key", "rf", "--reply-to", "3f9a1c", stdin="Rollout is live\nIt failed on lab-node.\n")
        self.assertEqual((code, err), (0, ""))

    def test_reply_to_a_note_is_an_fyi_answer_the_portal_shows_under_answers(self):
        self.owner_note("3f9a1c", "Product / probe (hub-node/t9)", nonce="a" * 24)
        self.assertEqual(call("ask", "--key", "re", "--reply-to", "3F9A1C", stdin="Yes, done in #42.\nMore.")[0], 0)
        ask = json.loads((self.d / "ASKS" / "re.json").read_text())
        self.assertEqual((ask["question"], ask["kind"], ask["recommend"]),
                         ("Answer to your note 3f9a1c: Yes, done in #42.\nMore.", "fyi", "OK"))
        self.assertEqual(call("ask", "--key", "re2", "--reply-to", "a" * 24, stdin="Answer to your note: as written")[0], 0)
        self.assertEqual(json.loads((self.d / "ASKS" / "re2.json").read_text())["question"],
                         f"Answer to your note {'a' * 24}: as written")
        self.assertEqual(call("ask", "--key", "re4", "--reply-to", "3f9a1c", "--done", stdin="Merged.")[0], 0)
        self.assertEqual(json.loads((self.d / "ASKS" / "re4.json").read_text())["question"],
                         "Answer to your note 3f9a1c (done): Merged.")
        self.assertIn("--done goes with --reply-to", call("ask", "--kind", "decision", "--key", "re5", "--done", stdin="x")[2])
        for bad in ("3f9a1", "zzzzzz", "file.md"):
            code, _, err = call("ask", "--key", "re3", "--reply-to", bad, stdin="x")
            self.assertEqual(code, 2, bad)
            self.assertIn("--reply-to takes the note's id", err)
        code, _, err = call("ask", "--close", "re", "--reply-to", "3f9a1c")
        self.assertIn("--reply-to goes with --key", err)

    def test_reply_title_rules_apply_to_the_text_not_the_generated_lead(self):
        note = "a" * 24
        self.owner_note("3f9a1c", "Product / probe (hub-node/t9)", nonce=note)
        title = "Banner: the new layout now fits on desktop and mobile phones"
        self.assertEqual(len(title), 60)
        for done in (False, True):
            with self.subTest(done=done):
                key = "re-done" if done else "re-open"
                flags = ("--done",) if done else ()
                lead = f"Answer to your note {note}{' (done)' if done else ''}: "
                code, _, err = call("ask", "--key", key, "--reply-to", note, *flags, stdin=title)
                self.assertEqual(code, 0, err)
                path = self.d / "ASKS" / f"{key}.json"
                self.assertEqual(json.loads(path.read_text())["question"], lead + title)
                self.assertEqual(desk.ask_problems(self.d, (self.d / "STATUS.md").read_text()), [])
                code, _, err = call("ask", "--key", key, "--reply-to", note, *flags, stdin=title + "...")
                self.assertEqual(code, 2)
                self.assertIn("ends in '...'", err)
                self.assertEqual(json.loads(path.read_text())["question"], lead + title)

    def test_ordinary_asks_do_not_get_the_reply_title_exception(self):
        title = "Answer to your note abc123: Banner: ship the layout?"
        for flags in (("--kind", "decision", "--option", "Tooling will ship it"), ("--fyi",)):
            with self.subTest(flags=flags):
                code, _, err = call("ask", "--key", "literal-prefix", *flags, stdin=title)
                self.assertEqual(code, 2)
                self.assertIn("with a short topic", err)
                self.assertFalse((self.d / "ASKS" / "literal-prefix.json").exists())

    def test_reply_to_refuses_a_note_not_routed_to_this_desk(self):
        self.owner_note("3f9a1c", "Product / probe (hub-node/t9)")
        self.owner_note("bbbbbb", "Tooling / tooling-lead (hub-node/t54)")
        self.owner_note("cccccc")
        self.owner_note("dddddd", "Product / product-lead (model-node/t162)")
        for nid, why in (("eeeeee", "HQ has no note from the owner with that id"),
                         ("bbbbbb", "was routed to Tooling / tooling-lead (hub-node/t54), not to this desk "
                                    "(Product / planner on hub-node)"),
                         ("cccccc", "is not routed to any desk yet"),
                         ("dddddd", "was routed to Product / product-lead (model-node/t162), not to this desk")):
            code, _, err = call("ask", "--key", f"re-{nid}", "--reply-to", nid, stdin="x")
            self.assertEqual(code, 2, nid)
            self.assertIn(f"--reply-to {nid}: ", err)
            self.assertIn(why, err)
            self.assertFalse((self.d / "ASKS" / f"re-{nid}.json").exists(), nid)
        self.assertEqual(call("ask", "--key", "re-ok", "--reply-to", "3f9a1c", stdin="x")[0], 0)

    def test_on_another_machine_the_reply_is_filed_without_reaching_hq(self):
        os.environ["DESK_MACHINE"] = "model-node"
        (self.world / "unreachable").write_text("hub-node\n")
        self.assertEqual(call("ask", "--key", "re", "--reply-to", "3f9a1c", "--done", stdin="x")[0], 0)
        ask = json.loads((self.d / "ASKS" / "re.json").read_text())
        self.assertEqual((ask["question"], ask["note_reply"]), ("Answer to your note 3f9a1c (done): x", True))
        calls = (self.world / "calls.log").read_text() if (self.world / "calls.log").exists() else ""
        self.assertNotIn("hub-node", calls)

    def test_an_open_ask_is_raised_and_lowered_in_place(self):
        call("ask", "--kind", "decision", "--key", "k", stdin="Ship it?\nThe tests pass.")
        code, out, _ = call("ask", "--key", "k", "--priority", "1", "--reason", "down: api 500s", stdin="")
        self.assertEqual(code, 0)
        self.assertIn("priority 3 -> 1", out)
        ask = json.loads((self.d / "ASKS" / "k.json").read_text())
        self.assertEqual((ask["priority"], ask["urgent"]["reason"], ask["question"]), (1, "down", "Ship it?\nThe tests pass."))
        call("ask", "--kind", "decision", "--key", "k", "--priority", "3", stdin="")
        ask = json.loads((self.d / "ASKS" / "k.json").read_text())
        self.assertEqual((ask["priority"], "urgent" in ask), (3, False))
        self.assertIn("already open since", call("ask", "--kind", "decision", "--key", "k", stdin="")[1])


class P1Alerts(taw.WatchPasses):
    def put_level(self, key, priority=1, reason="down", why="the site answers 502", question="Site down: restart?"):
        level = {"priority": priority} | ({"urgent": {"reason": reason, "why": why}} if priority == 1 else {})
        ask = desk.new_ask(key, question, ["A: restart", "B: wait"], desk.now_ms(), self.s4,
                           {"label": "Product / probe (model-node/t9)", "machine": "model-node", "terminal": "t9"},
                           meta=dict(desk.ask_meta(["A: restart", "B: wait"], priority=priority), level=level))
        (self.s4 / "ASKS").mkdir(exist_ok=True)
        (self.s4 / "ASKS" / f"{key}.json").write_text(json.dumps(ask))

    def close(self, key, state="closed"):
        path = self.s4 / "ASKS" / f"{key}.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), state=state)))

    def alerts(self):
        f = self.world / "alerts.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def config(self, **cfg):
        desk.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (desk.CONFIG_DIR / desk.ALERT_CONFIG).write_text(json.dumps(cfg))

    def setUp(self):
        super().setUp()
        self.config(quiet_hours="", portal_url="https://hq.example/portal")

    def test_a_new_p1_is_sent_once_and_its_answer_once(self):
        self.watch()
        self.put_level("site-down")
        self.put_level("which-db", priority=3)
        for _ in range(3):
            self.watch()
        sent = [a for a in self.alerts() if a["sent"]]
        self.assertEqual([(a["key"], a["state"]) for a in sent], [("ask-planner-site-down", "down")])
        self.assertEqual({a["key"] for a in self.alerts()}, {"ask-planner-site-down"})
        text = sent[0]["text"]
        for part in ("P1 down: Site down: restart?", "Product / planner", "Why: the site answers 502",
                     "Portal: https://hq.example/portal"):
            self.assertIn(part, text)
        self.close("site-down")
        self.watch()
        self.watch()
        sent = [(a["key"], a["state"]) for a in self.alerts() if a["sent"]]
        self.assertEqual(sent, [("ask-planner-site-down", "down"), ("ask-planner-site-down", "up")])
        self.assertIn("answered or withdrawn", self.alerts()[-1]["text"])
        self.assertEqual(len(self.alerts()), 4)
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertEqual(log.count("owner alert: ask-planner-site-down down"), 1)

    def test_raised_then_lowered_sends_down_then_up(self):
        self.put_level("k", priority=2)
        self.watch()
        self.assertEqual(self.alerts(), [])
        self.put_level("k", priority=1, reason="security", why="token in a public gist")
        self.watch()
        self.put_level("k", priority=2)
        self.watch()
        self.assertEqual([(a["state"], a["sent"]) for a in self.alerts()], [("down", True), ("up", True)])
        self.assertIn("lowered to priority 2", self.alerts()[-1]["text"])

    def test_quiet_hours_hold_money_but_not_down(self):
        h = dt.datetime.now(dt.timezone.utc).hour
        self.config(quiet_hours=f"{h:02d}:00-{(h + 2) % 24:02d}:00", timezone="UTC")
        self.put_level("refunds", reason="money", why="payments fail")
        self.put_level("site", reason="down")
        self.watch()
        self.watch()
        self.assertEqual({a["key"] for a in self.alerts()}, {"ask-planner-site"})
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertEqual(log.count("ask-planner-refunds held for quiet hours"), 1)
        self.config(quiet_hours="", timezone="UTC")
        self.watch()
        self.assertIn(("ask-planner-refunds", "down", True),
                      [(a["key"], a["state"], a["sent"]) for a in self.alerts()])

    def test_quiet_hours_are_the_owners_without_a_timezone_set(self):

        from unittest import mock
        from zoneinfo import ZoneInfo
        self.config(quiet_hours="22:00-07:00")
        la_23 = int(dt.datetime(2026, 12, 7, 23, 0, tzinfo=ZoneInfo("America/Tijuana")).timestamp() * 1000)
        self.assertEqual(dt.datetime.fromtimestamp(la_23 / 1000, dt.timezone.utc).hour, 7)
        self.assertTrue(desk.in_quiet_hours(la_23, desk.alert_config()))
        self.assertFalse(desk.in_quiet_hours(la_23 + 9 * HOUR, desk.alert_config()))
        with mock.patch.object(desk, "now_ms", lambda: la_23):
            self.put_level("refunds", reason="money", why="payments fail")
            self.watch()
        self.assertEqual(self.alerts(), [])
        self.assertIn("ask-planner-refunds held for quiet hours", (desk.STATE_DIR / "watch.log").read_text())

    def test_a_held_p1_answered_overnight_sends_nothing(self):
        self.config(quiet_hours="00:00-23:59", timezone="UTC")
        if not desk.in_quiet_hours(desk.now_ms(), desk.alert_config()):
            self.skipTest("the one minute outside the window")
        self.put_level("refunds", reason="money")
        self.watch()
        self.close("refunds", "withdrawn")
        self.watch()
        self.assertEqual(self.alerts(), [])

    def test_a_missing_command_is_one_log_line_and_harmless(self):
        os.environ["DESK_ALERT_CMD"] = str(self.tmp / "nowhere" / "herdr-telegram")
        self.put_level("a")
        self.put_level("b")
        self.watch()
        self.watch()
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertEqual(log.count("not found; P1 asks are not pushed"), 2)
        self.assertIn("baseline pass", log)
        (self.world / "no-alert-owner").write_text("")
        os.environ["DESK_ALERT_CMD"] = str(self.tmp / "bin" / "herdr-telegram")
        self.watch()
        self.assertIn("has no alert-owner command", (desk.STATE_DIR / "watch.log").read_text())
        self.assertEqual(self.alerts(), [])
        (self.world / "no-alert-owner").unlink()
        self.watch()
        self.assertEqual(sorted(a["key"] for a in self.alerts() if a["sent"]),
                         ["ask-planner-a", "ask-planner-b"])

    def test_an_unreachable_desk_does_not_clear_its_alert(self):
        self.put_level("site")
        self.watch()
        (self.world / "unreachable").write_text("model-node\n")
        self.watch()
        self.assertEqual([a["state"] for a in self.alerts()], ["down"])
        (self.world / "unreachable").unlink()
        self.close("site")
        self.watch()
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "up"])

    def test_asks_json_carries_the_level_fields(self):
        self.put_level("site", why="502s")
        self.put_ask("old-style", 1)
        self.watch()
        asks = {a["key"]: a for a in json.loads((self.hq / "data" / "asks.json").read_text())["asks"]}
        self.assertEqual(asks["site"]["urgent"], {"reason": "down", "why": "502s"})
        self.assertEqual((asks["old-style"]["priority"], "urgent" in asks["old-style"]), (2, False))


class PortalAcks(P1Alerts):


    def setUp(self):
        super().setUp()
        self._remote = desk.REMOTE_DESK
        desk.REMOTE_DESK = str(Path(__file__).resolve().parent.parent / "desk.py")
        self.answers = self.tmp / "portal-state" / "answers.jsonl"
        self.answers.parent.mkdir()
        self.answers.write_text("")
        self.n = 0

    def tearDown(self):
        desk.REMOTE_DESK = self._remote
        super().tearDown()

    def watch(self):
        code, out, _ = call("watch", "--registry", str(self.registry), "--out", str(self.hq),
                            "--answers", str(self.answers))
        self.assertEqual(code, 0)
        return out

    def ask(self, key):
        return json.loads((self.s4 / "ASKS" / f"{key}.json").read_text())

    def mark(self, kind, key, ago_s=0, **extra):
        self.n += 1
        mid = f"{self.n:024x}"
        at = desk.now_ms() - ago_s * 1000
        rec = {"type": kind, "id": mid, "ask_id": f"model-node:{self.s4}:{key}", "key": key,
               "desk": {"machine": "model-node", "path": str(self.s4), "label": "Product / planner"},
               "asked_at": self.ask(key)["asked_at"], "question": "Site down: restart?", "priority": 1,
               "reason": "down", "at": desk.iso(at), "at_ms": at, "by": "user2@example.invalid",
               "device": "192.0.2.2"} | extra
        self.log(rec)
        return mid

    def log(self, *recs):
        with open(self.answers, "a") as f:
            f.write("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in recs))

    def sent(self):
        return [(a["state"], a["text"]) for a in self.alerts() if a["sent"]]

    def test_ack_sends_one_up_and_stops_reminders(self):
        self.put_level("site")
        self.watch()
        self.watch()
        self.mark("ack", "site")
        for _ in range(3):
            self.watch()
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "down", "up"])
        self.assertIn("acknowledged in the portal", self.alerts()[-1]["text"])
        self.assertEqual(self.ask("site")["priority"], 1)
        self.close("site")
        self.watch()
        self.assertEqual(len(self.alerts()), 3)
        state = json.loads((desk.STATE_DIR / desk.ALERT_STATE).read_text())
        self.assertEqual((state["down"], state["acked"]), ({}, {}))

    def test_undo_of_the_ack_resumes_reminders(self):
        self.put_level("site")
        self.watch()
        aid = self.mark("ack", "site")
        self.watch()
        self.log({"type": "undo", "id": aid, "at": desk.iso(desk.now_ms())})
        self.watch()
        self.watch()
        self.assertEqual([s for s, _ in self.sent()], ["down", "up", "down"])
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "up", "down", "down"])
        self.assertIn("acknowledgement undone", (desk.STATE_DIR / "watch.log").read_text())

    def test_lower_waits_for_the_undo_window_then_lowers_and_sends_up(self):
        self.put_level("site")
        self.watch()
        lid = self.mark("lower", "site", ago_s=10, to=2, blocks="Now: release 1.4")
        self.watch()
        self.assertEqual([a["state"] for a in self.alerts()], ["down"])
        self.assertEqual(self.ask("site")["priority"], 1)
        rec = json.loads(self.answers.read_text().splitlines()[-1])
        rec.update(at_ms=rec["at_ms"] - desk.DELIVER_AFTER_MS, at=desk.iso(rec["at_ms"] - desk.DELIVER_AFTER_MS))
        self.answers.write_text(json.dumps(rec) + "\n")
        self.watch()
        ask = self.ask("site")
        self.assertEqual((ask["priority"], ask["blocks"], "urgent" in ask, ask["state"]),
                         (2, "Now: release 1.4", False, "open"))
        self.assertEqual(ask["portal_lower"]["id"], lid)
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "up"])
        self.assertIn("lowered to priority 2 in the portal", self.alerts()[-1]["text"])
        answers = {r["id"]: r for r in json.loads((self.hq / "data" / "answers.json").read_text())["answers"]}
        self.assertEqual((answers[lid]["state"], answers[lid]["kind"], answers[lid]["to"]), ("delivered", "lower", 2))
        self.watch()
        self.assertEqual(len(self.alerts()), 2)
        self.assertEqual(self.ask("site")["priority"], 2)

    def test_lower_to_3_and_its_repeat_changes_nothing(self):
        self.put_level("site")
        self.watch()
        lid = self.mark("lower", "site", ago_s=100, to=3)
        self.watch()
        self.assertEqual((self.ask("site")["priority"], "blocks" in self.ask("site")), (3, False))
        payload = desk.lower_payload(json.loads(self.answers.read_text().splitlines()[-1]))
        again = desk.apply_answer(self.s4, payload, desk.now_ms())
        self.assertEqual((again["id"], again["result"], again.get("repeat")), (lid, "delivered", True))
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "up"])

    def test_undone_lower_never_reaches_the_desk(self):
        self.put_level("site")
        self.watch()
        lid = self.mark("lower", "site", ago_s=100, to=3)
        self.log({"type": "undo", "id": lid, "at": desk.iso(desk.now_ms())})
        self.watch()
        self.watch()
        self.assertEqual(self.ask("site")["priority"], 1)
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "down", "down"])

    def test_a_lower_the_desk_refuses_still_counts_as_acknowledged(self):
        self.put_level("site")
        p = self.s4 / "ASKS" / "site.json"
        now = desk.now_ms()
        p.write_text(json.dumps(dict(self.ask("site"), asked_at=desk.iso(now - 120_000))))
        self.watch()
        self.mark("lower", "site", ago_s=100, to=3)
        p.write_text(json.dumps(dict(self.ask("site"), asked_at=desk.iso(desk.now_ms()))))

        self.watch()
        self.assertEqual(self.ask("site")["priority"], 1)
        self.assertEqual([a["state"] for a in self.alerts()], ["down", "down"])
        answers = json.loads((self.hq / "data" / "answers.json").read_text())["answers"]
        self.assertEqual(answers[0]["state"], "not_applied")
        self.assertIn("changed since the owner saw it", answers[0]["detail"])

    def test_unknown_malformed_and_old_lines_are_ignored(self):
        self.put_level("site")
        self.put_level("other", priority=3)
        self.watch()
        self.log("not json", json.dumps(["a list"]),
                 {"type": "ack", "id": "short", "ask_id": f"model-node:{self.s4}:site"},
                 {"type": "snooze", "id": "f" * 24, "ask_id": f"model-node:{self.s4}:site"},
                 {"type": "ack", "id": "e" * 24, "ask_id": "no-ask-id"},
                 {"type": "lower", "id": "d" * 24, "ask_id": f"model-node:{self.s4}:site", "to": 2},
                 {"type": "lower", "id": "c" * 24, "ask_id": f"model-node:{self.s4}:site", "to": 1, "blocks": "x"})
        self.mark("ack", "site", asked_at="2020-01-01T00:00:00Z")
        self.watch()
        self.watch()
        self.assertEqual([a["state"] for a in self.alerts()], ["down"] * 3)
        self.assertEqual(self.ask("site")["priority"], 1)
        self.assertEqual(desk.read_portal_answers(self.answers), {})
        answers = json.loads((self.hq / "data" / "answers.json").read_text())["answers"]
        self.assertEqual(answers, [])


class ActedAlerts(TmpCase):

    DESK = "/opt/demo/desks/tooling"
    NOON = int(dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    NIGHT = int(dt.datetime(2026, 12, 4, 23, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
    MIN = 60_000
    CFG = {"timezone": "UTC", "quiet_hours": "22:00-07:00", "portal_url": "https://hq.example/portal"}

    def setUp(self):
        super().setUp()
        self.asks = []

    def report(self, key, pr=7, run=None, files=None, why="a runner went away", repo="demo-org/x"):

        level, options = desk.acted_level(why)
        head = "c0ffee" + "0" * 34
        if files:
            act = {"kind": "workflow-push", "id": f"workflow-push:fix-ci:{head}", "files": files, "head": head,
                   "link": f"https://github.com/{repo}/commit/{head}", "run": None,
                   "undo": f"To undo: revert commit c0ffee0 on branch fix-ci: https://github.com/{repo}/commit/{head}"}
        else:
            act = {"kind": "rerun", "id": f"rerun:{run}:a1", "files": [], "head": head, "run": run,
                   "link": f"https://github.com/{repo}/actions/runs/{run}",
                   "undo": "Nothing to undo: it only ran the same tests again"}
        self.asks.append({"id": f"hub-node:{self.DESK}:{key}", "key": key, "options": options,
                          "question": f"Did something on {repo} pull request #{pr}\nWhy: {why}",
                          "desk": {"label": "Tooling / tooling", "machine": "hub-node", "path": self.DESK}, **level,
                          "acted": dict(act, repo=repo, pr=pr, branch="fix-ci", pr_url=None, state="done", why=why)})

    def page(self, now, marks=None):
        view = {"desks": [{"machine": "hub-node", "path": self.DESK, "reachable": True}], "asks": list(self.asks)}
        return desk.owner_alerts(view, now, self.CFG, marks=marks)

    def alerts(self):
        f = Path(os.environ["FAKE_HC"]) / "alerts.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def sent(self):
        return [a for a in self.alerts() if a["sent"]]

    def fail(self, on=True):
        f = Path(os.environ["FAKE_HC"]) / "alert-fail"
        f.write_text("x") if on else f.unlink()

    def test_a_failed_send_is_tried_again_and_a_sent_page_never_twice(self):
        self.report("acted-x-pr7-a", run=101)
        self.fail()
        log = self.page(self.NOON)
        self.assertEqual(self.sent(), [])
        self.assertTrue(any("did not go (not sent, retrying on a later run" in l for l in log), log)
        log = self.page(self.NOON + 2 * self.MIN)
        self.fail(False)
        for minute in range(4, 240, 2):
            self.page(self.NOON + minute * self.MIN)
        calls = self.alerts()
        self.assertEqual(len({c["key"] for c in calls}), 1)
        self.assertTrue(calls[0]["key"].startswith("bot-report-"))
        self.assertEqual([c["sent"] for c in calls], [False, False, True])
        self.assertEqual({c["state"] for c in calls}, {"down"})
        self.assertEqual({c["remind"] for c in calls}, {str(desk.ACTED_REMIND_MINUTES)})
        self.asks.pop()
        self.page(self.NOON + 5 * HOUR)
        self.assertEqual(len(self.alerts()), 3)

    def test_a_page_whose_outcome_was_lost_is_not_sent_again(self):

        self.report("acted-x-pr7-a", run=101)
        real = desk.alert_owner
        self.addCleanup(setattr, desk, "alert_owner", real)
        desk.alert_owner = lambda *a, **k: real(*a, **k)._replace(outcome="")
        self.page(self.NOON)
        desk.alert_owner = real
        self.page(self.NOON + 2 * self.MIN)
        self.page(self.NOON + 4 * self.MIN)
        self.assertEqual([c["sent"] for c in self.alerts()], [True, False])

    def test_after_a_page_that_did_not_go_the_next_pass_sends_one_page_listing_all(self):

        morning = int(dt.datetime(2026, 12, 5, 7, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
        self.report("acted-x-pr7-a", pr=7, run=101)
        self.fail()
        self.page(morning)
        first, = self.alerts()
        self.assertFalse(first["sent"])
        self.report("acted-x-pr7-b", pr=7, run=102)
        self.report("acted-x-pr8-a", pr=8, run=201)
        self.fail(False)
        log = self.page(morning + 2 * self.MIN)
        page, = self.sent()
        for run in (101, 102, 201):
            self.assertIn(f"run {run}", page["text"])
        self.assertNotEqual(page["key"], first["key"])
        self.assertTrue(any(f"page {first['key']} abandoned before it went" in l for l in log), log)
        for minute in range(4, 120, 2):
            self.page(morning + minute * self.MIN)
        self.assertEqual([c["key"] for c in self.alerts()], [first["key"], page["key"]])
        self.assertEqual(len(self.sent()), 1)

    def test_reports_out_of_sight_stay_on_the_one_page(self):

        self.report("acted-x-pr7-a", pr=7, run=101)
        self.fail()
        self.page(self.NOON)
        self.fail(False)
        self.report("acted-x-pr8-a", pr=8, run=201)
        gone = self.asks.pop(0)
        view = {"desks": [{"machine": "hub-node", "path": self.DESK, "reachable": False}], "asks": list(self.asks)}
        desk.owner_alerts(view, self.NOON + 2 * self.MIN, self.CFG)
        page, = self.sent()
        self.assertIn("run 101", page["text"])
        self.assertIn("run 201", page["text"])
        self.assertIn(gone["id"], desk.acted_paged_at())

    def test_reports_on_a_pull_request_just_paged_wait_ten_minutes_then_go_together(self):
        t0 = self.NOON
        self.report("acted-x-pr7-a", pr=7, run=101)
        when = {3: [("acted-x-pr7-b", 7, 102), ("acted-x-pr8-a", 8, 201)], 6: [("acted-x-pr7-c", 7, 103)]}
        pages = []
        for minute in range(0, 16):
            for key, pr, run in when.get(minute, []):
                self.report(key, pr=pr, run=run)
            before = len(self.sent())
            self.page(t0 + minute * self.MIN)
            pages += [(minute, s["text"]) for s in self.sent()[before:]]
        self.assertEqual([m for m, _ in pages], [0, 3, 10])
        self.assertIn("run 101", pages[0][1])
        self.assertIn("pull request #8: re-ran the failed tests of run 201", pages[1][1])
        self.assertNotIn("run 102", pages[1][1])
        for run in ("run 102", "run 103"):
            self.assertIn(run, pages[2][1])
        self.assertNotIn("run 101", pages[2][1])

    def test_quiet_hours_hold_them_all_for_one_page_after(self):
        self.report("acted-x-pr7-a", pr=7, run=101)
        log = self.page(self.NIGHT)
        self.report("acted-x-pr8-a", pr=8, run=201)
        for hour in range(1, 8):
            log += self.page(self.NIGHT + hour * HOUR)
        self.assertEqual(self.alerts(), [])
        self.assertEqual([l for l in log if "held" in l],
                         ["owner alert: ask-tooling-acted-x-pr7-a held: quiet hours",
                          "owner alert: ask-tooling-acted-x-pr8-a held: quiet hours"])
        self.page(self.NIGHT + 8 * HOUR)
        self.page(self.NIGHT + 9 * HOUR)
        page, = self.alerts()
        self.assertTrue(page["text"].startswith("Done by bots, 2 reports at once:"))
        self.assertIn("pull request #7", page["text"])
        self.assertIn("pull request #8", page["text"])

    def test_a_mixed_page_puts_workflow_edits_first_names_the_desk_and_says_how_to_undo(self):
        self.report("acted-x-pr7-a", pr=7, run=101, why="the network dropped")
        self.report("acted-x-pr8-a", pr=8, files=[".github/workflows/ci.yml"], why="pin the runner image")
        self.page(self.NOON)
        page, = self.alerts()
        text = page["text"]
        lines = text.split("\n")
        self.assertEqual(lines[:2], ["Done by bots, 2 reports at once:", "Workflow files changed:"])
        self.assertTrue(lines[2].startswith("- Tooling / tooling: demo-org/x pull request #8: changed workflow file "
                                            "ci.yml. Why: pin the runner image. To undo: revert commit c0ffee0 on "
                                            "branch fix-ci"), lines[2])
        self.assertEqual(lines[3], "Tests re-run:")
        self.assertEqual(lines[4], "- Tooling / tooling: demo-org/x pull request #7: re-ran the failed tests of run 101. "
                                   "Why: the network dropped. Nothing to undo: it only ran the same tests again")
        self.assertEqual(lines[5], "Only if it should stop: tap Object in the portal https://hq.example/portal")
        self.assertLessEqual(len(text), desk.ALERT_TEXT_MAX)
        for code in ("acted", "ask-", "rerun:", "workflow-push", "P1"):
            self.assertNotIn(code, text)
        self.assertNotIn("acted", page["key"])

    def test_one_report_alone_says_what_and_how_to_undo(self):
        self.report("acted-x-pr8-a", pr=8, files=[".github/workflows/ci.yml", ".github/workflows/lint.yml"])
        self.page(self.NOON)
        text = self.alerts()[0]["text"]
        self.assertEqual(text, "Done by a bot, reported at once:\nTooling / tooling: demo-org/x pull request #8: "
                               "changed workflow files ci.yml, lint.yml. Why: a runner went away. To undo: revert "
                               "commit c0ffee0 on branch fix-ci: https://github.com/demo-org/x/commit/c0ffee"
                               + "0" * 34 + "\nOnly if it should stop: tap Object in the portal https://hq.example/portal")

    def test_a_long_page_shortens_its_lines_and_drops_none_without_a_word(self):
        for n in range(4):
            self.report(f"acted-x-pr{n}-a", pr=10 + n, run=300 + n, why="x" * 150)
        self.page(self.NOON)
        text = self.alerts()[0]["text"]
        self.assertLessEqual(len(text), desk.ALERT_TEXT_MAX)
        self.assertIn("Details in the portal.", text)
        for n in range(4):
            self.assertIn(f"run {300 + n}", text)
        self.assertNotIn("x" * 20, text)
        self.asks.clear()
        for n in range(12):
            self.report(f"acted-y-pr{n}-a", pr=40 + n, run=400 + n, repo="demo-org/a-rather-long-repository-name")
        self.page(self.NOON + HOUR)
        text = self.alerts()[-1]["text"]
        self.assertLessEqual(len(text), desk.ALERT_TEXT_MAX)
        shown = sum(1 for n in range(12) if f"run {400 + n}" in text)
        self.assertIn(f"And {12 - shown} more in the portal.", text)
        self.assertGreater(shown, 0)

    def test_one_acknowledged_in_the_portal_before_its_page_is_not_paged(self):
        self.report("acted-x-pr7-a", run=101)
        self.page(self.NIGHT)
        a = self.asks[0]
        marks = {"m1": {"id": "m1", "type": "ack", "ask_id": a["id"], "asked_at": None}}
        self.page(self.NIGHT + 9 * HOUR, marks=marks)
        self.assertEqual(self.alerts(), [])
        paged = desk.acted_paged_at()
        self.assertEqual(paged, {a["id"]: self.NIGHT + 9 * HOUR})

    def down(self, key):

        self.asks.append({"id": f"hub-node:{self.DESK}:{key}", "key": key, "priority": 1, "options": ["Restart", "Wait"],
                          "urgent": {"reason": "down", "why": "the site answers 502"}, "question": "Site down: restart?\nx",
                          "desk": {"label": "Tooling / tooling", "machine": "hub-node", "path": self.DESK}})
        return desk.alert_key(self.asks[-1]["id"])

    def state(self):
        return json.loads((desk.STATE_DIR / desk.ALERT_STATE).read_text())

    def test_a_failure_in_the_bots_pages_costs_no_down_page_and_no_state(self):
        self.report("acted-x-pr7-a", run=101)
        key = self.down("site")
        with mock.patch.object(desk, "acted_alert_text", side_effect=RuntimeError("bad page")):
            log = self.page(self.NOON)
        self.assertTrue(any("bots' reports failed this pass (RuntimeError: bad page)" in l for l in log), log)
        self.assertEqual([(c["key"], c["state"], c["sent"]) for c in self.alerts()], [(key, "down", True)])
        self.assertIn(key, self.state()["down"])
        self.asks = [a for a in self.asks if a["key"] != "site"]
        self.page(self.NOON + 2 * self.MIN)
        self.assertEqual([(c["key"], c["state"]) for c in self.alerts()][-1], (key, "up"))
        self.assertTrue(any(c["key"].startswith("bot-report-") and c["sent"] for c in self.alerts()))

    def test_a_helper_that_raises_for_one_key_loses_no_other_page_or_its_state(self):
        bad, good = self.down("site-a"), self.down("site-b")
        real = desk.alert_owner

        def alert_owner(key, *a, **k):
            if key == bad:
                raise RuntimeError("helper broke")
            return real(key, *a, **k)

        with mock.patch.object(desk, "alert_owner", side_effect=alert_owner):
            log = self.page(self.NOON)
        self.assertTrue(any("RuntimeError: helper broke" in l for l in log), log)
        self.assertEqual(list(self.state()["down"]), [good])
        self.asks = []
        self.page(self.NOON + 2 * self.MIN)
        self.assertEqual([(c["key"], c["state"]) for c in self.alerts()], [(good, "down"), (good, "up")])

    def test_the_helpers_result_is_read_by_name(self):
        r = desk.AlertResult(True)
        self.assertEqual((r.ok, r.line, r.outcome), (True, None, ""))
        self.report("acted-x-pr7-a", run=101)
        key = self.down("site")
        with mock.patch.object(desk, "alert_owner", return_value=desk.AlertResult(True, None, "down sent")) as call:
            self.page(self.NOON)
        self.assertEqual(sorted(c.args[1] for c in call.call_args_list), ["down", "down"])
        self.assertIn(key, self.state()["down"])

    def test_the_time_of_its_page_is_kept_for_the_expiry(self):
        self.report("acted-x-pr7-a", run=101)
        self.fail()
        self.page(self.NOON)
        self.assertEqual(desk.acted_paged_at(), {})
        self.fail(False)
        self.page(self.NOON + 5 * self.MIN)
        self.assertEqual(desk.acted_paged_at(), {self.asks[0]["id"]: self.NOON + 5 * self.MIN})
