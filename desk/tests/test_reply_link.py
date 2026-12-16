# Review source
'test reply link'
import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_note_receipts import DUE, Receipts

HERE = Path(__file__).resolve().parent


class ReplyLink(Receipts):
    def setUp(self):
        super().setUp()
        self.sample = self.tmp / "lab-node" / "sample"
        call("init", str(self.sample), "--space", "Sample", "--title", "sample")
        self.ls["machines"].append({"name": "lab-node", "state": "connected"})
        self.ls["terminals"].append({"address": "lab-node/t54", "cwd": str(self.sample), "status": "idle",
                                     "agent": "claude-code", "state": "live", "name": "sample-lead-renew"})
        (self.world / "ls.json").write_text(json.dumps(self.ls))
        (self.world / "get" / "t54.json").write_text(json.dumps({"name": "sample-lead-renew", "state": "live"}))
        (self.world / "get" / "t7.json").write_text(json.dumps({"name": "second", "state": "live"}))
        self.entries.append({"machine": "lab-node", "path": str(self.sample)})
        self.registry.write_text(json.dumps({"desks": self.entries}))

    def at(self, folder, machine, tid, *argv, stdin=""):

        self.cd(folder)
        path = self.world / "labels.json"
        labels = json.loads(path.read_text())
        labels[f"{machine}/{tid}"] = {**labels.get(f"{machine}/{tid}", {}), "role": "lead", "desk": str(folder)}
        path.write_text(json.dumps(labels))
        (self.world / "unreachable").write_text("hub-node\n")
        try:
            with patch.dict(os.environ, {"DESK_MACHINE": machine, "HC_TERMINAL_ID": tid}), \
                    patch.object(desk, "DESK_ROOT", self.tmp / "no-hq-here"), \
                    patch.object(desk, "now_ms", return_value=NOW + 60000):
                return call("ask", *argv, stdin=stdin)
        finally:
            (self.world / "unreachable").unlink()

    def listed(self, folder=None, machine="model-node", tid="t9"):
        return self.at(folder or self.d, machine, tid, "--list")[1]

    def reply_state(self, folder, key):
        return (json.loads((folder / "ASKS" / f"{key}.json").read_text()).get("hq_reply") or {}).get("state")

    def verdicts(self, folder):
        return [json.loads(p.read_text()) for p in sorted((folder / "ANSWERS").glob("note-verdict-*.json"))]

    def test_replay_samples_answer_to_owner_note_ced913(self):

        self.note("IRB status", "ced913", "lab-node", to="Sample / sample-lead-renew")
        path = self.hq / "INBOX" / "triaged" / "2026-12-07-owner-ced913.md"
        path.write_text(desk.with_front_field(path.read_text(), "routed_to", "Sample / sample-lead-renew (lab-node/t54)"))
        self.assertEqual(self.watch(NOW)[1], "baseline")
        code, out, err = self.at(self.sample, "lab-node", "t54", "--key", "irb-status", "--reply-to", "ced913",
                                 stdin="The IRB packet went out.\nTwo forms are still with the school.")
        self.assertEqual(code, 0, err)
        self.assertIn("Reply `irb-status` is queued for HQ; HQ has not accepted it yet", out)
        self.assertNotIn("recorded", out.lower())
        self.assertEqual(self.reply_state(self.sample, "irb-status"), "queued")
        self.assertNotIn("--on hub-node", (self.world / "calls.log").read_text(), "no bot reaches hub-node")
        self.assertIn("then comes to this session in one line and shows in `desk ask --list`", out)
        self.watch(DUE - 1)
        asks = json.loads((self.hq / "data" / "asks.json").read_text())["asks"]
        ask = next(a for a in asks if a["id"] == f"lab-node:{self.sample}:irb-status")
        self.assertTrue(ask["question"].startswith("Answer to your note ced913: The IRB packet went out."))
        spec = importlib.util.spec_from_file_location("portal_for_reply_link", HERE.parent.parent / "portal" / "portal.py")
        portal = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(portal)
        notes = [{"nonce": "aaaaaa" + "0" * 18, "text": "other"}, {"nonce": "ced913" + "0" * 18, "text": "IRB status"}]
        self.assertTrue(portal.is_reply(ask), "the portal puts it under Answers")
        self.assertEqual(portal.reply_note(ask, notes), notes[1], "linked to the note it answers")
        self.assertEqual(self.reply_state(self.sample, "irb-status"), "accepted")
        self.assertIn("HQ accepted reply `irb-status`", self.listed(self.sample, "lab-node", "t54"))
        self.watch(DUE)
        self.assertEqual(len(self.verdicts(self.sample)), 1, "one verdict, kept once")
        self.assertNotIn("--on hub-node", (self.world / "calls.log").read_text())

    def test_a_refused_reply_is_shown_to_its_sender_with_the_reason(self):
        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        code, out, err = self.on("model-node", "--key", "re-theirs", "--reply-to", "aaaaaa", stdin="Merged.")
        self.assertEqual(code, 0, err)
        self.assertIn("queued for HQ", out)
        self.assertNotIn("recorded", out.lower())
        self.watch(DUE - 1)
        self.assertNotIn("re-theirs", self.asked())
        self.assertEqual(self.reply_state(self.d, "re-theirs"), "refused")
        self.assertIn("was routed to Sample / sample",
                      json.loads((self.d / "ASKS" / "re-theirs.json").read_text())["hq_reply"]["why"])
        out = self.on("model-node", "--list")[1]
        self.assertIn("HQ REFUSED reply `re-theirs`", out)
        self.assertIn("was routed to Sample / sample", out)
        self.assertIn("was routed to Sample / sample (lab-node/t9), not to this desk (DEMO / water on model-node)", out)
        self.watch(DUE)
        self.assertEqual(len(self.verdicts(self.d)), 1, "a refusal comes once")

        code, out, err = self.on("model-node", "--key", "re-theirs", "--reply-to", "bbbbbb", stdin="Merged.")
        self.assertEqual(code, 0, err)
        self.assertIn("queued for HQ", out)
        self.assertEqual(self.reply_state(self.d, "re-theirs"), "queued")
        self.watch(DUE + 120000)
        self.assertIn("re-theirs", self.asked())
        self.assertEqual(self.reply_state(self.d, "re-theirs"), "accepted")
        self.assertIn("HQ accepted reply `re-theirs`", self.listed())
        self.assertEqual([v["state"] for v in self.verdicts(self.d)].count("accepted"), 1)

    def test_a_route_hq_fixes_later_turns_the_refusal_into_an_acceptance(self):
        name = self.note("Shared work", "aaaaaa", "lab-node", to="Sample / sample", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-shared", "--reply-to", "aaaaaa", stdin="Merged.")[0], 0)
        self.watch(DUE - 1)
        self.assertEqual(self.reply_state(self.d, "re-shared"), "refused")
        path = self.hq / "INBOX" / "triaged" / name
        path.write_text(desk.with_front_field(path.read_text(), "routed_to",
                        "DEMO / water (model-node/t9) and Sample / sample (lab-node/t9)"))
        self.watch(DUE)
        self.assertEqual(self.reply_state(self.d, "re-shared"), "accepted")
        self.assertEqual(sorted(v["state"] for v in self.verdicts(self.d)), ["accepted", "refused"])
        self.assertIn("HQ accepted reply `re-shared`", self.listed())

    def test_receipts_from_a_bot_are_queued_then_accepted_or_refused(self):
        pump = self.note("Pump is loud", "bbbbbb")
        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        for note in ("bbbbbb", "aaaaaa"):
            code, out, err = self.file("now", "Bearing replaced", note)
            self.assertEqual(code, 0, err)
            self.assertIn(f"Receipt for {note} (now) is queued for HQ", out)
            self.assertIn("HQ has not accepted it yet", out)
            self.assertIn("puts nothing under Answers", out)
            self.assertNotIn("recorded", out.lower())
        self.assertEqual(self.store(), {})
        self.watch(DUE - 1)
        self.assertEqual(set(self.store()), {pump})
        got = {(v["note"], v["receipt"], v["state"]): v for v in self.verdicts(self.d)}
        self.assertEqual(set(got), {("bbbbbb", "now", "accepted"), ("aaaaaa", "now", "refused")})
        self.assertIn("was routed to Sample / sample", got["aaaaaa", "now", "refused"]["why"])
        out = self.on("model-node", "--list")[1]
        self.assertIn("HQ REFUSED the receipt for note aaaaaa (now)", out)
        self.assertIn("HQ accepted the receipt for note bbbbbb (now)", out)
        out = self.file("now", "Bearing replaced", "aaaaaa")[1]
        self.assertIn("Receipt for aaaaaa (now) was already filed", out)
        self.assertIn("HQ REFUSED the receipt for note aaaaaa (now)", out)
        self.assertNotIn("queued for HQ", out, "the same receipt again is not a new one HQ has yet to judge")
        self.watch(DUE)
        self.assertEqual(len(self.verdicts(self.d)), 2, "each verdict comes once")

        path = self.hq / "INBOX" / "triaged" / "2026-12-07-owner-aaaaaa.md"
        path.write_text(desk.with_front_field(path.read_text(), "routed_to",
                        "DEMO / water (model-node/t9) and Sample / sample (lab-node/t9)"))
        self.watch(DUE + 120000)
        out = self.on("model-node", "--list")[1]
        self.assertIn("HQ accepted the receipt for note aaaaaa (now)", out)
        self.assertNotIn("REFUSED", out)

    def test_a_done_receipt_hq_cannot_record_is_told_apart_from_its_accepted_reply(self):
        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", "--done",
                                 stdin="Bearing replaced.")[0], 0)
        def full(*args, **kwargs):
            raise OSError("disk full")

        with patch.object(desk, "record_note_receipt", full):
            self.watch(DUE - 1)
        self.assertEqual(self.reply_state(self.d, "re-pump"), "accepted")
        got = {(v["what"], v["receipt"], v["state"]): v for v in self.verdicts(self.d)}
        self.assertEqual(set(got), {("reply", "", "accepted"), ("receipt", "done", "refused")})
        self.assertIn("could not be recorded (OSError)", got["receipt", "done", "refused"]["why"])
        self.assertIn("HQ REFUSED the receipt for note bbbbbb (done)", self.on("model-node", "--list")[1])
        self.watch(DUE)
        self.assertIn("HQ accepted the receipt for note bbbbbb (done)", self.on("model-node", "--list")[1])

    def test_the_same_receipt_with_no_safe_interim_is_its_own_filing(self):
        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        args = ("--reply-to", "bbbbbb", "--fyi", "--receipt", "date")
        out = self.on("model-node", *args, stdin="2026-12-20 new bearing")[1]
        self.assertIn("is queued for HQ", out)
        self.watch(DUE - 1)
        self.assertIn("HQ accepted the receipt for note bbbbbb (date)", self.listed())
        out = self.on("model-node", *args, "--no-safe-interim", stdin="2026-12-20 new bearing")[1]
        self.assertIn("is queued for HQ", out, "another row, which HQ has not judged")
        self.assertNotIn("already", out)
        rows = json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]
        self.assertEqual(len({r["filing"] for r in rows}), 2)
        self.watch(DUE)
        self.assertEqual(sorted(v["filing"] for v in self.verdicts(self.d)), sorted(r["filing"] for r in rows))
        self.assertEqual(self.listed().count("HQ accepted the receipt for note bbbbbb (date)"), 2)

    def test_the_same_words_from_a_second_terminal_are_one_record_and_it_is_told_so_at_once(self):

        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        first = self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", stdin="Bearing replaced.")[1]
        self.assertIn("Reply `re-pump` is queued for HQ", first)
        again = self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", stdin="Bearing replaced.")[1]
        self.assertIn("Reply `re-pump` is queued for HQ", again, "the same terminal again")
        second = self.at(self.d, "model-node", "t7", "--key", "re-pump", "--reply-to", "bbbbbb", stdin="Bearing replaced.")[1]
        self.assertIn("Reply `re-pump` was already queued for HQ by terminal t9 with these words: it stays one "
                      "record", second)
        self.assertIn("comes to this session and to that one in one line each, and shows in `desk ask --list`", second)
        receipt = ("--reply-to", "bbbbbb", "--fyi", "--receipt", "now")
        self.assertIn("is queued for HQ", self.on("model-node", *receipt, stdin="Bearing replaced")[1])
        second = self.at(self.d, "model-node", "t7", *receipt, stdin="Bearing replaced")[1]
        self.assertIn("Receipt for bbbbbb (now) was already queued for HQ by terminal t9", second)
        self.assertIn("it stays one record and HQ has not accepted it yet", second)
        self.assertIn("comes to this session and to that one in one line each, and shows in `desk ask --list`", second)
        rows = json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]
        self.assertEqual(len(rows), 1)
        self.watch(DUE - 1)
        self.assertEqual(sorted(v["what"] for v in self.verdicts(self.d)), ["receipt", "reply"])
        listed = self.listed(tid="t7")
        self.assertIn("HQ accepted reply `re-pump`", listed, "either terminal reads the verdict in the list")
        self.assertIn("HQ accepted the receipt for note bbbbbb (now)", listed)

    def told(self, target="t9"):
        return [s["text"] for s in self.sends() if s["target"].endswith(target) and "what you filed" in s["text"]]

    def test_a_done_reply_and_its_receipt_accepted_in_one_pass_are_one_line_to_their_filer(self):

        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", "--done",
                                 stdin="Bearing replaced.")[0], 0)
        self.assertEqual(self.told(), [], "nothing is said before HQ has answered")
        self.watch(DUE - 1)
        line, = self.told()
        self.assertIn("2 status lines about what you filed", line)
        self.assertIn("HQ accepted your reply `re-pump` to note bbbbbb (the owner's portal shows it under Answers)", line)
        self.assertIn("HQ accepted your receipt for note bbbbbb (done", line)
        self.watch(DUE)
        self.assertEqual(len(self.told()), 1)
        ledger = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"]
        self.assertEqual(sorted(r["state"] for r in ledger.values()), ["delivered", "delivered"])

    def test_a_refusal_is_sent_with_its_reason_and_a_later_acceptance_is_a_second_line(self):
        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-theirs", "--reply-to", "aaaaaa", stdin="Merged.")[0], 0)
        self.watch(DUE - 1)
        line, = self.told()
        self.assertIn("HQ REFUSED your reply `re-theirs` to note aaaaaa, so the owner does not see it and nothing "
                      "was recorded (reason: ", line)
        with patch.object(desk, "now_ms", return_value=NOW):
            desk.note_routed(self.hq / "INBOX" / "2026-12-07-owner-aaaaaa.md", "DEMO / water (model-node/t9)")
        self.watch(DUE)
        self.assertEqual(len(self.told()), 2)
        self.assertIn("HQ accepted your reply `re-theirs`", self.told()[1])

    def test_a_desk_whose_desk_py_does_not_know_the_batch_is_given_its_verdicts_one_by_one(self):
        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", stdin="Bearing replaced.")[0], 0)
        real, single = desk.deliver_remote, []

        def older(machine, path, payload):
            if payload.get("via") == desk.NOTE_VERDICTS_VIA:
                return {"id": None, "result": "not_applied", "detail": "no ask named None"}
            single.append(payload.get("via"))
            return real(machine, path, payload)

        with patch.object(desk, "deliver_remote", older):
            self.watch(DUE - 1)
        self.assertEqual(single, [desk.NOTE_VERDICT_VIA])
        self.assertEqual(self.reply_state(self.d, "re-pump"), "accepted")
        rec, = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"].values()
        self.assertEqual(rec["state"], "delivered")

    def test_a_send_hc_refuses_is_kept_at_hq_with_hcs_own_error_and_tried_again(self):
        self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", stdin="Bearing replaced.")[0], 0)
        (self.world / "refuse_send").write_text("draft in progress")
        self.watch(DUE - 1)
        self.assertEqual(self.told(), [])
        self.assertEqual(self.reply_state(self.d, "re-pump"), "accepted", "the list shows it meanwhile")
        rec, = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"].values()
        self.assertEqual((rec.get("state"), rec["attempts"]), (None, 1))
        self.assertIn("telling t9 failed: draft in progress", rec["detail"])
        (self.world / "refuse_send").unlink()
        self.watch(DUE)
        self.assertEqual(len(self.told()), 1)
        rec, = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"].values()
        self.assertEqual(rec["state"], "delivered")
        self.watch(DUE + 120000)
        self.assertEqual(len(self.told()), 1)

    def test_a_done_reply_from_a_bot_says_queued_for_both_parts(self):
        self.note("Pump is loud", "bbbbbb")
        code, out, err = self.on("model-node", "--key", "re-pump", "--reply-to", "bbbbbb", "--done", stdin="Bearing replaced.")
        self.assertEqual(code, 0, err)
        self.assertIn("Reply `re-pump` is queued for HQ", out)
        self.assertIn("Receipt for bbbbbb (done) is queued for HQ", out)
        self.assertEqual(out.count("then comes to this session in one line and shows in `desk ask --list`"), 2)
        self.assertNotIn("recorded", out.lower())

    def test_a_receipt_on_hqs_machine_says_what_the_owner_does_not_see(self):

        self.note("Chat", "aaaaaa", "hub-node")
        code, out, err = self.file("date", "2026-12-20 the lasting fix", "aaaaaa", "hub-node")
        self.assertEqual(code, 0, err)
        self.assertIn("Receipt recorded at HQ for aaaaaa (date). The owner sees it only as a step under his note", out)
        self.assertIn("A receipt is not an answer: it opens no ask, puts nothing under Answers", out)
        self.assertIn("desk ask --key <key> --reply-to aaaaaa", out)
        self.assertEqual([p.name for p in (self.d / "ASKS").glob("*.json") if p.stem != "test-tank"], [])
        code, out, err = self.on("hub-node", "--key", "re-chat", "--reply-to", "aaaaaa", stdin="Restored.")
        self.assertEqual(code, 0, err)
        self.assertNotIn("queued for HQ", out, "on HQ's machine the route is checked at once")
        self.assertIsNone(self.reply_state(self.d, "re-chat"))

    def test_a_verdict_that_cannot_be_delivered_is_tried_again(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        real = desk.deliver_remote

        def down(machine, path, payload):
            if payload.get("via") == desk.NOTE_VERDICTS_VIA:
                raise desk.DeliveryFailed("model-node did not answer")
            return real(machine, path, payload)

        with patch.object(desk, "deliver_remote", down):
            self.watch(DUE - 1)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "queued")
        ledger = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"]
        self.assertEqual([(r["attempts"], r.get("state")) for r in ledger.values()], [(1, None)])
        self.watch(DUE)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted")
        self.assertEqual(len(self.verdicts(self.d)), 1)

    def test_a_verdict_still_owed_after_ten_failed_passes_is_tried_each_hour(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        real, calls = desk.deliver_remote, []

        def down(machine, path, payload):
            if payload.get("via") == desk.NOTE_VERDICTS_VIA:
                calls.append(1)
                raise desk.DeliveryFailed("model-node did not answer")
            return real(machine, path, payload)

        with patch.object(desk, "deliver_remote", down):
            self.watch(DUE)
            for n in range(1, 12):
                desk.deliver_note_verdicts(self.hq, self.entries, "hub-node", DUE + n * 120000)
        self.assertEqual(len(calls), desk.NOTE_VERDICT_TRIES, "then it waits")
        desk.deliver_note_verdicts(self.hq, self.entries, "hub-node", DUE + 12 * 120000 + desk.NOTE_VERDICT_SLOW_MS)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted")
        self.assertEqual(len(self.verdicts(self.d)), 1)

    def test_hq_gives_up_on_a_verdict_after_the_last_hourly_try_and_records_why(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        real, calls = desk.deliver_remote, []

        def down(machine, path, payload):
            if payload.get("via") == desk.NOTE_VERDICTS_VIA:
                calls.append(1)
                raise desk.DeliveryFailed("model-node did not answer")
            return real(machine, path, payload)

        with patch.object(desk, "deliver_remote", down):
            self.watch(DUE)
            for n in range(1, desk.NOTE_VERDICT_MAX_TRIES + 5):
                desk.deliver_note_verdicts(self.hq, self.entries, "hub-node", DUE + n * desk.NOTE_VERDICT_SLOW_MS)
        self.assertEqual(len(calls), desk.NOTE_VERDICT_MAX_TRIES)
        rec, = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"].values()
        self.assertEqual((rec["state"], rec["attempts"]), ("not_applied", desk.NOTE_VERDICT_MAX_TRIES))
        self.assertEqual(rec["detail"], f"gave up after {desk.NOTE_VERDICT_MAX_TRIES} tries; the last error: "
                                        "model-node did not answer")
        self.assertEqual(self.reply_state(self.d, "re-mine"), "queued", "the desk was never reached: it still says queued")

    def test_a_reply_reworded_and_put_back_between_two_passes_hears_its_verdict_again(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        self.watch(DUE - 1)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "aaaaaa", stdin="Merged.")[0], 0)
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "queued")
        self.watch(DUE)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted", "HQ never saw the other wording")
        self.assertEqual(len(self.verdicts(self.d)), 2)
        self.watch(DUE + 120000)
        self.assertEqual(len(self.verdicts(self.d)), 2, "and gets no third verdict")

        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "aaaaaa", stdin="Merged.")[0], 0)
        self.watch(DUE + 240000)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "refused")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        self.watch(DUE + 360000)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted")
        self.assertEqual(len(self.verdicts(self.d)), 4)

    def test_a_verdict_cut_short_after_the_ask_was_written_is_done_again_whole(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.watch(NOW)[1], "baseline")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        filing = json.loads((self.d / "ASKS" / "re-mine.json").read_text())["hq_reply"]["filing"]
        payload = {"via": "note-reply", "id": "b" * 24, "desk": str(self.d), "what": "reply", "key": "re-mine",
                   "note": "bbbbbb", "receipt": "", "filing": filing, "state": "accepted", "why": ""}
        real = desk.write_json

        def cut(path, data):
            if "note-verdict-" in str(path):
                raise OSError("disk full")
            return real(path, data)

        with patch.object(desk, "write_json", cut), self.assertRaises(OSError):
            desk.apply_note_verdict(self.d, payload, NOW)
        self.assertEqual(self.verdicts(self.d), [])
        again = desk.apply_note_verdict(self.d, payload, NOW)
        self.assertNotIn("repeat", again)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "accepted")
        self.assertEqual(len(self.verdicts(self.d)), 1)
        self.assertTrue(desk.apply_note_verdict(self.d, payload, NOW)["repeat"])

    def test_a_verdict_on_the_old_token_cannot_write_over_a_reply_being_filed_again(self):

        import threading
        self.note("Water's pump", "bbbbbb", marked=False)
        self.note("Sample's banner", "aaaaaa", "lab-node", to="Sample / sample")
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "aaaaaa", stdin="Merged.")[0], 0)
        old = json.loads((self.d / "ASKS" / "re-mine.json").read_text())["hq_reply"]["filing"]
        payload = {"via": "note-reply", "id": "d" * 24, "desk": str(self.d), "what": "reply", "key": "re-mine",
                   "note": "aaaaaa", "receipt": "", "filing": old, "state": "refused", "why": "routed elsewhere"}
        real, got = desk.ask_open, {}

        def verdict():
            got["result"] = desk.apply_note_verdict(self.d, payload, NOW)

        def refile_with_the_verdict_arriving(*args, **kwargs):
            thread = threading.Thread(target=verdict)
            thread.start()
            thread.join(1)
            got["waited"] = thread.is_alive()
            got["thread"] = thread
            return real(*args, **kwargs)

        with patch.object(desk, "ask_open", refile_with_the_verdict_arriving):
            self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        got["thread"].join(30)
        self.assertTrue(got["waited"], "the verdict waited for the refile")
        self.assertEqual(got["result"]["result"], "not_applied")
        ask = json.loads((self.d / "ASKS" / "re-mine.json").read_text())
        self.assertEqual(ask["question"], "Answer to your note bbbbbb: Merged.")
        self.assertEqual(ask["hq_reply"]["state"], "queued")
        self.assertNotEqual(ask["hq_reply"]["filing"], old)
        self.assertEqual(self.verdicts(self.d), [])

    def test_the_desk_takes_only_a_verdict_for_a_reply_it_queued(self):
        self.note("Water's pump", "bbbbbb", marked=False)
        self.assertEqual(self.on("model-node", "--key", "re-mine", "--reply-to", "bbbbbb", stdin="Merged.")[0], 0)
        filing = json.loads((self.d / "ASKS" / "re-mine.json").read_text())["hq_reply"]["filing"]
        base = {"via": "note-reply", "id": "a" * 24, "desk": str(self.d), "what": "reply", "key": "re-mine",
                "note": "bbbbbb", "receipt": "", "filing": filing, "state": "refused", "why": "no"}
        for bad in ({"id": "../x"}, {"state": "done"}, {"key": "../../x"}, {"key": "test-tank"}, {"filing": "0" * 12},
                    {"filing": 7}):
            self.assertEqual(desk.apply_note_verdict(self.d, dict(base, **bad), NOW)["result"], "not_applied", bad)


        for missing in ({"key": "no-such-reply"}, {"what": "receipt", "receipt": "now", "filing": "1" * 12}):
            with self.assertRaises(OSError, msg=missing):
                desk.apply_note_verdict(self.d, dict(base, **missing), NOW)
        self.assertEqual(self.reply_state(self.d, "re-mine"), "queued")
        self.assertEqual(self.verdicts(self.d), [])
        with patch.dict(os.environ, {"HC_TERMINAL_ID": "t9"}), self.assertRaises(desk.DeskError):
            desk.answers_in(self.d, json.dumps(base), os.environ, NOW)

    def test_every_reader_matches_a_filing_by_its_token_and_never_by_its_words(self):

        import inspect
        for reader in (desk.note_verdict, desk.plan_note_verdicts, desk.deliver_note_verdicts,
                       desk.apply_note_verdict, desk.latest_receipt_verdicts, desk.receipt_verdict_lines):
            source = inspect.getsource(reader)
            for word in ('"text"', "question", "no_safe_interim", "text_mark", "sha256(str"):
                self.assertNotIn(word, source, f"{reader.__name__} reads {word}")
        snap = {"machine": "model-node", "path": str(self.d), "ok": True}
        same_words = [desk.note_verdict(snap, "receipt", None, "bbbbbb", "date", f, None) for f in ("a" * 12, "b" * 12)]
        other_words = desk.note_verdict(snap, "receipt", None, "cccccc", "now", "a" * 12, None)
        desk.plan_note_verdicts(self.hq, same_words, [snap], NOW)
        ledger = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"]
        self.assertEqual(len(ledger), 2, "the same note, kind and words filed twice are two filings")
        desk.plan_note_verdicts(self.hq, same_words + [other_words], [snap], NOW)
        ledger = json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"]
        self.assertEqual(len(ledger), 2, "one filing is one record, whatever words come with it")
        self.assertEqual({r["n"] for r in ledger.values()}, {1}, "and its verdict is not given again")

    def test_records_without_a_token_are_read_as_before_and_get_no_verdict(self):

        pump = self.note("Pump is loud", "bbbbbb")
        self.assertEqual(self.watch(NOW)[1], "baseline")
        old_row = {"note": "bbbbbb", "kind": "now", "text": "Bearing replaced", "no_safe_interim": False,
                   "at": desk.iso(NOW)}
        desk.write_json(self.d / "data" / desk.NOTE_RECEIPTS_FILED, {"receipts": [old_row, dict(old_row, queued=True)]})
        self.assertEqual(self.on("model-node", "--key", "re-old", "--reply-to", "bbbbbb", stdin="Looking.")[0], 0)
        path = self.d / "ASKS" / "re-old.json"
        ask = json.loads(path.read_text())
        del ask["hq_reply"]
        path.write_text(json.dumps(ask))
        for at in (DUE - 1, DUE):
            self.watch(at)
        self.assertEqual([(r["kind"], r["text"]) for r in self.store()[pump]], [("now", "Bearing replaced")],
                         "recorded once, not lost and not doubled")
        self.assertIn("re-old", self.asked())
        self.assertEqual(self.verdicts(self.d), [])
        self.assertFalse((self.hq / "data" / desk.NOTE_VERDICTS).exists()
                         and json.loads((self.hq / "data" / desk.NOTE_VERDICTS).read_text())["verdicts"])
        out = self.file("now", "Bearing replaced", "bbbbbb")[1]
        self.assertIn("is queued for HQ", out, "filed anew with a token: the old rows carry none to answer")
        self.watch(DUE + 120000)
        self.assertEqual(len(self.store()[pump]), 1, "HQ's store still holds it once")
        self.assertEqual([v["state"] for v in self.verdicts(self.d)], ["accepted"])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ReplyLink(n) for n in vars(ReplyLink) if n.startswith("test_"))
