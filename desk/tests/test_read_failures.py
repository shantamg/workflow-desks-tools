# Review source
'test read failures'
import errno
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from test_desk import NOW, TmpCase, call, desk

ROOT = os.geteuid() == 0


def rec(n, event="item", **more):
    return {"id": f"r{n}", "event": event, **more}


class StrictLedger(TmpCase):
    def setUp(self):
        super().setUp()
        self.folder = self.tmp / "m"
        self.folder.mkdir()
        self.path = self.folder / desk.LEDGER

    def write(self, data):
        self.path.write_bytes(data)

    def lines(self, *recs):
        return b"".join(json.dumps(r).encode() + b"\n" for r in recs)

    def test_a_ledger_that_is_not_there_is_an_error_unless_no_review_was_posted(self):
        with self.assertRaises(desk.ReadFailed) as e:
            desk.read_ledger(self.folder)
        self.assertEqual(e.exception.errno, errno.ENOENT)
        self.assertEqual(desk.read_ledger(self.folder, absent_ok=True), [])
        self.assertIsNone(desk.ledger_summary(self.folder))

    def test_a_ledger_that_is_there_and_fails_to_open_raises_even_when_it_may_be_absent(self):
        self.write(self.lines(rec(1)))
        for code in (errno.ENOENT, errno.EACCES, errno.EIO):
            with self.subTest(errno=errno.errorcode[code]), \
                    mock.patch.object(desk, "open_regular", side_effect=OSError(code, os.strerror(code))):
                for absent_ok in (False, True):
                    with self.assertRaises(OSError):
                        desk.read_ledger(self.folder, absent_ok=absent_ok)
                with self.assertRaises(OSError):
                    desk.ledger_summary(self.folder)

    def test_a_line_that_is_not_a_record_before_the_end_raises(self):
        for bad in (b"{torn\n", b"[1]\n", b'{"id": "x"}\n', b'{"event": "item"}\n', b"\xff\xfe\n"):
            with self.subTest(line=bad):
                self.write(self.lines(rec(1)) + bad + self.lines(rec(2)))
                with self.assertRaises(desk.ReadFailed):
                    desk.read_ledger(self.folder)

    def test_a_short_read_raises(self):
        whole = self.lines(rec(1), rec(2))
        self.write(whole)
        st = os.stat(self.path)
        with mock.patch.object(desk, "open_regular", return_value=(io.BytesIO(whole[:-10]), st)):
            with self.assertRaises(desk.ReadFailed):
                desk.read_ledger(self.folder)

    def test_a_ledger_over_its_limit_raises(self):
        self.write(self.lines(rec(1)))
        with mock.patch.object(desk, "LEDGER_MAX_BYTES", 4):
            with self.assertRaises(desk.ReadFailed):
                desk.read_ledger(self.folder)

    def test_a_torn_last_line_is_skipped_and_never_cut(self):
        self.write(self.lines(rec(1)) + b'{"id": "r2", "ev')
        before = self.path.read_bytes()
        lines = desk.read_ledger(self.folder)
        self.assertEqual([r["id"] for r in lines], ["r1"])
        desk.ledger_append(self.folder, lines, [rec(3)])
        data = self.path.read_bytes()
        self.assertTrue(data.startswith(before + b"\n"), "kept as it was; the event starts a fresh line")
        self.assertEqual([r["id"] for r in desk.read_ledger(self.folder)], ["r1", "r3"])

    def test_a_whole_last_record_without_its_newline_is_kept(self):
        self.write(self.lines(rec(1)) + json.dumps(rec(2)).encode())
        lines = desk.read_ledger(self.folder)
        self.assertEqual([r["id"] for r in lines], ["r1", "r2"])
        desk.ledger_append(self.folder, lines, [rec(3)])
        self.assertEqual([r["id"] for r in desk.read_ledger(self.folder)], ["r1", "r2", "r3"])


class StrictRecord(TmpCase):
    def test_only_a_record_read_whole_is_returned(self):
        p = self.tmp / "a.json"
        with self.assertRaises(desk.ReadFailed) as e:
            desk.read_record(p)
        self.assertEqual(e.exception.errno, errno.ENOENT)
        self.assertIsNone(desk.read_record(p, absent_ok=True))
        for body in ("{torn", "[1]", "null", "\"x\""):
            with self.subTest(body=body):
                p.write_text(body)
                for absent_ok in (False, True):
                    with self.assertRaises(desk.ReadFailed):
                        desk.read_record(p, absent_ok=absent_ok)
        p.unlink()
        p.mkdir()
        with self.assertRaises(desk.ReadFailed):
            desk.read_record(p)
        p.rmdir()
        p.write_text('{"k": 1}')
        self.assertEqual(desk.read_record(p), {"k": 1})
        for code in (errno.ENOENT, errno.EACCES, errno.EIO):
            with self.subTest(errno=errno.errorcode[code]), \
                    mock.patch.object(Path, "read_text", side_effect=OSError(code, os.strerror(code))):
                with self.assertRaises(OSError):
                    desk.read_record(p, absent_ok=True)


class CarryUnread(TmpCase):


    def setUp(self):
        super().setUp()
        self.out = self.tmp / "hq"
        (self.out / "data").mkdir(parents=True)
        self.key = "review-m-0123456789ab"

    def card(self, path, key, priority=2):
        return {"id": f"hub-node:{path}:{key}", "key": key, "priority": priority, "order": None,
                "asked_at": "2026-12-01T00:00:00Z"}

    def prev(self, asks, desks=()):
        desk.write_json(self.out / "data" / "asks.json", {"asks": asks})
        desk.write_json(self.out / "data" / "desks.json", {"desks": list(desks)})

    def view(self, asks=(), desks=()):
        return {"asks": list(asks), "desks": list(desks)}

    def test_a_desk_with_a_card_that_did_not_read_keeps_its_whole_last_list(self):

        old = [self.card("/d", "pick"), self.card("/d", "other"), self.card("/e", "pick")]
        self.prev(old)
        snaps = [{"machine": "hub-node", "path": "/d", "ok": True, "asks_unread": ["pick"], "meeting_asks_unread": False},
                 {"machine": "hub-node", "path": "/e", "ok": True, "asks_unread": [], "meeting_asks_unread": False}]
        fresh = [dict(self.card("/d", "other"), priority=1), self.card("/d", "new"), self.card("/e", "new")]
        view = self.view(fresh)
        desk.carry_unread(view, snaps, self.out)
        self.assertEqual(sorted(a["id"] for a in view["asks"]),
                         ["hub-node:/d:other", "hub-node:/d:pick", "hub-node:/e:new"])
        self.assertEqual([a["priority"] for a in view["asks"] if a["key"] == "other"], [2], "the last published one")

    def test_a_failed_meeting_scan_keeps_every_meeting_card_and_its_counts(self):
        undecided = [{"id": "m-1", "open": 3, "total": 9}]
        self.prev([self.card("/d", self.key), self.card("/d", "pick")],
                  [{"machine": "hub-node", "path": "/d", "meetings_undecided": undecided}])
        snaps = [{"machine": "hub-node", "path": "/d", "ok": True, "asks_unread": [], "meeting_asks_unread": True,
                  "meetings": None}]
        view = self.view([dict(self.card("/d", "pick"), priority=1)],
                         desks=[{"machine": "hub-node", "path": "/d", "meetings_undecided": None}])
        desk.carry_unread(view, snaps, self.out)
        self.assertEqual(sorted((a["key"], a["priority"]) for a in view["asks"]), [("pick", 1), (self.key, 2)],
                         "the last meeting cards whole; the asks the gather read whole as read")
        self.assertEqual(view["desks"][0]["meetings_undecided"], undecided)

    def test_a_meeting_whose_ledger_did_not_read_keeps_the_desks_last_counts(self):
        self.prev([], [{"machine": "hub-node", "path": "/d", "meetings_undecided": [
            {"id": "m-1", "open": 3}, {"id": "m-2", "open": 1}]}])
        snaps = [{"machine": "hub-node", "path": "/d", "ok": True, "meetings": {"unread": ["m-1"]}}]
        view = self.view(desks=[{"machine": "hub-node", "path": "/d", "meetings_undecided": [{"id": "m-3", "open": 2}]}])
        desk.carry_unread(view, snaps, self.out)
        self.assertEqual(view["desks"][0]["meetings_undecided"], [{"id": "m-1", "open": 3}, {"id": "m-2", "open": 1}],
                         "the last counts whole, never a mix")

    def test_a_desk_hq_could_not_reach_is_left_to_desk_unreachable(self):
        self.prev([self.card("/d", "pick", 1), self.card("/d", self.key)])
        view = self.view()
        desk.carry_unread(view, [{"machine": "hub-node", "path": "/d", "ok": False}], self.out)
        self.assertEqual(view["asks"], [])

    def test_nothing_is_kept_when_hqs_own_last_data_does_not_read(self):
        (self.out / "data" / "asks.json").write_text("{torn")
        view = self.view()
        desk.carry_unread(view, [{"machine": "hub-node", "path": "/d", "ok": True, "asks_unread": ["pick"]}], self.out)
        self.assertEqual(view["asks"], [])


class NoteVerdictLedger(TmpCase):
    def test_a_verdict_ledger_that_does_not_read_is_never_rewritten(self):
        out = self.tmp / "hq"
        (out / "data").mkdir(parents=True)
        path = out / "data" / desk.NOTE_VERDICTS
        v = {"machine": "hub-node", "path": "/d", "what": "reply", "filing": "f1", "state": "kept", "why": "w",
             "key": "k", "note": None, "receipt": None}
        desk.plan_note_verdicts(out, [v], [], NOW)
        [rec] = json.loads(path.read_text())["verdicts"].values()
        path.write_text('{"verdicts": {"torn')
        desk.plan_note_verdicts(out, [dict(v, state="refused")], [], NOW)
        self.assertEqual(path.read_text(), '{"verdicts": {"torn', "not rewritten from a failed read")
        desk.write_json(path, {"verdicts": {"hub-node:/d:reply:f1": rec}})
        desk.plan_note_verdicts(out, [dict(v, state="refused")], [], NOW)
        [again] = json.loads(path.read_text())["verdicts"].values()
        self.assertEqual((again["n"], again["payload"]["state"]), (2, "refused"))


@unittest.skipIf(ROOT, "root reads a file chmod 000")
class GatherAndDelivery(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self.d = self.tmp / "desks" / "x" / "y"
        call("init", str(self.d), "--space", "X", "--title", "y")
        ask = desk.new_ask("pick", "Which one?", ["A: one", "B: two"], NOW, self.d,
                           {"label": "X / w (hub-node/t9)", "machine": "hub-node", "terminal": "t9"},
                           meta=desk.ask_meta(["A: one", "B: two"], "A"))
        desk.write_json(self.d / "ASKS" / "pick.json", ask)

    def test_the_gather_names_an_ask_file_it_could_not_read(self):
        p = self.d / "ASKS" / "pick.json"
        p.chmod(0)
        self.addCleanup(p.chmod, 0o644)
        machine = desk.machine_name()
        snap = desk.gather_desk({"machine": machine, "path": str(self.d), "local": True}, machine)
        self.assertTrue(snap["ok"], snap.get("error"))
        self.assertEqual((snap["asks"], snap["asks_unread"]), ([], ["pick"]))
        p.chmod(0o644)
        snap = desk.gather_desk({"machine": machine, "path": str(self.d), "local": True}, machine)
        self.assertEqual(([a["key"] for a in snap["asks"]], snap["asks_unread"]), (["pick"], []))

    def test_hq_never_rewrites_its_delivery_records_from_a_portal_log_it_could_not_read(self):
        hq, portal = self.tmp / "hq", self.tmp / "portal" / "answers.jsonl"
        (hq / "data").mkdir(parents=True)
        portal.parent.mkdir()
        ask = json.loads((self.d / "ASKS" / "pick.json").read_text())
        machine = desk.machine_name()
        portal.write_text(json.dumps({"type": "answer", "id": "a" * 24, "ask_id": f"{machine}:{self.d}:pick",
                                      "key": "pick", "asked_at": ask["asked_at"], "question": ask["question"],
                                      "answer": "Yes", "at": desk.iso(NOW), "at_ms": NOW}) + "\n")
        entries = [{"machine": machine, "path": str(self.d)}]
        with mock.patch.object(desk, "apply_answer", side_effect=OSError(errno.EIO, "x")):
            desk.deliver_answers(hq, portal, entries, machine, NOW + desk.DELIVER_AFTER_MS)
        before = (hq / "data" / "answers.json").read_bytes()
        self.assertEqual(json.loads(before)["answers"][0]["state"], "delivering")
        portal.chmod(0)
        self.addCleanup(portal.chmod, 0o644)
        events = desk.deliver_answers(hq, portal, entries, machine, NOW + 2 * desk.DELIVER_AFTER_MS)
        self.assertEqual((hq / "data" / "answers.json").read_bytes(), before, "every record stays as it was")
        self.assertEqual([e["kind"] for e in events], ["ledger_unreadable"])
        self.assertIsNone(desk.next_due(hq, portal, NOW))
        portal.chmod(0o644)
        desk.deliver_answers(hq, portal, entries, machine, NOW + 40 * 24 * 3600_000)
        self.assertEqual(json.loads((hq / "data" / "answers.json").read_text())["answers"][0]["state"], "asker_gone",
                         "applied once the log reads (nobody live to tell)")


if __name__ == "__main__":
    unittest.main()
