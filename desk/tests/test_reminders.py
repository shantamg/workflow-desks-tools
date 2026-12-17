# Review source
'test reminders'
import ast
import datetime as dt
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from test_desk import IsolatedCase, TmpCase, call, desk

LA = ZoneInfo("America/Tijuana")
ID1, ID2, ID3 = "a1" * 12, "b2" * 12, "c3" * 12


def at(text, tz=dt.timezone.utc):

    return int(dt.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp() * 1000)


def note(nid, due, title, created="2026-12-01T10:00:00Z", kind="reminder"):

    return {"nonce": nid, "file": f"2026-12-01-owner-x-{nid[:6]}.md", "created": created, "kind": kind,
            "due": due, "for": None, "title": title, "text": title}


def tap(kind, nid, due, to=None, tid="f" * 24):
    rec = {"type": kind, "id": tid, "note": nid, "due": due, "title": "t", "at": "2026-12-04T17:00:00Z"}
    if to:
        rec["to"] = to
    return rec


class Pure(IsolatedCase):
    def test_owner_today_is_los_angeles(self):
        self.assertEqual(desk.owner_today(at("2026-12-04 07:59")), "2026-12-03")
        self.assertEqual(desk.owner_today(at("2026-12-04 08:00")), "2026-12-04")
        self.assertEqual(desk.owner_today(at("2026-07-04 07:00")), "2026-07-04")

    def test_due_on_or_before_today_only(self):
        notes = [note(ID1, "2026-12-04", "Today"), note(ID2, "2026-12-05", "Tomorrow"),
                 note(ID3, "2026-12-01", "Late", created="2026-11-20T00:00:00Z")]
        got = desk.due_reminders(notes, [], "2026-12-04")
        self.assertEqual([(r["id"], r["due"], r["title"]) for r in got],
                         [(ID3, "2026-12-01", "Late"), (ID1, "2026-12-04", "Today")])

    def test_notes_without_a_real_date_or_id_are_not_reminders(self):
        notes = [note(ID1, None, "no date"), note(ID2, "2026-02-30", "not a date"), note("x", "2026-12-01", "bad id"),
                 note(ID3, "12/01/2026", "wrong shape")]
        self.assertEqual(desk.due_reminders(notes, [], "2026-12-04"), [])

    def test_done_closes_snooze_moves_and_stale_taps_do_nothing(self):
        notes = [note(ID1, "2026-12-04", "One"), note(ID2, "2026-12-03", "Two")]
        self.assertEqual(desk.due_reminders(notes, [tap("done", ID1, "2026-12-04")], "2026-12-04")[0]["id"], ID2)
        snoozed = [tap("snooze", ID2, "2026-12-03", "2026-12-06")]
        self.assertEqual([r["id"] for r in desk.due_reminders(notes, snoozed, "2026-12-05")], [ID1])
        self.assertEqual([(r["id"], r["due"]) for r in desk.due_reminders(notes, snoozed, "2026-12-06")],
                         [(ID1, "2026-12-04"), (ID2, "2026-12-06")])

        stale = snoozed + [tap("done", ID2, "2026-12-03", tid="e" * 24)]
        self.assertEqual([r["id"] for r in desk.due_reminders(notes, stale, "2026-12-06")], [ID1, ID2])

        closed = snoozed + [tap("done", ID2, "2026-12-06", tid="e" * 24)]
        self.assertEqual([r["id"] for r in desk.due_reminders(notes, closed, "2026-12-07")], [ID1])

    def test_a_reminder_with_no_date_waits_for_when_and_none_keeps_it_a_note(self):
        notes = [note(ID1, None, "Call mom"), note(ID2, None, "Plain", kind="note"), note(ID3, None, "Not one")]
        self.assertEqual(desk.due_reminders(notes, [], "2026-12-04"), [])
        taps = [tap("when", ID1, None, "2026-12-05"), tap("none", ID3, None, tid="e" * 24),
                tap("when", ID2, None, "2026-12-05", tid="d" * 24), tap("when", ID3, None, "2026-12-05", tid="c" * 24)]
        self.assertEqual(desk.due_reminders(notes, taps, "2026-12-04"), [])
        self.assertEqual([(r["id"], r["due"]) for r in desk.due_reminders(notes, taps, "2026-12-05")],
                         [(ID1, "2026-12-05")])

        again = taps + [tap("when", ID1, None, "2026-12-09", tid="b" * 24), tap("done", ID1, "2026-12-05", tid="a" * 24)]
        self.assertEqual(desk.due_reminders(notes, again, "2026-12-10"), [])

    def test_master_line(self):
        r = {"id": ID1, "due": "2026-12-01", "title": "Call the plumber", "file": "f.md"}
        self.assertEqual(desk.reminder_master_line(r, "2026-12-04"),
                         "- Reminder due 2026-12-01, 3 days late: Call the plumber (owner's portal note `f.md`; "
                         "he taps Done or Snooze on the HQ page)")
        self.assertIn("Reminder due today: Call", desk.reminder_master_line(dict(r, due="2026-12-04"), "2026-12-04"))
        self.assertIn("1 day late", desk.reminder_master_line(dict(r, due="2026-12-03"), "2026-12-04"))

    def test_mark_without_a_portal_state_marks_nothing(self):
        self.assertEqual(desk.mark_reminders("/nonexistent", None, at("2026-12-04 12:00")), ([], [], []))


class Watch(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)}]}))
        self.state = self.tmp / "portal-state"
        self.state.mkdir()
        self.answers = self.state / "answers.jsonl"
        self.write("notes.jsonl", [note(ID1, "2026-12-04", "Renew the <domain>"), note(ID2, "2026-12-10", "Later")])
        self.watch(at("2026-12-03 20:00"))

    def write(self, name, recs, mode="w"):
        with open(self.state / name, mode) as f:
            f.write("".join(json.dumps(r) + "\n" for r in recs))

    def watch(self, now):
        return desk.watch(self.registry, self.hq, "hub-node", now=now, answers=self.answers)

    def due(self):
        return json.loads((self.hq / "data" / "reminders.json").read_text())["reminders"]

    def waiting(self):
        text = (self.hq / "MASTER.md").read_text()
        return text.split("## Waiting on owner\n", 1)[1].split("\n## ", 1)[0]

    def events(self, kind="reminder_due"):
        lines = (self.hq / "data" / "events.jsonl").read_text().splitlines()
        return [e for e in map(json.loads, lines) if e["kind"] == kind]

    def test_marked_due_on_its_date_in_owner_time(self):
        self.watch(at("2026-12-04 07:58"))
        self.assertEqual(self.due(), [])
        self.assertNotIn("Reminder due", self.waiting())
        events, _ = self.watch(at("2026-12-04 08:00"))
        self.assertEqual([(r["id"], r["due"], r["title"], r["marked_at"]) for r in self.due()],
                         [(ID1, "2026-12-04", "Renew the <domain>", "2026-12-04T08:00:00Z")])
        self.assertEqual([e["id"] for e in events], [f"reminder_due:{ID1}:2026-12-04"])
        self.assertEqual(events[0]["text"], 'owner\'s reminder due 2026-12-04: "Renew the <domain>" '
                                            "(waiting on him: Done or Snooze on the HQ page)")
        self.assertIn("- Reminder due today: Renew the <domain> (owner's portal note", self.waiting())
        self.assertIn("reminders.json", (self.hq / "data" / "README.md").read_text())

    def test_repeated_passes_change_nothing(self):
        self.watch(at("2026-12-04 09:00"))
        first, waiting = self.due(), self.waiting()
        for minutes in (2, 4, 6):
            events, _ = self.watch(at("2026-12-04 09:00") + minutes * 60_000)
            self.assertEqual(events, [])
            self.assertEqual(self.due(), first)
            self.assertEqual(self.waiting(), waiting)
        self.assertEqual(len(self.events()), 1)

        events, _ = self.watch(at("2026-12-05 17:00"))
        self.assertEqual(events, [])
        self.assertEqual(self.due(), first)
        self.assertIn("- Reminder due 2026-12-04, 1 day late: Renew", self.waiting())

    def test_done_takes_it_away_and_snooze_brings_it_back_on_the_new_date(self):
        self.watch(at("2026-12-04 17:00"))
        self.write("reminders.jsonl", [tap("snooze", ID1, "2026-12-04", "2026-12-06")])
        events, _ = self.watch(at("2026-12-04 17:02"))
        self.assertEqual((events, self.due()), ([], []))
        self.assertNotIn("Reminder due", self.waiting())
        events, _ = self.watch(at("2026-12-06 08:01"))
        self.assertEqual([e["id"] for e in events], [f"reminder_due:{ID1}:2026-12-06"])
        self.assertEqual([(r["due"], r["marked_at"]) for r in self.due()], [("2026-12-06", "2026-12-06T08:01:00Z")])
        self.write("reminders.jsonl", [tap("done", ID1, "2026-12-06", tid="d" * 24)], "a")
        events, _ = self.watch(at("2026-12-06 08:03"))
        self.assertEqual((events, self.due()), ([], []))
        self.assertEqual(len(self.events()), 2)

    def test_a_pass_that_cannot_read_the_portal_does_not_announce_again(self):
        self.watch(at("2026-12-04 17:00"))
        os.rename(self.state / "notes.jsonl", self.state / "notes.away")
        self.watch(at("2026-12-04 17:02"))
        self.assertEqual(self.due(), [])
        os.rename(self.state / "notes.away", self.state / "notes.jsonl")
        events, _ = self.watch(at("2026-12-04 17:04"))
        self.assertEqual(events, [])
        self.assertEqual(len(self.due()), 1)
        self.assertEqual(len(self.events()), 1)

    def test_desk_master_cli_reads_the_portal_state_beside_the_answer_log(self):
        self.assertEqual(desk.PORTAL_ANSWERS.parent.name, "hq-portal")



def lead(kind, nid, at, reason="r", text=None, by="Garden / pond", tid="9" * 24):

    rec = {"type": kind, "id": tid, "note": nid, "reason": reason, "at": at,
           "by": {"desk": by, "space": by.split(" / ")[0], "machine": "garden-bot", "path": "/d", "session": "s"}}
    if text is not None:
        rec["text"] = text
    return rec


def owner_edit(nid, due, at, text=None, comment=None, tid="8" * 24):

    rec = {"type": "edit" if text else "comment", "id": tid, "note": nid, "due": due, "at": at, "title": "t",
           "filed": "7" * 24}
    if text:
        rec["text"] = text
    if comment:
        rec["comment"] = comment
    return rec


class Changes(IsolatedCase):


    def setUp(self):
        self.notes = [note(ID1, "2026-12-04", "Decide on the Pat workflow"), note(ID2, None, "Ask Pat")]

    def test_his_edit_replaces_the_text_and_keeps_what_it_said(self):
        taps = [owner_edit(ID1, "2026-12-04", "2026-12-04T18:00:00Z", "Decide on the pond workflow\nno Pat",
                           comment="Pat is not a person")]
        [r] = desk.due_reminders(self.notes, taps, "2026-12-04")
        self.assertEqual((r["title"], r["text"], r["first_text"]),
                         ("Decide on the pond workflow", "Decide on the pond workflow\nno Pat",
                          "Decide on the Pat workflow"))
        self.assertEqual([(c["type"], c["by"], c["reason"], c["was"]) for c in r["changes"]],
                         [("edit", "owner", "Pat is not a person", "Decide on the Pat workflow")])

        self.assertEqual(desk.due_reminders(self.notes, taps + [tap("done", ID1, "2026-12-04")], "2026-12-04"), [])

    def test_a_comment_only_adds_to_the_history(self):
        [r] = desk.due_reminders(self.notes, [owner_edit(ID1, "2026-12-04", "2026-12-04T18:00:00Z",
                                                         comment="wrong name")], "2026-12-04")
        self.assertEqual((r["title"], r["changes"][0]["type"], r["changes"][0]["reason"]),
                         ("Decide on the Pat workflow", "comment", "wrong name"))

    def test_a_lead_edit_shows_the_desk_and_the_reason(self):
        changes = [lead("edit", ID1, "2026-12-04T19:00:00Z", "you said Pat is not a person", "Decide on the workflow")]
        [r] = desk.due_reminders(self.notes, [], "2026-12-04", changes)
        self.assertEqual(r["title"], "Decide on the workflow")
        self.assertEqual((r["changes"][-1]["by"], r["changes"][-1]["reason"]),
                         ("Garden / pond", "you said Pat is not a person"))

    def test_withdraw_leaves_due_until_he_taps_got_it(self):
        changes = [lead("withdraw", ID1, "2026-12-04T19:00:00Z", "a miscommunication"),
                   lead("withdraw", ID2, "2026-12-04T19:00:00Z", "same", tid="6" * 24)]
        self.assertEqual(desk.due_reminders(self.notes, [], "2026-12-04", changes), [])
        gone = desk.withdrawn_reminders(self.notes, [], "2026-12-04", changes)
        self.assertEqual([(r["id"], r["due"], r["withdrawn"]["by"], r["withdrawn"]["reason"]) for r in gone],
                         [(ID2, None, "Garden / pond", "same"), (ID1, "2026-12-04", "Garden / pond", "a miscommunication")])

        self.assertEqual(len(desk.withdrawn_reminders(self.notes, [], "2026-12-03", changes)), 1)
        got = [tap("done", ID1, "2026-12-04", tid="5" * 24), tap("done", ID2, None, tid="4" * 24)]
        self.assertEqual(desk.withdrawn_reminders(self.notes, got, "2026-12-04", changes), [])

        back = [owner_edit(ID1, "2026-12-04", "2026-12-04T20:00:00Z", "Still decide it")]
        [r] = desk.due_reminders(self.notes, back, "2026-12-04", changes)
        self.assertEqual((r["title"], "withdrawn" in r), ("Still decide it", False))

    def test_the_order_of_his_taps_and_a_withdraw_does_not_matter(self):

        w = lead("withdraw", ID1, "2026-12-04T19:00:00Z")
        for taps in ([tap("snooze", ID1, "2026-12-04", "2026-12-06")], [tap("done", ID1, "2026-12-04")]):
            for at_ in ("2026-12-04T18:00:00Z", "2026-12-04T20:00:00Z"):
                taps = [dict(t, at=at_) for t in taps]
                states = desk.reminder_states(self.notes, taps, [w])[ID1]
                self.assertEqual((states["due"], states["done"], states["withdrawn"]["reason"]),
                                 ("2026-12-06", False, "r") if taps[0]["type"] == "snooze" else
                                 ("2026-12-04", True, "r"))

        taps = [tap("snooze", ID1, "2026-12-04", "2026-12-06")]
        self.assertEqual(desk.due_reminders(self.notes, taps, "2026-12-06", [w]), [])
        self.assertEqual([r["due"] for r in desk.withdrawn_reminders(self.notes, taps, "2026-12-06", [w])],
                         ["2026-12-06"])

    def test_the_first_withdraw_stands(self):
        two = [lead("withdraw", ID1, "2026-12-04T19:00:00Z", "first"), lead("withdraw", ID1, "2026-12-04T19:01:00Z", "second")]
        [r] = desk.withdrawn_reminders(self.notes, [], "2026-12-04", two)
        self.assertEqual(r["withdrawn"]["reason"], "first")


    def test_active_undated_edit_is_projected_separately(self):
        changes = [lead("edit", ID2, "2026-12-04T19:00:00Z", text="Water plants")]
        due, withdrawn, undated = desk.reminder_projection(self.notes, [], "2026-12-04", changes)
        self.assertEqual([r["id"] for r in due], [ID1])
        self.assertEqual(withdrawn, [])
        self.assertEqual([(r["id"], r["title"], r["text"]) for r in undated], [(ID2, "Water plants", "Water plants")])

    def test_each_ledger_holds_only_its_own_kinds_of_change(self):

        changes = [lead("done", ID1, "2026-12-04T19:00:00Z") | {"due": "2026-12-04"},
                   lead("snooze", ID1, "2026-12-04T19:00:00Z") | {"due": "2026-12-04", "to": "2026-12-09"}]
        taps = [{"type": "withdraw", "id": "3" * 24, "note": ID1, "due": "2026-12-04", "at": "2026-12-04T19:00:00Z"}]
        self.assertEqual([r["id"] for r in desk.due_reminders(self.notes, taps, "2026-12-04", changes)], [ID1])

        changes = [lead("withdraw", ID1, "2026-12-04T19:00:00Z"),
                   lead("edit", ID1, "2026-12-04T19:05:00Z", text="x", tid="2" * 24)]
        [r] = desk.withdrawn_reminders(self.notes, [], "2026-12-04", changes)
        self.assertEqual(r["title"], "Decide on the Pat workflow")

    def test_changes_replay_in_seq_order_never_by_clock(self):

        early, late = "2026-12-04T08:00:00Z", "2026-12-04T20:00:00Z"
        his = [owner_edit(ID1, "2026-12-04", early, "His text") | {"seq": 2}]
        theirs = [lead("edit", ID1, late, text="The lead's text") | {"seq": 1}]
        [r] = desk.due_reminders(self.notes, his, "2026-12-04", theirs)
        self.assertEqual((r["title"], [(c["by"], c["seq"]) for c in r["changes"]]),
                         ("His text", [("Garden / pond", 1), ("owner", 2)]))
        his[0]["seq"], theirs[0]["seq"] = 1, 2
        [r] = desk.due_reminders(self.notes, his, "2026-12-04", theirs)
        self.assertEqual(r["title"], "The lead's text")

    def test_a_tie_is_two_changes_made_at_once_and_his_stands(self):
        withdraw = lead("withdraw", ID1, "2026-12-04T19:00:00Z", "no such plan") | {"seq": 3}
        his = [owner_edit(ID1, "2026-12-04", "2026-12-04T19:00:00Z", "Decide it after all") | {"seq": 3}]
        [r] = desk.due_reminders(self.notes, his, "2026-12-04", [withdraw])
        self.assertEqual((r["title"], "withdrawn" in r), ("Decide it after all", False))

        [r] = desk.withdrawn_reminders(self.notes, his, "2026-12-04", [withdraw | {"seq": 4}])
        self.assertEqual(r["withdrawn"]["reason"], "no such plan")

    def test_his_taps_from_before_seq_come_first_in_their_order(self):
        taps = [tap("snooze", ID1, "2026-12-04", "2026-12-06", tid="1" * 24),
                owner_edit(ID1, "2026-12-06", "2026-12-04T09:00:00Z", "Snoozed then changed") | {"seq": 5}]
        changes = [lead("edit", ID1, "2026-12-01T00:00:00Z", text="The lead's text") | {"seq": 1}]
        [r] = desk.due_reminders(self.notes, taps, "2026-12-06", changes)
        self.assertEqual((r["due"], r["title"]), ("2026-12-06", "Snoozed then changed"))
        self.assertEqual(desk.reminders_seq(taps, changes), 5)


class LeadCommands(TmpCase):


    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(desk, "REMOTE_DESK", str(Path(__file__).with_name("local_cli.py"))))
        self.hq = desk.DESK_ROOT / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        (self.hq / "INBOX" / "triaged").mkdir(parents=True)
        self.pond = desk.DESK_ROOT / "garden" / "pond"
        call("init", str(self.pond), "--space", "Garden", "--title", "pond")
        self.other = desk.DESK_ROOT / "garden" / "shed"
        call("init", str(self.other), "--space", "Other", "--title", "shed")
        self.state = desk.PORTAL_ANSWERS.parent
        self.state.mkdir(parents=True)
        n1 = note(ID1, "2026-12-04", "Decide on the Pat workflow")
        n2 = dict(note(ID2, "2026-12-04", "Pond: pick a filter"), **{"for": "Garden / pond"})
        self.notes = self.state / "notes.jsonl"
        self.notes.write_text("".join(json.dumps(n) + "\n" for n in (n1, n2)))

        (self.hq / "data").mkdir(exist_ok=True)
        (self.hq / "data" / "desks.json").write_text(json.dumps({"desks": [
            {"machine": "garden-bot", "path": str(self.pond), "label": "Garden / pond",
             "live_sessions": ["garden-bot/t9"]},
            {"machine": "garden-bot", "path": str(self.other), "label": "Other / shed", "live_sessions": []}]}))
        (self.hq / "INBOX" / "triaged" / n1["file"]).write_text(
            "---\ntitle: t\nfrom: owner\nvia: portal\nrouted_to: Garden / pond (garden-bot/t9)\n---\nDecide\n")

        (self.hq / "INBOX" / n2["file"]).write_text(
            f"---\ntitle: t\nfrom: owner\nvia: portal\nfor: Garden / pond (garden-bot:{self.pond})\n---\nPond\n")
        self.before = hashlib.sha256(self.notes.read_bytes()).hexdigest()

    def run_at(self, where, machine, *argv):
        os.environ["DESK_MACHINE"] = machine
        self.cd(where)
        return call("reminder", *argv)

    def changes(self):
        path = self.hq / "REMINDER-CHANGES.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def test_the_desk_it_was_routed_to_edits_it_from_its_own_machine(self):
        code, out, err = self.run_at(self.pond, "garden-bot", "edit", ID1[:6], "--text", "Decide on the workflow",
                                     "--reason", "the owner said Pat is not a person")
        self.assertEqual(code, 0, err)
        self.assertIn(f"reminder {ID1[:6]} (Decide on the Pat workflow) changed by Garden / pond", out)
        [rec] = self.changes()
        self.assertEqual((rec["type"], rec["note"], rec["text"], rec["reason"], rec["by"]["desk"],
                          rec["by"]["machine"]),
                         ("edit", ID1, "Decide on the workflow", "the owner said Pat is not a person",
                          "Garden / pond", "garden-bot"))
        self.assertEqual(rec["desk"], {"machine": "garden-bot", "path": str(self.pond), "label": "Garden / pond"})
        self.assertEqual(rec["seq"], 1)
        calls = (Path(os.environ["FAKE_HC"]) / "calls.log").read_text()
        self.assertIn("exec --on hub-node --timeout", calls)
        self.assertEqual(hashlib.sha256(self.notes.read_bytes()).hexdigest(), self.before)

    def test_the_desk_it_was_for_withdraws_it_and_hq_may_change_any(self):
        code, out, err = self.run_at(self.pond, "garden-bot", "withdraw", ID2, "--reason", "a miscommunication")
        self.assertEqual(code, 0, err)
        code, _, err = self.run_at(self.pond, "garden-bot", "withdraw", ID2, "--reason", "again")
        self.assertIn("withdrawn already by Garden / pond", err)
        code, out, err = self.run_at(self.hq, "hub-node", "edit", ID1, "--text", "HQ's text", "--reason", "x")
        self.assertEqual(code, 0, err)
        self.assertEqual([(c["type"], c["by"]["desk"]) for c in self.changes()],
                         [("withdraw", "Garden / pond"), ("edit", "HQ / Headquarters")])

    def test_another_desk_may_not(self):
        code, _, err = self.run_at(self.other, "garden-bot", "withdraw", ID1[:6], "--reason", "mine now")
        self.assertNotEqual(code, 0)
        self.assertIn(f"is for Garden / pond (garden-bot:{self.pond}), not Other / shed (garden-bot:{self.other})",
                      err)
        code, _, err = self.run_at(self.other, "garden-bot", "edit", ID2[:6], "--text", "x", "--reason", "y")
        self.assertIn(f"is for Garden / pond (garden-bot:{self.pond}), not Other / shed", err)
        self.assertEqual(self.changes(), [])

    def test_a_sibling_desk_in_the_same_space_and_machine_may_not(self):
        well = desk.DESK_ROOT / "garden" / "well"
        call("init", str(well), "--space", "Garden", "--title", "well")
        code, _, err = self.run_at(well, "garden-bot", "withdraw", ID1[:6], "--reason", "not mine")
        self.assertNotEqual(code, 0)
        self.assertIn(f"is for Garden / pond (garden-bot:{self.pond}), not Garden / well (garden-bot:{well})", err)
        self.assertEqual(self.changes(), [])

    def test_a_desk_with_the_same_label_elsewhere_may_not(self):
        twin = desk.DESK_ROOT / "elsewhere" / "pond"
        call("init", str(twin), "--space", "Garden", "--title", "pond")
        for machine in ("garden-bot", "other-bot"):
            code, _, err = self.run_at(twin, machine, "withdraw", ID2[:6], "--reason", "not mine")
            self.assertNotEqual(code, 0, machine)
            self.assertIn("only that desk or HQ may change it", err)

        code, _, err = self.run_at(self.pond, "other-bot", "withdraw", ID2[:6], "--reason", "not mine")
        self.assertIn("only that desk or HQ may change it", err)
        self.assertEqual(self.changes(), [])

    def triaged(self, routed_to, routed_desk=None):

        entry = json.loads(self.notes.read_text().splitlines()[0])
        extra = f"routed_desk: {routed_desk}\n" if routed_desk else ""
        (self.hq / "INBOX" / "triaged" / entry["file"]).write_text(
            f"---\ntitle: t\nfrom: owner\nvia: portal\nrouted_to: {routed_to}\n{extra}---\nDecide\n")
        return entry["file"]

    def test_a_routed_session_is_its_desk_by_terminal_not_by_name(self):

        name = self.triaged("Garden / pond-worker (garden-bot/t9)")
        self.assertEqual(desk.reminder_owner(self.hq, name)["path"], os.path.normpath(self.pond))
        code, _, err = self.run_at(self.pond, "garden-bot", "withdraw", ID1[:6], "--reason", "a worker's note")
        self.assertEqual(code, 0, err)

        self.triaged("Garden / pond (garden-bot/t5)")
        self.assertIsNone(desk.reminder_owner(self.hq, name))

    def test_routed_desk_holds_after_the_session_ends_and_none_is_hqs(self):
        name = self.triaged("Garden / pond-worker (garden-bot/t5)", f"garden-bot:{self.pond}")
        self.assertEqual(desk.reminder_owner(self.hq, name)["label"], "Garden / pond")
        for routed_desk in (None, "none"):
            self.triaged("Garden / pond (garden-bot/t5)", routed_desk)
            self.assertIsNone(desk.reminder_owner(self.hq, name))
            code, _, err = self.run_at(self.pond, "garden-bot", "withdraw", ID1[:6], "--reason", "mine?")
            self.assertIn("is not for any one desk (HQ's)", err)
        self.assertEqual(self.changes(), [])

    def test_desk_routed_records_the_desk_of_a_live_session(self):
        name = self.triaged("HQ / Headquarters (hub-node/t1)")
        path = self.hq / "INBOX" / "triaged" / name
        desk.note_routed(path, "Garden / pond-worker (garden-bot/t9)")
        self.assertIn(f"routed_desk: garden-bot:{os.path.normpath(self.pond)}\n", path.read_text())

        desk.note_routed(path, "Other / shed (garden-bot/t2)")
        self.assertIn("routed_desk: none\n", path.read_text())
        self.assertIsNone(desk.reminder_owner(self.hq, name))

    def test_multi_route_does_not_record_a_single_authoritative_desk(self):
        name = self.triaged("Garden / pond-worker (garden-bot/t9)", f"garden-bot:{self.pond}")
        path = self.hq / "INBOX" / "triaged" / name
        desk.note_routed(path, "Garden / pond-worker (garden-bot/t9) and Other / shed (other-bot/t2)")
        fields = desk.parse_front_matter(path.read_text())[0]
        self.assertEqual(fields["routed_desk"], "none")
        self.assertEqual(desk.reminder_owner(self.hq, name)["path"], os.path.normpath(self.pond))
        found = desk.find_note(self.hq, name[-9:-3])
        desk.check_note_route(found, name[-9:-3], "Other / shed", "other-bot", set())

    def test_seq_follows_every_record_in_both_ledgers(self):
        with open(self.state / "reminders.jsonl", "w") as f:
            f.write(json.dumps(owner_edit(ID2, "2026-12-04", "2026-12-04T09:00:00Z", comment="c") | {"seq": 7}) + "\n")
        self.run_at(self.pond, "garden-bot", "edit", ID1[:6], "--text", "New", "--reason", "r")
        self.run_at(self.hq, "hub-node", "withdraw", ID2[:6], "--reason", "r")
        self.assertEqual([c["seq"] for c in self.changes()], [8, 9])

    def test_refusals(self):
        for argv, why in [(("edit", "zzzzzz", "--text", "x", "--reason", "y"), "six hex characters"),
                          (("edit", "abcdef", "--text", "x", "--reason", "y"), "no reminder of the owner's"),
                          (("edit", ID1[:6], "--text", " ", "--reason", "y"), "--text must not be empty"),
                          (("withdraw", ID1[:6], "--reason", " "), "--reason must not be empty"),
                          (("edit", ID1[:6], "--text", "Decide on the Pat workflow", "--reason", "y"),
                           "already reads that")]:
            code, _, err = self.run_at(self.hq, "hub-node", *argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn(why, err)
        with open(self.state / "reminders.jsonl", "w") as f:
            f.write(json.dumps(tap("done", ID1, "2026-12-04")) + "\n")
        code, _, err = self.run_at(self.hq, "hub-node", "withdraw", ID1[:6], "--reason", "y")
        self.assertIn("closed already", err)
        self.assertEqual(self.changes(), [])

    def test_a_withdraw_that_lands_first_wins_the_lock(self):

        flock = desk.fcntl.flock

        def first_another(fd, op):
            with open(self.hq / "REMINDER-CHANGES.jsonl", "a") as f:
                f.write(json.dumps({"type": "withdraw", "id": "7" * 24, "note": ID1, "reason": "theirs",
                                    "at": "2026-12-04T16:00:00Z", "by": {"desk": "HQ / Headquarters"}}) + "\n")
            return flock(fd, op)
        os.environ["DESK_MACHINE"] = "hub-node"
        with mock.patch.object(desk.fcntl, "flock", side_effect=first_another):
            with self.assertRaises(desk.DeskError) as caught:
                desk.reminder_change(self.hq, self.state, "withdraw", ID1[:6], None, "mine", desk.reminder_by(self.hq),
                                       at("2026-12-04 17:00"))
        self.assertIn("withdrawn already by HQ / Headquarters", str(caught.exception))
        self.assertEqual([c["reason"] for c in self.changes()], ["theirs"])

    def test_unreachable_hq_changes_nothing(self):
        (Path(os.environ["FAKE_HC"]) / "unreachable").write_text("hub-node\n")
        code, _, err = self.run_at(self.pond, "garden-bot", "withdraw", ID1[:6], "--reason", "y")
        self.assertNotEqual(code, 0)
        self.assertIn("HQ on hub-node refused", err)
        self.assertEqual(self.changes(), [])

    def test_watch_publishes_active_undated_edits_with_their_desk(self):
        n = note(ID3, None, "Remind me to call the vet")
        with self.notes.open("a") as f:
            f.write(json.dumps(n) + "\n")
        (self.hq / "INBOX" / n["file"]).write_text(
            f"---\nfor: Garden / pond (garden-bot:{self.pond})\n---\nRemind me to call the vet\n")
        code, _, err = self.run_at(self.pond, "garden-bot", "edit", ID3, "--text",
                                   "Remind me to water plants", "--reason", "changed plan")
        self.assertEqual(code, 0, err)
        os.environ["DESK_MACHINE"] = "hub-node"
        registry = self.hq / "desks.json"
        registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)}]}))
        (Path(os.environ["FAKE_HC"]) / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        desk.watch(registry, self.hq, "hub-node", now=at("2026-12-04 17:00"), answers=self.state / "answers.jsonl")
        data = json.loads((self.hq / "data" / "reminders.json").read_text())
        [row] = data["undated"]
        self.assertEqual((row["id"], row["due"], row["title"], row["desk"]["path"]),
                         (ID3, None, "Remind me to water plants", str(self.pond)))
        self.assertNotIn(ID3, [r["id"] for r in data["reminders"] + data["withdrawn"]])

    def test_watch_shows_the_change_on_his_page(self):
        self.run_at(self.pond, "garden-bot", "edit", ID1[:6], "--text", "Decide on the workflow", "--reason", "no Pat")
        self.run_at(self.pond, "garden-bot", "withdraw", ID2[:6], "--reason", "done another way")
        os.environ["DESK_MACHINE"] = "hub-node"
        registry = self.hq / "desks.json"
        registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)}]}))
        (Path(os.environ["FAKE_HC"]) / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        desk.watch(registry, self.hq, "hub-node", now=at("2026-12-04 17:00"), answers=self.state / "answers.jsonl")
        data = json.loads((self.hq / "data" / "reminders.json").read_text())
        self.assertEqual([(r["id"], r["title"], r["changes"][-1]["by"], r["changes"][-1]["reason"])
                          for r in data["reminders"]], [(ID1, "Decide on the workflow", "Garden / pond", "no Pat")])
        self.assertEqual([(r["id"], r["withdrawn"]["reason"]) for r in data["withdrawn"]],
                         [(ID2, "done another way")])

        pond = {"machine": "garden-bot", "path": str(self.pond), "label": "Garden / pond"}
        self.assertEqual([r["desk"] for r in data["reminders"] + data["withdrawn"]], [pond, pond])
        self.assertEqual(data["seq"], 2)

        reads = []
        real = desk.read_reminder_logs

        def counted(*a):
            reads.append(a)
            return real(*a)
        with mock.patch.object(desk, "read_reminder_logs", side_effect=counted):
            self.assertEqual(desk.mark_reminders(self.hq, self.state, at("2026-12-04 17:00"))[1][0]["id"], ID2)
        self.assertEqual(len(reads), 1)
        self.assertIn("Reminder due today: Decide on the workflow", (self.hq / "MASTER.md").read_text())
        self.assertEqual(hashlib.sha256(self.notes.read_bytes()).hexdigest(), self.before)


class OneRecordPath(TmpCase):


    def test_only_reminder_owner_decides_a_desk(self):

        tree = ast.parse(Path(desk.__file__).read_text())
        bad = []
        for fn in [n for n in tree.body if isinstance(n, ast.FunctionDef) and "reminder" in n.name]:
            if fn.name == "reminder_owner":
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Compare) or (isinstance(node, ast.Call) and ast.unparse(node.func).startswith(
                        ("re.", "SESSION_REF"))):
                    src = ast.unparse(node)
                    if any(w in src for w in ("label", "space", "routed", "SESSION_REF", "'for'", "'desk'")):
                        bad.append(f"{fn.name}: {src[:80]}")
        self.assertEqual(bad, [])

        callers = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
                   and "reminder_owner(" in ast.unparse(fn) and fn.name != "reminder_owner"}
        self.assertEqual(callers, {"make", "reminder_change", "master"})

    def test_only_record_reminder_change_writes_the_changes_ledger(self):
        tree = ast.parse(Path(desk.__file__).read_text())
        writers, portal_writers = set(), set()
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef):
                continue
            src = ast.unparse(fn)
            writes = any(w in src for w in ("O_APPEND", "O_WRONLY", "write_text", "atomic_write", "open("))
            if "REMINDER_CHANGES" in src and writes and "read_reminder_logs" not in fn.name:
                writers.add(fn.name)
            for name in ("notes.jsonl", "reminders.jsonl"):
                if name in src and any(w in src for w in ("O_APPEND", "write_text", "atomic_write", '"a"', "'a'")):
                    portal_writers.add(fn.name)
        self.assertEqual(writers, {"record_reminder_change"})
        self.assertEqual(portal_writers, set())

    def test_a_refused_record_changes_nothing(self):
        hq = desk.DESK_ROOT / "hq"
        call("init", str(hq), "--space", "HQ", "--title", "Headquarters")
        (hq / "INBOX").mkdir(exist_ok=True)
        state = desk.PORTAL_ANSWERS.parent
        state.mkdir(parents=True)
        (state / "notes.jsonl").write_text(json.dumps(note(ID1, "2026-12-04", "x")) + "\n")
        before = (state / "notes.jsonl").read_bytes()
        self.cd(hq)
        with mock.patch.object(desk, "record_reminder_change", side_effect=desk.DeskError("refused by the test")):
            for argv in (("edit", ID1[:6], "--text", "y", "--reason", "r"), ("withdraw", ID1[:6], "--reason", "r")):
                code, _, err = call("reminder", *argv)
                self.assertNotEqual(code, 0)
                self.assertIn("refused by the test", err)
        self.assertEqual((state / "notes.jsonl").read_bytes(), before)
        self.assertFalse((hq / "REMINDER-CHANGES.jsonl").exists())
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["notes.jsonl"])


if __name__ == "__main__":
    unittest.main()
