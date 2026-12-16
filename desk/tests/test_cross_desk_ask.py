import json
import os
from unittest.mock import patch

from test_desk import HERE, NOW, TmpCase, call, desk


class CrossDeskAsk(TmpCase):
    def setUp(self):
        super().setUp()
        self.source = self.tmp / "life"
        self.target = self.tmp / "work" / "calendar"
        for path, space, name in ((self.source, "Life", "Home"), (self.target, "Work Lab", "Calendar")):
            self.assertEqual(call("init", str(path), "--space", space, "--title", name)[0], 0)
        with (self.target / "DESK.md").open("a") as file:
            file.write("\n## Repositories\n\n| Name | GitHub |\n|---|---|\n| Calendar | sample-co/planner |\n")

        description = self.target / "DESK.md"
        description.write_text(description.read_text().replace("repos: []\n", "repos:\n  - sample-co/planner\n", 1))
        self.registry = self.tmp / "desks" / "hq" / "desks.json"
        self.entries = [{"path": str(path), "machine": "hub-node"} for path in (self.source, self.target)]
        self.write_registry()
        self.cd(self.source)
        os.environ["HC_TERMINAL_ID"] = "t35"

    def write_registry(self):
        desk.write_json(self.registry, {"desks": self.entries})

    def ask(self, *args, text="Calendar release options?\nSee sample-co/planner#149."):
        return call("ask", "--key", "release-options", "--kind", "decision", *args, stdin=text)

    def test_named_desk_owns_the_ask_and_its_portal_answer(self):
        code, _, err = self.ask("--desk", "Work Lab/Calendar")
        self.assertEqual(code, 0, err)
        path = self.target / "ASKS" / "release-options.json"
        ask = json.loads(path.read_text())
        self.assertEqual(ask["desk"], str(self.target))
        self.assertEqual(ask["asked_by"]["label"], "Life / t35 (hub-node/t35)")
        self.assertFalse((self.source / "ASKS" / path.name).exists())
        answer = dict(id="a" * 24, key=ask["key"], asked_at=ask["asked_at"], answer="Use the Monday slot.",
                      answered_at=desk.iso(NOW), by="owner", via="portal")
        with patch.object(desk, "terminal_live", return_value=True):
            desk.apply_answer(self.target, answer, NOW + 1000)
        self.assertTrue((self.target / "ANSWERS" / ("a" * 24 + ".json")).is_file())
        self.assertEqual(json.loads(path.read_text())["state"], "closed")

    def test_answer_in_one_desk_preserves_the_other_desks_needs_owner_key(self):
        self.assertEqual(call("ask", "--key", "local-choice", "--kind", "decision",
                              stdin="Local choice?\nThe date moved.")[0], 0)
        self.assertEqual(self.ask("--desk", str(self.target))[0], 0)
        labels = self.tmp / "hc-world" / "labels.json"
        self.assertEqual(json.loads(labels.read_text())["t35"]["needs-owner"],
                         "local-choice,release-options")
        path = self.target / "ASKS" / "release-options.json"
        ask = json.loads(path.read_text())
        answer = dict(id="b" * 24, key=ask["key"], asked_at=ask["asked_at"], answer="Use the Monday slot.",
                      answered_at=desk.iso(NOW), by="owner", via="portal")
        with patch.object(desk, "terminal_live", return_value=True):
            desk.apply_answer(self.target, answer, NOW + 1000)
        self.assertEqual(json.loads(labels.read_text())["t35"]["needs-owner"], "local-choice")

    def test_other_desk_repo_in_prose_and_blocks_is_refused(self):
        for flags, question in (
            ((), "Calendar release options?\nSee https://github.com/sample-co/planner/pull/149."),
            ((), "Calendar release options?\nSee planner #149."),
            ((), "Calendar release options?\nSee planner PR #149."),
            (("--priority", "2", "--blocks", "Release sample-co/planner#149"),
             "Calendar release options?\nThe release is ready."),
        ):
            with self.subTest(question=question, flags=flags):
                code, _, err = self.ask(*flags, text=question)
                self.assertEqual(code, 2)
                self.assertIn(f"--desk {self.target}", err)

    def test_bare_pr_action_does_not_name_a_repo(self):
        self.entries[1]["repos"] = ["sample-co/update"]
        self.write_registry()
        code, _, err = self.ask(text="Update PR #149?\nThe current description is out of date.")
        self.assertEqual((code, err), (0, ""))

    def test_explicit_empty_registry_repo_list_overrides_old_table(self):
        self.entries[1]["repos"] = []
        self.write_registry()
        code, _, err = self.ask()
        self.assertEqual(code, 0, err)
        self.assertIn("warning", err)

    def test_off_host_filing_records_the_original_machine(self):
        self.entries[1]["machine"] = "lab-node"
        self.write_registry()
        with patch.object(desk, "REMOTE_DESK", str(HERE.parent / "desk.py")):
            code, _, err = self.ask("--desk", "work/calendar", text="Calendar release options?\nThe date moved.")
        self.assertEqual(code, 0, err)
        ask = json.loads((self.target / "ASKS" / "release-options.json").read_text())
        self.assertEqual(ask["asked_by"], {"label": "Life / t35 (hub-node/t35)", "machine": "hub-node", "terminal": "t35"})
        self.assertIs(ask["cross_desk"], True)
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        self.assertEqual(json.loads(labels["hub-node/t35"]["needs-owner-hosts"]),
                         [["lab-node", str(self.target), ask["key"], ask["asked_at_ms"]]])

    def test_stale_claim_is_refused_but_a_real_question_is_allowed(self):
        old = self.source / "ASKS" / "merge-path-five.json"
        desk.write_json(old, {"key": "merge-path-five", "state": "closed", "closed_at": desk.iso(NOW),
                              "answer": "A", "desk": str(self.source)})
        for text in ("merge-path-five still has no answer", "Ask `merge-path-five` is open"):
            code, _, err = call("ask", "--key", "report", "--fyi", stdin=text)
            self.assertEqual(code, 2)
            self.assertIn(f"already answered at {desk.iso(NOW)}", err)
        self.assertEqual(call("ask", "--key", "report", "--kind", "decision",
                              stdin="Is merge-path-five open?\nThe release notes are unclear.")[0], 0)
        self.assertEqual(call("ask", "--key", "report", "--kind", "decision",
                              stdin="Do the logs show that merge-path-five is still open today?\nThe release notes are unclear.")[0], 0)


class MacListing(TmpCase):
    def test_off_hq_lists_only_this_desks_requests_and_never_silently_fails(self):
        source = self.tmp / "calendar"
        hq = self.tmp / "hq"
        self.assertEqual(call("init", str(source), "--space", "Work", "--title", "Calendar")[0], 0)
        self.cd(source)
        os.environ["DESK_MACHINE"] = "lab-node"
        now = desk.now_ms()
        requests = (
            ("own", source, "open", {}),
            ("done", source, "done", {"result": {"status": "done", "rev": 1, "external": True,
                                                "by": "HQ", "summary": "Already filed"}}),
            ("withdrawn", source, "withdrawn", {"withdrawn": {
                "by": "HQ", "at": desk.iso(now), "at_ms": now, "reason": "No longer needed",
                "was": "open", "superseded_by": desk.mac_id("other"),
            }}),
            ("stale", source, "stale", {}),
            ("other", self.tmp / "other", "open", {}),
        )
        for suffix, origin, status, fields in requests:
            rid = desk.mac_id(suffix)
            desk.write_json(desk.mac_requests(hq) / f"{rid}.json",
                            {"id": rid, "rev": 1, "status": status, "kind": "research",
                             "from": {"label": suffix, "machine": "lab-node", "desk": str(origin)},
                             "title": f"{suffix} request", **fields})
        code, out, err = call("mac", "ls", "--hq", str(hq))
        self.assertEqual(code, 0, err)
        self.assertIn("inbox is on hub-node", out)
        self.assertIn("own request", out)
        self.assertNotIn("done request", out)
        self.assertNotIn("other request", out)
        self.assertIn("No longer needed; superseded by", out)
        self.assertIn("never reached the Mac", out)
        self.assertNotIn("not filed yet", out)
        self.assertIn("warning: stale: Mac result overdue", out)
        all_requests = call("mac", "ls", "--hq", str(hq), "--all")[1]
        self.assertIn("done request; completed outside the queue by HQ: Already filed", all_requests)
        self.assertIn("No open Mac requests", call("mac", "ls", "--hq", str(self.tmp / "empty"))[1])
        (self.tmp / "hc-world" / "unreachable").write_text("hub-node\n")
        code, out, _ = call("mac", "ls", "--hq", str(hq))
        self.assertEqual(code, 1)
        self.assertIn("Could not read", out)
