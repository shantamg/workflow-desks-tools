# Review source
'test after'
import json
import os
import sys
import unittest
from pathlib import Path

from test_desk import TmpCase, call, desk
from test_ready_leads import HOUR, World

MIN = 60_000

FAKE_GH = r'''
import json, os, sys
world = os.environ["FAKE_GH"]
args = sys.argv[1:]
with open(os.path.join(world, "calls.log"), "a") as f:
    f.write(" ".join(args) + "\n")
def load(name):
    try:
        with open(os.path.join(world, name)) as f:
            return json.load(f)
    except OSError:
        return {}
if args[:2] == ["repo", "view"]:
    full = load("repos.json").get(args[2])
    if not full:
        sys.exit("GraphQL: Could not resolve to a Repository")
    print(full)
elif args[:2] == ["pr", "view"]:
    pr = load("prs.json").get(f"{args[args.index('--repo') + 1]}#{args[2]}")
    if not pr:
        sys.exit("no pull requests found")
    print(json.dumps(pr))
else:
    sys.exit(f"fake gh: unsupported {args}")
'''


class GhCase(TmpCase, World):


    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.gh_world = self.tmp / "gh-world"
        self.gh_world.mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        gh.chmod(0o755)
        os.environ["FAKE_GH"] = str(self.gh_world)
        self.repos({"demo-workspace-tools": "demo-org/demo-workspace-tools"})
        self.prs({})
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.cd(self.d)

    def prs(self, data):
        (self.gh_world / "prs.json").write_text(json.dumps(data))

    def repos(self, data):
        (self.gh_world / "repos.json").write_text(json.dumps(data))

    def gh_calls(self):
        f = self.gh_world / "calls.log"
        return f.read_text().splitlines() if f.exists() else []

    def ask(self, key, state="open", closed_at=None):
        a = {"key": key, "question": "?", "asked_at": "2026-12-04T10:00:00Z", "state": state,
             "asked_by": "Tooling / lead (hub-node/t54)"}
        if closed_at:
            a.update(closed_at=closed_at, answer="A")
        (self.d / "ASKS").mkdir(exist_ok=True)
        (self.d / "ASKS" / f"{key}.json").write_text(json.dumps(a))

    def line(self, item_id):
        return desk.parse_status((self.d / "STATUS.md").read_text()).find(item_id)[4].text


class StoredConditions(GhCase):
    def test_add_and_edit_store_conditions_in_the_line(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        code, out, err = call("status", "add", "--section", "Next", "--id", "lbau", "--after",
                              "pr:demo-workspace-tools#40", "--after", "item:kv4c", "Dropped-work part 2")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.line("lbau"), "Dropped-work part 2 [after pr:demo-workspace-tools#40 item:kv4c]")
        self.assertIn("- Dropped-work part 2 [after pr:demo-workspace-tools#40 item:kv4c] ^lbau",
                      (self.d / "STATUS.md").read_text())

        call("status", "edit", "lbau", "Dropped-work part 2, reworded")
        self.assertEqual(self.line("lbau"), "Dropped-work part 2, reworded [after pr:demo-workspace-tools#40 item:kv4c]")
        call("status", "edit", "lbau", "--after", "ask:meeting-uploads")
        self.assertEqual(self.line("lbau"), "Dropped-work part 2, reworded [after ask:meeting-uploads]")
        call("status", "edit", "lbau", "--no-after")
        self.assertEqual(self.line("lbau"), "Dropped-work part 2, reworded")
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_bad_conditions_are_refused_at_write_time(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        for cond, said in (("pr:40", "a condition is pr:<repo>#N"), ("when:later", "a condition is"),
                           ("item:nope", "item:nope: no line has that id"), ("ask:Bad Key", "a condition is")):
            code, _, err = call("status", "add", "--section", "Next", "--after", cond, "x")
            self.assertNotEqual(code, 0, cond)
            self.assertIn(said, err)
        self.assertIn("is the line itself", call("status", "edit", "kv4c", "--after", "item:kv4c")[2])
        self.assertNotIn("[after", (self.d / "STATUS.md").read_text())

    def test_invalid_inline_condition_on_meeting_item_is_refused_at_write_time(self):
        item = "mtg-invented"
        title = "Draft the review of meeting 2026-12-07/invented"
        self.assertEqual(call("status", "add", "--section", "Next", "--id", item, title)[0], 0)
        for marker, why in (("[after item:missing]", "no line has that id"),
                            ("[after item:other/7ufu]", "cross-desk item conditions are not supported"),
                            ("[after item:bad_id]", "a condition is"),
                            ("[after item:missing", "must end the first line"),
                            ("[after item:missing] more text", "must end the first line")):
            with self.subTest(marker=marker):
                code, _, err = call("status", "edit", item, f"{title} {marker}")
                self.assertEqual(code, 2, err)
                self.assertIn(why, err)
                self.assertEqual(self.line(item), title)

    def test_completion_date_in_title_does_not_hide_a_live_condition(self):
        title = "Explain fixture date (done 2026-12-07) notation"
        self.assertEqual(call("status", "add", "--section", "Next", "--id", "fresh",
                              f"{title} [after ask:fixture]")[0], 0)
        self.assertIn("^fresh  after ask:fixture", call("queue")[1])
        self.assertEqual(call("status", "ready", "fresh")[0], 2)

    def test_check_accepts_completed_items_with_after_conditions(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        call("status", "add", "--section", "Next", "--id", "mtg-invented", "--after", "item:kv4c",
             "Draft an invented meeting review")
        self.assertEqual(call("status", "done", "kv4c")[0], 0)
        note = "Documented [after item:kv4c] syntax"
        self.assertEqual(call("status", "done", "mtg-invented", "--note", note)[0], 0)
        self.assertIn("[after item:kv4c] <!-- desk:completion --> (done ", self.line("mtg-invented"))
        code, out, err = call("check", str(self.d))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(call("status", "move", "mtg-invented", "--section", "Next")[0], 0)
        self.assertIn(note, self.line("mtg-invented"))
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertIn("^mtg-invented  after item:kv4c (done)", call("queue")[1])
        self.assertEqual(call("status", "edit", "mtg-invented", "--after", "ask:invented")[0], 0)
        self.assertIn(note, self.line("mtg-invented"))
        self.assertIn("^mtg-invented  after ask:invented (no such ask)", call("queue")[1])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_legacy_completed_item_keeps_its_condition_and_note_when_reopened(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")


        title = f"Explain fixture date (done {desk.utc_day(desk.now_ms())}: sample) notation"
        call("status", "add", "--section", "Next", "--id", "mtg-legacy", "--after", "item:kv4c", title)
        path = self.d / "STATUS.md"
        note = "Documented [after item:kv4c] syntax"
        history = f"(done 2026-12-08: {note} (archived)) (done 2026-12-09)"
        self.assertEqual(call("status", "move", "mtg-legacy", "--section", "Closed this week")[0], 0)
        path.write_text(path.read_text().replace("[after item:kv4c] ^mtg-legacy",
                                                 f"[after item:kv4c] {history} ^mtg-legacy"))
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertEqual(call("status", "move", "mtg-legacy", "--section", "Next")[0], 0)
        self.assertIn("^mtg-legacy  after item:kv4c (open, under Next)", call("queue")[1])
        self.assertEqual(call("status", "ready", "mtg-legacy")[0], 2)
        self.assertEqual(call("status", "edit", "mtg-legacy", "--after", "ask:invented")[0], 0)
        self.assertIn(history, self.line("mtg-legacy"))
        self.assertIn("^mtg-legacy  after ask:invented (no such ask)", call("queue")[1])

    def test_check_validates_the_marker(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        call("status", "add", "--section", "Next", "--id", "lbau", "--after", "item:kv4c",
             "--after", "ask:not-yet", "Part 2")
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0)
        self.assertIn("warning: ^lbau waits on ask:not-yet, and ASKS/ has no ask with that key yet", out)
        text = (self.d / "STATUS.md").read_text()
        (self.d / "STATUS.md").write_text(text.replace("item:kv4c", "item:gone").replace("Queued work ^kv4c",
                                                                                          "Other [after soon] ^kv4c"))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("^kv4c under Next: after 'soon': a condition is", out)
        self.assertIn("^lbau: item:gone: no line has that id", out)

    def test_dropping_a_line_others_wait_on_names_them_and_check_says_it_was_dropped(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        call("status", "add", "--section", "Next", "--id", "lbau", "--after", "item:kv4c", "Part 2")
        call("status", "add", "--section", "Next", "--id", "x2kq", "--after", "item:kv4c", "Part 3")
        code, out, _ = call("status", "drop", "kv4c")
        self.assertEqual(code, 0)
        self.assertIn("warning: ^lbau, ^x2kq wait on item:kv4c, which can now never be done", out)
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 1)
        self.assertIn("^lbau: item:kv4c: no line has that id (`desk status show` lists them)", out)
        self.assertIn("^kv4c was dropped: give ^lbau a new condition", out)
        self.assertIn("^x2kq: item:kv4c", out)
        self.assertNotIn("warning:", call("status", "drop", "x2kq")[1])

    def test_edit_takes_the_text_before_or_after_its_conditions(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        call("status", "add", "--section", "Next", "--id", "lbau", "Part 2")
        self.assertEqual(call("status", "edit", "lbau", "--after", "item:kv4c", "Part 2, reworded")[0], 0)
        self.assertEqual(self.line("lbau"), "Part 2, reworded [after item:kv4c]")
        self.assertEqual(call("status", "edit", "lbau", "Part 2 again", "--after", "item:kv4c")[0], 0)
        self.assertEqual(self.line("lbau"), "Part 2 again [after item:kv4c]")
        with self.assertRaises(SystemExit):
            call("status", "edit", "lbau", "--after", "item:kv4c", "one", "two")
        self.assertEqual(self.line("lbau"), "Part 2 again [after item:kv4c]")


class QueueShowsWaiting(GhCase):
    def test_queue_lists_each_condition_with_its_state(self):
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "OPEN", "mergedAt": None}})
        self.ask("meeting-uploads")
        call("status", "add", "--section", "Next", "--id", "cbdg", "--after", "pr:demo-workspace-tools#40",
             "--after", "ask:meeting-uploads", "Long uploads")
        out = call("queue")[1]
        self.assertIn("waiting on conditions", out)
        self.assertIn("^cbdg  after pr:demo-workspace-tools#40 (open), ask:meeting-uploads (open)  [Next]  Long uploads",
                      out)
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "MERGED", "mergedAt": "2026-12-05T01:17:48Z"}})
        self.ask("meeting-uploads", "answered", "2026-12-05T02:00:00Z")
        out = call("queue")[1]
        self.assertIn("ask:meeting-uploads (answered 2026-12-05T02:00:00Z)", out)
        self.assertIn("pr:demo-workspace-tools#40 (open)", out)
        cache = desk.STATE_DIR / desk.PR_CACHE
        data = json.loads(cache.read_text())
        data["pr:demo-org/demo-workspace-tools#40"]["checked"] -= desk.PR_RECHECK_MS
        cache.write_text(json.dumps(data))
        out = call("queue")[1]
        self.assertIn("pr:demo-workspace-tools#40 (merged 2026-12-05T01:17:48Z)", out)
        self.assertIn("[all met, ready on the next pass]", out)

        calls = len(self.gh_calls())
        call("queue")
        self.assertEqual(len(self.gh_calls()), calls)
        self.assertEqual(sum(c.startswith("repo view") for c in self.gh_calls()), 1)

    def test_gh_failing_shows_unknown_and_is_not_asked_again_for_ten_minutes(self):
        self.repos({})
        call("status", "add", "--section", "Next", "--id", "cbdg", "--after", "pr:nowhere#3", "Long uploads")
        self.assertIn("pr:nowhere#3 (gh: GraphQL: Could not resolve to a Repository)", call("queue")[1])
        self.assertIn("pr:nowhere#3 (gh: GraphQL: Could not resolve to a Repository)", call("queue")[1])
        self.assertEqual(len(self.gh_calls()), 1)
        cache = desk.STATE_DIR / desk.PR_CACHE
        data = json.loads(cache.read_text())
        data["failed:repo:nowhere"]["checked"] -= desk.PR_RECHECK_MS
        cache.write_text(json.dumps(data))
        self.repos({"nowhere": "someone/nowhere"})
        self.prs({"someone/nowhere#3": {"state": "OPEN", "mergedAt": None}})
        self.assertIn("pr:nowhere#3 (open)", call("queue")[1])
        self.assertNotIn("failed:repo:nowhere", json.loads(cache.read_text()))


class WatchMarksReady(GhCase):
    def setUp(self):
        super().setUp()
        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", space="Tooling")
        self.data = self.tmp / "hq" / "data"
        self.data.mkdir(parents=True)
        self.now = desk.now_ms()
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        call("status", "add", "--section", "Next", "--id", "lbau", "--after", "pr:demo-workspace-tools#40",
             "--after", "ask:meeting-uploads", "Dropped-work part 2")
        self.ask("meeting-uploads")
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "OPEN", "mergedAt": None}})

    def snaps(self, machine="hub-node"):
        snap = desk.gather_desk({"machine": machine, "path": str(self.d)}, "hub-node")
        self.assertTrue(snap["ok"], snap)
        return [snap]

    def test_nothing_happens_until_every_condition_is_met(self):
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now, "hub-node"), [])
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "MERGED", "mergedAt": desk.iso(self.now - 3 * HOUR)}})
        desk.STATE_DIR.joinpath(desk.PR_CACHE).unlink()
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now, "hub-node"), [])
        self.assertFalse((self.d / "QUEUE.json").exists())
        self.assertEqual(self.sends(), [])

    def test_met_marks_it_ready_at_the_last_condition_and_tells_the_lead_once(self):
        merged, answered = self.now - 3 * HOUR, self.now - 2 * HOUR
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "MERGED", "mergedAt": desk.iso(merged)}})
        self.ask("meeting-uploads", "answered", desk.iso(answered))
        log = desk.after_pass(self.snaps(), self.data, self.now, "hub-node")
        self.assertEqual(log[0], f"after: ^lbau (hub-node:{self.d}) ready since {desk.iso(answered)}: "
                                 f"pr:demo-workspace-tools#40 (merged {desk.iso(merged)}), ask:meeting-uploads "
                                 f"(answered {desk.iso(answered)})")
        self.assertEqual(log[1], "after: told hub-node/t54 that ^lbau is ready")
        q = json.loads((self.d / "QUEUE.json").read_text())
        self.assertEqual(q["ready"]["lbau"]["at"], desk.iso(answered))
        (sent,) = self.sends()
        self.assertEqual(sent["target"], "t54")
        self.assertTrue(sent["text"].startswith(f"{desk.WATCH_MARK} condition met: ^lbau is ready (after "
                                                "pr:demo-workspace-tools#40"), sent["text"])
        self.assertIn("0 of 2 workers live; start it with `desk spawn --role worker --item lbau ...`", sent["text"])
        self.assertEqual(desk.prompt_kind(sent["text"]), desk.prompt_kind(desk.WRONG_REMINDER))

        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now + MIN, "hub-node"), [])
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now + MIN), [])
        self.assertEqual(len(self.sends()), 1)
        out = call("queue")[1]
        self.assertIn("^lbau  ready 2.0 h  waiting  Dropped-work part 2", out)
        self.assertNotIn("waiting on conditions", out)

        call("status", "ready", "lbau", "--off")
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now + 2 * MIN, "hub-node"), [])

    def test_previously_ready_meeting_item_waits_for_its_new_condition(self):
        item = "mtg-invented"
        call("status", "add", "--section", "Next", "--id", "cli-chain-fix", "Fix claim")
        call("status", "add", "--section", "Next", "--id", item, "--ready", "Draft an invented meeting review")
        self.assertIn(f"^{item}  ready", call("queue")[1])
        self.assertEqual(call("status", "edit", item,
                              "Draft an invented meeting review [after item:cli-chain-fix]")[0], 0)

        out = call("queue")[1]
        self.assertIn(f"^{item}  after item:cli-chain-fix (open, under Next)", out)
        self.assertNotIn(f"^{item}  ready", out)
        code, _, err = call("status", "ready", item)
        self.assertEqual(code, 2)
        self.assertIn("after-conditions", err)
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now, "hub-node"), [])
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now), [])
        self.assertEqual(self.sends(), [])

        call("status", "done", "cli-chain-fix")
        self.assertIn("item:cli-chain-fix (done)", desk.after_pass(self.snaps(), self.data, self.now, "hub-node")[0])
        out = call("queue")[1]
        self.assertIn(f"^{item}  ready", out)
        self.assertNotIn(f"^{item}  after", out)
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now + MIN, "hub-node"), [])
        (sent,) = self.sends()
        self.assertIn(f"^{item} is ready", sent["text"])

    def test_an_item_condition_is_met_when_the_item_is_done(self):
        call("status", "edit", "lbau", "--after", "item:kv4c")
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now, "hub-node"), [])
        call("status", "done", "kv4c")
        log = desk.after_pass(self.snaps(), self.data, self.now, "hub-node")
        self.assertIn("item:kv4c (done)", log[0])
        self.assertEqual(json.loads((self.d / "QUEUE.json").read_text())["ready"]["lbau"]["at"], desk.iso(self.now))

    def test_a_desk_on_another_machine_is_marked_there_through_hc_exec(self):
        call("status", "edit", "lbau", "--after", "item:kv4c")
        call("status", "done", "kv4c")
        log = desk.after_pass(self.snaps("model-node"), self.data, self.now, "hub-node")
        self.assertIn(f"after: ^lbau (model-node:{self.d}) ready since", log[0])
        q = json.loads((self.d / "QUEUE.json").read_text())
        self.assertEqual(q["ready"]["lbau"]["by"], "model-node/-")
        self.assertIn("exec --on model-node --timeout", (self.world / "calls.log").read_text())

    def test_an_unreachable_machine_is_tried_again_next_pass(self):
        call("status", "edit", "lbau", "--after", "item:kv4c")
        call("status", "done", "kv4c")
        snaps = self.snaps("model-node")
        (self.world / "unreachable").write_text("model-node\n")
        log = desk.after_pass(snaps, self.data, self.now, "hub-node")
        self.assertIn("met but not marked ready: model-node: machine unreachable", log[0])
        self.assertEqual(self.sends(), [])
        (self.world / "unreachable").unlink()
        self.assertIn("ready since", desk.after_pass(snaps, self.data, self.now, "hub-node")[0])

    def test_a_withdrawn_ask_is_not_met_and_the_lead_hears_it_once(self):
        self.prs({"demo-org/demo-workspace-tools#40": {"state": "MERGED", "mergedAt": desk.iso(self.now - HOUR)}})
        a = json.loads((self.d / "ASKS" / "meeting-uploads.json").read_text())
        a.update(state="withdrawn", closed_at=desk.iso(self.now - HOUR), reason="moot")
        (self.d / "ASKS" / "meeting-uploads.json").write_text(json.dumps(a))
        log = desk.after_pass(self.snaps(), self.data, self.now, "hub-node")
        self.assertEqual(log, [f"after: ^lbau (hub-node:{self.d}) waits on ask:meeting-uploads, which was withdrawn",
                               "after: told hub-node/t54 that ask meeting-uploads withdrawn (^lbau)"])
        self.assertFalse((self.d / "QUEUE.json").exists())
        (sent,) = self.sends()
        self.assertIn("^lbau: ask meeting-uploads was withdrawn; the wait needs a new condition", sent["text"])
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now + MIN, "hub-node"), [])
        self.assertEqual(len(self.sends()), 1)
        self.assertIn("ask:meeting-uploads (withdrawn", call("queue")[1])

    def test_hc_send_failing_still_writes_the_pass_state(self):
        call("status", "edit", "lbau", "--after", "item:kv4c")
        call("status", "done", "kv4c")
        real = desk.run

        def run(argv, **kw):
            if argv[:2] == ["hc", "send"]:
                raise desk.subprocess.TimeoutExpired(argv, kw.get("timeout"))
            return real(argv, **kw)

        desk.run = run
        try:
            log = desk.after_pass(self.snaps(), self.data, self.now, "hub-node")
        finally:
            desk.run = real
        self.assertEqual(log[1], "after: could not tell hub-node/t54 that ^lbau is ready: TimeoutExpired")
        self.assertIn(f"hub-node:{self.d}:lbau", json.loads((self.data / desk.AFTER_STATE).read_text()))
        self.assertEqual(desk.after_pass(self.snaps(), self.data, self.now + MIN, "hub-node"), [])

    def test_quiet_desk_is_marked_ready_without_a_message(self):
        call("status", "edit", "lbau", "--after", "item:kv4c")
        call("status", "done", "kv4c")
        log = desk.after_pass(self.snaps(), self.data, self.now, "hub-node", quiet={f"hub-node:{self.d}"})
        self.assertEqual(len(log), 1)
        self.assertIn("lbau", json.loads((self.d / "QUEUE.json").read_text())["ready"])
        self.assertEqual(self.sends(), [])



class FreeTextWaits(GhCase):
    def waits(self):
        return {w["id"]: w for w in desk.free_waits((self.d / "STATUS.md").read_text(), set(desk.desk_ask_map(self.d)))}

    def test_patterns_and_their_suggested_condition(self):
        self.ask("meeting-uploads")
        self.ask("sample-merge-6659-6660")
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work")
        lines = {
            "cbdg": ("Long uploads wait on ask meeting-uploads.", ["ask:meeting-uploads"], True),
            "tws6": ("#6659 and #6660 pass review and wait on `sample-merge-6659-6660`.", [], False),
            "7r4b": ("Start after the meeting-uploads PR merges.", [], False),
            "mwt4": ("Design first, starting after demo-relay#56 lands.", ["pr:demo-relay#56"], True),
            "ve22": ("Recheck once demo-relay #55 is merged.", ["pr:demo-relay#55"], True),
            "y2p5": ("Replace the shim after demo-workspace-tools#3 merges and desk is installed on hub-node.",
                     ["pr:demo-workspace-tools#3"], False),
            "url1": ("Blocked on https://github.com/demo-org/demo-workspace-tools/pull/40.",
                     ["pr:demo-org/demo-workspace-tools#40"], True),
            "item": ("Part 2 waits on ^kv4c.", ["item:kv4c"], True),
            "qlzl": ("Extend sync-hq (after #27 merges).", [], False),
            "frv2": ("After HQ's step 3: run the probe once the owner answers `meeting-uploads` here.", [], False),
            "ans1": ("Waiting on the owner's answer.", [], False),
            "own1": ("Cutover when the owner answers.", [], False),
            "liv1": ("The digest needs the P1 push live first.", [], False),
            "blk1": ("Blocked on the Mac.", [], False),
        }
        for item_id, (text, _, _) in lines.items():
            call("status", "add", "--section", "Now" if item_id == "mwt4" else "Next", "--id", item_id, text)
        call("status", "add", "--section", "Next", "--id", "none", "Closing clear cases after a clean week.")

        call("status", "add", "--section", "Next", "--id", "zdjc",
             "portal/deploy.sh: wait for the socket before 'test -S sock && tailscale serve'.")
        call("status", "add", "--section", "Next", "--id", "j-reminders-due",
             "Reminders: HQ lists a due one as waiting on him until he taps Done.")
        call("status", "add", "--section", "Next", "--id", "quot", 'Its banner reads "blocked on the owner" in red.')
        call("status", "add", "--section", "Later", "--id", "late", "Later: waits on ask meeting-uploads.")
        found = self.waits()
        self.assertNotIn("none", found)
        self.assertNotIn("late", found)
        self.assertNotIn("kv4c", found)
        for item_id in ("zdjc", "j-reminders-due", "quot"):
            self.assertNotIn(item_id, found)
        for item_id, (_, conds, plain) in lines.items():
            self.assertIn(item_id, found)
            self.assertEqual([f"{k}:{v}" for k, v in found[item_id]["conds"]], conds, item_id)
            self.assertEqual(found[item_id]["unambiguous"], plain, item_id)

        self.assertEqual(desk.wait_suggestion(found["7r4b"]), "name what it waits for (ask:meeting-uploads?)")
        self.assertEqual(desk.wait_suggestion(found["qlzl"]), "name what it waits for (#27 (which repo?))")
        self.assertEqual(desk.wait_suggestion(found["own1"]), "name what it waits for")
        self.assertEqual(desk.wait_suggestion(found["cbdg"]), "--after ask:meeting-uploads")
        self.assertNotIn("<", " ".join(desk.wait_suggestion(w) for w in found.values()))

        call("status", "edit", "cbdg", "--after", "ask:meeting-uploads")
        self.assertNotIn("cbdg", self.waits())

    def test_check_warns_once_and_lists_them_with_waits(self):
        self.ask("meeting-uploads", "answered", "2026-12-04T20:00:00Z")
        call("status", "add", "--section", "Next", "--id", "cbdg", "Long uploads wait on ask meeting-uploads.")
        call("status", "add", "--section", "Next", "--id", "qlzl", "Extend sync-hq (after #27 merges), " + "x" * 200)
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0)
        self.assertEqual([l for l in out.splitlines() if "wait" in l],
                         [f"{self.d}: warning: 2 waits in free text (desk check --waits lists them)"])
        code, out, _ = call("check", "--waits", str(self.d))
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "^cbdg [Next] --after ask:meeting-uploads: 'wait on ask meeting-uploads'")
        self.assertTrue(out.splitlines()[1].startswith("^qlzl [Next] name what it waits for (#27 (which repo?))"))
        self.assertTrue(all(len(l) <= 120 for l in out.splitlines()))
        call("status", "edit", "cbdg", "--after", "ask:meeting-uploads")
        self.assertIn("warning: 1 wait in free text", call("check", str(self.d))[1])


class SweepWaits(GhCase):
    def setUp(self):
        super().setUp()
        self.ask("meeting-uploads", "answered", "2026-12-04T20:00:00Z")
        call("status", "add", "--section", "Next", "--id", "cbdg", "Long uploads wait on ask meeting-uploads.")
        call("status", "add", "--section", "Next", "--id", "mwt4", "Start after demo-workspace-tools#56 merges.")
        call("status", "add", "--section", "Next", "--id", "qlzl", "Extend sync-hq (after #27 merges).")
        self.prs({"demo-org/demo-workspace-tools#56": {"state": "OPEN", "mergedAt": None}})
        self.other = self.tmp / "desks" / "product"
        call("init", str(self.other), "--space", "Product", "--title", "planner")
        call("status", "add", "--desk", str(self.other), "--section", "Now", "--id", "c7lx",
             "Release blocked on demo-workspace-tools#56.")
        self.registry = self.tmp / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.d)}, {"machine": "model-node", "path": str(self.other)},
            {"machine": "lab-node", "path": "/nowhere"}]}))
        (self.world / "unreachable").write_text("lab-node\n")

    def test_read_only_lists_every_wait_with_its_state_and_a_summary(self):
        before = {p: p.read_text() for p in (self.d / "STATUS.md", self.other / "STATUS.md")}
        code, out, err = call("sweep-waits", "--registry", str(self.registry))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("(read-only)", out.splitlines()[0])
        self.assertIn(f"hub-node:{self.d} (Tooling / tooling): 3 free-text waits", out)
        self.assertIn("  ^cbdg [Next] 'wait on ask meeting-uploads'\n      suggest: --after ask:meeting-uploads\n"
                      "      state: ALREADY MET: ask:meeting-uploads (answered 2026-12-04T20:00:00Z)\n"
                      "      unambiguous: Long uploads", out)
        self.assertIn("      state: not met: pr:demo-workspace-tools#56 (open)", out)
        self.assertIn("      state: unknown (no PR, ask or item it names can be checked)", out)
        self.assertIn("      for the lead: Extend sync-hq", out)
        self.assertIn(f"model-node:{self.other} (Product / planner): 1 free-text wait", out)
        self.assertIn("unambiguous (on model-node: its lead converts it)", out)
        self.assertIn("Summary: 4 free-text waits on 2 of 2 desks reached (3 in the registry); 1 already met, 0 part met; 3 unambiguous", out)
        self.assertIn(f"  hub-node:{self.d}: 3 waits, 1 already met, 2 unambiguous", out)
        self.assertIn(f"  model-node:{self.other}: 1 waits, 0 already met, 1 unambiguous", out)
        self.assertIn("  not reached: lab-node:/nowhere: lab-node: machine unreachable", out)
        self.assertEqual(before, {p: p.read_text() for p in before})

    def test_a_bare_word_equal_to_an_ask_key_is_never_converted(self):
        call("status", "add", "--section", "Next", "--id", "7r4b", "Start after the meeting-uploads PR merges.")
        out = call("sweep-waits", "--registry", str(self.registry), "--apply")[1]
        self.assertEqual(self.line("7r4b"), "Start after the meeting-uploads PR merges.")
        self.assertIn("  ^7r4b [Next] 'after the meeting-uploads PR merges'\n"
                      "      suggest: name what it waits for (ask:meeting-uploads?)\n"
                      "      state: unknown (no PR, ask or item it names can be checked)\n"
                      "      for the lead: Start after", out)

    def test_a_met_ref_with_an_unnamed_clause_is_part_met(self):
        self.prs({"demo-org/demo-workspace-tools#57": {"state": "MERGED", "mergedAt": "2026-12-04T21:00:00Z"}})
        call("status", "add", "--section", "Next", "--id", "y2p5",
             "Replace the shim after demo-workspace-tools#57 merges and desk is installed on hub-node.")
        out = call("sweep-waits", "--registry", str(self.registry), "--apply")[1]
        self.assertIn("      state: part met (pr:demo-workspace-tools#57 (merged 2026-12-04T21:00:00Z)); still waits on: "
                      "'after demo-workspace-tools#57 merges and desk is installed on hub-node'\n", out)
        self.assertNotIn("ALREADY MET: pr:demo-workspace-tools#57", out)
        self.assertIn("1 already met, 1 part met", out)
        self.assertNotIn("[after", self.line("y2p5"))

    def test_apply_converts_the_unambiguous_ones_on_this_machine_only(self):
        code, out, _ = call("sweep-waits", "--registry", str(self.registry), "--apply")
        self.assertEqual(code, 0)
        self.assertIn("Summary: 4 free-text waits on 2 of 2 desks reached (3 in the registry); 1 already met, 0 part met; 3 unambiguous; 2 converted", out)
        self.assertEqual(self.line("cbdg"), "Long uploads wait on ask meeting-uploads. [after ask:meeting-uploads]")
        self.assertEqual(self.line("mwt4"), "Start after demo-workspace-tools#56 merges. [after pr:demo-workspace-tools#56]")
        self.assertEqual(self.line("qlzl"), "Extend sync-hq (after #27 merges).")
        self.assertNotIn("[after", (self.other / "STATUS.md").read_text())
        self.assertEqual(call("check", str(self.d))[0], 0)

        out = call("sweep-waits", "--registry", str(self.registry))[1]
        self.assertIn(f"hub-node:{self.d} (Tooling / tooling): 1 free-text wait", out)


if __name__ == "__main__":
    unittest.main()
