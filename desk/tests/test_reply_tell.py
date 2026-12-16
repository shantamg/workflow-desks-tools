# Review source
'test reply tell'
import contextlib
import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_desk import NOW, desk
from test_reply_link import ReplyLink

A, B, H, L = "t101", "t102", "t103", "t104"
W1, W2 = "Bearing replaced.", "Bearing and seal replaced."
REFUSAL = "draft in progress"




V1, V2 = [("A", 1, ["v"])], [("A", 2, ["v"])]
REPEATS = {
    "first filing": ([(A, W1), "accepted"], V1, V1),
    "same words again, same terminal, before HQ pulls": ([(A, W1), (A, W1), "accepted"], V2, V2),
    "same words again, another terminal, before HQ pulls":
        ([(A, W1), (B, W1), "accepted"], V2 + [("B", 2, ["v"])], V2 + [("B", 2, ["v"])]),
    "other words, same terminal, before the verdict":
        ([(A, W1), (A, W2), "accepted"], V2, [("A", 2, ["v", "v"])]),
    "other words, another terminal, before the verdict":
        ([(A, W1), (B, W2), "accepted"], [("A", 1, ["x"]), ("B", 2, ["v"])], V2 + [("B", 2, ["v"])]),
    "same words again, same terminal, after the verdict": ([(A, W1), "accepted", (A, W1), "accepted"], V1, V1),
    "same words again, another terminal, after the verdict": ([(A, W1), "accepted", (B, W1), "accepted"], V1, V1),
    "other words, same terminal, after the verdict":
        ([(A, W1), "accepted", (A, W2), "accepted"], V1 + [("A", 3, ["v"])], V1 + [("A", 3, ["v"])]),
    "other words, another terminal, after the verdict":
        ([(A, W1), "accepted", (B, W2), "accepted"], V1 + [("A", 2, ["x"]), ("B", 3, ["v"])], V1 + [("B", 3, ["v"])]),
    "HQ's verdict changes": ([(A, W1), "refused", "accepted"], [("A", 1, ["r"]), ("A", 2, ["v"])],
                             [("A", 1, ["r"]), ("A", 2, ["v"])]),
    "HQ's verdict changes, two filers":
        ([(A, W1), (B, W1), "refused", "accepted"],
         [("A", 2, ["r"]), ("B", 2, ["r"]), ("A", 3, ["v"]), ("B", 3, ["v"])],
         [("A", 2, ["r"]), ("B", 2, ["r"]), ("A", 3, ["v"]), ("B", 3, ["v"])]),
}
KINDS = ("reply", "receipt")

FILER = {"live": A, "closed, with an heir": H, "closed, no heir, the desk has a lead": L,
         "closed, no heir, no lead": None}
CLOSED = [f for f in FILER if f != "live"]
SENDS = ("delivered", "a failed send, then a good one")


def state_at(close_at, closed, i):

    return "live" if i < close_at else closed


def can_happen(steps, close_at, closed):

    return all(state_at(close_at, closed, i) == "live" for i, s in enumerate(steps) if isinstance(s, tuple) and s[0] == A)


def sequences():

    for repeat, (steps, _, _) in REPEATS.items():
        yield repeat, len(steps), "live"
        for close_at in range(len(steps)):
            for closed in CLOSED:
                if can_happen(steps, close_at, closed):
                    yield repeat, close_at, closed


def as_json(text):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return text


def tags(line):
    return sorted(["v"] * line.count("HQ accepted your") + ["r"] * line.count("HQ REFUSED your")
                  + ["x"] * line.count("was replaced by"))


def expected(repeat, kind, close_at, closed, failing):

    steps, for_reply, for_receipt = REPEATS[repeat]
    target = {i: FILER[state_at(close_at, closed, i)] for i in range(len(steps))}
    lines, replaced = [], None
    for role, i, t in (for_reply if kind == "reply" else for_receipt):
        if role == "B":
            lines.append((i, 0, B, t))
        elif "x" not in t:
            lines.append((i, 0, target[i], t))
        elif target[i] is None:
            replaced = {"state": "delivered", "to": B, "how": "its own act"}
        else:
            at = next(j for j in range(i, len(steps)) if isinstance(steps[j], str)) if failing else i
            lines.append((at, 1, target[at], t))
            replaced = {"state": "delivered", "to": target[at]} if target[at] else {"state": "nobody"}
    heard = {}
    for _, _, who, t in sorted(lines, key=lambda x: x[:2]):
        if who:
            heard.setdefault(who, []).append(t)
    return heard, target, replaced


class Telling(ReplyLink):
    def set_world(self, filer):

        live = {B: {}}
        if filer == "live":
            live[A] = {}
        if filer == "closed, with an heir":
            live[H] = {"agent.resumed_from": A}
        if filer != "closed, no heir, no lead":
            live[L] = {"role": "lead", "desk": str(self.d)}
        (self.world / "labels.json").write_text(json.dumps({f"model-node/{t}": labels for t, labels in live.items()}))
        for t in (A, B, H, L):
            state = "live" if t in live else "exited"
            (self.world / "get" / f"model-node_{t}.json").write_text(json.dumps({"name": t, "state": state}))
        terminals = [{"address": f"model-node/{t}", "cwd": str(self.d), "status": "idle", "agent": "claude-code",
                      "state": "live" if t in live else "exited", "name": t} for t in (A, B, H, L)]
        (self.world / "ls.json").write_text(json.dumps({"machines": self.ls["machines"], "terminals": terminals}))

    def refuse(self, on):
        path = self.world / "refuse_send"
        path.write_text(REFUSAL) if on else path.unlink(missing_ok=True)

    def filings(self, kind, key, note):
        if kind == "reply":
            return [json.loads((self.d / "ASKS" / f"{key}.json").read_text())["hq_reply"]["filing"]]
        rows = json.loads((self.d / "data" / desk.NOTE_RECEIPTS_FILED).read_text())["receipts"]
        return [r["filing"] for r in rows if r["note"] == note]

    def hq_says(self, kind, key, note, state):

        payloads = [{"via": desk.NOTE_VERDICT_VIA, "n": 1, "desk": str(self.d), "what": kind,
                     "id": hashlib.sha256(f"{filing} {state}".encode()).hexdigest()[:24],
                     "key": key if kind == "reply" else None, "note": note, "receipt": "now", "filing": filing,
                     "state": state, "why": "" if state == "accepted" else "the note is not routed to this desk"}
                    for filing in self.filings(kind, key, note)]
        with patch.dict(os.environ, {"DESK_MACHINE": "model-node"}):
            return desk.apply_note_verdicts(self.d, payloads, NOW + 120000)

    def heard(self):

        out = {}
        for s in self.sends():
            out.setdefault(s["target"].removeprefix("model-node/"), []).append(tags(s["text"]))
        return out

    def cell(self, n, repeat, kind, close_at, closed, send):
        steps = REPEATS[repeat][0]
        key, note = f"re-{n}", f"{0xa00000 + n:06x}"
        failing = send != "delivered"
        want, target, replaced = expected(repeat, kind, close_at, closed, failing)
        step_of = {}
        (self.world / "sends.jsonl").unlink(missing_ok=True)
        for i, step in enumerate(steps):
            self.set_world(state_at(close_at, closed, i))
            if isinstance(step, tuple):
                who, words = step
                argv = ("--key", key, "--reply-to", note) if kind == "reply" else ("--reply-to", note, "--fyi", "--receipt", "now")
                self.refuse(failing and i > 0)
                code, out, err = self.at(self.d, "model-node", who, *argv, stdin=words)
                self.assertEqual(code, 0, err)
                self.assertNotIn("recorded", out.lower())
                if i > 0 and isinstance(steps[i - 1], str) and words == W1:
                    self.assertIn("HQ accepted", out, "it reads the verdict in its own command's output")
                continue
            if failing:
                self.refuse(True)
                before = len(self.sends())
                results = self.hq_says(kind, key, note, step)
                owed = [r for r in results if not r.get("repeat")]
                self.assertEqual(len(self.sends()), before, "a refused send types nothing")
                for r in owed:
                    if r["result"] != "asker_gone":
                        self.assertEqual(r["result"], "untold", r)
                        self.assertIn(REFUSAL, r["detail"], "HQ is given hc's own error")
            self.refuse(False)
            results = self.hq_says(kind, key, note, step)
            for r in results:
                self.assertIn(r["result"], ("delivered", "asker_gone") if target[i] is None else ("delivered",), r)
                step_of.setdefault(r["id"], i)
            count = len(self.sends())
            self.assertTrue(all(r.get("repeat") for r in self.hq_says(kind, key, note, step)))
            self.assertEqual(len(self.sends()), count, "a verdict delivered again tells nobody again")
        self.assertEqual(self.heard(), want)
        self.assert_told(kind, key, note, target, step_of, replaced)

    def assert_told(self, kind, key, note, target, step_of, replaced):

        def check(by, told, where, want_a):
            self.assertEqual(sorted(told), sorted(by), where)
            for tid in by:
                want = want_a if tid == A else {"state": "delivered", "to": B}
                self.assertEqual({k: told[tid].get(k) for k in want}, want, f"{where}: told[{tid}]")
        recs = [json.loads(p.read_text()) for p in (self.d / desk.ANSWERS_DIR).glob("note-verdict-*.json")]
        recs = [r for r in recs if r.get("what") == kind and (r.get("key") == key if kind == "reply" else r.get("note") == note)]
        self.assertTrue(recs)
        for r in recs:
            self.assertIsInstance(r.get("result"), dict, "every verdict of the cell is finished")
            to = target[step_of[r["id"]]]
            check(r["by"], r["told"], f"verdict {r['state']} on {r['filing']}",
                  {"state": "delivered", "to": to} if to else {"state": "nobody"})
        if kind == "reply":
            notices = json.loads((self.d / "ASKS" / f"{key}.json").read_text())["hq_reply"].get("replaced") or []
            self.assertEqual(len(notices), int(replaced is not None))
            for r in notices:
                check(r["by"], r["told"], f"replaced by {r.get('replaced_by')}", replaced)

    def test_every_reachable_combination_of_repeat_kind_filer_and_send(self):
        reached, n = set(), 0
        for repeat, close_at, closed in sequences():
            for kind in KINDS:
                for send in SENDS:
                    n += 1
                    with self.subTest(repeat=repeat, kind=kind, close_at=close_at, closed=closed, send=send):
                        self.cell(n, repeat, kind, close_at, closed, send)
                    reached.add((repeat, kind, closed, send))
        cells = {(r, k, f, s) for r in REPEATS for k in KINDS for f in FILER for s in SENDS}
        impossible = cells - reached
        self.assertEqual(impossible, set(), "every cell is reached by some sequence")
        self.assertEqual(len(cells), 176)
        self.assertEqual(n, 284, "sequences run: 11 with A live throughout, 60 with A closing, x 2 kinds x 2 sends")

    def test_a_fault_of_hc_is_tried_again_and_never_read_as_a_closed_terminal(self):

        self.set_world("live")
        self.assertEqual(self.at(self.d, "model-node", A, "--key", "re-f", "--reply-to", "a0ffff", stdin=W1)[0], 0)
        self.set_world("live")
        real = desk.run

        def hc_down(argv, **kw):
            if argv[:2] == ["hc", "get"]:
                raise OSError("hc: socket not ready")
            return real(argv, **kw)

        with patch.object(desk, "run", hc_down):
            res = self.hq_says("reply", "re-f", "a0ffff", "accepted")[0]
        self.assertEqual(res["result"], "untold")
        self.assertIn("socket not ready", res["detail"])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.hq_says("reply", "re-f", "a0ffff", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {A: [["v"]]})

    def test_a_read_error_on_the_ask_or_the_receipts_keeps_the_verdict_pending_until_it_reads(self):

        import errno
        real_open, real_read, real_apply = desk.open_regular, Path.read_text, desk.apply_note_verdicts
        for n, (kind, code) in enumerate([(k, c) for k in ("reply", "receipt") for c in (errno.EACCES, errno.EIO)]):
            with self.subTest(kind=kind, errno=errno.errorcode[code]):
                self.set_world("live")
                key, note = f"re-io{n}", f"{0xb00000 + n:06x}"
                self.file(kind, A, key, note)
                self.set_world("live")
                target = (self.d / "ASKS" / f"{key}.json") if kind == "reply" else (self.d / "data" / desk.NOTE_RECEIPTS_FILED)
                heard = len(self.sends())

                def open_regular(p):
                    if Path(p) == target:
                        raise OSError(code, os.strerror(code), str(p))
                    return real_open(p)

                def read_text(p, *a, **k):
                    if Path(p) == target:
                        raise OSError(code, os.strerror(code), str(p))
                    return real_read(p, *a, **k)

                def apply_failing(*a, **k):
                    with patch.object(desk, "open_regular", open_regular), patch.object(Path, "read_text", read_text):
                        return real_apply(*a, **k)

                with patch.object(desk, "apply_note_verdicts", apply_failing):
                    with self.assertRaises(OSError):
                        self.hq_says(kind, key, note, "accepted")
                self.assertEqual(len(self.sends()), heard, "nobody told while it cannot read")
                for _ in range(2):
                    self.assertIn(self.hq_says(kind, key, note, "accepted")[0]["result"], ("delivered", "asker_gone"))
                    self.assertEqual(len(self.sends()), heard + 1)

    def test_two_targets_one_refused_only_the_refused_one_is_written_to_again(self):
        self.set_world("live")
        for who in (A, B):
            self.assertEqual(self.at(self.d, "model-node", who, "--key", "re-2", "--reply-to", "a0fffe", stdin=W1)[0], 0)
            self.set_world("live")
        real = desk.run

        def not_to_b(argv, **kw):
            if argv[:3] == ["hc", "send", B]:
                raise OSError("B is mid-draft")
            return real(argv, **kw)

        with patch.object(desk, "run", not_to_b):
            res = self.hq_says("reply", "re-2", "a0fffe", "accepted")[0]
        self.assertEqual(res["result"], "untold")
        self.assertIn(f"telling {B} failed: B is mid-draft", res["detail"])
        self.assertEqual(self.heard(), {A: [["v"]]})
        self.assertEqual(self.hq_says("reply", "re-2", "a0fffe", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {A: [["v"]], B: [["v"]]}, "A is not written to twice")

    def file(self, kind, who, key, note, words=W1):
        argv = ("--key", key, "--reply-to", note) if kind == "reply" else ("--reply-to", note, "--fyi", "--receipt", "now")
        code, out, err = self.at(self.d, "model-node", who, *argv, stdin=words)
        self.assertEqual(code, 0, err)
        return out

    def test_a_filer_that_files_the_same_words_after_a_failed_send_reads_the_verdict_and_is_not_sent_it(self):
        for kind, key, note in (("reply", "re-fs", "a0fffb"), ("receipt", None, "a0fffa")):
            with self.subTest(kind=kind):
                (self.world / "sends.jsonl").unlink(missing_ok=True)
                self.set_world("live")
                self.file(kind, A, key, note)
                self.set_world("live")
                self.refuse(True)
                self.assertEqual(self.hq_says(kind, key, note, "accepted")[0]["result"], "untold")
                self.assertIn("HQ accepted", self.file(kind, A, key, note))
                self.set_world("live")
                self.refuse(False)
                self.assertEqual(self.hq_says(kind, key, note, "accepted")[0]["result"], "delivered")
                self.assertEqual(self.heard(), {})
                rec, = [r for r in (json.loads(q.read_text()) for q in (self.d / desk.ANSWERS_DIR).glob("note-verdict-*.json"))
                        if r["note"] == note]
                self.assertEqual(rec["told"], {A: {"state": "delivered", "to": A, "how": "read at filing"}})

    def kill_after_first_send(self):

        real, sent = desk.run, []

        class Killed(BaseException):
            pass

        def run(argv, **kw):
            if argv[:2] == ["hc", "send"]:
                if sent:
                    raise Killed()
                sent.append(argv[2])
            return real(argv, **kw)
        return run, Killed

    def test_a_pass_killed_between_two_sends_writes_nobody_twice(self):

        self.set_world("live")
        for who in (A, B):
            self.file("reply", who, "re-k", "a0fff7")
            self.set_world("live")
        run, Killed = self.kill_after_first_send()
        with patch.object(desk, "run", run), self.assertRaises(Killed):
            self.hq_says("reply", "re-k", "a0fff7", "accepted")
        first = self.heard()
        self.assertEqual(len(first), 1)
        rec, = [json.loads(q.read_text()) for q in (self.d / desk.ANSWERS_DIR).glob("note-verdict-*.json")]
        (told_one,) = first
        self.assertEqual(rec["told"], {told_one: {"state": "delivered", "to": told_one}})
        self.assertEqual(self.hq_says("reply", "re-k", "a0fff7", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {A: [["v"]], B: [["v"]]})

    def test_a_pass_killed_between_two_replaced_notices_writes_nobody_twice(self):
        self.set_world("live")
        for who in (A, B):
            self.file("reply", who, "re-kr", "a0fff6")
            self.set_world("live")
        run, Killed = self.kill_after_first_send()
        with patch.object(desk, "run", run), self.assertRaises(Killed):
            self.file("reply", L, "re-kr", "a0fff6", W2)
        self.set_world("live")
        first = self.heard()
        self.assertEqual(len(first), 1)
        notice, = json.loads((self.d / "ASKS" / "re-kr.json").read_text())["hq_reply"]["replaced"]
        self.assertEqual([t for t, e in notice["told"].items() if e.get("state") == "delivered"], list(first))
        self.assertEqual(self.hq_says("reply", "re-kr", "a0fff6", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {A: [["x"]], B: [["x"]], L: [["v"]]})

    def test_a_retry_that_resolves_to_a_terminal_already_told_sends_nothing(self):

        self.set_world("live")
        for who in (A, B):
            self.file("reply", who, "re-rh", "a0fff9")
            self.set_world("live")
        real = desk.run

        def not_to_b(argv, **kw):
            if argv[:3] == ["hc", "send", B]:
                raise OSError("B is mid-draft")
            return real(argv, **kw)

        with patch.object(desk, "run", not_to_b):
            self.assertEqual(self.hq_says("reply", "re-rh", "a0fff9", "accepted")[0]["result"], "untold")
        self.assertEqual(self.heard(), {A: [["v"]]})
        labels = json.loads((self.world / "labels.json").read_text())
        labels[f"model-node/{A}"] = {"agent.resumed_from": B}
        (self.world / "labels.json").write_text(json.dumps(labels))
        (self.world / "get" / f"model-node_{B}.json").write_text(json.dumps({"name": B, "state": "exited"}))
        self.assertEqual(self.hq_says("reply", "re-rh", "a0fff9", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {A: [["v"]]})
        rec, = [json.loads(p.read_text()) for p in (self.d / desk.ANSWERS_DIR).glob("note-verdict-*.json")]
        self.assertEqual({t: (e["state"], e["to"]) for t, e in rec["told"].items()},
                         {A: ("delivered", A), B: ("delivered", A)})

    def test_a_fault_of_hc_finding_the_heir_is_tried_again_and_never_sends_to_the_lead(self):
        self.set_world("live")
        self.file("reply", A, "re-hl", "a0fff8")
        self.set_world("closed, with an heir")
        real = desk.run

        def heir_down(argv, **kw):
            if argv[:2] == ["hc", "ls"] and f"agent.resumed_from={A}" in argv:
                raise OSError("hc: heir lookup unavailable")
            return real(argv, **kw)

        with patch.object(desk, "run", heir_down):
            res = self.hq_says("reply", "re-hl", "a0fff8", "accepted")[0]
        self.assertEqual(res["result"], "untold")
        self.assertIn("heir lookup unavailable", res["detail"])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.hq_says("reply", "re-hl", "a0fff8", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {H: [["v"]]})

    def test_a_refile_prints_the_verdict_it_enters_as_read_though_a_replacement_follows_at_once(self):

        self.set_world("live")
        self.file("reply", A, "re-read", "a0fff5")
        self.set_world("live")
        self.hq_says("reply", "re-read", "a0fff5", "accepted")
        locked, raced = desk.hq_reply_locked, []

        @contextlib.contextmanager
        def replaced_on_unlock(folder):
            with locked(folder):
                yield
            if not raced:
                raced.append(1)
                with patch.dict(os.environ):
                    self.file("reply", A, "re-read", "a0fff5", W2)
                (self.world / "unreachable").write_text("hub-node\n")

        with patch.object(desk, "hq_reply_locked", replaced_on_unlock):
            out = self.file("reply", B, "re-read", "a0fff5")
        self.assertTrue(raced)
        verdict, = self.verdicts(self.d)
        self.assertEqual(verdict["told"][B]["how"], "read at filing")
        self.assertIn("HQ accepted reply", out)

    def test_a_fault_of_hc_ranking_two_heirs_keeps_the_verdict_untold(self):
        self.set_world("live")
        self.file("reply", A, "re-2h", "a0fff4")
        self.set_world("closed, with an heir")
        labels = json.loads((self.world / "labels.json").read_text())
        labels[f"model-node/{B}"]["agent.resumed_from"] = A
        (self.world / "labels.json").write_text(json.dumps(labels))
        for tid, created in ((H, 20), (B, 10)):
            (self.world / "get" / f"model-node_{tid}.json").write_text(json.dumps({"state": "live", "created_ms": created}))
        real = desk.run

        def newer_heir_down(argv, **kw):
            if argv[:3] == ["hc", "get", H]:
                raise OSError("hc: newest heir details unavailable")
            return real(argv, **kw)

        with patch.object(desk, "run", newer_heir_down):
            res, = self.hq_says("reply", "re-2h", "a0fff4", "accepted")
        self.assertEqual(res["result"], "untold")
        self.assertIn("newest heir details unavailable", res["detail"])
        self.assertEqual(self.heard(), {})
        self.assertEqual(self.hq_says("reply", "re-2h", "a0fff4", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {H: [["v"]]})

    def killed_at(self, k, act):

        real, calls = desk.write_json, []

        class Killed(BaseException):
            pass

        def write(path, data):
            calls.append(path)
            if len(calls) == k:
                raise Killed()
            return real(path, data)

        def sent_mark(path, data):
            if Path(path).name != desk.NOTE_SENDS:
                return False
            before = {e["id"] for e in desk.note_sends(self.d) if e.get("state") == "sent"}
            return any(e.get("state") == "sent" and e["id"] not in before for e in data["sends"])

        marks = []

        def write_noting(path, data):
            if len(calls) + 1 == k:
                marks.append(sent_mark(path, data))
            return write(path, data)

        with patch.object(desk, "write_json", write_noting):
            try:
                act()
            except Killed:
                return True, bool(marks and marks[0])
        return False, False

    def retry_until_final(self, kind, key, note):
        for _ in range(3):
            if all(r["result"] in ("delivered", "asker_gone") for r in self.hq_says(kind, key, note, "accepted")):
                return
        self.fail("not final after three retries")

    def clauses_heard(self):

        out = {}
        for who, lines in self.heard().items():
            for t in lines:
                for tag in t:
                    out.setdefault(who, {}).setdefault(tag, 0)
                    out[who][tag] += 1
        return out

    def test_a_pass_killed_at_any_write_sends_each_verdict_once(self):

        k, ran, window = 0, 0, 0
        while True:
            k += 1
            note = f"{0xb00000 + k:06x}"
            (self.world / "sends.jsonl").unlink(missing_ok=True)
            self.set_world("live")
            for who, words in ((A, W1), (A, W2), (B, W1)):
                self.file("receipt", who, None, note, words)
                self.set_world("live")
            killed, at_mark = self.killed_at(k, lambda: self.hq_says("receipt", None, note, "accepted"))
            if not killed:
                break
            ran += 1
            self.retry_until_final("receipt", None, note)
            with self.subTest(write=k):
                heard = self.clauses_heard()
                if at_mark:
                    window += 1
                    self.assertTrue(heard in ({A: {"v": 2}, B: {"v": 1}}, {A: {"v": 4}, B: {"v": 1}},
                                              {A: {"v": 2}, B: {"v": 2}}), heard)
                else:
                    self.assertEqual(heard, {A: {"v": 2}, B: {"v": 1}})
        self.assertGreaterEqual(ran, 6, "a pass of two sends has at least six writes")
        self.assertEqual(window, 2, "one `sent` mark per line")

    def test_a_filing_killed_at_any_write_sends_each_replaced_notice_once(self):
        k, ran = 0, 0
        while True:
            k += 1
            key, note = f"re-kw{k}", f"{0xb10000 + k:06x}"
            (self.world / "sends.jsonl").unlink(missing_ok=True)
            self.set_world("live")
            for who in (A, B):
                self.file("reply", who, key, note)
                self.set_world("live")
            killed, at_mark = self.killed_at(k, lambda: self.file("reply", L, key, note, W2))
            self.set_world("live")
            if not killed:
                break
            ran += 1
            replaced = bool(json.loads((self.d / "ASKS" / f"{key}.json").read_text())["hq_reply"].get("replaced"))
            self.retry_until_final("reply", key, note)
            with self.subTest(write=k):
                heard = self.clauses_heard()

                want = {A: {"x": 1}, B: {"x": 1}, L: {"v": 1}} if replaced else {A: {"v": 1}, B: {"v": 1}}
                if at_mark:
                    self.assertTrue(any(heard == dict(want, **{t: {"x": 2}}) for t in (A, B)) or heard == want, heard)
                else:
                    self.assertEqual(heard, want)
        self.assertGreaterEqual(ran, 6)

    def journal_case(self, i, journal_of):

        journal, quarantine = self.d / "data" / desk.NOTE_SENDS, self.d / "data" / desk.NOTE_SENDS_QUARANTINE
        note = f"{0xb20000 + i:06x}"
        quarantine.unlink(missing_ok=True)
        self.set_world("live")
        self.file("receipt", A, None, note)
        self.set_world("live")
        self.refuse(True)
        self.hq_says("receipt", None, note, "accepted")
        self.refuse(False)
        (self.world / "sends.jsonl").unlink(missing_ok=True)
        rec = next(p for p in (self.d / desk.ANSWERS_DIR).glob("note-verdict-*.json") if json.loads(p.read_text()).get("note") == note)
        text = journal_of(str(rec))
        journal.write_bytes(text) if isinstance(text, bytes) else journal.write_text(json.dumps(text))
        self.retry_until_final("receipt", None, note)
        self.assertEqual(desk.note_sends(self.d), [])
        self.file("reply", A, f"re-dj{i}", note)
        self.set_world("live")
        lead_notes = [s["text"] for s in self.sends() if s["target"] == f"model-node/{L}"]
        to_a = [tags(s["text"]) for s in self.sends() if s["target"] == f"model-node/{A}"]
        quarantined = [as_json(k["text"]) for k in json.loads(quarantine.read_text())["entries"]] if quarantine.exists() else []
        return to_a, lead_notes, quarantined, json.loads(journal.read_text())

    def test_a_journal_entry_of_the_wrong_shape_is_quarantined_and_the_rest_settle(self):

        def entry(rec, **change):
            n = {"file": rec, "tid": A}
            n.update(change.pop("notice", {}))
            e = {"id": "e1", "to": f"model-node/{A}", "state": "sending", "notices": [n]}
            e.update(change)
            return {k: v for k, v in e.items() if v is not DROP}
        DROP = object()
        cases = {"id a number": dict(id=5), "id missing": dict(id=DROP), "to a list": dict(to=[A]),
                 "state unknown": dict(state="done"), "notices a number": dict(notices=5),
                 "notices a string": dict(notices="abc"), "a notice not a dict": dict(notices=[1]),
                 "file a number": dict(notice={"file": 5}), "tid missing": dict(notice={"tid": DROP}),
                 "tid a list": dict(notice={"tid": [A]}), "replaced a dict": dict(notice={"replaced": {"a": 1}})}
        for i, (name, change) in enumerate(cases.items()):
            with self.subTest(field=name):
                def journal_of(rec, change=change):
                    e = entry(rec, **{k: v for k, v in change.items() if k != "notice"})
                    e["notices"] = [{k: v for k, v in dict(e["notices"][0], **change["notice"]).items() if v is not DROP}] \
                        if "notice" in change else e["notices"]
                    return {"sends": [e]}
                to_a, lead_notes, quarantined, after = self.journal_case(i, journal_of)
                self.assertEqual(to_a, [["v"]], "A's verdict is sent once by the pass, as if no journal")
                self.assertEqual(len(lead_notes), 1, lead_notes)
                self.assertIn("1 entry of the wrong shape", lead_notes[0])
                self.assertEqual(len(quarantined), 1)
                self.assertEqual(after, {"sends": []})
        for i, top in enumerate(({"sends": 3}, {"other": []}, [], 7, "x", None, b'{"sends": [{"id"'), start=len(cases)):
            with self.subTest(top=top):
                to_a, lead_notes, quarantined, after = self.journal_case(i, lambda rec, top=top: top)
                whole = top.decode() if isinstance(top, bytes) else top
                self.assertEqual((to_a, len(lead_notes), quarantined, after), ([["v"]], 1, [whole], {"sends": []}))

    def test_a_good_journal_entry_after_a_bad_one_settles(self):

        def journal_of(rec):
            good = {"id": "g1", "to": f"model-node/{A}", "state": "sent", "notices": [{"file": rec, "tid": A}]}
            return {"sends": [dict(good, id=5), good]}
        to_a, lead_notes, quarantined, after = self.journal_case(40, journal_of)
        self.assertEqual(to_a, [])
        self.assertEqual(len(lead_notes), 1, lead_notes)
        self.assertEqual([q["id"] for q in quarantined], [5])
        self.assertEqual(after, {"sends": []})

    def good_after(self, bad_of):

        return lambda rec: {"sends": [bad_of(rec), {"id": "g1", "to": f"model-node/{A}", "state": "sent",
                                                    "notices": [{"file": rec, "tid": A}]}]}

    def test_an_odd_notice_path_is_quarantined_and_a_good_entry_after_it_settles(self):

        answers = str(self.d / desk.ANSWERS_DIR)
        odd = {"name over 255": lambda rec: f"{answers}/note-verdict-{'a' * 300}.json",
               "path over 4096": lambda rec: "/" + "d/" * 2500 + Path(rec).name,
               "a NUL": lambda rec: rec + "\0",
               "up a folder": lambda rec: f"{answers}/../{desk.ANSWERS_DIR}/x/../{Path(rec).name}x",
               "another folder": lambda rec: str(self.d / "data" / Path(rec).name),
               "another name": lambda rec: f"{answers}/STATUS.md",
               "a folder only": lambda rec: answers + "/"}
        for i, (name, path_of) in enumerate(odd.items()):
            with self.subTest(path=name):
                bad = lambda rec, path_of=path_of: {"id": "b1", "to": f"model-node/{A}", "state": "sent",
                                                    "notices": [{"file": path_of(rec), "tid": A}]}
                to_a, lead_notes, quarantined, after = self.journal_case(50 + i, self.good_after(bad))
                self.assertEqual((to_a, len(lead_notes), [q["id"] for q in quarantined], after), ([], 1, ["b1"], {"sends": []}))

    def test_an_entry_whose_settling_raises_is_quarantined_and_the_next_settles(self):
        real = desk.note_told_at

        def told_at(ref):
            if ref.get("tid") == B:
                raise OSError(36, "File name too long")
            return real(ref)

        bad = lambda rec: {"id": "b1", "to": f"model-node/{B}", "state": "sent", "notices": [{"file": rec, "tid": B}]}
        with patch.object(desk, "note_told_at", told_at):
            to_a, lead_notes, quarantined, after = self.journal_case(60, self.good_after(bad))
        self.assertEqual((to_a, len(lead_notes), after), ([], 1, {"sends": []}))
        self.assertEqual([(q["id"], q["error"]) for q in quarantined], [("b1", "OSError: [Errno 36] File name too long")])

    def test_a_journal_nested_too_deep_is_quarantined_whole_and_the_next_journal_settles(self):

        deep = b'{"sends": [{"id": "x", "notices": ' + b"[" * 200000 + b"]" * 200000 + b"}]}"
        to_a, lead_notes, quarantined, after = self.journal_case(70, lambda rec: deep)
        self.assertEqual((to_a, len(lead_notes), quarantined, after), ([["v"]], 1, [deep.decode()], {"sends": []}))
        to_a, lead_notes, quarantined, after = self.journal_case(71, self.good_after(lambda rec: {"id": 5}))
        self.assertEqual((to_a, len(lead_notes), quarantined, after), ([], 1, [{"id": 5}], {"sends": []}))

    def test_an_empty_journal_file_has_no_entries_and_no_note(self):
        to_a, lead_notes, quarantined, after = self.journal_case(41, lambda rec: b"  \n")
        self.assertEqual((to_a, lead_notes, quarantined), ([["v"]], [], []))

    def test_a_terminal_that_files_the_words_that_stand_is_not_sent_its_owed_replaced_notice(self):
        self.set_world("live")
        self.file("reply", A, "re-own", "a0fff3")
        self.set_world("live")
        self.refuse(True)
        self.file("reply", B, "re-own", "a0fff3", W2)
        self.set_world("live")
        self.assertEqual(self.hq_says("reply", "re-own", "a0fff3", "accepted")[0]["result"], "untold")
        self.refuse(False)
        self.assertIn("HQ accepted", self.file("reply", A, "re-own", "a0fff3", W2))
        self.set_world("live")
        self.assertEqual(self.hq_says("reply", "re-own", "a0fff3", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {B: [["v"]]})
        notice, = json.loads((self.d / "ASKS" / "re-own.json").read_text())["hq_reply"]["replaced"]
        self.assertEqual(notice["told"][A]["how"], "filed the words that stand")

    def test_the_terminal_that_replaces_a_reply_is_not_sent_the_notice_meant_for_the_one_it_replaced(self):

        self.set_world("live")
        self.assertEqual(self.at(self.d, "model-node", A, "--key", "re-h", "--reply-to", "a0fffc", stdin=W1)[0], 0)
        self.set_world("closed, with an heir")
        self.assertEqual(self.at(self.d, "model-node", H, "--key", "re-h", "--reply-to", "a0fffc", stdin=W2)[0], 0)
        self.set_world("closed, with an heir")
        self.assertEqual(self.heard(), {})
        self.assertEqual(self.hq_says("reply", "re-h", "a0fffc", "accepted")[0]["result"], "delivered")
        self.assertEqual(self.heard(), {H: [["v"]]})

    def test_the_line_names_what_was_filed_and_who_replaced_it(self):
        self.set_world("live")
        self.assertEqual(self.at(self.d, "model-node", A, "--key", "re-n", "--reply-to", "a0fffd", "--done", stdin=W1)[0], 0)
        self.set_world("live")
        reply = self.hq_says("reply", "re-n", "a0fffd", "accepted")
        self.assertEqual(reply[0]["result"], "delivered")
        code, out, err = self.at(self.d, "model-node", B, "--key", "re-n", "--reply-to", "a0fffd", stdin=W2)
        self.assertEqual(code, 0, err)
        self.set_world("live")
        texts = [s["text"] for s in self.sends()]
        self.assertEqual(texts, [
            f"{desk.WATCH_MARK} HQ accepted your reply `re-n` to note a0fffd (the owner's portal shows it under "
            "Answers). A status line about what you filed; it asks for nothing.",
            f"{desk.WATCH_MARK} Your reply `re-n` to note a0fffd was replaced by terminal {B}; HQ's verdict on the "
            f"new words goes to terminal {B}, not to you. A status line about what you filed; it asks for nothing."])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Telling(n) for n in vars(Telling) if n.startswith("test_"))
