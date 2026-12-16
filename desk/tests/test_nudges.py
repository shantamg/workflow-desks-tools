# Review source
'test nudges'
import json
import os
import sys

from test_desk import HERE, call, desk
from test_timers import TimerCase

MSG = "Poll the open PRs and review what changed."


class NudgeCase(TimerCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.labels = {}
        self.terminals = []
        self.lead("t2", turn=5)

    def term(self, addr, state="idle", turn=5, labels=None, **extra):

        self.terminals = [t for t in self.terminals if t["address"] != addr]
        self.terminals.append({"address": addr, "state": "live"})
        self.labels[addr] = labels or {}
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": self.terminals}))
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        (self.world / "get" / f"{addr.replace('/', '_')}.json").write_text(json.dumps(
            {"address": addr, "state": "live", "status": {"state": state}, "turn": turn,
             "created_ms": len(self.terminals), **extra}))

    def lead(self, addr, state="idle", turn=5, **labels):
        self.term(addr, state, turn, {"desk": str(self.d), "role": "lead", **labels})

    def gone(self, addr):
        self.terminals = [t for t in self.terminals if t["address"] != addr]
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": self.terminals}))
        (self.world / "get" / f"{addr}.json").unlink()

    def nudge(self, *argv):
        return call("nudge", *argv[:1], "--desk", str(self.d), *argv[1:])

    def send(self, to="role=lead", *flags, name="lead"):
        return self.nudge("send", "--name", name, "--to", to, *flags, "--", MSG)

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def state(self, name="lead"):
        return json.loads((self.d / "logs" / "nudges" / f"{name}.json").read_text())


class AddListRemove(NudgeCase):
    def test_add_is_a_desk_timer_that_runs_nudge_send(self):
        code, out, err = self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)
        self.assertEqual(code, 0, err)
        self.assertIn(f"nudge lead: {MSG!r} to role=lead every 15m, only when idle or done", out)
        (entry,) = self.timers()
        self.assertEqual((entry["name"], entry["every"]), ("nudge-lead", "15m"))
        self.assertEqual(entry["command"], ["desk", "nudge", "send", "--name", "lead", "--to", "role=lead", "--", MSG])
        self.assertTrue((self.units / f"{entry['unit']}.timer").exists())
        self.assertIn(f"enable {entry['unit']}.timer", self.fake.verbs())
        code, out, _ = self.nudge("ls")
        self.assertEqual(out, f"lead: to role=lead every 15m, only when idle or done; never sent; last run none: "
                              f"{MSG}\n")

    def test_only_the_lead_is_a_target_and_the_refusal_says_spawn_a_worker(self):
        self.term("t7", labels={"desk": str(self.d), "role": "worker"})
        for to in ("t7", "fable-pr-reviewer", "hub-node/t7", "role=worker"):
            code, _, err = self.nudge("add", "--to", to, "--every", "1h", MSG)
            self.assertEqual(code, 2, to)
            self.assertIn(f"--to {to}: a nudge goes only to role=lead", err)
            self.assertIn("spawn a fresh worker per run", err)
        self.assertFalse((self.d / "TIMERS.json").exists())

    def test_only_when_and_name_are_kept(self):
        code, out, err = self.nudge("add", "--to", "role=lead", "--every", "1h", "--only-when", "done", "--name",
                                    "reviewer", "keep", "going")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.timers()[0]["command"][3:], ["--name", "reviewer", "--to", "role=lead",
                                                           "--only-when", "done", "--", "keep going"])
        self.assertIn("reviewer: to role=lead every 1h, only when done; never sent", self.nudge("ls")[1])

    def test_refusals(self):
        for argv, why in ((["--to", "role=worker", "--every", "15m", MSG], "only to role=lead"),
                          (["--to", "role=lead", "--every", "15m", "  "], "say what to send"),
                          (["--to", "role=lead", "--every", "15 min", MSG], "every"),
                          (["--to", "role=lead", "--every", "15m", "--name", "Bad Name", MSG], "--name 'Bad Name'")):
            code, _, err = self.nudge("add", *argv)
            self.assertEqual(code, 2, argv)
            self.assertIn(why, err)
        self.assertFalse((self.d / "TIMERS.json").exists())
        self.assertEqual(self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)[0], 0)
        code, _, err = self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)
        self.assertEqual(code, 2)
        self.assertIn("pass --replace", err)
        self.assertEqual(self.nudge("add", "--to", "role=lead", "--every", "30m", "--replace", MSG)[0], 0)
        self.assertEqual(self.timers()[0]["every"], "30m")

    def test_rm_removes_the_timer_and_keeps_the_state_and_only_takes_nudges(self):
        self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)
        self.send()
        self.add("--name", "other", "--every", "1h", "--", "true")
        code, _, err = self.nudge("rm", "other")
        self.assertEqual(code, 2)
        self.assertIn("no nudge 'other'", err)
        code, out, err = self.nudge("rm", "lead")
        self.assertEqual(code, 0, err)
        self.assertEqual([e["name"] for e in self.timers()], ["other"])
        self.assertTrue((self.d / "logs" / "nudges" / "lead.json").exists())
        self.assertEqual(self.nudge("ls")[1], "no nudges (`desk nudge add` makes one)\n")


class Send(NudgeCase):
    def test_idle_lead_is_sent_once_until_it_picks_it_up(self):
        code, out, _ = self.send()
        self.assertEqual((code, out), (0, "sent to t2: status was idle, turn 5\n"))
        self.assertEqual(self.sends(), [{"target": "t2", "text": f"[desk nudge lead] {MSG}", "if": "idle"}])
        self.assertEqual({k: self.state()[k] for k in ("to", "turn")}, {"to": "t2", "turn": 5})
        code, out, _ = self.send()
        self.assertEqual((code, out), (0, "skip: t2 has not picked up the last nudge (sent at turn 5, now 5)\n"))
        self.lead("t2", "done", turn=6)
        code, out, _ = self.send()
        self.assertEqual((code, out), (0, "sent to t2: status was done, turn 6\n"))
        self.assertNotIn("if", self.sends()[1])

    def test_a_pickup_never_seen_stops_holding_after_an_hour(self):
        self.send()
        st = self.state()
        st["sent_at"] -= desk.NUDGE_PICKUP_MS
        (self.d / "logs" / "nudges" / "lead.json").write_text(json.dumps(st))
        self.assertTrue(self.send()[1].startswith("sent to t2"))

    def test_busy_or_wrong_status_or_renewing_skips_without_sending(self):
        self.lead("t2", "working")
        self.assertEqual(self.send(), (0, "skip: t2: it is working, not at its prompt\n", ""))
        self.lead("t2", "done")
        self.assertEqual(self.send("role=lead", "--only-when", "idle")[1], "skip: t2: it is done, not idle\n")
        self.lead("t2", "idle", renewing="2026-12-05T20:00:00Z")
        self.assertEqual(self.send()[1], "skip: t2 is being renewed\n")
        self.assertEqual(self.sends(), [])

    def test_role_lead_follows_a_renewed_lead(self):
        self.send()
        self.gone("t2")
        self.assertEqual(self.send(), (0, "skip: no live role=lead at this desk\n", ""))
        self.lead("t3", turn=0)
        self.assertEqual(self.send()[1], "sent to t3: status was idle, turn 0\n")
        self.assertEqual(self.state()["to"], "t3")

    def test_fixed_terminal_missing_or_finished_skips(self):
        self.assertEqual(self.send("t9", name="t9")[1], "skip: t9 is not live (hc does not see it)\n")
        self.term("t9")
        get = self.world / "get" / "t9.json"
        get.write_text(json.dumps(dict(json.loads(get.read_text()), state="exited")))
        self.assertEqual(self.send("t9", name="t9")[1], "skip: t9 is not live (exited)\n")

    def test_busy_by_send_time_is_a_skip_and_a_failed_send_an_error(self):
        real = desk.run

        def busy_by_then(argv, timeout=90):
            if argv[:2] == ["hc", "send"]:
                self.lead("t2", "working")
            return real(argv, timeout)
        desk.run = busy_by_then
        self.addCleanup(setattr, desk, "run", real)
        code, out, _ = self.send()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("skip: t2 left its prompt before the send ("), out)
        desk.run = real
        self.lead("t2")
        (self.world / "refuse_send").write_text("hc: core unreachable")
        code, out, _ = self.send()
        self.assertEqual(code, 1)
        self.assertIn("error: send to t2 failed (exit 1): hc: core unreachable", out)
        self.assertNotIn("sent_at", self.state())


class FixRound(NudgeCase):


    def test_a_message_that_starts_with_a_dash_reaches_hc_as_text(self):
        for i, text in enumerate(("-x starts with a dash", "--if working")):
            self.lead("t2", turn=10 + i)
            code, out, _ = self.nudge("send", "--name", "lead", "--to", "role=lead", "--", text)
            self.assertEqual(code, 0, out)
            self.assertTrue(out.startswith("sent to t2"), out)
            self.assertEqual(self.sends()[-1]["text"], f"[desk nudge lead] {text}")

    def test_replace_takes_only_a_nudge(self):
        self.add("--name", "nudge-x", "--every", "1h", "--", "true")
        code, _, err = self.nudge("add", "--to", "role=lead", "--every", "15m", "--name", "x", "--replace", MSG)
        self.assertEqual(code, 2)
        self.assertIn("timer nudge-x is not a nudge", err)
        self.assertEqual(self.timers()[0]["command"], ["true"])

    def test_control_characters_are_refused_and_newlines_collapse(self):
        self.term("t7")
        for text in ("esc \x1b[2J", "bel \x07", "tab\there", "cr\r\nlf"):
            code, _, err = self.nudge("add", "--to", "role=lead", "--every", "15m", "--", text)
            self.assertEqual(code, 2, repr(text))
            self.assertIn("control character", err)
            code, out, err = self.nudge("send", "--name", "raw", "--to", "t7", "--", text)
            self.assertEqual(code, 2, repr(text))
            self.assertIn("control character", err)
        self.assertEqual(self.sends(), [])
        self.assertFalse((self.d / "TIMERS.json").exists())
        self.assertEqual(self.nudge("add", "--to", "role=lead", "--every", "15m", "--", "one\ntwo")[0], 0)
        self.assertEqual(self.timers()[0]["command"][-1], "one two")
        self.assertEqual(self.nudge("send", "--name", "raw", "--to", "t7", "--", "a\nb", "c")[0], 0)
        self.assertEqual(self.sends()[-1]["text"], "[desk nudge raw] a b c")

    def test_a_lead_not_proven_yet_is_skipped(self):
        self.gone("t2")
        self.lead("t3", lead_proof="pending")
        self.assertEqual(self.send(), (0, "skip: lead not proven yet: t3 is lead_proof=pending\n", ""))
        self.lead("t2", lead_proof="ok")
        self.assertTrue(self.send()[1].startswith("sent to t2"))
        self.assertEqual([s["target"] for s in self.sends()], ["t2"])

    def test_hc_failing_is_an_error_that_says_so(self):
        (self.world / "ls.json").write_text("not json")
        code, out, _ = self.send()
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("error: hc failed: "), out)
        os.environ["DESK_ONLY_HC"] = str(self.tmp / "no-such-hc")
        for to in ("role=lead", "t2"):
            code, out, _ = self.send(to, name="x")
            self.assertEqual(code, 1, to)
            self.assertTrue(out.startswith("error: hc failed: "), out)
            self.assertNotIn("no live role=lead", out)
        self.assertEqual(self.sends(), [])

    def test_hc_get_without_a_state_is_a_skip(self):
        g = self.world / "get" / "t2.json"
        g.write_text(json.dumps({k: v for k, v in json.loads(g.read_text()).items() if k != "state"}))
        self.assertEqual(self.send(), (0, "skip: t2: hc get shows no state, so its state is unknown\n", ""))
        self.assertEqual(self.sends(), [])

    def test_two_nudges_to_one_target_send_once_per_pickup(self):
        self.assertTrue(self.send(name="a")[1].startswith("sent to t2"))
        self.assertEqual(self.send(name="b")[1],
                         "skip: t2 has not picked up the last nudge (a, sent at turn 5, now 5)\n")
        self.assertEqual(len(self.sends()), 1)
        self.lead("t2", turn=6)
        self.assertTrue(self.send(name="b")[1].startswith("sent to t2"))

    def test_a_nudge_skipping_for_a_day_shows_in_ls_and_check(self):
        self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)
        self.healthy(self.timers()[0]["unit"])
        self.lead("t2", "working")
        self.send()
        self.assertNotIn("skipping since", self.nudge("ls")[1])
        st = self.state()
        st["skipping_since"] -= 25 * 3600 * 1000
        (self.d / "logs" / "nudges" / "lead.json").write_text(json.dumps(st))
        self.send()
        since = desk.iso(st["skipping_since"])
        why = "t2: it is working, not at its prompt"
        self.assertIn(f"skipping since {since}: {why}", self.nudge("ls")[1])
        code, out, err = call("check", str(self.d))
        self.assertIn(f"nudge-lead: skipping since {since}: {why}", out + err)
        self.lead("t2", turn=6)
        self.assertTrue(self.send()[1].startswith("sent to t2"))
        self.assertNotIn("skipping", self.nudge("ls")[1])
        self.assertEqual(call("check", str(self.d))[:2], (0, f"{self.d}: ok\n"))


class TimerRun(NudgeCase):
    def test_the_timer_command_runs_through_desk_timer_run(self):
        stub = self.tmp / "bin" / "desk"
        stub.write_text(f"#!/bin/sh\nexec {sys.executable} {HERE.parent / 'desk.py'} \"$@\"\n")
        stub.chmod(0o755)
        self.nudge("add", "--to", "role=lead", "--every", "15m", MSG)
        code, out, err = call("timer", "run", "--desk", str(self.d), "nudge-lead")
        self.assertEqual(code, 0, out + err)
        self.assertIn("sent to t2: status was idle, turn 5", out)
        self.lead("t2", "working")
        code, out, _ = call("timer", "run", "--desk", str(self.d), "nudge-lead")
        self.assertEqual(code, 0)
        self.assertIn("skip: t2: it is working", out)
        self.assertEqual(len(self.sends()), 1)
        self.assertIn("last run ok", self.nudge("ls")[1])
        self.healthy(self.timers()[0]["unit"])
        self.assertEqual(call("check", str(self.d))[:2], (0, f"{self.d}: ok\n"))


if __name__ == "__main__":
    import unittest
    unittest.main()
