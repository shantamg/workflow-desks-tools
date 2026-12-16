# Review source
'test wrong'
import datetime as dt
import json
import os
import random
import subprocess
import unittest
from unittest import mock

from test_desk import TmpCase, call, desk


def utc_ms(text):
    return int(dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def hang_sends_to(case, target):

    real = desk.run

    def run(argv, timeout=90):
        if argv[:3] == ["hc", "send", target]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real(argv, timeout)
    desk.run = run
    case.addCleanup(setattr, desk, "run", real)


class WrongEntries(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "x"
        call("init", str(self.d), "--space", "X", "--title", "x")
        self.f = self.d / "WENT-WRONG.md"

    def entries(self):
        return [l for l in self.f.read_text().splitlines() if l.startswith("- ")]

    def test_none_records_an_ack_without_filing_an_incident(self):
        self.cd(self.d)
        self.assertEqual(call("wrong", "--none")[0], 0)
        self.assertFalse(self.f.exists())
        self.assertIsNotNone(desk.iso_ms((self.d / desk.WRONG_NONE).read_text().strip()))

    def test_first_entry_creates_the_file_with_a_header_from_a_subfolder(self):
        (self.d / "OUTBOX" / "deep").mkdir()
        self.cd(self.d / "OUTBOX" / "deep")
        code, out, _ = call("wrong", "ran the tests\n  without   gate")
        self.assertEqual((code, out), (0, f"added entry 1 to {self.f}\n"))
        text = self.f.read_text()
        self.assertTrue(text.startswith("# Went wrong: X / x. Add with `desk wrong"), text)
        (entry,) = self.entries()
        self.assertRegex(entry, r"^- \d{4}-\d\d-\d\d \d\d:\d\dZ X / no terminal \(hub-node/-\): ran the tests without gate$")
        self.assertEqual(call("wrong", "second")[1], f"added entry 2 to {self.f}\n")
        self.assertEqual(text.splitlines()[0], self.f.read_text().splitlines()[0])
        self.assertEqual(desk.untriaged_count(self.f.read_text()), 2)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_session_is_named_from_the_terminal_like_decide(self):
        world = self.tmp / "hc-world"
        (world / "get" / "t9.json").write_text(json.dumps({"name": "probe", "labels": {"space": "X"}}))
        os.environ["HC_TERMINAL_ID"] = "t9"
        self.cd(self.d)
        call("wrong", "pushed to main")
        self.assertIn(" X / probe (hub-node/t9): pushed to main", self.entries()[0])

    def test_unquoted_words_are_one_entry_and_empty_text_is_refused(self):
        self.cd(self.d)
        call("wrong", "lost", "the", "worktree")
        self.assertTrue(self.entries()[0].endswith(": lost the worktree"))
        code, _, err = call("wrong", "  ")
        self.assertEqual(code, 2)
        self.assertIn("say what went wrong", err)

    def test_outside_a_desk_is_refused(self):
        self.cd(self.tmp)
        self.assertEqual(call("wrong", "x")[0], 2)

    def test_subcommand_words_are_refused_without_writing(self):
        self.cd(self.d)
        for word in "ls list show help triage status rm del delete undo edit".split():
            for prefix in ("", "-", "--"):
                for spelling in (word, word.upper()):
                    if prefix + spelling in ("--list", "--help", "--triage"):
                        continue
                    with self.subTest(arg=prefix + spelling):
                        code, _, err = call("wrong", prefix + spelling)
                        self.assertEqual(code, 2)
                        self.assertIn("desk wrong --list", err)
                        self.assertFalse(self.f.exists())
        self.assertEqual(call("wrong", "ls failed to show the log")[0], 0)

    def test_list_uses_triage_numbers_and_filters_without_renumbering(self):
        self.cd(self.d)
        self.assertEqual(call("wrong", "--list"), (0, "", ""))
        self.assertFalse(self.f.exists())
        self.f.write_text("# log\n"
                          "- 2026-12-03 X / probe (hub-node/t9): deploy failed: timed out\n"
                          "  follow-up on a second line\n"
                          "- 2026-12-01 X / probe (hub-node/t9): test failed\n"
                          "- 2026-12-02 X / probe (hub-node/t9): ran in the wrong desk\n"
                          "- 2026-12-03 X / probe (hub-node/t9): lost the log\n")
        for n, mark, ref in (("2", "prevent", "ask-id"), ("3", "covered", ""), ("4", "one-off", "")):
            self.assertEqual(call("wrong", "--triage", n, mark, ref)[0], 0)
        before = self.f.read_bytes()
        self.assertEqual(call("wrong", "--list"), (0,
                         "2\t2026-12-01\tprevent\ttest failed\n"
                         "3\t2026-12-02\tcovered\tran in the wrong desk\n"
                         "1\t2026-12-03\tuntriaged\tdeploy failed: timed out\n"
                         "4\t2026-12-03\tone-off\tlost the log\n", ""))
        self.assertEqual(call("wrong", "--list", "--untriaged"),
                         (0, "1\t2026-12-03\tuntriaged\tdeploy failed: timed out\n", ""))
        self.assertEqual(self.f.read_bytes(), before)

    def test_list_preserves_dated_legacy_text_with_label_like_punctuation(self):
        self.cd(self.d)
        rows = [
            ("Retry (attempt 2): timed out", "Retry (attempt 2): timed out"),
            ("X / Retry (attempt 2): timed out", "X / Retry (attempt 2): timed out"),
            ("Retry (hub-node/t1b): timed out", "Retry (hub-node/t1b): timed out"),
            ("X / probe (hub-node/t1b): Retry (attempt 2): timed out", "Retry (attempt 2): timed out"),
            ("X / no terminal (hub-node/-): timed out", "timed out"),
            ("X / Build (phase 2): retry (hub-node/t42): write failed", "write failed"),
            ("X / probe (hub-node/t42): See worker (hub-node/t43): write failed",
             "See worker (hub-node/t43): write failed"),
            ("X / no terminal (hub-node/-): See worker (hub-node/t43): write failed",
             "See worker (hub-node/t43): write failed"),
        ]
        self.f.write_text("".join(f"- 2025-01-01 {raw}\n" for raw, _ in rows))
        self.assertEqual(call("wrong", "--list"), (0, "".join(
            f"{n}\t2025-01-01\tuntriaged\t{message}\n"
            for n, (_, message) in enumerate(rows, 1)
        ), ""))

    def test_list_handles_arbitrary_hand_edited_entries(self):
        self.cd(self.d)
        rng = random.Random(20261206)
        lines = ["- " + "".join(rng.choices("abc -:()[]\t012", k=rng.randrange(80))) for _ in range(100)]
        self.f.write_text("# log\n" + "\n".join(lines) + "\n")
        code, out, err = call("wrong", "--list")
        self.assertEqual((code, err), (0, ""))
        rows = [line.split("\t", 3) for line in out.splitlines()]
        self.assertEqual([int(n) for n, _, _, _ in rows], list(range(1, 101)))
        self.assertTrue(all(day == "-" and mark == "untriaged" for _, day, mark, _ in rows))

    def test_triage_marks_replace_and_count(self):
        self.cd(self.d)
        for t in ("one", "two", "three"):
            call("wrong", t)
        code, out, _ = call("wrong", "--triage", "2", "prevent", "2026-12-04-gate-misses-pnpm.md")
        self.assertEqual((code, out), (0, f"marked entry 2 prevent in {self.f}; 2 untriaged\n"
                                          "recurrence check c1: due 7 days after ^2026-12-04-gate-misses-pnpm.md "
                                          "closes (desk wrong --recur c1)\n"
                                          "note: ^2026-12-04-gate-misses-pnpm.md is not an item in STATUS.md, so c1 "
                                          "cannot fall due; prevent with the item that fixes it\n"))
        self.assertRegex(self.entries()[1], r": two \[triaged-on: \d{4}-\d\d-\d\d\] \[triage: prevent 2026-12-04-gate-misses-pnpm\.md\]$")
        call("wrong", "--triage", "2", "one-off")
        self.assertTrue(self.entries()[1].endswith(" [triage: one-off]"))
        call("wrong", "--triage", "1", "covered", "the gate hook")
        self.assertEqual(desk.untriaged_count(self.f.read_text()), 1)
        self.assertTrue(self.entries()[0].endswith(" [triage: covered the gate hook]"))

    def test_triage_refusals(self):
        self.cd(self.d)
        self.assertIn("does not exist yet", call("wrong", "--triage", "1", "covered")[2])
        call("wrong", "one")
        self.assertIn("needs the hand-up or ask id", call("wrong", "--triage", "1", "prevent")[2])
        self.assertIn("must be one of", call("wrong", "--triage", "1", "fixed")[2])
        self.assertIn("no entry 4", call("wrong", "--triage", "4", "covered")[2])
        self.assertIn("usage", call("wrong", "--triage", "1")[2])
        self.assertEqual(desk.untriaged_count(self.f.read_text()), 1)

    def test_a_hand_edited_mark_counts_as_triaged(self):
        text = ("# header\n\n- 2026-12-01 X / a (m/t1): one [triage: covered]\n"
                "- 2026-12-01 X / a (m/t1): two\nnot an entry\n- 2026-12-02 X / a (m/t1): three [triage: maybe]")
        self.assertEqual(desk.untriaged_count(text), 2)
        self.assertEqual(desk.untriaged_count(None), 0)


class WrongInMasterAndWatch(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.s4 = self.tmp / "remote" / "planner"
        call("init", str(self.s4), "--space", "Product", "--title", "planner")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": [
            {"address": "t2", "cwd": str(self.hq), "status": "done", "agent": "claude-code", "state": "live"},
            {"address": "model-node/t9", "cwd": str(self.s4), "status": "done", "agent": "claude-code",
             "state": "live", "name": "lead"}]}))
        self.labels = {"t2": {"desk": str(self.hq)},
                       "model-node/t9": {"desk": str(self.s4), "role": "lead"}}
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.hq)}, {"machine": "model-node", "path": str(self.s4)}]}))
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")

    def watch(self, at):
        return desk.watch(self.registry, self.hq, "hub-node", now=utc_ms(at), answers=self.tmp / "none.jsonl")

    def reminders(self):
        f = self.world / "sends.jsonl"
        sends = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        return [s["target"] for s in sends if s["text"].startswith(desk.WRONG_REMINDER)]

    def test_master_shows_the_untriaged_count_only_above_zero(self):
        call("master", "--registry", str(self.registry), "--out", str(self.hq))
        self.assertNotIn("Went wrong", (self.hq / "MASTER.md").read_text())
        self.cd(self.s4)
        call("wrong", "one")
        call("wrong", "two")
        call("master", "--registry", str(self.registry), "--out", str(self.hq))
        master = (self.hq / "MASTER.md").read_text()
        self.assertEqual(master.count("Went wrong, untriaged:"), 1)
        self.assertIn("Went wrong, untriaged: 2 (WENT-WRONG.md)", master.split("## Product / planner")[-1])
        call("wrong", "--triage", "1", "one-off")
        call("wrong", "--triage", "2", "covered")
        call("master", "--registry", str(self.registry), "--out", str(self.hq))
        self.assertNotIn("Went wrong", (self.hq / "MASTER.md").read_text())

    def test_one_reminder_a_day_to_each_desk_with_a_live_lead(self):
        self.watch("2026-12-04T04:00:00")
        self.assertEqual(self.reminders(), [])
        self.watch("2026-12-04T05:05:00")
        self.watch("2026-12-04T05:07:00")
        self.watch("2026-12-04T06:59:00")
        self.assertEqual(self.reminders(), ["model-node/t9"])
        state = json.loads((self.hq / "data" / desk.WRONG_REMINDER_STATE).read_text())
        self.assertEqual(state, {f"model-node:{self.s4}": {"at": utc_ms("2026-12-04T05:05:00"), "day": "2026-12-03"}})
        self.watch("2026-12-05T05:00:00")
        self.assertEqual(self.reminders(), ["model-node/t9", "model-node/t9"])
        self.assertTrue(desk.WRONG_REMINDER.startswith(desk.WATCH_MARK))
        self.assertEqual(desk.prompt_kind(desk.WRONG_REMINDER), "agent")

    def test_a_failed_send_is_tried_again_and_quiet_desks_are_skipped(self):
        (self.world / "refuse_send").write_text("t9 is blocked")
        self.watch("2026-12-04T06:00:00")
        state = self.hq / "data" / desk.WRONG_REMINDER_STATE
        self.assertEqual(json.loads(state.read_text()) if state.exists() else {}, {})
        self.assertIn("wrong reminder not sent to model-node/t9", (desk.STATE_DIR / "watch.log").read_text())
        (self.world / "refuse_send").unlink()
        self.watch("2026-12-04T06:02:00")
        self.assertEqual(self.reminders(), ["model-node/t9"])
        reg = json.loads(self.registry.read_text())
        reg["desks"][1]["quiet"] = True
        self.registry.write_text(json.dumps(reg))
        self.watch("2026-12-05T06:00:00")
        self.assertEqual(self.reminders(), ["model-node/t9"])

    def test_a_hung_send_costs_the_desks_before_it_nothing(self):
        self.labels["t2"]["role"] = "lead"
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        hang_sends_to(self, "model-node/t9")
        for at in ("2026-12-04T06:00:00", "2026-12-04T06:02:00", "2026-12-04T06:04:00"):
            self.watch(at)
        self.assertEqual(self.reminders(), ["t2"])
        state = json.loads((self.hq / "data" / desk.WRONG_REMINDER_STATE).read_text())
        self.assertEqual(state, {f"hub-node:{self.hq}": {"at": utc_ms("2026-12-04T06:00:00"), "day": "2026-12-03"}})
        log = (desk.STATE_DIR / "watch.log").read_text()
        self.assertEqual(log.count("wrong reminder not sent to model-node/t9"), 3)
        self.assertIn("TimeoutExpired", log)

    def test_of_two_live_leads_the_newest_gets_it(self):
        ls = json.loads((self.world / "ls.json").read_text())
        ls["terminals"].insert(1, {"address": "model-node/t12", "cwd": str(self.s4), "status": "done",
                                   "agent": "claude-code", "state": "live", "name": "lead-renew"})
        (self.world / "ls.json").write_text(json.dumps(ls))
        self.labels["model-node/t12"] = {"desk": str(self.s4), "role": "lead"}
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        for addr, created in (("model-node_t9", 1), ("model-node_t12", 2)):
            (self.world / "get" / f"{addr}.json").write_text(json.dumps({"created_ms": created, "state": "live"}))
        self.watch("2026-12-04T06:00:00")
        self.assertEqual(self.reminders(), ["model-node/t12"])

    def test_ranked_reference_preview_is_opt_in_and_capped(self):
        path = desk.Path.home() / ".codex" / "sessions" / "2026" / "12" / "06" / "rollout-reviewed.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "session_meta", "payload": {"cwd": str(self.s4)}}]
        prompts = [f"Unrelated fixture {n}" for n in range(25)] + [
            '<hc from="t2 HQ">This was wrong. Use the other option instead.',
            'Actually, the first choice was wrong.',
            '<hc from="t20 verify-fixture">DECISION: the lead needs to check a boundary.',
            "[desk watch] Review what went wrong",
        ]
        lines.extend({"type": "event_msg", "timestamp": "2026-12-06T23:00:00Z",
                      "payload": {"type": "user_message", "message": prompt}} for prompt in prompts)
        lines.append({"type": "response_item", "timestamp": "2026-12-06T23:00:00Z",
                      "payload": {"type": "function_call_output", "output": "Permission denied"}})
        lines.append({"type": "response_item", "timestamp": "2026-12-06T23:00:00Z",
                      "payload": {"type": "function_call", "arguments": json.dumps({"cmd": "desk ask --withdraw trial"})}})
        path.write_text("".join(json.dumps(row) + "\n" for row in lines))
        self.watch("2026-12-07T05:00:00")
        sends = self.world / "sends.jsonl"
        message = next(x["text"] for x in map(json.loads, sends.read_text().splitlines())
                       if x["text"].startswith(desk.WRONG_REMINDER))
        self.assertNotIn("rollout-reviewed.jsonl", message)

        reg = json.loads(self.registry.read_text())
        reg["desks"][1]["wrong_transcript_refs"] = True
        self.registry.write_text(json.dumps(reg))

        sent = self.hq / "data" / desk.WRONG_REMINDER_STATE
        sent.write_text("{}")
        self.watch("2026-12-07T05:02:00")
        message = [x["text"] for x in map(json.loads, sends.read_text().splitlines())
                   if x["text"].startswith(desk.WRONG_REMINDER)][-1]
        self.assertEqual(message.count("rollout-reviewed.jsonl:"), 20)
        self.assertIn("11 other reference(s) not shown.", message)
        categories = ["lead-correction", "verifier-decision", "tool-denial", "ask-withdrawal", "lead-user-message"]
        self.assertEqual([message.index("\n" + name + "\n") for name in categories],
                         sorted(message.index("\n" + name + "\n") for name in categories))
        self.assertNotIn("Unrelated fixture", message)
        self.assertNotIn("the first choice was wrong", message)

    def test_changed_desk_is_not_flagged_and_unchanged_desk_is_flagged_once(self):
        self.labels["t2"]["role"] = "lead"
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        self.watch("2026-12-07T05:00:00")
        self.assertCountEqual(self.reminders(), ["t2", "model-node/t9"])
        changed = self.hq / "WENT-WRONG.md"
        changed.write_text("- 2026-12-07 an incident\n")
        at = utc_ms("2026-12-07T06:00:00") / 1000
        os.utime(changed, (at, at))
        self.watch("2026-12-07T07:59:00")
        self.watch("2026-12-07T08:00:00")
        self.watch("2026-12-07T08:02:00")
        sends = map(json.loads, (self.world / "sends.jsonl").read_text().splitlines())
        flags = [s for s in sends if "did not answer its went-wrong reminder" in s["text"]]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]["target"], "t2")
        self.assertIn(f"model-node:{self.s4}", flags[0]["text"])
        self.assertNotIn(f"hub-node:{self.hq}", flags[0]["text"])
        self.watch("2026-12-08T05:10:00")
        sends = list(map(json.loads, (self.world / "sends.jsonl").read_text().splitlines()))
        recent = next(s["text"] for s in reversed(sends) if s["target"] == "model-node/t9")
        self.assertIn("since the last reminder (2026-12-07T05:00:00Z UTC, 2026-12-06 21:00 PST)", recent)
        self.assertIn("through now, including overnight", recent)

    def hq_flags(self):
        sends = map(json.loads, (self.world / "sends.jsonl").read_text().splitlines())
        return [s["text"] for s in sends if "did not answer its went-wrong reminder" in s["text"]]

    def test_late_none_does_not_cancel_the_deadline(self):
        self.watch("2026-12-07T05:00:00")
        marker = self.s4 / desk.WRONG_NONE
        marker.write_text("2026-12-07T08:01:00Z\n")
        at = utc_ms("2026-12-07T08:01:00") / 1000
        os.utime(marker, (at, at))
        self.watch("2026-12-07T08:02:00")
        self.watch("2026-12-07T08:04:00")
        self.assertEqual(len(self.hq_flags()), 1)

    def test_unavailable_hq_does_not_block_the_next_reminder(self):
        self.watch("2026-12-07T05:00:00")
        real_run = desk.run

        def refuse_hq(argv, timeout=90):
            if argv[:3] == ["hc", "send", "t2"]:
                return subprocess.CompletedProcess(argv, 1, "", "HQ unavailable")
            return real_run(argv, timeout)

        with mock.patch.object(desk, "run", refuse_hq):
            self.watch("2026-12-07T08:02:00")
            self.watch("2026-12-08T05:00:00")
        self.assertEqual(self.reminders(), ["model-node/t9", "model-node/t9"])
        self.watch("2026-12-08T05:02:00")
        self.watch("2026-12-08T05:04:00")
        self.assertEqual(len(self.hq_flags()), 1)

    def test_hq_lookup_timeout_does_not_block_the_next_reminder(self):
        self.watch("2026-12-07T05:00:00")
        real_run = desk.run
        lookup = ["hc", "ls", "--json", "--label", f"desk={self.hq}"]

        def timeout_hq(argv, timeout=90):
            if argv == lookup:
                raise subprocess.TimeoutExpired(argv, timeout)
            return real_run(argv, timeout)

        with mock.patch.object(desk, "run", timeout_hq):
            self.watch("2026-12-07T08:02:00")
            self.watch("2026-12-08T05:00:00")
        self.assertEqual(self.reminders(), ["model-node/t9", "model-node/t9"])
        self.watch("2026-12-08T05:02:00")
        self.assertEqual(len(self.hq_flags()), 1)

    def test_summer_reminder_keeps_2100_pacific_and_none_satisfies_it(self):
        self.watch("2026-07-01T03:59:00")
        self.assertEqual(self.reminders(), [])
        self.watch("2026-07-01T04:00:00")
        self.assertEqual(self.reminders(), ["model-node/t9"])
        marker = self.s4 / desk.WRONG_NONE
        marker.write_text("2026-07-01T05:00:00Z\n")
        at = utc_ms("2026-07-01T05:00:00") / 1000
        os.utime(marker, (at, at))
        self.watch("2026-07-01T07:01:00")
        record = json.loads((self.hq / "data" / desk.WRONG_REMINDER_STATE).read_text())
        self.assertEqual(record[f"model-node:{self.s4}"]["result"], "answered")

    def test_no_lead_no_reminder(self):
        self.labels["model-node/t9"].pop("role")
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        self.watch("2026-12-04T06:00:00")
        self.assertEqual(self.reminders(), [])


class WrongReminderOnTheMac(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        os.environ["DESK_MACHINE"] = "mac"
        self.tooling = self.tmp / "mac" / "tooling"
        self.life = self.tmp / "mac" / "life"
        self.admin = self.tmp / "mac" / "admin"
        for d in (self.tooling, self.life, self.admin):
            call("init", str(d), "--space", d.name.title(), "--title", d.name)
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": [
            {"address": a, "cwd": str(d), "status": "done", "agent": "claude-code", "state": "live"}
            for a, d in (("t5", self.tooling), ("t6", self.life), ("t7", self.admin))]}))
        self.labels = {"t5": {"desk": str(self.tooling), "role": "lead"},
                       "t6": {"desk": str(self.life), "role": "lead"},
                       "t7": {"desk": str(self.admin), "role": "worker"}}
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        self.registry = self.tmp / "mac" / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "mac", "local": True, "path": str(self.tooling)},
            {"machine": "mac", "local": True, "path": str(self.life), "quiet": True},
            {"machine": "mac", "local": True, "path": str(self.admin)}]}))
        self.pushes = 0

    def exchange(self, payload):
        self.pushes += 1
        return {"answers": []}

    def sync(self, at):
        return desk.sync_hq(self.registry, self.exchange, utc_ms(at))

    def reminders(self):
        f = self.world / "sends.jsonl"
        sends = [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []
        return [s["target"] for s in sends if s["text"].startswith(desk.WRONG_REMINDER)]

    def state(self):
        f = desk.STATE_DIR / desk.WRONG_REMINDER_STATE
        return json.loads(f.read_text()) if f.exists() else {}

    def test_once_a_day_to_each_live_lead_quiet_desks_skipped(self):
        self.assertEqual(len(self.sync("2026-12-04T04:58:00")), 1)
        self.assertEqual((self.reminders(), self.state()), ([], {}))
        lines = self.sync("2026-12-04T05:00:00")
        self.assertEqual(lines[1:], [f"wrong reminder sent to t5 (mac:{self.tooling})"])
        self.assertTrue(lines[0].startswith("sync: pushed"))
        for at in ("2026-12-04T05:02:00", "2026-12-04T06:58:00"):
            self.assertEqual(len(self.sync(at)), 1)
        self.assertEqual(self.reminders(), ["t5"])
        self.assertEqual(self.state(), {f"mac:{self.tooling}": {"at": utc_ms("2026-12-04T05:00:00"), "day": "2026-12-03"}})
        self.sync("2026-12-05T05:30:00")
        self.assertEqual(self.reminders(), ["t5", "t5"])
        self.assertEqual(self.pushes, 5)
        self.assertIn("wrong reminder sent to t5", (desk.STATE_DIR / "sync-hq.log").read_text())

    def test_mac_sync_pushes_only_the_overdue_timestamp_and_hq_flags_it_once(self):
        self.sync("2026-12-07T05:00:00")
        self.sync("2026-12-07T08:00:00")
        reg = json.loads(self.registry.read_text())
        payload = desk.push_payload(reg["desks"], [])
        pushed = next(row for row in payload["desks"] if row["path"] == str(self.tooling))
        self.assertEqual(pushed["wrong_overdue"], utc_ms("2026-12-07T05:00:00"))
        self.assertNotIn("refs", pushed)

        hq = self.tmp / "hq"
        (hq / "data").mkdir(parents=True)
        os.environ["DESK_MACHINE"] = "hub-node"
        desk.hq_exchange(hq, "mac", payload, hq / "data" / "answers.jsonl", utc_ms("2026-12-07T08:02:00"))
        flags = []
        for _ in range(2):
            desk.notify_pushed_wrong(hq, hq / "data", lambda key: flags.append(key) or True)
        self.assertEqual(flags, [f"mac:{self.tooling}"])

    def test_nothing_to_remind_sends_nothing_and_writes_nothing(self):
        self.labels["t5"].pop("role")
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        self.assertEqual(len(self.sync("2026-12-04T06:00:00")), 1)
        self.assertEqual(self.reminders(), [])
        self.assertFalse((desk.STATE_DIR / desk.WRONG_REMINDER_STATE).exists())

    def test_a_refused_send_is_tried_again_on_the_next_sync(self):
        (self.world / "refuse_send").write_text("t5 is blocked")
        lines = self.sync("2026-12-04T06:00:00")
        self.assertIn("wrong reminder not sent to t5", lines[1])
        self.assertEqual(self.state(), {})
        (self.world / "refuse_send").unlink()
        self.sync("2026-12-04T06:02:00")
        self.assertEqual(self.reminders(), ["t5"])
        self.assertEqual(self.state(), {f"mac:{self.tooling}": {"at": utc_ms("2026-12-04T06:02:00"), "day": "2026-12-03"}})


    def test_a_hung_send_costs_the_desks_before_it_nothing_and_never_fails_the_sync(self):
        self.labels["t7"]["role"] = "lead"
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        hang_sends_to(self, "t7")
        for at in ("2026-12-04T06:00:00", "2026-12-04T06:02:00", "2026-12-04T06:04:00"):
            lines = self.sync(at)
            self.assertTrue(lines[0].startswith("sync: pushed"))
            self.assertIn(f"wrong reminder not sent to t7 (mac:{self.admin}): TimeoutExpired", lines[-1])
        self.assertEqual(self.reminders(), ["t5"])
        self.assertEqual(self.state(), {f"mac:{self.tooling}": {"at": utc_ms("2026-12-04T06:00:00"), "day": "2026-12-03"}})
        self.assertNotIn("sync failed", (desk.STATE_DIR / "sync-hq.log").read_text())
        self.assertEqual(self.pushes, 3)

    def test_an_unreadable_checks_file_is_one_warning_and_the_reminders_still_run(self):
        checks = self.tooling / "data" / desk.WRONG_CHECKS
        checks.parent.mkdir(exist_ok=True)
        checks.write_text('{"checks": []}')
        read_text = desk.Path.read_text

        def unreadable(path, *args, **kwargs):
            if path == checks:
                raise PermissionError(13, "Permission denied", str(path))
            return read_text(path, *args, **kwargs)

        with mock.patch.object(desk.Path, "read_text", unreadable):
            lines = self.sync("2026-12-04T05:00:00")
        self.assertTrue(lines[0].startswith("sync: pushed"))
        self.assertEqual(lines[1:], [
            f"recurrence reminder: mac:{self.tooling}: data/{desk.WRONG_CHECKS} unreadable: PermissionError",
            f"wrong reminder sent to t5 (mac:{self.tooling})"])
        self.assertEqual(self.reminders(), ["t5"])

class WrongReferences(TmpCase):
    def test_only_desk_window_references_leave_the_prefilter(self):
        root = self.tmp / "desks" / "x"
        worker = root / "worktrees" / "fix"
        worker.mkdir(parents=True)
        home = desk.Path.home()
        sources = home / ".codex" / "sessions" / "2026" / "12" / "07"
        sources.mkdir(parents=True, exist_ok=True)
        pre, within = "2026-12-07T04:00:00Z", "2026-12-07T06:00:00Z"

        def row(kind, payload, at=within):
            return {"type": kind, "timestamp": at, "payload": payload}

        def write(name, cwd, rows):
            file = sources / f"rollout-{name}.jsonl"
            rows = [row("session_meta", {"cwd": str(cwd)}, pre), *rows]
            file.write_text("".join(json.dumps(r) + "\n" for r in rows))
            return str(file.relative_to(home))

        lead = write("lead", root, [
            row("event_msg", {"type": "user_message", "message": "outside-window"}, pre),
            row("event_msg", {"type": "user_message", "message": "private fixture text"}),
            row("event_msg", {"type": "user_message", "message": "token=pretend-not-a-real-secret"}),
            row("event_msg", {"type": "user_message", "message": "open meetings/private/file"}),
        ])
        work = write("worker", worker, [
            row("event_msg", {"type": "user_message", "message": "worker instruction"}),
            row("response_item", {"type": "function_call_output", "output": "permission denied"}),
        ])
        write("unrelated", self.tmp / "other", [row("event_msg", {"type": "error"})])
        write("meeting", root / "meetings" / "private", [row("event_msg", {"type": "error"})])
        at = desk.iso_ms(within)
        actual = desk.wrong_evidence(root, desk.iso_ms(pre), at)
        self.assertEqual(actual["refs"], [
            [work, 3, 3, "tool-denial", at],
            [lead, 3, 3, "lead-user-message", at],
        ])

    def test_malformed_transcript_records_do_not_take_out_the_window(self):
        root = self.tmp / "desks" / "x"
        folder = desk.Path.home() / ".codex" / "sessions" / "2026" / "12" / "07"
        folder.mkdir(parents=True)
        f = folder / "rollout-mixed.jsonl"
        at = "2026-12-07T06:00:00Z"
        randomizer = random.Random(307)
        malformed = [None, False, {"nested": True}, 7, [], "no", "\x00", [1, {}]]
        lines = [json.dumps({"type": "session_meta", "payload": {"cwd": str(root)}})]
        for _ in range(100):
            row = {key: randomizer.choice(malformed) for key in ("type", "timestamp", "cwd", "message", "payload")}
            row["type"] = randomizer.choice([row["type"], "response_item", "event_msg"])
            row["timestamp"] = randomizer.choice([row["timestamp"], at])
            lines.append(json.dumps(row))
        lines.extend(["malformed", json.dumps({"type": "event_msg", "timestamp": at,
                                              "payload": {"type": "user_message", "message": "fixture"}})])
        f.write_text("\n".join(lines) + "\n")
        at_ms = desk.iso_ms(at)
        self.assertEqual(desk.wrong_evidence(root, at_ms - 1000, at_ms)["ref_count"], 1)


class WrongRoute(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "x"
        call("init", str(self.d), "--space", "X", "--title", "x")

    def strip_route(self):
        routes = (self.d / "ROUTES.md").read_text()
        (self.d / "ROUTES.md").write_text("".join(l for l in routes.splitlines(keepends=True)
                                                  if "desk wrong" not in l))

    def test_new_desks_have_the_route(self):
        self.assertIn('| Something went wrong (the lead triages WENT-WRONG.md) | `desk wrong "..."` |',
                      (self.d / "ROUTES.md").read_text())
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_migrate_adds_it_to_routes_when_it_fits(self):
        self.strip_route()
        self.assertIn("added ROUTES.md: `desk wrong` route", call("migrate", str(self.d))[1])
        self.assertIn("`desk wrong", (self.d / "ROUTES.md").read_text())
        self.assertIn("kept ROUTES.md: has the `desk wrong` route", call("migrate", str(self.d))[1])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_migrate_puts_it_in_desk_md_when_routes_are_full(self):
        self.strip_route()
        routes = (self.d / "ROUTES.md").read_text()
        filler = "| " + "Notes " * ((desk.routes_limit(self.d) - len(routes.encode()) - 30) // 6) + "| DESK.md |\n"
        (self.d / "ROUTES.md").write_text(routes + filler)
        before = (self.d / "ROUTES.md").read_text()
        self.assertIn("added DESK.md: Went wrong section", call("migrate", str(self.d))[1])
        self.assertEqual((self.d / "ROUTES.md").read_text(), before)
        self.assertIn("## Went wrong", (self.d / "DESK.md").read_text())
        self.assertIn("kept DESK.md: has the Went wrong section", call("migrate", str(self.d))[1])
        self.assertEqual((self.d / "DESK.md").read_text().count("## Went wrong"), 1)
        self.assertEqual(call("check", str(self.d))[0], 0)


if __name__ == "__main__":
    unittest.main()
