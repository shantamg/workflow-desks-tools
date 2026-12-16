# Review source
'test reminder edit'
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
POND = {"machine": "garden-bot", "path": "/opt/demo/desks/garden/pond", "label": "Garden / pond"}

POND_DESK = {"machine": POND["machine"], "path": POND["path"], "label": POND["label"]}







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
        inside = any(n.split(".", 1)[0] in PORTAL_CLASSES for n in names)
        if inside and not names & WRITERS:
            WATCH["stray"].append((event, os.fsdecode(path), sorted(n for n in names if "." in n)))
    except Exception:
        WATCH["stray"].append((event, "audit hook failed", []))


sys.addaudithook(_ledger_audit)


class EditTests(Server):
    def setUp(self):
        super().setUp()
        self.desks.append(POND)
        self.write_data("desks", self.desks)
        pond = {"id": f"{POND['machine']}:{POND['path']}", "label": POND["label"]}
        self.notes.save(ID1, "Decide on the Pat workflow\nAsk Pat about the pump", "2026-12-04", pond, tp.NOW)
        self.notes.save(ID2, "Plant the bulbs", "2026-12-04", None, tp.NOW)
        self.notes.save(ID3, "Remind me to call the vet", None, None, tp.NOW)
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        self.write_data("reminders", [dict(reminder(ID1, "2026-12-04", "Decide on the Pat workflow"), desk=POND_DESK),
                                      dict(reminder(ID2, "2026-12-04", "Plant the bulbs"), desk=None)])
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

    def records(self):
        return portal.read_jsonl(self.cfg.state / "reminders.jsonl")

    def edit(self, rid=ID1, **fields):
        return self.post("/reminder", dict({"token": self.token(), "id": rid, "due": "2026-12-04", "do": "edit"},
                                           **fields))

    def test_each_due_card_has_edit_or_comment_with_its_text(self):
        page = self.page()
        card = page.split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        self.assertIn("<summary>Edit or comment</summary>", card)
        self.assertIn('name="text" rows="3"', card)
        self.assertIn(">Decide on the Pat workflow\nAsk Pat about the pump</textarea>", card)
        self.assertIn('name="comment"', card)
        self.assertIn('name="do" value="edit">Save</button>', card)

    def test_save_changes_the_text_keeps_the_old_and_files_his_words_for_the_desk(self):
        status, j = self.edit(text="Decide on the pump workflow", comment="Pat is not a person; a mix-up.")
        self.assertEqual((status, j["ok"], j["kind"], j["again"]), (200, True, "reminder_edit", False))
        self.assertIn("Changed: Decide on the pump workflow · sent to the desk", j["toast"])

        self.assertIn('<span class="utitle">Decide on the pump workflow</span>', j["card"])
        self.assertIn('<p class="dchange">You changed this</p>', j["card"])
        self.assertIn("What you first wrote</summary><p>Decide on the Pat workflow\nAsk Pat about the pump</p>",
                      j["card"])
        [rec] = self.records()
        self.assertEqual((rec["type"], rec["note"], rec["due"], rec["text"], rec["comment"]),
                         ("edit", ID1, "2026-12-04", "Decide on the pump workflow", "Pat is not a person; a mix-up."))

        data = self.ledger.read_bytes()
        self.assertTrue(data.startswith(self.first))
        [filed] = [json.loads(l) for l in data[len(self.first):].decode().splitlines()]
        self.assertEqual((filed["nonce"], filed["kind"], filed["due"], filed["for"], filed["reminder"]),
                         (rec["filed"], "note", None, "Garden / pond", ID1))
        md = (self.hq / "INBOX" / filed["file"]).read_text()
        self.assertIn("for: Garden / pond (garden-bot:/opt/demo/desks/garden/pond)\n", md)
        self.assertIn(f"reminder: {ID1}\n", md)
        self.assertIn("About my reminder “Decide on the Pat workflow” (a1a1a1): Pat is not a person", md)
        self.assertIn("It now reads:\nDecide on the pump workflow\n\nIt read:\nDecide on the Pat workflow", md)
        self.assertIn("desk reminder withdraw a1a1a1", md)

        card = self.page().split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        self.assertIn('<span class="utitle">Decide on the pump workflow</span>', card)

        [r, _] = desk.due_reminders(desk.read_portal_log(self.ledger),
                                    desk.read_portal_log(self.cfg.state / "reminders.jsonl"), "2026-12-04")
        self.assertEqual((r["title"], r["first_text"], r["changes"][0]["reason"]),
                         ("Decide on the pump workflow", "Decide on the Pat workflow\nAsk Pat about the pump",
                          "Pat is not a person; a mix-up."))

    def test_a_double_tap_saves_once(self):
        token = self.token()
        fields = {"token": token, "id": ID1, "due": "2026-12-04", "do": "edit", "text": "New", "comment": "c"}
        self.post("/reminder", fields)
        status, j = self.post("/reminder", fields)
        self.assertEqual((status, j["again"]), (200, True))
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(self.ledger.read_bytes()[len(self.first):].splitlines()), 1)

    def test_a_comment_alone_changes_no_text(self):
        status, j = self.edit(text="Decide on the Pat workflow\nAsk Pat about the pump", comment="Wrong name.")
        self.assertEqual(status, 200)
        [rec] = self.records()
        self.assertEqual((rec["type"], "text" in rec, rec["comment"]), ("comment", False, "Wrong name."))
        self.assertIn("Comment saved: Decide on the Pat workflow", j["toast"])

    def test_nothing_to_save_and_not_due(self):
        status, j = self.edit(text="Decide on the Pat workflow\nAsk Pat about the pump", comment=" ")
        self.assertEqual(status, 400)
        self.assertIn("Change the reminder's text or write a comment first.", j["error"])
        status, _ = self.edit(rid="d4" * 12, text="x")
        self.assertEqual(status, 409)
        self.assertEqual((self.records(), self.ledger.read_bytes()), ([], self.first))

    def test_the_longest_edit_and_comment_file_a_note_that_fits(self):
        text, comment = "T" * portal.MAX_TEXT, "C" * portal.MAX_TEXT
        status, j = self.edit(text=text, comment=comment)
        self.assertEqual(status, 200, j)
        [rec] = self.records()
        self.assertEqual((rec["text"], rec["comment"]), (text, comment))
        [filed] = [json.loads(l) for l in self.ledger.read_bytes()[len(self.first):].decode().splitlines()]
        self.assertEqual(filed["nonce"], rec["filed"])
        self.assertLessEqual(len(filed["text"]), portal.MAX_TEXT)
        self.assertIn("cut to fit a note", filed["text"])
        self.assertIn("desk reminder withdraw a1a1a1", filed["text"])

    def test_a_note_that_cannot_be_filed_records_nothing(self):
        with mock.patch.object(portal, "reminder_note", return_value=" "):
            status, _ = self.edit(text="Decide on the pump workflow", comment="c")
        self.assertEqual(status, 400)
        self.assertEqual((self.records(), self.ledger.read_bytes()), ([], self.first))

    def test_a_retry_files_the_note_the_record_names(self):
        fields = {"token": self.token(), "id": ID1, "due": "2026-12-04", "do": "edit",
                  "text": "Decide on the pump workflow", "comment": "Pat is not a person"}
        with mock.patch.object(portal.Notes, "save", side_effect=OSError("disk full")):
            try:
                self.post("/reminder", fields)
            except OSError:
                pass
        self.assertEqual(self.ledger.read_bytes(), self.first)
        status, j = self.post("/reminder", fields)
        self.assertEqual((status, j["again"]), (200, True))
        [filed] = [json.loads(l) for l in self.ledger.read_bytes()[len(self.first):].decode().splitlines()]
        self.assertIn("Pat is not a person", filed["text"])
        self.assertIn("It now reads:\nDecide on the pump workflow", filed["text"])

    def test_a_long_accented_edit_fits_in_one_post(self):
        text, comment = "é" * portal.MAX_TEXT, "ü" * portal.MAX_TEXT
        status, j = self.edit(text=text, comment=comment)
        self.assertEqual(status, 200, j)
        [rec] = self.records()
        self.assertEqual((rec["text"], rec["comment"]), (text, comment))

    def test_a_comment_goes_to_the_exact_desk_the_watch_resolved(self):

        twin = {"machine": "other-bot", "path": "/opt/demo/desks/garden/pond", "label": "Garden / pond"}
        self.write_data("desks", [d for d in self.desks if d is not POND] + [twin])
        self.edit(comment="Wrong name.")
        filed = json.loads(self.ledger.read_bytes()[len(self.first):])
        self.assertEqual(filed["for"], "Garden / pond")
        md = (self.hq / "INBOX" / filed["file"]).read_text()
        self.assertIn("for: Garden / pond (garden-bot:/opt/demo/desks/garden/pond)\n", md)
        self.assertNotIn("other-bot", md)

    def write_reminders(self, items, seq):
        (self.hq / "data" / "reminders.json").write_text(json.dumps(
            {"generated_at": portal.iso(tp.NOW), "reminders": items, "seq": seq}))

    def test_his_records_follow_every_change_the_watch_has_seen(self):
        self.write_reminders([dict(reminder(ID1, "2026-12-04", "Decide on the Pat workflow"), desk=POND_DESK)], 41)
        self.edit(comment="first")
        self.edit(comment="second")
        self.assertEqual([r["seq"] for r in self.records()], [42, 43])

    def test_his_seq_follows_lead_changes_the_watch_has_not_shown_yet(self):

        with open(self.hq / "REMINDER-CHANGES.jsonl", "w") as f:
            for n in (1, 2):
                f.write(json.dumps({"type": "edit", "id": str(n) * 24, "note": ID1, "seq": n, "text": f"Lead {n}",
                                    "reason": "r", "at": portal.iso(DAY_9AM), "by": {"desk": "Garden / pond"}}) + "\n")
        self.write_reminders([dict(reminder(ID1, "2026-12-04", "Decide on the Pat workflow"), desk=POND_DESK)], 0)
        status, j = self.edit(text="Owner later", comment="c")
        self.assertEqual((status, self.records()[0]["seq"]), (200, 3))
        self.assertIn('<span class="utitle">Owner later</span>', j["card"])

        [r, _] = desk.due_reminders(desk.read_portal_log(self.ledger),
                                    desk.read_portal_log(self.cfg.state / "reminders.jsonl"), "2026-12-04",
                                    desk.read_jsonl(self.hq / "REMINDER-CHANGES.jsonl"))
        self.assertEqual(r["title"], "Owner later")

    def test_an_equal_seq_is_a_tie_his_edit_stands_on_the_card_as_in_the_replay(self):
        reminders = portal.Handler.portal.reminders
        reminders._take({"type": "edit", "id": "e" * 24, "note": ID1, "due": "2026-12-04", "seq": 2,
                         "text": "His text", "at": portal.iso(DAY_9AM)})
        lead_only = dict(reminder(ID1, "2026-12-04", "Lead text"), text="Lead text",
                         changes=[{"type": "edit", "id": "9" * 24, "seq": 2, "by": "Garden / pond"}])
        self.assertEqual(reminders.shown_text(lead_only)["text"], "His text")
        notes = [{"nonce": ID1, "due": "2026-12-04", "kind": "reminder", "title": "t", "text": "t"}]
        [r] = desk.due_reminders(notes, [{"type": "edit", "id": "e" * 24, "note": ID1, "due": "2026-12-04",
                                         "seq": 2, "text": "His text"}], "2026-12-04",
                                 [{"type": "edit", "id": "9" * 24, "note": ID1, "seq": 2, "text": "Lead text"}])
        self.assertEqual(r["text"], "His text")

    def test_his_edit_shows_at_once_after_a_lead_edit_in_the_same_second(self):
        same = portal.iso(DAY_9AM)
        changed = reminder(ID1, "2026-12-04", "Decide on the pump workflow")
        changed.update(text="Decide on the pump workflow", first_text="Decide on the Pat workflow",
                       changes=[{"type": "edit", "id": "9" * 24, "seq": 1, "by": "Garden / pond", "at": same,
                                 "reason": "no Pat", "was": "Decide on the Pat workflow"}])
        self.write_reminders([changed], 1)
        status, j = self.edit(text="Decide on the filter", comment="c")
        self.assertEqual(status, 200, j)
        rec = self.records()[0]
        self.assertEqual((rec["at"], rec["seq"]), (same, 2))
        self.assertIn('<span class="utitle">Decide on the filter</span>', j["card"])

        changed["changes"].append({"type": "edit", "id": rec["id"], "seq": 2, "by": "owner", "at": same,
                                   "reason": "c", "was": "Decide on the pump workflow"})
        changed.update(text="Decide on the watch's text", title="Decide on the watch's text")
        self.write_reminders([changed], 2)
        card = self.page().split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        self.assertIn('<span class="utitle">Decide on the watch&#x27;s text</span>', card)

        changed["changes"] = [c for c in changed["changes"] if c["id"] != rec["id"]] + [
            {"type": "edit", "id": "8" * 24, "seq": 3, "by": "Garden / pond", "at": "2026-12-04T00:00:00Z",
             "reason": "r", "was": "x"}]
        changed.update(text="The lead's later text", title="The lead's later text")
        self.write_reminders([changed], 3)
        card = self.page().split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        self.assertIn('<span class="utitle">The lead&#x27;s later text</span>', card)

    def test_stale_unchanged_textarea_is_only_a_comment(self):
        card = self.page().split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        base = card.split('name="base" value="')[1].split('"')[0]
        changed = dict(reminder(ID1, "2026-12-04", "Corrected text"), text="Corrected text", desk=POND_DESK)
        self.write_reminders([changed], 1)
        status, result = self.edit(text="Decide on the Pat workflow\nAsk Pat about the pump", base=base,
                                   comment="Thanks")
        self.assertEqual(status, 200, result)
        self.assertEqual(self.records()[0]["type"], "comment")
        self.assertIn("Corrected text", result["card"])

    def test_undated_withdrawal_before_watch_routes_comment_to_the_resolved_desk(self):
        rid = "d4" * 12
        portal.Handler.portal.notes.save(rid, "Remind me to test the filter", None,
                                         {"id": f"{POND['machine']}:{POND['path']}", "label": POND["label"]}, tp.NOW)
        by = {"machine": desk.HQ_MACHINE, "path": str(self.hq), "desk": "HQ / Headquarters"}
        desk.reminder_change(self.hq, self.cfg.state, "withdraw", rid, None, "not needed", by,
                             DAY_9AM * 1000)
        status, result = self.edit(rid=rid, due="", comment="Thanks for checking")
        self.assertEqual(status, 200, result)
        filed = portal.Handler.portal.notes.by_nonce[self.records()[0]["filed"]]
        self.assertEqual(filed["for"], POND["label"])
        md = (self.hq / "INBOX" / filed["file"]).read_text()
        self.assertIn(f"for: {POND['label']} ({POND['machine']}:{POND['path']})", md)

    def test_desk_edit_of_active_undated_reminder_updates_when_after_watch(self):
        by = {"machine": desk.HQ_MACHINE, "path": str(self.hq), "desk": "HQ / Headquarters"}
        desk.reminder_change(self.hq, self.cfg.state, "edit", ID3, "Remind me to water plants",
                             "changed plan", by, DAY_9AM * 1000)
        due, withdrawn, undated = desk.mark_reminders(self.hq, self.cfg.state, DAY_9AM * 1000)
        desk.write_json(self.hq / "data" / "reminders.json",
                        {"reminders": due, "withdrawn": withdrawn, "undated": undated, "seq": 1})
        page = self.page()
        card = page.split(f'id="when-{ID3}"')[1].split('<div class="dcard')[0]
        self.assertIn("Remind me to water plants", card)
        self.assertNotIn("Remind me to call the vet", card)
        self.assertNotIn(f'id="due-{ID3}"', page)

    def test_edited_undated_withdrawal_returns_to_when_with_new_text(self):
        ledger = self.hq / "REMINDER-CHANGES.jsonl"
        ledger.write_text(json.dumps({"type": "withdraw", "note": ID3, "seq": 1,
                                      "reason": "no longer needed", "desk": None}) + "\n")
        self.assertIn(f'id="due-{ID3}"', self.page())
        status, result = self.edit(rid=ID3, due="", text="Remind me to test the filter")
        self.assertEqual(status, 200, result)
        self.assertIn(f'id="when-{ID3}"', result["card"])
        self.assertIn("Remind me to test the filter", result["card"])
        self.assertIn(f'id="when-{ID3}"', result["panel"])
        self.assertNotIn(f'id="due-{ID3}"', result["panel"])
        page = self.page()
        self.assertIn(f'id="when-{ID3}"', page)
        card = page.split(f'id="when-{ID3}"')[1].split('<div class="dcard')[0]
        self.assertIn("Remind me to test the filter", card)
        self.assertNotIn("Remind me to call the vet", card)
        self.assertNotIn(f'id="due-{ID3}"', page)

    def test_legacy_undated_withdrawal_waits_for_watch_before_edit(self):
        ledger = self.hq / "REMINDER-CHANGES.jsonl"
        ledger.write_text(json.dumps({"type": "withdraw", "note": ID3, "reason": "legacy"}) + "\n")
        status, result = self.edit(rid=ID3, due="", comment="thanks")
        self.assertEqual(status, 409, result)
        self.assertEqual(self.records(), [])

    def test_withdrawal_landing_before_record_lock_is_not_hidden(self):
        ledger = self.hq / "REMINDER-CHANGES.jsonl"
        record = portal.Reminders.record

        def withdraw_first(reminders, rec):
            ledger.write_text(json.dumps({"type": "withdraw", "note": ID3, "seq": 1,
                                          "reason": "not needed", "desk": None}) + "\n")
            return record(reminders, rec)

        with mock.patch.object(portal.Reminders, "record", autospec=True, side_effect=withdraw_first):
            status, result = self.post("/reminder", {"token": self.token(), "id": ID3, "due": "", "do": "none"})
        self.assertEqual(status, 409, result)
        self.assertEqual(self.records(), [])
        self.assertIn("withdrew this: not needed", self.page())

    def test_a_note_without_a_desk_goes_to_hq(self):
        self.edit(rid=ID2, comment="Too early for bulbs.")
        filed = json.loads(self.ledger.read_bytes()[len(self.first):])
        self.assertEqual((filed["for"], filed["kind"]), (None, "note"))

    def test_a_lead_correction_shows_who_and_why(self):
        changed = reminder(ID1, "2026-12-04", "Decide on the pump workflow")
        changed.update(text="Decide on the pump workflow", first_text="Decide on the Pat workflow",
                       changes=[{"type": "edit", "by": "Garden / pond", "at": "2026-12-04T16:00:00Z",
                                 "reason": "you said Pat is not a person", "was": "Decide on the Pat workflow"}])
        self.write_data("reminders", [changed])
        card = self.page().split(f'id="due-{ID1}"')[1]
        self.assertIn('<p class="dchange">Garden / pond corrected this: you said Pat is not a person</p>', card)
        self.assertIn("What you first wrote</summary><p>Decide on the Pat workflow</p>", card)

    def test_a_withdrawn_reminder_shows_the_reason_until_got_it(self):
        gone = dict(reminder(ID1, "2026-12-04", "Decide on the Pat workflow"),
                    withdrawn={"by": "Garden / pond", "at": "2026-12-04T16:00:00Z", "reason": "a miscommunication"})
        undated = dict(reminder(ID3, None, "Remind me to call the vet"),
                       withdrawn={"by": "HQ / Headquarters", "at": "2026-12-04T16:00:00Z", "reason": "done already"})
        (self.hq / "data" / "reminders.json").write_text(json.dumps(
            {"generated_at": portal.iso(tp.NOW), "reminders": [], "withdrawn": [gone, undated]}))
        page = self.page()
        self.assertNotIn('id="when"', page)
        card = page.split(f'id="due-{ID1}"')[1].split('<div class="dcard')[0]
        self.assertIn('<span class="dwhen">Withdrawn</span>', card)
        self.assertIn('<p class="dchange">Garden / pond withdrew this: a miscommunication</p>', card)
        self.assertIn('value="done">Got it</button>', card)
        self.assertNotIn('value="snooze"', card)
        status, j = self.post("/reminder", {"token": self.token(), "id": ID3, "due": "", "do": "done"})
        self.assertEqual((status, j["note"]), (200, ID3))
        status, j = self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04", "do": "done"})
        self.assertEqual(status, 200)
        self.assertEqual([(r["type"], r["note"], r["due"]) for r in self.records()],
                         [("done", ID3, None), ("done", ID1, "2026-12-04")])
        self.assertNotIn('id="due"', self.page())

    def test_edit_revives_a_withdrawn_reminder_before_watch_and_later_withdraw_wins(self):
        ledger = self.hq / "REMINDER-CHANGES.jsonl"
        first = {"type": "withdraw", "note": ID1, "seq": 1, "reason": "first",
                 "at": portal.iso(DAY_9AM), "by": {"desk": "Garden / pond"}}
        ledger.write_text(json.dumps(first) + "\n")
        self.assertIn("Garden / pond withdrew this: first", self.page())
        status, result = self.edit(text="Still decide it")
        self.assertEqual(status, 200, result)
        self.assertIn("Still decide it", result["card"])
        self.assertNotIn("Withdrawn", result["card"])
        with ledger.open("a") as f:
            f.write(json.dumps(dict(first, seq=3, reason="later")) + "\n")
        page = self.page()
        self.assertEqual(page.count(f'id="due-{ID1}"'), 1)
        self.assertIn("Garden / pond withdrew this: later", page)

    def test_a_stale_when_on_a_withdrawn_reminder_is_refused(self):
        undated = dict(reminder(ID3, None, "Remind me to call the vet"),
                       withdrawn={"by": "HQ / Headquarters", "at": "2026-12-04T16:00:00Z", "reason": "done already"})
        (self.hq / "data" / "reminders.json").write_text(json.dumps(
            {"generated_at": portal.iso(tp.NOW), "reminders": [], "withdrawn": [undated]}))
        for do, to in (("when", "2026-12-09"), ("none", "")):
            status, _ = self.post("/reminder", {"token": self.token(), "id": ID3, "do": do, "to": to})
            self.assertEqual(status, 409, do)
        self.assertEqual(self.records(), [])

    def test_the_script_swaps_in_the_edited_card(self):
        js = self.req("GET", "/app.js", tp.owner())[2].decode()
        self.assertIn("function edited(f,j){var c=f.closest('.dcard')", js)
        self.assertIn("HQSwap({view:'reminder:'+target.id", js)


class OneRecordPath(EditTests):


    ROUTES = [("done", ID1, "2026-12-04", {}), ("snooze", ID1, "2026-12-04", {"to": "2026-12-09"}),
              ("when", ID3, "", {"to": "2026-12-09"}), ("none", ID3, "", {}),
              ("edit", ID1, "2026-12-04", {"text": "New text", "comment": "why"}),
              ("edit", ID1, "2026-12-04", {"comment": "only a comment"})]

    def test_a_refused_record_writes_nothing_anywhere(self):
        inbox = sorted(p.name for p in (self.hq / "INBOX").iterdir())
        refuse = mock.patch.object(portal.Reminders, "record", side_effect=portal.Invalid("refused by the test", 503))
        with refuse as rec:
            for kind, rid, due, extra in self.ROUTES:
                status, j = self.post("/reminder", dict({"token": self.token(), "id": rid, "due": due, "do": kind},
                                                        **extra))
                self.assertEqual((status, j["error"]), (503, "refused by the test"), kind)
        self.assertEqual(rec.call_count, len(self.ROUTES))
        self.assertEqual(self.ledger.read_bytes(), self.first)
        self.assertFalse((self.cfg.state / "reminders.jsonl").exists())
        self.assertEqual(sorted(p.name for p in (self.hq / "INBOX").iterdir()), inbox)

    def test_every_route_records_once_and_never_rewrites_a_note(self):

        for kind, rid, due, extra in [self.ROUTES[4], self.ROUTES[5], self.ROUTES[1], self.ROUTES[2],
                                      ("done", ID2, "2026-12-04", {})]:
            with mock.patch.object(portal.Reminders, "record", autospec=True,
                                   side_effect=portal.Reminders.record) as rec:
                status, j = self.post("/reminder", dict({"token": self.token(), "id": rid, "due": due, "do": kind},
                                                        **extra))
            self.assertEqual((status, rec.call_count), (200, 1), (kind, j))
            self.assertTrue(self.ledger.read_bytes().startswith(self.first), kind)
        self.assertEqual([r["type"] for r in self.records()], ["edit", "comment", "snooze", "when", "done"])

    def test_no_reminder_code_decides_a_desk_by_label_or_space(self):

        tree = ast.parse(Path(portal.__file__).read_text())
        bad = []
        for scope in [tree] + [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            for fn in [n for n in scope.body if isinstance(n, ast.FunctionDef)]:
                name = f"{getattr(scope, 'name', '')}.{fn.name}".lstrip(".")
                if "reminder" not in name.lower() and "due" not in fn.name:
                    continue
                for node in ast.walk(fn):
                    src = ast.unparse(node) if isinstance(node, (ast.Compare, ast.Call)) else ""
                    if isinstance(node, ast.Call) and not src.startswith(("re.", "SESSION_REF")):
                        continue
                    if any(w in src for w in ("label", "space", "routed", "SESSION_REF", "'for'", "state_of")):
                        bad.append(f"{name}: {src[:80]}")
        self.assertEqual(bad, [])

    def test_the_audit_catches_a_route_writing_a_ledger_around_the_writers(self):
        original = portal.Handler._reminder_edit

        def sneaky(handler, form, nonce, now):
            with handler.portal.notes.ledger.open("a") as fh:
                fh.write("")
            return original(handler, form, nonce, now)
        with mock.patch.object(portal.Handler, "_reminder_edit", sneaky):
            self.edit(comment="c")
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
