# Review source
'test note receipts'
import json
import os
import random
import unittest
from unittest.mock import patch

import test_answers as answers
from test_desk import NOW, call, desk

DUE = NOW + desk.RECEIPT_DEADLINE_MS
PULLED = DUE + desk.RECEIPT_PULL_MS


class Receipts(answers.Delivery):
    def note(self, title, key, machine="model-node", *, marked=True, to="DEMO / water"):
        inbox = self.hq / "INBOX"
        inbox.mkdir(exist_ok=True)
        file = inbox / f"2026-12-07-owner-{key}.md"
        file.write_text(f"---\ntitle: {title}\nfrom: owner\ncreated: {desk.iso(NOW - 3600000)}\n"
                        f"living_with: {'yes' if marked else 'no'}\n---\n{title}\n")
        with patch.object(desk, "now_ms", return_value=NOW):
            desk.note_routed(file, f"{to} ({machine}/t9)")
        return file.name

    def on(self, machine, *argv, stdin="", role="lead"):

        self.cd(self.d)
        path = self.world / "labels.json"
        labels = json.loads(path.read_text())
        labels[f"{machine}/t9"] = {"role": role, "desk": str(self.d)}
        path.write_text(json.dumps(labels))
        root = self.hq.parent if machine == "hub-node" else self.tmp / "no-hq-here"
        (self.world / "unreachable").write_text("" if machine == "hub-node" else "hub-node\n")
        env = {"DESK_MACHINE": machine, "HC_TERMINAL_ID": "t9"}
        try:
            with patch.dict(os.environ, env), patch.object(desk, "DESK_ROOT", root), \
                    patch.object(desk, "now_ms", return_value=NOW + 60000):
                return call("ask", *argv, stdin=stdin)
        finally:
            (self.world / "unreachable").unlink()

    def file(self, kind, text, key, machine="model-node", *extra, role="lead"):
        return self.on(machine, "--reply-to", key, "--fyi", "--receipt", kind, *extra, stdin=text, role=role)

    def store(self):
        path = self.hq / "data" / desk.NOTE_RECEIPTS
        return json.loads(path.read_text()) if path.exists() else {}

    def asked(self):
        return {a["id"].rsplit(":", 1)[-1] for a in json.loads((self.hq / "data" / "asks.json").read_text())["asks"]}

    def due(self, events, kind="note_receipt_due"):
        return {e["id"]: e["text"] for e in events if e["kind"] == kind}

    def test_chat_restored_and_stale_reminder_replay(self):
        chat = self.note("Chat stopped loading", "aaaaaa", "hub-node")
        stale = self.note("Stale reminder keeps returning", "bbbbbb")
        blank = self.note("Please fix the button", "cccccc", marked=False)
        remote = self.note("Please check on this", "dddddd")
        for result in (self.file("now", "Chat restored", "aaaaaa", "hub-node"),
                       self.file("owner", "The DEMO lead has it", "bbbbbb"),
                       self.file("date", "2026-12-09", "dddddd", "model-node", "--no-safe-interim")):
            self.assertEqual(result[0], 0, result)
        self.assertEqual(set(self.store()), {chat}, "a desk away from HQ files in its own folder")
        self.assertEqual([(r["note"], r["kind"]) for r in json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]],
                         [("bbbbbb", "owner"), ("dddddd", "date")])
        self.assertNotIn("hub-node", (self.world / "calls.log").read_text(), "no bot reaches hub-node")

        self.assertEqual(self.on("model-node", "--key", "legacy", "--reply-to", "cccccc", stdin="On it")[0], 0)
        self.assertEqual(self.watch(DUE - 1)[0], [])
        rows = self.store()
        self.assertEqual(set(rows), {chat, stale, remote}, "every bot must use the same store and note key")
        self.assertEqual(rows[stale], [{"kind": "owner", "text": "The DEMO lead has it", "no_safe_interim": False,
                                        "routed_to": "DEMO / water (model-node/t9)", "at": desk.iso(NOW + 60000)}])
        self.assertIn("legacy", self.asked())
        self.assertEqual(self.due(self.watch(DUE)[0]), {}, "a note routed away waits for the pull")
        due = self.due(self.watch(PULLED)[0])
        self.assertEqual(set(due), {f"note_receipt_due:{stale}", f"note_receipt_due:{blank}"})
        self.assertIn("no interim step", due[f"note_receipt_due:{stale}"])
        self.assertIn("no receipt", due[f"note_receipt_due:{blank}"])
        self.assertEqual(self.watch(PULLED + 120000)[0], [])
        self.assertEqual(len([s for s in self.sends() if "no interim step" in s["text"]]), 1)

    def test_a_note_on_hqs_machine_is_due_at_the_deadline(self):
        chat = self.note("Chat stopped loading", "aaaaaa", "hub-node")
        self.assertEqual(self.watch(DUE - 1)[0], [])
        self.assertEqual(set(self.due(self.watch(DUE)[0])), {f"note_receipt_due:{chat}"})

    def test_a_machine_not_pulled_is_not_judged(self):
        late = self.note("Please fix the button", "cccccc", marked=False)
        self.assertEqual(self.file("now", "Fixed", "cccccc")[0], 0)
        (self.world / "unreachable").write_text("model-node\n")
        self.assertEqual(self.due(self.watch(PULLED)[0]), {})
        (self.world / "unreachable").unlink()
        self.assertEqual(self.due(self.watch(PULLED + 120000)[0]), {})
        self.assertEqual(set(self.store()), {late})

    def test_a_desk_master_does_not_gather_is_named_not_called_late(self):

        late = self.note("Please fix the button", "cccccc", marked=False)
        self.routed_desk(late, f"model-node:{self.d}")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.file("now", "Fixed", "cccccc")[0], 0)
        self.registry.write_text(json.dumps({"desks": self.entries[:1] + [
            {"machine": "model-node", "path": str(self.tmp / "remote" / "other")}]}))
        events, _ = self.watch(PULLED)
        self.assertEqual(self.due(events), {})
        self.assertEqual(list(self.due(events, "note_receipt_unpulled")), [f"note_receipt_unpulled:{late}"])
        self.assertEqual(self.watch(PULLED + 120000)[0], [], "said once")
        self.registry.write_text(json.dumps({"desks": self.entries}))
        self.assertEqual(self.watch(PULLED + 240000)[0], [])
        self.assertEqual(set(self.store()), {late})

    def test_a_legacy_route_is_not_covered_by_an_unrelated_desk_of_its_machine(self):

        late = self.note("Please fix the button", "cccccc", marked=False)
        other = self.tmp / "remote" / "sched"
        call("init", str(other), "--space", "Product", "--title", "sched")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.file("now", "Fixed", "cccccc")[0], 0)
        self.registry.write_text(json.dumps({"desks": self.entries[:1] + [{"machine": "model-node", "path": str(other)}]}))
        events, _ = self.watch(PULLED)
        self.assertEqual(self.due(events), {})
        self.assertEqual(list(self.due(events, "note_receipt_unpulled")), [f"note_receipt_unpulled:{late}"])
        self.registry.write_text(json.dumps({"desks": self.entries + [{"machine": "model-node", "path": str(other)}]}))
        self.assertEqual(self.watch(PULLED + 120000)[0], [])
        self.assertEqual(set(self.store()), {late})

    def test_a_receipt_file_that_cannot_be_read_is_not_no_receipt(self):
        self.note("Please fix the button", "cccccc", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.file("now", "Fixed", "cccccc")[0], 0)
        filed = self.d / "data" / desk.NOTE_RECEIPTS_FILED
        good = filed.read_text()
        for bad in ("{not json", "[]", '{"receipts": 3}', "[" * 200000):
            filed.write_text(bad)
            events, _ = self.watch(PULLED)
            self.assertEqual(self.due(events), {}, bad[:20])
        self.assertEqual(self.store(), {})
        told = [s["text"] for s in self.sends() if "cannot be read" in s["text"]]
        self.assertEqual(len(told), 1, self.sends())
        self.assertIn(f"receipt file data/{desk.NOTE_RECEIPTS_FILED} refused at HQ", told[0])
        filed.write_text(good)
        self.assertEqual(self.due(self.watch(PULLED + 120000)[0]), {})
        self.assertEqual(len(self.store()), 1)

    def test_hqs_own_store_unreadable_judges_nothing(self):
        self.note("Chat stopped loading", "aaaaaa", "hub-node")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        (self.hq / "data" / desk.NOTE_RECEIPTS).write_text("{not json")
        self.assertEqual(self.due(self.watch(DUE)[0]), {})

    def test_bad_route_worker_and_bad_date_do_not_write(self):
        self.note("Chat", "aaaaaa")
        self.assertNotEqual(self.file("now", "Fixed", "aaaaaa", "hub-node")[0], 0, "routed to model-node, filed on hub-node")
        for machine in ("hub-node", "model-node"):
            self.assertNotEqual(self.file("now", "Fixed", "aaaaaa", machine, role="worker")[0], 0)
            self.assertNotEqual(self.file("date", "2026-02-30", "aaaaaa", machine)[0], 0)
            self.assertNotEqual(self.file("owner", "Them", "aaaaaa", machine, "--no-safe-interim")[0], 0)
        code, _, err = self.file("now", "Fixed", "aaaaaa", "model-node", "--per-firing")
        self.assertEqual(code, 2)
        self.assertIn("--per-firing goes with --key", err)
        self.assertFalse((self.hq / "data" / desk.NOTE_RECEIPTS).exists())
        self.assertFalse((self.d / "data" / desk.NOTE_RECEIPTS_FILED).exists())

    def test_a_note_routed_to_another_desk_is_refused_at_hq(self):
        theirs = self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        mine = self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        for key, note in (("re-theirs", "aaaaaa"), ("re-mine", "bbbbbb"), ("re-none", "eeeeee")):
            self.assertEqual(self.on("model-node", "--key", key, "--reply-to", note, "--done", stdin="Merged.")[0], 0)
            self.assertEqual(self.file("now", "Fixed", note)[0], 0)
        events, _ = self.watch(DUE - 1)
        self.assertEqual(set(self.store()), {mine})
        self.assertEqual(self.asked() & {"re-theirs", "re-mine", "re-none"}, {"re-mine"})
        refused = "\n".join(self.due(events, "note_reply_refused").values())
        self.assertEqual(len(self.due(events, "note_reply_refused")), 4, refused)
        self.assertIn(f"reply `re-theirs` refused at HQ: --reply-to aaaaaa: the note triaged/{theirs} was routed to "
                      "Sample / sample (lab-node/t9), not to this desk (DEMO / water on model-node)", refused)
        self.assertIn("receipt for note aaaaaa refused at HQ", refused)
        self.assertIn("--reply-to eeeeee: HQ has no note from the owner with that id", refused)
        self.assertEqual(self.due(self.watch(DUE)[0], "note_reply_refused"), {}, "told once")
        self.assertEqual(set(self.store()), {mine})

    def test_multi_route_reaccepts_previously_refused_reply_and_receipt(self):
        name = self.note("Shared work", "aaaaaa", "other-bot", to="Other / lead", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-shared", "--reply-to", "aaaaaa", "--done",
                                 stdin="Merged.")[0], 0)
        self.assertEqual(self.file("now", "Fixed", "aaaaaa")[0], 0)
        self.watch(DUE - 1)
        self.assertNotIn("re-shared", self.asked())
        self.assertNotIn(name, self.store())
        path = self.hq / "INBOX" / "triaged" / name
        path.write_text(desk.with_front_field(path.read_text(), "routed_to",
                        "DEMO / water (model-node/t9) and Other / research and design (other-bot/t9)"))
        self.watch(DUE)
        self.assertIn("re-shared", self.asked())
        self.assertIn(name, self.store())

    def test_multi_route_checks_each_space_and_machine(self):
        for separator in (" and ", ", "):
            found = {"file": "invented.md", "routed_to":
                     separator.join(("Other / research and design (other-bot/t9)", "DEMO / water (model-node/t9)"))}
            for space, machine in (("Other", "other-bot"), ("DEMO", "model-node")):
                desk.check_note_route(found, "aaaaaa", space + " / worker", machine, set())
            for space, machine in (("Third", "third-bot"), ("Other", "model-node"), ("DEMO", "other-bot")):
                with self.assertRaises(desk.DeskError):
                    desk.check_note_route(found, "aaaaaa", space + " / worker", machine, set())

    def test_multi_route_preserves_authoritative_recorded_desk(self):
        found = {"file": "invented.md", "routed_to":
                 "Other / lead (other-bot/t9) and DEMO / water (model-node/t9)",
                 "routed_desk": "other-bot:/invented/other"}
        desk.check_note_route(found, "aaaaaa", "Renamed / lead", "other-bot", {"/invented/other"})
        with self.assertRaises(desk.DeskError):
            desk.check_note_route(found, "aaaaaa", "DEMO / water", "model-node", {"/invented/demo"})

    def test_what_a_desk_files_is_read_at_one_boundary(self):

        mine = self.note("Water's pump", "bbbbbb", marked=False)
        rnd = random.Random(20261209)
        junk = [None, 0, 1.5, True, "", "bbbbbb", "now", [], {}, ["now"], {"note": "bbbbbb"}, "x" * 3000,
                "2026-02-30", "zzzzzz", desk.iso(NOW), "\ud800", "Fixed \udcff\nmore", "Answer to your note \ud800"]
        good = {"note": "bbbbbb", "kind": "now", "text": "Fixed", "no_safe_interim": False, "at": desk.iso(NOW)}
        for _ in range(300):
            row = rnd.choice(junk) if rnd.random() < 0.2 else \
                {k: rnd.choice(junk) if rnd.random() < 0.5 else v for k, v in good.items() if rnd.random() < 0.9}
            ask = rnd.choice(junk) if rnd.random() < 0.3 else \
                {"key": rnd.choice(junk), "note_reply": rnd.choice([True, 1, None]),
                 "question": rnd.choice(junk + ["Answer to your note bbbbbb: x", "Answer to your note cccccc: x"])}
            snap = {"ok": True, "machine": "model-node", "path": str(self.d), "desk_md": rnd.choice([None, "", "x"]),
                    "note_receipts": rnd.choice([row, [row], [row, good], junk]),
                    "asks": rnd.choice([[ask], junk, None]), "asks_closed": [ask]}
            for r in desk.pull_note_receipts(self.hq, [snap]) + desk.refuse_note_replies(self.hq, [snap], "hub-node"):
                self.assertEqual({k: type(v) for k, v in r.items()}, dict.fromkeys(("id", "desk", "label", "what", "why"), str))
                "\n".join(r.values()).encode()
                self.assertNotIn("\n", "".join(r.values()))
            for r in self.store().get(mine, []):
                self.assertEqual((r["kind"] in desk.RECEIPT_KINDS, type(r["text"]), type(r["no_safe_interim"]),
                                  r["routed_to"]), (True, str, bool, "DEMO / water (model-node/t9)"))
            self.assertLessEqual(set(self.store()), {mine})

    def test_a_receipt_file_too_deep_to_decode_does_not_cost_the_desk_its_gather(self):
        (self.d / "data").mkdir(exist_ok=True)
        (self.d / "data" / desk.NOTE_RECEIPTS_FILED).write_text("[" * 200000)
        snap = desk.gather_desk(self.entries[1], "hub-node")
        self.assertEqual((snap["ok"], snap["note_receipts"]), (True, []))

    def test_receipt_text_that_cannot_be_stored_is_refused_and_the_pass_goes_on(self):
        mine = self.note("Water's pump", "bbbbbb", marked=False)
        rows = [{"note": "bbbbbb", "kind": "now", "text": "Fixed \ud800", "no_safe_interim": False},
                {"note": "bbbbbb", "kind": "now", "text": "Fixed", "no_safe_interim": False}]
        snap = {"ok": True, "machine": "model-node", "path": str(self.d), "desk_md": (self.d / "DESK.md").read_text(),
                "note_receipts": rows}
        refused = desk.pull_note_receipts(self.hq, [snap])
        self.assertEqual(len(refused), 1)
        self.assertIn("lone surrogate", refused[0]["why"])
        self.assertEqual([r["text"] for r in self.store()[mine]], ["Fixed"])

    def routed_desk(self, name, ident):
        file = self.hq / "INBOX" / "triaged" / name
        file.write_text(desk.with_front_field(file.read_text(), "routed_desk", ident))

    def test_the_exact_desk_the_note_was_routed_to(self):

        mine = self.note("Water's pump", "bbbbbb", marked=False)
        local = self.note("Water's tank", "cccccc", "hub-node", marked=False)
        self.routed_desk(mine, f"model-node:{self.d}")
        self.routed_desk(local, "hub-node:/opt/demo/desks/demo/reservations")
        row = {"note": "bbbbbb", "kind": "now", "text": "Fixed", "no_safe_interim": False}
        asks = [{"key": "re", "question": "Answer to your note bbbbbb (done): Merged."}]
        sibling = {"ok": True, "machine": "model-node", "path": "/opt/demo/desks/demo/reservations",
                   "desk_md": (self.d / "DESK.md").read_text(), "note_receipts": [row], "asks": list(asks)}
        refused = desk.pull_note_receipts(self.hq, [sibling]) + desk.refuse_note_replies(self.hq, [sibling], "hub-node")
        self.assertEqual(len(refused), 2, refused)
        for r in refused:
            self.assertIn(f"whose desk is model-node:{self.d}, not this desk (DEMO / water on model-node)", r["why"])
        self.assertEqual((self.store(), sibling["asks"]), ({}, []))
        own = dict(sibling, path=str(self.d), asks=list(asks))
        self.assertEqual(desk.pull_note_receipts(self.hq, [own]) + desk.refuse_note_replies(self.hq, [own], "hub-node"), [])
        self.assertEqual((set(self.store()), own["asks"]), ({mine}, asks))
        renamed = dict(own, desk_md=own["desk_md"].replace("DEMO", "North Campus"), asks=list(asks),
                       note_receipts=[dict(row, text="Fixed again")])
        self.assertEqual(desk.snap_label(renamed), "North Campus / water")
        self.assertEqual(desk.pull_note_receipts(self.hq, [renamed])
                         + desk.refuse_note_replies(self.hq, [renamed], "hub-node"), [], "the recorded desk decides alone")
        self.assertEqual(([r["text"] for r in self.store()[mine]], renamed["asks"]), (["Fixed", "Fixed again"], asks))
        code, _, err = self.file("now", "Fixed", "cccccc", "hub-node")
        self.assertEqual(code, 2)
        self.assertIn("whose desk is hub-node:/opt/demo/desks/demo/reservations, not this desk", err)
        code, _, err = self.on("hub-node", "--key", "re", "--reply-to", "cccccc", stdin="x")
        self.assertIn("whose desk is hub-node:/opt/demo/desks/demo/reservations, not this desk", err)
        self.routed_desk(local, f"hub-node:{self.d}")
        self.assertEqual(self.file("now", "Fixed", "cccccc", "hub-node")[0], 0)
        self.assertEqual(self.on("hub-node", "--key", "re", "--reply-to", "cccccc", stdin="x")[0], 0)

    def test_every_ask_the_portal_reads_as_a_reply_is_checked(self):

        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.note("Water's pump", "bbbbbb", marked=False)
        kept = [{"key": "own", "question": "Answer to your note bbbbbb (done): Merged."},
                {"key": "own-flagged", "note_reply": True, "question": "answer to your note BBBBBB: Merged."},
                {"key": "question", "question": "About aaaaaa: which banner?\nA or B."},
                {"key": "plain", "question": "Answer to your note: thanks, no id named"},
                {"key": "hex-word", "question": "Answer to your note bbbbbb: the facade and commit abcdef0 stay"},
                {"key": "cites", "question": "Answer to your note bbbbbb (done): as in Sample's aaaaaa, merged"}]
        dropped = [{"key": "by-hand", "question": "Answer to your note aaaaaa (done): Merged."},
                   {"key": "flagged", "note_reply": True, "question": "Answer to your note aaaaaa: On it."},
                   {"key": "in-body", "question": "Answer to your note (done): see aaaaaa"},
                   {"key": "by-hand-two", "question": "Answer to your note (done): bbbbbb and aaaaaa"},
                   {"key": "no-note", "question": "Answer to your note eeeeee: x"}]
        for extra in ({}, {"pushed": True, "label": "DEMO / water"}):
            snap = dict({"ok": True, "machine": "model-node", "path": str(self.d), "desk_md": (self.d / "DESK.md").read_text(),
                         "asks": kept[:3] + dropped + kept[3:], "asks_closed": dropped[:1] + kept[:1]}, **extra)
            refused = desk.refuse_note_replies(self.hq, [snap], "hub-node")
            self.assertEqual((snap["asks"], snap["asks_closed"]), (kept, kept[:1]))
            self.assertEqual(sorted(r["what"] for r in refused),
                             sorted([f"reply `{a['key']}`" for a in dropped] + ["reply `by-hand`"]))
        here = {"ok": True, "machine": "hub-node", "path": str(self.d), "asks": list(dropped)}
        self.assertEqual((desk.refuse_note_replies(self.hq, [here], "hub-node"), here["asks"]), ([], dropped),
                         "a desk on HQ's machine was checked when it filed")

    def test_a_done_reply_on_hqs_machine_records_a_receipt(self):

        chat = self.note("Chat stopped loading", "aaaaaa", "hub-node")
        tank = self.note("Tank alarm", "bbbbbb", "hub-node")
        open_ = self.note("Pump is loud", "cccccc", "hub-node")
        code, out, err = self.on("hub-node", "--key", "re-chat", "--reply-to", "aaaaaa", "--done",
                                 stdin="Chat restored.\nThe cache was full.")
        self.assertEqual(code, 0, err)
        self.assertIn("Receipt recorded at HQ for aaaaaa (done)", out)
        self.assertEqual(self.on("hub-node", "--key", "re-tank", "--reply-to", "bbbbbb", "--done",
                                 stdin="Answer to your note bbbbbb (done): Alarm reset.", role="worker")[0], 0)
        self.assertEqual(self.on("hub-node", "--key", "re-pump", "--reply-to", "cccccc", stdin="Looking.")[0], 0)
        rows = self.store()
        self.assertEqual(rows[chat], [{"kind": "done", "text": "Chat restored.", "no_safe_interim": False,
                                       "routed_to": "DEMO / water (hub-node/t9)", "at": desk.iso(NOW + 60000)}])
        self.assertEqual([(r["kind"], r["text"]) for r in rows[tank]], [("done", "Alarm reset.")])
        self.assertNotIn(open_, rows, "a reply that is not done is no receipt")
        due = self.due(self.watch(DUE)[0])
        self.assertEqual(set(due), {f"note_receipt_due:{open_}"}, "done counts as the receipt and the interim step")
        self.assertEqual(self.on("hub-node", "--key", "re-chat", "--reply-to", "aaaaaa", "--done",
                                 stdin="Chat restored.\nThe cache was full.")[0], 0)
        self.assertEqual(len(self.store()[chat]), 1, "the same reply again adds no row")

    def test_a_done_reply_on_a_bot_reaches_hq_through_the_pull(self):
        pump = self.note("Pump is loud", "bbbbbb")
        theirs = self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        code, out, err = self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", "--done", stdin="Bearing replaced.")
        self.assertEqual(code, 0, err)
        self.assertIn("Receipt for bbbbbb (done) is queued for HQ", out)
        self.assertEqual(self.on("model-node", "--key", "re-theirs", "--reply-to", "aaaaaa", "--done", stdin="Merged.")[0], 0)
        filed = json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]
        self.assertEqual([(r["note"], r["kind"], r["text"], r["no_safe_interim"]) for r in filed],
                         [("bbbbbb", "done", "Bearing replaced.", False), ("aaaaaa", "done", "Merged.", False)])
        self.assertEqual(self.store(), {})
        self.assertNotIn("hub-node", (self.world / "calls.log").read_text(), "no bot reaches hub-node")
        events, _ = self.watch(DUE - 1)
        self.assertEqual(self.store(), {pump: [{"kind": "done", "text": "Bearing replaced.", "no_safe_interim": False,
                                                "routed_to": "DEMO / water (model-node/t9)", "at": desk.iso(NOW + 60000)}]})
        refused = self.due(events, "note_reply_refused")
        self.assertEqual(len(refused), 1, "the refused reply is named once, not again for its receipt row")
        self.assertIn("reply `re-theirs` refused at HQ", "".join(refused.values()))
        self.assertEqual(self.due(self.watch(PULLED)[0]), {}, "the living-with note has its receipt and interim step")
        self.assertNotIn(theirs, self.store())

    def test_done_is_not_a_receipt_kind_to_ask_for(self):
        self.note("Chat", "aaaaaa", "hub-node")
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            self.file("done", "Fixed", "aaaaaa", "hub-node")
        self.assertEqual(self.store(), {})

    def test_repeat_does_not_add_another_receipt(self):
        name = self.note("Chat", "aaaaaa", "hub-node")
        away = self.note("Pump", "bbbbbb")
        for _ in range(2):
            result = self.file("now", "Chat restored", "aaaaaa", "hub-node")
            self.assertEqual(result[0], 0, result)
            self.assertEqual(self.file("now", "Pump restored", "bbbbbb")[0], 0)
            self.watch(NOW + 120000)
        self.assertEqual([len(self.store()[n]) for n in (name, away)], [1, 1])
        self.assertEqual(len(json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]), 1)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Receipts(n) for n in vars(Receipts) if n.startswith("test_"))
