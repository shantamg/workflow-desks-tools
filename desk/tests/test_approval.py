# Review source
'test approval'
import contextlib
import hashlib
import io
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from test_desk import FIX, HERE, TmpCase, call, desk
from test_roles_decisions import SpawnBase

HOUR = 3_600_000
NOW = 1796400000000
RULE = HERE.parent / "skills" / "desk-ask" / "approval.md"
class TheRuleFile(TmpCase):
    def test_review_grants_no_authority(self):
        self.assertIn("no authority", desk.approval_brief())
        self.assertIn("Stop before", desk.approval_brief())

    def test_a_missing_rule_refuses_with_where_it_looked(self):
        old = desk.APPROVAL_PATHS
        desk.APPROVAL_PATHS = (self.tmp / "nowhere.md",)
        try:
            with self.assertRaisesRegex(desk.DeskError, "approval rule is missing"):
                desk.approval_brief()
        finally:
            desk.APPROVAL_PATHS = old

    def test_a_short_form_over_12_lines_is_refused(self):
        long = self.tmp / "approval.md"
        long.write_text("<!-- brief:start -->\n" + "line\n" * 13 + "<!-- brief:end -->\n")
        old = desk.APPROVAL_PATHS
        desk.APPROVAL_PATHS = (long,)
        try:
            with self.assertRaisesRegex(desk.DeskError, "must be 1-12 lines"):
                desk.approval_brief()
        finally:
            desk.APPROVAL_PATHS = old


    def test_the_digest_kinds_are_exactly_p1_to_p4(self):
        self.assertEqual(sorted(p for p, _ in desk.POLICY_LINES.values()), ["P1", "P2", "P3", "P4"])


class P2Hint(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch"
        call("init", str(self.d), "--space", "Scratch", "--title", "scratch")
        self.cd(self.d)

    def test_an_fyi_that_reads_like_a_p2_notice_gets_a_hint_and_still_goes(self):
        for i, title in enumerate(("Portal flow is live on all three bots", "Gate audit finished",
                                   "Fixed: the banner shows the right count", "Rolled out desk 0164d64")):
            with self.subTest(title=title):
                code, _, err = call("ask", "--key", f"n{i}", "--fyi", stdin=title + "\nChecked by desk check.\n")
                self.assertEqual(code, 0)
                self.assertIn("hint: this reads like a notice standing policy P2 covers", err)
                self.assertIn("desk digest note live", err)
                self.assertTrue((self.d / "ASKS" / f"n{i}.json").exists())

    def test_no_hint_for_a_p2_exception_or_a_question(self):
        for i, (argv, text) in enumerate((
                (["--fyi"], "Rollout is live on two bots\nIt failed on lab-node.\n"),
                (["--fyi"], "Desk is installed\nPlease reload the portal on your phone.\n"),
                (["--fyi"], "Renamed the timer\nNothing else changed.\n"),
                (["--kind", "decision", "--option", "A: You keep the old export", "--option", "B: You drop the old export"],
                 "Live data: keep the old export or drop it?\nIt is 2 GB.\n"))):
            with self.subTest(text=text):
                code, _, err = call("ask", "--key", f"e{i}", *argv, stdin=text)
                self.assertEqual((code, err), (0, ""))


class WorkerBrief(SpawnBase):
    def test_a_worker_brief_ends_with_the_short_form_and_a_lead_brief_does_not(self):
        code, _, err = self.spawn("--role", "worker", "--name", "w-1", "fix the thing")
        self.assertEqual((code, err), (0, ""))
        code, _, err = self.spawn("--role", "lead", "--name", "lead-1", "plan")
        self.assertEqual((code, err), (0, ""))
        worker, lead = (argv[-1] for argv in self.spawns())
        self.assertTrue(worker.endswith("Task: fix the thing\n\n" + desk.approval_brief()))
        self.assertNotIn("Approval rule", lead)
        self.assertNotIn(desk.approval_brief(), lead)


class AskKinds(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch"
        call("init", str(self.d), "--space", "Scratch", "--title", "scratch")
        self.cd(self.d)

    def ask(self, *argv, stdin="Postgres or SQLite?\nFor the scheduler store.\n"):
        return call("ask", *argv, stdin=stdin)

    def record(self, key):
        return json.loads((self.d / "ASKS" / f"{key}.json").read_text())

    def test_a_new_question_without_a_kind_warns_once_and_is_stored_as_unknown(self):
        code, _, err = self.ask("--key", "db")
        self.assertEqual(code, 0)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("--kind decision|plan|hands|fyi", err)
        self.assertIn(desk.APPROVAL_POINTER, err)
        self.assertEqual(self.record("db")["kind"], "unknown")
        self.assertEqual(desk.ask_delivery_fields(self.record("db"))["kind"], "unknown")
        code, _, err = self.ask("--key", "db", stdin="")
        self.assertEqual((code, err), (0, ""))

    def test_a_new_question_keeps_its_kind(self):
        titles = {
            "decision": "Postgres or SQLite?",
            "plan": "Database cutover: next Tuesday?",
            "hands": "Database console: can you open the access screen?",
        }
        for kind in desk.ASK_KINDS:
            code, _, err = self.ask("--key", f"db-{kind}", "--kind", kind,
                                    stdin=f"{titles[kind]}\n```sh\ngit --version\n```" if kind == "hands"
                                    else f"{titles[kind]}\nFor the scheduler store.\n")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(self.record(f"db-{kind}")["kind"], kind)
            self.assertEqual(desk.ask_delivery_fields(self.record(f"db-{kind}"))["kind"], kind)

    def test_asking_again_on_an_open_ask_needs_no_kind(self):
        self.ask("--key", "db", "--kind", "plan")
        code, out, err = self.ask("--key", "db", stdin="")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("already open", out)
        code, _, err = self.ask("--key", "db", stdin="Postgres or SQLite now?\nThe store grew.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.record("db")["kind"], "plan")

    def test_an_fyi_and_a_p1_need_no_kind_and_an_fyi_takes_none(self):
        code, _, err = self.ask("--key", "note", "--fyi", stdin="Renamed the timer\nNothing else changed.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.record("note")["kind"], "fyi")
        code, _, err = self.ask("--key", "p1", "--priority", "1", "--reason", "down: the API answers 502",
                                stdin="May I restart the API?\nIt has answered 502 since 10:00.\n")
        self.assertEqual((code, err), (0, ""))
        code, _, err = self.ask("--key", "both", "--fyi", "--kind", "plan", stdin="Done\nIt shipped.\n")
        self.assertEqual(code, 2)
        self.assertIn("an FYI (--fyi, --reply-to) is its own kind", err)

    def test_confirmation_titles_are_refused_pointing_at_the_rule(self):
        for title in ("May I merge #12?", "Gate: OK to restart it?", "Shall I open the PR?", "Ready to merge #4?",
                      "PR #9: merge it?", "Go ahead with the rename?", "Approve this PR for the portal?",
                      "Rename: may i go on?", "May we measure it first?", "May your session update #14?",
                      "Merge #27, the record you approved?", "Portal: merge your requested changes?",
                      "Timer: squash-merge PR #5?", "Deploy the scheduler master abc123?",
                      "Banner fix: draft PR #9 is written. Move it to review?", "Apply the fix on the bots?",
                      "Widgets: roll out everything in one go?", "Shall we start?",
                      "#8 and #9 are ready for your review and merge."):
            with self.subTest(title=title):
                code, _, err = self.ask("--key", "conf", "--kind", "decision", stdin=title + "\nContext.\n")
                self.assertEqual(code, 2)
                self.assertIn("refused: the title asks him to confirm", err)
                self.assertIn("daily digest (desk digest add)", err)
                self.assertNotIn("--kind decision|plan|hands", err)
                self.assertIn(desk.APPROVAL_POINTER, err)
                self.assertFalse((self.d / "ASKS" / "conf.json").exists())
        for i, title in enumerate((
                "Going ahead: Postgres or SQLite?", "Which store for the images, S3 or disk?",
                "Widgets: OK to delete the 24 old topics?",
                "May your Mac session push the plate counter?",
                "Merge #91, which stops the job running in production?",
                "TEST: May I write the proof file?", "The release may slip a week: wait or cut scope?",
                "May 5 or May 12 for the launch?",
                "PR reviewer nudge: move it to Tooling's shared desk timer?",

                "OK to spend $40 a month on a Sentry plan?", "May I rotate the Stripe API key now?",
                "Deploy the fix to the live reservations site?",
                "Shall I email the five families about the new schedule?",
                "Go ahead with the DNS switch tonight?",
                "May I merge the migration that rewrites the bookings table?")):
            with self.subTest(title=title):
                code, _, err = self.ask("--key", f"fine-{i}", "--kind", "decision",
                                        stdin=title + "\nMay I add: the context may say anything.\n")
                self.assertEqual((code, err), (0, ""))

    def test_pause_records_a_genuine_decision_but_cannot_waive_the_title_check(self):
        args = ("--key", "rel", "--kind", "decision", "--pause", "production")
        code, _, err = self.ask(*args, stdin="Merge #12 for the customers now?\nRelease context.\n")
        self.assertEqual(code, 2)
        self.assertIn("--pause only records the reason", err)
        code, _, err = self.ask(*args, stdin="Release timing: today or after the customer cutoff?\nContext.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((self.record("rel")["pause"], self.record("rel")["kind"]), ("production", "decision"))
        code, _, err = self.ask("--key", "rel", stdin="Release timing: before or after the holiday?\nContext.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.record("rel")["pause"], "production")
        with self.assertRaisesRegex(desk.DeskError, "--pause is one of money, security"):
            desk.ask_level([], kind="decision", pause="boredom")
        code, _, err = self.ask("--key", "f", "--fyi", "--pause", "money", stdin="Paid it\nDone.\n")
        self.assertEqual(code, 2)
        self.assertIn("--pause goes with a question he decides", err)

    def test_approved_work_is_not_a_new_plan_even_with_a_pause(self):
        cases = [
            "Deploy the already approved release?\nAll checks passed.\n",
            "Deploy the previously approved release?\nAll checks passed.\n",
            "Deploy the release you previously authorized?\nAll checks passed.\n",
            "Deploy the release as approved?\nAll checks passed.\n",
            "Release the previously approved plan?\nAll checks passed.\n",
            "Deploy to production tonight?\nThat exact plan was already approved and all checks passed.\n",
            "OK to open a draft PR?\nThe branch is ready.\n",
        ]
        for question in cases:
            for pause in ([], ["--pause", "production"]):
                with self.subTest(question=question, pause=pause):
                    code, _, err = self.ask("--key", "repeat", "--kind", "plan", *pause, stdin=question)
                    self.assertEqual(code, 2)
                    self.assertIn("daily digest (desk digest add)", err)
                    self.assertFalse((self.d / "ASKS" / "repeat.json").exists())

    def test_a_paused_confirmation_does_not_depend_on_body_wording(self):
        for context in ("You already approved this exact plan. All checks passed.",
                        "That exact plan was previously approved. All checks passed.",
                        "We got the green light for this rollout and nothing changed.",
                        "Checks passed."):
            code, _, err = self.ask("--key", "repeat", "--kind", "plan", "--pause", "production",
                                    stdin=f"Deploy to production tonight?\n{context}\n")
            self.assertEqual(code, 2)
            self.assertIn("--approved <ask key>", err)
            self.assertFalse((self.d / "ASKS" / "repeat.json").exists())

    def test_plan_and_decision_asks_deduplicate_with_or_without_pause(self):
        question = "Production release: tonight or Tuesday?\nMigration dry run passed.\n"
        self.assertEqual(self.ask("--key", "rollout", "--kind", "plan", stdin=question)[0], 0)
        path = self.d / "ASKS" / "rollout.json"
        for state in ("open", "closed"):
            before = path.read_bytes()
            for kind in ("plan", "decision"):
                for pause in ([], ["--pause", "production"]):
                    with self.subTest(state=state, kind=kind, pause=pause):
                        code, _, err = self.ask("--key", "copy", "--kind", kind, *pause,
                                                stdin="PRODUCTION RELEASE: Tonight or Tuesday!\nOther details.\n")
                        self.assertEqual(code, 2)
                        self.assertIn(f"duplicate ask for rollout ({state})", err)
                        self.assertEqual(path.read_bytes(), before)
                        self.assertFalse((self.d / "ASKS" / "copy.json").exists())
            path.write_text(json.dumps(dict(self.record("rollout"), state="closed", answer="Go on Tuesday.")))

    def test_same_key_updates_in_place_even_with_pause_and_reports_the_existing_answer_when_closed(self):
        args = ("--key", "rollout", "--kind", "plan", "--pause", "production")
        title = "Production release: tonight or Tuesday?"
        path = self.d / "ASKS" / "rollout.json"
        self.assertEqual(self.ask(*args, stdin=title + "\nMigration dry run passed.\n")[0], 0)
        stamp = self.record("rollout")["asked_at"]
        updated = title + "\nMigration and rollback dry runs passed.\n"
        self.assertEqual(self.ask(*args, stdin=updated)[0], 0)
        self.assertEqual(self.record("rollout")["asked_at"], stamp)
        self.assertEqual(self.record("rollout")["question"], updated.strip())
        path.write_text(json.dumps(dict(self.record("rollout"), state="closed", answer="Tuesday")))
        code, _, err = self.ask(*args, stdin=updated)
        self.assertEqual(code, 2)
        self.assertIn("with the answer: 'Tuesday'", err)

    def test_prior_answer_lookup_requires_a_matching_answer_and_does_not_file(self):
        title = "Production release: tonight or Tuesday?"
        self.assertEqual(self.ask("--key", "rollout", "--kind", "plan", stdin=title + "\nContext.\n")[0], 0)
        code, _, err = self.ask("--key", "rollout", "--approved", "rollout", stdin="")
        self.assertEqual(code, 2)
        self.assertIn("no answered owner decision", err)
        path = self.d / "ASKS" / "rollout.json"
        path.write_text(json.dumps(dict(self.record("rollout"), state="closed", answer="Go on Tuesday.")))
        before = path.read_bytes()
        code, out, err = self.ask("--key", "rollout", "--approved", "rollout", stdin="")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Existing answer for rollout: Go on Tuesday.", out)
        code, _, err = self.ask("--key", "rollout", "--approved", "rollout",
                                "--pr", "example/workflow#1", stdin="")
        self.assertEqual(code, 2)
        self.assertIn("cannot file or change an ask", err)
        code, _, err = self.ask("--key", "different", "--approved", "rollout",
                                stdin="Enable the account?\nContext.\n")
        self.assertEqual(code, 2)
        self.assertIn("match the cited action", err)
        code, out, err = self.ask("--key", "copy", "--approved", "rollout", stdin=title + "\nOther wording.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Existing answer for rollout: Go on Tuesday.", out)
        self.assertIn("No ask filed", out)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.d / "ASKS" / "copy.json").exists())

    def test_old_pause_names_are_rejected_for_new_asks(self):
        for pause in ("irreversible", "scope", "surprise"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as rejected:
                desk.main(["ask", "--key", "old", "--kind", "decision", "--pause", pause])
            self.assertEqual(rejected.exception.code, 2)
            self.assertIn("invalid choice", err.getvalue())

    def test_an_fyi_skips_the_title_check(self):
        code, _, err = self.ask("--key", "old-sessions", "--fyi", stdin="Old sessions: OK to close these?\nFour.\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.record("old-sessions")["kind"], "fyi")
        code, _, err = self.ask("--key", "old-sessions-2", "--kind", "fyi", stdin="Go ahead as described?\nx\n")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.record("old-sessions-2")["kind"], "fyi")
        self.assertEqual(self.record("old-sessions-2")["recommend"], "OK")

    def test_a_confirmation_cannot_be_written_into_an_open_ask(self):
        self.ask("--key", "db", "--kind", "decision")
        code, _, err = self.ask("--key", "db", stdin="OK to use Postgres?\nIt is faster.\n")
        self.assertEqual(code, 2)
        self.assertIn("asks him to confirm", err)

    def test_kind_does_not_go_with_close_or_withdraw(self):
        self.ask("--key", "db", "--kind", "decision")
        code, _, err = call("ask", "--withdraw", "db", "--reason", "moot", "--kind", "plan")
        self.assertEqual(code, 2)
        self.assertIn("--kind goes with --key", err)


class FyiExpiry(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch"
        call("init", str(self.d), "--space", "Scratch", "--title", "scratch")
        self.cd(self.d)

    def put(self, key, asked_ms, **fields):
        ask = desk.new_ask(key, f"{key} happened\nDetails.", list(desk.FYI_OPTIONS), asked_ms, self.d,
                           {"label": "Scratch / w (hub-node/t9)", "machine": "hub-node", "terminal": "t9"})
        ask.update({"kind": "fyi", "priority": 3, **fields})
        (self.d / "ASKS").mkdir(exist_ok=True)
        (self.d / "ASKS" / f"{key}.json").write_text(json.dumps(ask))
        desk.status_update(self.d, lambda st: [desk.put_ask(st, ask)] and [], asked_ms)
        return ask

    def state(self, key):
        return json.loads((self.d / "ASKS" / f"{key}.json").read_text())

    def test_expiry_uses_the_ask_time_regardless_of_seen_at(self):
        self.put("at-deadline", NOW - 24 * HOUR)
        self.put("seen-lately", NOW - 25 * HOUR, seen_at=desk.iso(NOW - HOUR))
        self.put("not-due", NOW - 24 * HOUR + 1, seen_at=desk.iso(NOW - 48 * HOUR))
        self.put("decision", NOW - 100 * HOUR, kind="decision", options=["A", "B"])
        with patch.object(desk, "now_ms", return_value=NOW):
            code, out, err = call("asks", "expire")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([l for l in out.splitlines() if not l.startswith(" ")],
                         [f"{key}: withdrawn, expired FYI (24 h after it was asked)"
                          for key in ("at-deadline", "seen-lately")])
        for key in ("at-deadline", "seen-lately"):
            rec = self.state(key)
            self.assertEqual((rec["state"], rec["reason"]), ("withdrawn", "expired FYI"))
        for key in ("not-due", "decision"):
            self.assertEqual(self.state(key)["state"], "open")
        status = (self.d / "STATUS.md").read_text()
        self.assertNotIn("at-deadline", status)
        self.assertIn("not-due", status)
        self.assertEqual(desk.asks_expire(self.d, NOW), [])

    def test_the_watch_pass_counts_open_fyis_and_skips_pushed_desks(self):
        a = self.put("old-fyi", NOW - 30 * HOUR)
        b = self.put("fresh-fyi", NOW - HOUR)
        snaps = [{"ok": True, "machine": "hub-node", "path": str(self.d), "label": "Scratch / scratch", "asks": [a, b]},
                 {"ok": True, "pushed": True, "machine": "mac", "path": "/opt/demo/desk", "asks": [a]}]
        lines, events = desk.expire_fyis_pass(snaps, "hub-node", NOW)
        self.assertEqual([e["kind"] for e in events], ["fyi_expired"])
        self.assertTrue(events[0]["quiet"])
        self.assertTrue(any("old-fyi: withdrawn, expired FYI" in l for l in lines), lines)
        self.assertEqual(self.state("old-fyi")["state"], "withdrawn")
        self.assertEqual(self.state("fresh-fyi")["state"], "open")
        self.assertIn("fyi expiry: 1 expired of 2", lines)
        snaps[0]["asks"] = [b]
        self.assertEqual(desk.expire_fyis_pass(snaps, "hub-node", NOW),
                         (["fyi expiry: 0 expired of 1"], []))
        self.assertEqual(desk.expire_fyis_pass([], "hub-node", NOW),
                         (["fyi expiry: 0 expired of 0"], []))



    def test_a_p1_or_p2_never_expires_whatever_its_kind_says(self):
        self.put("p1-fyi", NOW - 100 * HOUR, priority=1)
        self.put("p2-fyi", NOW - 100 * HOUR, priority=2, blocks="the release")
        self.put("p3-fyi", NOW - 100 * HOUR)
        old = desk.new_ask("legacy", "Done\nx", list(desk.FYI_OPTIONS), NOW - 100 * HOUR, self.d,
                           {"label": "x", "machine": "hub-node", "terminal": None})
        old.pop("kind", None)
        (self.d / "ASKS" / "legacy.json").write_text(json.dumps(dict(old, priority=2)))
        lines = desk.asks_expire(self.d, NOW)
        self.assertEqual([l.split(":")[0] for l in lines if not l.startswith(" ")], ["p3-fyi"])
        for key in ("p1-fyi", "p2-fyi", "legacy"):
            self.assertEqual(self.state(key)["state"], "open")
        self.assertFalse(desk.is_fyi_ask({"kind": "fyi", "priority": 1}))
        self.assertFalse(desk.is_fyi_ask({"kind": "fyi", "priority": 2}))
        self.assertTrue(desk.is_fyi_ask({"options": list(desk.FYI_OPTIONS), "priority": 3}))
        self.assertTrue(desk.is_fyi_ask({"kind": "decision", "options": list(desk.FYI_OPTIONS), "priority": 3}))

    def test_a_legacy_fyi_expires_and_a_legacy_question_does_not(self):
        def legacy(key, title, options):
            ask = desk.new_ask(key, f"{title}\nDetails.", options, NOW - 73 * HOUR, self.d,
                               {"label": "x", "machine": "hub-node", "terminal": None})
            ask.pop("kind", None)
            (self.d / "ASKS" / f"{key}.json").write_text(json.dumps(dict(ask, priority=3)))
        (self.d / "ASKS").mkdir(exist_ok=True)
        legacy("ok-only", "Undo checked: it works (FYI)", ["OK"])
        legacy("ok-object", "Dropped work: the fix is live (FYI)", ["OK", "Object (say what)"])
        legacy("titled", "Order changed (FYI) as you asked", ["A", "B"])
        legacy("suffix", "Order changed FYI", ["A", "B"])
        self.put("typed-title", NOW - 100 * HOUR, kind="hands", question="Hands needed (FYI)", options=[])
        legacy("a-step", "Cmd+Shift+H opens the portal (FYI, one Mac step)", ["Installed, works", "Not yet"])
        legacy("ok-other", "Auto-update fixed", ["OK", "Please do the restarts another way"])
        lines = desk.asks_expire(self.d, NOW)
        self.assertEqual(sorted(l.split(":")[0] for l in lines if not l.startswith(" ")),
                         ["ok-object", "ok-only", "suffix", "titled"])
        for key in ("a-step", "ok-other", "typed-title"):
            self.assertEqual(self.state(key)["state"], "open")

    def test_an_fyi_with_no_asked_at_is_skipped_and_logged_never_withdrawn(self):
        ask = self.put("undated", NOW - 100 * HOUR)
        for field in ("asked_at", "asked_at_ms"):
            ask.pop(field, None)
        (self.d / "ASKS" / "undated.json").write_text(json.dumps(ask))
        lines = desk.asks_expire(self.d, NOW)
        self.assertEqual(lines, ["undated: skipped, no asked_at, so no deadline"])
        self.assertEqual(self.state("undated")["state"], "open")
        snaps = [{"ok": True, "machine": "hub-node", "path": str(self.d), "asks": [ask]}]
        lines, events = desk.expire_fyis_pass(snaps, "hub-node", NOW)
        self.assertEqual(lines, [f"fyi expiry: hub-node:{self.d}: undated: skipped, no asked_at, so no deadline",
                                 "fyi expiry: 0 expired of 1"])
        self.assertEqual(events, [])

    def test_a_remote_desk_that_withdrew_nothing_gives_no_event(self):
        a = self.put("stale", NOW - 80 * HOUR)
        b = self.put("crossed-cutoff", NOW - 24 * HOUR + 1)
        calls = []

        class Proc:
            returncode, stderr = 0, ""

            def __init__(self, out):
                self.stdout = out

        replies = iter([f"{self.d}: no expired FYI\n",
                        "stale: withdrawn, expired FYI (24 h after it was asked)\n  rewrote x\n"
                        "crossed-cutoff: withdrawn, expired FYI (24 h after it was asked)\n"])
        old = desk.run
        desk.run = lambda argv, **kw: calls.append(argv) or Proc(next(replies))
        try:
            snaps = [{"ok": True, "machine": "model-node", "path": "/far/desk", "asks": [a, b]}]
            lines, events = desk.expire_fyis_pass(snaps, "hub-node", NOW)
            self.assertEqual(events, [])
            self.assertEqual(lines, [f"fyi expiry: model-node:/far/desk: {self.d}: no expired FYI",
                                     "fyi expiry: 0 expired of 2"])
            lines, events = desk.expire_fyis_pass(snaps, "hub-node", NOW)
            self.assertCountEqual([e["id"] for e in events],
                                  ["fyi_expired:model-node:/far/desk:stale",
                                   "fyi_expired:model-node:/far/desk:crossed-cutoff"])
            self.assertTrue(all(e["quiet"] for e in events))
            self.assertIn("fyi expiry: 2 expired of 2", lines)
        finally:
            desk.run = old
        self.assertEqual(len(calls), 2)
        self.assertIn("expire", calls[0])
        self.assertEqual(self.state("stale")["state"], "open")


class Audit(TmpCase):
    def setUp(self):
        super().setUp()
        self.hq = self.tmp / "desks" / "hq"
        (self.hq / "INBOX" / "triaged").mkdir(parents=True)
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.far = self.tmp / "desks" / "product"
        call("init", str(self.far), "--space", "Product", "--title", "product")
        (self.hq / "desks.json").write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.d)}, {"machine": "model-node", "path": str(self.far)}]}))
        self.note("2026-12-02T10:00:00Z", "Images on notes", "aaaaaa", "Tooling")
        self.note("2026-12-02T11:00:00Z", "Live portal", "bbbbbb", "Tooling", body="Still waiting on aaaaaa.")
        self.note("2026-12-02T12:00:00Z", "Test push", "cccccc", "Tooling")
        self.note("2026-11-01T12:00:00Z", "Old", "dddddd", "Tooling")
        (self.hq / "INBOX" / "2026-12-02-demo-x-eeeeee.md").write_text(
            "---\ntitle: Report\nfrom: demo\ncreated: 2026-12-02T12:00:00Z\n---\nx\n")
        self.put(self.d, "images-plan", "Images: which store for note images?", "2026-12-02T10:30:00Z",
                 state="closed", closed_by={"answered_at": "2026-12-02T11:30:00Z"}, kind="plan")
        self.put(self.d, "images-merge", "May I merge the images PR (note aaaaaa)?", "2026-12-02T12:00:00Z",
                 state="closed", closed_at="2026-12-02T15:00:00Z")
        self.put(self.d, "live-fyi", "Answer to your note bbbbbb: live updates are on", "2026-12-02T13:00:00Z",
                 options=list(desk.FYI_OPTIONS), state="withdrawn", reason="expired FYI")
        self.put(self.d, "t", "TEST alert", "2026-12-02T13:00:00Z", test=True, priority=1)
        self.answers = self.tmp / "portal" / "answers.jsonl"
        self.answers.parent.mkdir()
        self.answers.write_text("".join(json.dumps(r) + "\n" for r in [
            {"type": "tap", "tap": "not_needed", "ask_id": "x", "at": "2026-12-02T16:00:00Z"},
            {"type": "tap", "tap": "ask_sooner", "ask_id": "y", "at": "2026-12-02T16:00:00Z"},
            {"type": "tap", "tap": "not_needed", "ask_id": "z", "at": "2026-12-02T16:00:00Z"}]))
        (self.answers.parent / "pokes.jsonl").write_text(json.dumps(
            {"type": "poke", "id": "p" * 24, "note": "aaaaaa", "title": "Images on notes",
             "at": "2026-12-03T09:00:00Z"}) + "\n")

    def note(self, created, title, nid, space, body="Please do it."):
        (self.hq / "INBOX" / "triaged" / f"{created[:10]}-owner-{nid}.md").write_text(
            f"---\ntitle: {title}\nfrom: owner\nkind: note\ncreated: {created}\n"
            f"routed_to: {space} / lead (hub-node/t1)\n---\n{body}\n")

    def put(self, d, key, question, asked_at, **fields):
        ask = {"key": key, "question": question, "options": fields.pop("options", []), "asked_at": asked_at,
               "asked_at_ms": desk.iso_ms(asked_at), "state": "open"}
        ask.update(fields)
        (d / "ASKS").mkdir(exist_ok=True)
        (d / "ASKS" / f"{key}.json").write_text(json.dumps(ask))

    def audit(self, *argv):
        return call("asks", "audit", "--registry", str(self.hq / "desks.json"), "--answers", str(self.answers),
                    "--since", "2026-12-01", *argv)

    def test_it_counts_requests_asks_confirmations_repeats_wait_and_taps(self):
        code, out, err = self.audit("--json")
        self.assertEqual((code, err), (0, ""))
        s = json.loads(out)
        self.assertEqual((s["requests"], s["requests_with_asks"], s["note_linked_asks"], s["per_request"]),
                         (2, 2, 2, 1.0))
        self.assertEqual((s["asks"], s["standing"], s["questions"]), (3, 2, 2))
        self.assertEqual((s["confirms_flagged"], s["confirm_share"]), (1, 0.5))
        self.assertEqual(s["repeats"], 2)
        self.assertEqual((s["median_wait_h"], s["answered"]), (2.0, 2))
        self.assertEqual((s["median_open_age_h"], s["open"]), (None, 0))
        self.assertEqual(s["desks"], [str(self.d), str(self.far)])
        self.assertEqual(s["not_read"], [])
        self.assertEqual(s["kinds"], {"plan": 1, "none": 1, "fyi": 1})
        self.assertEqual(s["taps"], {"not_needed": 2, "ask_sooner": 1})
        self.assertEqual(s["taps_scope"], "portal-wide")
        self.assertEqual(s["expired_fyis"], 1)
        self.assertEqual((s["coverage"], s["target_judged"], s["poke_log"]), (0.667, True, True))
        self.assertEqual(s["pauses"], {})

    def test_remote_hosts_count_all_states_without_colliding_on_ask_keys(self):
        sample = self.tmp / "desks" / "sample"
        call("init", str(sample), "--space", "Sample", "--title", "sample")
        registry = self.hq / "desks.json"
        reg = json.loads(registry.read_text())
        reg["desks"].append({"machine": "lab-node", "path": str(sample)})
        registry.write_text(json.dumps(reg))
        self.put(self.far, "images-merge", "Remote plan aaaaaa", "2026-12-02T13:00:00Z",
                 state="closed", closed_by={"answered_at": "2026-12-02T17:00:00Z"}, kind="plan")
        self.put(self.far, "remote-test", "Remote TEST", "2026-12-02T13:00:00Z",
                 state="closed", test=True)
        self.put(sample, "images-merge", "Remote FYI", "2026-12-02T13:00:00Z",
                 state="withdrawn", options=list(desk.FYI_OPTIONS), reason="expired FYI")
        code, out, err = self.audit("--json")
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(out)
        self.assertEqual(summary["desks"], [str(self.d), str(self.far), str(sample)])
        self.assertEqual((summary["asks"], summary["note_linked_asks"], summary["expired_fyis"]), (5, 3, 2))
        self.assertEqual((summary["answered"], summary["median_wait_h"], summary["kinds"]["plan"]), (3, 3.0, 2))
        calls = (self.tmp / "hc-world" / "calls.log").read_text().splitlines()
        self.assertEqual(calls, ["exec --on model-node --timeout", "exec --on lab-node --timeout"])
        code, out, err = self.audit()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("| Product | 0 | 1 | 1 | 0 |", out)
        self.assertIn("| Sample | 0 | 1 | 0 | 0 |", out)

    def test_unreachable_host_is_not_read_not_zero(self):
        (self.tmp / "hc-world" / "unreachable").write_text("model-node")
        self.put(self.far, "remote-only", "A remote ask", "2026-12-02T12:00:00Z")
        self.note("2026-12-02T11:00:00Z", "Remote request", "eeeeee", "Product")
        code, out, err = self.audit("--json")
        self.assertEqual((code, err), (0, ""))
        summary = json.loads(out)
        self.assertEqual(summary["desks"], [str(self.d)])
        self.assertEqual(summary["asks"], 3)
        self.assertEqual(summary["not_read"], [
            {"machine": "model-node", "path": str(self.far), "error": "model-node: machine unreachable"}])
        self.assertFalse(summary["target_judged"])
        self.assertIn("partial; not read on model-node", desk.audit_line(summary, "r.md"))
        code, out, err = self.audit()
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"- model-node {self.far}: not read", out)
        self.assertIn("| Product | 1 | unknown | unknown | unknown |", out)

    def test_low_coverage_gives_no_target_verdict_and_says_so(self):
        for i in range(4):
            self.put(self.d, f"unlinked-{i}", "Postgres or SQLite?", "2026-12-02T14:00:00Z", kind="decision",
                     pause="scope" if i == 0 else None)
        code, out, _ = self.audit()
        self.assertIn("| Note-link coverage (note-linked asks / all asks) | 2 / 7 (29%) |", out)
        self.assertIn("(2 / 2; no target verdict: coverage under 50%) |", out)
        self.assertIn("Asks per request: 1.00 from 2 of 7 asks linked, 29% (no target verdict", out)
        self.assertIn("| Asks naming a pause reason (--pause) | scope: 1 |", out)
        self.assertNotIn("so the weeks compare", out)
        self.assertIn("do not compare with its baseline", out)
        s = desk.audit_report(json.loads((self.hq / "desks.json").read_text())["desks"], self.hq, self.answers,
                              "hub-node", desk.iso_ms("2026-12-01T00:00:00Z"), desk.iso_ms("2026-12-04T00:00:00Z"))[1]
        line = desk.audit_line(s, "r.md")
        self.assertIn("2 of them note-linked (29%)", line)
        self.assertIn("coverage 29%, too low for the <1.5 target", line)
        self.assertNotIn("(target <1.5)", line)

    def test_a_missing_poke_log_says_no_poke_log(self):
        (self.answers.parent / "pokes.jsonl").unlink()
        code, out, _ = self.audit()
        self.assertIn(f"| Repeats | 1 (no poke log at {self.answers.parent / 'pokes.jsonl'}, 1 notes naming", out)
        code, out, _ = self.audit("--json")
        s = json.loads(out)
        self.assertFalse(s["poke_log"])
        self.assertIn("1 repeats (no poke log)", desk.audit_line(s, "r.md"))

    def test_the_markdown_report_and_the_weekly_file(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file() and p.name != "calls.log"}

        before = snapshot()
        code, out, _ = self.audit()
        self.assertEqual(code, 0)
        self.assertEqual(before, snapshot())
        self.assertIn("| Asks per request (note-linked asks / requests that caused asks) | 1.00 (2 / 2; meets the "
                      "<1.5 target) |", out)
        self.assertIn("| Taps, portal-wide (all machines' asks) |", out)
        self.assertIn("| Confirmations, regex-flagged (of asks that stand) | 1 (50%) |", out)
        self.assertIn("- `images-merge`: May I merge the images PR (note aaaaaa)?", out)
        self.assertIn("| Tooling | 2 | 3 | 2 | 1 |", out)
        self.assertIn(f"hub-node {self.d}, model-node {self.far}", out)
        self.assertIn("## Method", out)
        self.assertIn("a regex, not a judgment", out)
        self.assertIn("note bbbbbb names aaaaaa", out)
        weekly = self.d / "projects" / "request-audit"
        code, out, _ = self.audit("--write", str(weekly))
        written = list(weekly.glob("weekly-*.md"))
        self.assertEqual(len(written), 1)
        self.assertRegex(written[0].name, r"^weekly-\d{4}-\d\d-\d\d\.md$")
        self.assertIn("# Asks audit 2026-12-01", written[0].read_text())

    def test_answered_wait_and_open_age_are_separate_medians(self):
        self.put(self.d, "open-a", "Postgres or SQLite?", "2026-12-02T14:00:00Z", kind="decision")
        self.put(self.d, "open-b", "Which icons?", "2026-12-02T18:00:00Z", kind="unknown")
        entries = json.loads((self.hq / "desks.json").read_text())["desks"]
        until = desk.iso_ms("2026-12-03T00:00:00Z")
        lines, s = desk.audit_report(entries, self.hq, self.answers, "hub-node", desk.iso_ms("2026-12-01T00:00:00Z"),
                                     until)
        self.assertEqual((s["median_wait_h"], s["answered"]), (2.0, 2))
        self.assertEqual((s["median_open_age_h"], s["open"]), (8.0, 2))
        self.assertEqual(s["kinds"]["unknown"], 1)
        self.assertIn("| Median age of the open asks | 8.00 h (2 open) |", lines)
        self.assertIn("| Asks with no --kind (kind unknown) | 1 |", lines)

    def test_only_the_latest_tap_per_ask_that_was_not_undone_counts(self):
        rows = [{"type": "tap", "tap": "not_needed", "id": "t1", "ask_id": "a", "at": "2026-12-02T16:00:00Z"},
                {"type": "tap", "tap": "ask_sooner", "id": "t2", "ask_id": "a", "at": "2026-12-02T17:00:00Z"},
                {"type": "tap", "tap": "not_needed", "id": "t3", "ask_id": "b", "at": "2026-12-02T16:00:00Z"},
                {"type": "undo", "id": "t3"},
                {"type": "tap", "tap": "ask_sooner", "id": "t4", "ask_id": "c", "at": "2026-12-02T16:00:00Z"},
                {"type": "tap", "tap": "not_needed", "id": "t5", "ask_id": "c", "at": "2026-12-02T18:00:00Z"},
                {"type": "undo", "id": "t5"},
                {"type": "tap", "tap": "not_needed", "id": "t6", "ask_id": "d", "at": "2026-12-02T16:00:00Z"}]
        self.answers.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual({k: r["id"] for k, r in desk.latest_taps(self.answers).items()},
                         {"a": "t2", "c": "t4", "d": "t6"})
        code, out, _ = self.audit("--json")
        self.assertEqual(json.loads(out)["taps"], {"ask_sooner": 2, "not_needed": 1})

    def test_no_taps_yet_says_so(self):
        self.answers.write_text("")
        code, out, _ = self.audit()
        self.assertIn("| Taps, portal-wide (all machines' asks) | none recorded yet (the portal taps, ^72ev) |", out)

    def test_tell_lead_sends_one_line_to_the_desks_lead(self):
        world = self.tmp / "hc-world"
        (world / "ls.json").write_text(json.dumps({"machines": [], "terminals": [
            {"address": "t54", "name": "tooling-lead"}]}))
        (world / "labels.json").write_text(json.dumps(
            {"t54": {"desk": str(self.d), "role": "lead", "lead_proof": "ok"}}))
        (world / "get" / "t54.json").write_text(json.dumps({"name": "tooling-lead"}))
        self.cd(self.d)
        code, _, err = self.audit("--tell-lead")
        self.assertEqual(code, 2)
        self.assertIn("--tell-lead goes with --write", err)
        code, out, err = self.audit("--write", str(self.d / "projects" / "request-audit"), "--tell-lead")
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("told t54", out)
        sends = [json.loads(l) for l in (world / "sends.jsonl").read_text().splitlines()]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]["target"], "t54")
        line = sends[0]["text"]
        self.assertIn("2 requests, 3 asks, 2 of them note-linked (67%); 1.0 note-linked asks per request that "
                      "caused asks (target <1.5)", line)
        self.assertIn("1 regex-flagged confirmations (50%", line)
        self.assertIn("median answered wait 2.0 h, median open age -", line)
        self.assertNotIn("\n", line)


class AskFilingWords(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "scratch"
        call("init", str(self.d), "--space", "Scratch", "--title", "scratch")
        self.cd(self.d)

    def test_decision_options_require_an_explicit_actor(self):
        question = "Which release should we use?\ndesk currently uses the old config."
        for option in ("A: Keep it", "A: I will keep it", "A: Keep it (I run the command)",
                       "A: You choose (I run it)", "A: The result will be available tomorrow"):
            with self.subTest(option=option):
                code, _, err = call("ask", "--key", "release", "--kind", "decision", "--option", option, stdin=question)
                self.assertEqual(code, 2)
                self.assertIn("option A must start with 'You ...' or '<Desk> will ...'", err)
                self.assertFalse((self.d / "ASKS" / "release.json").exists())
        code, _, err = call("ask", "--key", "release", "--kind", "decision",
                            "--option", "A: Tooling / release will keep it",
                            "--option", "B: You choose the next release", stdin=question)
        self.assertEqual((code, err), (0, ""))

    def test_hands_requires_fenced_commands_and_done_instead_of_options(self):
        question = "Check the version\nYou run this on your Mac:\n"
        block = "```sh\ngit --version\n```\n"
        cases = (
            ((), question + "Check the version in Terminal.", "needs a fenced code block"),
            ((), question + "```sh\n\n```", "needs a fenced code block"),
            ((), question + "```text\nOpen the app.\n```", "needs a fenced code block"),
            ((), question + "```sh\ngit --version", "put shell commands in a fenced code block"),
            ((), question + block + "1. gh api /installation/repositories", "put shell commands in a fenced code block"),
            ((), question + block + "Then run `git status`.", "put shell commands in a fenced code block"),
            ((), question + block + "Then run git status.", "put shell commands in a fenced code block"),
            ((), question + block + "env MODE=test git status", "put shell commands in a fenced code block"),
            (("--option", "A: You check it"), question + block, "leave out --option"),
        )
        for flags, text, problem in cases:
            with self.subTest(text=text, flags=flags):
                code, _, err = call("ask", "--key", "version", "--kind", "hands", *flags, stdin=text)
                self.assertEqual(code, 2)
                self.assertIn(problem, err)
                self.assertFalse((self.d / "ASKS" / "version.json").exists())
        code, _, err = call("ask", "--key", "version", "--kind", "hands", stdin=question + block)
        self.assertEqual((code, err), (0, ""))

    def test_gui_only_hands_takes_numbered_steps_without_shell(self):
        question = ("Allow the bot to manage topics\nIn Telegram on your phone:\n"
                    "1. Open the group and then Administrators.\n2. Turn on Manage Topics and save.")
        code, _, err = call("ask", "--key", "gui", "--kind", "hands", stdin=question)
        self.assertEqual((code, err), (0, ""))
        code, _, err = call("ask", "--key", "mixed", "--kind", "hands",
                            stdin=question + "\n3. git status")
        self.assertEqual(code, 2)
        self.assertIn("put shell commands in a fenced code block", err)

    def test_open_asks_are_listed_and_repaired_with_warnings(self):
        code, _, err = call("ask", "--key", "legacy", "--kind", "hands",
                            stdin="Check the version\n```sh\ngit --version\n```")
        self.assertEqual((code, err), (0, ""))
        path = self.d / "ASKS" / "legacy.json"
        record = json.loads(path.read_text())
        record["question"] = "Check the version\ngit --version"
        record["options"] = ["A: Check it"]
        path.write_text(json.dumps(record))
        before = path.read_bytes()
        code, out, err = call("ask", "--list")
        self.assertEqual(code, 0)
        self.assertIn("legacy: asked", out)
        self.assertIn("warning: legacy: a hands ask uses Done", err)
        self.assertIn("warning: legacy: put shell commands", err)
        self.assertEqual(path.read_bytes(), before)
        code, out, err = call("ask", "--key", "legacy", stdin="")
        self.assertEqual(code, 0)
        self.assertIn("already open", out)
        self.assertIn("warning: legacy:", err)

    def test_fyi_is_exempt(self):
        code, _, err = call("ask", "--key", "version", "--fyi", stdin="Version checked\ngit --version")
        self.assertEqual((code, err), (0, ""))
        code, _, err = call("ask", "--list")
        self.assertEqual((code, err), (0, ""))
