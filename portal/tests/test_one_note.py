# Review source
'test one note'
import datetime as dt
import re
import unittest
import unittest.mock

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)
from test_reminders_push import Server  # noqa: E402

portal, desk = tp.portal, tp.desk

SUN = tp.NOW


def infer(text, now=SUN):
    return portal.infer_reminder(text, now)


class InferTests(unittest.TestCase):
    def test_plain_notes_are_notes(self):
        for text in ["Look at the deploy tomorrow", "Ship it on Friday", "The forget-me-not test", "sat on it",
                     "Reminds of last year",
                     "Note kinds: just one, and figure out reminders from what I say", "Send a reminder email to clients",
                     "The reminder push came at 9"]:
            self.assertIsNone(infer(text), text)

    def test_only_an_instruction_to_remind_counts(self):
        for text in ["the reminder for the meeting was confusing", "Reminder for the meeting was confusing",
                     "The reminder on Friday never came", "reminders about rent are noisy"]:
            self.assertIsNone(infer(text), text)
        for text in ["remind Sam to call the plumber Friday", "Reminder to renew Friday", "Reminder: dentist Friday",
                     "remind me Friday"]:
            self.assertEqual(infer(text), {"due": "2026-12-04", "time": None}, text)

    def test_quoted_words_do_not_count(self):
        for text in ['He said "remind me tomorrow"', "He said “remind me tomorrow” and left",
                     "From Sam's email:\n> remind me tomorrow about the lease\nworth a look",
                     "> Reminder: dentist Friday"]:
            self.assertIsNone(infer(text), text)
        self.assertEqual(infer('Remind me Friday: he said "it can wait"'), {"due": "2026-12-04", "time": None})

    def test_dates_named_in_the_text(self):
        cases = {
            "Remind me tomorrow to call mom": "2026-11-30",
            "remind me today": "2026-11-29",
            "Remind me tonight to take the bins out": "2026-11-29",
            "Remind me the day after tomorrow": "2026-12-01",
            "Remind me in 3 days about the invoice": "2026-12-02",
            "remind me in a week": "2026-12-06",
            "remind me in two weeks": "2026-12-13",
            "Remind me in a month to renew": "2026-12-29",
            "Remind me on Friday to pay rent": "2026-12-04",
            "remind me next fri": "2026-12-04",
            "Reminder: Sunday dentist": "2026-12-06",
            "remind me next week": "2026-11-30",
            "remind me this weekend": "2026-12-05",
            "Remind me Dec 10 about the lease": "2026-12-10",
            "remind me on December 3rd, 2027": "2027-12-03",
            "remind me 10 Jan": "2027-01-10",
            "remind me 12/24": "2026-12-24",
            "remind me 1/2/27": "2027-01-02",
            "Don't forget 2026-12-31 renewal": "2026-12-31",
            "dont let me forget to call Sam tomorrow": "2026-11-30",
            "Set a reminder for Friday": "2026-12-04",
            "reminder to renew the domain on 12/20": "2026-12-20",
        }
        for text, due in cases.items():
            self.assertEqual(infer(text), {"due": due, "time": infer(text)["time"]}, text)

    def test_times(self):
        self.assertEqual(infer("Remind me tomorrow at 3pm"), {"due": "2026-11-30", "time": "15:00"})
        self.assertEqual(infer("remind me Friday at 9:30 a.m."), {"due": "2026-12-04", "time": "09:30"})
        self.assertEqual(infer("remind me at noon tomorrow"), {"due": "2026-11-30", "time": "12:00"})
        self.assertEqual(infer("remind me at 18:45"), {"due": "2026-11-29", "time": "18:45"})
        self.assertEqual(infer("remind me at 8am"), {"due": "2026-11-30", "time": "08:00"})
        self.assertEqual(infer("remind me at 13pm")["time"], None)

    def test_no_date_or_a_past_one_means_ask(self):
        for text in ["Remind me to call the bank", "remind me 2026-11-01", "remind me 2/30", "remind me 2031-01-01"]:
            self.assertEqual(infer(text), {"due": None, "time": None}, text)


class SaveTests(tp.Fixture):
    def test_a_note_and_a_reminder(self):
        plain, _ = self.notes.save("a" * 24, "Look at the deploy tomorrow", None, None, SUN)
        self.assertEqual((plain["kind"], plain["due"]), ("note", None))
        rem, _ = self.notes.save("b" * 24, "Remind me Friday at 3pm to pay rent", None, None, SUN)
        self.assertEqual((rem["kind"], rem["due"], rem["due_time"]), ("reminder", "2026-12-04", "15:00"))
        fields, _ = desk.parse_front_matter((self.hq / "INBOX" / rem["file"]).read_text())
        self.assertEqual((fields["kind"], fields["due"], fields["due_time"]), ("reminder", "2026-12-04", "15:00"))
        ask, _ = self.notes.save("c" * 24, "Remind me to call the bank", None, None, SUN)
        self.assertEqual((ask["kind"], ask["due"]), ("reminder", None))
        self.assertNotIn("due_time", ask)
        fields, _ = desk.parse_front_matter((self.hq / "INBOX" / ask["file"]).read_text())
        self.assertNotIn("due", fields)

        got = desk.due_reminders(desk.read_jsonl(self.cfg.state / "notes.jsonl"), [], "2026-12-04")
        self.assertEqual([r["id"] for r in got], ["b" * 24])

    def test_a_due_date_posted_by_an_old_page_still_makes_a_reminder(self):
        entry, _ = self.notes.save("d" * 24, "Renew the domain", "2026-12-20", None, SUN)
        self.assertEqual((entry["kind"], entry["due"]), ("reminder", "2026-12-20"))

    def test_saved_message_says_when(self):
        rem, _ = self.notes.save("b" * 24, "Remind me Friday at 3pm to pay rent", None, None, SUN)
        self.assertIn("(reminder · due Fri Dec 4)", portal.saved_line(rem))
        ask, _ = self.notes.save("c" * 24, "Remind me to call the bank", None, None, SUN)
        self.assertIn("(reminder · you will be asked when)", portal.saved_line(ask))
        plain, _ = self.notes.save("e" * 24, "Just a thought", None, None, SUN)
        self.assertIn("(note)", portal.saved_line(plain))


class PageTests(Server):
    def test_the_form_has_no_kind_picker_and_no_due_field(self):
        page = self.page()
        self.assertNotIn('name="kind"', page)
        self.assertNotIn('name="due"', page)
        self.assertIn("<summary>More: pick a desk</summary>", page)
        self.assertIn("&quot;Remind me Friday to …&quot; makes it a reminder.", page)

    def test_each_icon_opens_its_dialog_with_one_button_for_a_hidden_picker(self):

        form = self.page().split('<form class="capture"', 1)[1].split("</form>", 1)[0]
        self.assertEqual(re.findall(r'<dialog class="pick" id="(d-[a-z]+)"', form), ["d-images", "d-voice"])
        composer = re.sub(r"<dialog\b.*?</dialog>", "", form, flags=re.S)
        self.assertNotIn('type="file"', composer)
        for ident, label, button, field, hint in (
                ("images", "Add images", "Choose images", "images", "Up to 8 images, 10 MB each, 25 MB in all."),
                ("voice", "Add a voice memo", "Choose a recording", "audio",

                 "A meeting goes to AssemblyAI. Otherwise it is a note from you, transcribed on hub-node. Up to 300 MB.")):
            with self.subTest(ident):
                self.assertIn(f'<button type="button" class="icon-btn" data-open="d-{ident}" aria-haspopup="dialog" '
                              f'aria-label="{label}" title="{label}">' + ("Add" if ident == "images" else "Talk"), composer)
                body = form.split(f'id="d-{ident}"', 1)[1].split("</dialog>", 1)[0]
                [(target, text)] = re.findall(r'<label class="pickbtn" for="([^"]+)"[^>]*>(.*?)</label>', body)
                self.assertEqual(text, button)
                [picker] = re.findall(r'<input [^>]*type="file"[^>]*>', body)
                self.assertIn(f'id="{target}" class="sr"', picker)
                self.assertIn(f'name="{field}"', picker)
                self.assertEqual(re.findall(r'<p class="fhint"[^>]*>(.*?)</p>', body), [hint])


                self.assertEqual(re.findall(r'role="button"', body), ['role="button"'])
                self.assertIn(f'<label class="pickbtn" for="{target}" role="button" tabindex="0">', body)
                self.assertIn('aria-hidden="true" tabindex="-1"', picker)

                self.assertIn('<p class="derr" role="alert" hidden></p>', body)
        self.assertIn('multiple', form.split('id="d-images"', 1)[1].split("</dialog>", 1)[0])
        self.assertNotIn("speakers", form)
        self.assertNotIn("Just me", form)

    def test_a_posted_kind_is_ignored(self):
        status, j = self.post("/note", {"token": self.token(), "kind": "exec", "text": "Remind me tomorrow"})
        self.assertEqual((status, j["ok"]), (200, True))
        self.assertIn("reminder · due", j["status"])

    def test_old_kinds_still_show(self):
        for i, kind in enumerate(portal.KINDS):
            n = {"nonce": f"{i}" * 24, "file": f"2026-11-01-owner-x-{i}.md", "created": "2026-11-01T00:00:00Z",
                 "kind": kind, "due": None, "for": None, "title": f"old {kind}", "text": "t"}
            with open(self.cfg.state / "notes.jsonl", "a") as fh:
                fh.write(portal.json.dumps(n) + "\n")
            (self.hq / "INBOX" / n["file"]).write_text("---\ntitle: x\n---\nt\n")
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        page = self.page()
        for kind in portal.KINDS:
            self.assertIn(f"old {kind}", page)
            self.assertIn(f"{kind} · ", page)

    def test_follow_up_asks_when_then_sets_the_date(self):
        status, j = self.post("/note", {"token": self.token(), "text": "Remind me to call the <bank>"})
        nonce = j["nonce"]
        with unittest.mock.patch.object(portal.time, "time", return_value=SUN):
            page = self.page()
        self.assertIn('<section id="when" class="due when"', page)
        self.assertLess(page.index('id="when"'), page.index('id="note"'))
        self.assertIn('<span class="utitle">Remind me to call the &lt;bank&gt;</span>', page)
        self.assertIn('name="to" value="2026-11-30" min="2026-11-29"', page)
        self.assertIn('name="do" value="when">Remind me</button>', page)
        self.assertIn('name="do" value="none" class="secondary">Not a reminder</button>', page)
        with unittest.mock.patch.object(portal.time, "time", return_value=SUN):
            status, j = self.post("/reminder", {"token": self.token(), "id": nonce, "do": "when", "to": "2026-11-28"})
            self.assertEqual(status, 400)
            fields = {"token": self.token(), "id": nonce, "do": "when", "to": "2026-12-02"}
            status, j = self.post("/reminder", fields)
            self.assertEqual((status, j["kind"]), (200, "reminder"))
            self.assertIn("Reminder set for Wed Dec 2: Remind me to call the &lt;bank&gt;", j["toast"])
            self.assertEqual(self.post("/reminder", fields)[1]["again"], True)
            self.assertEqual(self.post("/reminder", dict(fields, token=self.token()))[0], 409)
            self.assertNotIn('id="when"', self.page())
        taps = desk.read_jsonl(self.cfg.state / "reminders.jsonl")
        self.assertEqual([(t["type"], t["note"], t["due"], t["to"]) for t in taps], [("when", nonce, None, "2026-12-02")])
        notes = desk.read_jsonl(self.cfg.state / "notes.jsonl")
        self.assertEqual([r["due"] for r in desk.due_reminders(notes, taps, "2026-12-02")], ["2026-12-02"])

    def test_not_a_reminder(self):
        _, j = self.post("/note", {"token": self.token(), "text": "Remind me about the clients email"})
        status, j = self.post("/reminder", {"token": self.token(), "id": j["nonce"], "do": "none"})
        self.assertEqual(status, 200)
        self.assertIn("Kept as a note", j["toast"])
        self.assertNotIn('id="when"', self.page())
        taps = desk.read_jsonl(self.cfg.state / "reminders.jsonl")
        self.assertEqual(desk.due_reminders(desk.read_jsonl(self.cfg.state / "notes.jsonl"), taps, "2027-01-01"), [])


if __name__ == "__main__":
    unittest.main()
