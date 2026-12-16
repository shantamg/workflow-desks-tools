# Review source
'test answers section'
import time
import unittest

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)
from test_reminders_push import Server  # noqa: E402

portal, desk = tp.portal, tp.desk


def reply(key, text, options=("OK: fine", "Object: no"), desk_label="HQ / hq"):
    a = tp.ask(key, tp.NOW, text, options=options, desk=desk_label)
    a["asked_at"] = portal.iso(time.time() - 120)
    a["kind"] = "fyi"
    return a


class AnswersSectionTests(Server):
    def setUp(self):
        super().setUp()
        note, _ = self.notes.save("3f9a1c" + "0" * 18, "Fix the <banner>", None, None, tp.NOW)
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        self.reply = reply("re", "Answer to your note 3f9a1c: Done in #42.\n\nIt names the kind now.")
        self.bare = reply("re2", "Answer to your note: what does it mean?\nIt means new data.", options=())
        self.real = tp.ask("pick", tp.NOW, "Pick <one>")
        self.real["asked_at"] = portal.iso(time.time() - 60)
        self.write_data("asks", [self.reply, self.bare, self.real])

    def test_section_at_the_top_and_out_of_the_decisions(self):
        page = self.page()
        self.assertIn('<section id="answers" class="answers"', page)
        self.assertLess(page.index('id="answers"'), page.index('id="note"'))
        self.assertIn('<h2 id="answers-h">Answers <span class="count">2</span></h2>', page)
        self.assertIn('<span class="utitle">Re: Fix the &lt;banner&gt;</span>', page)
        self.assertIn('<span class="utitle">Re: your note</span>', page)
        self.assertIn('<p>Done in <span class="ref">#42</span>.</p>', page)
        self.assertIn("It names the kind now.", page)
        self.assertIn('data-kind="reply"', page)
        self.assertIn("<title>HQ Portal (1)</title>", page)
        waiting = page[page.index('id="waiting"'):]
        self.assertNotIn("Done in", waiting)
        self.assertIn("Pick &lt;one&gt;", waiting)
        self.assertIn('<input type="hidden" name="choice" value="OK"><button type="submit" class="secondary">Got it</button>', page)
        self.assertIn('<input type="hidden" name="text" value="Seen.">', page)
        self.assertIn('<details class="rreply"><summary>Reply</summary>', page)

    def test_got_it_answers_ok_or_seen_with_undo(self):
        status, j = self.post("/answer", {"token": self.token(), "ask": self.reply["id"],
                                          "asked_at": self.reply["asked_at"], "choice": "OK"})
        self.assertEqual((status, j["kind"]), (200, "answered"))
        self.assertIn('<span class="slabel">Undo</span>', j["strip"])
        status, j = self.post("/answer", {"token": self.token(), "ask": self.bare["id"],
                                          "asked_at": self.bare["asked_at"], "text": "Seen."})
        self.assertEqual(status, 200)
        answers = [r["answer"] for r in portal.read_jsonl(self.cfg.state / "answers.jsonl") if r.get("type") == "answer"]
        self.assertEqual(answers, ["OK: fine", "Seen."])
        self.assertNotIn('id="answers"', self.page())

    def test_reply_is_a_typed_answer(self):
        status, j = self.post("/answer", {"token": self.token(), "ask": self.reply["id"],
                                          "asked_at": self.reply["asked_at"], "text": "Thanks, also do <x>"})
        self.assertEqual(status, 200)
        [rec] = [r for r in portal.read_jsonl(self.cfg.state / "answers.jsonl") if r.get("type") == "answer"]
        self.assertEqual(rec["answer"], "Thanks, also do <x>")

    def test_which_asks_are_replies(self):
        self.assertTrue(portal.is_reply({"question": "  answer to your note abc123: x"}))
        self.assertTrue(portal.is_reply({"question": "Answer to your note: x"}))
        self.assertFalse(portal.is_reply({"question": "Should I answer to your note later?"}))
        self.assertFalse(portal.is_reply({}))
        self.assertEqual(portal.got_it_field({"options": ["A: go", "B: stop"], "recommend": "B"}),
                         '<input type="hidden" name="choice" value="B">')
        self.assertEqual(portal.got_it_field({"options": ["A: go"]}), '<input type="hidden" name="choice" value="A">')


if __name__ == "__main__":
    unittest.main()
