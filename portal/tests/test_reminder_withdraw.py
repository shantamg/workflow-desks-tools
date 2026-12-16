# Review source
'test reminder withdraw'
import ast
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)
from test_reminders_push import Server, reminder

portal, desk = tp.portal, tp.desk

ID1, ID2, ID3 = "a1" * 12, "b2" * 12, "c3" * 12
DAY_9AM = int(dt.datetime(2026, 12, 4, 17, 0, tzinfo=dt.timezone.utc).timestamp())






LEDGERS = ("notes.jsonl", "reminders.jsonl")
WRITERS = {"Notes.save", "Notes.save_voice", "Reminders.record"}
PORTAL_CLASSES = {n for n, v in vars(portal).items() if isinstance(v, type) and v.__module__ == portal.__name__}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
WATCH = {"on": False, "stray": []}


def _ledger_audit(event, args):
    if not WATCH["on"]:
        return
    try:
        if event == "open":
            path, mode, flags = args
            writes = bool(set(mode) & set("wax+")) if isinstance(mode, str) else bool((flags or 0) & WRITE_FLAGS)
        elif event in ("os.rename", "os.replace"):
            path, writes = args[1], True
        elif event == "os.truncate":
            path, writes = args[0], True
        else:
            return
        if not writes or isinstance(path, int) or not os.fsdecode(path).endswith(LEDGERS):
            return
        names, frame = set(), sys._getframe(1)
        while frame:
            names.add(frame.f_code.co_qualname)
            frame = frame.f_back
        if any(n.split(".", 1)[0] in PORTAL_CLASSES for n in names) and not names & WRITERS:
            WATCH["stray"].append((event, os.fsdecode(path), sorted(n for n in names if "." in n)))
    except Exception:
        WATCH["stray"].append((event, "audit hook failed", []))


sys.addaudithook(_ledger_audit)


def gone(nid, due, title, by="Garden / pond", reason="a miscommunication"):

    return dict(reminder(nid, due, title), withdrawn={"by": by, "at": "2026-12-04T16:00:00Z", "reason": reason})


class WithdrawnTests(Server):
    def setUp(self):
        super().setUp()
        self.notes.save(ID1, "Decide on the Pat workflow", "2026-12-04", None, tp.NOW)
        self.notes.save(ID2, "Plant the bulbs", "2026-12-04", None, tp.NOW)
        self.notes.save(ID3, "Remind me to call the vet", None, None, tp.NOW)
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        self.ledger = self.cfg.state / "notes.jsonl"
        self.first = self.ledger.read_bytes()
        self.clock = mock.patch.object(portal.time, "time", return_value=DAY_9AM)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        WATCH["stray"].clear()
        WATCH["on"] = True
        self.addCleanup(self.no_stray_ledger_writes)

    def no_stray_ledger_writes(self):
        WATCH["on"] = False
        self.assertEqual(WATCH["stray"], [], "a ledger written around Notes.save / Reminders.record")

    def write_reminders(self, due, withdrawn):
        (self.hq / "data" / "reminders.json").write_text(json.dumps(
            {"generated_at": portal.iso(tp.NOW), "reminders": due, "withdrawn": withdrawn}))

    def records(self):
        return portal.read_jsonl(self.cfg.state / "reminders.jsonl")

    def tap(self, rid, due, do, **extra):
        return self.post("/reminder", dict({"token": self.token(), "id": rid, "due": due, "do": do}, **extra))

    def card(self, rid):
        return self.page().split(f'id="due-{rid}"')[1].split('<div class="dcard')[0]

    def test_a_withdrawn_reminder_shows_who_and_why_with_got_it(self):
        self.write_reminders([reminder(ID2, "2026-12-04", "Plant the bulbs")],
                             [gone(ID1, "2026-12-04", "Decide on the Pat workflow")])
        page = self.page()
        self.assertIn('<h2 id="due-h">Due <span class="count">2</span></h2>', page)
        card = self.card(ID1)
        self.assertIn('class="dcard dgone"', page)
        self.assertIn('<span class="dwhen">Withdrawn</span><span class="utitle">Decide on the Pat workflow</span>',
                      card)
        self.assertIn('<p class="dchange">Garden / pond withdrew this: a miscommunication</p>', card)
        self.assertIn('value="done">Got it</button>', card)
        self.assertNotIn('value="snooze"', card)
        self.assertIn('value="snooze"', self.card(ID2))

    def test_got_it_is_one_done_record_and_the_card_goes(self):
        self.write_reminders([], [gone(ID1, "2026-12-04", "Decide on the Pat workflow"),
                                  gone(ID3, None, "Remind me to call the vet", by="HQ / Headquarters")])
        page = self.page()
        self.assertNotIn('id="when"', page)
        status, j = self.tap(ID3, "", "done")
        self.assertEqual((status, j["note"]), (200, ID3))
        status, j = self.tap(ID1, "2026-12-04", "done")
        self.assertEqual(status, 200)
        status, j = self.tap(ID1, "2026-12-04", "done")
        self.assertEqual(status, 409)
        self.assertEqual([(r["type"], r["note"], r["due"]) for r in self.records()],
                         [("done", ID3, None), ("done", ID1, "2026-12-04")])
        self.assertNotIn('id="due"', self.page())
        self.assertEqual(self.ledger.read_bytes(), self.first)

    def test_a_stale_form_cannot_snooze_or_date_a_withdrawn_reminder(self):
        self.write_reminders([], [gone(ID1, "2026-12-04", "Decide on the Pat workflow"),
                                  gone(ID3, None, "Remind me to call the vet")])
        status, _ = self.tap(ID1, "2026-12-04", "snooze", to="2026-12-09")
        self.assertEqual(status, 409)
        for do, to in (("when", "2026-12-09"), ("none", "")):
            status, _ = self.tap(ID3, "", do, to=to)
            self.assertEqual(status, 409, do)
        status, _ = self.tap(ID1, "2026-12-05", "done")
        self.assertEqual(status, 409)
        self.assertEqual(self.records(), [])

    def test_view_uses_one_withdrawal_snapshot_when_a_lead_withdraws_mid_request(self):
        self.write_reminders([reminder(ID1, "2026-12-04", "Decide on the Pat workflow"),
                              reminder(ID2, "2026-12-04", "Plant the bulbs")], [])
        ledger = self.hq / "REMINDER-CHANGES.jsonl"
        read = portal.lead_withdraws

        def withdraw_after_read(hq, edits=None):
            snapshot = read(hq, edits)
            if not ledger.exists():
                ledger.write_text(json.dumps({"type": "withdraw", "note": ID1, "reason": "done elsewhere",
                                              "at": "2026-12-04T16:00:00Z",
                                              "by": {"desk": "Garden / pond"}}) + "\n")
            return snapshot

        with mock.patch.object(portal, "lead_withdraws", side_effect=withdraw_after_read):
            page = self.page()
        self.assertEqual(page.count(f'id="due-{ID1}"'), 1)
        panel = page.split('id="reminders"', 1)[1].split("</summary>", 1)[0]
        self.assertIn('<span class="count">3</span>', panel)
        self.assertIn('value="snooze"', page.split(f'id="due-{ID1}"', 1)[1].split('<div class="dcard', 1)[0])

        next_page = self.page()
        self.assertEqual(next_page.count(f'id="due-{ID1}"'), 1)
        panel = next_page.split('id="reminders"', 1)[1].split("</summary>", 1)[0]
        self.assertIn('<span class="count">3</span>', panel)
        self.assertIn("Garden / pond withdrew this: done elsewhere", next_page)

    def test_a_withdraw_counts_at_once_before_the_next_watch_pass(self):

        self.write_reminders([reminder(ID1, "2026-12-04", "Decide on the Pat workflow"),
                              reminder(ID2, "2026-12-04", "Plant the bulbs")], [])
        with open(self.hq / "REMINDER-CHANGES.jsonl", "w") as f:
            for nid, why in ((ID1, "a miscommunication"), (ID3, "done already"), (ID1, "a later one")):
                f.write(json.dumps({"type": "withdraw", "id": nid[:2] * 12, "note": nid, "reason": why,
                                    "at": "2026-12-04T16:00:00Z", "by": {"desk": "Garden / pond"}}) + "\n")
        page = self.page()
        self.assertNotIn('id="when"', page)
        undated = self.card(ID3)
        self.assertIn('<span class="dwhen">Withdrawn</span><span class="utitle">Remind me to call the vet</span>',
                      undated)
        self.assertIn("Garden / pond withdrew this: done already", undated)
        self.assertIn('name="due" value=""', undated)
        card = self.card(ID1)
        self.assertIn('<span class="dwhen">Withdrawn</span>', card)
        self.assertIn("Garden / pond withdrew this: a miscommunication", card)
        self.assertIn('value="snooze"', self.card(ID2))

        self.assertEqual(self.tap(ID1, "2026-12-04", "snooze", to="2026-12-09")[0], 409)
        for do, to in (("when", "2026-12-09"), ("none", "")):
            self.assertEqual(self.tap(ID3, "", do, to=to)[0], 409, do)
        self.assertEqual(self.records(), [])

        with self.assertRaises(portal.Invalid):
            portal.Handler.portal.reminders.tap("f" * 24, "snooze", {"id": ID1, "due": "2026-12-04", "title": "t"},
                                                "2026-12-09", DAY_9AM)
        status, _ = self.tap(ID1, "2026-12-04", "done")
        self.assertEqual(status, 200)
        status, _ = self.tap(ID3, "", "done")
        self.assertEqual(status, 200)
        self.assertEqual([(r["type"], r["note"], r["due"]) for r in self.records()],
                         [("done", ID1, "2026-12-04"), ("done", ID3, None)])
        self.assertNotIn('id="due-' + ID3, self.page())

    def test_a_withdrawn_entry_without_its_reason_is_not_shown(self):
        bad = reminder(ID1, "2026-12-04", "Decide on the Pat workflow")
        self.write_reminders([], [bad, dict(bad, id="zz" * 12)])
        self.assertNotIn('id="due"', self.page())

    def test_the_audit_catches_a_route_writing_a_ledger_around_the_writers(self):
        self.write_reminders([], [gone(ID1, "2026-12-04", "Decide on the Pat workflow")])
        original = portal.Handler._reminder

        def sneaky(handler, form, nonce, now):
            with handler.portal.notes.ledger.open("a") as fh:
                fh.write("")
            return original(handler, form, nonce, now)
        with mock.patch.object(portal.Handler, "_reminder", sneaky):
            self.tap(ID1, "2026-12-04", "done")
        self.assertTrue(any(path.endswith("notes.jsonl") for _e, path, _n in WATCH["stray"]), WATCH["stray"])
        WATCH["stray"].clear()

    def test_only_the_ledger_writers_open_them_for_writing(self):

        tree = ast.parse(Path(portal.__file__).read_text())
        scopes = [(n.name, n) for n in tree.body if isinstance(n, ast.ClassDef)] + [("", tree)]
        found = set()
        for owner, scope in scopes:
            for fn in [n for n in scope.body if isinstance(n, ast.FunctionDef)]:
                for call in [c for c in ast.walk(fn) if isinstance(c, ast.Call)]:
                    src = ast.unparse(call)
                    target = ast.unparse(call.args[0]) if call.args else ""
                    names_file = "notes.jsonl" in src or "reminders.jsonl" in src
                    own = (owner in ("Notes", "Reminders") and "self.ledger" in target
                           or "notes.ledger" in target or "reminders.ledger" in target)
                    if not (names_file or own):
                        continue
                    mode = call.args[1].value if len(call.args) > 1 and isinstance(call.args[1], ast.Constant) else ""
                    writes = (src.startswith("open(") and set(str(mode)) & set("wax+")) or any(
                        w in src for w in (".write_text(", ".write_bytes(", "write_file(", "atomic_write(", "replace("))
                    if writes:
                        found.add(f"{owner}.{fn.name}" if owner else fn.name)
        self.assertEqual(found, {"Notes.save", "Notes.save_voice", "Reminders.record"})


if __name__ == "__main__":
    unittest.main()
