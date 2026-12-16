'test roles decisions'
import io
import json
import os
import shutil
import shlex
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from test_desk import FIX, HERE, NOW, IsolatedCase, TmpCase, call, desk

HAS_GIT = shutil.which("git") is not None


class DecisionRows(IsolatedCase):
    def test_tabs_newlines_and_backslashes_round_trip(self):
        line = desk.decision_line("2026-12-04T01:00:00Z", "A / b (m/t1)", "use\tSQLite\nnot PG",
                                  "small \\ data", "PR #4", "")
        self.assertEqual(line.count("\t"), 5)
        self.assertEqual(line.count("\n"), 1)
        (row,) = desk.parse_decisions([desk.DECISIONS_HEADER.rstrip("\n"), line])
        self.assertEqual(row["what"], "use\tSQLite\nnot PG")
        self.assertEqual(row["why"], "small \\ data")
        self.assertEqual(row["evidence"], "PR #4")

    def test_what_and_why_are_required(self):
        with self.assertRaises(desk.DeskError):
            desk.decision_line("2026-12-04T01:00:00Z", "s", "x", " ")

    def test_check_names_bad_header_short_rows_and_bad_times(self):
        text = "time\tsession\n2026-12-04T01:00:00Z\ts\tw\ty\t\t\nyesterday\ts\tw\ty\t\t\nonly\ttwo\n"
        problems = "\n".join(desk.decisions_problems(text))
        self.assertIn("the first line must be the header", problems)
        self.assertIn("line 3: time 'yesterday' is not ISO UTC", problems)
        self.assertIn("line 4: 2 fields; a row has 6", problems)
        self.assertNotIn("line 2", problems)


class DecideCommand(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "product" / "planner"
        call("init", str(self.d), "--space", "Product", "--title", "planner")
        (self.d / "notes").mkdir()
        self.cd(self.d / "notes")

    def test_decide_appends_rows_with_header_once_and_passes_check(self):
        code, out, err = call("decide", "--what", "Ship on Friday", "--why", "owner said so\nin chat",
                              "--evidence", "STATUS.md#Now")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"recorded in {self.d}/DECISIONS.tsv", out)
        call("decide", "--what", "Use the worktree", "--why", "main stays clean", "--result", "done")
        lines = (self.d / "DECISIONS.tsv").read_text().splitlines()
        self.assertEqual(lines[0], "time\tsession\twhat\twhy\tevidence\tresult")
        self.assertEqual(len(lines), 3)
        cells = lines[1].split("\t")
        self.assertRegex(cells[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(cells[1], "Product / no terminal (hub-node/-)")
        self.assertEqual(cells[3], "owner said so\\nin chat")
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_session_is_named_from_the_terminal(self):
        world = self.tmp / "hc-world"
        (world / "get" / "t9.json").write_text(json.dumps({"name": "probe", "labels": {"space": "Product"}}))
        os.environ["HC_TERMINAL_ID"] = "t9"
        call("decide", "--what", "w", "--why", "y")
        self.assertIn("\tProduct / probe (hub-node/t9)\t", (self.d / "DECISIONS.tsv").read_text())

    def test_none_records_nothing_and_rejects_other_options(self):
        self.assertEqual(call("decide", "--none"), (0, "nothing recorded (--none)\n", ""))
        self.assertFalse((self.d / "DECISIONS.tsv").exists())
        self.assertEqual(call("decide", "--none", "--what", "x")[0], 2)
        self.assertIn("--what and --why are required", call("decide", "--what", "x")[2])

    def test_a_hand_edited_last_line_without_newline_is_not_joined(self):
        (self.d / "DECISIONS.tsv").write_text(desk.DECISIONS_HEADER + "2026-12-04T01:00:00Z\ts\tw\ty\t\t")
        call("decide", "--what", "w2", "--why", "y2")
        self.assertEqual(len((self.d / "DECISIONS.tsv").read_text().splitlines()), 3)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_check_flags_a_broken_file(self):
        (self.d / "DECISIONS.tsv").write_text("what\twhy\n")
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("DECISIONS.tsv: the first line must be the header", out)


class DecisionsRoute(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "x"
        call("init", str(self.d), "--space", "X", "--title", "x")

    def strip_route(self):
        routes = (self.d / "ROUTES.md").read_text()
        (self.d / "ROUTES.md").write_text("".join(l for l in routes.splitlines(keepends=True)
                                                  if "desk decide" not in l))

    def test_new_desks_have_the_route(self):
        self.assertIn('| Record a decision (past ones: DECISIONS.tsv) | `desk decide --what "..." --why "..."` |',
                      (self.d / "ROUTES.md").read_text())

    def test_migrate_adds_it_to_routes_when_it_fits(self):
        self.strip_route()
        self.assertIn("added ROUTES.md: Decisions route", call("migrate", str(self.d))[1])
        self.assertIn("`desk decide", (self.d / "ROUTES.md").read_text())
        self.assertIn("kept ROUTES.md", call("migrate", str(self.d))[1])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_migrate_routes_it_from_desk_md_when_routes_are_full(self):
        self.strip_route()
        routes = (self.d / "ROUTES.md").read_text()
        filler = "| " + "Notes " * ((desk.routes_limit(self.d) - len(routes.encode()) - 30) // 6) + "| DESK.md |\n"
        (self.d / "ROUTES.md").write_text(routes + filler)
        before = (self.d / "ROUTES.md").read_text()
        self.assertIn("added DESK.md: Decisions section", call("migrate", str(self.d))[1])
        self.assertEqual((self.d / "ROUTES.md").read_text(), before)
        self.assertIn("## Decisions", (self.d / "DESK.md").read_text())
        self.assertIn("kept DESK.md", call("migrate", str(self.d))[1])
        self.assertEqual((self.d / "DESK.md").read_text().count("## Decisions"), 1)


class RuleHandups(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "demo" / "water"
        call("init", str(self.d), "--space", "DEMO", "--title", "water")
        self.cd(self.d)

    def test_rule_carries_the_owners_words_verbatim_and_encode_pending(self):
        said = "Never restart the pump controller\nwithout asking me first."
        code, out, err = call("handup", "--kind", "rule", "--title", "No pump restarts", "--said", said,
                              stdin="## What happened\n\nA session restarted it.\n")
        self.assertEqual(code, 0, err)
        text = Path(out.strip()).read_text()
        fields, body = desk.parse_front_matter(text)
        self.assertEqual((fields["kind"], fields["encode"]), ("rule", "pending"))
        self.assertIn("> Never restart the pump controller\n> without asking me first.\n", body)
        self.assertIn("## What happened", body)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_rule_without_words_and_words_without_rule_fail(self):
        self.assertIn("needs --said", call("handup", "--kind", "rule", "--title", "t", stdin="b")[2])
        self.assertIn("--said goes with --kind rule", call("handup", "--title", "t", "--said", "x", stdin="b")[2])

    def test_rule_close_needs_what_enforces_it(self):
        _, out, _ = call("handup", "--kind", "rule", "--title", "No pump restarts", "--said", "never", stdin="b")
        path = out.strip()
        self.assertEqual(call("rule-close", path, "--by", "pending")[0], 2)
        self.assertEqual(call("rule-close", path, "--by", "hook ~/.local/bin/pump-guard (PreToolUse)")[0], 0)
        fields, _ = desk.parse_front_matter(Path(path).read_text())
        self.assertEqual(fields["encode"], "hook ~/.local/bin/pump-guard (PreToolUse)")
        self.assertFalse(desk.open_rule(fields))


class NoteRouted(TmpCase):

    TO = "Tooling / tooling (hub-node/t1b)"
    NOTE = ("---\ntitle: Attach images\nfrom: owner\nvia: portal\nmachine: hub-node\nimages: 1\n---\n"
            "Please.\n\n## Images (1)\n\n![image 1](attachments/ab-1.png)\n"
            "/opt/demo/desks/hq/INBOX/attachments/ab-1.png\n")

    def setUp(self):
        super().setUp()
        self.inbox = self.tmp / "hq" / "INBOX"
        self.inbox.mkdir(parents=True)
        self.note = self.inbox / "2026-12-04-owner-attach-images-ab12cd.md"
        self.note.write_text(self.NOTE)
        self.done = self.inbox / "triaged" / self.note.name

    def test_moves_writes_routed_to_and_keeps_the_body(self):
        code, out, err = call("routed", str(self.note), "--to", self.TO)
        self.assertEqual(code, 0, err)
        self.assertIn(f"routed: {self.done}", out)
        self.assertFalse(self.note.exists())
        fields, body = desk.parse_front_matter(self.done.read_text())
        self.assertEqual((fields["routed_to"], fields["title"], fields["images"]), (self.TO, "Attach images", "1"))
        self.assertEqual(body, desk.parse_front_matter(self.NOTE)[1])
        self.assertEqual(list(self.inbox.glob("*.md")), [])

    def test_idempotent_by_either_path(self):
        call("routed", str(self.note), "--to", self.TO)
        text = self.done.read_text()
        for path in (self.note, self.done):
            code, out, err = call("routed", str(path), "--to", self.TO)
            self.assertEqual(code, 0, err)
            self.assertIn("already routed", out)
        self.assertEqual(self.done.read_text(), text)
        self.assertEqual(self.done.read_text().count("routed_to:"), 1)

    def test_rerouting_replaces_and_says_so(self):
        call("routed", str(self.note), "--to", self.TO)
        code, out, _ = call("routed", str(self.done), "--to", "HQ / hq (hub-node/t2)")
        self.assertEqual(code, 0)
        self.assertIn(f"(was: {self.TO})", out)
        self.assertEqual(desk.parse_front_matter(self.done.read_text())[0]["routed_to"], "HQ / hq (hub-node/t2)")

    def test_refuses_a_malformed_session_and_changes_nothing(self):
        for bad in ("t1b", "Tooling / tooling", "tooling (hub-node/t1b)", "Tooling / tooling (hub-node/1b)",
                    "Tooling / tooling (hub-node/t1b)\nevil: yes", ""):
            code, _, err = call("routed", str(self.note), "--to", bad)
            self.assertEqual(code, 2, bad)
            self.assertIn("Space / name (machine/id)", err)
        self.assertEqual(self.note.read_text(), self.NOTE)
        self.assertFalse(self.done.exists())

    def test_refuses_files_outside_inbox_missing_or_in_both(self):
        other = self.tmp / "elsewhere.md"
        other.write_text(self.NOTE)
        self.assertIn("not in an INBOX", call("routed", str(other), "--to", self.TO)[2])
        self.assertIn("neither", call("routed", str(self.inbox / "nope.md"), "--to", self.TO)[2])
        self.done.parent.mkdir()
        self.done.write_text("---\ntitle: x\n---\n")
        self.assertEqual(call("routed", str(self.note), "--to", self.TO)[0], 2)
        self.assertEqual(self.note.read_text(), self.NOTE)
        bare = self.inbox / "bare.md"
        bare.write_text("no front matter\n")
        self.assertIn("no front matter", call("routed", str(bare), "--to", self.TO)[2])


class MasterRulesDecisionsOwnership(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.repo = self.tmp / "product"
        self.repo.mkdir()
        self.s4 = self.tmp / "remote" / "product" / "planner"
        call("init", str(self.s4), "--space", "Product", "--title", "planner", "--repo", str(self.repo))
        self.kitchen = self.s4 / "projects" / "kitchen"
        call("init", str(self.kitchen), "--space", "Product", "--title", "kitchen", "--repo", str(self.repo))
        (self.kitchen / "BRIEF.md").write_text("brief\n")
        self.water = self.tmp / "remote" / "demo" / "water"
        call("init", str(self.water), "--space", "DEMO", "--title", "water")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": [
            {"address": "model-node/t1", "cwd": str(self.repo / "frontend"), "status": "done", "name": "a"},
            {"address": "model-node/t2", "cwd": str(self.kitchen / "worktrees" / "x"), "status": "done", "name": "b"},
            {"address": "model-node/t3", "cwd": str(self.repo), "status": "done", "name": "c"},
        ]}))
        (self.world / "labels.json").write_text(json.dumps({"model-node/t3": {"desk": str(self.kitchen)}}))
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.hq)}, {"machine": "model-node", "path": str(self.s4)},
            {"machine": "model-node", "path": str(self.kitchen)}, {"machine": "model-node", "path": str(self.water)}]}))
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")

    def master(self):
        code, out, err = call("master", "--registry", str(self.registry), "--out", str(self.hq))
        self.assertEqual(code, 0, err)
        return (self.hq / "MASTER.md").read_text()

    def data(self, name):
        return json.loads((self.hq / "data" / f"{name}.json").read_text())[name]

    def test_each_terminal_counts_under_one_desk(self):
        self.master()
        live = {d["path"]: d["live_sessions"] for d in self.data("desks")}
        self.assertEqual(live[str(self.s4)], ["model-node/t1"])
        self.assertEqual(sorted(live[str(self.kitchen)]), ["model-node/t2", "model-node/t3"])

    def test_rule_handup_reaches_the_rule_section_once_and_leaves_when_closed(self):
        self.cd(self.water)
        call("handup", "--kind", "rule", "--title", "No pump restarts", "--said", "Never again.", stdin="evidence")
        text = self.master()
        self.assertTrue(text.index("## Rules to encode") < text.index("## Waiting on owner"))
        rules = dict(desk.parse_sections(text))["Rules to encode"]
        self.assertIn("[No pump restarts](INBOX/", rules)
        self.assertIn("encode: pending", rules)
        self.assertEqual(len(self.data("rules")), 1)
        self.master()
        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 1)
        (self.hq / "INBOX" / "triaged").mkdir()
        item = next((self.hq / "INBOX").glob("*.md"))
        item.rename(self.hq / "INBOX" / "triaged" / item.name)
        self.assertIn("INBOX/triaged/", dict(desk.parse_sections(self.master()))["Rules to encode"])
        call("rule-close", str(self.hq / "INBOX" / "triaged" / item.name), "--by", "check ~/bin/pump-check")
        self.assertEqual(dict(desk.parse_sections(self.master()))["Rules to encode"].splitlines()[-1], "(none)")
        self.assertEqual(self.data("rules"), [])

    def test_five_most_recent_decisions_newest_first(self):
        self.cd(self.water)
        for i in range(7):
            call("decide", "--what", f"decision {i}", "--why", "because")
        text = self.master()
        water = text.split("## DEMO / water")[1]
        recent = water.split("### Recent decisions (DECISIONS.tsv)\n\n")[1].split("\n\n")[0].splitlines()
        self.assertEqual(len(recent), 5)
        self.assertIn("decision 6. Why: because", recent[0])
        self.assertIn("decision 2.", recent[4])
        decisions = self.data("decisions")
        self.assertEqual([d["what"] for d in decisions], [f"decision {i}" for i in (6, 5, 4, 3, 2)])
        self.assertEqual(decisions[0]["desk"]["label"], "DEMO / water")
        self.assertNotIn("### Recent decisions", text.split("## DEMO / water")[0])


class FindDeskWithProjects(TmpCase):
    def test_a_project_desk_linked_to_its_own_checkout_is_found(self):
        lab, product = self.tmp / "plate-lab", self.tmp / "product"
        lab.mkdir()
        product.mkdir()
        s4 = self.tmp / "desks" / "product" / "planner"
        call("init", str(s4), "--space", "Product", "--title", "planner", "--repo", str(product))
        for name, repo in (("plate", lab), ("kitchen", product)):
            call("init", str(s4 / "projects" / name), "--space", "Product", "--title", name, "--repo", str(repo))
        self.assertEqual(desk.find_desk(lab), s4 / "projects" / "plate")
        self.assertEqual(desk.find_desk(product), s4)


class MachineName(TmpCase):
    def test_setup_writes_the_name_and_it_wins_over_the_hostname(self):
        os.environ.pop("DESK_MACHINE")
        self.assertEqual(desk.machine_name(), desk.socket.gethostname().split(".")[0])
        code, out, _ = call("setup", "--machine", "mac")
        self.assertEqual(code, 0)
        self.assertIn("wrote", out)
        self.assertEqual(desk.machine_name(), "mac")
        self.assertIn("kept", call("setup", "--machine", "mac")[1])
        self.assertEqual(call("setup", "--machine", "bad name")[0], 2)
        os.environ["DESK_MACHINE"] = "override"
        self.assertEqual(desk.machine_name(), "override")


class OutsideHerdr(TmpCase):


    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "sample" / "sample"
        call("init", str(self.d), "--space", "Sample", "--title", "sample")
        os.utime(self.d / "STATUS.md", (1, 1))

    def hook(self, name, env, **payload):
        out = io.StringIO()
        payload.update(cwd=str(self.d), session_id="job-1")
        desk.guarded(desk.HOOKS[name], io.StringIO(json.dumps(payload)), out, env)
        return out.getvalue()

    def test_every_hook_is_silent_and_records_nothing(self):
        for name, extra in (("session-start", {"source": "startup"}), ("prompt", {"prompt": "go"}),
                            ("pre-compact", {"trigger": "auto"}), ("session-end", {"reason": "other"}),
                            ("lead-guard", {"tool_name": "Write", "tool_input": {"file_path": "/etc/x"}})):
            with self.subTest(hook=name):
                self.assertEqual(self.hook(name, {}, **extra), "")
        self.assertFalse((desk.STATE_DIR / "ended.jsonl").exists())
        self.assertFalse((desk.STATE_DIR / "prompts").exists())

    def test_the_same_session_in_a_terminal_gets_context(self):
        self.assertIn("Desk folder:", self.hook("session-start", {"HC_TERMINAL_ID": "t3"}, source="startup"))


class LeadGuardPure(IsolatedCase):
    def test_targets_come_from_the_tool_call_structure(self):
        self.assertEqual(desk.write_targets({"tool_name": "Write", "tool_input": {"file_path": "/a"}}), ["/a"])
        self.assertEqual(desk.write_targets({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "n"}}),
                         ["n"])
        patch = ("*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n*** Add File: /tmp/b\n+z\n"
                 "*** Update File: c.py\n*** Move to: d.py\n*** Delete File: e.py\n*** End Patch\n")
        self.assertEqual(desk.write_targets({"tool_name": "apply_patch", "tool_input": {"command": patch}}),
                         ["src/a.py", "/tmp/b", "c.py", "d.py", "e.py"])
        self.assertEqual(desk.write_targets({"tool_name": "Bash", "tool_input": {"command": "echo > /x"}}), [])

    def test_inside_the_desk_but_not_its_worktrees_or_repo(self):
        d = "/opt/demo/desks/s4"
        self.assertFalse(desk.outside_desk("STATUS.md", d, d))
        self.assertFalse(desk.outside_desk(f"{d}/notes/x.md", "/elsewhere", d))
        self.assertTrue(desk.outside_desk("/opt/demo/product/app.py", d, d))
        self.assertTrue(desk.outside_desk("../s4-other/x", d, d))
        self.assertTrue(desk.outside_desk(f"{d}/worktrees/fix/app.py", d, d))
        self.assertTrue(desk.outside_desk("repo/app.py", d, d))
        self.assertTrue(desk.outside_desk(f"{d}/worktrees/demo-workspace/tooling-x/desk.py", d, d))
        self.assertTrue(desk.outside_desk("repos/demo-relay/x.py", d, d))


class LeadGuardHook(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.d = self.tmp / "desks" / "s4"
        call("init", str(self.d), "--space", "Product", "--title", "s4")
        self.label("t5", desk=str(self.d), role="lead")
        self.label("t6", desk=str(self.d), role="worker")

        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def label(self, tid, **kv):
        f = self.world / "labels.json"
        labels = json.loads(f.read_text()) if f.exists() else {}
        labels[tid] = kv
        f.write_text(json.dumps(labels))

    def guard(self, tid, path, tool="Write"):
        out = io.StringIO()
        payload = {"tool_name": tool, "tool_input": {"file_path": path}, "cwd": str(self.d),
                   "hook_event_name": "PreToolUse"}
        desk.guarded(desk.lead_guard, io.StringIO(json.dumps(payload)), out, {"HC_TERMINAL_ID": tid})
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else None

    def test_a_lead_writing_outside_its_desk_is_denied_inside_allowed(self):
        denied = self.guard("t5", str(self.tmp / "product" / "app.py"))
        self.assertEqual(denied["permissionDecision"], "deny")
        self.assertIn("desk spawn --desk", denied["permissionDecisionReason"])
        self.assertIsNone(self.guard("t5", str(self.d / "STATUS.md")))
        self.assertIsNone(self.guard("t5", "notes/plan.md", tool="Edit"))
        self.assertIn("denied=['", (desk.STATE_DIR / "hook.log").read_text())

    def test_under_an_account_config_dir_its_memory_is_allowed_outside_still_denied(self):
        account = self.tmp / "home/.config/ai-accounts/accounts/acct/claude"
        os.environ["CLAUDE_CONFIG_DIR"] = str(account)
        memory = account / "projects" / str(self.d).replace("/", "-") / "memory"
        self.assertIsNone(self.guard("t5", str(memory / "MEMORY.md")))
        for path in (self.tmp / "product" / "app.py", account / "settings.json",
                     account / "projects" / "other" / "memory" / "MEMORY.md", memory / ".." / ".." / "x.md"):
            with self.subTest(path=path):
                self.assertEqual(self.guard("t5", str(path))["permissionDecision"], "deny")
        self.assertIsNone(self.guard("t5", str(self.d / "notes.md")))

    def test_a_lead_not_yet_proven_is_guarded_too(self):
        self.label("t8", desk=str(self.d), role="lead", lead_proof="pending")
        self.assertEqual(self.guard("t8", str(self.tmp / "product" / "app.py"))["permissionDecision"], "deny")

    def test_workers_and_unlabelled_terminals_are_never_affected(self):
        self.assertIsNone(self.guard("t6", "/etc/passwd"))
        self.assertIsNone(self.guard("t7", "/etc/passwd"))

    def test_an_internal_error_allows_and_is_logged(self):
        (self.world / "labels.json").write_text("not json")
        self.assertIsNone(self.guard("t5", "/etc/passwd"))
        old = desk.outside_desk
        desk.outside_desk = lambda *_: 1 / 0
        try:
            (self.world / "labels.json").write_text(json.dumps({"t5": {"desk": str(self.d), "role": "lead"}}))
            self.assertIsNone(self.guard("t5", "/etc/passwd"))
        finally:
            desk.outside_desk = old
        self.assertIn("error ZeroDivisionError", (desk.STATE_DIR / "hook.log").read_text())

    GATED_TESTS = ("gate run --wait 'python3 -m unittest discover -s desk/tests'",
                   "gate run 'pytest -q'", "gate job web 'npm test'", "gate run 'npm run build'",
                   "gate run 'node --test test/'", "cd repo && gate run 'make check'",
                   "gate job build 'cargo build --release'", "gate run 'go test ./...'",
                   "gate run 'python3 -m unittest -q'", "gate job web 'npm run build'", "gate run 'make'",
                   "gate run 'cargo test'", "gate  run 'pytest'", "bash -c 'gate run pytest'",
                   "sh -lc \"cd x && gate run 'make'\"", "x=$(gate run pytest)", "FOO=1 gate job b 'cargo build'",
                   "echo hi; gate\trun 'npm test'", "/usr/local/bin/gate run pytest 2>&1 | tail",
                   "cat <<EOF\nhi\nEOF\ngate run 'pytest'")
    READ_ONLY = ("gh pr checks 41", "git log --oneline -3", "cat desk/tests/x.py",
                 "gate status", "gate run 'git fetch origin'", "python3 -m unittest -h",
                 "desk spawn --desk d --role worker \"rerun with gate run --wait 'python3 -m unittest'\"",
                 "gh pr comment 33 --body 'verifier ran gate run --wait pytest: 120 ok'",
                 "hc send t1b \"verifier: gate run --wait 'pytest -q' passed 42\"",
                 "hc send t9 'gate run is free; make the build'",
                 "hc send t9 'gate job is busy; use cargo later'",
                 "desk status add 'verify #33: worker reruns gate run unittest'",
                 "desk decide --what x --why 'gate run of pytest belongs to verifiers'",
                 "desk handup --title t <<EOF\nthe gate job builds with cargo\nand it's slow\nEOF",
                 "git log --grep 'gate run' --grep make",
                 "python3 - <<'EOF'\nimport pathlib\np = pathlib.Path('DESK.md')\n"
                 "p.write_text(p.read_text() + \"a lead doesn't gate run pytest\")\nEOF",
                 "echo 'an unclosed quote: gate run pytest")

    def shell(self, tid, command):
        out = io.StringIO()
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.d),
                   "hook_event_name": "PreToolUse"}
        desk.guarded(desk.HOOKS["lead-guard"], io.StringIO(json.dumps(payload)), out, {"HC_TERMINAL_ID": tid})
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else None

    def test_a_lead_running_tests_or_builds_through_the_gate_is_denied_a_worker_is_not(self):
        for command in self.GATED_TESTS:
            with self.subTest(command=command):
                denied = self.shell("t5", command)
                self.assertEqual(denied["permissionDecision"], "deny")
                reason = denied["permissionDecisionReason"]
                for words in ("desk spawn --desk", "--role worker", "head SHA", "counts", "findings"):
                    self.assertIn(words, reason)
                self.assertIsNone(self.shell("t6", command))
                self.assertIsNone(self.shell("t7", command))
        self.assertIn("denied-run=", (desk.STATE_DIR / "hook.log").read_text())

    def test_a_leads_read_only_and_other_gated_commands_stay_allowed(self):
        for command in self.READ_ONLY:
            with self.subTest(command=command):
                self.assertIsNone(self.shell("t5", command))

    def test_the_lead_preamble_says_verification_is_delegated(self):
        text = desk.role_preamble("lead", self.d, "Product / s4", self.d)
        for words in ("verifier's evidence", "not by running suites yourself", "Let the builder start",
                      "its own worktree", "only with green GitHub CI"):
            self.assertIn(words, text)

    def test_the_shell_fast_path_only_starts_python_for_a_lead(self):
        home = self.tmp / "home"
        (home / ".claude").mkdir(parents=True)
        call("install-hooks", "--home", str(home))
        script = home / desk.LEAD_GUARD_SCRIPT
        self.assertTrue(os.access(script, os.X_OK))
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/etc/x"}, "cwd": str(self.d)})
        for tid, denied in (("t5", True), ("t6", False), ("", False)):
            with self.subTest(tid=tid):
                env = dict(os.environ, HC_TERMINAL_ID=tid, XDG_STATE_HOME=str(self.tmp / "s"))
                proc = subprocess.run([str(script)], input=payload, capture_output=True, text=True, env=env,
                                      timeout=2 * desk.HOOK_DEADLINE)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual('"deny"' in proc.stdout, denied)
        bash = json.dumps({"tool_name": "Bash", "tool_input": {"command": "gate run 'make test'"},
                           "cwd": str(self.d)})
        quiet = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git log"}, "cwd": str(self.d)})
        spaced = json.dumps({"tool_name": "Bash", "tool_input": {"command": "gate \t run  'make test'"},
                             "cwd": str(self.d)})
        for tid, payload, denied in (("t5", bash, True), ("t6", bash, False), ("t5", quiet, False),
                                     ("t5", spaced, True)):
            with self.subTest(tid=tid, bash=payload):
                env = dict(os.environ, HC_TERMINAL_ID=tid, XDG_STATE_HOME=str(self.tmp / "s"))
                proc = subprocess.run([str(script)], input=payload, capture_output=True, text=True, env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual('"deny"' in proc.stdout, denied)

        marker, fast = self.tmp / "python-started", self.tmp / "fast.sh"
        fast.write_text(script.read_text().replace(shlex.quote(sys.executable), f"touch {marker} ||"))
        fast.chmod(0o755)
        status_md = str(self.d / "STATUS.md")
        for tid, tool, inp, started in (
                ("", "Bash", {"command": f"cat {status_md}"}, False),
                ("t6", "Bash", {"command": f"grep -n x {status_md}"}, False),
                ("", "Write", {"file_path": status_md, "content": "x"}, True)):
            with self.subTest(tid=tid, tool=tool):
                marker.unlink(missing_ok=True)
                env = dict(os.environ, HC_TERMINAL_ID=tid, XDG_STATE_HOME=str(self.tmp / "s"))
                payload = json.dumps({"tool_name": tool, "tool_input": inp, "cwd": str(self.d)})
                proc = subprocess.run([str(fast)], input=payload, capture_output=True, text=True, env=env)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(marker.exists(), started)
        settings = json.loads((home / ".claude/settings.json").read_text())["hooks"]["PreToolUse"]
        self.assertEqual(settings[0]["hooks"][0]["command"], str(script).replace("'", ""))
        self.assertIn("Bash", settings[0]["matcher"].split("|"))


@unittest.skipUnless(HAS_GIT, "git is not installed")
class SpawnBase(TmpCase):
    DESK = "throwaway"

    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        helper = self.tmp / "bin" / "herdr-spawn"
        helper.write_text(f"#!{sys.executable}\n" + (HERE / "fake_herdr_spawn.py").read_text())
        helper.chmod(helper.stat().st_mode | stat.S_IEXEC)
        show = self.tmp / "bin" / "herdr-show"
        show.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                        "open(os.path.join(os.environ['FAKE_HC'], 'shows.jsonl'), 'a')"
                        ".write(json.dumps(sys.argv[1:]) + '\\n')\n")
        show.chmod(show.stat().st_mode | stat.S_IEXEC)
        self.repo = self.tmp / "scratch-repo"
        self.repo.mkdir()
        for argv in (["init", "-q", "-b", "main"], ["-c", "user.email=t@t", "-c", "user.name=t",
                                                     "commit", "-q", "--allow-empty", "-m", "init"]):
            subprocess.run(["git", "-C", str(self.repo), *argv], check=True, capture_output=True)
        self.d = self.tmp / "desks" / "scratch" / self.DESK
        call("init", str(self.d), "--space", "Scratch", "--title", self.DESK, "--repo", str(self.repo))

    def spawn(self, *argv):
        return call("spawn", "--desk", str(self.d), *argv)

    def labels(self, tid):
        return json.loads((self.world / "labels.json").read_text()).get(tid, {})

    def spawns(self):
        f = self.world / "spawns.jsonl"
        return [json.loads(l)["argv"] for l in f.read_text().splitlines()] if f.exists() else []


class Spawn(SpawnBase):
    def test_lead_starts_labelled_in_the_desk_and_is_listed(self):
        code, out, err = self.spawn("--role", "lead", "--name", "lead-1", "plan the work")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("started Scratch / lead-1 (hub-node/t40) as lead", out)
        self.assertEqual(self.labels("t40"), {"desk": str(self.d), "space": "Scratch", "role": "lead", "lead_proof": "ok"})
        (argv,) = self.spawns()
        self.assertEqual(argv[:6], ["--name", "lead-1", "--agent", "claude", "--cwd", str(self.d)])
        self.assertNotIn("--allow-read", argv[:-2])
        self.assertIn("You are the lead of the desk Scratch / throwaway", argv[-1])
        self.assertTrue(argv[-1].endswith("Task: plan the work"))
        self.assertIn(f"`desk` is {Path(desk.__file__).resolve()}", argv[-1])
        shows = [json.loads(l) for l in (self.world / "shows.jsonl").read_text().splitlines()]
        self.assertEqual(shows, [["t40", "--space", "Scratch", "--restore"]])
        self.assertIn("shown in Herdr space Scratch", out)
        live = dict(desk.parse_sections((self.d / "STATUS.md").read_text()))["Live sessions"]
        self.assertIn("- Scratch / lead-1 (hub-node/t40): lead, claude, since ", live)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_herdr_spawn_gets_local_bin_on_path(self):
        local = str(Path.home() / ".local/bin")
        self.assertIn(local, desk.env_with_local_bin({"PATH": "/usr/bin"})["PATH"].split(":"))
        self.assertEqual(desk.env_with_local_bin({"PATH": f"/usr/bin:{local}"})["PATH"], f"/usr/bin:{local}")
        self.assertEqual(desk.env_with_local_bin({})["PATH"], local)

    def test_a_second_lead_is_refused_with_the_first_ones_reference(self):
        self.spawn("--role", "lead", "--name", "lead-1", "plan")
        code, _, err = self.spawn("--role", "lead", "--name", "lead-2", "plan")
        self.assertEqual(code, 2)
        self.assertIn("already has a live lead: Scratch / lead-1 (hub-node/t40)", err)
        self.assertEqual(len(self.spawns()), 1)

    def test_takeover_records_the_handover_and_leaves_the_old_lead(self):
        self.spawn("--role", "lead", "--name", "lead-1", "plan")
        code, out, err = self.spawn("--role", "lead", "--name", "lead-2", "--takeover", "plan")
        self.assertEqual(code, 0, err)
        status = (self.d / "STATUS.md").read_text()
        self.assertIn("Lead handover", status)
        self.assertIn("takes over from Scratch / lead-1 (hub-node/t40)", status)
        self.assertEqual(self.labels("t40")["role"], "lead")

    def test_same_desk_and_name_is_idempotent(self):
        self.spawn("--role", "lead", "--name", "lead-1", "plan")
        before = (self.d / "STATUS.md").read_text()
        code, out, _ = self.spawn("--role", "lead", "--name", "lead-1", "plan")
        self.assertEqual(code, 0)
        self.assertIn("already running", out)
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual((self.d / "STATUS.md").read_text(), before)

    def test_worker_worktree_is_created_under_the_desk_then_reused(self):
        main_head = subprocess.run(["git", "-C", str(self.repo), "symbolic-ref", "HEAD"],
                                   capture_output=True, text=True).stdout
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--worktree", "feat/x", "build it")
        self.assertEqual(code, 0, err)
        wt = self.d / "worktrees" / "feat-x"
        self.assertIn(f"created worktree {wt} on feat/x", out)
        self.assertEqual(subprocess.run(["git", "-C", str(wt), "symbolic-ref", "--short", "HEAD"],
                                        capture_output=True, text=True).stdout.strip(), "feat/x")
        self.assertEqual(subprocess.run(["git", "-C", str(self.repo), "symbolic-ref", "HEAD"],
                                        capture_output=True, text=True).stdout, main_head)
        self.assertEqual(self.spawns()[0][5], str(wt))
        argv = self.spawns()[0]
        index = argv.index("--allow-read")
        self.assertEqual(argv[index + 1], str(self.d.resolve()))
        self.assertEqual(self.labels("t40")["role"], "worker")
        code, out, err = self.spawn("--role", "worker", "--name", "w-2", "--worktree", "feat/x", "more")
        self.assertEqual(code, 0, err)
        self.assertIn(f"reused worktree {wt}", out)
        self.assertEqual((self.world / "spawn_help.log").read_text().splitlines(), ["help"])

    def test_claude_worktree_starts_with_legacy_herdr_spawn(self):
        (self.world / "legacy_spawn").touch()
        for name in ("w-1", "w-2"):
            code, out, err = self.spawn("--role", "worker", "--name", name,
                                        "--worktree", "feat/x", "build it")
            self.assertEqual(code, 0, err)
            self.assertEqual(out.count("read-only desk scope is off until herdr-spawn is updated"), 1)
        self.assertEqual(len(self.spawns()), 2)
        for argv in self.spawns():
            self.assertNotIn("--allow-read", argv[:-2])
        self.assertEqual((self.world / "spawn_help.log").read_text().splitlines(), ["help"])

    def test_codex_worktree_does_not_receive_the_claude_read_rule(self):
        code, _, err = self.spawn("--role", "worker", "--agent", "codex", "--name", "w-1",
                                  "--worktree", "feat/x", "build it")
        self.assertEqual(code, 0, err)
        self.assertNotIn("--allow-read", self.spawns()[0][:-2])
        self.assertFalse((self.world / "spawn_help.log").exists())

    def test_bad_input_is_refused_before_anything_starts(self):
        self.assertIn("--worktree is for a worker", self.spawn("--role", "lead", "--name", "l",
                                                                "--worktree", "b", "t")[2])
        self.assertIn("--name must be", self.spawn("--role", "worker", "--name", "Bad Name", "t")[2])
        self.assertIn("is not a desk", call("spawn", "--desk", str(self.tmp), "--role", "lead",
                                             "--name", "l", "t")[2])
        self.assertEqual(self.spawns(), [])


def g(cwd, *argv):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *argv],
                          check=True, capture_output=True, text=True).stdout.strip()


class SpawnRepo(SpawnBase):


    def setUp(self):
        super().setUp()
        self._software = desk.SOFTWARE_DIR
        desk.SOFTWARE_DIR = self.tmp / "Software"

        self.origin = self.tmp / "origin.git"
        seed = self.tmp / "seed"
        g(self.tmp, "init", "-q", "-b", "trunk", str(seed))
        g(seed, "commit", "-q", "--allow-empty", "-m", "first")
        g(seed, "branch", "tooling/old")
        g(seed, "commit", "-q", "--allow-empty", "-m", "second")
        g(self.tmp, "clone", "-q", "--bare", str(seed), str(self.origin))
        self.clone = desk.SOFTWARE_DIR / "toolbox"
        g(self.tmp, "clone", "-q", str(self.origin), str(self.clone))
        g(self.clone, "remote", "set-head", "origin", "--delete")
        g(self.clone, "checkout", "-q", "-b", "local-only")
        self.trunk = g(self.clone, "rev-parse", "origin/trunk")

    def tearDown(self):
        desk.SOFTWARE_DIR = self._software
        super().tearDown()

    def worker(self, name, *argv):
        return self.spawn("--role", "worker", "--name", name, *argv, "build it")

    def test_software_fallback_without_origin_head_then_reused(self):
        self.assertNotEqual(subprocess.run(["git", "-C", str(self.clone), "rev-parse", "-q", "--verify",
                                            "refs/remotes/origin/HEAD"], capture_output=True).returncode, 0)
        code, out, err = self.worker("w-1", "--repo", "toolbox", "--worktree", "tooling/new")
        self.assertEqual(code, 0, err)
        wt = self.d / "worktrees" / "toolbox" / "tooling-new"
        self.assertIn(f"created worktree {wt} on tooling/new", out)
        self.assertEqual(g(wt, "symbolic-ref", "--short", "HEAD"), "tooling/new")
        self.assertEqual(g(wt, "rev-parse", "HEAD"), self.trunk)
        self.assertEqual(subprocess.run(["git", "-C", str(wt), "rev-parse", "--abbrev-ref", "@{u}"],
                                        capture_output=True).returncode, 128)
        self.assertEqual(g(self.clone, "symbolic-ref", "--short", "HEAD"), "local-only")
        self.assertEqual(self.spawns()[0][5], str(wt))
        self.assertIn(f"working in the worktree {wt} on branch tooling/new (repo toolbox)", self.spawns()[0][-1])
        self.assertIn(f"worktree {wt} on tooling/new", (self.d / "STATUS.md").read_text())
        code, out, err = self.worker("w-2", "--repo", "toolbox", "--worktree", "tooling/new")
        self.assertEqual(code, 0, err)
        self.assertIn(f"reused worktree {wt}", out)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_an_origin_branch_is_tracked_and_a_local_one_reused(self):
        code, out, err = self.worker("w-1", "--repo", "toolbox", "--worktree", "tooling/old")
        self.assertEqual(code, 0, err)
        wt = self.d / "worktrees" / "toolbox" / "tooling-old"
        self.assertEqual(g(wt, "rev-parse", "HEAD"), g(self.clone, "rev-parse", "origin/tooling/old"))
        self.assertEqual(g(wt, "rev-parse", "--abbrev-ref", "@{u}"), "origin/tooling/old")
        g(self.clone, "branch", "tooling/mine", "origin/tooling/old")
        code, out, err = self.worker("w-2", "--repo", "toolbox", "--worktree", "tooling/mine")
        self.assertEqual(code, 0, err)
        self.assertEqual(g(self.d / "worktrees" / "toolbox" / "tooling-mine", "symbolic-ref", "--short", "HEAD"),
                         "tooling/mine")

    def test_the_desks_repos_link_wins_over_software(self):
        other = self.tmp / "elsewhere" / "toolbox"
        g(self.tmp, "clone", "-q", str(self.origin), str(other))
        (self.d / "repos").mkdir()
        (self.d / "repos" / "toolbox").symlink_to(other)
        code, out, err = self.worker("w-1", "--repo", "toolbox", "--worktree", "tooling/x")
        self.assertEqual(code, 0, err)
        wt = self.d / "worktrees" / "toolbox" / "tooling-x"
        self.assertEqual(desk.git_main_checkout(wt), other)
        self.assertEqual(g(wt, "rev-parse", "HEAD"), self.trunk)

    def test_the_repo_link_answers_to_its_folder_name(self):
        code, out, err = self.worker("w-1", "--repo", "scratch-repo", "--worktree", "feat/y")
        self.assertEqual(code, 0, err)
        wt = self.d / "worktrees" / "scratch-repo" / "feat-y"
        self.assertEqual(desk.git_main_checkout(wt), self.repo)

    def test_a_repo_without_origin_uses_its_head(self):
        bare = desk.SOFTWARE_DIR / "plain"
        g(self.tmp, "init", "-q", "-b", "main", str(bare))
        g(bare, "commit", "-q", "--allow-empty", "-m", "x")
        code, out, err = self.worker("w-1", "--repo", "plain", "--worktree", "feat/z")
        self.assertEqual(code, 0, err)
        self.assertEqual(g(self.d / "worktrees" / "plain" / "feat-z", "rev-parse", "HEAD"), g(bare, "rev-parse", "HEAD"))

    def test_without_worktree_the_worker_reads_in_the_clone(self):
        code, out, err = self.worker("w-1", "--repo", "toolbox")
        self.assertEqual(code, 0, err)
        argv = self.spawns()[0]
        self.assertEqual(argv[5], str(self.clone))
        self.assertNotIn("--allow-read", argv[:-2])
        self.assertIn("for reading, not changing files", out)

    def test_refusals_start_nothing(self):
        wt = self.d / "worktrees" / "toolbox" / "tooling-a"
        wt.mkdir(parents=True)
        (wt / "stray.txt").write_text("x")
        self.assertIn(f"{wt} exists and is not a worktree of {self.clone}",
                      self.worker("w-1", "--repo", "toolbox", "--worktree", "tooling/a")[2])
        self.worker("w-2", "--repo", "toolbox", "--worktree", "tooling/b")
        n = len(self.spawns())

        g(self.d / "worktrees" / "toolbox" / "tooling-b", "checkout", "-q", "-b", "tooling/other")
        self.assertIn("exists on tooling/other, not tooling/b",
                      self.worker("w-3", "--repo", "toolbox", "--worktree", "tooling/b")[2])
        self.assertIn("is not a valid branch name",
                      self.worker("w-4", "--repo", "toolbox", "--worktree", "bad..name")[2])
        self.assertIn("no git checkout at", self.worker("w-5", "--repo", "nope", "--worktree", "tooling/c")[2])
        self.assertIn("is not a repo name", self.worker("w-6", "--repo", "../toolbox", "--worktree", "tooling/c")[2])
        self.assertIn("--repo is for a worker",
                      self.spawn("--role", "lead", "--name", "l", "--repo", "toolbox", "t")[2])
        self.assertEqual(len(self.spawns()), n)

    def test_spawn_worker_shim_calls_desk_spawn_repo(self):
        tdesk = self.tmp / "desks" / "tooling"
        call("init", str(tdesk), "--space", "Tooling", "--title", "tooling")
        (tdesk / "bin").mkdir()
        shim = tdesk / "bin" / "spawn-worker"
        # Exercise the worker CLI through a temporary caller. The installed
        # wrapper has its own private integration check.
        shim.write_text(r"""import argparse
import os
from pathlib import Path
import shutil
import sys

bin_dir = Path(os.environ["FAKE_HC"]).parent / "bin"
for tool in ("hc", "herdr-spawn", "herdr-show", "herdr-telegram"):
    if shutil.which(tool) != str(bin_dir / tool):
        sys.exit("missing fake " + tool)

parser = argparse.ArgumentParser()
for option in ("repo", "branch", "name"):
    parser.add_argument("--" + option, required=True)
parser.add_argument("--item")
parser.add_argument("message")
request = parser.parse_args()
if not request.branch.startswith("tooling/"):
    parser.error("test branches must start with tooling/")

args = ["spawn", "--role", "worker", "--desk", str(Path(__file__).parents[1]),
        "--name", request.name, "--repo", request.repo, "--worktree", request.branch]
if request.item:
    args.extend(["--item", request.item])
args.append(f"Repository: {request.repo}.\n{request.message}")
os.execl(sys.executable, sys.executable, os.environ["SPAWN_WORKER_DESK"], *args)
""")
        (tdesk / "repos").mkdir()
        (tdesk / "repos" / "toolbox").symlink_to(self.clone)
        env = dict(os.environ, SPAWN_WORKER_DESK=str(HERE.parent / "desk.py"))
        bad = subprocess.run([sys.executable, str(shim), "--repo", "toolbox", "--branch", "feat/x",
                              "--name", "w-9", "t"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("start with tooling/", bad.stderr)
        self.assertEqual(self.spawns(), [])
        proc = subprocess.run([sys.executable, str(shim), "--repo", "toolbox", "--branch", "tooling/shim",
                               "--name", "w-9", "do it"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        wt = tdesk / "worktrees" / "toolbox" / "tooling-shim"
        self.assertIn(f"created worktree {wt} on tooling/shim", proc.stdout)
        argv = self.spawns()[-1]
        self.assertEqual(argv[5], str(wt))
        self.assertTrue(argv[-1].endswith("Task: Repository: toolbox.\ndo it\n\n" + desk.approval_brief()))

        call("status", "add", "--desk", str(tdesk), "--section", "Next", "--id", "kv4c", "--ready", "Queued work")
        proc = subprocess.run([sys.executable, str(shim), "--repo", "toolbox", "--branch", "tooling/item",
                               "--name", "w-10", "--item", "kv4c", "do it"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("linked to ^kv4c", proc.stdout)
        self.assertEqual([w["name"] for w in json.loads((tdesk / "QUEUE.json").read_text())["workers"]["kv4c"]],
                         ["w-10"])
        starts = [json.loads(l) for l in (tdesk / desk.STATUS_JOURNAL).read_text().splitlines()]
        self.assertEqual([(j["id"], j["role"]) for j in starts if j["cmd"] == "start"], [("kv4c", "worker")])


if __name__ == "__main__":
    unittest.main()
