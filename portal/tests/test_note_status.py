# Review source
'test note status'
import json
import time
import unittest

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)
from test_reminders_push import Server  # noqa: E402

portal, desk = tp.portal, tp.desk
NONCE = "3f9a1c" + "b" * 18
TO = "Tooling / tooling (hub-node/t1b)"


class StepsTests(unittest.TestCase):
    def test_steps_from_asks_and_answers(self):
        n = {"nonce": NONCE, "routed_to": None}
        self.assertEqual(portal.note_steps(n, [], []), set())
        n["routed_to"] = TO
        self.assertEqual(portal.note_steps(n, [{"question": "About 3f9a1c0: no"}], []), {"sent"})
        asked = [{"question": "Which DB for note 3f9a1c?"}]
        self.assertEqual(portal.note_steps(n, asked, []), {"sent", "asked"})
        replied = [{"question": f"Answer to your note {NONCE}: on it"}]
        self.assertEqual(portal.note_steps(n, [], replied), {"sent", "answered"})
        done = [{"question": "Answer to your note 3f9a1c (done): merged"}]
        self.assertEqual(portal.note_steps(n, asked + done, []), {"sent", "asked", "answered", "done"})
        cited = [{"question": "Answer to your note aaaaaa (done): as for 3f9a1c, merged"}]
        self.assertEqual(portal.note_steps(n, cited, []), {"sent"}, "a reply to another note that cites this one")
        by_hand = [{"question": "Answer to your note (done): 3f9a1c is merged"}]
        self.assertEqual(portal.note_steps(n, by_hand, []), {"sent", "answered", "done"})
        by_nonce = [{"question": f"Answer to your note {n['nonce']} (done): merged"}]
        self.assertEqual(portal.note_steps(n, by_nonce, []), {"sent", "answered", "done"})
        self.assertEqual(portal.REPLY_RE.sub("", by_nonce[0]["question"]), "merged")
        self.assertIs(portal.reply_note(by_nonce[0], [n]), n)


class PokeTests(Server):
    def setUp(self):
        super().setUp()
        self.note, _ = self.notes.save(NONCE, "Fix the <banner>", None, None, tp.NOW)
        desk.note_routed(self.hq / "INBOX" / self.note["file"], TO)
        portal.Handler.portal.notes = portal.Notes(self.cfg)

    def sent_row(self, page):
        return page[page.index(f'id="n-{NONCE}"'):].split("</li>")[0]

    def test_routed_note_shows_its_steps_and_poke(self):
        row = self.sent_row(self.page())
        self.assertIn('<span class="step on">Sent</span><span class="step">Question asked</span>'
                      '<span class="step">Answered</span><span class="step">Done</span>', row)
        self.assertIn('<form class="poke" method="post" action="/poke">', row)
        self.assertIn(f'name="note" value="{NONCE}"', row)

    def test_receipt_is_rendered_under_its_note_without_an_ask(self):
        before = portal.page_version(portal.watched_paths(self.cfg))
        desk.record_note_receipt(self.hq, NONCE, "now", "Chat restored <today>", False,
                                 "Tooling", "hub-node", set(), desk.now_ms())
        self.assertNotEqual(before, portal.page_version(portal.watched_paths(self.cfg)))
        self.assertIn("<b>Done now</b> · Chat restored &lt;today&gt;", self.sent_row(self.page()))

    def test_the_receipt_of_a_done_reply_is_rendered_under_its_note(self):
        desk.record_note_receipt(self.hq, NONCE, "done", "Banner fixed", False, "Tooling", "hub-node", set(),
                                 desk.now_ms())
        self.assertIn("<b>Done</b> · Banner fixed", self.sent_row(self.page()))

    def test_living_with_checkbox_survives_multipart_capture_and_routing(self):
        for checked in (True, False):
            with self.subTest(checked=checked):
                fields = {"token": self.token(), "text": "The screen is stuck"}
                if checked:
                    fields["living_with"] = "1"
                body, content_type = tp.multipart(fields)
                status, headers, reply = self.req("POST", "/note", tp.owner(
                    Origin=tp.ORIGIN, **{"Content-Type": content_type, "Sec-Fetch-Site": "same-origin"}), body)
                self.assertEqual(status, 303, reply)
                nonce = headers["Location"].removeprefix("/?saved=")
                entry = portal.Notes(self.cfg).by_nonce[nonce]
                note = self.hq / "INBOX" / entry["file"]
                desk.note_routed(note, TO)
                routed = self.hq / "INBOX" / "triaged" / entry["file"]
                self.assertEqual(desk.parse_front_matter(routed.read_text())[0].get("living_with"),
                                 "yes" if checked else None)

    def test_poke_is_recorded_once_and_shows_its_state(self):
        fields = {"token": self.token(), "note": NONCE}
        status, j = self.post("/poke", fields)
        self.assertEqual((status, j["ok"], j["kind"], j["note"], j["again"]), (200, True, "poked", NONCE, False))
        self.assertIn("Fix the &lt;banner&gt;: the desk is asked where it stands", j["toast"])
        self.assertTrue(self.post("/poke", fields)[1]["again"])
        status, j = self.post("/poke", {"token": self.token(), "note": NONCE})
        self.assertEqual(status, 409)
        self.assertIn("Poked", j["error"])
        [rec] = portal.read_jsonl(self.cfg.state / "pokes.jsonl")
        self.assertEqual((rec["type"], rec["note"], rec["file"]), ("poke", NONCE, self.note["file"]))
        row = self.sent_row(self.page())
        self.assertIn("Poked 0 min ago · sending", row)
        self.assertNotIn('action="/poke"', row)
        self.write_data("pokes", [{"id": rec["id"], "state": "sent", "detail": f"asked {TO} for a status reply"}])
        self.assertIn("the desk was asked for a status reply", self.sent_row(self.page()))

    def test_poke_refusals(self):
        self.assertEqual(self.post("/poke", {"token": self.token(), "note": "c" * 24})[0], 409)
        self.assertEqual(self.post("/poke", {"note": NONCE})[0], 403)
        status, headers, _ = self.post("/poke", {"token": self.token(), "note": NONCE}, as_json=False)
        self.assertEqual((status, headers["Location"][:8]), (303, "/?poked="))
        self.assertIn("<strong>Poked:</strong> Fix the &lt;banner&gt;", self.req("GET", headers["Location"],
                                                                             tp.owner(tp.IPHONE))[2].decode())

    def test_a_reply_moves_the_steps_and_done_hides_poke(self):
        reply = tp.ask("re", tp.NOW, "Answer to your note 3f9a1c (done): merged in #44", options=("OK: fine", "Object: no"))
        reply["asked_at"] = portal.iso(time.time() - 60)
        self.write_data("asks", [reply])
        row = self.sent_row(self.page())
        self.assertIn('<span class="step on">Answered</span><span class="step on">Done</span>', row)
        self.assertNotIn('action="/poke"', row)
        self.assertIn('data-say="Your note, done: Fix the &lt;banner&gt;"', row)


if __name__ == "__main__":
    unittest.main()


class ChatNoteTests(Server):


    def setUp(self):
        super().setUp()
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        self.chat_nonce = "c4a7e2" + "d" * 18
        name = f"2026-12-05-owner-rename-the-flow-tab-{self.chat_nonce[:6]}.md"
        (self.hq / "INBOX").mkdir(parents=True, exist_ok=True)
        (self.hq / "INBOX" / name).write_text("---\ntitle: Rename the Flow tab\nfrom: owner\nvia: chat\n"
                                              "---\nRename the Flow tab\n")
        self.file = name

    def add_chat_note(self):
        entry = {"nonce": self.chat_nonce, "file": self.file, "created": portal.iso(time.time() - 30), "kind": "note",
                 "due": None, "for": None, "title": "Rename the Flow tab", "text": "Rename the Flow tab",
                 "via": "chat"}
        with open(self.cfg.state / "chat-notes.jsonl", "a") as f:
            f.write("not json\n" + json.dumps(entry) + "\n")

    def row(self, page):
        return page[page.index(f'id="n-{self.chat_nonce}"'):].split("</li>")[0]

    def test_a_chat_note_written_while_running_is_listed_routed_and_answered(self):
        self.assertNotIn(self.chat_nonce, self.page())
        self.add_chat_note()
        self.assertIn("note · from chat", self.row(self.page()))
        self.assertIn(self.chat_nonce, portal.Handler.portal.notes.by_nonce)
        desk.note_routed(self.hq / "INBOX" / self.file, TO)
        row = self.row(self.page())
        self.assertIn(f'Sent to <span class="to">{TO}</span>', row)
        self.assertIn(f'name="note" value="{self.chat_nonce}"', row)
        reply = tp.ask("re", tp.NOW, "Answer to your note c4a7e2 (done): renamed", options=("OK: fine", "Object: no"))
        reply["asked_at"] = portal.iso(time.time() - 10)
        self.write_data("asks", [reply])
        self.assertIn('<span class="step on">Answered</span><span class="step on">Done</span>', self.row(self.page()))
