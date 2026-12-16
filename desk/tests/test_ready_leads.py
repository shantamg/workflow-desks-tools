'test ready leads'
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path

from test_desk import NOW, TmpCase, call, desk
from test_answers import MIN, answer_rec
from test_roles_decisions import HAS_GIT, SpawnBase

HOUR = 3_600_000


def set_workers(d, n):
    text = (d / "DESK.md").read_text()
    (d / "DESK.md").write_text(text.replace("---\n", f"---\nworkers: {n}\n", 1))


RULE = "─" * 40


class World:


    def term(self, tid, state="live", name=None, **labels):
        ls_file = self.world / "ls.json"
        data = json.loads(ls_file.read_text()) if ls_file.exists() else {"machines": [], "terminals": []}
        data["terminals"] = [t for t in data["terminals"] if t["address"] != tid]
        data["terminals"].append({"address": tid, "name": name or tid, "state": state, "agent": "claude-code"})
        ls_file.write_text(json.dumps(data))
        lab_file = self.world / "labels.json"
        all_labels = json.loads(lab_file.read_text()) if lab_file.exists() else {}
        all_labels[tid] = {k.replace("__", "."): v for k, v in labels.items()}
        lab_file.write_text(json.dumps(all_labels))
        get = self.world / "get" / f"{tid}.json"
        old = json.loads(get.read_text()) if get.exists() else {}
        get.write_text(json.dumps(dict(old, name=name or tid, state=state)))

    def worker_row(self, tid, name, section="Live sessions"):
        item = f"{name}-{tid}"
        code, _, err = call("status", "add", "--desk", str(self.d), "--section", section, "--id", item,
                            f"Scratch / {name} ({desk.machine_name()}/{tid}): worker, codex, since 2026-12-08T00:40:00Z")
        self.assertEqual(code, 0, err)
        return item

    def get(self, tid, **fields):
        f = self.world / "get" / f"{tid}.json"
        f.write_text(json.dumps(dict(json.loads(f.read_text()) if f.exists() else {}, **fields)))
        if "status" in fields:
            path = self.world / "ls.json"
            data = json.loads(path.read_text())
            for term in data["terminals"]:
                if term["address"] == tid:
                    term["status"] = fields["status"]["state"]
            path.write_text(json.dumps(data))

    def labels_of(self, tid):
        return json.loads((self.world / "labels.json").read_text()).get(tid, {})

    def sends(self):
        f = self.world / "sends.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []


class ReadyQueue(TmpCase, World):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.d = self.tmp / "desks" / "scratch" / "throwaway"
        call("init", str(self.d), "--space", "Scratch", "--title", "throwaway")
        self.cd(self.d)

    def test_ready_marks_an_item_and_queue_lists_oldest_first(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "Queued work can't be dropped")
        code, out, err = call("status", "add", "--section", "Next", "--id", "piq5", "--ready", "Cache the checkout")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("`piq5` under Next is ready since", out)
        call("status", "ready", "kv4c")
        q = json.loads((self.d / "QUEUE.json").read_text())
        self.assertEqual(sorted(q["ready"]), ["kv4c", "piq5"])

        q["ready"]["piq5"]["at"] = desk.iso(desk.now_ms() - 3 * HOUR)
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        code, out, _ = call("queue")
        lines = out.splitlines()
        self.assertEqual(lines[0], "workers: 0 live of 2")
        self.assertTrue(lines[1].startswith("^piq5  ready 3.0 h  waiting  Cache the checkout"), lines[1])
        self.assertTrue(lines[2].startswith("^kv4c  ready "), lines[2])
        self.assertIn('"cmd": "ready", "id": "kv4c"', (self.d / "STATUS.journal.jsonl").read_text())
        self.assertIn("nothing changed", call("status", "ready", "kv4c")[1])

        call("status", "done", "piq5")
        self.assertNotIn("piq5", call("queue")[1])
        self.assertIn("no longer ready", call("status", "ready", "kv4c", "--off")[1])
        self.assertIn("no ready items", call("queue")[1])
        self.assertIn("no line with the id `nope`", call("status", "ready", "nope")[2])
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_worker_limit_comes_from_desk_md_else_two(self):
        self.assertEqual(desk.worker_limit((self.d / "DESK.md").read_text()), 2)
        set_workers(self.d, 4)
        self.assertEqual(desk.worker_limit((self.d / "DESK.md").read_text()), 4)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_check_reports_a_workers_value_that_falls_back_to_two(self):
        base = (self.d / "DESK.md").read_text()
        for value in ("capcity", "Capacity", '"capacity"', "'4'", "4  # four", "0", "-1", "+3", "04", ""):
            (self.d / "DESK.md").write_text(base.replace("---\n", f"---\nworkers: {value}\n", 1))
            code, out, err = call("check", str(self.d))
            self.assertEqual(code, 1, value)
            self.assertIn(f"workers: {value!r} is not a positive integer or exactly 'capacity'", out + err)
            self.assertIn("it falls back to 2", out + err)
            self.assertEqual(desk.worker_limit((self.d / "DESK.md").read_text()), 2, value)
        for value, limit in (("capacity", None), ("3", 3), ("12", 12)):
            (self.d / "DESK.md").write_text(base.replace("---\n", f"---\nworkers: {value}\n", 1))
            self.assertEqual(call("check", str(self.d))[0], 0, value)
            self.assertEqual(desk.worker_limit((self.d / "DESK.md").read_text()), limit)

    def test_check_reports_a_max_workers_it_would_not_honour(self):
        set_workers(self.d, "capacity")
        base = (self.d / "DESK.md").read_text()
        for value in ("0", "three", "3 # cap"):
            (self.d / "DESK.md").write_text(base.replace("---\n", f"---\nmax_workers: {value}\n", 1))
            out = "".join(call("check", str(self.d))[1:])
            self.assertIn(f"max_workers: {value!r} is not a positive integer; `desk spawn --role worker` refuses until it is fixed", out)
        (self.d / "DESK.md").write_text(base.replace("workers: capacity", "workers: 3")
                                        .replace("---\n", "---\nmax_workers: 5\n", 1))
        self.assertIn("max_workers applies only with 'workers: capacity'", "".join(call("check", str(self.d))[1:]))
        self.assertIsNone(desk.worker_cap((self.d / "DESK.md").read_text()))

    def test_max_workers_caps_a_capacity_desk_in_the_queue(self):
        set_workers(self.d, "capacity")
        self.assertEqual(call("queue")[1].splitlines()[0], "workers: 0 live (host capacity)")
        set_workers(self.d, "capacity\nmax_workers: 3")
        self.assertEqual(call("check", str(self.d))[0], 0)
        self.assertEqual(call("queue")[1].splitlines()[0], "workers: 0 live (host capacity, at most 3)")

    def test_check_warns_when_a_ready_item_waits_past_two_hours_with_a_free_slot(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "--ready", "Queued work")
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["ready"]["kv4c"]["at"] = desk.iso(desk.now_ms() - 3 * HOUR)
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        code, out, _ = call("check", str(self.d))
        self.assertEqual(code, 0)
        self.assertIn("warning: ready item ^kv4c has had no live worker for 3.0 h while 2 of 2 worker slots "
                      "are free", out)

        q["workers"]["kv4c"] = [{"terminal": "hub-node/t70", "name": "w", "at": desk.iso(desk.now_ms() - 2.5 * HOUR)}]
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        self.term("t70", state="finished", desk=str(self.d), role="worker")
        self.get("t70", finished_ms=desk.now_ms() - 30 * MIN)
        self.assertNotIn("ready item", call("check", str(self.d))[1])

        self.get("t70", finished_ms=desk.now_ms() - 3 * HOUR)
        self.assertIn("ready item ^kv4c", call("check", str(self.d))[1])
        self.term("t71", desk=str(self.d), role="worker")
        self.term("t72", desk=str(self.d), role="worker")
        self.worker_row("t71", "one")
        self.worker_row("t72", "two")
        self.assertNotIn("ready item", call("check", str(self.d))[1])


    def test_an_item_stops_waiting_under_now_or_parked_and_waits_again_with_no_worker(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "--ready", "Queued work")
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["ready"]["kv4c"]["at"] = desk.iso(desk.now_ms() - 3 * HOUR)
        (self.d / "QUEUE.json").write_text(json.dumps(q))

        q["workers"]["kv4c"] = [{"terminal": "hub-node/t70", "name": "w", "at": desk.iso(desk.now_ms() - 3 * HOUR)}]
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        self.term("t70", state="finished", desk=str(self.d), role="worker")
        self.get("t70", finished_ms=desk.now_ms() - 3 * HOUR)
        self.assertIn("^kv4c  ready 3.0 h  in progress, no worker", call("queue")[1])
        self.assertIn("ready item ^kv4c", call("check", str(self.d))[1])

        call("status", "sublist", "--section", "Now", "Ready to publish")
        call("status", "move", "kv4c", "--section", "Now/Ready to publish")
        self.assertIn("^kv4c  ready 3.0 h  started (under Now)", call("queue")[1])
        self.assertNotIn("ready item", call("check", str(self.d))[1])

        call("status", "move", "kv4c", "--section", "Waiting on owner")
        self.assertIn("parked (waiting on owner)", call("queue")[1])
        self.assertNotIn("ready item", call("check", str(self.d))[1])

        call("status", "move", "kv4c", "--section", "Next")
        self.assertIn("ready item ^kv4c", call("check", str(self.d))[1])


@unittest.skipUnless(HAS_GIT, "git is not installed")
class SpawnFromTheQueue(SpawnBase, World):
    def setUp(self):
        super().setUp()
        self.cd(self.d)
        call("status", "add", "--section", "Next", "--id", "kv4c", "--ready", "Queued work can't be dropped")
        call("status", "add", "--section", "Next", "--id", "piq5", "--ready", "Cache the checkout")
        call("status", "add", "--section", "Next", "--id", "mnmc", "Send to HQ Shortcut")
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["ready"]["kv4c"]["at"] = desk.iso(desk.now_ms() - 2 * HOUR)
        (self.d / "QUEUE.json").write_text(json.dumps(q))

    def spawned_tid(self):
        return json.loads((self.world / "ls.json").read_text())["terminals"][-1]["address"]

    def as_lead(self):
        self.term("t30", name="tooling-lead", desk=str(self.d), role="lead", space="Scratch")
        os.environ["HC_TERMINAL_ID"] = "t30"

    def test_a_spawn_not_by_a_lead_is_unchanged(self):
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "look around")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(self.spawns()), 1)

    def test_capacity_refusal_leaves_the_item_ready_to_retry(self):
        self.as_lead()
        set_workers(self.d, "capacity")
        refused = self.world / "refuse_spawn"
        refused.touch()
        args = ("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
        code, _, err = self.spawn(*args)
        self.assertEqual(code, 2)
        self.assertIn("exit 75", err)
        self.assertEqual(self.spawns()[0][0], "--require-capacity")
        self.assertEqual(json.loads((self.d / "QUEUE.json").read_text())["workers"], {})
        self.assertIn("waiting  Queued work", call("queue")[1])
        refused.unlink()
        code, out, err = self.spawn(*args)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("linked to ^kv4c", out)

    def test_a_ceiling_that_cannot_be_read_refuses_the_spawn(self):

        base = (self.d / "DESK.md").read_text()
        for line in ("capacity\nmax_workers: two", "capacity\nmax_workers: 2 # for now",
                     "capacity\nmax_workers: 2\nmax_claude_workers: none", "2\nmax_workers: 0",
                     "capacity\nmax_claude_workers: 2\nclaude_workers_until: tomorrow"):
            (self.d / "DESK.md").write_text(base)
            set_workers(self.d, line)
            code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
            self.assertEqual(code, 2, line)
            self.assertIn(f"{line.splitlines()[-1].split(':')[0]}: ", err)
            self.assertIn("cannot be read; no worker started", err)
        for value in ("Capacity", "capacity # host", "0", ""):
            (self.d / "DESK.md").write_text(base.replace("---\n", f"---\nworkers: {value}\nmax_workers: 1\n", 1))
            code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
            self.assertEqual(code, 2, value)
            self.assertIn("is not a positive integer or exactly `capacity`", err)
        head, _, body = base.partition("---\n")[2].partition("---\n")
        (self.d / "DESK.md").write_text("---\nworkers: capacity\nmax_workers: 1\n" + head + body)
        self.term("t4a", name="existing", desk=str(self.d), role="worker")
        self.worker_row("t4a", "existing")
        code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
        self.assertEqual(code, 2)
        self.assertIn("`---` header never closes", err)
        for text in ("\n" + base.replace("---\n", "---\nworkers: capacity\nmax_workers: 1\n", 1),
                     "\ufeff" + base.replace("---\n", "---\nworkers: capacity\nmax_workers: 1\n", 1)):
            (self.d / "DESK.md").write_text(text)
            code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
            self.assertEqual(code, 2, text[:20])
            self.assertIn("header is not on the first line", err)
        for line in ("Max_workers: 1", "max_workers = 1", "max-workers: 1", "max_workers 1", "maxworkers: 1"):
            (self.d / "DESK.md").write_text(base.replace("---\n", f"---\nworkers: capacity\n{line}\n", 1))
            code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
            self.assertEqual(code, 2, line)
            self.assertIn("looks like a worker setting", err)
        self.assertFalse(self.spawns())
        (self.d / "DESK.md").write_text(base.replace("---\n", "---\nnote: two workers at most\n", 1))
        self.assertEqual(self.spawn("--role", "worker", "--name", "w-0", "--item", "kv4c", "build it")[0], 0)
        self.term("t4b", state="exited", desk=str(self.d), role="worker")
        (self.d / "DESK.md").write_text(base.partition("---\n")[2].partition("---\n")[2])
        self.term("t4a", state="exited", desk=str(self.d), role="worker")
        self.assertEqual(self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")[0], 0)

    def test_max_workers_refuses_a_capacity_spawn_at_the_ceiling(self):
        set_workers(self.d, "capacity\nmax_workers: 2")
        self.term("t4a", name="existing", desk=str(self.d), role="worker")
        self.worker_row("t4a", "existing")
        args = ("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
        code, out, err = self.spawn(*args)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.spawns()[0][0], "--require-capacity")
        code, _, err = self.spawn("--role", "worker", "--name", "w-2", "--item", "kv4c", "more")
        self.assertEqual(code, 2)
        self.assertIn("has 2 or more live workers, its DESK.md max_workers", err)
        self.assertEqual(len(self.spawns()), 1)
        self.term("t4a", state="exited", desk=str(self.d), role="worker")
        self.assertEqual(self.spawn("--role", "worker", "--name", "w-2", "--item", "kv4c", "more")[0], 0)
        self.assertEqual(len(self.spawns()), 2)

    def test_a_lead_spawn_is_never_held_by_the_worker_ceiling(self):

        set_workers(self.d, "capacity\nmax_workers: 1")
        self.term("t4a", name="existing", desk=str(self.d), role="worker")
        self.worker_row("t4a", "existing")
        self.assertIn("its DESK.md max_workers", self.spawn("--role", "worker", "--name", "w-1", "more")[2])
        code, out, err = self.spawn("--role", "lead", "--name", "lead-2", "lead it")
        self.assertNotIn("max_workers", err)
        self.assertEqual(len(self.spawns()), 1)
        self.assertNotIn("--require-capacity", self.spawns()[0])

    def test_a_lead_naming_a_newer_ready_item_must_take_the_oldest(self):
        self.as_lead()
        code, _, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "piq5", "cache it")
        self.assertEqual(code, 2)
        self.assertIn("refused: ^piq5 is a newer ready item, and the oldest ready item is ^kv4c (ready 2.0 h): "
                      "Queued work can't be dropped. Start it with --item kv4c, or say why this goes first with "
                      "--jump", err)
        self.assertEqual(self.spawns(), [])
        self.assertFalse((self.d / "DECISIONS.tsv").exists())
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("linked to ^kv4c", out)
        self.assertNotIn("not linked to a ready item", out)
        q = json.loads((self.d / "QUEUE.json").read_text())
        (worker,) = q["workers"]["kv4c"]
        tid = worker["terminal"].rpartition("/")[2]
        self.assertIn(f"started Scratch / w-1 (hub-node/{tid})", out)
        self.assertEqual((worker["terminal"], self.labels(tid)["item"]), (f"hub-node/{tid}", "kv4c"))
        self.assertIn("for ^kv4c", (self.d / "STATUS.md").read_text())

        code, out, err = self.spawn("--role", "worker", "--name", "w-2", "--item", "piq5", "cache it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"^kv4c  ready 2.0 h  worker hub-node/{tid}", call("queue")[1])

    def test_the_desk_md_flow_goes_ahead_with_the_oldest_item_named(self):


        self.as_lead()
        code, out, err = self.spawn("--role", "worker", "--name", "v-1", "--worktree", "tooling/other",
                                    "verify the other PR")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("not linked to a ready item; oldest ready ^kv4c has waited 2.0 h", out.splitlines())
        self.assertEqual(len(self.spawns()), 1)
        self.assertNotIn("item", self.labels(self.spawned_tid()))

        code, out, err = self.spawn("--role", "worker", "--name", "w-2", "look around")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("oldest ready ^kv4c has waited 2.0 h", out)
        code, out, err = self.spawn("--role", "worker", "--name", "w-3", "--item", "mnmc", "build the shortcut")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("not linked to a ready item; oldest ready ^kv4c", out)
        self.assertFalse((self.d / "DECISIONS.tsv").exists())

        self.assertIn("^kv4c  ready 2.0 h  waiting", call("queue")[1])

    def test_the_item_is_inferred_from_the_worktree_branch_or_its_pr(self):
        self.as_lead()
        call("status", "add", "--section", "Next", "--id", "rq40", "--ready",
             "Ready queue: verify tooling/ready-queue")
        code, out, err = self.spawn("--role", "worker", "--name", "v-1", "--worktree", "tooling/ready-queue",
                                    "verify it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("linked to ^rq40 in QUEUE.json (its line names tooling/ready-queue or its PR)", out)
        self.assertNotIn("not linked", out)
        tid = self.spawned_tid()
        self.assertEqual(self.labels(tid)["item"], "rq40")
        self.assertEqual(json.loads((self.d / "QUEUE.json").read_text())["workers"]["rq40"][0]["terminal"],
                         f"hub-node/{tid}")

        call("status", "add", "--section", "Next", "--id", "pr41", "Fix the findings on demo-workspace-tools#41")
        gh = self.tmp / "bin" / "gh"
        gh.write_text("#!/bin/sh\n[ \"$4\" = tooling/shortcut ] && "
                      "echo '[{\"url\": \"https://github.com/o/demo-workspace-tools/pull/41\"}]' || echo '[]'\n")
        gh.chmod(0o755)
        code, out, err = self.spawn("--role", "worker", "--name", "f-1", "--worktree", "tooling/shortcut", "fix it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("linked to ^pr41", out)
        self.assertEqual(self.labels(self.spawned_tid())["item"], "pr41")

    def test_a_jump_with_a_reason_is_recorded(self):
        self.as_lead()
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "mnmc",
                                    "--jump", "the owner asked for it today", "build the shortcut")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("recorded in", out)
        rows = desk.parse_decisions((self.d / "DECISIONS.tsv").read_text().splitlines())
        self.assertEqual(rows[-1]["why"], "the owner asked for it today")
        self.assertIn("for ^mnmc ahead of the oldest ready item ^kv4c", rows[-1]["what"])
        self.assertIn("^kv4c, ^piq5 waiting", rows[-1]["evidence"])
        self.assertIn(" (hub-node/t30)", rows[-1]["session"])
        self.assertIn("--jump needs the reason", self.spawn("--role", "worker", "--name", "w-2", "--item", "mnmc",
                                                            "--jump", " ", "x")[2])

    def test_more_work_on_a_started_item_is_never_refused(self):
        self.as_lead()


        self.assertEqual(self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")[0], 0)
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["workers"]["piq5"] = [{"terminal": "hub-node/t69", "name": "old", "at": desk.iso(desk.now_ms())}]
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        self.term("t69", state="finished", desk=str(self.d), role="worker")
        for tid in [w["terminal"].rpartition("/")[2] for w in q["workers"]["kv4c"]]:
            self.term(tid, state="finished", desk=str(self.d), role="worker", item="kv4c")
        code, _, err = self.spawn("--role", "worker", "--name", "v-1", "--item", "piq5", "verify piq5")
        self.assertEqual((code, err), (0, ""))

        call("status", "add", "--section", "Next", "--id", "pr40", "--ready", "Fix findings on PR #40")
        code, _, err = self.spawn("--role", "worker", "--name", "f-1", "--item", "pr40", "fix the findings")
        self.assertEqual((code, err), (0, ""))
        call("status", "add", "--section", "Now", "--id", "nowx", "Something under way")
        self.assertEqual(self.spawn("--role", "worker", "--name", "f-2", "--item", "nowx", "help")[0], 0)

        call("status", "ready", "mnmc")
        code, _, err = self.spawn("--role", "worker", "--name", "w-3", "--item", "mnmc", "new work")
        self.assertEqual(code, 2)
        self.assertIn("oldest ready item is ^kv4c", err)
        self.assertIn("goes ahead with --item <its id>", err)
        self.assertFalse((self.d / "DECISIONS.tsv").exists())

    def test_no_ready_items_leaves_a_lead_spawn_unchanged(self):
        self.as_lead()
        call("status", "ready", "kv4c", "--off")
        call("status", "ready", "piq5", "--off")
        code, _, err = self.spawn("--role", "worker", "--name", "w-1", "anything")
        self.assertEqual((code, err), (0, ""))

    def test_item_must_be_an_open_line(self):
        self.assertIn("--item nope: no line with that id", self.spawn("--role", "worker", "--name", "w",
                                                                      "--item", "nope", "x")[2])
        self.assertIn("--item and --jump are for a worker", self.spawn("--role", "lead", "--name", "l",
                                                                       "--item", "kv4c", "x")[2])


class NudgeReplay(TmpCase, World):


    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        set_workers(self.d, 4)
        self.cd(self.d)
        self.now = desk.now_ms()
        call("status", "add", "--section", "Next", "--id", "kv4c", "--ready", "Queued work can't be dropped")
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["ready"]["kv4c"]["at"] = desk.iso(self.now - 2 * HOUR)
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", space="Tooling")
        self.workers = ["t4d", "t4e", "t4f", "t4g"]
        for tid in self.workers:
            self.term(tid, desk=str(self.d), role="worker")
            self.worker_row(tid, "worker")
        self.data = self.tmp / "hq" / "data"
        self.data.mkdir(parents=True)

    def snaps(self):
        entry = {"machine": "hub-node", "path": str(self.d)}
        snap = desk.gather_desk(entry, "hub-node")
        self.assertTrue(snap["ok"], snap)
        return [snap]

    def test_the_nudge_fires_when_slots_free_and_repeats_every_half_hour(self):
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now), [])
        for tid in self.workers:
            self.term(tid, state="exited", desk=str(self.d), role="worker")
        log = desk.ready_nudges(self.snaps(), self.data, self.now)
        self.assertEqual(log, [f"ready nudge sent to hub-node/t54 (hub-node:{self.d}): ^kv4c"])
        (sent,) = self.sends()
        self.assertEqual(sent["target"], "t54")
        self.assertTrue(sent["text"].startswith(f"{desk.WATCH_MARK} slot free: oldest ready ^kv4c (ready 2.0 h): "
                                                "Queued work can't be dropped. 0 of 4 workers live"), sent["text"])
        self.assertEqual(desk.prompt_kind(sent["text"]), desk.prompt_kind(desk.WRONG_REMINDER))
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now + 29 * MIN), [])
        self.assertEqual(len(desk.ready_nudges(self.snaps(), self.data, self.now + 31 * MIN)), 1)
        self.assertEqual(len(self.sends()), 2)

    def test_capacity_mode_nudges_even_when_the_old_count_is_full(self):
        p = self.d / "DESK.md"
        p.write_text(p.read_text().replace("workers: 4", "workers: capacity"))
        self.assertIn("workers: 4 live (host capacity)", call("queue")[1])
        self.assertEqual(len(desk.ready_nudges(self.snaps(), self.data, self.now)), 1)
        self.assertIn("check host capacity: oldest ready", self.sends()[0]["text"])

    def test_max_workers_stops_capacity_nudges_and_check_warnings_at_the_ceiling(self):
        p = self.d / "DESK.md"
        p.write_text(p.read_text().replace("workers: 4", "workers: capacity\nmax_workers: 4"))
        self.assertIn("workers: 4 live (host capacity, at most 4)", call("queue")[1])
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now), [])
        self.assertEqual(desk.queue_warnings(self.d, self.now + HOUR), [])
        self.term("t4g", state="exited", desk=str(self.d), role="worker")
        self.assertEqual(len(desk.ready_nudges(self.snaps(), self.data, self.now)), 1)

    def test_done_worker_frees_a_slot_in_queue_and_watch(self):
        p = self.d / "DESK.md"
        p.write_text(p.read_text().replace("workers: 4", "workers: capacity\nmax_workers: 4"))
        self.get("t4g", status={"state": "done"})
        self.assertIn("workers: 3 live (host capacity, at most 4)", call("queue")[1])
        self.assertEqual(len(desk.ready_nudges(self.snaps(), self.data, self.now)), 1)

    def test_one_free_slot_is_enough_and_a_live_worker_on_the_item_stops_it(self):
        self.term("t4g", state="exited", desk=str(self.d), role="worker")
        self.assertEqual(len(desk.ready_nudges(self.snaps(), self.data, self.now)), 1)
        q = json.loads((self.d / "QUEUE.json").read_text())
        q["workers"]["kv4c"] = [{"terminal": "hub-node/t4f", "name": "w", "at": desk.iso(self.now)}]
        (self.d / "QUEUE.json").write_text(json.dumps(q))
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now + HOUR), [])

    def test_no_lead_no_nudge_and_quiet_desks_are_skipped(self):
        for tid in self.workers:
            self.term(tid, state="exited", desk=str(self.d), role="worker")
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now, quiet={f"hub-node:{self.d}"}), [])
        self.term("t54", state="finished", desk=str(self.d), role="lead")
        self.assertEqual(desk.ready_nudges(self.snaps(), self.data, self.now), [])
        self.assertEqual(self.sends(), [])


class RenewalCheck(TmpCase, World):


    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        (self.world / "read").mkdir()
        self.d = self.tmp / "desks" / "sample"
        call("init", str(self.d), "--space", "Sample", "--title", "sample")
        self.asks = {}
        for k in ("q1", "q2", "q3"):
            self.asks[k] = desk.new_ask(k, "Q\nmore", ["OK: go", "No: stop"], NOW, self.d,
                                        {"label": "Sample / sample-lead (hub-node/t3t)", "machine": "hub-node",
                                         "terminal": "t3t"})
            desk.write_json(self.d / "ASKS" / f"{k}.json", self.asks[k])
        self.term("t3t", name="sample-lead", desk=str(self.d), role="lead", lead_proof="ok", space="Sample")
        self.get("t3t", created_ms=NOW - 72 * HOUR, status={"state": "idle"})
        (self.world / "read" / "t3t.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        self.term("t54", name="sample-lead-renew", desk=str(self.d), role="lead", lead_proof="pending",
                  space="Sample")
        self.get("t54", created_ms=NOW, status={"state": "idle"}, turn=1)
        (self.world / "read" / "t54.txt").write_text(f"❯ [desk-brief:lead] you lead\n● ok\n{RULE}\n❯\xa0\n{RULE}\n")

    def check_in(self, tid):

        os.environ["HC_TERMINAL_ID"] = tid
        try:
            return [l for l in call("check", str(self.d))[1].splitlines() if " lead" in l]
        finally:
            os.environ.pop("HC_TERMINAL_ID", None)

    def answer(self, key):

        before = len(self.sends())
        rec = answer_rec(key[1] * 24, f"hub-node:{self.d}:{key}", NOW, answer="OK: go", choice="OK",
                         asked_at=self.asks[key]["asked_at"])
        self.assertEqual(desk.apply_answer(self.d, desk.delivery_payload(rec), NOW + MIN)["result"], "delivered")
        return [s["target"] for s in self.sends()[before:]]

    def assert_never_closes_itself(self, tid, lines):
        for line in lines:
            self.assertNotRegex(line, rf"close it with `[^`]*hc kill {tid}`", line)
            self.assertNotIn("Close the other", line)

    def test_a_renewal_names_no_lead_to_close_until_the_new_one_is_proven(self):
        self.term("t3t", name="sample-lead", desk=str(self.d), role="lead", lead_proof="ok", space="Sample",
                  renewing="2026-12-05T10:53:22Z")
        for tid in ("t54", "t3t"):
            lines = self.check_in(tid)
            self.assertEqual(lines, [
                f"{self.d}: warning: lead sample-lead-renew (hub-node/t54) is not yet proven (lead_proof=pending): "
                "it is the renewal of hub-node/t3t (`desk renew` since 2026-12-05T10:53:22Z), which keeps answers and "
                "nudges until `desk renew --apply` on hub-node proves sample-lead-renew, then closes hub-node/t3t "
                "itself: close neither (look with `hc exec --on hub-node -- hc read t54`)"])
            self.assert_never_closes_itself(tid, lines)
        self.assertEqual((self.answer("q1"), desk.desk_lead(self.d)), (["t3t"], "t3t"))

        desk.run(["hc", "kill", "t3t"])
        self.assertEqual(self.answer("q2"), ["t54"])
        desk.mark_lead_proven(self.d, "t54", link=False)
        self.assertEqual(self.check_in("t54"), [])
        self.assertEqual((self.answer("q3"), desk.desk_lead(self.d)), (["t54"], "t54"))

    def test_a_takeover_closes_the_old_lead_only_once_the_new_one_is_proven(self):

        new_lines = self.check_in("t54")
        self.assertEqual(len(new_lines), 1)
        self.assertIn("lead sample-lead-renew (hub-node/t54) is not yet proven (lead_proof=pending): it is taking over "
                      "from hub-node/t3t, which keeps answers and nudges until it is proven. nothing waits on its "
                      f"screen: `{desk.desk_cmd()} spawn --desk {self.d} --role lead --name sample-lead-renew "
                      "\"prove again\"` proves it", new_lines[0])
        self.assertIn("once proven, hub-node/t3t is retired: close it then. Or, to keep hub-node/t3t instead: it is "
                      "this session, so never close it from here: the owner or another session closes it with "
                      "`hc exec --on hub-node -- hc kill t54`", new_lines[0])
        self.assert_never_closes_itself("t54", new_lines)
        old_lines = self.check_in("t3t")
        self.assertIn("Or, to keep hub-node/t3t instead: close it with `hc exec --on hub-node -- hc kill t54`",
                      old_lines[0])
        self.assertNotIn("hc kill t3t", old_lines[0])
        self.assertEqual((self.answer("q1"), desk.desk_lead(self.d)), (["t3t"], "t3t"))

        code, out, _ = call("spawn", "--desk", str(self.d), "--role", "lead", "--name", "sample-lead-renew",
                            "prove again")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.labels_of("t54")["lead_proof"], self.labels_of("t3t")["lead_proof"]), ("ok", "retired"))
        retired = (f"{self.d}: warning: lead sample-lead (hub-node/t3t) was taken over (lead_proof=retired): it is never "
                   "proven again and gets no answers or nudges (its asks went to the lead that took over); ")
        self.assertEqual(self.check_in("t54"), [retired + "close it with `hc exec --on hub-node -- hc kill t3t`"])
        self.assertEqual(self.check_in("t3t"), [retired + "it is this session, so never close it from here: the owner "
                                                "or another session closes it with `hc exec --on hub-node -- hc kill t3t`"])
        self.assertEqual((self.answer("q2"), desk.desk_lead(self.d)), (["t54"], "t54"))

        desk.run(["hc", "kill", "t3t"])
        self.assertEqual((self.check_in("t54"), self.check_in("t3t")), ([], []))
        self.assertEqual(self.answer("q3"), ["t54"])

    def test_two_proven_leads_name_the_one_to_close_and_never_the_session_itself(self):
        self.term("t54", name="sample-lead-renew", desk=str(self.d), role="lead", lead_proof="ok", space="Sample")
        self.assertEqual(desk.desk_lead(self.d), "t54")
        head = (f"{self.d}: warning: two live leads: sample-lead (hub-node/t3t), sample-lead-renew (hub-node/t54); "
                "answers and nudges go to hub-node/t54 (the newest proven one, else the newest). Close the other: "
                "hub-node/t3t: ")
        self.assertEqual(self.check_in("t54"), [head + "close it with `hc exec --on hub-node -- hc kill t3t`"])
        self.assertEqual(self.check_in("t3t"), [head + "it is this session, so never close it from here: the owner "
                                                "or another session closes it with `hc exec --on hub-node -- hc kill t3t`"])


class LeadsComeBack(TmpCase, World):


    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.d = self.tmp / "desks" / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.term("t1b", state="finished", name="tooling-lead", desk=str(self.d), role="lead", space="Tooling")
        self.ask = desk.new_ask("queue-order-fyi", "Queue order\nmore", ["OK: go", "Object: stop"], NOW, self.d,
                                {"label": "Tooling / tooling-lead (hub-node/t1b)", "machine": "hub-node",
                                 "terminal": "t1b"})
        desk.write_json(self.d / "ASKS" / "queue-order-fyi.json", self.ask)
        (self.d / "STATUS.md").write_text(desk.status_with_ask((self.d / "STATUS.md").read_text(), self.ask))
        self._ancestors = desk.agent_ancestors
        desk.agent_ancestors = lambda *_: 1

    def tearDown(self):
        desk.agent_ancestors = self._ancestors
        super().tearDown()

    def stored(self):
        return json.loads((self.d / "ASKS" / "queue-order-fyi.json").read_text())

    def test_the_resume_hook_carries_role_space_and_asks_from_t1b_to_t54(self):
        self.term("t54", name="tooling-lead", agent__resumed_from="t1b", agent__kind="claude")
        os.environ["HC_TERMINAL_ID"] = "t54"
        out = io.StringIO()
        desk.guarded(desk.session_start, io.StringIO(json.dumps(
            {"session_id": "s1", "cwd": str(self.d), "source": "resume"})), out, dict(os.environ))
        self.assertIn("additionalContext", out.getvalue())
        labels = self.labels_of("t54")

        self.assertEqual((labels["desk"], labels["space"], labels["role"], labels["lead_proof"]),
                         (str(self.d), "Tooling", "lead", "pending"))
        by = self.stored()["asked_by"]
        self.assertEqual((by["terminal"], by["was"]), ("t54", ["t1b"]))
        self.assertEqual(by["label"], "Tooling / tooling-lead (hub-node/t54)")
        self.assertIn("- Ask `queue-order-fyi` from Tooling / tooling-lead (hub-node/t54)",
                      (self.d / "STATUS.md").read_text())
        self.assertEqual(labels["needs-owner"], "queue-order-fyi")
        self.assertIn("resumed from t1b; labels role=lead lead_proof=pending", (desk.STATE_DIR / "hook.log").read_text())

        self.assertIn("telegram-link skipped: lead_proof=pending (its proof links it)",
                      (desk.STATE_DIR / "hook.log").read_text())
        self.assertEqual(desk.check_desk(self.d), [])

    def test_a_session_resumed_from_another_desk_takes_nothing(self):
        other = self.tmp / "desks" / "other"
        call("init", str(other), "--space", "Other", "--title", "other")
        self.term("t2a", state="finished", desk=str(other), role="lead", space="Other")
        self.term("t55", agent__resumed_from="t2a")
        self.assertIn("not of this desk", desk.carry_resumed(self.d, "t55"))
        self.assertNotIn("role", self.labels_of("t55"))

    def hook(self, tid):
        os.environ["HC_TERMINAL_ID"] = tid
        desk.guarded(desk.session_start, io.StringIO(json.dumps(
            {"session_id": "s-" + tid, "cwd": str(self.d), "source": "resume"})), io.StringIO(), dict(os.environ))

    def test_two_resumes_of_one_lead_give_one_lead(self):
        self.term("t54", agent__resumed_from="t1b")
        self.hook("t54")
        self.term("t60", agent__resumed_from="t1b")
        self.hook("t60")
        self.assertEqual((self.labels_of("t54")["role"], self.labels_of("t54")["lead_proof"]), ("lead", "pending"))
        self.assertNotIn("role", self.labels_of("t60"))
        self.assertNotIn("lead_proof", self.labels_of("t60"))
        self.assertEqual(self.labels_of("t60")["desk"], str(self.d))
        self.assertEqual(self.stored()["asked_by"]["terminal"], "t54")
        self.assertIn("the desk already has a live lead: t54, so only desk and space are carried",
                      (desk.STATE_DIR / "hook.log").read_text())

    def test_a_terminal_resumed_from_a_live_lead_is_not_a_lead(self):
        self.term("t30", name="lead", desk=str(self.d), role="lead", space="Tooling")
        self.term("t70", agent__resumed_from="t30")
        note = desk.carry_resumed(self.d, "t70")
        self.assertIn("t30 is still live, so only desk and space are carried", note)
        self.assertEqual(self.labels_of("t70"), {"agent.resumed_from": "t30", "desk": str(self.d), "space": "Tooling"})

        self.term("t2w", state="finished", desk=str(self.d), role="worker")
        self.term("t71", agent__resumed_from="t2w")
        desk.carry_resumed(self.d, "t71")
        self.assertEqual(self.labels_of("t71")["role"], "worker")

    def test_two_live_leads_resolve_to_the_newest_and_check_warns(self):
        self.term("t31", name="lead-a", desk=str(self.d), role="lead")
        self.term("t30", name="lead-b", desk=str(self.d), role="lead")
        self.get("t31", created_ms=NOW - HOUR)
        self.get("t30", created_ms=NOW)
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual(res["result"], "delivered")
        self.assertEqual([s["target"] for s in self.sends()], ["t30"])
        out = call("check", str(self.d))[1]
        self.assertIn("warning: two live leads: lead-a (hub-node/t31), lead-b (hub-node/t30); answers and nudges go "
                      "to hub-node/t30 (the newest proven one, else the newest)", out)

    def test_a_pending_lead_is_the_desks_lead_and_check_names_it(self):

        self.term("t40", name="lead-1", desk=str(self.d), role="lead", lead_proof="pending")
        desk.status_add(self.d, "Live sessions", "Tooling / lead-1 (hub-node/t40): lead (proof pending), claude, "
                        "since x", item_id="lead-1-t40")
        self.assertEqual(desk.live_leads(self.d), ["t40"])
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual(res["result"], "delivered")
        self.assertEqual([s["target"] for s in self.sends()], ["t40"])
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t40.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n\n" + "▔" * 40 +
                                                     "\n  Do you trust the files in this folder?\n")
        out = call("check", str(self.d))[1]
        self.assertIn("warning: lead lead-1 (hub-node/t40) is not yet proven (lead_proof=pending); until it is, it "
                      "counts as the desk's lead only with no proven one. stuck: trust dialog on its screen; look "
                      "with `hc exec --on hub-node -- hc read t40` and answer it in the Herdr app", out)
        self.assertIn(f"the next pass of HQ's `desk watch` on hub-node proves it; or close it with `hc exec --on hub-node -- "
                      f"hc kill t40` and `{desk.desk_cmd()} status drop lead-1-t40 --desk {self.d}`", out)
        self.assertNotIn("no live lead", out)
        (self.world / "read" / "t40.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        self.get("t40", status={"state": "idle"})

        self.assertIn("HQ's `desk watch` on hub-node cannot prove it yet: neither the last 500 lines of its screen nor "
                      "its hook's prompt record show the brief", call("check", str(self.d))[1])
        (self.world / "read" / "t40.txt").write_text(f"{desk.brief_mark('lead')} go\n{RULE}\n❯\xa0\n{RULE}\n")
        self.assertIn("nothing waits on its screen: the next pass of HQ's `desk watch` on hub-node proves it",
                      call("check", str(self.d))[1])
        self.term("t30", name="lead-2", desk=str(self.d), role="lead")
        self.get("t40", created_ms=NOW)
        self.get("t30", created_ms=NOW - HOUR)
        self.assertEqual(desk.desk_lead(self.d), "t30")

        out = call("check", str(self.d))[1]
        self.assertIn("lead lead-1 (hub-node/t40) is not yet proven (lead_proof=pending): it is taking over from "
                      "hub-node/t30, which keeps answers and nudges until it is proven.", out)
        self.assertNotIn("two live leads", out)

    def test_the_watch_proves_a_pending_lead_once_its_screen_is_clear(self):

        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", lead_proof="pending", space="Tooling",
                  agent__resumed_from="t1b")
        self.get("t54", status={"state": "idle"}, created_ms=NOW)
        desk.status_add(self.d, "Live sessions", "Tooling / tooling-lead (hub-node/t54): lead (proof pending), claude, "
                        "since x", item_id="tooling-lead-t54")
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t54.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n\n" + "▔" * 40 +
                                                     "\n  Do you trust the files in this folder?\n")
        lines = desk.prove_pending_leads()
        self.assertIn(f"lead proof: {self.d} t54 stays pending: blocked: trust dialog on its screen", lines)
        self.assertEqual(self.labels_of("t54")["lead_proof"], "pending")
        (self.world / "read" / "t54.txt").write_text(f"● Done.\n\n{RULE}\n❯ run the tests\n{RULE}\n")
        lines = desk.prove_pending_leads()
        self.assertIn(f"lead proof: {self.d} t54 came back: no dialog, a suggested prompt in its input box "
                      "('run the tests')", lines)
        self.assertIn(f"lead proof: {self.d} labelled t54 lead_proof=ok", lines)
        self.assertTrue(any("telegram-link" in l for l in lines), lines)
        self.assertEqual(self.labels_of("t54")["lead_proof"], "ok")
        self.assertIn("(hub-node/t54): lead, claude,", (self.d / "STATUS.md").read_text())
        self.assertEqual(desk.prove_pending_leads(), [])

    def test_the_watch_proves_a_spawned_lead_only_once_its_brief_shows(self):

        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", lead_proof="pending")
        self.get("t54", status={"state": "idle"}, created_ms=NOW, turn=1)
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t54.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        self.assertEqual(desk.prove_pending_leads(),
                         [f"lead proof: {self.d} t54 stays pending: neither the last 500 lines of its screen nor "
                          "its hook's prompt record show the brief"])
        self.assertEqual(self.labels_of("t54")["lead_proof"], "pending")
        (self.world / "read" / "t54.txt").write_text(f"❯ [desk-brief:lead] you lead\n● On it.\n{RULE}\n❯\xa0\n{RULE}\n")
        lines = desk.prove_pending_leads()
        self.assertIn(f"lead proof: {self.d} t54 took its brief: no dialog, input box empty", lines)
        self.assertEqual(self.labels_of("t54")["lead_proof"], "ok")

    def test_the_watch_proves_only_a_single_pending_lead(self):
        for tid in ("t54", "t55"):
            self.term(tid, desk=str(self.d), role="lead", lead_proof="pending", agent__resumed_from="t1b")
            self.get(tid, status={"state": "idle"})
            (self.world / "read").mkdir(exist_ok=True)
            (self.world / "read" / f"{tid}.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        self.assertEqual(desk.prove_pending_leads(), [
            f"lead proof: {self.d} t54 stays pending: t55 also pending, and the watch proves only a desk's single "
            "pending lead",
            f"lead proof: {self.d} t55 stays pending: t54 also pending, and the watch proves only a desk's single "
            "pending lead"])
        self.assertIn("lead t54 (hub-node/t54) is not yet proven (lead_proof=pending), as is hub-node/t55: the watch "
                      "proves only a desk's single pending lead", call("check", str(self.d))[1])

    def remote(self, addr, screen, **labels):

        ls_file = self.world / "ls.json"
        data = json.loads(ls_file.read_text())
        data["terminals"].append({"address": addr, "name": addr.rpartition("/")[2], "state": "live"})
        ls_file.write_text(json.dumps(data))
        lab_file = self.world / "labels.json"
        all_labels = json.loads(lab_file.read_text()) if lab_file.exists() else {}
        all_labels[addr] = {k.replace("__", "."): v for k, v in labels.items()}
        lab_file.write_text(json.dumps(all_labels))
        safe = addr.replace("/", "_")
        (self.world / "get" / f"{safe}.json").write_text(json.dumps({"state": "live", "status": {"state": "idle"},
                                                                     "created_ms": NOW}))
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / f"{safe}.txt").write_text(screen)

    def test_the_watch_proves_a_pending_lead_on_another_machine(self):

        far = self.tmp / "desks" / "reservations"
        call("init", str(far), "--space", "Demo", "--title", "reservations")
        desk.status_add(far, "Live sessions", "Demo / res-lead (model-node/t17j): lead (proof pending), claude, since x",
                        item_id="res-lead-t17j")
        clear = f"{RULE}\n❯\xa0\n{RULE}\n"
        self.remote("model-node/t17j", clear, desk=str(far), role="lead", lead_proof="pending", agent__resumed_from="t179")
        self.remote("lab-node/t3t", clear, desk=str(far), role="lead", lead_proof="ok")
        other = "/opt/demo/desks/demo/other"
        self.remote("model-node/t18a", f"{RULE}\n❯\xa0\n{RULE}\n\n" + "▔" * 40 + "\n  Do you trust the files in this folder?\n",
                    desk=other, role="lead", lead_proof="pending", agent__resumed_from="t17")
        (self.world / "unreachable").write_text("model-node\n")
        (self.world / "calls.log").write_text("")
        lines = desk.prove_pending_leads()
        self.assertEqual(lines[:3], [
            f"lead proof: model-node:{far} model-node/t17j came back: no dialog, input box empty",
            f"lead proof: model-node:{far} labelled model-node/t17j lead_proof=ok",
            f"lead proof: model-node:{other} model-node/t18a stays pending: blocked: trust dialog on its screen"])
        self.assertEqual(lines[3:], [f"lead proof: model-node:{far} `desk lead-proven` for model-node/t17j failed, "
                                     "retried next pass: model-node: machine unreachable"])
        self.assertEqual(self.labels_of("model-node/t17j")["lead_proof"], "ok")
        self.assertEqual(self.labels_of("model-node/t18a")["lead_proof"], "pending")
        calls = (self.world / "calls.log").read_text().split()
        self.assertEqual({c for c in calls if c in ("ls", "get", "read", "label", "send", "keys", "kill", "exec")},
                         {"ls", "get", "read", "label", "exec"})
        self.assertIn("label model-node/t17j role=lead lead_proof=ok", (self.world / "calls.log").read_text())
        self.assertIn("lead (proof pending)", (far / "STATUS.md").read_text())

        (self.world / "unreachable").unlink()
        lines = desk.prove_pending_leads()
        self.assertIn(f"lead proof: model-node:{far} its Live sessions line `res-lead-t17j` now says lead", lines)
        self.assertTrue(any(l.startswith(f"lead proof: model-node:{far} telegram-link") for l in lines), lines)
        self.assertIn("(model-node/t17j): lead, claude,", (far / "STATUS.md").read_text())

        self.assertEqual(desk.prove_pending_leads(),
                         [f"lead proof: model-node:{other} model-node/t18a stays pending: blocked: trust dialog on its screen"])
        before = (far / "STATUS.md").read_text()
        out = desk.run(["hc", "exec", "--on", "model-node", "--", "python3", desk.REMOTE_DESK, "lead-proven",
                        "--desk", str(far), "--terminal", "t17j"]).stdout
        self.assertNotIn("now says lead", out)
        self.assertEqual((far / "STATUS.md").read_text(), before)

        self.assertIn("t99 is gone: nothing done", desk.run(
            ["hc", "exec", "--on", "model-node", "--", "python3", desk.REMOTE_DESK, "lead-proven",
             "--desk", str(far), "--terminal", "t99"]).stdout)
        self.remote("model-node/t20", clear, desk=str(far), role="lead", lead_proof="pending")
        self.assertIn("t20 is not a proven lead of", desk.run(
            ["hc", "exec", "--on", "model-node", "--", "python3", desk.REMOTE_DESK, "lead-proven",
             "--desk", str(far), "--terminal", "t20"]).stdout)

        self.remote("model-node/t19", clear, desk=other, role="lead")
        self.assertIn(f"lead proof: model-node:{other} model-node/t18a stays pending: model-node/t19 is the desk's proven lead",
                      desk.prove_pending_leads())

    def test_a_remote_leads_prompt_records_are_read_on_its_machine(self):

        far = self.tmp / "desks" / "reservations"
        call("init", str(far), "--space", "Demo", "--title", "reservations")
        there = self.tmp / "xdg-state" / "desk"
        self.assertNotEqual(there, desk.STATE_DIR)
        clear = f"{RULE}\n❯\xa0\n{RULE}\n"
        self.remote("model-node/t17j", clear, desk=str(far), role="lead", lead_proof="pending", agent__session="s-17j")

        (desk.STATE_DIR / "activity").mkdir(parents=True, exist_ok=True)
        (desk.STATE_DIR / "activity" / "s-17j.json").write_text(json.dumps({"last_prompt_at": desk.iso(NOW + MIN)}))
        lines = desk.prove_pending_leads()
        self.assertEqual(lines, [f"lead proof: model-node:{far} model-node/t17j stays pending: neither the last 500 lines "
                                 "of its screen nor its hook's prompt record show the brief"])
        self.assertIn("exec --on model-node", (self.world / "calls.log").read_text())
        (there / "activity").mkdir(parents=True, exist_ok=True)
        (there / "activity" / "s-17j.json").write_text(json.dumps({"last_prompt_at": desk.iso(NOW + MIN)}))
        out = desk.run(["hc", "exec", "--on", "model-node", "--", "python3", desk.REMOTE_DESK, "lead-records",
                        "--terminal", "t17j", "--session", "s-17j", "--since", str(NOW)]).stdout
        self.assertEqual(json.loads(out), {"brief_seen": True, "prompt_ms": NOW + MIN, "owner_at": None,
                                           "owner_at_ms": 0})
        lines = desk.prove_pending_leads()
        self.assertIn(f"lead proof: model-node:{far} model-node/t17j took its brief: no dialog, input box empty", lines)
        self.assertEqual(self.labels_of("model-node/t17j")["lead_proof"], "ok")

        self.remote("model-node/t18a", f"{RULE}\n❯ run the tests\n{RULE}\n", desk=str(far), role="lead",
                    lead_proof="pending", agent__resumed_from="t17", agent__session="s-18a")
        self.term_gone("model-node/t17j")
        (there / "prompts").mkdir(parents=True, exist_ok=True)
        (there / "prompts" / "t18a.json").write_text(json.dumps({"owner": {"at": "then", "at_ms": NOW + MIN}}))
        self.assertEqual(desk.prove_pending_leads(), [
            f"lead proof: model-node:{far} model-node/t18a stays pending: its input box holds text ('run the tests') that "
            "may be someone's: the owner typed a prompt there at then"])
        (self.world / "unreachable").write_text("model-node\n")
        self.assertEqual(desk.prove_pending_leads(), [
            f"lead proof: model-node:{far} model-node/t18a stays pending: its prompt records cannot be read on its "
            "machine (hc exec failed)"])

    def term_gone(self, addr):
        ls_file = self.world / "ls.json"
        data = json.loads(ls_file.read_text())
        data["terminals"] = [t for t in data["terminals"] if t["address"] != addr]
        ls_file.write_text(json.dumps(data))

    def test_the_watch_proves_no_second_lead_beside_a_proven_one(self):
        self.term("t30", name="lead", desk=str(self.d), role="lead", lead_proof="ok")
        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", lead_proof="pending")
        self.get("t54", status={"state": "idle"})
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t54.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        self.assertEqual(desk.prove_pending_leads(),
                         [f"lead proof: {self.d} t54 stays pending: t30 is the desk's proven lead"])
        self.assertEqual(self.labels_of("t54")["lead_proof"], "pending")

    def resume_helper(self, screen):

        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "resume_screen").write_text(screen)
        helper = self.tmp / "bin" / "herdr-resume"
        helper.write_text(f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n"
                          "w = Path(os.environ['FAKE_HC'])\n"
                          "d = json.loads((w / 'ls.json').read_text())\n"
                          "d['terminals'].append({'address': 't54', 'name': 'tooling-lead', 'state': 'live'})\n"
                          "(w / 'ls.json').write_text(json.dumps(d))\n"
                          "(w / 'get' / 't54.json').write_text(json.dumps({'name': 'tooling-lead', 'state': 'live',\n"
                          "                                               'status': {'state': 'idle'}}))\n"
                          "(w / 'read' / 't54.txt').write_text((w / 'resume_screen').read_text())\n"
                          "open(w / 'resumes.log', 'a').write(sys.argv[1] + '\\n')\n"
                          "print(json.dumps({'terminal': 't54', 'shown': True}))\n")
        helper.chmod(0o755)

    def test_spawn_resume_brings_back_the_lead_with_its_labels(self):
        self.resume_helper(f"● Done.\n\n{RULE}\n❯ run the tests\n{RULE}\n  ⏵⏵ auto mode on\n")
        code, out, err = call("spawn", "--desk", str(self.d), "--role", "lead", "--resume", "t1b", "go on")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((self.world / "resumes.log").read_text(), "t1b\n")

        self.assertIn("labels desk=" + str(self.d) + " space=Tooling role=lead lead_proof=pending on t54", out)
        self.assertIn("verified: t54 came back: no dialog, a suggested prompt in its input box ('run the tests')", out)
        self.assertIn("task sent", out)

        self.assertEqual([(x["target"], x["text"]) for x in self.sends()], [("t54", "[desk resume] go on")])
        labels = self.labels_of("t54")
        self.assertEqual((labels["desk"], labels["space"], labels["role"], labels["lead_proof"]),
                         (str(self.d), "Tooling", "lead", "ok"))
        self.assertEqual(self.stored()["asked_by"]["terminal"], "t54")
        self.assertIn("open asks queue-order-fyi now name t54", out)
        self.assertIn("(hub-node/t54): lead, resumed from hub-node/t1b", (self.d / "STATUS.md").read_text())

        self.assertIn("still running", call("spawn", "--desk", str(self.d), "--role", "lead", "--resume", "t54")[2])
        self.term("t1c", state="finished", desk=str(self.d), role="lead")
        self.assertIn("already has a live lead", call("spawn", "--desk", str(self.d), "--role", "lead",
                                                       "--resume", "t1c")[2])
        self.assertIn("--resume brings back a lead", call("spawn", "--desk", str(self.d), "--role", "worker",
                                                          "--resume", "t1c")[2])

    def test_spawn_resume_into_a_dialog_stays_pending_and_gets_no_task(self):

        self.resume_helper(f"{RULE}\n❯\xa0\n{RULE}\n\n" + "▔" * 40 + "\n  Do you trust the files in this folder?\n")
        proof_s, desk.LEAD_PROOF_S = desk.LEAD_PROOF_S, 1
        try:
            code, out, err = call("spawn", "--desk", str(self.d), "--role", "lead", "--resume", "t1b", "go on")
        finally:
            desk.LEAD_PROOF_S = proof_s
        self.assertEqual(code, 1)
        self.assertIn("started but blocked: trust dialog on its screen (left running as role=lead with "
                      "lead_proof=pending: look with `hc exec --on hub-node -- hc read t54`", out)
        self.assertIn("task not sent: send it once t54 is proven", out)
        self.assertEqual(self.sends(), [])
        self.assertEqual((self.labels_of("t54")["role"], self.labels_of("t54")["lead_proof"]), ("lead", "pending"))
        self.assertIn("(hub-node/t54): lead (proof pending), resumed from hub-node/t1b", (self.d / "STATUS.md").read_text())

        self.term("t1c", state="finished", desk=str(self.d), role="lead")
        self.assertIn("already has a live lead", call("spawn", "--desk", str(self.d), "--role", "lead",
                                                       "--resume", "t1c")[2])
        self.assertIn("already has a live lead", call("spawn", "--desk", str(self.d), "--role", "lead",
                                                       "--name", "lead-2", "x")[2])

    def blocked_resume(self):
        self.resume_helper(f"{RULE}\n❯\xa0\n{RULE}\n\n" + "▔" * 40 + "\n  Do you trust the files in this folder?\n")
        proof_s, desk.LEAD_PROOF_S = desk.LEAD_PROOF_S, 1
        try:
            return call("spawn", "--desk", str(self.d), "--role", "lead", "--resume", "t1b", "go on")[0]
        finally:
            desk.LEAD_PROOF_S = proof_s

    def proof(self, tid):
        labels = self.labels_of(tid)
        return labels.get("role"), labels.get("lead_proof")

    def test_the_resume_hook_after_the_pending_label_keeps_it(self):
        self.assertEqual(self.blocked_resume(), 1)
        self.assertEqual(self.proof("t54"), ("lead", "pending"))
        desk.carry_resumed(self.d, "t54", dict(self.labels_of("t54"), **{"agent.resumed_from": "t1b"}))
        self.assertEqual(self.proof("t54"), ("lead", "pending"))

    def test_the_resume_hook_before_the_pending_label_gives_no_proven_lead(self):
        self.term("t54", name="tooling-lead", agent__resumed_from="t1b")
        desk.carry_resumed(self.d, "t54")
        self.assertEqual(self.proof("t54"), ("lead", "pending"))

        stale = dict(self.labels_of("t54"))
        stale.pop("role")
        stale.pop("lead_proof")
        desk.carry_resumed(self.d, "t54", stale)
        self.assertEqual(self.proof("t54"), ("lead", "pending"))

    def test_the_resume_hook_keeps_a_proven_lead(self):
        self.term("t54", name="tooling-lead", agent__resumed_from="t1b", desk=str(self.d), role="lead",
                  lead_proof="ok")
        desk.carry_resumed(self.d, "t54", {"agent.resumed_from": "t1b"})
        self.assertEqual(self.proof("t54"), ("lead", "ok"))

    def test_the_resume_hook_gives_no_lead_role_beside_a_pending_lead(self):
        self.term("t40", name="lead-1", desk=str(self.d), role="lead", lead_proof="pending")
        self.term("t54", name="tooling-lead", agent__resumed_from="t1b")
        note = desk.carry_resumed(self.d, "t54")
        self.assertIn("the desk already has a live lead: t40", note)
        self.assertNotIn("role", self.labels_of("t54"))

    def retired_and_proven(self):

        self.term("t9", state="finished", name="old-lead", desk=str(self.d), role="lead", space="Tooling",
                  lead_proof="retired")
        self.term("t41", state="finished", name="lead", desk=str(self.d), role="lead", space="Tooling",
                  lead_proof="ok")
        self.term("t60", name="old-lead", agent__resumed_from="t9")
        self.term("t61", name="lead", agent__resumed_from="t41")

    def assert_one_lead_after_restart(self):
        self.assertEqual(self.labels_of("t60"), {"agent.resumed_from": "t9", "desk": str(self.d), "space": "Tooling",
                                                 "lead_proof": "retired"})
        self.assertEqual(self.proof("t61"), ("lead", "pending"))
        self.assertEqual(desk.live_leads(self.d), ["t61"])
        self.assertEqual(desk.desk_lead(self.d), "t61")
        out = call("check", str(self.d))[1]
        self.assertIn("lead old-lead (hub-node/t60) was taken over (lead_proof=retired): it is never proven again", out)
        self.assertNotIn("no live lead", out)

    def test_a_retired_lead_resumed_first_leaves_the_proven_one_the_lead(self):
        self.retired_and_proven()
        note = desk.carry_resumed(self.d, "t60")
        self.assertIn("t9 was taken over (lead_proof=retired), so only desk and space and lead_proof are carried", note)
        self.assertNotIn("the desk already has a live lead", desk.carry_resumed(self.d, "t61"))
        self.assert_one_lead_after_restart()

    def test_a_retired_lead_resumed_last_leaves_the_proven_one_the_lead(self):
        self.retired_and_proven()
        desk.carry_resumed(self.d, "t61")
        desk.carry_resumed(self.d, "t60")
        self.assert_one_lead_after_restart()

    def test_a_retired_lead_labelled_lead_is_no_live_lead_on_resume(self):

        self.term("t60", name="old-lead", desk=str(self.d), role="lead", lead_proof="retired")
        self.term("t41", state="finished", name="lead", desk=str(self.d), role="lead", lead_proof="ok")
        self.term("t61", name="lead", agent__resumed_from="t41")
        desk.carry_resumed(self.d, "t61")
        self.assertEqual(self.proof("t61"), ("lead", "pending"))
        self.assertEqual(desk.desk_lead(self.d), "t61")

    def test_a_retired_leads_asks_go_to_the_lead_that_took_over(self):
        self.term("t1b", name="old-lead", desk=str(self.d), role="lead", lead_proof="ok")
        self.term("t41", name="lead", desk=str(self.d), role="lead", lead_proof="ok")
        lines = desk.retire_lead(self.d, "t1b", "t41")
        self.assertIn("asks queue-order-fyi of t1b now name t41", lines)
        self.assertEqual(self.proof("t1b"), ("lead", "retired"))
        by = self.stored()["asked_by"]
        self.assertEqual((by["terminal"], by["was"]), ("t41", ["t1b"]))
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual(res["result"], "delivered")
        self.assertEqual([s["target"] for s in self.sends()], ["t41"])

    def test_a_live_retired_lead_leaves_a_desk_whose_lead_died_free_to_get_one(self):

        self.term("t9", name="old", desk=str(self.d), role="lead", lead_proof="retired", space="Tooling")
        self.term("t41", state="finished", name="new", desk=str(self.d), role="lead", lead_proof="ok", space="Tooling")
        self.assertEqual((desk.live_leads(self.d), desk.desk_lead(self.d)), ([], None))
        out = call("check", str(self.d))[1]
        self.assertIn("lead old (hub-node/t9) was taken over (lead_proof=retired)", out)
        self.assertIn(f"no live lead: the last one, new (hub-node/t41), is gone; bring it back with "
                      f"`desk spawn --desk {self.d} --role lead --resume t41`", out)
        self.resume_helper(f"{RULE}\n❯\xa0\n{RULE}\n")
        code, out, err = call("spawn", "--desk", str(self.d), "--role", "lead", "--resume", "t41")
        self.assertNotIn("already has a live lead", err)
        self.assertIn("resumed t41 as t54", out)
        self.assertEqual(desk.desk_lead(self.d), "t54")

    def test_a_retired_lead_is_never_resumed_as_lead_nor_suggested(self):
        self.term("t41", state="finished", name="new", desk=str(self.d), role="lead", lead_proof="ok", space="Tooling")
        self.term("t9", state="finished", name="old", desk=str(self.d), role="lead", lead_proof="retired", space="Tooling")
        out = call("check", str(self.d))[1]
        self.assertIn("--resume t41`", out)
        self.assertNotIn("--resume t9", out)
        self.resume_helper(f"{RULE}\n❯\xa0\n{RULE}\n")
        for takeover in (False, True):
            with self.assertRaisesRegex(desk.DeskError, "t9: it was taken over \\(lead_proof=retired\\) and never leads"):
                desk.resume_lead(self.d, "t9", takeover=takeover)
        self.assertFalse((self.world / "resumes.log").exists())

        self.term("t1b", state="finished", name="tooling-lead", desk=str(self.d), role="lead", lead_proof="retired")
        self.term("t41", state="finished", name="new", desk=str(self.d), role="lead", lead_proof="retired")
        self.assertIn(f"no live lead: the last ones were taken over (lead_proof=retired) and never lead again; "
                      f"start one with `desk spawn --desk {self.d} --role lead`", call("check", str(self.d))[1])

    def corrupt_pending_lead(self, resumed):
        self.term("t54", name="tl", desk=str(self.d), role="lead", lead_proof="pending", space="Tooling",
                  agent__session="s54", **({"agent__resumed_from": "t1b"} if resumed else {}))
        self.get("t54", status={"state": "idle"}, created_ms=NOW, turn=2)
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t54.txt").write_text(f"{RULE}\n❯ run the tests\n{RULE}\n" if resumed else
                                                     f"{RULE}\n❯\xa0\n{RULE}\n")

    def test_check_and_the_watch_treat_a_corrupt_record_as_none(self):
        act = desk.activity_path("s54")
        act.parent.mkdir(parents=True, exist_ok=True)
        rec = desk.prompt_record_path("t54")
        rec.parent.mkdir(parents=True, exist_ok=True)
        for bad in ("[1, 2]", '"str"', "7"):
            act.write_text(bad)
            rec.write_text(bad)
            for resumed in (False, True):
                self.corrupt_pending_lead(resumed)
                code, out, err = call("check", str(self.d))
                self.assertIn("lead tl (hub-node/t54) is not yet proven", out, (bad, resumed, err))
                self.assertEqual(desk.lead_records_here("t54", "s54", NOW),
                                 {"brief_seen": False, "prompt_ms": None, "owner_at": None, "owner_at_ms": 0})
        rec.write_text(json.dumps({"owner": "x"}))
        self.assertEqual(desk.owner_prompt(desk.read_prompt_record("t54")), (None, 0))
        rec.write_text(json.dumps({"owner": {"at": "then", "at_ms": "x"}}))
        self.assertEqual(desk.owner_prompt(desk.read_prompt_record("t54")), ("then", 0))

    def test_lead_records_are_bounded_and_brief_seen_strict(self):
        for got, seen in (({"brief_seen": "false"}, False), ({"brief_seen": 1}, False), ({"brief_seen": True}, True)):
            self.assertIs(desk.bounded_records(got)["brief_seen"], seen)
        got = desk.bounded_records({"brief_seen": True, "prompt_ms": "1", "owner_at": "A" * 5000,
                                    "owner_at_ms": [1], "extra": "x" * 9000})
        self.assertEqual(got, {"brief_seen": True, "prompt_ms": None, "owner_at": "A" * 37 + "...", "owner_at_ms": 0})
        rec = desk.prompt_record_path("t1")
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text(json.dumps({"owner": {"at": "B" * 5000, "at_ms": NOW}}))
        self.assertEqual(len(desk.lead_records_here("t1", None, NOW)["owner_at"]), desk.RECORD_AT_MAX)

        self.term("t54", name="tl", desk=str(self.d), role="lead", lead_proof="pending", agent__session="s54")
        self.get("t54", status={"state": "idle"}, created_ms=NOW, turn=2)
        (self.world / "read").mkdir(exist_ok=True)
        (self.world / "read" / "t54.txt").write_text(f"{RULE}\n❯\xa0\n{RULE}\n")
        real = desk.lead_records
        desk.lead_records = lambda *a: {"brief_seen": "false"}
        try:
            self.assertFalse(desk.lead_proof("t54", NOW)[0])
        finally:
            desk.lead_records = real

    def test_check_does_not_wait_on_a_resumed_pending_leads_box(self):
        self.corrupt_pending_lead(resumed=True)
        recheck, desk.BOX_RECHECK_S = desk.BOX_RECHECK_S, 30
        try:
            t0 = time.monotonic()
            out = call("check", str(self.d))[1]
            took = time.monotonic() - t0
        finally:
            desk.BOX_RECHECK_S = recheck
        self.assertLess(took, 5)
        self.assertIn("lead tl (hub-node/t54) is not yet proven (lead_proof=pending)", out)
        self.assertIn("cannot prove it yet: its input box holds text ('run the tests'): the watch reads it twice", out)

    def payload(self):
        return desk.delivery_payload(answer_rec("a" * 24, f"hub-node:{self.d}:queue-order-fyi", NOW,
                                                answer="OK: go", choice="OK", asked_at=self.ask["asked_at"]))

    def test_an_answer_to_the_gone_t1b_goes_to_t54_which_resumed_it(self):
        self.term("t54", name="tooling-lead", agent__resumed_from="t1b", desk=str(self.d), role="lead")
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual((res["result"], res["notified"]), ("delivered", True))
        self.assertEqual([s["target"] for s in self.sends()], ["t54"])
        by = self.stored()["asked_by"]
        self.assertEqual((by["terminal"], by["was"]), ("t54", ["t1b"]))

    def test_an_answer_follows_t1b_to_t54_to_t60_through_the_finished_t54(self):

        self.term("t54", state="finished", desk=str(self.d), role="lead", agent__resumed_from="t1b")
        self.term("t60", agent__resumed_from="t54")
        self.assertEqual(desk.successor("t1b"), "t60")
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual(res["result"], "delivered")
        self.assertEqual([s["target"] for s in self.sends()], ["t60"])
        self.assertEqual(self.stored()["asked_by"]["was"], ["t1b"])

    def test_an_answer_to_a_gone_asker_goes_to_the_desks_live_lead(self):
        self.term("t30", name="lead-2", desk=str(self.d), role="lead")
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual(res["result"], "delivered")
        self.assertEqual([s["target"] for s in self.sends()], ["t30"])
        self.assertEqual(self.stored()["asked_by"]["terminal"], "t30")

    def test_with_no_heir_the_answer_stays_in_status(self):
        res = desk.apply_answer(self.d, self.payload(), NOW + MIN)
        self.assertEqual((res["result"], res["notified"]), ("asker_gone", False))
        self.assertEqual(self.sends(), [])

    def test_check_flags_a_desk_whose_lead_is_gone(self):
        code, out, _ = call("check", str(self.d))
        self.assertIn(f"warning: no live lead: the last one, tooling-lead (hub-node/t1b), is gone; bring it back "
                      f"with `desk spawn --desk {self.d} --role lead --resume t1b`", out)
        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead")
        self.assertNotIn("no live lead", call("check", str(self.d))[1])

    def test_check_flags_a_lead_whose_session_never_loaded_an_enabled_plugin(self):
        home = self.tmp / "claude-home"
        plugin = home / "plugins" / "cache" / "open-pstack" / "pstack" / "1.22.0"
        (plugin / "skills" / "tdd").mkdir(parents=True)
        (plugin / "skills" / "tdd" / "SKILL.md").write_text("---\nname: tdd\n---\n")
        hooks_only = home / "plugins" / "cache" / "x" / "hooky" / "1"
        (hooks_only / "hooks").mkdir(parents=True)
        (hooks_only / "hooks" / "hooks.json").write_text("{}")
        (home / "settings.json").write_text(json.dumps({"enabledPlugins": {
            "pstack@open-pstack": True, "hooky@x": True, "off@x": False}}))

        (home / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
            "pstack@open-pstack": [{"scope": "user", "installPath": str(plugin), "installedAt": desk.iso(NOW)}],
            "hooky@x": [{"scope": "user", "installPath": str(hooks_only), "installedAt": desk.iso(NOW)}],
            "off@x": [{"installPath": str(plugin), "installedAt": desk.iso(NOW)}]}}))
        transcript = home / "projects" / "-opt-demo-desks-tooling" / "s-54.jsonl"
        transcript.parent.mkdir(parents=True)

        def listed(*names):
            transcript.write_text("\n".join(json.dumps(r) for r in [
                {"type": "user", "message": {"content": "pstack:tdd is mentioned in chat, not loaded"}},
                {"type": "attachment", "attachment": {"type": "skill_listing",
                                                      "content": "".join(f"- {n}: x\n" for n in names)}}]) + "\n")

        self.term("t54", name="tooling-lead", desk=str(self.d), role="lead", agent__kind="claude",
                  agent__config_dir=str(home), agent__session="s-54")
        self.get("t54", created_ms=NOW - HOUR)
        listed("desk-ask", "update-config: run pstack:tdd first")
        out = call("check", str(self.d))[1]
        self.assertIn("warning: lead tooling-lead (hub-node/t54) has not loaded pstack@open-pstack, enabled for it: "
                      "it runs without it. Close it and bring it back with", out)
        self.assertNotIn("off@x", out)
        self.assertNotIn("hooky", out)

        listed("desk-ask", "pstack:tdd")
        self.assertNotIn("has not loaded", call("check", str(self.d))[1])

        transcript.write_text(json.dumps({"type": "attachment", "attachment": {
            "type": "skill_listing", "content": "", "names": ["desk-ask", "pstack:tdd"]}}) + "\n")
        self.assertNotIn("has not loaded", call("check", str(self.d))[1])

        transcript.unlink()
        self.assertNotIn("has not loaded", call("check", str(self.d))[1])

if __name__ == "__main__":
    unittest.main()
