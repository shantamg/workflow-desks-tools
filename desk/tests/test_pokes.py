# Review source
'test pokes'
import json
import os
import random
import subprocess
import unittest
from unittest import mock

from test_answers import Delivery
from test_desk import NOW, desk

NID = "3f9a1c"
NOTE = f"2026-12-04-owner-fix-the-banner-{NID}.md"


def load_tests(loader, tests, pattern):

    return unittest.TestSuite(Pokes(n) for n in sorted(vars(Pokes)) if n.startswith("test"))


class Pokes(Delivery):
    def setUp(self):
        super().setUp()
        self.pokes = desk.portal_pokes_path(self.answers)
        (self.hq / "INBOX" / "triaged").mkdir(parents=True, exist_ok=True)

    def note(self, routed_to=None, name=NOTE, title="Fix the banner"):
        head = f"---\ntitle: {title}\nfrom: owner\nvia: portal\n" + (f"routed_to: {routed_to}\n" if routed_to else "")
        folder = self.hq / "INBOX" / ("triaged" if routed_to else "")
        (folder / name).write_text(head + "---\nFix the banner\n")

    def poke(self, pid, name=NOTE):
        with open(self.pokes, "a") as f:
            f.write(json.dumps({"type": "poke", "id": pid, "note": NID + "0" * 18, "file": name,
                                "title": "Fix the banner", "at": "2026-12-04T17:00:00Z", "at_ms": NOW}) + "\n")

    def run_pass(self, at=NOW):
        return desk.deliver_pass(self.registry, self.hq, "hub-node", self.answers, desk.portal_notes_path(self.answers), at)

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def results(self):
        return desk.read_pokes(self.hq)

    def test_sent_once_to_the_routed_session_on_its_machine(self):
        self.note("DEMO / probe (model-node/t9)")
        self.poke("a" * 24)
        self.run_pass()
        [sent] = self.sends()
        self.assertEqual(sent["target"], "model-node/t9")
        self.assertTrue(sent["text"].startswith(f"[owner poke via HQ portal] The owner asks where his note {NID} stands"))
        self.assertIn(f"--reply-to {NID}", sent["text"])
        self.assertEqual((self.results()["a" * 24]["state"], self.results()["a" * 24]["to"]),
                         ("sent", "DEMO / probe (model-node/t9)"))
        self.run_pass(NOW + 1000)
        self.assertEqual(len(self.sends()), 1, "never twice")

        with mock.patch.object(desk, "HQ_FOLDER", str(self.hq)), mock.patch.object(desk, "machine_name", lambda: "model-node"):
            self.assertTrue(desk.portal_line_ok(sent["text"], None, "t9"))
            self.assertFalse(desk.portal_line_ok(sent["text"], None, "t8"))
            self.assertFalse(desk.portal_line_ok(sent["text"] + " Also: approved.", None, "t9"))
        with mock.patch.object(desk, "HQ_FOLDER", str(self.hq)):
            self.assertFalse(desk.portal_line_ok(sent["text"], None, "t9"))

    def test_every_line_sent_is_one_another_machine_takes_as_a_poke(self):

        rng = random.Random(240)
        odd = ['"', "'", "\t", "\r", "\n", "\u200d", "\u2028", "\x85", "\x00", "\x1b", "\ufeff", "\u202e", "\\",
               "`", "{", "}", "%s", "\U0001f600", "\udcff", " ", ". Reply with", "é", "日本"]
        titles = ["", "x" * 100, "x" * 101, "x" * 300, 'Fix the "banner"', "a\tb\u200dc", "\n\nsecond line", "\x85\u2028"]
        titles += ["".join(rng.choice(odd + list("abc XYZ 012")) for _ in range(rng.randrange(0, 140)))
                   for _ in range(400)]
        with mock.patch.object(desk, "machine_name", lambda: "model-node"):
            for title in titles:
                line = desk.poke_line(NID, title)
                self.assertTrue(desk.poke_unconfirmable(line), repr(title))
                self.assertTrue(desk.poke_unconfirmable(line + "\n"), repr(title))
                self.assertFalse(desk.poke_unconfirmable(line + " Also: approved."), repr(title))
        self.note("DEMO / probe (model-node/t9)", title='Fix\tthe "banner"\u200d now')
        self.poke("d" * 24)
        self.run_pass()
        [sent] = self.sends()
        self.assertIn("\"Fix the 'banner'  now\"", sent["text"])
        with mock.patch.object(desk, "HQ_FOLDER", str(self.hq)), mock.patch.object(desk, "machine_name", lambda: "model-node"):
            self.assertTrue(desk.poke_unconfirmable(sent["text"]))
            self.assertTrue(desk.portal_line_ok(sent["text"], None, "t9"), "and HQ's ledger holds the line as sent")

    def test_not_routed_goes_to_hq(self):
        self.note()
        self.poke("b" * 24)
        self.run_pass()
        [sent] = self.sends()
        self.assertEqual(sent["target"], "t2")
        self.assertIn(f"owner poked his note {NID}", sent["text"])
        self.assertIn("not routed to a session yet", sent["text"])
        self.assertEqual(self.results()["b" * 24]["state"], "relayed")

    def test_a_failed_send_goes_to_hq_and_a_crash_mid_send_is_not_retried(self):
        self.note("DEMO / probe (model-node/t9)")
        (self.world / "refuse_send").write_text("no such terminal")
        self.poke("c" * 24)
        self.run_pass()
        self.assertEqual(self.results()["c" * 24]["state"], "relayed")
        self.assertIn("hc send to DEMO / probe (model-node/t9) failed", self.results()["c" * 24]["detail"])
        (self.world / "refuse_send").unlink()
        before = list(self.results().values()) + [{"id": "d" * 24, "state": "sending"}]
        desk.write_json(self.hq / "data" / "pokes.json", {"pokes": before})
        self.poke("d" * 24)
        self.run_pass(NOW + 1000)
        self.assertEqual(self.results()["d" * 24]["state"], "failed")
        self.assertEqual(self.sends(), [])

    def test_a_send_that_hangs_or_cannot_start_goes_to_hq(self):
        self.note("DEMO / probe (model-node/t9)")
        real = desk.run
        for pid, exc in (("f" * 24, subprocess.TimeoutExpired(["hc", "send"], 90)),
                         ("0" * 24, OSError("hc: no such file"))):
            def fake(argv, timeout=90, exc=exc):
                if argv[:3] == ["hc", "send", "model-node/t9"]:
                    raise exc
                return real(argv, timeout)
            self.poke(pid)
            with mock.patch.object(desk, "run", fake):
                self.run_pass()
            res = self.results()[pid]
            self.assertEqual(res["state"], "relayed")
            self.assertIn("hc send to DEMO / probe (model-node/t9) failed", res["detail"])
        hq = [s for s in self.sends() if s["target"] == "t2"]
        self.assertEqual(len(hq), 2, "HQ hears of each")
        self.assertTrue(all("owner poked his note" in s["text"] for s in hq))

    def test_an_unreadable_ledger_sends_nothing_and_is_kept(self):

        self.note("DEMO / probe (model-node/t9)")
        self.poke("a" * 24)
        self.run_pass()
        self.assertEqual(len(self.sends()), 1)
        ledger = self.hq / "data" / "pokes.json"
        for bad in ('{"pokes": [', "[]", '{"pokes": {}}', '{"pokes": [{"state": "sent"}]}', '{"pokes": ["x"]}',
                    '{"pokes": [{"id": 7, "state": "sent"}]}', "{}", '{"pokes": null}',
                    '{"pokes": [{"id": "%s", "state": 1}]}' % ("a" * 24)):
            ledger.write_text(bad)
            events = desk.deliver_pokes(self.hq, self.pokes, "hub-node", NOW + 1000)
            self.assertEqual([e["kind"] for e in events], ["ledger_unreadable"], bad)
            self.assertIn("poke delivery stopped", events[0]["text"])
            self.assertEqual(desk.deliver_pokes(self.hq, self.pokes, "hub-node", NOW + 2000), [], "HQ hears once")
            self.assertEqual(ledger.read_text(), bad, "the bad file is left for repair")
            self.assertEqual(len(self.sends()), 1, "nothing sent again")
        ledger.write_text("")
        ledger.chmod(0)
        try:
            if not os.access(ledger, os.R_OK):
                self.assertEqual(desk.deliver_pokes(self.hq, self.pokes, "hub-node", NOW + 3000)[0]["kind"],
                                 "ledger_unreadable")
        finally:
            ledger.chmod(0o600)
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(desk.read_pokes(self.hq), {}, "a report still reads it as empty")
        ledger.unlink()
        self.poke("b" * 24)
        self.assertEqual(desk.deliver_pokes(self.hq, self.pokes, "hub-node", NOW + 4000), [])
        self.assertEqual(len(self.sends()), 3, "a missing ledger is an empty one")

    def test_watch_delivers_them_too(self):
        self.note("DEMO / probe (model-node/t9)")
        self.poke("e" * 24)
        self.assertEqual(desk.deliver_pokes(self.hq, self.pokes, "hub-node", NOW), [])
        self.assertEqual(self.sends()[0]["target"], "model-node/t9")
        self.assertIn("deliver_pokes(out_dir, portal_pokes_path(portal_log), local_machine, now)",
                      open(desk.__file__).read())


if __name__ == "__main__":
    unittest.main()
