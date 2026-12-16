# Review source
'test answers'
import contextlib
import io
import json
import os
import random
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from test_desk import HERE, NOW, TmpCase, call, desk

MIN = 60_000


def answer_rec(aid, ask_id, at_ms, answer="A: Tooling will abort it", choice="A", asked_at=None, question="Abort?"):
    return {"type": "answer", "id": aid, "ask_id": ask_id, "key": ask_id.rsplit(":", 1)[1],
            "desk": {"label": "X / y"}, "asked_at": asked_at, "question": question, "choice": choice,
            "text": None, "answer": answer, "at": desk.iso(at_ms), "at_ms": at_ms,
            "by": "user2@example.invalid", "device": "192.0.2.1"}


class ChoicesAndPriority(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self.d = self.tmp / "desks" / "x" / "y"
        call("init", str(self.d), "--space", "X", "--title", "y")
        self.cd(self.d)

    def test_meta_checks(self):
        m = desk.ask_meta(["A: Tooling will abort it", "B: Tooling will finish it"], "A")
        self.assertEqual((m["recommend"], m["priority"], m["order"]), ("A", 2, None))
        self.assertEqual(desk.ask_meta(["A: Tooling will abort it", "B: x"], "B: x")["recommend"], "B")
        self.assertEqual(desk.ask_meta(["OK", "Object"], "OK", 3, 4)["priority"], 3)
        for args in [(["A: x"], "C"), (["A: x", "A: y"], None), (["A: x"], None, 4), (["A: x"], None, 0),
                     (["", "B: y"], None), ([], "A")]:
            with self.assertRaises(desk.DeskError, msg=args):
                desk.ask_meta(*args)

    def test_ask_stores_options_recommendation_priority_and_order(self):
        code, out, err = call("ask", "--kind", "decision", "--key", "pick", "--option", "A: Tooling will abort it", "--option", "B: Tooling will finish it",
                              "--recommend", "A", "--priority", "1", "--reason", "down: the site is not answering",
                              "--order", "3",
                              stdin="4. Half-finished merge\nAborting loses only the partial fixes.")
        self.assertEqual(code, 0, err)
        ask = json.loads((self.d / "ASKS" / "pick.json").read_text())
        self.assertEqual((ask["options"], ask["recommend"], ask["priority"], ask["order"]),
                         (["A: Tooling will abort it", "B: Tooling will finish it"], "A", 1, 3))
        self.assertNotIn("answer_log", ask)
        code, _, err = call("ask", "--kind", "decision", "--key", "bad", "--option", "A: You choose x", "--recommend", "Z", stdin="q")
        self.assertEqual(code, 2)
        self.assertIn("--recommend 'Z' is not one of the options (A)", err)
        self.assertFalse((self.d / "ASKS" / "bad.json").exists())
        self.assertEqual(call("ask", "--close", "pick", "--answer", "x", "--priority", "1")[0], 2)

    def test_default_priority_and_answer_log(self):
        log = self.tmp / "DECISIONS.md"
        log.write_text("# d\n")
        call("ask", "--kind", "decision", "--key", "plain", "--answer-log", str(log), stdin="q?\ncontext")
        ask = json.loads((self.d / "ASKS" / "plain.json").read_text())
        self.assertEqual((ask["priority"], ask["recommend"], ask["answer_log"]), (3, None, str(log)))
        self.assertEqual(call("ask", "--kind", "decision", "--key", "nolog", "--answer-log", str(self.tmp / "none.md"), stdin="q")[0], 2)

    def test_sort_is_priority_then_order_then_age(self):
        def a(key, at, p=None, order=None):
            return dict({"key": key, "asked_at": at, "state": "open"},
                        **({"priority": p} if p else {}), **({"order": order} if order is not None else {}))
        asks = [a("p2-old", "2026-01-01T00:00:00Z"), a("p3", "2025-01-01T00:00:00Z", 3),
                a("p1-o2", "2026-06-01T00:00:00Z", 1, 2), a("p1-o1", "2026-07-01T00:00:00Z", 1, 1),
                a("p1-age", "2025-01-01T00:00:00Z", 1), a("p2-new", "2026-02-01T00:00:00Z", 2)]
        snaps = [{"ok": True, "machine": "m", "path": "/d", "asks": asks}]
        self.assertEqual([x["key"] for _, x in desk.open_asks(snaps)],
                         ["p1-o1", "p1-o2", "p1-age", "p2-old", "p2-new", "p3"])

    def test_portal_lines_are_their_own_kind(self):
        line = f"{desk.ANSWER_MARK} Ask `k`: \"q\" Answer: yes"
        self.assertEqual(desk.prompt_kind(line), "portal")
        self.assertEqual(desk.prompt_kind("  " + line), "portal")
        self.assertEqual(desk.prompt_kind("I said " + desk.ANSWER_MARK), "owner")
        ask = {"key": "k", "state": "open", "asked_at": "2026-12-03T10:00:00Z"}
        why = desk.close_refusal(ask, "k", {"kind": "portal", "at": "2026-12-03T11:00:00Z"}, NOW)
        self.assertIn("portal answer to another ask", why)
        for mark, what in ((desk.POKE_MARK, "poke"), (desk.RETRACT_MARK, "retraction")):
            self.assertEqual(desk.prompt_kind(f"{mark} x"), "portal")
            self.assertEqual(desk.prompt_kind(f"what does {mark} mean?"), "owner")
            why = desk.close_refusal(ask, "k", {"kind": "portal", "portal": what, "at": "2026-12-03T11:00:00Z"}, NOW)
            self.assertIn(f"the owner's portal {what}, which answers no ask", why)
        self.assertIn("recorded owner activity", desk.prompt_context("portal", [ask]))


class HarnessPrompts(TmpCase):

    PROMPTS = HERE / "fixtures" / "prompts"

    def test_harness_only_prompts(self):
        for name in ("task_notification_mac_t67.txt", "system_reminder_only.txt", "local_command_caveat.txt"):
            text = (self.PROMPTS / name).read_text()
            self.assertEqual(desk.prompt_kind(text), "harness", name)
            self.assertEqual(desk.typed_text(text), "", name)

    def test_typed_text_survives_the_blocks(self):
        reminder = (self.PROMPTS / "system_reminder_only.txt").read_text()
        self.assertEqual(desk.prompt_kind(reminder + "\nB, go ahead"), "owner")
        self.assertEqual(desk.typed_text(reminder + "\nB, go ahead"), "B, go ahead")
        slash = (self.PROMPTS / "slash_command_with_args.txt").read_text()
        self.assertEqual(desk.prompt_kind(slash), "owner")
        self.assertEqual(desk.prompt_kind("<task-notification>unclosed"), "owner")
        self.assertEqual(desk.prompt_kind("<artifact-content-authored-by-others/>"), "harness")
        self.assertEqual(desk.prompt_kind("<system-reminderish>x</system-reminderish>"), "owner")

    def test_a_task_notification_cannot_close_an_ask(self):
        self.fake_hc()
        d = self.tmp / "desks" / "admin"
        call("init", str(d), "--space", "Admin", "--title", "admin")
        os.environ["HC_TERMINAL_ID"] = "t67"
        self.cd(d)
        call("ask", "--kind", "decision", "--key", "pick", stdin="Pick one\ncontext")
        payload = {"prompt": (self.PROMPTS / "task_notification_mac_t67.txt").read_text(), "session_id": "s",
                   "cwd": str(d)}
        out = __import__("io").StringIO()
        desk.prompt(payload, out, os.environ)
        self.assertEqual(desk.read_prompt_record("t67")["kind"], "harness")
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("generated by the agent harness", context)
        self.assertIn("Open asks (`pick`) stay open", context)
        code, _, err = call("ask", "--close", "pick", "--answer", "yes")
        self.assertEqual(code, 2)
        self.assertIn("generated by the agent harness", err)
        del os.environ["HC_TERMINAL_ID"]


class OnlyTheFakeHc(TmpCase):
    def test_tests_never_reach_a_real_hc(self):
        fake = os.environ["DESK_ONLY_HC"]
        self.assertTrue(fake.startswith(str(self.tmp)))
        self.assertEqual(desk.hc_bin(), fake)
        os.environ["DESK_ONLY_HC"] = "/nonexistent/hc"
        self.assertIsNone(desk.hc_bin())
        self.assertNotEqual(desk.run(["hc", "label", "t1", "x=y"]).returncode, 0)
        self.assertTrue(desk.hc_path().startswith("/nonexistent"))


class ApplyAnswer(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self.d = self.tmp / "desks" / "x" / "y"
        call("init", str(self.d), "--space", "X", "--title", "y")
        self.log = self.tmp / "OWNER-DECISIONS.md"
        self.log.write_text("# Decisions\n\n## Done\n\n- 1. old\n")
        self.ask = desk.new_ask("pick", "4. Half-finished merge\nmore", ["A: Tooling will abort it", "B: Tooling will finish it"], NOW,
                                self.d, {"label": "X / w (hub-node/t9)", "machine": "hub-node", "terminal": "t9"},
                                meta=desk.ask_meta(["A: Tooling will abort it", "B: Tooling will finish it"], "A", answer_log=str(self.log)))
        desk.write_json(self.d / "ASKS" / "pick.json", self.ask)
        (self.d / "STATUS.md").write_text(desk.status_with_ask((self.d / "STATUS.md").read_text(), self.ask))
        (self.world / "labels.json").write_text(json.dumps({"t9": {"needs-owner": "pick"}}))
        self.live()

    def live(self, state="live"):
        (self.world / "get" / "t9.json").write_text(json.dumps({"name": "w", "state": state}))

    def payload(self, aid="a" * 24, **kw):
        return dict(desk.delivery_payload(answer_rec(aid, f"hub-node:{self.d}:pick", NOW,
                                                     asked_at=self.ask["asked_at"])), **kw)

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def stored(self):
        return json.loads((self.d / "ASKS" / "pick.json").read_text())

    def test_live_asker_is_told_once_and_the_ask_closes(self):
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual((res["result"], res["notified"]), ("delivered", True))
        ask = self.stored()
        self.assertEqual((ask["state"], ask["answer"], ask["answered_by"]), ("closed", "A: Tooling will abort it",
                                                                            "owner via portal"))
        self.assertEqual(ask["closed_by"]["answer_id"], "a" * 24)
        self.assertEqual(desk.status_ask_keys((self.d / "STATUS.md").read_text()), [])
        self.assertNotIn("HQ portal", (self.d / "STATUS.md").read_text())
        self.assertEqual(json.loads((self.world / "labels.json").read_text())["t9"], {})
        self.assertTrue((self.d / "ANSWERS" / f"{'a' * 24}.json").is_file())
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]["target"], "t9")
        self.assertEqual(sends[0]["text"], f"{desk.ANSWER_MARK} Ask `pick`: \"4. Half-finished merge\" "
                                           "Answer: A: Tooling will abort it (Recorded in ASKS/pick.json; it answers this "
                                           "question only.)")
        self.assertEqual(desk.prompt_kind(sends[0]["text"]), "portal")
        text = self.log.read_text()
        self.assertIn("\n## Answered in the portal\n\n- `pick`: 4. Half-finished merge **Answer: A: Tooling will abort it**", text)
        self.assertEqual(desk.check_desk(self.d), [])
        again = desk.apply_answer(self.d, self.payload(), NOW + 2 * MIN)
        self.assertEqual((again["result"], again.get("repeat")), ("delivered", True))
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.log.read_text(), text)
        other = desk.apply_answer(self.d, self.payload("b" * 24), NOW + 3 * MIN)
        self.assertEqual(other["result"], "not_applied")
        self.assertIn("already closed", other["detail"])
        self.assertEqual(len(self.sends()), 1)

    def test_gone_asker_keeps_the_answer_in_status(self):
        (self.world / "get" / "t9.json").unlink()
        (self.world / "labels.json").write_text("{}")
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual((res["result"], res["notified"]), ("asker_gone", False))
        self.assertEqual(self.sends(), [])
        status = (self.d / "STATUS.md").read_text()
        now = dict(desk.parse_sections(status))["Now"]
        self.assertIn("- Owner answered ask `pick` in the HQ portal", now)
        self.assertIn("The asking session X / w (hub-node/t9) did not get it", now)
        self.assertEqual(desk.status_problems(status), [])
        desk.apply_answer(self.d, self.payload(), NOW + 2 * MIN)
        self.assertEqual((self.d / "STATUS.md").read_text(), status)

    def test_finished_terminal_is_gone(self):
        self.live("finished")
        self.assertEqual(desk.apply_answer(self.d, self.payload(), NOW)["result"], "asker_gone")

    def test_failed_send_is_recorded_and_never_retried(self):
        (self.world / "refuse_send").write_text("draft in progress")
        res = desk.apply_answer(self.d, self.payload(), NOW)
        self.assertEqual(res["result"], "asker_gone")
        self.assertIn("telling X / w (hub-node/t9) failed: draft in progress", res["detail"])
        (self.world / "refuse_send").unlink()
        self.assertEqual(desk.apply_answer(self.d, self.payload(), NOW)["result"], "asker_gone")
        self.assertEqual(self.sends(), [])

    def test_interrupted_send_is_not_repeated(self):
        ask = self.stored()
        ask.update(state="closed", portal_answer={"id": "a" * 24, "notify": "sending", "result": None})
        desk.write_json(self.d / "ASKS" / "pick.json", ask)
        res = desk.apply_answer(self.d, self.payload(), NOW)
        self.assertEqual(res["result"], "asker_gone")
        self.assertEqual(self.sends(), [])
        self.assertEqual(desk.status_ask_keys((self.d / "STATUS.md").read_text()), [])

    def test_refusals(self):
        self.assertIn("refused", desk.apply_answer(self.d, self.payload(via="note"), NOW)["detail"])
        self.assertIn("refused", desk.apply_answer(self.d, self.payload(answer="  "), NOW)["detail"])
        self.assertIn("refused", desk.apply_answer(self.d, self.payload(id="../x"), NOW)["detail"])
        with self.assertRaises(OSError):
            desk.apply_answer(self.d, self.payload(key="zzz"), NOW)
        res = desk.apply_answer(self.d, self.payload(asked_at="2020-01-01T00:00:00Z"), NOW)
        self.assertIn("changed since the owner saw it", res["detail"])
        ask = self.stored()
        ask.update(state="withdrawn", reason="moot", closed_at="2026-12-03T00:00:00Z")
        desk.write_json(self.d / "ASKS" / "pick.json", ask)
        self.assertIn("already withdrawn", desk.apply_answer(self.d, self.payload(), NOW)["detail"])
        self.assertEqual(self.stored()["state"], "withdrawn")
        self.assertEqual(self.sends(), [])

    def test_a_read_error_on_the_ask_keeps_his_answer_and_wait_no_pending_until_it_reads(self):

        import errno
        hq, portal = self.tmp / "hq", self.tmp / "portal" / "answers.jsonl"
        hq.mkdir()
        portal.parent.mkdir()
        ask_path, real_read = self.d / "ASKS" / "pick.json", Path.read_text
        entries = [{"machine": "hub-node", "path": str(self.d)}]

        def failing(code):
            def read_text(p, *a, **k):
                if Path(p) == ask_path:
                    raise OSError(code, os.strerror(code), str(p))
                return real_read(p, *a, **k)
            return patch.object(Path, "read_text", read_text)

        def record(aid):
            [rec] = [r for r in json.loads((hq / "data" / "answers.json").read_text())["answers"] if r["id"] == aid]
            return rec

        now, n = NOW + desk.DELIVER_AFTER_MS, 0
        for code in (errno.EACCES, errno.ENOENT, errno.EIO):
            with self.subTest(errno=errno.errorcode[code]):
                for kind in ("answer", "retract"):
                    n += 1
                    rid = f"{n:02x}" + "0" * 22
                    if kind == "answer":
                        aid = rid
                        rec = answer_rec(aid, f"hub-node:{self.d}:pick", now - desk.DELIVER_AFTER_MS,
                                         asked_at=self.stored()["asked_at"], question=self.ask["question"])
                    else:
                        rec = {"type": "retract", "id": rid, "answer": aid, "at": desk.iso(now), "at_ms": now,
                               "by": "user2@example.invalid", "device": "192.0.2.1"}
                    with open(portal, "a") as f:
                        f.write(json.dumps(rec) + "\n")
                    sends, log = len(self.sends()), self.log.read_text()
                    with failing(code):
                        desk.deliver_answers(hq, portal, entries, "hub-node", now)
                    self.assertEqual(record(rid)["state"], "delivering", f"{kind}: {record(rid)}")
                    self.assertIn(os.strerror(code), record(rid)["last_error"])
                    self.assertEqual(self.stored()["state"], "open" if kind == "answer" else "closed",
                                     f"{kind}: the ask is as it was while it cannot be read")
                    self.assertEqual((len(self.sends()), self.log.read_text()), (sends, log))
                    now += 40 * 24 * 3600_000
                    for _ in range(2):
                        desk.deliver_answers(hq, portal, entries, "hub-node", now)
                        self.assertEqual(record(rid)["state"], "delivered", f"{kind}: {record(rid)}")
                        self.assertEqual(self.stored()["state"], "closed" if kind == "answer" else "open")
                        self.assertEqual(len(self.sends()), sends + 1, f"{kind}: the session is told once")
                        if kind == "answer":
                            self.assertEqual(self.stored()["closed_by"]["answer_id"], aid)
                            self.assertEqual(self.log.read_text().count(f"(portal answer {aid[:12]})"), 1,
                                             "the answer log has it once")
                        now += 40 * 24 * 3600_000

    def test_no_read_failure_at_any_read_finalizes_a_plain_answer_or_its_wait_no(self):

        import errno
        hq, portal = self.tmp / "hq", self.tmp / "portal" / "answers.jsonl"
        hq.mkdir()
        portal.parent.mkdir()
        ask_path, real_read = self.d / "ASKS" / "pick.json", Path.read_text
        entries = [{"machine": "hub-node", "path": str(self.d)}]
        state = {"code": None, "nth": 0, "seen": 0, "fired": False}

        def read_text(p, *a, **k):
            if Path(p) == ask_path and state["code"] is not None:
                state["seen"] += 1
                if state["seen"] == state["nth"]:
                    state["fired"] = True
                    if state["code"] == "parse":
                        return '{"torn": '
                    raise OSError(state["code"], os.strerror(state["code"]), str(p))
            return real_read(p, *a, **k)

        def record(aid):
            [rec] = [r for r in json.loads((hq / "data" / "answers.json").read_text())["answers"] if r["id"] == aid]
            return rec

        def append(rec):
            with open(portal, "a") as f:
                f.write(json.dumps(rec) + "\n")

        now, n, cases = NOW + desk.DELIVER_AFTER_MS, 0, 0
        for code in (errno.ENOENT, errno.EACCES, errno.EIO, "parse"):
            for kind in ("answer", "retract"):
                for nth in range(1, 10):
                    with self.subTest(code=code, kind=kind, nth=nth):
                        if kind == "retract":
                            n += 1
                            aid = f"{n:02x}" + "0" * 22
                            append(answer_rec(aid, f"hub-node:{self.d}:pick", now - desk.DELIVER_AFTER_MS,
                                              asked_at=self.stored()["asked_at"], question=self.ask["question"]))
                            desk.deliver_answers(hq, portal, entries, "hub-node", now)
                            self.assertEqual(self.stored()["state"], "closed")
                            now += 40 * 24 * 3600_000
                        n += 1
                        rid = f"{n:02x}" + "0" * 22
                        if kind == "answer":
                            aid = rid
                            append(answer_rec(aid, f"hub-node:{self.d}:pick", now - desk.DELIVER_AFTER_MS,
                                              asked_at=self.stored()["asked_at"], question=self.ask["question"]))
                        else:
                            append({"type": "retract", "id": rid, "answer": aid, "at": desk.iso(now), "at_ms": now,
                                    "by": "user2@example.invalid", "device": "192.0.2.1"})
                        sends, log, before = len(self.sends()), self.log.read_text(), ask_path.read_bytes()
                        state.update(code=code, nth=nth, seen=0, fired=False)
                        with patch.object(Path, "read_text", read_text):
                            desk.deliver_answers(hq, portal, entries, "hub-node", now)
                        state["code"] = None
                        fired = state["fired"]
                        if fired:
                            cases += 1
                            self.assertEqual(record(rid)["state"], "delivering", f"{kind}: {record(rid)}")
                            self.assertEqual(ask_path.read_bytes(), before, "the ask is as it was")
                            self.assertEqual((len(self.sends()), self.log.read_text()), (sends, log))
                            now += 40 * 24 * 3600_000
                            for _ in range(2):
                                desk.deliver_answers(hq, portal, entries, "hub-node", now)
                                self.assertEqual(record(rid)["state"], "delivered", f"{kind}: {record(rid)}")
                                self.assertEqual(len(self.sends()), sends + 1, "told once")
                                now += 40 * 24 * 3600_000
                        self.assertEqual(record(rid)["state"], "delivered")
                        self.assertEqual(self.stored()["state"], "closed" if kind == "answer" else "open")
                        if kind == "answer":
                            self.assertEqual(self.log.read_text().count(f"(portal answer {aid[:12]})"), 1)
                            now += 40 * 24 * 3600_000
                            n += 1
                            append({"type": "retract", "id": f"{n:02x}" + "0" * 22, "answer": aid,
                                    "at": desk.iso(now), "at_ms": now, "by": "user2@example.invalid", "device": "d"})
                            desk.deliver_answers(hq, portal, entries, "hub-node", now)
                            self.assertEqual(self.stored()["state"], "open")
                        now += 40 * 24 * 3600_000
                    if not fired:
                        break
        self.assertGreaterEqual(cases, 8, "the ask's read was failed four ways on both paths")
        with self.subTest(read="no ask file at all"):
            n += 1
            aid = f"{n:02x}" + "0" * 22
            append(answer_rec(aid, f"hub-node:{self.d}:gone", now - desk.DELIVER_AFTER_MS, asked_at="x"))
            desk.deliver_answers(hq, portal, entries, "hub-node", now)
            self.assertEqual(record(aid)["state"], "delivering", "never final from a read that found nothing")

    def test_answers_in_is_not_for_terminals(self):
        os.environ["HC_TERMINAL_ID"] = "t4"
        code, _, err = call("answers-in", "--desk", str(self.d), stdin=json.dumps(self.payload()))
        self.assertEqual(code, 2)
        self.assertIn("never from a terminal", err)
        del os.environ["HC_TERMINAL_ID"]
        code, _, err = call("answers-in", "--desk", str(self.d), stdin=json.dumps(self.payload(desk="/elsewhere")))
        self.assertIn("not " + str(self.d), err)
        code, out, _ = call("answers-in", "--desk", str(self.d), stdin=json.dumps(self.payload()))
        self.assertEqual((code, json.loads(out)["result"]), (0, "delivered"))


class CutShort(TmpCase):


    def cut(self, fn, *args):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            return fn(*args), err.getvalue()

    def test_a_text_that_fits_is_unchanged_and_warns_nothing(self):
        for text in ("", "pump two is fine", "x" * 400):
            self.assertEqual(self.cut(desk.cut_short, text, 400, "the test line"), (text, ""))

    def test_a_cut_text_ends_in_a_note_with_the_numbers_and_desk_warns_with_the_same(self):
        text = "The orchard gate sticks. " * 40
        out, err = self.cut(desk.cut_short, text, 400, "the note sent to t9")
        self.assertLessEqual(len(out), 400)
        m = re.fullmatch(r"(?s)(.*)\.\.\. \[cut short: (\d+) of (\d+) characters cut\]", out)
        self.assertTrue(m, out)
        kept, cut, total = m[1], int(m[2]), int(m[3])
        self.assertTrue(text.startswith(kept))
        self.assertEqual((total, cut), (1000, 1000 - len(kept)))
        self.assertGreater(len(kept), 300)
        self.assertEqual(err, f"desk: warning: the note sent to t9 was cut short: {cut} of 1000 characters cut\n")

    def test_one_character_over_the_limit_is_cut_and_counted(self):
        out, err = self.cut(desk.cut_short, "y" * 101, 100, "the line")
        self.assertLessEqual(len(out), 100)
        kept = out.partition("...")[0]
        self.assertTrue(out.endswith(f"... [cut short: {101 - len(kept)} of 101 characters cut]"))
        self.assertIn(f"{101 - len(kept)} of 101 characters cut", err)

    def test_a_limit_too_small_for_the_note_still_warns_with_the_numbers(self):
        out, err = self.cut(desk.cut_short, "z" * 60, 40, "the short field")
        self.assertEqual(out, "z" * 37 + "...")
        self.assertEqual(err, "desk: warning: the short field was cut short: 23 of 60 characters cut\n")

    def test_the_cut_text_never_exceeds_any_limit_from_zero_up(self):
        for limit in range(0, 130):
            out, err = self.cut(desk.cut_short, "q" * 200, limit, "the line")
            self.assertLessEqual(len(out), limit, limit)
            kept = len(out.partition(".")[0])
            self.assertEqual(err, f"desk: warning: the line was cut short: {200 - kept} of 200 characters cut\n")

    def test_flat_joins_the_lines_and_every_cut_is_noted_and_warned(self):
        text = "line one\nline two\n" + "w" * 500
        self.assertEqual(self.cut(desk.flat, "line one\n\n line two ", 100, "the reply"), ("line one / line two", ""))
        sent, err = self.cut(desk.flat, text, 100, "the reply")
        self.assertTrue(sent.startswith("line one / line two / www"))
        self.assertRegex(sent, r"\[cut short: \d+ of 522 characters cut\]$")
        self.assertIn("the reply was cut short", err)
        for limit in range(0, 30):
            out, err = self.cut(desk.flat, text, limit, "the reply")
            self.assertLessEqual(len(out), limit, limit)
            self.assertEqual(err.count("desk: warning: the reply was cut short: "), 1, limit)
        with self.assertRaises(TypeError):
            desk.flat(text, 100)

    def test_the_answer_line_sent_to_the_asking_session_says_how_much_of_a_long_answer_was_cut(self):
        ask = {"key": "tank-size", "question": "Which tank?"}
        long = "Take the big one, and here is why. " * 60
        line, err = self.cut(desk.answer_line, ask, {"answer": long})
        self.assertRegex(line, r"Answer: Take the big one.*\.\.\. \[cut short: \d+ of 2099 characters cut\] "
                               r"\(Recorded in ASKS/tank-size\.json")
        self.assertRegex(err, r"^desk: warning: the answer sent for ask tank-size was cut short: \d+ of 2099 "
                              r"characters cut\n$")
        line, err = self.cut(desk.answer_line, ask, {"answer": "B: Big"})
        self.assertIn("Answer: B: Big (Recorded", line)
        self.assertEqual(err, "")

    def test_the_answer_log_file_says_how_much_was_cut(self):
        log = self.tmp / "answers.md"
        log.write_text("# Tank answers\n")
        ask = {"key": "tank-size", "question": "Which tank?"}
        answer = {"id": "a1", "answer": "v" * 2500, "answered_at": "2026-12-04T10:00:00Z"}
        _, err = self.cut(desk.append_answer_log, log, ask, answer, NOW)
        self.assertRegex(log.read_text(), r"\*\*Answer: v+\.\.\. \[cut short: \d+ of 2500 characters cut\]\*\*")
        self.assertRegex(err, r"the answer logged for ask tank-size was cut short: \d+ of 2500 characters cut")

    def test_the_retraction_line_and_the_mac_line_say_how_much_was_cut(self):
        ask = {"key": "tank-size", "question": "Which tank?"}
        line, err = self.cut(desk.retract_line, ask, {"retracted": "r" * 900, "mac": ["m" * 450]}, ["t9"])
        self.assertRegex(line, r"r+\.\.\. \[cut short: \d+ of 900 characters cut\] Stop acting")
        self.assertRegex(line, r"HQ: m+\.\.\. \[cut short: \d+ of 450 characters cut\]\.$")
        self.assertIn("the retracted answer sent for ask tank-size was cut short", err)
        self.assertIn("HQ's Mac note sent for ask tank-size was cut short", err)
        line, err = self.cut(desk.mac_line, "m-0123456789ab", "Copy the logs", "done", "d" * 700)
        self.assertRegex(line, r"d+\.\.\. \[cut short: \d+ of 700 characters cut\] ")
        self.assertRegex(err, r"the text sent for Mac request m-0123456789ab was cut short: \d+ of 700 ")

    def test_the_one_event_line_sent_to_hq_says_how_much_was_cut(self):
        line, err = self.cut(desk.notify_line, [{"text": "e" * 1000}])
        self.assertLessEqual(len(line), desk.NOTIFY_LIMIT)
        self.assertRegex(line, r"e+\.\.\. \[cut short: \d+ of 1000 characters cut\]\. Details: MASTER\.md")
        self.assertRegex(err, r"the event line sent to HQ was cut short: \d+ of 1000 characters cut")
        for limit in (0, 1, 40, 62, 63, 64, 100, 130):
            for events in ([{"text": "e" * 1000}], [{"text": "e" * 1000}, {"text": "f" * 1000}]):
                small, err = self.cut(desk.notify_line, events, limit)
                self.assertLessEqual(len(small), limit, limit)
                self.assertEqual(err.count("\n"), 1, limit)
        whole = desk.notify_line([{"text": ""}])
        total = len(whole)
        for limit, cut in ((0, total), (2, total), (40, total - 37)):
            small, err = self.cut(desk.notify_line, [{"text": ""}], limit)
            self.assertLessEqual(len(small), limit)
            self.assertEqual(err, f"desk: warning: the line sent to HQ was cut short: {cut} of {total} "
                                  f"characters cut\n", limit)
        small, err = self.cut(desk.notify_line, [{"text": ""}], total - 1)
        cut = int(re.search(r"\[cut short: (\d+) of \d+ characters cut\]$", small)[1])
        self.assertEqual((len(small), cut), (total - 1, total - len(small.partition("... [cut short")[0])))
        self.assertIn(f"the line sent to HQ was cut short: {cut} of {total} characters cut", err)
        self.assertEqual(self.cut(desk.notify_line, [{"text": ""}], len(whole)), (whole, ""))
        many, err = self.cut(desk.notify_line, [{"text": f"short event {i}"} for i in range(60)])
        self.assertRegex(many, r"\(\+\d+ more\)")
        self.assertEqual(err, "")


class Delivery(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self._remote = desk.REMOTE_DESK
        desk.REMOTE_DESK = str(HERE.parent / "desk.py")
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.d = self.tmp / "remote" / "water"
        call("init", str(self.d), "--space", "DEMO", "--title", "water")
        (self.d / "STATUS.md").write_text(desk.status_with_line((self.d / "STATUS.md").read_text(),
                                                                "Waiting on owner", "- Decide the tank size"))
        self.ls = {"machines": [{"name": "model-node", "state": "connected"}], "terminals": [
            {"address": "t2", "cwd": str(self.hq), "status": "done", "agent": "claude-code", "state": "live",
             "name": "hq"},
            {"address": "model-node/t9", "cwd": str(self.d), "status": "idle", "agent": "bash", "state": "live",
             "name": "probe"}]}
        (self.world / "ls.json").write_text(json.dumps(self.ls))
        (self.world / "labels.json").write_text(json.dumps({"t2": {"desk": str(self.hq)}}))
        (self.world / "get" / "t9.json").write_text(json.dumps({"name": "probe", "state": "live"}))
        self.registry = self.hq / "desks.json"
        self.entries = [{"machine": "hub-node", "path": str(self.hq)}, {"machine": "model-node", "path": str(self.d)}]
        self.registry.write_text(json.dumps({"desks": self.entries}))
        self.answers = self.tmp / "portal-state" / "answers.jsonl"
        self.answers.parent.mkdir()
        self.ask = desk.new_ask("test-tank", "TEST: which tank?", ["A: Small", "B: Big"], NOW - 10 * MIN, self.d,
                                {"label": "DEMO / probe (model-node/t9)", "machine": "model-node", "terminal": "t9"},
                                meta=desk.ask_meta(["A: Small", "B: Big"], "B", 1))
        desk.write_json(self.d / "ASKS" / "test-tank.json", self.ask)
        (self.d / "STATUS.md").write_text(desk.status_with_ask((self.d / "STATUS.md").read_text(), self.ask))
        self.ask_id = f"model-node:{self.d}:test-tank"

    def tearDown(self):
        desk.REMOTE_DESK = self._remote
        super().tearDown()

    def portal_log(self, *recs):
        with open(self.answers, "a") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")

    def watch(self, now):
        desk.master = getattr(self, "_master", desk.master)
        return desk.watch(self.registry, self.hq, "hub-node", now=now, answers=self.answers)

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def delivery(self):
        return {r["id"]: r for r in json.loads((self.hq / "data" / "answers.json").read_text())["answers"]}

    def test_view_exports_choices_and_the_backlog(self):
        self.watch(NOW)
        asks = json.loads((self.hq / "data" / "asks.json").read_text())["asks"]
        self.assertEqual([(a["id"], a["options"], a["recommend"], a["priority"], a["order"]) for a in asks],
                         [(self.ask_id, ["A: Small", "B: Big"], "B", 1, None)])
        self.assertNotIn("pushed_at", asks[0]["desk"])
        backlog = json.loads((self.hq / "data" / "backlog.json").read_text())["backlog"]
        self.assertEqual([(b["desk"]["label"], b["text"]) for b in backlog], [("DEMO / water", "Decide the tank size")])
        master = (self.hq / "MASTER.md").read_text()
        self.assertIn("Options: A: Small / B: Big. Recommended: B. Priority 1 (Security and exposure / urgent).",
                      master)

    def test_due_answer_is_delivered_once_and_leaves_the_list(self):
        self.watch(NOW)
        self.portal_log(answer_rec("a" * 24, self.ask_id, NOW, "B: Big", "B", self.ask["asked_at"],
                                   "TEST: which tank?"))
        self.watch(NOW + 5_000)
        self.assertEqual(self.delivery(), {})
        self.assertEqual(json.loads((self.d / "ASKS" / "test-tank.json").read_text())["state"], "open")
        self.watch(NOW + desk.DELIVER_AFTER_MS)
        rec = self.delivery()["a" * 24]
        self.assertEqual((rec["state"], rec["attempts"]), ("delivered", 0))
        ask = json.loads((self.d / "ASKS" / "test-tank.json").read_text())
        self.assertEqual((ask["state"], ask["answered_by"], ask["answer"]), ("closed", "owner via portal", "B: Big"))
        self.assertTrue((self.d / "ANSWERS" / f"{'a' * 24}.json").is_file())
        to_t9 = [s for s in self.sends() if s["target"] == "t9"]
        self.assertEqual(len(to_t9), 1)
        self.assertTrue(to_t9[0]["text"].startswith(desk.ANSWER_MARK + " Ask `test-tank`"))
        self.assertEqual(json.loads((self.hq / "data" / "asks.json").read_text())["asks"], [])
        self.watch(NOW + desk.DELIVER_AFTER_MS + 5 * MIN)
        self.assertEqual(len([s for s in self.sends() if s["target"] == "t9"]), 1)
        self.assertEqual(self.delivery()["a" * 24]["state"], "delivered")

    def test_undone_answer_is_never_delivered(self):
        self.portal_log(answer_rec("a" * 24, self.ask_id, NOW), {"type": "undo", "id": "a" * 24})
        self.watch(NOW + 10 * MIN)
        self.assertEqual(self.delivery(), {})
        self.assertEqual(json.loads((self.d / "ASKS" / "test-tank.json").read_text())["state"], "open")

    def test_failures_back_off_are_visible_and_announced_once(self):
        (self.world / "unreachable").write_text("model-node\n")
        self.watch(NOW)
        self.portal_log(answer_rec("a" * 24, self.ask_id, NOW, asked_at=self.ask["asked_at"]))
        t = NOW + desk.DELIVER_AFTER_MS
        self.watch(t)
        rec = self.delivery()["a" * 24]
        self.assertEqual((rec["state"], rec["attempts"]), ("delivering", 1))
        self.assertIn("model-node: machine unreachable", rec["last_error"])
        self.assertEqual(rec["next_try_at"], desk.iso(t + 120_000))
        self.watch(t + MIN)
        self.assertEqual(self.delivery()["a" * 24]["attempts"], 1)
        events, _ = self.watch(t + 2 * MIN)
        self.assertEqual(self.delivery()["a" * 24]["attempts"], 2)
        events, outcome = self.watch(t + 6 * MIN)
        self.assertEqual(self.delivery()["a" * 24]["attempts"], 3)
        self.assertEqual([e["kind"] for e in events], ["answer_failing"])
        self.assertEqual(outcome, "sent to t2")
        (self.world / "unreachable").unlink()
        self.watch(t + 15 * MIN)
        self.assertEqual(self.delivery()["a" * 24]["state"], "delivered")

    def test_quiet_desks_are_logged_not_sent(self):
        self.entries[1]["quiet"] = True
        self.registry.write_text(json.dumps({"desks": self.entries}))
        (self.d / "ASKS" / "test-tank.json").unlink()
        (self.d / "STATUS.md").write_text(desk.status_without_ask((self.d / "STATUS.md").read_text(), "test-tank"))
        self.watch(NOW)
        desk.write_json(self.d / "ASKS" / "test-tank.json", self.ask)
        (self.d / "STATUS.md").write_text(desk.status_with_ask((self.d / "STATUS.md").read_text(), self.ask))
        events, outcome = self.watch(NOW + MIN)
        self.assertEqual([(e["kind"], e.get("quiet")) for e in events], [("ask_new", True)])
        self.assertEqual(outcome, "not sent: only events of quiet desks")
        self.assertEqual(self.sends(), [])

    def test_no_route_is_not_applied(self):
        self.portal_log(answer_rec("a" * 24, "elsewhere:/d:k", NOW))
        self.watch(NOW + 10 * MIN)
        self.assertEqual(self.delivery()["a" * 24]["state"], "not_applied")
        self.assertIn("no route", self.delivery()["a" * 24]["detail"])


class DeliverOnWrite(Delivery):


    def setUp(self):
        super().setUp()
        self._master = desk.master

        def no_pull(*a, **k):
            raise AssertionError("desk deliver pulled the machines")
        self.no_pull = no_pull

    def tearDown(self):
        desk.master = self._master
        super().tearDown()

    def run_deliver(self, start, on_sleep=None):
        self.clock, self.slept = start, []
        desk.master = self.no_pull

        def sleep(seconds):
            self.slept.append(seconds)
            if on_sleep:
                on_sleep(self.clock)
            self.clock += int(seconds * 1000)
        return desk.deliver(self.registry, self.hq, "hub-node", self.answers, clock=lambda: self.clock, sleep=sleep)

    def answer(self, aid, at):
        self.portal_log(answer_rec(aid, self.ask_id, at, "B: Big", "B", self.ask["asked_at"], "TEST: which tank?"))

    def test_answer_is_delivered_right_after_the_window_not_before(self):
        self.watch(NOW)
        self.answer("a" * 24, NOW)
        due = NOW + (desk.UNDO_SECONDS + desk.DELIVER_MARGIN_S) * 1000
        notes = desk.portal_notes_path(self.answers)
        self.assertEqual(desk.deliver_pass(self.registry, self.hq, "hub-node", self.answers, notes, due - 1), [])
        self.assertEqual(self.delivery(), {})
        self.assertEqual(json.loads((self.d / "ASKS" / "test-tank.json").read_text())["state"], "open")
        passes, lines = self.run_deliver(NOW + 1000)
        self.assertEqual((passes, self.slept), (2, [(due - NOW - 1000) / 1000]))
        rec = self.delivery()["a" * 24]
        self.assertEqual((rec["state"], rec["finished_at"]), ("delivered", desk.iso(due)))
        self.assertEqual(lines, ["aaaaaaaa delivered"])
        self.assertEqual(json.loads((self.d / "ASKS" / "test-tank.json").read_text())["state"], "closed")
        self.assertEqual(len([s for s in self.sends() if s["target"] == "t9"]), 1)

    def test_undo_inside_the_window_delivers_nothing(self):
        self.watch(NOW)
        self.answer("a" * 24, NOW)
        passes, lines = self.run_deliver(NOW + 1000, on_sleep=lambda now: self.portal_log(
            {"type": "undo", "id": "a" * 24, "at": desk.iso(NOW + 5_000)}))
        self.assertEqual((passes, lines), (2, []))
        self.assertEqual(self.delivery(), {})
        self.assertEqual(json.loads((self.d / "ASKS" / "test-tank.json").read_text())["state"], "open")
        self.assertEqual([s for s in self.sends() if s["target"] == "t9"], [])

    def test_note_is_announced_at_once_and_not_again_by_watch(self):
        self.watch(NOW)
        name = "2026-12-04-owner-buy-milk-abcdef.md"
        (self.hq / "INBOX").mkdir(exist_ok=True)
        (self.hq / "INBOX" / name).write_text("---\ntitle: Buy milk\nfrom: owner\nvia: portal\n---\nBuy milk\n")
        desk.portal_notes_path(self.answers).write_text(json.dumps({"nonce": "n" * 24, "file": name}) + "\n")
        passes, lines = self.run_deliver(NOW + 1000)
        self.assertEqual((passes, self.slept), (1, []))
        self.assertEqual(lines, ["1 event(s) sent to t2"])
        to_hq = [s for s in self.sends() if s["target"] == "t2"]
        self.assertEqual(len(to_hq), 1)
        self.assertIn('new inbox item "Buy milk" from owner', to_hq[0]["text"])
        events = (self.hq / "data" / "events.jsonl").read_text()
        self.assertIn(f"inbox_new:{name}", events)
        events, _ = self.watch(NOW + 2 * MIN)
        self.assertNotIn("inbox_new", [e["kind"] for e in events])
        self.assertEqual(len([s for s in self.sends() if s["target"] == "t2"]), 1)
        self.assertEqual(self.run_deliver(NOW + 3 * MIN)[1], [])

    def test_burst_of_two_answers_is_one_run_and_one_wake(self):
        self.watch(NOW)
        ask2 = dict(self.ask, key="test-pump", question="TEST: which pump?")
        desk.write_json(self.d / "ASKS" / "test-pump.json", ask2)
        self.answer("a" * 24, NOW)
        self.portal_log(answer_rec("b" * 24, f"model-node:{self.d}:test-pump", NOW + 2000, "A: Small", "A",
                                   ask2["asked_at"], "TEST: which pump?"))
        passes, lines = self.run_deliver(NOW + 2500)
        self.assertEqual((passes, len(self.slept)), (2, 1))
        self.assertEqual(sorted(lines), ["aaaaaaaa delivered", "bbbbbbbb delivered"])
        self.assertEqual({r["state"] for r in self.delivery().values()}, {"delivered"})

    def test_a_note_written_during_a_pass_gets_another_pass(self):
        self.watch(NOW)
        real, name = desk.deliver_pass, "2026-12-04-owner-late-abcdef.md"

        def pass_then_write(*a):
            out = real(*a)
            notes = desk.portal_notes_path(self.answers)
            if not notes.exists():
                (self.hq / "INBOX").mkdir(exist_ok=True)
                (self.hq / "INBOX" / name).write_text("---\ntitle: Late\nfrom: owner\n---\nLate\n")
                notes.write_text(json.dumps({"nonce": "n" * 24, "file": name}) + "\n")
            return out
        desk.deliver_pass = pass_then_write
        try:
            passes, lines = self.run_deliver(NOW + 1000)
        finally:
            desk.deliver_pass = real
        self.assertEqual((passes, lines, self.slept), (2, ["1 event(s) sent to t2"], []))

    def test_the_window_setting_is_shared(self):
        self.assertEqual(desk.undo_seconds(self.hq), 10)
        for bad in ('{"undo_seconds": 2}', '{"undo_seconds": "15"}', '{"undo_seconds": true}', "[]", "{"):
            (self.hq / "settings.json").write_text(bad)
            self.assertEqual(desk.undo_seconds(self.hq), 10, bad)
        (self.hq / "settings.json").write_text('{"undo_seconds": 15}')
        self.assertEqual(desk.undo_seconds(self.hq), 15)
        self.watch(NOW)
        self.answer("a" * 24, NOW)
        self.run_deliver(NOW + 1000)
        self.assertEqual(self.delivery()["a" * 24]["finished_at"], desk.iso(NOW + 20_000))
        self.assertEqual(self.slept, [19.0])


class MacSync(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")
        self.hq = self.tmp / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        (self.hq / "desks.json").write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)}]}))
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.answers = self.tmp / "answers.jsonl"
        self.tooling = self.tmp / "mac" / "tooling"
        call("init", str(self.tooling), "--space", "Tooling", "--title", "tooling")
        self.mac_registry = self.tmp / "mac" / "desks.json"
        self.mac_registry.write_text(json.dumps({"desks": [
            {"machine": "mac", "local": True, "path": str(self.tooling)}]}))
        self.log = self.tmp / "OWNER-DECISIONS.md"
        self.log.write_text("# Decisions\n")
        os.environ["DESK_MACHINE"] = "mac"
        self.cd(self.tooling)
        code, _, err = call("ask", "--kind", "decision", "--key", "od-24", "--for", "Herdr / Worflow Optimizing (mac/t5p)",
                            "--option", "A: You confirm it was you", "--option", "B: You deny it was you", "--priority", "1",
                            "--reason", "security: a login on port 22 from Los Angeles",
                            "--order", "1", "--answer-log", str(self.log),
                            stdin="24. Port 22: someone logged in\nfrom Los Angeles")
        self.assertEqual(code, 0, err)
        (self.world / "get" / "t5p.json").write_text(json.dumps({"name": "Worflow Optimizing", "state": "live"}))
        self.ask_id = f"mac:{self.tooling}:od-24"

    def exchange(self, payload):

        old = os.environ["DESK_MACHINE"]
        os.environ["DESK_MACHINE"] = "hub-node"
        try:
            return json.loads(json.dumps(desk.hq_exchange(str(self.hq), "mac", json.loads(json.dumps(payload)),
                                                          self.answers, self.now)))
        finally:
            os.environ["DESK_MACHINE"] = old

    def sync(self, now):
        self.now = now
        return desk.sync_hq(self.mac_registry, self.exchange, now)

    def hq_pass(self, now):
        os.environ["DESK_MACHINE"] = "hub-node"
        try:
            return desk.watch(self.hq / "desks.json", self.hq, "hub-node", now=now, answers=self.answers)
        finally:
            os.environ["DESK_MACHINE"] = "mac"

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_a_pushed_ask_keeps_its_topic(self):
        self.assertEqual(call("ask", "--kind", "decision", "--key", "od-25", "--topic", "port-22",
                              stdin="25. Port 22 again\nfrom Denver")[0], 0)
        self.sync(NOW)
        [d] = json.loads((self.hq / "PUSHED" / "mac.json").read_text())["desks"]
        self.assertEqual({a["key"]: a.get("topic") for a in d["asks"]}, {"od-24": None, "od-25": "port-22"})
        self.hq_pass(NOW)
        asks = json.loads((self.hq / "data" / "asks.json").read_text())["asks"]
        self.assertEqual({a["key"]: a.get("topic_id") for a in asks}, {"od-24": None, "od-25": "port-22"})

    def test_mac_outboxes_reach_hq_and_retry_after_lost_ack(self):
        life = self.tmp / "mac" / "life"
        call("init", str(life), "--space", "Life", "--title", "life")
        registry = json.loads(self.mac_registry.read_text())
        registry["desks"].append({"machine": "mac", "path": str(life)})
        self.mac_registry.write_text(json.dumps(registry))
        tooling_note, _ = desk.write_handup(self.tooling, "Gate queue", "systemic",
                                            "Evidence", "mac", "2026-12-06")
        life_note, _ = desk.write_handup(life, "Remote reminder", "rule",
                                         "Evidence", "mac", "2026-12-05", said="Keep reminders")
        with life_note.open("ab") as stream:
            stream.write(b"x" * (desk.OUTBOX_BYTES - life_note.stat().st_size))
        desk.write_handup(life, "Browser request", "mac", "Evidence", "mac", "2026-12-05", mac={})
        inbox = self.hq / "INBOX"
        life_target = inbox / "2026-12-05-mac-life-remote-reminder.md"
        tooling_target = inbox / "2026-12-06-mac-tooling-gate-queue.md"
        exchange = desk.exchange_over_hc("hub-node", str(self.hq), "mac")

        (life_note.parent / "bad-name.md").write_text(life_note.read_text())
        big, _ = desk.write_handup(life, "Too large", "fyi", "é" * desk.OUTBOX_BYTES,
                                    "mac", "2026-12-05")
        code, out, err = call("sync-hq", "--registry", str(self.mac_registry), "--hq-out", str(self.hq),
                              "--dry-run-handups")
        self.assertEqual(code, 0, err)
        self.assertIn(f"mac:{life_note} -> INBOX/{life_target.name}", out)
        self.assertIn(f"mac:{tooling_note} -> INBOX/{tooling_target.name}", out)
        self.assertNotIn(big.name, out)
        self.assertIn("2 pending hand-up(s); no writes", out)
        self.assertFalse((self.hq / "PUSHED").exists())
        self.assertFalse((desk.STATE_DIR / desk.SYNC_STATE).exists())

        def lost_ack(payload):
            exchange(payload)
            raise desk.DeskError("lost acknowledgement")

        with self.assertRaisesRegex(desk.DeskError, "lost acknowledgement"):
            desk.sync_hq(self.mac_registry, lost_ack, NOW)
        self.assertEqual(life_target.read_text(), life_note.read_text())
        self.assertEqual(tooling_target.read_text(), tooling_note.read_text())
        self.assertFalse((desk.STATE_DIR / desk.SYNC_STATE).exists())

        triaged = inbox / "triaged"
        routed_to = "Tooling / lead (hub-node/t1)"
        desk.note_routed(life_target, routed_to)
        self.assertGreater((triaged / life_target.name).stat().st_size, desk.OUTBOX_BYTES)
        before = tooling_target.stat().st_ino, tooling_target.stat().st_mtime_ns
        desk.sync_hq(self.mac_registry, exchange, NOW)
        self.assertEqual(sorted(p.name for p in inbox.glob("*.md")), [tooling_target.name])
        self.assertEqual((tooling_target.stat().st_ino, tooling_target.stat().st_mtime_ns), before)
        self.assertIn(f"routed_to: {routed_to}", (triaged / life_target.name).read_text())
        pulled = json.loads((desk.STATE_DIR / desk.SYNC_STATE).read_text())["pulled"]
        self.assertEqual(pulled, {f"mac:{life_note}": life_target.name,
                                  f"mac:{tooling_note}": tooling_target.name})
        desk.sync_hq(self.mac_registry, exchange, NOW)
        self.assertEqual(sorted(p.name for p in inbox.glob("*.md")), [tooling_target.name])

    def test_one_sync_pass_drains_multiple_handup_batches(self):
        for title in ("Queue limits", "Timer drift"):
            desk.write_handup(self.tooling, title, "fyi", "Evidence", "mac", "2026-12-06")
        exchange = desk.exchange_over_hc("hub-node", str(self.hq), "mac")
        with patch.object(desk, "OUTBOX_PUSH_COUNT", 1):
            desk.sync_hq(self.mac_registry, exchange, NOW)
        self.assertEqual(sorted(p.name for p in (self.hq / "INBOX").glob("*.md")), [
            "2026-12-06-mac-tooling-queue-limits.md", "2026-12-06-mac-tooling-timer-drift.md"])

    def test_hq_rejects_malformed_handups_without_blocking_valid_note(self):
        note, _ = desk.write_handup(self.tooling, "Queue limits", "fyi", "Evidence", "mac", "2026-12-06")
        good = {"name": note.name, "text": note.read_text()}
        rand = random.Random(628)
        text = good["text"]
        bad_names = ["../" + note.name, note.name.replace(".md", "/bad.md"), "bad.md"]
        bad_values = [None, False, {}, [], 37, "\ud800"]
        bad = [dict(good, name=name) for name in bad_names]
        bad += [dict(good, text=text.replace("kind: fyi", "kind: mac")),
                dict(good, text=text.replace("machine: mac", "machine: hub-node")),
                dict(good, text=text + "é" * desk.OUTBOX_BYTES)]
        for _ in range(30):
            key = rand.choice(["name", "text"])
            bad.append(good | {key: rand.choice(bad_values)})
        exchange = desk.exchange_over_hc("hub-node", str(self.hq), "mac")
        reply = exchange({"handups": bad + [good]})
        target = "2026-12-06-mac-tooling-queue-limits.md"
        self.assertEqual(reply["handups"], {f"mac:{note}": target})
        self.assertEqual([p.name for p in (self.hq / "INBOX").glob("*.md")], [target])

    def test_push_answer_fetch_apply_report(self):
        self.sync(NOW)
        pushed = json.loads((self.hq / "PUSHED" / "mac.json").read_text())
        self.assertEqual(pushed["machine"], "mac")
        [d] = pushed["desks"]
        self.assertEqual((d["path"], d["label"]), (str(self.tooling), "Tooling / tooling"))
        self.assertEqual(set(d["asks"][0]), {"key", "question", "options", "recommend", "approves", "priority", "order",
                                             "asked_at", "asked_at_ms", "state", "asked_by", "urgent", "kind"})
        self.hq_pass(NOW)
        asks = json.loads((self.hq / "data" / "asks.json").read_text())["asks"]
        self.assertEqual([(a["id"], a["priority"], a["order"], a["desk"]["pushed_at"]) for a in asks],
                         [(self.ask_id, 1, 1, desk.iso(NOW))])
        self.assertEqual(asks[0]["asked_at_ms"], d["asks"][0]["asked_at_ms"])
        self.assertIn("Tooling / tooling asks (`od-24`)", (self.hq / "MASTER.md").read_text())
        ask = json.loads((self.tooling / "ASKS" / "od-24.json").read_text())
        with open(self.answers, "a") as f:
            f.write(json.dumps(answer_rec("c" * 24, self.ask_id, NOW, "A: You confirm it was you", "A", ask["asked_at"])) + "\n")
        self.sync(NOW + 5_000)
        self.assertEqual(json.loads((self.tooling / "ASKS" / "od-24.json").read_text())["state"], "open")
        self.hq_pass(NOW + desk.DELIVER_AFTER_MS)
        state = json.loads((self.hq / "data" / "answers.json").read_text())["answers"][0]["state"]
        self.assertEqual(state, "waiting_for_mac")
        lines = self.sync(NOW + desk.DELIVER_AFTER_MS + MIN)
        self.assertIn("1 answer(s) applied", lines[0])
        ask = json.loads((self.tooling / "ASKS" / "od-24.json").read_text())
        self.assertEqual((ask["state"], ask["answered_by"]), ("closed", "owner via portal"))
        self.assertEqual([s["target"] for s in self.sends()], ["t5p"])
        self.assertIn("**Answer: A: You confirm it was you**", self.log.read_text())
        pushed = json.loads((self.hq / "PUSHED" / "mac.json").read_text())
        self.assertEqual(pushed["desks"][0]["asks"], [])
        self.assertEqual([r["result"] for r in pushed["results"]], ["delivered"])
        self.hq_pass(NOW + desk.DELIVER_AFTER_MS + 2 * MIN)
        rec = json.loads((self.hq / "data" / "answers.json").read_text())["answers"][0]
        self.assertEqual(rec["state"], "delivered")
        self.assertEqual(json.loads((self.hq / "data" / "asks.json").read_text())["asks"], [])
        self.sync(NOW + desk.DELIVER_AFTER_MS + 3 * MIN)
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.log.read_text().count("You confirm it was you"), 1)

    def test_an_answer_the_mac_cannot_apply_stays_served_and_is_reported_stuck_once(self):

        import errno
        self.sync(NOW)
        self.hq_pass(NOW)
        ask_path, real_read = self.tooling / "ASKS" / "od-24.json", Path.read_text
        ask = json.loads(ask_path.read_text())
        with open(self.answers, "a") as f:
            f.write(json.dumps(answer_rec("c" * 24, self.ask_id, NOW, "A: You confirm it was you", "A", ask["asked_at"])) + "\n")

        def read_text(p, *a, **k):
            if Path(p) == ask_path:
                raise OSError(errno.EIO, os.strerror(errno.EIO), str(p))
            return real_read(p, *a, **k)

        def failing_events():
            return [e for e in map(json.loads, (self.hq / "data" / "events.jsonl").read_text().splitlines())
                    if e["kind"] == "answer_failing"]

        now = NOW + desk.DELIVER_AFTER_MS
        self.hq_pass(now)
        for n in range(1, desk.FAILING_AFTER + 2):
            now += 5 * MIN
            with patch.object(Path, "read_text", read_text):
                lines = self.sync(now)
            self.assertIn("not applied yet", lines[0])
            self.assertEqual(json.loads(ask_path.read_text())["state"], "open")
            self.hq_pass(now + MIN)
            rec = json.loads((self.hq / "data" / "answers.json").read_text())["answers"][0]
            self.assertEqual((rec["state"], rec["attempts"]), ("waiting_for_mac", n), rec)
            self.assertEqual(len(failing_events()), 1 if n >= desk.FAILING_AFTER else 0)
        now += 5 * MIN
        self.assertIn("1 answer(s) applied", self.sync(now)[0])
        self.hq_pass(now + MIN)
        rec = json.loads((self.hq / "data" / "answers.json").read_text())["answers"][0]
        self.assertEqual(rec["state"], "delivered")
        self.assertEqual(json.loads(ask_path.read_text())["state"], "closed")
        self.assertEqual(self.log.read_text().count("You confirm it was you"), 1)
        self.assertEqual(len(failing_events()), 1)

    def test_exchange_checks(self):
        self.now = NOW
        os.environ["DESK_MACHINE"] = "hub-node"
        with self.assertRaises(desk.DeskError):
            desk.hq_exchange(str(self.hq), "hub-node", {}, self.answers, NOW)
        with self.assertRaises(desk.DeskError):
            desk.hq_exchange(str(self.hq), "../x", {}, self.answers, NOW)
        payload = {"desks": [{"path": "/d", "label": "L\nx", "asks": [
            {"key": "k", "question": "q", "state": "open", "secret": "file contents", "priority": 9,
             "asked_by": {"label": "a", "token": "x"}},
            {"key": "closed", "question": "q", "state": "closed"}, {"key": "Bad Key", "question": "q",
                                                                    "state": "open"}]},
                             {"path": "relative", "asks": []}],
                   "results": [{"id": "d" * 24, "result": "delivered"}, {"id": "zz", "result": "delivered"},
                               {"id": "e" * 24, "result": "anything"}]}
        desk.hq_exchange(str(self.hq), "mac", payload, self.answers, NOW)
        pushed = json.loads((self.hq / "PUSHED" / "mac.json").read_text())
        self.assertEqual(len(pushed["desks"]), 1)
        self.assertEqual(pushed["desks"][0]["label"], "L x")
        [a] = pushed["desks"][0]["asks"]
        self.assertNotIn("secret", a)
        self.assertEqual((a["priority"], a["asked_by"]), (2, {"label": "a"}))
        self.assertEqual([r["id"] for r in pushed["results"]], ["d" * 24])

    def test_sync_timer_plist(self):
        calls = self.tmp / "launchctl.log"
        fake = self.tmp / "launchctl"
        fake.write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\n")
        fake.chmod(0o755)
        agents = self.tmp / "LaunchAgents"
        report = desk.install_sync_timer(self.mac_registry, True, str(fake), agents)
        plist = (agents / f"{desk.SYNC_LABEL}.plist").read_text()
        self.assertIn(f"<string>sync-hq</string>\n    <string>--registry</string>\n    "
                      f"<string>{self.mac_registry}</string>", plist)
        self.assertIn("<key>StartInterval</key>\n  <integer>120</integer>", plist)
        self.assertIn("<key>RunAtLoad</key>\n  <true/>", plist)
        if sys.platform == "darwin":
            import subprocess
            lint = subprocess.run(["plutil", "-lint", str(agents / f"{desk.SYNC_LABEL}.plist")],
                                  capture_output=True, text=True)
            self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)
        self.assertIn("bootstrap gui/", calls.read_text())
        self.assertIn("every 120 s", report[-1])
        desk.install_sync_timer(None, False, str(fake), agents)
        self.assertFalse((agents / f"{desk.SYNC_LABEL}.plist").exists())
        self.assertIn(f"bootout gui/{os.getuid()}/{desk.SYNC_LABEL}", calls.read_text())


if __name__ == "__main__":
    unittest.main()
