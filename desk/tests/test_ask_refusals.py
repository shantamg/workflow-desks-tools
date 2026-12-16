# Review source
'test ask refusals'
import argparse
import json
import os
from unittest import mock

from test_desk import TmpCase, call, desk
from test_ready_leads import World

TIMER = {"INVOCATION_ID": "0123456789abcdef" * 2}
HANDS = ("--kind", "hands", "--option", "A: Got it", "--option", "B: Remind me later")
HANDS_TEXT = "Check the gate codes\nYou asked to be reminded today.\n- Look at the new codes.\n"

SAMPLE = "Check the library schedule\nAsk about the next book club meeting."
SAMPLE_OPTIONS = ("--option", "A: Got it", "--option", "B: Look up the date")
TOP = "; ".join(f"SAMPLE-GATEWAY-{i}: " + "TypeError: Cannot read properties of undefined (reading 'x') in y"[:60]
                for i in range(5))
STORM = (f"Sentry error storm: 12 new production issues in the last hour (sample-gateway, sample-mobile). First: {TOP}. "
         "https://demo-site.example.org/issues/?environment=production&statsPeriod=1h")
STORM_REASON = "down: Sentry error storm, 12 new production issues in sample-gateway since 2026-12-10T16:10:00Z"

PRODUCT = ("Product production error in Sentry: PRODUCT-FRONTEND-1A (error, new)\n\n"
          "Title: TypeError: Cannot read properties of undefined (reading 'map')\nCulprit: app/components/BadgeReview\n"
          "Last hour: 25 events, 4 users. All time: 25 events, 4 users.\n"
          "First seen: 2026-12-10T16:40:00Z\nLast seen: 2026-12-10T17:00:00Z\n\n"
          "https://tracker.example.invalid/issues/123456/\n")
PRODUCT_REASON = ("down: errors spike, site up: Product Sentry PRODUCT-FRONTEND-1A (error, new): "
                 "4 users, 25 events in the last hour")
CONFIRM = ("--kind", "plan")
CONFIRM_TEXT = "Merge the release branch\nIt is ready: {n} checks passed.\n"


class AskRefusals(TmpCase, World):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.d = self.tmp / "desks" / "scratch"
        self.assertEqual(call("init", str(self.d), "--space", "Scratch", "--title", "scratch")[0], 0)
        self.cd(self.d)

    def ask(self, *argv, stdin, env=None, unit="desk-scratch--remind.service"):
        with mock.patch.dict(os.environ, env or {}), mock.patch.object(desk, "systemd_unit", return_value=unit):
            return call("ask", *argv, stdin=stdin)

    def lead(self):
        self.term("t1", role="lead", desk=str(self.d))

    def records(self):
        return [json.loads(p.read_text()) for p in sorted((self.d / "ASKS" / "refused").glob("*.json"))]

    def now(self):
        return dict(desk.parse_sections((self.d / "STATUS.md").read_text()))["Now"]

    def handups(self):
        return sorted((self.d / "OUTBOX").glob("*.md"))

    def test_an_agent_terminal_is_refused_as_today_and_nothing_is_kept(self):
        status = (self.d / "STATUS.md").read_text()
        code, out, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env={"HC_TERMINAL_ID": "t9"})
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "desk: a hands ask uses Done; leave out --option; "
                              "a hands ask needs a fenced code block or numbered GUI steps\n")
        self.assertFalse((self.d / "ASKS" / "refused").exists())
        self.assertEqual((self.d / "STATUS.md").read_text(), status)

    def test_a_wrapped_call_with_no_terminal_is_still_refused_and_kept(self):
        code, _, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT)
        self.assertEqual(code, 2)
        self.assertIn("desk: a hands ask uses Done; leave out --option", err)
        self.assertFalse((self.d / "ASKS" / "gate-codes.json").exists())
        [record] = self.records()
        self.assertEqual((record["caller"], record["key"], record["question"], record["count"]),
                         ("unknown", "gate-codes", HANDS_TEXT, 1))
        self.assertIn("from a call with no terminal was refused: a hands ask uses Done", self.now())

    def test_an_invocation_id_outside_a_service_does_not_make_a_caller_scheduled(self):

        code, _, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env=TIMER, unit=None)
        self.assertEqual(code, 2)
        self.assertIn("desk: a hands ask uses Done; leave out --option", err)
        self.assertFalse((self.d / "ASKS" / "gate-codes.json").exists())
        [record] = self.records()
        self.assertEqual(record["caller"], "unknown")

    def test_a_terminal_outranks_the_flag_and_every_id(self):
        status = (self.d / "STATUS.md").read_text()
        firing = {"DESK_REMINDER_FIRING": TIMER["INVOCATION_ID"]}
        for flag in ((), ("--scheduled",)):
            for env in ({}, TIMER, firing, dict(TIMER, **firing)):
                for unit in ("desk-scratch--remind.service", None):
                    with self.subTest(flag=flag, env=env, unit=unit):
                        code, out, err = self.ask("--key", "gate-codes", *flag, *HANDS, stdin=HANDS_TEXT,
                                                  env=dict(env, HC_TERMINAL_ID="t9"), unit=unit)
                        self.assertEqual((code, out), (2, ""))
                        self.assertEqual(err, "desk: a hands ask uses Done; leave out --option; "
                                              "a hands ask needs a fenced code block or numbered GUI steps\n")
                        self.assertEqual(list((self.d / "ASKS").glob("**/*.json")), [])
                        self.assertEqual((self.d / "STATUS.md").read_text(), status)

    def test_a_forwarded_ask_keeps_the_class_it_had_where_it_was_made(self):

        code, _, err = self.ask("--key", "gate-codes", "--scheduled", *HANDS, stdin=HANDS_TEXT,
                                env={"DESK_ASK_CALLER": "agent"})
        self.assertEqual(code, 2)
        self.assertIn("desk: a hands ask uses Done; leave out --option", err)
        self.assertEqual(list((self.d / "ASKS").glob("**/*.json")), [])
        code, _, err = self.ask("--key", "gate-codes", "--scheduled", *HANDS, stdin=HANDS_TEXT,
                                env={"DESK_ASK_CALLER": "unknown"})
        self.assertEqual(code, 2)
        self.assertEqual([r["caller"] for r in self.records()], ["unknown"])
        code, _, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env={"DESK_ASK_CALLER": "scheduled"})
        self.assertEqual(code, 0, err)
        self.assertTrue((self.d / "ASKS" / "gate-codes.json").exists())

    def test_forwarding_sends_the_class_decided_here(self):
        args = argparse.Namespace(attach=None, mac_run=None, close=None, review=None, retract=False, test=False,
                                  key="gate-codes", asked_for="Scratch / t9 (here/t9)", scheduled=True)
        for env, unit, sent in (({"HC_TERMINAL_ID": "t9"}, None, "agent"), (TIMER, None, "scheduled"),
                                (dict(TIMER, HC_TERMINAL_ID="t9"), "desk-scratch--remind.service", "agent")):
            with self.subTest(env=env), mock.patch.dict(os.environ, env), \
                    mock.patch.object(desk, "systemd_unit", return_value=unit), \
                    mock.patch.object(desk.subprocess, "run") as run:
                run.return_value = mock.Mock(stdout="", stderr="", returncode=0)
                desk.forward_ask(args, ["ask", "--scheduled", "--key", "gate-codes"], self.d, "other-bot", "here")
                [command] = [c.args[0] for c in run.call_args_list]
                self.assertIn(f"os.environ['DESK_ASK_CALLER'] = {sent!r}; ", command[command.index("-c") + 1])

    def test_a_question_that_is_not_utf_8_is_still_refused_kept_and_told_once(self):
        self.lead()
        for n, question in enumerate(("Merge the release branch caf\udcc3\nIt is ready: 12 checks passed.\n",
                                      "Merge the release branch\nIt is ready: caf\udcc3 checks passed.\n")):
            for firing in range(2):
                with self.subTest(question=question, firing=firing):
                    code, _, err = self.ask("--key", f"release-{n}{firing}", *CONFIRM, stdin=question, env=TIMER)
                    self.assertEqual(code, 2)
                    self.assertIn("desk: refused: the title asks him to confirm ('Merge')", err)
                    self.assertNotIn("Traceback", err)
        self.assertEqual([r["count"] for r in self.records()], [2, 2])
        self.assertEqual(len(self.sends()), 2)

    def test_a_filed_ask_whose_lead_cannot_be_told_is_handed_up(self):
        code, _, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env=TIMER)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.d / "ASKS" / "gate-codes.json").exists())
        [handup] = self.handups()
        self.assertIn("was filed with shape problems: a hands ask uses Done", handup.read_text())
        self.assertEqual(self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env=TIMER)[0], 0)
        self.assertEqual(len(self.handups()), 1)

    def test_a_timer_rule_refusal_is_kept_listed_and_nudged(self):
        self.lead()
        question = CONFIRM_TEXT.format(n=12)
        code, _, err = self.ask("--key", "release", *CONFIRM, stdin=question, env=TIMER)
        self.assertEqual(code, 2)
        self.assertIn("desk: refused: the title asks him to confirm ('Merge')", err)
        self.assertFalse((self.d / "ASKS" / "release.json").exists())
        [record] = self.records()
        self.assertEqual(record["question"], question)
        self.assertEqual(record["argv"], ["ask", "--key", "release", *CONFIRM])
        self.assertEqual((record["caller"], record["invocation_id"], record["priority"]),
                         ("scheduled", TIMER["INVOCATION_ID"], 3))
        self.assertTrue(record["refusal"].startswith("refused: the title asks him to confirm"))
        self.assertIn("`desk ask --key release` from ", self.now())
        [sent] = self.sends()
        self.assertEqual(sent["target"], "t1")
        self.assertTrue(sent["text"].startswith("[desk ask] `desk ask --key release` from "))
        self.assertEqual(self.handups(), [])

    def test_a_retry_with_a_new_key_and_body_counts_and_tells_no_one_again(self):
        self.lead()
        for key, n in (("pager-20261210t1600z", 12), ("pager-20261210t1615z", 13)):
            code, _, err = self.ask("--key", key, *CONFIRM, stdin=CONFIRM_TEXT.format(n=n), env=TIMER)
            self.assertEqual(code, 2, err)
        [record] = self.records()
        self.assertEqual(record["count"], 2)
        self.assertEqual(record["key"], "pager-20261210t1600z")
        self.assertEqual(self.now().count("was refused"), 1)
        self.assertEqual(len(self.sends()), 1)

    def test_a_priority_1_refusal_is_handed_up_even_with_a_lead(self):
        self.lead()
        code, _, err = self.ask("--key", "storm", "--priority", "1", stdin="Sentry storm\nTwelve issues.\n",
                                env=TIMER)
        self.assertEqual(code, 2)
        self.assertIn("--priority 1 needs --reason", err)
        self.assertEqual(len(self.sends()), 1)
        [handup] = self.handups()
        text = handup.read_text()
        self.assertIn("kind: systemic", text)
        self.assertIn("--priority 1 needs --reason", text)
        self.assertIn("Sentry storm\nTwelve issues.", text)

    def close_key(self, key):
        code, _, err = self.ask("--key", key, "--fyi", stdin="Gate codes changed\nNew codes are in the binder.\n",
                                env={"HC_TERMINAL_ID": "t9"})
        self.assertEqual(code, 0, err)
        path = self.d / "ASKS" / f"{key}.json"
        ask = json.loads(path.read_text())
        ask.update(state="closed", closed_at="2026-12-10T12:00:00Z", answer="OK")
        path.write_text(json.dumps(ask))

    def test_the_same_refusal_at_a_higher_priority_is_handed_up(self):
        self.lead()
        self.close_key("gate-codes")
        p3 = self.ask("--key", "gate-codes", stdin="Gate codes\nCheck them.\n", env=TIMER)
        self.assertEqual(p3[0], 2)
        self.assertIn("was closed at", p3[2])
        self.assertEqual((len(self.sends()), self.handups()), (1, []))
        p1 = ("--priority", "1", "--reason", STORM_REASON)
        self.assertEqual(self.ask("--key", "gate-codes", *p1, stdin="Gate codes\nCheck them now.\n", env=TIMER)[0], 2)
        [record] = self.records()
        self.assertEqual((record["count"], record["priority"]), (2, 1))
        [handup] = self.handups()
        self.assertIn("now at priority 1", handup.read_text())
        self.assertEqual(len(self.sends()), 1)
        self.assertEqual(self.now().count("was refused"), 1)
        for argv in (p1, ()):
            self.assertEqual(self.ask("--key", "gate-codes", *argv, stdin="Gate codes\nCheck.\n", env=TIMER)[0], 2)
        self.assertEqual((self.records()[0]["count"], len(self.handups()), len(self.sends())), (4, 1, 1))

    def forward(self, outcome, env=TIMER):

        real = desk.subprocess.run

        def fake(command, *a, **k):
            if "exec" not in command:
                return real(command, *a, **k)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        with mock.patch.object(desk, "ask_target", return_value=("far-bot", self.tmp / "far")), \
                mock.patch.object(desk.subprocess, "run", side_effect=fake):
            return self.ask("--key", "gate-codes", "--desk", "Far / far", stdin=HANDS_TEXT, env=env)

    def test_any_forwarding_failure_is_kept_at_the_callers_desk_with_its_question(self):
        failures = {
            "hc exits 1": desk.subprocess.CompletedProcess([], 1, "", "hc: no route to far-bot\n"),
            "hc exits 255": desk.subprocess.CompletedProcess([], 255, "", ""),
            "argparse there": desk.subprocess.CompletedProcess([], 2, "", "usage: desk\ndesk: error: bad --kind\n"),
            "timeout": desk.subprocess.TimeoutExpired(["hc"], 55),
            "no hc": FileNotFoundError(2, "No such file", "hc"),
            "anything else": RuntimeError("boom"),
        }
        self.lead()
        for n, (name, outcome) in enumerate(failures.items()):
            with self.subTest(name):
                code, _, err = self.forward(outcome)
                self.assertEqual(code, 2)
                self.assertNotIn("Traceback", err)
                self.assertIn("far-bot", err.splitlines()[-1])
                records = self.records()
                self.assertEqual(len(records), n + 1)
                record = next(r for r in records if r["refusal"] == err.splitlines()[-1].removeprefix("desk: "))
                self.assertEqual((record["key"], record["question"], record["caller"]),
                                 ("gate-codes", HANDS_TEXT, "scheduled"))
                self.assertIn("--desk", record["argv"])
                self.assertEqual(len(self.sends()), n + 1)

    def test_an_unknown_desk_is_kept_at_the_callers_desk(self):
        self.lead()
        with mock.patch.object(desk, "ask_target", side_effect=desk.DeskError("no desk named 'nowhere'")):
            code, _, err = self.ask("--key", "gate-codes", "--desk", "nowhere", stdin=HANDS_TEXT, env=TIMER)
        self.assertEqual(code, 2)
        [record] = self.records()
        self.assertEqual((record["refusal"], record["question"]), ("no desk named 'nowhere'", HANDS_TEXT))
        self.assertEqual(len(self.sends()), 1)

    def test_a_far_desks_own_refusal_or_an_agent_is_not_kept_here(self):
        refused = desk.subprocess.CompletedProcess([], 2, "", "desk: refused: the title asks him to confirm\n")
        self.assertEqual(self.forward(refused)[0], 2)
        failed = desk.subprocess.CompletedProcess([], 1, "", "hc: no route to far-bot\n")
        self.assertEqual(self.forward(failed, env={"HC_TERMINAL_ID": "t9"}), (1, "", "hc: no route to far-bot\n"))
        self.assertEqual(self.forward(desk.subprocess.CompletedProcess([], 0, "filed\n", ""))[:2], (0, "filed\n"))
        self.assertFalse((self.d / "ASKS" / "refused").exists())

    def test_a_reserved_key_is_refused_and_kept_like_the_other_key_refusals(self):
        self.lead()
        for key in (f"{desk.ACTED_KEY_PREFIX}ci-fix", f"{desk.SCOPE_ASK_PREFIX}deploy"):
            with self.subTest(key=key):
                code, _, err = self.ask("--key", key, stdin="Gate codes\nCheck them.\n", env={"HC_TERMINAL_ID": "t9"})
                self.assertEqual(code, 2)
                self.assertIn(f"desk: --key {key}: keys starting ", err)
                self.assertFalse((self.d / "ASKS" / "refused").exists())
        code, _, err = self.ask("--key", f"{desk.ACTED_KEY_PREFIX}ci-fix", stdin="Gate codes\nCheck them.\n", env=TIMER)
        self.assertEqual(code, 2)
        self.assertIn("are kept for the reports `desk ci` files when a bot acts", err)
        self.assertFalse((self.d / "ASKS" / f"{desk.ACTED_KEY_PREFIX}ci-fix.json").exists())
        [record] = self.records()
        self.assertEqual((record["key"], record["question"], record["caller"]),
                         (f"{desk.ACTED_KEY_PREFIX}ci-fix", "Gate codes\nCheck them.\n", "scheduled"))
        self.assertIn("`desk ask --key acted-ci-fix` from ", self.now())
        self.assertEqual(len(self.sends()), 1)

    def test_a_notice_step_that_fails_leaves_the_refusal_and_its_exit_code(self):
        self.lead()
        with mock.patch.object(desk, "nudge_lead", side_effect=RuntimeError("hc exploded")):
            code, out, err = self.ask("--key", "release", *CONFIRM, stdin=CONFIRM_TEXT.format(n=1), env=TIMER)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("desk ask: warning: could not nudge the lead: RuntimeError: hc exploded", err)
        self.assertTrue(err.splitlines()[-1].startswith("desk: refused: the title asks him to confirm ('Merge')"))
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(len(self.handups()), 1)

    def test_only_the_new_ask_path_keeps_a_refusal(self):
        for argv in (("--close", "nothing-here"), ("--withdraw", "nothing-here"), ("--list", "--pr", "a/b#1")):
            with self.subTest(argv=argv):
                self.assertEqual(self.ask(*argv, stdin="", env=TIMER)[0], 2)
        self.assertFalse((self.d / "ASKS" / "refused").exists())

    def assert_filed_with_problems(self, key, err, *problems, source="timer desk-scratch--remind.service"):
        ask = json.loads((self.d / "ASKS" / f"{key}.json").read_text())
        self.assertEqual(ask["state"], "open")
        for problem in problems:
            self.assertIn(f"desk ask: warning: {key}: {problem}", err)
            self.assertIn(problem, "; ".join(ask["shape_problems"]))
        self.assertIn(f"`desk ask --key {key}` from {source} was filed with shape problems: ", self.now())
        [record] = [r for r in self.records() if r.get("filed")]
        self.assertEqual((record["key"], record["count"]), (key, 1))
        return ask

    def test_a_timer_files_a_hands_ask_with_options_and_tells_the_lead(self):
        self.lead()
        code, out, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT, env=TIMER)
        self.assertEqual(code, 0, err)
        self.assertIn("wrote ", out)
        self.assert_filed_with_problems("gate-codes", err, "a hands ask uses Done; leave out --option",
                                        "a hands ask needs a fenced code block or numbered GUI steps")
        [sent] = self.sends()
        self.assertIn("was filed with shape problems: a hands ask uses Done", sent["text"])
        self.assertEqual(self.handups(), [])
        code, out, err = self.ask("--key", "gate-codes", *HANDS, stdin=HANDS_TEXT + "- And the old ones.\n", env=TIMER)
        self.assertEqual(code, 0, err)
        self.assertIn("rewrote the question", out)
        ask = json.loads((self.d / "ASKS" / "gate-codes.json").read_text())
        self.assertTrue(ask["question"].endswith("- And the old ones."))
        self.assertIn("a hands ask uses Done; leave out --option", ask["shape_problems"])
        self.assertEqual(len(self.sends()), 1)

    def test_cron_with_the_scheduled_flag_files_it_the_same_way(self):
        code, _, err = self.ask("--key", "gate-codes", "--scheduled", *HANDS, stdin=HANDS_TEXT)
        self.assertEqual(code, 0, err)
        ask = self.assert_filed_with_problems("gate-codes", err, "a hands ask uses Done; leave out --option",
                                              source="a scheduled run")
        self.assertEqual(ask["kind"], "hands")
        self.assertEqual(len(self.handups()), 1)

    def test_a_timer_files_the_577_character_storm_page(self):
        self.assertEqual(len(STORM), 577)
        code, _, err = self.ask("--key", "sample-sentry-storm-20261210t163500z", "--priority", "1", "--reason",
                                STORM_REASON, "--option", "OK, looking", stdin=STORM, env=TIMER)
        self.assertEqual(code, 0, err)
        ask = self.assert_filed_with_problems("sample-sentry-storm-20261210t163500z", err,
                                              "the title (first line) is 577 characters; the limit is 90")
        self.assertEqual((ask["priority"], ask["question"]), (1, STORM))

    def test_the_gate_reminder_that_failed_is_filed_with_warnings(self):
        code, _, err = self.ask("--key", "remind-library", "--kind", "hands", "--priority", "3", *SAMPLE_OPTIONS,
                                stdin=SAMPLE, env=TIMER)
        self.assertEqual(code, 0, err)
        ask = self.assert_filed_with_problems("remind-library", err, "a hands ask uses Done; leave out --option")
        self.assertEqual(ask["question"], SAMPLE.strip())

    def test_check_passes_a_good_ask_and_writes_nothing(self):
        self.lead()
        status = (self.d / "STATUS.md").read_text()
        question = "Gate codes: keep the old ones or print new badges?\nThe office changed both codes on Dec 8.\n"
        argv = ("--key", "gate-codes", "--kind", "decision", "--option", "A: You keep the old codes",
                "--option", "B: Gate will print new badges")
        for env in ({}, TIMER, {"HC_TERMINAL_ID": "t9"}):
            with self.subTest(env=env):
                code, out, err = self.ask("--check", *argv, stdin=question, env=env)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, f"desk ask --check: would file {self.d / 'ASKS' / 'gate-codes.json'}; "
                                      "nothing was written\n")
        self.assertEqual(list((self.d / "ASKS").glob("**/*")) if (self.d / "ASKS").exists() else [], [])
        self.assertEqual((self.d / "STATUS.md").read_text(), status)
        self.assertEqual((self.sends(), self.handups()), ([], []))
        self.assertEqual(self.ask(*argv, stdin=question, env=TIMER)[0], 0)

    def test_a_timer_ask_for_a_desk_it_cannot_reach_is_kept_at_its_own_desk(self):
        far = self.tmp / "far" / "desk"
        desk.write_json(desk.DESK_ROOT / "hq" / "desks.json", {"desks": [
            {"path": str(self.d), "machine": desk.machine_name()}, {"path": str(far), "machine": "other-bot"}]})
        with mock.patch.object(desk, "forward_ask", side_effect=desk.DeskError("could not reach --desk far on other-bot")):
            code, _, err = self.ask("--key", "gate-codes", "--fyi", "--desk", str(far), stdin=HANDS_TEXT, env=TIMER)
        self.assertEqual(code, 2)
        self.assertIn("could not reach --desk far on other-bot", err)
        [record] = self.records()
        self.assertEqual((record["key"], record["question"]), ("gate-codes", HANDS_TEXT))

    def test_check_gives_the_verdict_of_the_real_call_for_its_caller(self):
        self.lead()
        status = (self.d / "STATUS.md").read_text()
        cases = {
            "shape, before the write": ("gate-codes", HANDS, HANDS_TEXT),
            "shape, in ask_open": ("storm", ("--priority", "1", "--reason", STORM_REASON, "--option", "OK, looking"),
                                   STORM),
            "shape, the failed Gate reminder": ("remind-library", ("--kind", "hands", "--priority", "3", *SAMPLE_OPTIONS),
                                                SAMPLE),
            "shape, the Product pager": ("product-sentry-1a", ("--priority", "1", "--reason", PRODUCT_REASON), PRODUCT),
            "rule": ("release", CONFIRM, CONFIRM_TEXT.format(n=3)),
        }
        for name, (key, argv, question) in cases.items():
            with self.subTest(name):
                real = self.ask("--key", key, *argv, stdin=question, env={"HC_TERMINAL_ID": "t9"})
                self.assertEqual(real[0], 2)
                self.assertIn("desk: ", real[2])
                for env in ({"HC_TERMINAL_ID": "t9"}, {}):
                    self.assertEqual(self.ask("--check", "--key", key, *argv, stdin=question, env=env), real)
                code, out, err = self.ask("--check", "--key", key, *argv, stdin=question, env=TIMER)
                if name == "rule":
                    self.assertEqual((code, out, err), real)
                else:
                    self.assertEqual(code, 0, err)
                    self.assertIn("would file", out)
                    self.assertIn(f"desk ask: warning: {key}: ", err)
        self.assertEqual(list((self.d / "ASKS").glob("**/*.json")), [])
        self.assertFalse((self.d / "ASKS" / "refused").exists())
        self.assertEqual((self.d / "STATUS.md").read_text(), status)
        self.assertEqual((self.sends(), self.handups()), ([], []))

    def test_check_goes_only_with_a_new_ask(self):
        for argv in (("--close", "x"), ("--withdraw", "x"), ("--list",), ("--key", "x", "--approved", "y"),
                     ("--review", "2026-12-10/meeting")):
            with self.subTest(argv=argv):
                code, _, err = self.ask("--check", *argv, stdin="")
                self.assertEqual(code, 2)
                self.assertIn("--check goes with a new ask", err)

    def test_check_takes_per_firing_only_where_the_real_call_does(self):
        argv = ("--key", "buy-tickets", "--fyi", "--per-firing")
        text = "Buy tickets\nThe sale opens at 09:00.\n"
        real = self.ask(*argv, stdin=text, env={"HC_TERMINAL_ID": "t9"})
        self.assertEqual(real[0], 2)
        self.assertIn("--per-firing needs a systemd service invocation", real[2])
        self.assertEqual(self.ask("--check", *argv, stdin=text, env={"HC_TERMINAL_ID": "t9"}), real)
        code, out, err = self.ask("--check", *argv, stdin=text, env=TIMER)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("would file", out)
        self.assertEqual(list((self.d / "ASKS").glob("**/*.json")), [])

    def test_a_refusal_before_the_checks_of_a_new_ask_is_kept_too(self):
        status = (self.d / "STATUS.md").read_text()
        argv = ("--key", "bad-mac", "--mac-run", str(self.tmp / "missing"), "--fyi")
        text = "Run the Mac step\nIt takes a minute.\n"
        code, _, err = self.ask(*argv, stdin=text, env={"HC_TERMINAL_ID": "t9"})
        self.assertEqual((code, err), (2, "desk: --mac-run FILE goes with --key on an owner decision\n"))
        self.assertEqual((self.d / "STATUS.md").read_text(), status)
        self.assertFalse((self.d / "ASKS" / "refused").exists())
        for firing in range(2):
            code, _, err = self.ask(*argv, stdin=text, env=TIMER)
            self.assertEqual(code, 2)
            self.assertIn("desk: --mac-run FILE goes with --key on an owner decision", err)
        [record] = self.records()
        self.assertEqual((record["key"], record["question"], record["count"], record["caller"]),
                         ("bad-mac", text, 2, "scheduled"))
        self.assertIn("`desk ask --key bad-mac` from ", self.now())
        code, _, err = self.ask("--close", "bad-mac", "--reason", "x", stdin="", env=TIMER)
        self.assertEqual((code, err), (2, "desk: --close takes only --answer\n"))
        self.assertEqual(len(self.records()), 1)
