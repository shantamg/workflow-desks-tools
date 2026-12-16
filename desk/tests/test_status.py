# Review source
'test status'
import contextlib
import errno
import io
import json
import os
import random
import re
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_desk import FIX, HERE, NOW, IsolatedCase, TmpCase, call, desk

MIN = 60_000
HOSTILE = [
    "## Now", "## Next", "## Notes", "# Second title", "### Ready to publish", "### bad:name!", "#### deep",
    "```", "```sh", "| a | b |", "| --- | --- |", "> quoted", "---", "===", "-", "*", "1. numbered", "2) also",
    "- plain item", "* star item", "+ plus item", "- item ends ^abc", "- twin ^abc", "- ^orphan", "para ^k1",
    "- Ask `pick-db` from A / b (m/t1): Q?", "- Ask `other` later", "  indented continuation", "\tTabbed line",
    "    - nested bullet", "plain paragraph", "Keep this current.", desk.STATUS_HEADER, desk.OLD_STATUS_HEADER,
    "", "", "- [link](https://example.invalid/a?b=c#d) (source: x)", "- line\u2028separator", "- emoji \u2713 ok",
    "<!-- comment -->", "- ## heading inside an item", "  ```", "- `code` and **bold** ^Z9", "### " + desk.HELD,
]


def problems_of(text):
    return desk.status_problems(text) + desk.status_form_problems(text)


class Model(IsolatedCase):
    def test_what_has_no_place_is_held_in_the_nearest_section_word_for_word(self):
        old = ("# Status: A / b\n\nintro\n\n| t | u |\n\n## Now\n\n- one\n\n```\n## Next\ninside\n```\n\n"
               "## Scratchpad\n\n- stray\nloose text\n\n#### deep\n\n## Next\n\n- two\n# Second title\n> quote\n")
        new = desk.status_canonical(old)
        self.assertEqual(desk.status_content(new), desk.status_content(old))
        st = desk.parse_status(new)
        held_now = [i.text for i in st.group("Now", desk.HELD)]
        self.assertEqual(held_now, ["| t | u |", "```", "## Next", "inside", "```", "## Scratchpad", "stray",
                                    "loose text", "#### deep"])
        self.assertEqual([i.text for i in st.group("Next", desk.HELD)], ["# Second title", "> quote"])
        self.assertEqual([i.text for i in st.group("Next")], ["two"])
        self.assertEqual(desk.status_problems(new), [])
        self.assertIn(f"11 lines under '### {desk.HELD}'", desk.status_form_problems(new)[0])
        self.assertEqual(desk.status_canonical(new), new)

    def test_duplicate_and_disordered_sections_come_out_once_in_order(self):
        old = "## Next\n\n- n1\n\n## Now\n\n- a\n\n## Next\n\n- n2\n"
        new = desk.status_canonical(old)
        self.assertEqual(problems_of(new), [])
        self.assertEqual([i.text for i in desk.parse_status(new).group("Next")], ["n1", "n2"])
        self.assertEqual(desk.status_content(new), desk.status_content(old))

    def test_any_soup_of_lines_migrates_without_loss_and_settles_in_one_pass(self):
        rng = random.Random(20261204)
        for n in range(400):
            old = "\n".join(rng.choice(HOSTILE) for _ in range(rng.randint(0, 30))) + rng.choice(["", "\n"])
            with self.subTest(n=n, text=old):
                new = desk.status_canonical(old)
                self.assertEqual(desk.status_content(new), desk.status_content(old))
                self.assertEqual(desk.status_canonical(new), new)
                self.assertEqual(desk.status_problems(new), [])
                self.assertEqual([p for p in desk.status_form_problems(new) if "not in the form" in p], [])
                ids = [e[4].id for e in desk.parse_status(new).entries() if e[4].kind != "ask"]
                self.assertEqual(len(ids), len(set(ids)))

    def test_an_id_is_stable_for_the_same_text_and_grows_only_on_a_clash(self):
        first = desk.auto_id("same text", set())
        self.assertEqual(first, desk.auto_id("same text", set()))
        self.assertRegex(first, r"^[a-z2-7]{4}$")
        longer = desk.auto_id("same text", {first})
        self.assertTrue(longer.startswith(first) and len(longer) == 5)


class Commands(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch" / "try"
        call("init", str(self.d), "--space", "Scratch", "--title", "try")
        self.cd(self.d)
        self.status = self.d / "STATUS.md"

    def st(self):
        return desk.parse_status(self.status.read_text())

    def texts(self, section, sub=None):
        return [i.text for i in self.st().group(section, sub)]

    def ok(self, *argv, stdin=""):
        code, out, err = call("status", *argv, stdin=stdin)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(call("check", str(self.d))[0], 0, self.status.read_text())
        return out

    def refused(self, *argv, stdin=""):
        before = self.status.read_bytes()
        code, out, err = call("status", *argv, stdin=stdin)
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(self.status.read_bytes(), before)
        return err

    def test_add_writes_one_line_with_its_id_and_twice_is_once(self):
        out = self.ok("add", "--section", "Now", "Gateway live at 8d52c288 (source: `gh pr view`)")
        (item,) = self.st().group("Now")
        self.assertEqual(out, f"added `{item.id}` under Now: Gateway live at 8d52c288 (source: `gh pr view`)\n")
        self.assertIn(f"\n- Gateway live at 8d52c288 (source: `gh pr view`) ^{item.id}\n", self.status.read_text())
        before = self.status.read_bytes()
        self.assertIn("already there", self.ok("add", "--section", "now", "Gateway live at 8d52c288 (source: `gh pr view`)"))
        self.assertEqual(self.status.read_bytes(), before)

    def test_add_with_an_id_is_idempotent_and_never_overwrites_another_line(self):
        self.ok("add", "--section", "Next", "--id", "fix-ci", "Fix CI")
        self.assertIn("already there: `fix-ci`", self.ok("add", "--section", "Next", "--id", "fix-ci", "Fix CI"))
        self.assertIn("the id `fix-ci` is taken", self.refused("add", "--section", "Now", "--id", "fix-ci", "Other"))
        self.assertIn("--id is 1-40 characters", self.refused("add", "--section", "Now", "--id", "Bad Id", "x"))
        self.assertEqual(self.texts("Next"), ["Fix CI"])

    def test_text_comes_from_stdin_and_more_lines_stay_inside_the_item(self):
        self.ok("add", "--section", "Next", "--id", "plan", stdin="Plan the release\n- step one\n## Now\n\n# Title\n")
        text = self.status.read_text()
        self.assertIn("- Plan the release ^plan\n  - step one\n  ## Now\n  # Title\n", text)
        self.assertEqual(self.texts("Now"), [])
        self.assertEqual([n for n, _ in desk.parse_sections(text)], desk.STATUS_SECTIONS)
        self.ok("add", "--section", "Next", "-", stdin="from a dash\n")
        self.assertEqual(self.texts("Next"), ["Plan the release", "from a dash"])

    def test_top_puts_a_line_first_and_now_is_add_to_now(self):
        self.ok("add", "--section", "Next", "second")
        self.ok("add", "--section", "Next", "--top", "first")
        self.assertEqual(self.texts("Next"), ["first", "second"])
        self.ok("now", "Deploying 1.2 (source: release log)")
        self.assertEqual(self.texts("Now"), ["Deploying 1.2 (source: release log)"])

    def test_hostile_text_is_refused_and_nothing_is_written(self):
        add = ("add", "--section", "Now")
        self.assertIn("is empty", self.refused(*add, ""))
        self.assertIn("is empty", self.refused(*add, " \n\n"))
        self.assertIn("is empty", self.refused(*add, stdin=""))
        for bad in ("tab\there", "bell\x07", "nul\x00", "line\u2028sep", "para\u2029sep", "cr\rhere", "esc\x1b[31m",
                    "next\x85line"):
            self.assertIn("control character", self.refused(*add, bad), repr(bad))
        self.assertIn("must not end with ` ^word`", self.refused(*add, "sneaks an id ^abc"))
        self.assertIn("code fence", self.refused(*add, stdin="first\n```\nrm -rf\n```\n"))
        self.assertIn("unknown section 'Done'", self.refused("add", "--section", "Done", "x"))
        self.assertIn("unknown section ''", self.refused("add", "--section", "", "x"))
        self.assertIn("written by `desk ask`",
                      self.refused("add", "--section", "Waiting on owner", "Ask `fake` from me: approve?"))
        self.assertIn("a note is a plain sentence", self.refused("add", "--section", "Notes", "# A new title"))
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_text_that_looks_like_structure_is_stored_as_an_ordinary_line(self):
        for text in ("## Now", "### Sub", "| a | b |", "> quote", "---", "1. first", "<!-- x -->", "* star"):
            self.ok("add", "--section", "Open questions", stdin=text + "\n")
        self.assertEqual(self.texts("Open questions"),
                         ["## Now", "### Sub", "| a | b |", "> quote", "---", "1. first", "<!-- x -->", "* star"])
        self.assertEqual([n for n, _ in desk.parse_sections(self.status.read_text())], desk.STATUS_SECTIONS)
        long = "word " * 3000
        self.ok("add", "--section", "Now", long)
        self.assertEqual(self.texts("Now"), [long.strip()])

    def test_done_moves_the_line_to_closed_with_the_utc_date_and_a_note(self):
        self.ok("add", "--section", "Live sessions", "--id", "check-t9", "Scratch / check (hub-node/t9): worker")
        out = self.ok("done", "check-t9", "--note", "read-only check; results under Now")
        today = desk.iso(desk.now_ms())[:10]
        self.assertEqual(out, f"moved `check-t9` from Live sessions to Closed this week, done {today}\n")
        self.assertEqual(self.texts("Live sessions"), [])
        self.assertEqual(self.texts("Closed this week"),
                         [f"Scratch / check (hub-node/t9): worker (done {today}: read-only check; results under Now)"])
        before = self.status.read_bytes()
        self.assertIn("already under Closed this week", self.ok("done", "check-t9", "--note", "again"))
        self.assertEqual(self.status.read_bytes(), before)
        self.assertIn("--note is one line", self.refused("done", "check-t9", "--note", "a\nb"))

    def test_move_edit_and_drop_work_by_id(self):
        self.ok("add", "--section", "Next", "--id", "a", "first")
        self.ok("add", "--section", "Next", "--id", "b", "second")
        self.assertEqual(self.ok("move", "a", "--section", "open"), "moved `a` from Next to Open questions\n")
        self.assertIn("already under Open questions", self.ok("move", "a", "--section", "Open questions"))
        self.ok("edit", "b", "second, corrected (source: t35 transcript)")
        self.assertIn("already reads that", self.ok("edit", "b", "second, corrected (source: t35 transcript)"))
        self.assertEqual(self.st().find("b")[4].text, "second, corrected (source: t35 transcript)")
        self.assertIn("dropped `a` from Open questions", self.ok("drop", "a", "--reason", "moot"))
        self.assertIsNone(self.st().find("a"))
        self.assertIn("already dropped", self.ok("drop", "a"))
        journal = [json.loads(l) for l in (self.d / desk.STATUS_JOURNAL).read_text().splitlines()]
        self.assertEqual([(j["cmd"], j["id"]) for j in journal],
                         [("add", "a"), ("add", "b"), ("move", "a"), ("edit", "b"), ("drop", "a")])
        self.assertEqual((journal[-1]["text"], journal[-1]["reason"], journal[3]["was"]), ("first", "moot", "second"))
        for argv in (("edit", "nope", "x"), ("done", "nope"), ("move", "nope", "--section", "Now"), ("drop", "nope")):
            self.assertIn("no line with the id `nope`", self.refused(*argv))
        self.assertIn("is empty", self.refused("edit", "b", ""))
        self.assertIn("control character", self.refused("edit", "b", "x\ty"))

    def test_ask_lines_belong_to_desk_ask(self):
        self.assertEqual(call("ask", "--kind", "decision", "--key", "pick-db", stdin="Postgres or SQLite?\nFor the store.\n")[0], 0)
        self.ok("add", "--section", "Waiting on owner", "Send the form to Jon (source: email)")
        text = self.status.read_text()
        self.assertIn("- Ask `pick-db` from (no terminal) on hub-node: Postgres or SQLite?\n", text)
        for argv in (("edit", "pick-db", "x"), ("drop", "pick-db"), ("done", "pick-db"),
                     ("move", "pick-db", "--section", "Now")):
            self.assertIn("`pick-db` is an ask", self.refused(*argv))
        self.assertIn("[ask, `desk ask`] Ask `pick-db`", self.ok("show", "--section", "waiting"))
        self.assertEqual(call("ask", "--withdraw", "pick-db", "--reason", "test")[0], 0)
        self.assertEqual(self.texts("Waiting on owner"), ["Send the form to Jon (source: email)"])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_a_declared_sub_list_takes_lines_and_free_headings_do_not_exist(self):
        out = self.ok("sublist", "--section", "Now", "Ready to publish")
        self.assertIn('--section "Now/Ready to publish"', out)
        self.assertIn("already has the sub-list", self.ok("sublist", "--section", "now", "ready to publish"))
        self.ok("add", "--section", "Now/ready to publish", "--id", "pr1", "demo-interface at ba3398b, draft PR 1")
        self.ok("add", "--section", "Now", "plain now line")
        self.assertIn("\n## Now\n\n- plain now line ^", self.status.read_text())
        self.assertIn("\n### Ready to publish\n\n- demo-interface at ba3398b, draft PR 1 ^pr1\n", self.status.read_text())
        self.assertIn("has no sub-list 'nope'", self.refused("add", "--section", "Now/nope", "x"))
        self.assertIn("still has lines", self.refused("sublist", "--section", "Now", "Ready to publish", "--remove"))
        self.assertIn("a sub-list name is", self.refused("sublist", "--section", "Now", "bad:name"))
        self.assertIn(desk.HELD, self.refused("sublist", "--section", "Now", desk.HELD))
        self.assertIn("notes have no sub-lists", self.refused("sublist", "--section", "Notes", "x"))
        for name in ("Two", "Three"):
            self.ok("sublist", "--section", "Now", name)
        self.assertIn("already has 3 sub-lists", self.refused("sublist", "--section", "Now", "Four"))
        self.ok("move", "pr1", "--section", "Closed")
        self.assertIn("removed the sub-list", self.ok("sublist", "--section", "Now", "Ready to publish", "--remove"))
        self.assertNotIn("### Ready to publish", self.status.read_text())

    def test_notes_are_the_paragraphs_under_the_title(self):
        self.ok("add", "--section", "Notes", "--id", "wd", '"WD" is ~/Software/demo-workspace.')
        self.assertIn(f'\n{desk.STATUS_HEADER}\n\n"WD" is ~/Software/demo-workspace. ^wd\n\n## Now\n',
                      self.status.read_text())
        self.ok("edit", "wd", '"WD" is the hub-node clone.')
        self.ok("drop", "wd")
        self.assertEqual(self.texts("Notes"), [])

    def test_show_lists_every_line_with_its_id(self):
        self.ok("add", "--section", "Now", "--id", "a", "x" * 300)
        out = self.ok("show")
        self.assertIn("## Now\n[a] " + "x" * 197 + "...\n", out)
        self.assertIn("[a] " + "x" * 300 + "\n", self.ok("show", "--full", "--section", "Now"))
        self.assertNotIn("## Next", self.ok("show", "--section", "Now"))

    def test_a_project_status_is_changed_the_same_way(self):
        proj = self.d / "projects" / "cleanup"
        proj.mkdir(parents=True)
        (proj / "BRIEF.md").write_text("brief\n")
        (proj / "STATUS.md").write_text(desk.status_md("Scratch", "cleanup"))
        self.ok("add", "--project", "cleanup", "--section", "Next", "--id", "plan", "PLAN.md")
        self.assertIn("- PLAN.md ^plan\n", (proj / "STATUS.md").read_text())
        self.assertEqual(self.texts("Next"), [])
        self.assertIn("has no projects/nope/STATUS.md", self.refused("add", "--project", "nope", "--section", "Now", "x"))
        (proj / "STATUS.md").write_text((proj / "STATUS.md").read_text() + "- typed by hand\n")
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("projects/cleanup/STATUS.md: not in the form `desk status` writes", out)

    def test_the_desk_can_be_named_from_anywhere(self):
        self.cd(self.tmp)
        self.assertIn("not inside a desk", call("status", "show")[2])
        self.assertEqual(call("status", "add", "--desk", str(self.d), "--section", "Now", "from afar")[0], 0)
        self.assertEqual(self.texts("Now"), ["from afar"])
        self.assertIn("is not a desk", call("status", "show", "--desk", str(self.tmp))[2])

    def test_a_hand_changed_file_fails_check_and_the_next_command_repairs_it_keeping_the_original(self):
        self.ok("add", "--section", "Now", "--id", "kept", "kept line")
        hand = self.status.read_text().replace("## Next\n", "## Next\n\n- typed by hand\n\n## Extra\n\nloose\n")
        self.status.write_text(hand)
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("unknown section '## Extra'", out)
        self.assertIn("not in the form `desk status` writes", out)
        self.assertIn("3 lines without an id", out)
        self.assertIn("this file is not yet in the form", call("status", "show")[1])
        code, out, _ = call("status", "add", "--section", "Now", "after the hand edit")
        self.assertEqual(code, 0)
        self.assertIn("original in STATUS.md.before-commands", out)
        self.assertEqual((self.d / "STATUS.md.before-commands").read_text(), hand)
        new = self.status.read_text()
        self.assertEqual(self.texts("Next"), ["typed by hand"])
        self.assertEqual([i.text for i in self.st().group("Next", desk.HELD)], ["## Extra", "loose"])
        self.assertEqual(desk.status_problems(new), [])
        self.assertIn("kept line ^kept", new)
        for item in self.st().group("Next", desk.HELD):
            self.assertEqual(call("status", "drop", item.id)[0], 0)
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertNotIn(desk.HELD, self.status.read_text())
        self.status.write_text(self.status.read_text() + "- second hand edit\n")
        call("status", "now", "again")
        copies = sorted(p.name for p in self.d.glob("STATUS.md.before-commands*"))
        self.assertEqual(len(copies), 2)

    def test_parallel_writers_all_land(self):
        env = dict(os.environ, DESK_ONLY_HC="/nonexistent/hc")
        procs = [subprocess.Popen([sys.executable, str(HERE.parent / "desk.py"), "status", "add", "--desk", str(self.d),
                                   "--section", "Now", f"line {n}"], env=env, stdout=subprocess.DEVNULL)
                 for n in range(12)]
        self.assertEqual([p.wait(60) for p in procs], [0] * 12)
        self.assertEqual(sorted(self.texts("Now")), sorted(f"line {n}" for n in range(12)))
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertEqual(list(self.d.glob(".STATUS.md.*.tmp")), [])


class WriteGuard(TmpCase):


    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "s4"
        call("init", str(self.d), "--space", "Product", "--title", "s4")
        (self.d / "projects" / "p1").mkdir(parents=True)
        (self.d / "projects" / "p1" / "STATUS.md").write_text(desk.status_md("Product", "p1"))
        (self.d / "history").mkdir()
        (self.d / "history" / "STATUS.md").write_text("old notes\n")

    def guard(self, tool, tool_input, cwd=None, tid=None):
        out = io.StringIO()
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.tmp),
                   "hook_event_name": "PreToolUse"}
        code = desk.guarded(desk.HOOKS["lead-guard"], io.StringIO(json.dumps(payload)), out,
                            {"HC_TERMINAL_ID": tid} if tid else {})
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else None

    def test_every_file_tool_is_denied_on_a_desk_status_with_the_command_to_use(self):
        status = str(self.d / "STATUS.md")
        patch = f"*** Begin Patch\n*** Update File: {status}\n@@\n-a\n+b\n*** End Patch\n"
        calls = [("Edit", {"file_path": status, "old_string": "a", "new_string": "b"}),
                 ("Write", {"file_path": status, "content": "x"}),
                 ("MultiEdit", {"file_path": status, "edits": []}),
                 ("NotebookEdit", {"notebook_path": status}),
                 ("apply_patch", {"command": patch}), ("apply_patch", patch), ("apply_patch", {"input": patch})]
        for tid in (None, "t6"):
            for tool, tool_input in calls:
                with self.subTest(tool=tool, tid=tid):
                    denied = self.guard(tool, tool_input, tid=tid)
                    self.assertEqual(denied["permissionDecision"], "deny")
                    reason = denied["permissionDecisionReason"]
                    self.assertIn(f"{Path(desk.__file__).resolve()} status add --section", reason)
                    self.assertIn("status done <id>", reason)
                    self.assertIn(f"--desk {self.d}", reason)
        self.assertIn(f"status-guard terminal=t6 tool=apply_patch denied={status}",
                      (desk.STATE_DIR / "hook.log").read_text())

    def test_the_binary_is_named_plainly_when_path_finds_it(self):
        installed = self.tmp / "bin" / "desk"
        installed.write_text(Path(desk.__file__).read_text())
        installed.chmod(0o755)
        real, desk.__file__ = desk.__file__, str(installed)
        try:
            reason = self.guard("Edit", {"file_path": str(self.d / "STATUS.md")})["permissionDecisionReason"]
        finally:
            desk.__file__ = real
        self.assertIn("`desk status add --section", reason)

    def test_relative_paths_links_and_project_files_are_caught(self):
        self.assertEqual(self.guard("Edit", {"file_path": "STATUS.md"}, cwd=self.d)["permissionDecision"], "deny")
        self.assertEqual(self.guard("apply_patch", {"command": "*** Update File: ./STATUS.md\n"}, cwd=self.d)
                         ["permissionDecision"], "deny")
        self.assertEqual(self.guard("apply_patch", {"command": "*** Update File: notes.md\n*** Move to: STATUS.md\n"},
                                    cwd=self.d)["permissionDecision"], "deny")
        link = self.tmp / "alias.md"
        link.symlink_to(self.d / "STATUS.md")
        self.assertEqual(self.guard("Write", {"file_path": str(link)})["permissionDecision"], "deny")
        reason = self.guard("Write", {"file_path": str(self.d / "projects" / "p1" / "STATUS.md")})
        self.assertIn("status --project p1 add", reason["permissionDecisionReason"])

    def test_other_files_inside_the_desk_warn_without_denial(self):
        for path in (self.d / "history" / "STATUS.md", self.d / "DESK.md", self.d / "ROUTES.md",
                     self.d / "STATUS.md.before-commands", self.d / "notes" / "STATUS.md.txt"):
            with self.subTest(path=path):
                result = self.guard("Write", {"file_path": str(path)})
                self.assertNotIn("permissionDecision", result)
                self.assertIn("Desk-folder warning", result["additionalContext"])
        for path in (self.tmp / "repo" / "STATUS.md", self.tmp / "nowhere" / "STATUS.md"):
            self.assertIsNone(self.guard("Write", {"file_path": str(path)}))

    def test_bash_status_write_warns_an_outsider_but_denies_a_lead(self):
        inp = {"command": f"echo x >> {self.d}/STATUS.md"}
        result = self.guard("Bash", inp)
        self.assertNotIn("permissionDecision", result)
        self.assertIn("Desk-folder warning", result["additionalContext"])
        labels = {"t5": {"role": "lead", "desk": str(self.d)}}
        (self.tmp / "hc-world/labels.json").write_text(json.dumps(labels))
        self.assertEqual(self.guard("Bash", inp, tid="t5")["permissionDecision"], "deny")

    def test_a_broken_call_is_allowed_and_logged(self):
        out = io.StringIO()
        self.assertEqual(desk.guarded(desk.HOOKS["lead-guard"], io.StringIO("{not json"), out, {}), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("error JSONDecodeError", (desk.STATE_DIR / "hook.log").read_text())
        self.assertIsNone(self.guard("Write", {"file_path": 7}))
        self.assertIsNone(self.guard("Write", None))


class HookScripts(TmpCase):


    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir(exist_ok=True)
        self.ran = self.tmp / "python-ran"
        self._file = desk.__file__
        stub = self.tmp / "stub-desk.py"
        stub.write_text("import sys\nopen(sys.argv[3], 'a').write(sys.argv[2] + ' ' + sys.stdin.read() + '\\n')\n"
                        "print('{\"from\": \"python\"}')\n")
        desk.__file__ = str(stub)
        self.scripts = {}
        for sub, text in desk.SCRIPT_TEXT.items():
            path = self.tmp / f"{sub}.sh"
            path.write_text(text(self.home).replace(f" hook {sub}", f" hook {sub} {self.ran}"))
            path.chmod(0o755)
            self.scripts[sub] = path
        desk.__file__ = self._file

    def run_script(self, sub, payload, tid=None):
        env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
        if tid:
            env["HC_TERMINAL_ID"] = tid
        proc = subprocess.run([str(self.scripts[sub])], input=json.dumps(payload), capture_output=True, text=True,
                              env=env, timeout=30)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        ran = self.ran.read_text() if self.ran.exists() else ""
        self.ran.unlink(missing_ok=True)
        return proc.stdout, ran

    def test_postwrite_fast_path_only_checks_desk_or_routes(self):
        write = lambda path, content="x": {"tool_name": "Write", "tool_input": {"file_path": path, "content": content}}
        patch = lambda path: {"tool_name": "apply_patch", "tool_input": {
            "command": f"*** Begin Patch\n*** Update File: {path}\n@@\n-a\n+b\n*** End Patch\n"}}
        for payload in (write("/repo/src/app.py"), write("/repo/README.md", "see STATUS.md, DESK.md, ROUTES.md."),
                        write("/repo/MYSTATUS.mdx"), patch("src/app.py"), write("/repo/big.txt", "y" * 300_000),
                        write("/d/STATUS.md"), patch("STATUS.md")):
            self.assertEqual(self.run_script("write-check", payload), ("", ""))
        for name in ("DESK.md", "ROUTES.md"):
            for payload in (write(f"/d/{name}"), patch(name)):
                _, ran = self.run_script("write-check", payload)
                self.assertTrue(ran.startswith("write-check "))

    def test_prewrites_reach_the_guard_without_a_terminal_label(self):
        for payload in ({"tool_name": "Write", "tool_input": {"file_path": "/repo/app.py"}},
                        {"tool_name": "Bash", "tool_input": {"command": "echo x >> /repo/app.py"}}):
            out, ran = self.run_script("lead-guard", payload)
            self.assertEqual(out, '{"from": "python"}\n')
            self.assertEqual(json.loads(ran.split(" ", 1)[1]), payload)

    def test_a_plain_bash_read_skips_python(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "cat /repo/STATUS.md"}}
        self.assertEqual(self.run_script("lead-guard", payload), ("", ""))


class WriteCheck(TmpCase):


    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "s4"
        call("init", str(self.d), "--space", "Product", "--title", "s4")

    def after(self, path, tool="Edit", cwd=None):
        out = io.StringIO()
        tool_input = {"command": f"*** Update File: {path}\n"} if tool == "apply_patch" else {"file_path": str(path)}
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.tmp),
                   "hook_event_name": "PostToolUse", "tool_response": {"success": True}}
        self.assertEqual(desk.guarded(desk.HOOKS["write-check"], io.StringIO(json.dumps(payload)), out, {}), 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_a_sound_edit_says_nothing(self):
        for name in ("DESK.md", "ROUTES.md"):
            self.assertIsNone(self.after(self.d / name))
        self.assertIn(f"write-check terminal=- tool=Edit file={self.d}/ROUTES.md problems=0",
                      (desk.STATE_DIR / "hook.log").read_text())

    def test_a_broken_routes_file_comes_back_with_its_problems(self):
        routes = self.d / "ROUTES.md"
        routes.write_text(routes.read_text().replace("| The job | DESK.md |\n", "| Plan | PLAN.md |\n")
                          + "\nA paragraph that does not belong.\n")
        got = self.after(routes, tool="Write")
        self.assertEqual(got["decision"], "block")
        self.assertEqual(got["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        for part in ("`desk check` finds 3 problems", "missing required route 'The job'",
                     "route target PLAN.md does not exist", "only the `| For | Read |` table belongs under ## Routes",
                     "Fix them now", "check <desk folder>"):
            self.assertIn(part, got["reason"])
        self.assertEqual(got["hookSpecificOutput"]["additionalContext"], got["reason"])
        routes.write_text(routes.read_text() + "x" * desk.routes_limit(self.d))
        self.assertIn(f"at most {desk.routes_limit(self.d)}", self.after("ROUTES.md", tool="apply_patch", cwd=self.d)["reason"])

    def test_a_desk_md_edit_is_checked_with_the_routes_that_point_into_it(self):
        desk_md = self.d / "DESK.md"
        text = desk_md.read_text()
        desk_md.write_text(text.replace("## How work is verified", "## Verification"))
        got = self.after(desk_md)
        self.assertIn("`desk check` finds 1 problem", got["reason"])
        self.assertIn("DESK.md#How work is verified", got["reason"])
        desk_md.write_text(text.replace("space: Product\n", ""))
        self.assertIn("DESK.md: front matter has no 'space'", self.after(desk_md)["reason"])
        desk_md.write_text(text)
        self.assertIsNone(self.after(desk_md))

    def test_files_that_are_not_a_desk_s_are_ignored_and_errors_fail_open(self):
        other = self.tmp / "repo"
        other.mkdir()
        (other / "ROUTES.md").write_text("not a desk's routes\n")
        self.assertIsNone(self.after(other / "ROUTES.md"))
        self.assertIsNone(self.after(self.d / "STATUS.md"))
        self.assertIsNone(self.after(self.d / "notes.md"))
        out = io.StringIO()
        self.assertEqual(desk.guarded(desk.HOOKS["write-check"], io.StringIO("[1, 2"), out, {}), 0)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("error", (desk.STATE_DIR / "hook.log").read_text())


class SpawnedSessions(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        for name, body in (("herdr-spawn", (HERE / "fake_herdr_spawn.py").read_text()), ("herdr-show", "pass\n")):
            helper = self.tmp / "bin" / name
            helper.write_text(f"#!{sys.executable}\n" + body)
            helper.chmod(helper.stat().st_mode | stat.S_IEXEC)
        self.d = self.tmp / "desks" / "scratch" / "throwaway"
        call("init", str(self.d), "--space", "Scratch", "--title", "throwaway")

    def test_a_spawned_session_gets_a_live_line_that_done_closes(self):
        code, out, err = call("spawn", "--desk", str(self.d), "--role", "worker", "--name", "check_1", "look at ^it")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("added to Live sessions", out)
        self.assertIn("status done check-1-t40 --note", out)
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        (item,) = st.group("Live sessions")
        self.assertEqual(item.id, "check-1-t40")
        self.assertTrue(item.text.startswith("Scratch / check_1 (hub-node/t40): worker, claude, since "))
        self.assertTrue(item.text.endswith(": look at ^it"))
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertIn("no valid report",
                      call("status", "done", "--desk", str(self.d), "check-1-t40", "--note", "nothing found")[2])
        (self.tmp / "hc-world" / "get" / "t40.json").write_text(json.dumps({"name": "check_1", "parent": "t39"}))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t40"}):
            self.cd(self.d)
            self.assertEqual(call("report", "--outcome", "done", "--summary", "nothing found",
                                  "--went-wrong", "none", "--worth-sharing", "none")[0], 0)
        self.assertEqual(call("status", "done", "--desk", str(self.d), "check-1-t40", "--note", "nothing found")[0], 0)
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertEqual(st.group("Live sessions"), [])
        self.assertIn("(done ", st.group("Closed this week")[0].text)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def labels(self, tid):
        return json.loads((self.tmp / "hc-world" / "labels.json").read_text())[tid]

    def sends(self):
        f = self.tmp / "hc-world" / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def timer_spawn(self, folder, name="check_1"):

        with mock.patch.dict(os.environ):
            os.environ.pop("HC_TERMINAL_ID", None)
            code, out, err = call("spawn", "--desk", str(folder), "--role", "worker", "--name", name, "look")
        self.assertEqual((code, err), (0, ""), out)
        return re.search(r"\(hub-node/(t[0-9]+)\) as worker", out)[1]

    def timer_report_closes(self, tid, worker):

        (self.tmp / "hc-world" / "get" / f"{tid}.json").write_text(json.dumps({"name": "check_1"}))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": tid}):
            self.cd(self.d)
            code, out, err = call("report", "--outcome", "done", "--summary", "nothing found",
                                  "--went-wrong", "none", "--worth-sharing", "none")
        self.assertEqual(code, 0, err)
        self.assertIn("DONE — nothing found", out)
        record = json.loads((self.d / "reports" / f"{worker}.json").read_text())
        done = call("status", "done", "--desk", str(self.d), worker, "--note", "nothing found")
        self.assertEqual(done[0], 0, done)
        self.assertEqual(desk.parse_status((self.d / "STATUS.md").read_text()).find(worker)[0], desk.CLOSED)
        return record, err

    def test_a_timer_spawned_worker_with_no_lead_saves_its_report_and_is_closed(self):
        tid = self.timer_spawn(self.d)
        self.assertEqual(self.labels(tid)["report-to"], "none")
        record, err = self.timer_report_closes(tid, f"check-1-{tid}")
        self.assertIsNone(record["parent"])
        self.assertNotIn("delivered", record)
        self.assertIn("no parent or report target", err)
        self.assertEqual(self.sends(), [])

    def test_a_timer_spawned_worker_reports_to_the_desk_lead_recorded_at_spawn(self):
        lead = {"address": "t30", "cwd": str(self.d), "state": "live", "name": "lead"}
        (self.tmp / "hc-world" / "ls.json").write_text(json.dumps({"machines": [], "terminals": [lead]}))
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps({"t30": {"desk": str(self.d), "role": "lead"}}))
        tid = self.timer_spawn(self.d)
        self.assertEqual(self.labels(tid)["report-to"], "hub-node/t30")
        record, _ = self.timer_report_closes(tid, f"check-1-{tid}")
        self.assertEqual((record["parent"], record["delivered"]), ("hub-node/t30", True))
        self.assertEqual([(s["target"], s["text"].splitlines()[0]) for s in self.sends()],
                         [("hub-node/t30", "DONE — nothing found")])

    def test_a_terminal_spawned_worker_records_no_report_target_and_reports_to_its_parent(self):
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t39"}):
            code, out, err = call("spawn", "--desk", str(self.d), "--role", "worker", "--name", "check_1", "look")
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("report-to", self.labels("t40"))
        (self.tmp / "hc-world" / "get" / "t40.json").write_text(json.dumps({"name": "check_1", "parent": "t39"}))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t40"}):
            self.cd(self.d)
            self.assertEqual(call("report", "--outcome", "done", "--summary", "nothing found",
                                  "--went-wrong", "none", "--worth-sharing", "none")[0], 0)
        self.assertEqual([s["target"] for s in self.sends()], ["t39"])
        self.assertEqual(json.loads((self.d / "reports" / "check-1-t40.json").read_text())["parent"], "t39")

    def project(self):

        proj = self.d / "projects" / "plate"
        call("init", str(proj), "--space", "Scratch", "--title", "plate")
        md = proj / "DESK.md"
        head, sep, body = md.read_text().partition("\n---\n")
        md.write_text(f"{head}{sep}A project desk of Scratch / throwaway (`{self.d}`). Machine: hub-node.\n\n{body}")
        other = self.tmp / "desks" / "scratch" / "other"
        call("init", str(other), "--space", "Scratch", "--title", "other")
        terms = [{"address": t, "cwd": str(self.d), "state": "live", "name": t} for t in ("t30", "t31")]
        (self.tmp / "hc-world" / "ls.json").write_text(json.dumps({"machines": [], "terminals": terms}))
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps({
            "t30": {"desk": str(self.d), "role": "lead"}, "t31": {"desk": str(other), "role": "lead"}}))
        return proj

    def test_a_project_desk_without_a_lead_reports_to_and_is_closed_by_its_parent_desks_lead(self):
        proj = self.project()
        self.assertEqual(desk.project_parent_lead(proj), (self.d, "t30"))
        self.assertIsNone(desk.project_parent_lead(self.d))
        tid = self.timer_spawn(proj)
        self.timer_spawn(proj, "check_2")
        self.assertEqual(self.labels(tid)["report-to"], "hub-node/t30")
        self.d, parent = proj, self.d
        record, _ = self.timer_report_closes(tid, f"check-1-{tid}")
        self.assertEqual((record["parent"], record["delivered"]), ("hub-node/t30", True))
        (worker,) = [i.id for i in desk.parse_status((proj / "STATUS.md").read_text()).group("Live sessions")]
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t31"}):
            code, _, err = call("status", "done", "--desk", str(proj), worker, "--no-report", "it hung")
        self.assertEqual(code, 2)
        self.assertIn("requires this desk's lead terminal or its parent desk's lead (hub-node/t30)", err)
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t30"}):
            code, _, err = call("status", "done", "--desk", str(proj), worker, "--no-report", "it hung")
        self.assertEqual(code, 0, err)
        self.assertEqual(desk.parse_status((proj / "STATUS.md").read_text()).group("Live sessions"), [])
        self.assertIn("worker closed without a report", (proj / "WENT-WRONG.md").read_text())
        self.d = parent

    def test_a_project_desk_with_its_own_lead_keeps_its_own_lead(self):
        proj = self.project()
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        labels["t31"] = {"desk": str(proj), "role": "lead"}
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps(labels))
        with self.assertRaisesRegex(desk.DeskError, "has its own lead"):
            desk.project_parent_lead(proj)
        tid = self.timer_spawn(proj)
        self.assertEqual(self.labels(tid)["report-to"], "hub-node/t31")
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t30"}):
            code, _, err = call("status", "done", "--desk", str(proj), f"check-1-{tid}", "--no-report", "it hung")
        self.assertEqual(code, 2)
        self.assertIn("requires this desk's lead terminal", err)


    def no_report_by_parent_lead(self, proj, worker, caller="t30"):
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": caller}):
            return call("status", "done", "--desk", str(proj), worker, "--no-report", "it hung")

    def project_worker(self, proj):
        call("status", "add", "--desk", str(proj), "--section", "Live sessions", "--id", "check-1-t90",
             "Scratch / check_1 (hub-node/t90): worker, claude, since 2026-12-10T10:00:00Z")
        return "check-1-t90"

    def assert_parent_lead_refused(self, proj, worker, why, caller="t30"):
        code, _, err = self.no_report_by_parent_lead(proj, worker, caller)
        self.assertEqual(code, 2, err)
        self.assertIn("--no-report requires this desk's lead terminal", err)
        self.assertIn(why, err)
        self.assertEqual(desk.parse_status((proj / "STATUS.md").read_text()).find(worker)[0], "Live sessions")

    def test_the_parent_lead_override_fails_closed(self):
        proj = self.project()
        worker = self.project_worker(proj)
        md = proj / "DESK.md"
        text = md.read_text()
        with self.subTest("lead lookup raises"):
            with mock.patch.object(desk, "live_leads", side_effect=desk.DeskError("hc ls failed: boom")):
                self.assert_parent_lead_refused(proj, worker, "cannot tell the live leads")
                with self.assertRaisesRegex(desk.DeskError, "cannot tell the live leads"):
                    desk.project_parent_lead(proj)
        with self.subTest("DESK.md unreadable"):
            real = Path.read_text
            def unreadable(path, *a, **k):
                if path == md:
                    raise PermissionError(13, "Permission denied")
                return real(path, *a, **k)
            with mock.patch.object(Path, "read_text", unreadable):
                with self.assertRaisesRegex(desk.DeskError, "cannot read .*PermissionError"):
                    desk.project_parent_lead(proj)
        with self.subTest("DESK.md missing"):
            md.rename(proj / "DESK.md.away")
            with self.assertRaisesRegex(desk.DeskError, "cannot read .*FileNotFoundError"):
                desk.project_parent_lead(proj)
            (proj / "DESK.md.away").rename(md)
        with self.subTest("DESK.md names no parent"):
            md.write_text(text.replace("A project desk of", "A desk like"))
            self.assertIsNone(desk.project_parent_lead(proj))
            self.assert_parent_lead_refused(proj, worker, "requires this desk's lead terminal")
        with self.subTest("DESK.md names two parents"):
            line = next(l for l in text.splitlines() if l.startswith("A project desk of"))
            md.write_text(text.replace(line, line + "\n" + line))
            self.assert_parent_lead_refused(proj, worker, "names more than one parent desk")
        with self.subTest("P4: a declaration with an empty or blank label"):
            for blank in ("", "  "):
                md.write_text(text.replace("A project desk of Scratch / throwaway (", f"A project desk of {blank}("))
                self.assert_parent_lead_refused(proj, worker, "is not \"A project desk of <label>")
        with self.subTest("P5: a declaration that does not parse"):
            for bad in ("relative/parent", None):
                line = (f"A project desk of Scratch / throwaway (`{bad}`)." if bad
                        else f"A project desk of Scratch / throwaway ({self.d}).")
                md.write_text("\n".join(line if l.startswith("A project desk of") else l for l in text.splitlines()))
                self.assert_parent_lead_refused(proj, worker, "is not \"A project desk of <label>")
        with self.subTest("N2: --no-report with no HC_TERMINAL_ID"):
            md.write_text(text)
            with mock.patch.dict(os.environ):
                os.environ.pop("HC_TERMINAL_ID", None)
                code, _, err = call("status", "done", "--desk", str(proj), worker, "--no-report", "it hung")
            self.assertEqual(code, 2, err)
            self.assertIn("--no-report requires this desk's lead terminal", err)
        with self.subTest("DESK.md names a folder that is not a desk"):
            md.write_text(text.replace(f"(`{self.d}`)", f"(`{self.tmp / 'nowhere'}`)"))
            self.assert_parent_lead_refused(proj, worker, "which is not another desk")
        with self.subTest("P7: DESK.md names the project desk itself as its parent"):
            md.write_text(text.replace(f"(`{self.d}`)", f"(`{proj}`)"))
            self.assert_parent_lead_refused(proj, worker, f"names {proj}, which is not another desk")
        md.write_text(text)
        world = self.tmp / "hc-world"
        labels = json.loads((world / "labels.json").read_text())
        with self.subTest("a lead label on a terminal that is not live"):
            (world / "labels.json").write_text(json.dumps(dict(labels, t32={"desk": str(self.d), "role": "lead"})))
            self.assert_parent_lead_refused(proj, worker, "or its parent desk's lead (hub-node/t30)", caller="t32")
        with self.subTest("two live parent leads, one proven and one pending"):
            ls = json.loads((world / "ls.json").read_text())
            (world / "ls.json").write_text(json.dumps(dict(ls, terminals=ls["terminals"] + [
                {"address": "t33", "cwd": str(self.d), "state": "live", "name": "t33"}])))
            (world / "labels.json").write_text(json.dumps(dict(labels, t33={
                "desk": str(self.d), "role": "lead", desk.LEAD_PROOF: "pending"})))
            self.assert_parent_lead_refused(proj, worker, f"the parent desk {self.d} has 2 live leads")
            (world / "ls.json").write_text(json.dumps(ls))
        with self.subTest("parent lead unknown"):
            (world / "labels.json").write_text(json.dumps(dict(labels, t30={"desk": str(self.d), "role": "worker"})))
            self.assert_parent_lead_refused(proj, worker, f"the parent desk {self.d} has no live lead")
            tid = self.timer_spawn(proj)
            self.assertEqual(self.labels(tid)["report-to"], "none")
        (world / "labels.json").write_text(json.dumps(labels))
        self.assertEqual(self.no_report_by_parent_lead(proj, worker)[0], 0)

    def test_a_timer_spawn_whose_parent_lead_lookup_fails_records_no_target_and_says_why(self):
        proj = self.project()
        with mock.patch.object(desk, "live_leads", side_effect=desk.DeskError("hc ls failed: boom")):
            with mock.patch.dict(os.environ):
                os.environ.pop("HC_TERMINAL_ID", None)
                code, out, err = call("spawn", "--desk", str(proj), "--role", "worker", "--name", "check_1", "look")
        self.assertEqual(code, 0, err)
        self.assertIn("WARNING: no report target: cannot tell the live leads", out)
        tid = re.search(r"\(hub-node/(t[0-9]+)\) as worker", out)[1]
        self.assertEqual(self.labels(tid)["report-to"], "none")

    def worker_report(self, tid, **get):
        (self.tmp / "hc-world" / "get" / f"{tid}.json").write_text(json.dumps({"name": "check_1", **get}))
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": tid}):
            self.cd(self.d)
            return call("report", "--outcome", "done", "--summary", "nothing found",
                        "--went-wrong", "none", "--worth-sharing", "none")

    def test_a_malformed_report_target_is_refused_and_nothing_is_saved(self):
        tid = self.timer_spawn(self.d)
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        labels[tid]["report-to"] = "the lead"
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps(labels))
        code, _, err = self.worker_report(tid)
        self.assertEqual(code, 2)
        self.assertIn("report-to label is 'the lead', neither a terminal nor none", err)
        self.assertFalse((self.d / "reports" / f"check-1-{tid}.json").exists())

    def assert_report_refused(self, tid, why, **get):
        code, _, err = self.worker_report(tid, **get)
        self.assertEqual(code, 2, err)
        self.assertIn(why, err)
        self.assertFalse((self.d / "reports" / f"check-1-{tid}.json").exists())
        self.assertEqual(self.sends(), [])

    def set_label(self, tid, value):
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        labels[tid]["report-to"] = value
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps(labels))

    def test_r2_a_malformed_report_target_is_refused_even_with_a_herdr_parent(self):
        tid = self.timer_spawn(self.d)
        self.set_label(tid, "the lead")
        self.assert_report_refused(tid, "report-to label is 'the lead', neither a terminal nor none", parent="t39")

    def test_r3_a_report_target_naming_the_worker_itself_is_refused(self):
        tid = self.timer_spawn(self.d)
        for value in (tid, f"hub-node/{tid}"):
            self.set_label(tid, value)
            self.assert_report_refused(tid, "report-to label names this worker itself")
            self.assert_report_refused(tid, "report-to label names this worker itself", parent="t39")

    def test_r4_a_malformed_herdr_parent_is_refused_not_replaced_by_the_report_target(self):
        tid = self.timer_spawn(self.d)
        self.assert_report_refused(tid, "Herdr parent is 'not a terminal!', not a terminal", parent="not a terminal!")

    def test_r5_a_herdr_parent_that_is_the_worker_itself_is_refused(self):
        tid = self.timer_spawn(self.d)
        self.assert_report_refused(tid, "cannot identify this worker's parent terminal", parent=tid)

    def test_s1_a_timer_spawn_whose_own_lead_lookup_fails_records_no_target(self):
        with mock.patch.object(desk, "live_leads", side_effect=desk.DeskError("hc ls failed: boom")):
            with mock.patch.dict(os.environ):
                os.environ.pop("HC_TERMINAL_ID", None)
                code, out, err = call("spawn", "--desk", str(self.d), "--role", "worker", "--name", "check_1", "look")
        self.assertEqual(code, 0, err)
        self.assertIn(f"WARNING: no report target: cannot tell the live leads of {self.d}", out)
        tid = re.search(r"\(hub-node/(t[0-9]+)\) as worker", out)[1]
        self.assertEqual(self.labels(tid)["report-to"], "none")

    def test_s2_a_timer_spawn_at_a_desk_with_two_leads_records_no_target(self):
        leads = [{"address": t, "cwd": str(self.d), "state": "live", "name": t} for t in ("t30", "t31")]
        (self.tmp / "hc-world" / "ls.json").write_text(json.dumps({"machines": [], "terminals": leads}))
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps({
            "t30": {"desk": str(self.d), "role": "lead"},
            "t31": {"desk": str(self.d), "role": "lead", desk.LEAD_PROOF: "pending"}}))
        with mock.patch.dict(os.environ):
            os.environ.pop("HC_TERMINAL_ID", None)
            code, out, err = call("spawn", "--desk", str(self.d), "--role", "worker", "--name", "check_1", "look")
        self.assertEqual(code, 0, err)
        self.assertIn(f"WARNING: no report target: {self.d} has 2 live leads", out)
        tid = re.search(r"\(hub-node/(t[0-9]+)\) as worker", out)[1]
        self.assertEqual(self.labels(tid)["report-to"], "none")

    def test_p6_text_after_the_parent_path_is_allowed(self):
        proj = self.project()
        line = next(l for l in (proj / "DESK.md").read_text().splitlines() if l.startswith("A project desk of"))
        self.assertTrue(line.endswith(". Machine: hub-node."), line)
        self.assertEqual(desk.project_parent_lead(proj), (self.d, "t30"))

    def test_r7_a_saved_report_with_a_malformed_parent_is_not_valid(self):
        tid = self.timer_spawn(self.d)
        self.assertEqual(self.worker_report(tid)[0], 0)
        path = self.d / "reports" / f"check-1-{tid}.json"

        history = self.d / "reports" / "history" / f"check-1-{tid}.jsonl"
        record, saved = json.loads(path.read_text()), history.read_text()
        for bad in ("not a terminal!", "", 5, ["t30"]):
            with self.subTest(parent=bad):
                path.write_text(json.dumps(dict(record, parent=bad)))
                history.write_text(json.dumps(dict(record, parent=bad)) + "\n")
                code, _, err = call("status", "done", "--desk", str(self.d), f"check-1-{tid}")
                self.assertEqual(code, 2, err)
                self.assertIn(f"worker check-1-{tid} has no valid report", err)
        path.write_text(json.dumps(record))
        history.write_text(saved)
        self.assertEqual(call("status", "done", "--desk", str(self.d), f"check-1-{tid}")[0], 0)

    def test_s3_a_timer_spawn_at_an_unresolvable_project_desk_warns_with_the_reason(self):
        proj = self.project()
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        labels["t30"]["role"] = "worker"
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps(labels))
        with mock.patch.dict(os.environ):
            os.environ.pop("HC_TERMINAL_ID", None)
            code, out, err = call("spawn", "--desk", str(proj), "--role", "worker", "--name", "check_1", "look")
        self.assertEqual(code, 0, err)
        self.assertIn(f"WARNING: no report target: the parent desk {self.d} has no live lead; "
                      "this worker's report is only saved", out)
        tid = re.search(r"\(hub-node/(t[0-9]+)\) as worker", out)[1]
        self.assertEqual(self.labels(tid)["report-to"], "none")

    def test_p1_the_parent_lead_override_is_refused_through_the_command_when_desk_md_cannot_be_read(self):
        proj = self.project()
        worker = self.project_worker(proj)
        md = proj / "DESK.md"
        real = Path.read_text

        def unreadable(path, *a, **k):
            if path == md:
                raise PermissionError(13, "Permission denied")
            return real(path, *a, **k)
        with mock.patch.object(Path, "read_text", unreadable):
            self.assert_parent_lead_refused(proj, worker, f"cannot read {md} (PermissionError)")
        md.rename(proj / "DESK.md.away")
        try:
            code, _, err = self.no_report_by_parent_lead(proj, worker)
        finally:
            (proj / "DESK.md.away").rename(md)
        self.assertEqual(code, 2, err)
        self.assertEqual(desk.parse_status((proj / "STATUS.md").read_text()).find(worker)[0], "Live sessions")

    def test_a_worker_from_before_report_to_saves_its_report_and_is_closed(self):
        tid = self.timer_spawn(self.d)
        labels = json.loads((self.tmp / "hc-world" / "labels.json").read_text())
        del labels[tid]["report-to"]
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps(labels))
        record, err = self.timer_report_closes(tid, f"check-1-{tid}")
        self.assertIsNone(record["parent"])
        self.assertIn("no parent or report target", err)

    def test_a_saved_report_without_a_parent_key_is_not_valid_and_a_retry_replaces_it(self):
        tid = self.timer_spawn(self.d)
        self.assertEqual(self.worker_report(tid)[0], 0)
        path = self.d / "reports" / f"check-1-{tid}.json"
        record = json.loads(path.read_text())
        del record["parent"]
        path.write_text(json.dumps(record))

        (self.d / "reports" / "history" / f"check-1-{tid}.jsonl").unlink()
        self.assertIn("no valid report", call("status", "done", "--desk", str(self.d), f"check-1-{tid}")[2])
        code, _, err = self.worker_report(tid)
        self.assertEqual(code, 0, err)
        self.assertIsNone(json.loads(path.read_text())["parent"])
        self.assertEqual(call("status", "done", "--desk", str(self.d), f"check-1-{tid}")[0], 0)

    def test_a_gone_report_target_is_not_retried_and_the_saved_report_closes_the_worker(self):
        lead = {"address": "t30", "cwd": str(self.d), "state": "live", "name": "lead"}
        (self.tmp / "hc-world" / "ls.json").write_text(json.dumps({"machines": [], "terminals": [lead]}))
        (self.tmp / "hc-world" / "labels.json").write_text(json.dumps({"t30": {"desk": str(self.d), "role": "lead"}}))
        tid = self.timer_spawn(self.d)
        (self.tmp / "hc-world" / "refuse_send").write_text("hc: t30 not found")
        code, out, err = self.worker_report(tid)
        self.assertEqual(code, 0, err)
        self.assertIn("delivery to the recorded report target hub-node/t30 exited 1, so it is not retried", err)
        sends = sum(l.startswith("send ") for l in (self.tmp / "hc-world" / "calls.log").read_text().splitlines())
        code, out, err = self.worker_report(tid)
        self.assertEqual(code, 0, err)
        self.assertIn("already failed once and is not retried", err)
        self.assertEqual(sum(l.startswith("send ") for l in (self.tmp / "hc-world" / "calls.log").read_text().splitlines()), sends)
        record = json.loads((self.d / "reports" / f"check-1-{tid}.json").read_text())
        self.assertEqual((record["parent"], record["delivered"]), ("hub-node/t30", False))
        self.assertEqual(call("status", "done", "--desk", str(self.d), f"check-1-{tid}")[0], 0)

    def test_a_herdr_parent_that_cannot_be_reached_still_asks_for_a_retry(self):
        tid = self.timer_spawn(self.d)
        (self.tmp / "hc-world" / "refuse_send").write_text("hc: t39 not found")
        code, _, err = self.worker_report(tid, parent="t39")
        self.assertEqual(code, 2)
        self.assertIn("parent delivery exited 1; retry", err)


class CheckEvents(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.water = self.tmp / "remote" / "water"
        call("init", str(self.water), "--space", "DEMO", "--title", "water")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": [
            {"address": "t2", "cwd": str(self.hq), "status": "done", "agent": "claude-code", "state": "live",
             "name": "hq"}]}))
        (self.world / "labels.json").write_text(json.dumps({"t2": {"desk": str(self.hq)}}))
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.hq)}, {"machine": "model-node", "path": str(self.water)}]}))
        self.answers = self.tmp / "answers.jsonl"
        self.now = NOW

    def watch(self):
        self.now += 2 * MIN
        return desk.watch(self.registry, self.hq, "hub-node", now=self.now, answers=self.answers)

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l)["text"] for l in f.read_text().splitlines()] if f.exists() else []

    def test_one_event_when_a_desk_starts_failing_and_one_when_it_recovers(self):
        self.assertEqual(self.watch(), ([], "baseline"))
        self.assertEqual(self.watch()[0], [])
        status = self.water / "STATUS.md"
        good = status.read_text()
        status.write_text(good + "- typed by hand, no id\n")
        events, outcome = self.watch()
        self.assertEqual([e["kind"] for e in events], ["desk_check_failing"])
        self.assertIn("desk DEMO / water fails `desk check`: STATUS.md: not in the form `desk status` writes",
                      events[0]["text"])
        self.assertEqual(outcome, "sent to t2")
        self.assertIn("[desk watch] 1 new: desk DEMO / water fails `desk check`", self.sends()[-1])
        desks = json.loads((self.hq / "data" / "desks.json").read_text())["desks"]
        self.assertEqual([bool(d["check"]) for d in desks], [False, True])
        self.assertIn("Fails `desk check`: STATUS.md: not in the form", (self.hq / "MASTER.md").read_text())
        self.assertEqual(self.watch()[0], [])
        self.assertEqual(call("status", "migrate", str(self.water))[0], 0)
        events, _ = self.watch()
        self.assertEqual([(e["kind"], e["text"]) for e in events],
                         [("desk_check_ok", "desk DEMO / water passes `desk check` again")])
        self.assertEqual(self.watch()[0], [])
        self.assertEqual(len(self.sends()), 2)

    def test_the_first_pass_after_the_upgrade_announces_no_desk_that_already_failed(self):
        self.watch()
        (self.water / "STATUS.md").write_text((self.water / "STATUS.md").read_text() + "- typed by hand\n")
        state = self.hq / "data" / desk.WATCH_STATE
        old = json.loads(state.read_text())
        del old["failing"]
        state.write_text(json.dumps(old))
        self.assertEqual(self.watch()[0], [])
        self.assertEqual(json.loads(state.read_text())["failing"], [f"model-node:{self.water}"])
        self.assertEqual(call("status", "migrate", str(self.water))[0], 0)
        self.assertEqual([e["kind"] for e in self.watch()[0]], ["desk_check_ok"])

    def test_an_unreachable_desk_keeps_its_state_and_a_broken_routes_file_counts(self):
        self.watch()
        routes = self.water / "ROUTES.md"
        kept = routes.read_text()
        routes.write_text(kept + "\nstray paragraph\n")
        self.assertEqual([e["kind"] for e in self.watch()[0]], ["desk_check_failing"])
        (self.world / "unreachable").write_text("model-node\n")
        self.assertEqual([e["kind"] for e in self.watch()[0]], ["desk_unreachable"])
        (self.world / "unreachable").unlink()
        self.assertEqual(self.watch()[0], [])
        routes.write_text(kept)
        self.assertEqual([e["kind"] for e in self.watch()[0]], ["desk_check_ok"])

    def test_a_pushed_mac_desk_that_fails_its_check_is_seen_too(self):
        mac = self.tmp / "mac" / "admin"
        call("init", str(mac), "--space", "Admin", "--title", "admin")
        self.watch()
        push = lambda: desk.hq_exchange(self.hq, "mac", desk.push_payload([{"machine": "mac", "path": str(mac)}], []),
                                        self.answers, self.now)
        push()
        self.assertEqual(self.watch()[0], [])
        (mac / "STATUS.md").write_text((mac / "STATUS.md").read_text() + "- by hand\n")
        push()
        events, _ = self.watch()
        self.assertEqual([e["kind"] for e in events], ["desk_check_failing"])
        self.assertIn("desk Admin / admin fails `desk check`", events[0]["text"])
        call("status", "migrate", str(mac))
        push()
        self.assertEqual([e["kind"] for e in self.watch()[0]], ["desk_check_ok"])

    def test_the_master_list_shows_lines_without_their_ids(self):
        call("status", "add", "--desk", str(self.water), "--section", "Now", "--id", "pump", "Pump 2 is off (source: log)")
        call("status", "add", "--desk", str(self.water), "--section", "Waiting on owner", "--id", "w1", "Call Jamal")
        call("master", "--registry", str(self.registry), "--out", str(self.hq))
        master = (self.hq / "MASTER.md").read_text()
        self.assertIn("- Pump 2 is off (source: log)\n", master)
        self.assertIn("- DEMO / water: Call Jamal\n", master)
        self.assertNotIn("^pump", master)
        self.assertNotIn("^w1", master)
        backlog = json.loads((self.hq / "data" / "backlog.json").read_text())["backlog"]
        self.assertEqual([b["text"] for b in backlog], ["Call Jamal"])


DAY = 86_400_000
LONG = "Ship the gather fix " + " ".join(f"step{i} of the plan with its evidence" for i in range(40))


class DietCase(TmpCase):


    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch" / "try"
        call("init", str(self.d), "--space", "Scratch", "--title", "try")
        self.cd(self.d)
        self.status = self.d / "STATUS.md"
        self.store = self.d / desk.STATUS_ARCHIVE

    def gather(self):
        snap = desk.gather_desk({"machine": "hub-node", "path": str(self.d), "local": True}, "hub-node")
        self.assertTrue(snap["ok"], snap.get("error"))
        return snap

    def link_empty_repo(self):
        repo = self.tmp / "scratch-repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (self.d / "repo").symlink_to(repo, target_is_directory=True)

    def tree(self):

        return {str(p.relative_to(self.d)): p.read_bytes() for p in sorted(self.d.rglob("*"))
                if p.is_file() and p.name not in (".status.lock", desk.STATUS_JOURNAL)}

    def view_items(self):

        st = desk.parse_status(desk.status_view(self.d))
        return {e[4].id: (e[0], e[4].text, tuple(e[4].more)) for e in st.entries() if e[4].id}

    def old_desk(self):

        for n in range(3):
            desk.status_add(self.d, "Now", f"old work {n}", item_id=f"old{n}", now=NOW)
            desk.status_done(self.d, f"old{n}", note=f"merged #{n}", now=NOW)
        desk.status_add(self.d, "Now", "fresh work", item_id="fresh", now=NOW)
        desk.status_done(self.d, "fresh", now=NOW + 7 * DAY)
        desk.status_add(self.d, "Next", "waits [after item:old1]", item_id="waiter", now=NOW)
        text = self.status.read_text().replace("## Live sessions\n", "## Live sessions\n\n"
            "- Scratch / lead (hub-node/t1): lead, claude, since 2026-12-01T00:00:00Z ^lead-t1\n"
            "- Scratch / gone (hub-node/t7): worker, codex, since 2026-12-01T00:00:00Z, worktree /w on b for ^x: task ^gone-t7\n"
            "- Scratch / here (hub-node/t8): worker, codex, since 2026-12-01T00:00:00Z, worktree /w on b for ^x: task ^here-t8\n"
            "- Scratch / mac (mac/t9): worker, codex, since 2026-12-01T00:00:00Z, worktree /w on b for ^x: task ^mac-t9\n")
        text = text.replace("## Next\n", f"## Next\n\n- {LONG} ^long\n")
        self.status.write_text(desk.status_canonical(text))


class Diet(DietCase):


    def test_a_write_moves_closed_lines_a_week_old_to_the_month_archive_and_every_id_still_resolves(self):
        self.old_desk()
        before = self.view_items()
        desk.status_add(self.d, "Now", "a new line", item_id="new", now=NOW + 8 * DAY)
        text = self.status.read_text()
        for n in range(3):
            self.assertNotIn(f"^old{n}\n", text)
        self.assertIn("^fresh\n", text)
        month = desk.iso(NOW)[:7]
        archived = (self.store / f"{month}.md").read_text()
        self.assertIn(f"- old work 0 (done {desk.iso(NOW)[:10]}: merged #0) ^old0\n", archived)
        after = self.view_items()
        self.assertEqual({k: v for k, v in after.items() if k != "new"}, before)
        self.assertEqual(problems_of(text), [])
        self.assertEqual(desk.wrong_item_states(desk.status_view(self.d))["old1"], desk.iso(NOW)[:10])
        self.assertEqual(desk.after_problems(self.d, desk.status_view(self.d))[0], [])
        code, out, err = call("status", "show", "old1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"[old1] (Closed this week, in {desk.STATUS_ARCHIVE}/{month}.md) old work 1", out)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_edit_done_move_and_drop_reach_an_archived_line_and_round_trip(self):
        self.old_desk()
        desk.status_add(self.d, "Now", "a new line", now=NOW + 8 * DAY)
        month = self.store / f"{desk.iso(NOW)[:7]}.md"
        self.assertIn("changed `old0`", desk.status_edit(self.d, "old0", "old work zero", now=NOW + 8 * DAY)[0])
        self.assertIn("- old work zero ^old0\n", month.read_text())
        self.assertNotIn("^old0", self.status.read_text())
        self.assertIn("already under Closed this week", desk.status_done(self.d, "old0", now=NOW + 8 * DAY)[0])
        archive = month.read_bytes()
        desk.status_move(self.d, "old1", "Now", now=NOW + 8 * DAY)
        self.assertIn("^old1\n", self.status.read_text())
        self.assertTrue(month.read_bytes().startswith(archive))
        self.assertRegex(month.read_text(), r"\n= moved \S+ to Now \^old1\n")
        desk.status_done(self.d, "old1", now=NOW + 8 * DAY)
        self.assertIn("^old1\n", self.status.read_text())
        archive = month.read_bytes()
        desk.status_drop(self.d, "old2", reason="noise", now=NOW + 8 * DAY)
        self.assertTrue(month.read_bytes().startswith(archive))
        self.assertIn("- old work 2 (done", month.read_text())
        self.assertRegex(month.read_text(), r"\n= dropped \S+ \^old2\n")
        self.assertNotIn("old2", self.view_items())
        self.assertNotIn("^old2", self.status.read_text())
        self.assertIn("already dropped", desk.status_drop(self.d, "old2", now=NOW + 8 * DAY)[0])
        self.assertIn("is taken", self.refused_add("old0"))
        new = desk.status_add(self.d, "Now", "old work zero (done 2026-12-04)", now=NOW + 8 * DAY)[0]
        self.assertNotIn("`old0`", new)
        self.assertEqual(desk.status_problems(self.status.read_text()) + desk.status_form_problems(
            self.status.read_text()), [])

    def refused_add(self, item_id):
        with self.assertRaises(desk.DeskError) as e:
            desk.status_add(self.d, "Now", "other", item_id=item_id, now=NOW + 8 * DAY)
        return str(e.exception)

    def test_an_edit_of_a_long_line_and_its_continuation_lines_round_trips_exactly(self):

        out = self.ok_add(LONG + "\n  first detail\n  second detail")
        item_id = re.search(r"`([^`]+)`", out).group(1)
        self.assertIn(f"- {LONG} ^{item_id}\n  first detail\n  second detail\n", self.status.read_text())
        for text, more in ((LONG + "\n  first detail\n  a new second detail", ("  first detail", "  a new second detail")),
                           (LONG + "\n  only one", ("  only one",)),
                           (LONG + " and more", ()),
                           ("short now\n  with a detail", ("  with a detail",))):
            with self.subTest(text=text):
                code, out, err = call("status", "edit", item_id, text)
                self.assertEqual((code, err), (0, ""), out)
                first = text.split("\n")[0]
                self.assertIn("\n".join([f"- {first} ^{item_id}", *more]) + "\n", self.status.read_text())
                self.assertEqual(self.view_items()[item_id], ("Now", first, more))
                self.assertEqual(desk.load_status(self.d).find(item_id)[4].more, list(more))
                self.assertIn(first, call("status", "show", "--full")[1])
                self.assertFalse((self.store / "lines").exists())
        self.assertEqual(problems_of(self.status.read_text()), [])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def ok_add(self, text):
        code, out, err = call("status", "add", "--section", "Now", text)
        self.assertEqual((code, err), (0, ""), out)
        return out

    def test_compact_dry_run_writes_nothing_then_apply_once_and_again_changes_nothing(self):
        self.old_desk()
        before, tree = self.view_items(), self.tree()
        later = NOW + 8 * DAY
        out = desk.status_compact(self.d, apply=False, now=later, live={"t1", "t8"})
        self.assertEqual(self.tree(), tree)
        self.assertIn("dry run: nothing written", out[-1])
        size = re.search(r"STATUS.md (\d+) -> (\d+) bytes", out[0])
        out = desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertIn("compacted", out[0])
        self.assertEqual(re.search(r"STATUS.md (\d+) -> (\d+) bytes", out[0]).groups(), size.groups())
        self.assertEqual(int(size.group(2)), self.status.stat().st_size)
        self.assertLess(int(size.group(2)), int(size.group(1)))
        after = self.view_items()
        self.assertEqual(set(after), set(before))
        for key, (section, text, more) in before.items():
            if key == "gone-t7":
                self.assertEqual(after[key][0], desk.CLOSED)
                self.assertTrue(after[key][1].startswith(text + " (done "))
            else:
                self.assertEqual(after[key], (section, text, more), key)
        text = self.status.read_text()
        self.assertNotIn("^gone-t7", text)
        self.assertIn("^here-t8", text)
        self.assertIn("^mac-t9", text)
        self.assertIn(f"- {LONG} ^long\n", text)
        self.assertEqual(problems_of(text), [])
        tree = self.tree()
        self.assertIn("already compact", desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})[0])
        self.assertEqual(self.tree(), tree)

    def test_compact_from_the_command_line_reads_hc_ls(self):
        self.old_desk()
        (self.tmp / "hc-world" / "ls.json").write_text(json.dumps({"terminals": [
            {"address": "t1", "state": "live"}, {"address": "t8", "state": "live"}]}))
        tree = self.tree()
        code, out, err = call("status", "compact")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 ended session archived", out)
        self.assertEqual(self.tree(), tree)
        self.assertEqual(call("status", "compact", "--apply")[0], 0)
        self.assertNotIn("^gone-t7", self.status.read_text())
        self.assertIn("^here-t8", self.status.read_text())

    def test_compact_keeps_the_live_sessions_when_hc_ls_fails(self):
        self.old_desk()
        (self.tmp / "hc-world" / "refuse_ls").write_text("no server")
        out = desk.status_compact(self.d, apply=True, now=NOW + 8 * DAY)
        self.assertIn("Live sessions kept: hc ls failed", out[0])
        self.assertIn("^gone-t7", self.status.read_text())

    def test_the_gather_on_the_desk_machine_sends_the_whole_status(self):
        self.old_desk()
        desk.status_compact(self.d, apply=True, now=NOW + 8 * DAY, live={"t1", "t8"})
        for linked in (False, True):
            with self.subTest(linked=linked):
                if linked:
                    self.link_empty_repo()
                snap = self.gather()
                self.assertEqual(snap["meeting_asks_unread"], not linked)
                self.assertEqual(snap["status_md"], desk.status_view(self.d))
                self.assertIn("^old0", snap["status_md"])
                self.assertIn(LONG, snap["status_md"])
                self.assertEqual(desk.wrong_snapshot_desk(snap)["items"]["old2"], desk.iso(NOW)[:10])

    def test_master_shows_each_line_on_one_short_line_and_the_first_lines_of_next(self):
        self.old_desk()
        for n in range(desk.MASTER_NEXT + 5):
            desk.status_add(self.d, "Next", f"later {n}", now=NOW)
        snap = {"ok": True, "machine": "hub-node", "path": str(self.d), "desk_md": (self.d / "DESK.md").read_text(),
                "status_md": desk.status_view(self.d), "asks": []}
        master = desk.render_master([snap], [], [], NOW, "test")
        self.assertTrue(all(len(l) <= desk.MASTER_LINE for l in master.splitlines()), master)
        self.assertIn("- ... and 7 more: `desk status show --section Next` at the desk", master)
        self.assertNotIn("later 24", master)

    def test_the_hook_denies_a_hand_edit_of_the_archive(self):
        self.old_desk()
        desk.status_compact(self.d, apply=True, now=NOW + 8 * DAY, live={"t1", "t8"})
        path = self.store / f"{desk.iso(NOW)[:7]}.md"
        self.assertTrue(path.is_file())
        self.assertEqual(desk.managed_status(path.resolve()), (self.d.resolve(), None))


class Durable(DietCase):


    LATER = NOW + 8 * DAY

    def base(self, archived):

        self.old_desk()
        desk.status_add(self.d, "Now", "open work", item_id="open1", now=NOW)
        if archived:
            desk.status_add(self.d, "Now", "base", item_id="base", now=self.LATER)
            desk.status_edit(self.d, "long", LONG + " edited\n  with a detail", now=self.LATER)
            self.assertNotIn("^old0", self.status.read_text())

    def ops(self, archived):

        later = self.LATER
        if not archived:
            later = NOW + 10 * DAY
            return {
                "add": lambda: desk.status_add(self.d, "Now", "a new line", item_id="new", now=later),
                "done": lambda: desk.status_done(self.d, "open1", note="shipped", now=later),
                "edit-long": lambda: desk.status_edit(self.d, "long", LONG + " and more", now=later),
                "drop": lambda: desk.status_drop(self.d, "open1", reason="noise", now=later),
                "compact": lambda: desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"}),
            }
        return {
            "edit-archived": lambda: desk.status_edit(self.d, "old0", "old work zero", now=later),
            "drop-archived": lambda: desk.status_drop(self.d, "old2", reason="noise", now=later),
            "move-archived": lambda: desk.status_move(self.d, "old1", "Now", now=later),
            "drop-long": lambda: desk.status_drop(self.d, "long", now=later),
            "compact": lambda: desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"}),
        }

    def snapshot(self):
        return {str(p.relative_to(self.d)): p.read_bytes() for p in sorted(self.d.rglob("*")) if p.is_file()}

    def restore(self, snap):
        for p in sorted(self.d.rglob("*"), reverse=True):
            if p.is_file() and str(p.relative_to(self.d)) not in snap:
                p.unlink()
        for path, data in snap.items():
            (self.d / path).parent.mkdir(parents=True, exist_ok=True)
            (self.d / path).write_bytes(data)

    def on_disk(self):

        return desk.status_view(self.d) + "".join(p.read_text(errors="replace") for p in sorted(self.store.rglob("*"))
                                                  if p.is_file())

    def faults(self, kind, stop):

        calls = []

        def nth():
            calls.append(1)
            return len(calls) == stop

        real_write, real_fsync, real_replace, real_open = os.write, os.fsync, os.replace, open

        def write(fd, data):
            if nth():
                if kind == "torn":
                    real_write(fd, bytes(data)[:max(1, len(data) // 2)])
                raise OSError("disk full")
            return real_write(fd, data)

        def fsync(fd):
            if nth():
                raise OSError("fsync failed")
            return real_fsync(fd)

        def replace(src, dst):
            if nth():
                raise OSError("rename failed")
            return real_replace(src, dst)

        def journal_open(file, *a, **kw):
            if str(file).endswith(desk.STATUS_JOURNAL) and nth():
                raise OSError("journal unwritable")
            return real_open(file, *a, **kw)

        patch = {"write": ("write", write), "torn": ("write", write), "fsync": ("fsync", fsync),
                 "replace": ("replace", replace)}.get(kind)
        if patch:
            return mock.patch.object(desk.os, patch[0], patch[1]), calls
        return mock.patch.object(desk, "open", journal_open, create=True), calls

    def unsynced(self, dirty):

        real_write, real_fsync = os.write, os.fsync
        store = str(self.store.resolve()) + "/"

        def write(fd, data):
            size = os.fstat(fd).st_size
            try:
                return real_write(fd, data)
            finally:
                path = os.path.realpath(f"/proc/self/fd/{fd}")
                if os.fstat(fd).st_size != size and path.startswith(store):
                    dirty.add(path)

        def fsync(fd):
            got = real_fsync(fd)
            dirty.discard(os.path.realpath(f"/proc/self/fd/{fd}"))
            return got

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(desk.os, "write", write))
        stack.enter_context(mock.patch.object(desk.os, "fsync", fsync))
        return stack

    def run_faults(self, archived):
        self.base(archived)
        start = self.snapshot()
        names = self.ops(archived)
        for name in names:
            self.restore(start)
            old_map = self.view_items()
            names[name]()
            new_map = self.view_items()
            self.assertNotEqual(new_map, old_map, name)
            for kind in ("write", "torn", "fsync", "replace", "journal"):
                failures = 0
                for stop in range(1, 40):
                    self.restore(start)
                    patch, calls = self.faults(kind, stop)
                    dirty = set()
                    with patch, self.unsynced(dirty):
                        try:
                            self.ops(archived)[name]()
                        except OSError:
                            failed = True
                        else:
                            failed = False
                    if not failed:
                        break
                    failures += 1
                    with self.subTest(op=name, fault=kind, at=stop):
                        self.check_after_failure(start, old_map, new_map, name, archived, dirty)
                if (kind, name) not in (("journal", "compact"), ("replace", "edit-archived"), ("replace", "drop-archived")):
                    self.assertGreater(failures, 0, f"{name}: no {kind} step to fail")

    def check_after_failure(self, start, old_map, new_map, name, archived, dirty):
        now = self.snapshot()
        for path, data in start.items():
            if path.startswith(desk.STATUS_ARCHIVE + "/"):
                self.assertTrue(now.get(path, b"").startswith(data), f"{path} lost bytes")
        got = self.view_items()
        self.assertIn(got, (old_map, new_map))
        blob = self.on_disk()
        for key, (_section, text, more) in old_map.items():
            self.assertIn(text, blob, f"the text of {key} is gone")
        self.assertEqual(problems_of(self.status.read_text()), [])
        with self.unsynced(dirty):
            self.ops(archived)[name]()
        self.assertEqual(dirty, set(), f"{name}: archive bytes the retry reported on were never fsynced")
        self.assertEqual(self.view_items(), new_map)
        settled = {k: v for k, v in self.snapshot().items() if k != desk.STATUS_JOURNAL}
        self.ops(archived)[name]()
        self.assertEqual({k: v for k, v in self.snapshot().items() if k != desk.STATUS_JOURNAL}, settled)

    def test_a_failure_at_any_write_step_of_add_done_edit_drop_and_compact_loses_nothing(self):
        self.run_faults(archived=False)

    def test_a_failure_at_any_write_step_on_an_archived_line_loses_nothing(self):
        self.run_faults(archived=True)

    def test_a_drop_whose_journal_write_fails_keeps_the_text_and_a_retry_says_dropped(self):
        self.base(archived=True)
        month = self.store / f"{desk.iso(NOW)[:7]}.md"
        before = month.read_bytes()
        patch, _ = self.faults("journal", 1)
        with patch, self.assertRaises(OSError):
            desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)
        self.assertTrue(month.read_bytes().startswith(before))
        self.assertIn("old work 2", month.read_text())
        self.assertNotIn("old2", self.view_items())
        self.assertIn("already dropped", desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)[0])
        self.assertIn("old2", desk.dropped_ids(self.d, archive=False))

    def test_a_line_left_in_the_archive_by_a_compact_cut_short_stays_dropped(self):
        self.base(archived=False)
        later = NOW + 10 * DAY
        real = os.replace

        def replace(src, dst):
            if str(dst).endswith("STATUS.md"):
                raise OSError("rename failed")
            return real(src, dst)

        with mock.patch.object(desk.os, "replace", replace), self.assertRaises(OSError):
            desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertIn("^fresh\n", self.status.read_text())
        self.assertIn("^fresh", (self.store / f"{desk.iso(NOW + 7 * DAY)[:7]}.md").read_text())
        desk.status_drop(self.d, "fresh", reason="noise", now=later)
        self.assertNotIn("fresh", self.view_items())
        self.assertNotIn("^fresh", desk.status_view(self.d))
        with self.assertRaises(desk.DeskError):
            desk.status_edit(self.d, "fresh", "back?", now=later)
        desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertNotIn("fresh", self.view_items())

    def traced(self, fail=None):

        events = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            path = os.path.realpath(f"/proc/self/fd/{fd}")
            events.append(("fsync", path))
            if fail is not None and path == str(fail.resolve()):
                raise OSError("fsync failed")
            return real_fsync(fd)

        def replace(src, dst):
            events.append(("replace", os.path.realpath(dst)))
            return real_replace(src, dst)

        return [mock.patch.object(desk.os, "fsync", fsync), mock.patch.object(desk.os, "replace", replace)], events

    def synced_before_status(self, events):

        at = next((i for i, e in enumerate(events) if e == ("replace", str(self.status.resolve()))), len(events))
        return {path for kind, path in events[:at] if kind == "fsync"}

    def test_a_retry_after_a_failed_archive_fsync_fsyncs_it_again_before_status_md_changes(self):
        self.base(archived=False)
        later = NOW + 10 * DAY
        month = self.store / f"{desk.iso(NOW + 7 * DAY)[:7]}.md"
        patches, _ = self.traced(fail=month)
        with patches[0], self.assertRaises(OSError):
            desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertIn("^fresh\n", month.read_text())
        self.assertIn("^fresh\n", self.status.read_text())
        before = self.status.read_bytes()
        patches, events = self.traced(fail=month)
        with patches[0], patches[1], self.assertRaises(OSError):
            desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertEqual(self.status.read_bytes(), before, "STATUS.md changed though the archive fsync failed")
        patches, events = self.traced()
        with patches[0], patches[1]:
            desk.status_compact(self.d, apply=True, now=later, live={"t1", "t8"})
        self.assertNotIn("^fresh\n", self.status.read_text())
        synced = self.synced_before_status(events)
        for path in (month, self.store, self.d):
            self.assertIn(str(path.resolve()), synced, path)

    def test_an_edit_whose_journal_write_fails_keeps_the_new_text_and_a_retry_converges(self):
        self.base(archived=False)
        patch, _ = self.faults("journal", 1)
        with patch, self.assertRaises(OSError):
            desk.status_edit(self.d, "open1", "rewritten work", now=NOW + DAY)
        self.assertIn("- rewritten work ^open1\n", self.status.read_text())
        self.assertIn("already reads that", desk.status_edit(self.d, "open1", "rewritten work", now=NOW + DAY)[0])
        settled = {k: v for k, v in self.snapshot().items() if k != desk.STATUS_JOURNAL}
        desk.status_edit(self.d, "open1", "rewritten work", now=NOW + DAY)
        self.assertEqual({k: v for k, v in self.snapshot().items() if k != desk.STATUS_JOURNAL}, settled)
        self.assertEqual(self.view_items()["open1"], ("Now", "rewritten work", ()))

    def test_an_edit_that_fails_before_status_md_changes_keeps_the_old_line_and_a_retry_converges(self):
        self.base(archived=False)
        real = os.replace

        def replace(src, dst):
            if str(dst).endswith("STATUS.md"):
                raise OSError("rename failed")
            return real(src, dst)

        with mock.patch.object(desk.os, "replace", replace), self.assertRaises(OSError):
            desk.status_edit(self.d, "open1", "rewritten work", now=NOW + DAY)
        self.assertEqual(self.view_items()["open1"], ("Now", "open work", ()))
        desk.status_edit(self.d, "open1", "rewritten work", now=NOW + DAY)
        self.assertEqual(self.view_items()["open1"], ("Now", "rewritten work", ()))

    def test_add_refuses_the_id_of_a_dropped_line_and_names_a_free_one(self):
        self.base(archived=True)
        desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)
        desk.status_drop(self.d, "open1", reason="noise", now=self.LATER)
        for item_id in ("old2", "open1"):
            with self.subTest(id=item_id):
                tree = self.snapshot()
                with self.assertRaises(desk.DeskError) as e:
                    desk.status_add(self.d, "Now", "something else", item_id=item_id, now=self.LATER)
                self.assertIn("dropped", str(e.exception))
                suggested = re.search(r"--id ([a-z0-9-]+)$", str(e.exception)).group(1)
                self.assertEqual(self.snapshot(), tree)
                self.assertNotIn(item_id, self.view_items())
                desk.status_add(self.d, "Now", "something else", item_id=suggested, now=self.LATER)
                self.assertEqual(self.view_items()[suggested][:2], ("Now", "something else"))
                desk.status_drop(self.d, suggested, now=self.LATER)

    def test_add_refuses_an_id_only_the_legacy_journal_records_as_dropped(self):

        self.base(archived=False)
        journal = self.d / desk.STATUS_JOURNAL
        with journal.open("a", encoding="utf-8") as f:
            for item_id, text in (("legacy1", "an old line"), (desk.auto_id("same words", set()), "same words")):
                f.write(json.dumps({"at": "2026-11-30T00:00:00Z", "by": "hub-node/t5", "cmd": "drop", "id": item_id,
                                    "section": "Now", "text": text, "more": None, "reason": None}) + "\n")
        self.assertNotIn("legacy1", self.on_disk())
        tree = self.snapshot()
        with self.assertRaises(desk.DeskError) as e:
            desk.status_add(self.d, "Now", "something else", item_id="legacy1", now=NOW + DAY)
        self.assertIn("dropped", str(e.exception))
        self.assertIn(desk.STATUS_JOURNAL, str(e.exception))
        self.assertEqual(self.snapshot(), tree)
        code, out, err = call("status", "add", "--section", "Now", "--id", "legacy1", "something else")
        self.assertNotEqual(code, 0)
        self.assertIn("dropped", out + err)
        self.assertNotIn("legacy1", self.view_items())
        out = desk.status_add(self.d, "Now", "same words", now=NOW + DAY)[0]
        self.assertNotIn(f"`{desk.auto_id('same words', set())}`", out)
        suggested = re.search(r"--id ([a-z0-9-]+)$", str(e.exception)).group(1)
        desk.status_add(self.d, "Now", "something else", item_id=suggested, now=NOW + DAY)
        self.assertEqual(self.view_items()[suggested][:2], ("Now", "something else"))

    def test_a_drop_of_an_archived_line_whose_fsync_fails_reports_only_once_the_drop_is_durable(self):

        self.base(archived=True)
        month = self.store / f"{desk.iso(NOW)[:7]}.md"
        patches, _ = self.traced(fail=month)
        with patches[0], self.assertRaises(OSError):
            desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)
        self.assertRegex(month.read_text(), r"\n= dropped \S+ \^old2\n")
        before = self.snapshot()
        patches, _ = self.traced(fail=month)
        with patches[0], self.assertRaises(OSError):
            desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)
        self.assertEqual(self.snapshot(), before)
        patches, events = self.traced()
        with patches[0], patches[1]:
            out = desk.status_drop(self.d, "old2", reason="noise", now=self.LATER)
        self.assertIn("already dropped", out[0])
        synced = {path for kind, path in events if kind == "fsync"}
        for path in (month, self.store, self.d):
            self.assertIn(str(path.resolve()), synced, path)
        self.assertNotIn("old2", self.view_items())
        self.assertIn("old2", desk.dropped_ids(self.d, archive=False))
        with self.assertRaises(desk.DeskError):
            desk.status_add(self.d, "Now", "back?", item_id="old2", now=self.LATER)

    def test_an_archived_line_moved_to_notes_shows_once_in_the_whole_status(self):
        self.base(archived=True)
        desk.status_move(self.d, "old1", "Notes", now=self.LATER)
        view = desk.status_view(self.d)
        self.assertEqual(len(re.findall(r" \^old1$", view, re.M)), 1, view)
        ids = [(e[0], e[4].id) for e in desk.parse_status(view).entries() if e[4].id == "old1"]
        self.assertEqual(ids, [(desk.NOTES, "old1")])
        self.assertEqual(self.view_items()["old1"][0], desk.NOTES)

    def test_the_remote_audit_reads_an_archived_id(self):
        self.base(archived=True)
        proc = subprocess.run([sys.executable, "-I", "-c", desk.AUDIT_DESK_SCRIPT, str(self.d)],
                              capture_output=True, text=True, timeout=60, cwd=str(self.tmp))
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        snap = json.loads(proc.stdout)
        self.assertTrue(snap["ok"], snap)
        self.assertEqual(snap["status_md"], desk.status_view(self.d))
        self.assertIn("^old0\n", snap["status_md"])
        self.assertIn(f"{LONG} edited ^long\n  with a detail\n", snap["status_md"])


class ArchiveParser(IsolatedCase):
    def test_seeded_blocks_preserve_complete_records_and_report_damage(self):
        rng = random.Random(2026121202)
        begin = desk.ARCHIVE_BEGIN.format(at="2026-12-03T12:00:00Z")
        end = desk.ARCHIVE_END
        for case in range(256):
            item = f"old-{case}"
            words = rng.randbytes(rng.randrange(1, 80)).hex()
            line, more = f"- Kept {words} ^{item}", "  Continuation ✓"
            action = rng.choice(("dropped", "moved"))
            mark = f"= {action} 2026-12-03 ^{item}"
            complete = "\n".join((begin, line, more, end, begin, mark, end))
            want = [("line", item, [line, more]), (action, item, [mark])]
            fragment = f"- Cut short {words} ^torn"
            bad = rng.choice((f"= invalid {words} ^{item}", f"- {words} ^bad-{words}",
                              f"- {words}\udcff ^{item}", f"not a record {words}"))
            if bad.startswith(f"- {words} ^bad-"):
                bad += "x" * 40
            with self.subTest(case=case):
                self.assertEqual(desk.archive_records(complete), (want, []))
                self.assertEqual(desk.archive_records(f"{begin}\n{fragment}\n{complete}\n{begin}\n{bad}"), (want, []))
                found, problems = desk.archive_records(f"{end}\n{begin}\n{bad}\n{end}\n{complete}", "scratch.md")
                self.assertEqual(found, want)
                self.assertEqual(len(problems), 2)
                self.assertTrue(all(p.startswith("scratch.md line ") for p in problems))


class ArchiveUnreadable(DietCase):


    T2 = NOW + 40 * DAY
    LATER, base, snapshot, restore = Durable.LATER, Durable.base, Durable.snapshot, Durable.restore

    def setUp(self):
        super().setUp()
        self.base(archived=True)
        desk.status_drop(self.d, "old2", reason="noise", now=self.T2)
        self.months = sorted(self.store.glob("*.md"))
        self.assertEqual(len(self.months), 2, self.months)
        self.assertRegex(self.months[1].read_text(), r"\n= dropped \S+ \^old2\n")

    def write_ops(self):
        t2 = self.T2
        return {
            "add --id": lambda: desk.status_add(self.d, "Now", "a new line", item_id="brand-new", now=t2),
            "add": lambda: desk.status_add(self.d, "Now", "another new line", now=t2),
            "done": lambda: desk.status_done(self.d, "open1", note="shipped", now=t2),
            "edit": lambda: desk.status_edit(self.d, "open1", "open work, reworded", now=t2),
            "edit-archived": lambda: desk.status_edit(self.d, "old0", "old work zero", now=t2),
            "drop": lambda: desk.status_drop(self.d, "open1", reason="noise", now=t2),
            "move": lambda: desk.status_move(self.d, "old1", "Now", now=t2),
            "move-dropped": lambda: desk.status_move(self.d, "old2", "Now", now=t2),
            "compact": lambda: desk.status_compact(self.d, apply=True, now=t2, live={"t1", "t8"}),
        }

    def unreadable(self, how, month):

        if how in ("eio", "eacces"):
            code = errno.EIO if how == "eio" else errno.EACCES
            real_open = open

            def fail_open(file, *a, **kw):
                if Path(str(file)).resolve() == month.resolve():
                    raise OSError(code, os.strerror(code), str(file))
                return real_open(file, *a, **kw)
            return mock.patch.object(desk, "open", fail_open, create=True)
        return contextlib.nullcontext()

    def state(self):

        out = {}
        for p in sorted(self.d.rglob("*")):
            if p.is_file():
                try:
                    out[str(p.relative_to(self.d))] = p.read_bytes()
                except PermissionError:
                    out[str(p.relative_to(self.d))] = (p.stat().st_size, p.stat().st_mtime_ns)
        return out

    def check_refused(self, op, name, file):
        tree = self.state()
        with self.assertRaises(desk.DeskError) as e:
            op()
        message = str(e.exception)
        self.assertIn("cannot be read whole", message, name)
        self.assertIn(str(file), message, name)
        self.assertIn("Nothing was changed", message, name)
        self.assertEqual(self.state(), tree, name)

    def test_every_write_stops_and_writes_nothing_while_a_month_file_cannot_be_read_then_works_again(self):
        for how in ("eio", "eacces"):
            for month in self.months:
                for name, op in self.write_ops().items():
                    with self.subTest(how=how, month=month.name, op=name):
                        start = self.snapshot()
                        with self.unreadable(how, month):
                            self.check_refused(op, name, month)
                        if name == "move-dropped":
                            with self.assertRaises(desk.DeskError):
                                op()
                        else:
                            op()
                        self.assertNotIn("old2", self.view_items())
                        self.assertNotIn("^old2", self.status.read_text())
                        self.restore(start)

    def test_a_real_permission_failure_stops_the_move_that_brought_a_dropped_line_back(self):
        if os.geteuid() == 0:
            self.skipTest("root reads a file whatever its mode")
        month = self.months[1]
        month.chmod(0)
        try:
            self.check_refused(self.write_ops()["move-dropped"], "move-dropped", month)
            self.check_refused(self.write_ops()["add --id"], "add --id", month)
            tree = self.state()
            code, out, err = call("status", "move", "old2", "--section", "Now")
            self.assertNotEqual(code, 0)
            self.assertEqual(self.state(), tree)
            self.assertIn("cannot be read whole", out + err)
            self.assertNotIn("^old2", self.status.read_text())
        finally:
            month.chmod(0o644)
        with self.assertRaises(desk.DeskError):
            self.write_ops()["move-dropped"]()
        self.assertNotIn("old2", self.view_items())

    def test_an_archive_folder_that_cannot_be_listed_stops_every_write(self):
        real = os.listdir

        def listdir(path="."):
            if Path(str(path)).resolve() == self.store.resolve():
                raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
            return real(path)
        for name, op in self.write_ops().items():
            with self.subTest(op=name), mock.patch.object(desk.os, "listdir", listdir):
                self.check_refused(op, name, self.store)

    def test_a_damaged_month_file_stops_every_write(self):

        month = self.months[1]
        good = month.read_bytes()
        damage = {
            "odd line": good.replace(b"\n= dropped ", b"\nnot a record\n= dropped ", 1),
            "blank line": good.replace(b"\n= dropped ", b"\n\n= dropped ", 1),
            "lost begin": good[:good.rindex(b"<!-- desk status", 0, good.index(b"= dropped"))]
            + good[good.index(b"\n", good.rindex(b"<!-- desk status", 0, good.index(b"= dropped"))) + 1:],
            "bad utf-8": good.replace(b"\n= dropped ", b"\n- caf\xe9 ^cafe\n= dropped ", 1),
        }
        for kind, data in damage.items():
            self.assertNotEqual(data, good, kind)
            for name, op in self.write_ops().items():
                with self.subTest(damage=kind, op=name):
                    start = self.snapshot()
                    month.write_bytes(data)
                    self.check_refused(op, name, month)
                    self.restore(start)

    def test_a_block_a_crash_cut_short_is_skipped_wherever_it_stands_and_reads_whole(self):
        month = self.months[1]
        with month.open("ab") as f:
            f.write(b"\n<!-- desk status 2027-01-13T00:00:00Z -->\n- half a li")
        desk.status_drop(self.d, "open1", reason="noise", now=self.T2)
        with month.open("ab") as f:
            f.write(b"\n<!-- desk status 2027-01-13T00:00:00Z -->\n- a whole line ^torn1\n- caf\xc3")
        self.assertEqual(desk.archive_latest(str(self.store))[2], [])
        self.assertNotIn("torn1", self.view_items())
        self.assertNotIn("open1", self.view_items())
        desk.status_add(self.d, "Now", "after the torn blocks", item_id="after", now=self.T2)
        with self.assertRaises(desk.DeskError):
            desk.status_move(self.d, "old2", "Now", now=self.T2)

    def test_readers_that_show_the_status_say_the_archive_is_incomplete(self):
        month = self.months[0]
        with self.unreadable("eio", month):
            with self.assertRaises(desk.DeskError):
                desk.status_view(self.d)
            with self.assertRaises(desk.DeskError):
                desk.dropped_ids(self.d)
            shown = desk.status_view_partial(self.d)
            self.assertIn("STATUS-archive/ is incomplete", shown)
            self.assertIn(month.name, shown)
            self.assertIn("^open1", shown)
            self.assertNotIn("^old0", shown)
            self.assertTrue(any(month.name in p and "cannot be read whole" in p for p in desk.check_desk(self.d)))
            self.assertEqual(desk.status_view(self.d, archive=False), desk.status_view_parts(self.d, False)[0])
        self.assertNotIn("incomplete", desk.status_view_partial(self.d))
        with self.unreadable("eio", self.status):
            with self.assertRaises(desk.DeskError) as e:
                desk.status_view(self.d)
            self.assertIn("STATUS.md: cannot read it", str(e.exception))
            self.assertIsNone(desk.status_view_partial(self.d))
        self.assertFalse(any("cannot be read whole" in p for p in desk.check_desk(self.d)))
        month.chmod(0)
        try:
            if os.geteuid() != 0:
                for script in (desk.AUDIT_DESK_SCRIPT, desk.GATHER_SCRIPT):
                    with self.subTest(script=script[-40:]):
                        proc = subprocess.run([sys.executable, "-I", "-c", script, str(self.d)],
                                              capture_output=True, text=True, timeout=60, cwd=str(self.tmp))
                        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                        snap = json.loads(proc.stdout)
                        self.assertIn("STATUS-archive/ is incomplete", snap["status_md"])
                        self.assertIn(month.name, snap["status_md"])
                code, out, err = call("check", str(self.d))
                self.assertNotEqual(code, 0)
                self.assertIn("cannot be read whole", out + err)
        finally:
            month.chmod(0o644)

    @unittest.skipIf(os.geteuid() == 0, "root can read files with mode 000")
    def test_gather_keeps_the_archive_warning_after_a_successful_meeting_scan(self):
        self.link_empty_repo()
        month = self.months[0]
        mode = stat.S_IMODE(month.stat().st_mode)
        month.chmod(0)
        try:
            snap = self.gather()
            self.assertFalse(snap["meeting_asks_unread"])
            self.assertIn("STATUS-archive/ is incomplete", snap["status_md"])
            self.assertIn(month.name, snap["status_md"])
            self.assertIn("^open1", snap["status_md"])
            self.assertNotIn("^old0", snap["status_md"])
        finally:
            month.chmod(mode)


class LiveEvidence(DietCase):


    def compact(self, listing, env=None):
        if not hasattr(self, "start"):
            self.old_desk()
            self.start = Durable.snapshot(self)
        (self.tmp / "hc-world" / "ls_raw").write_text(listing)
        with mock.patch.dict(os.environ, env or {}):
            return desk.status_compact(self.d, apply=True, now=NOW + 8 * DAY)

    def test_an_empty_or_malformed_listing_ends_no_session(self):
        for listing in ("{}", "[]", "", "not json", '{"terminals": "t8"}', '{"terminals": [{"address": 7}]}',
                        '{"terminals": [{"state": "live"}]}', '{"terminals": [{"address": "t8"}]}',
                        '{"terminals": []}'):
            with self.subTest(listing=listing):
                if hasattr(self, "start"):
                    Durable.restore(self, self.start)
                out = self.compact(listing)
                self.assertIn("Live sessions kept", out[0])
                text = self.status.read_text()
                for key in ("^gone-t7", "^here-t8", "^mac-t9", "^lead-t1"):
                    self.assertIn(key, text)

    def test_a_terminal_hc_ls_lists_in_any_state_is_alive(self):
        for state in ("null", '"exited"', '"dead"', '"something new"', "7"):
            with self.subTest(state=state):
                if hasattr(self, "start"):
                    Durable.restore(self, self.start)
                out = self.compact('{"terminals": [{"address": "t1", "state": "live"}, '
                                   f'{{"address": "t7", "state": {state}}}, {{"address": "t8", "state": {state}}}]}}')
                self.assertIn("0 ended sessions archived", out[0])
                text = self.status.read_text()
                for key in ("^gone-t7", "^here-t8", "^mac-t9", "^lead-t1"):
                    self.assertIn(key, text)

    def test_a_listing_that_shows_this_terminal_or_the_lead_ends_the_absent_ones_of_this_machine(self):
        out = self.compact('{"terminals": [{"address": "t8"}, {"address": "t1"}]}', env={"HC_TERMINAL_ID": "t8"})
        self.assertIn("1 ended session archived", out[0])
        text = self.status.read_text()
        self.assertNotIn("^gone-t7", text)
        for key in ("^here-t8", "^mac-t9", "^lead-t1"):
            self.assertIn(key, text)
        out = self.compact('{"terminals": [{"address": "t1"}, {"address": "mac/t9"}]}')
        self.assertIn("1 ended session archived", out[0])
        text = self.status.read_text()
        self.assertNotIn("^here-t8", text)
        self.assertIn("^mac-t9", text)
        self.assertIn("^lead-t1", text)



if __name__ == "__main__":
    unittest.main()
