# Review source
'test lists'
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from test_desk import TmpCase, call, desk


class ListsJson(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        (self.world / "unreachable").write_text("lab-node\n")
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.s4 = self.tmp / "remote" / "planner"
        call("init", str(self.s4), "--space", "Product", "--title", "planner")
        self.bare = self.tmp / "remote" / "bare"
        call("init", str(self.bare), "--space", "Product", "--title", "bare")
        (self.bare / "STATUS.md").unlink()

        os.environ["DESK_MACHINE"] = "model-node"
        self.cd(self.s4)
        self.ok(call("status", "now", "--id", "rel", "Release ask-jev-durability"))
        self.ok(call("status", "sublist", "--section", "Now", "Ready to publish"))
        self.ok(call("status", "add", "--section", "Now/Ready to publish", "--id", "pr7", "wd#7 portal images"))
        self.ok(call("status", "add", "--section", "Next", "--id", "ossl", "Remove OpenSSL exceptions"))
        self.ok(call("status", "add", "--section", "Waiting on owner", "--id", "keys", "Rotate the deploy key"))
        self.ok(call("ask", "--kind", "decision", "--key", "later", "--priority", "3", "--option", "A: You accept", "--option", "B: You decline",
                     stdin="Ship the export?\nIt is ready."))
        self.ok(call("ask", "--kind", "decision", "--key", "now-please", "--priority", "1", "--reason", "security: key in a log",
                     "--option", "A: Tooling will stop it", "--option", "B: Tooling will let it run", stdin="Stop the job now?\nIt leaks."))
        self.ok(call("wrong", "ran the tests without gate"))
        self.ok(call("wrong", "pushed to main"))
        self.ok(call("wrong", "lost a report"))
        self.ok(call("wrong", "--triage", "2", "one-off"))
        self.cd(self.bare)
        self.ok(call("wrong", "STATUS.md went missing"))
        os.environ["DESK_MACHINE"] = "hub-node"

        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [
            {"machine": "hub-node", "path": str(self.hq)},
            {"machine": "model-node", "path": str(self.s4)},
            {"machine": "model-node", "path": str(self.bare)},
            {"machine": "lab-node", "path": "/opt/demo/desks/sample/gw"},
        ]}))

    def ok(self, result):
        self.assertEqual(result[0], 0, result)

    def lists(self):
        self.ok(call("master", "--registry", str(self.registry), "--out", str(self.hq)))
        return json.loads((self.hq / "data" / "lists.json").read_text())

    def test_every_registry_desk_in_order_with_version(self):
        data = self.lists()
        self.assertEqual(data["version"], 1)
        self.assertEqual([(d["machine"], d["path"]) for d in data["desks"]],
                         [("hub-node", str(self.hq)), ("model-node", str(self.s4)), ("model-node", str(self.bare)),
                          ("lab-node", "/opt/demo/desks/sample/gw")])

    def test_remote_desk_lists_its_lines_asks_and_untriaged_entries(self):
        s4 = self.lists()["desks"][1]
        self.assertEqual((s4["label"], s4["reachable"], s4["error"]), ("Product / planner", True, None))
        self.assertEqual(s4["now"], {"total": 2, "truncated": False, "items": [
            {"id": "rel", "text": "Release ask-jev-durability", "sublist": None},
            {"id": "pr7", "text": "wd#7 portal images", "sublist": "Ready to publish"}]})
        self.assertEqual(s4["next"]["items"], [{"id": "ossl", "text": "Remove OpenSSL exceptions", "sublist": None}])

        self.assertEqual(s4["waiting_on_owner"]["items"],
                         [{"id": "keys", "text": "Rotate the deploy key", "sublist": None, "owner_asks": []}])
        self.assertEqual([(a["key"], a["priority"], a["title"], a["options"]) for a in s4["asks"]["items"]],
                         [("now-please", 1, "Stop the job now?", ["A: Tooling will stop it", "B: Tooling will let it run"]),
                          ("later", 3, "Ship the export?", ["A: You accept", "B: You decline"])])
        self.assertEqual(s4["asks"]["items"][0]["id"], f"model-node:{self.s4}:now-please")
        wrong = s4["went_wrong"]
        self.assertEqual((wrong["total"], [(w["n"], w["text"]) for w in wrong["items"]]),
                         (2, [(3, "Product / no terminal (model-node/-): lost a report"),
                              (1, "Product / no terminal (model-node/-): ran the tests without gate")]))
        self.assertRegex(wrong["items"][0]["date"], r"^\d{4}-\d\d-\d\d$")
        self.assertIn("exec --on model-node", (self.world / "calls.log").read_text())

    def test_desk_without_status_keeps_asks_and_went_wrong(self):
        bare = self.lists()["desks"][2]
        self.assertEqual((bare["reachable"], bare["error"], bare["label"]), (True, "no STATUS.md", "Product / bare"))
        self.assertEqual((bare["now"], bare["next"], bare["waiting_on_owner"]), (None, None, None))
        self.assertEqual(bare["asks"], {"total": 0, "truncated": False, "items": []})
        self.assertEqual([w["n"] for w in bare["went_wrong"]["items"]], [1])

    def test_unreachable_desk_has_no_lists(self):
        down = self.lists()["desks"][3]
        self.assertFalse(down["reachable"])
        self.assertIn("lab-node: machine unreachable", down["error"])
        self.assertEqual([down[k] for k in ("label", "now", "next", "waiting_on_owner", "asks", "went_wrong")],
                         [None] * 6)

    def test_long_lists_and_lines_are_capped_and_marked(self):
        self.cd(self.s4)
        os.environ["DESK_MACHINE"] = "model-node"
        for i in range(desk.LISTS_CAP + 5):
            self.ok(call("status", "add", "--section", "Next", "--id", f"n{i}", f"item {i} " + "x" * 300))
        os.environ["DESK_MACHINE"] = "hub-node"
        nxt = self.lists()["desks"][1]["next"]
        self.assertEqual((nxt["total"], nxt["truncated"], len(nxt["items"])),
                         (desk.LISTS_CAP + 6, True, desk.LISTS_CAP))
        long = nxt["items"][1]["text"]
        self.assertEqual((len(long), long[-1]), (desk.LISTS_TEXT_MAX, "…"))
        self.assertEqual(nxt["items"][1]["full_text"], "item 0 " + "x" * 300)

    def test_owner_wait_warns_until_it_names_an_open_ask(self):
        self.assertTrue(any("^keys" in w for w in desk.check_warnings(self.s4)))
        self.cd(self.s4)
        self.ok(call("status", "edit", "keys", "Rotate the key later"))
        self.assertTrue(any("^keys" in w for w in desk.check_warnings(self.s4)))
        self.assertEqual(self.lists()["desks"][1]["waiting_on_owner"]["items"][0]["owner_asks"], [])
        self.ok(call("status", "edit", "keys", "Rotate the key after ask:later"))
        self.assertFalse(any("^keys" in w for w in desk.check_warnings(self.s4)))
        self.assertEqual(self.lists()["desks"][1]["waiting_on_owner"]["items"][0]["owner_asks"], ["later"])

    def test_missing_question_notifies_lead_once_and_retries_failed_delivery(self):
        snap = {"machine": "model-node", "path": str(self.s4), "status_md": (self.s4 / "STATUS.md").read_text(),
                "ok": True, "asks": []}
        with mock.patch.object(desk, "snap_lead", return_value="model-node/t2"), mock.patch.object(desk, "run") as send:
            send.side_effect = subprocess.TimeoutExpired(["hc", "send"], 150)
            self.assertTrue(desk.notify_owner_waits([snap], self.tmp, set()))
            send.side_effect = None
            send.return_value.returncode = 1
            desk.notify_owner_waits([snap], self.tmp, set())
            send.return_value.returncode = 0
            desk.notify_owner_waits([snap], self.tmp, set())
            desk.notify_owner_waits([snap], self.tmp, set())
            self.assertEqual(send.call_count, 3)
            argv = send.call_args.args[0]
            self.assertEqual(argv[:3], ["hc", "send", "model-node/t2"])
            self.assertIn("^keys", argv[3])
            self.assertEqual(desk.prompt_kind(argv[3]), "agent")
            desk.notify_owner_waits([dict(snap, status_md="")], self.tmp, set())
            desk.notify_owner_waits([snap], self.tmp, set())
            self.assertEqual(send.call_count, 4)

    def test_flow_json_carries_recent_journal_and_message_directions(self):
        now = desk.iso(desk.now_ms())
        log = Path(os.environ["XDG_STATE_HOME"]) / "desk" / "messages.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(r) + "\n" for r in [
            {"at": "2020-01-01T00:00:00Z", "from": ["hub-node/t1"], "to": "model-node/t2", "desk": str(self.s4)},
            {"at": now, "from": ["hub-node/t1"], "to": "model-node/t2", "desk": str(self.s4)},
            {"at": now, "from": ["hub-node/t1"], "to": "model-node/t3", "desk": "/elsewhere"},

            {"at": now, "from": ["password=hunter2"], "to": "model-node/t2", "desk": str(self.s4)},
            {"at": now, "from": ["hub-node/t1", "x" * 80], "to": "OWNER NOTE", "desk": str(self.s4)},
        ]))
        self.ok(call("master", "--registry", str(self.registry), "--out", str(self.hq)))
        flow = json.loads((self.hq / "data" / "flow.json").read_text())["flow"]
        self.assertEqual(flow["messages"], [{"at": now, "from": ["hub-node/t1"], "to": "model-node/t2",
                                             "desk": {"machine": "model-node", "path": str(self.s4)}}])
        s4 = [(r["cmd"], r["id"], r["section"]) for r in flow["journal"] if r["desk"]["path"] == str(self.s4)]
        self.assertIn(("add", "rel", "Now"), s4)
        self.assertIn(("add", "pr7", "Now/Ready to publish"), s4)
        rec = next(r for r in flow["journal"] if r["id"] == "rel")
        self.assertEqual((rec["desk"]["label"], rec["text"]), ("Product / planner", "Release ask-jev-durability"))

    def test_a_message_log_that_is_not_utf8_leaves_the_desk_reachable(self):
        now = desk.iso(desk.now_ms())
        log = Path(os.environ["XDG_STATE_HOME"]) / "desk" / "messages.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        good = {"at": now, "from": ["hub-node/t1"], "to": "model-node/t2", "desk": str(self.s4)}
        log.write_bytes(b"\xff\xfe not utf-8\n" + (json.dumps(good) + "\n").encode())
        self.ok(call("master", "--registry", str(self.registry), "--out", str(self.hq)))
        s4 = next(d for d in self.lists()["desks"] if d.get("label") == "Product / planner")
        self.assertTrue(s4["reachable"])
        flow = json.loads((self.hq / "data" / "flow.json").read_text())["flow"]
        self.assertEqual([m["from"] for m in flow["messages"]], [["hub-node/t1"]])

    def test_flow_json_names_only_machines_in_the_registry(self):
        now = desk.iso(desk.now_ms())
        log = Path(os.environ["XDG_STATE_HOME"]) / "desk" / "messages.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps({"at": now, "from": f, "to": t, "desk": str(self.s4)}) + "\n" for f, t in [
            (["hub-node/t1"], "model-node/t2"),
            (["sk-ant-api03-xyz/t1"], "model-node/t2"),
            (["hub-node/t1"], "nowhere/t2"),
            (["hub-node/t1", "ghp-abc/t3"], "model-node/t2"),
        ]))
        self.ok(call("master", "--registry", str(self.registry), "--out", str(self.hq)))
        flow = json.loads((self.hq / "data" / "flow.json").read_text())["flow"]
        self.assertEqual([(m["from"], m["to"]) for m in flow["messages"]],
                         [(["hub-node/t1"], "model-node/t2"), (["hub-node/t1"], "model-node/t2")])

    def journal(self, *records):
        with open(self.s4 / "STATUS.journal.jsonl", "a") as f:
            f.write("".join(json.dumps(r) + "\n" for r in records))

    def flow(self):
        self.ok(call("master", "--registry", str(self.registry), "--out", str(self.hq)))
        return json.loads((self.hq / "data" / "flow.json").read_text())["flow"]

    def test_flow_json_passes_a_records_link_fields_through_only_when_it_has_them(self):
        now = desk.iso(desk.now_ms())
        self.journal(
            {"v": 1, "at": now, "desk": "product/planner", "by": "model-node/t2", "cmd": "milestone", "id": "rel",
             "name": "reviewed", "result": "ok", "note": "two reviewers\nsecond line", "parent": "pr7",
             "source": ["pr:acme/wd#7@abc123", "note:a1b2c3", "ask:later", "https://example.org/doc?token=hunter2#x"]},
            {"at": now, "by": "model-node/t2", "cmd": "start", "id": "rel", "term": "t9", "role": "worker",
             "machine": "model-node"},
            {"at": now, "by": "model-node/t2", "cmd": "done", "id": "ossl", "section": "Next", "text": "Remove OpenSSL exceptions",
             "note": None})
        journal = self.flow()["journal"]
        mile = next(r for r in journal if r["cmd"] == "milestone")
        self.assertEqual({k: mile[k] for k in ("v", "name", "result", "note", "parent", "source", "by")},
                         {"v": 1, "name": "reviewed", "result": "ok", "note": "two reviewers", "parent": "pr7",
                          "source": ["pr:acme/wd#7@abc123", "note:a1b2c3", "ask:later", "https://example.org/doc"],
                          "by": "model-node/t2"})
        self.assertNotIn("hunter2", json.dumps(journal))
        start = next(r for r in journal if r["cmd"] == "start")
        self.assertEqual(start["worker"], "model-node/t9")
        legacy = next(r for r in journal if r["cmd"] == "done")
        self.assertEqual(set(legacy), {"desk", "at", "by", "cmd", "id", "section", "from", "text"})
        added = next(r for r in journal if r["cmd"] == "add" and r["id"] == "rel")
        self.assertEqual(set(added), {"desk", "at", "by", "cmd", "id", "section", "from", "text"})

    def test_flow_json_drops_link_fields_that_are_not_what_they_claim(self):
        now = desk.iso(desk.now_ms())
        self.journal({"v": "1; rm", "at": now, "by": "sk-ant-api03-xyz", "cmd": "milestone", "id": "rel",
                      "name": "Not A Slug", "result": "ok then " + "x" * 80, "parent": "two words",
                      "source": ["javascript:alert(1)", "http://plain.example", "ghp_abcdef", 7,
                                 "https://user:user4@example.invalid/a", "https://user4@example.invalid/b",
                                 "https://example.org:user4@example.invalid/c", "https:TOKENhunter2", "https:///x",
                                 "pr:acme/wd#7"],
                      "term": "sk-ant-api03-xyz", "ask": "password=hunter2"},
                     {"at": now, "by": "nowhere/t2", "cmd": "start", "id": "rel", "term": "t" + "9" * 30,
                      "source": "pr:acme/wd#7"})
        journal = self.flow()["journal"]
        mile = next(r for r in journal if r["cmd"] == "milestone")
        self.assertEqual(set(mile), {"desk", "at", "by", "cmd", "id", "section", "from", "text", "source"})
        self.assertEqual((mile["source"], mile["by"]), (["[redacted URL]", "pr:acme/wd#7"], None))
        start = next(r for r in journal if r["cmd"] == "start")
        self.assertEqual((start["by"], "worker" in start, "source" in start), (None, False, False))
        for secret in ("sk-ant", "hunter2", "ghp_", "javascript", "TOKEN", "evil"):
            self.assertNotIn(secret, json.dumps(journal))

    def test_flow_json_scrubs_credential_urls_in_all_journal_fields(self):
        urls = [
            "https://user:user5@example.invalid/a", "https://user5@example.invalid/a",
            "https://user%40x:user5@example.invalid/a", "https://user:SAMPLE%user6@example.invalid/a",
            "https://example.org%40SAMPLE/a", "https://example.org%2540SAMPLE/a",
            "https://user:SAMPLE@[::1]/x", "https://[::ffff:SAMPLE@x]/",
            "http://user:user5@example.invalid/", "HTTPS://user:user5@example.invalid/",
            "https:user5@example.invalid", "https:/user5@example.invalid/",
            r"https:\user5@example.invalid", "https:////user5@example.invalid/",
            r"https://example.org\@SAMPLE.evil/", "https://example.org＠SAMPLE/",
            "https://example.org;SAMPLE@evil/", "https://user%user7@example.invalid/",
            "ftp://user5@example.invalid/",
        ]
        now = desk.iso(desk.now_ms())
        for idx, url in enumerate(urls):
            self.journal({"at": now, "cmd": "milestone", "id": f"probe-{idx}", "note": "see " + url,
                          "text": "see " + url, "from": url, "section": url,
                          "source": [f"{kind}:{url}" for kind in ("note", "ask", "meeting", "pr",
                                                                  "decision", "item", "file")] + [url]})
        self.journal({"at": now, "cmd": "milestone", "id": "shape",
                      "note": "see https://user:" + "SAMPLE" * 30 + "@example.org/",
                      "source": ["item:key", "pr:no-number", "file:/absolute", "file:../outside",
                                 "note:a1b2c3", "item:^key", "file:docs/guide.md", "pr:42",
                                 "https://example.org/a@safe?x=y"]})
        records = {r["id"]: r for r in self.flow()["journal"]}
        for idx in range(len(urls)):
            record = records[f"probe-{idx}"]
            with self.subTest(variant=idx):
                self.assertFalse("SAMPLE" in json.dumps(record))
                self.assertEqual(record["source"], ["[redacted URL]"])
        self.assertFalse("SAMPLE" in records["shape"]["note"])
        self.assertEqual(records["shape"]["source"], ["note:a1b2c3", "item:^key", "file:docs/guide.md",
                                                       "pr:42", "https://example.org/a@safe"])

    def test_flow_json_requires_an_allowed_https_authority(self):
        self.journal({"at": desk.iso(desk.now_ms()), "cmd": "done", "id": "link-policy",
                      "text": "See " + "x" * 100 + " http://old.example.invalid/doc",
                      "note": "See https://example_test.invalid/doc",
                      "source": ["https://example_test.invalid/doc", "https://docs.example:443/café?q=two+words"]})
        record = next(r for r in self.flow()["journal"] if r["id"] == "link-policy")
        self.assertFalse("old.example.invalid" in record["text"])
        self.assertEqual(record["note"], "See [redacted URL]")
        self.assertEqual(record["source"], ["[redacted URL]", "https://docs.example:443/caf%C3%A9"])

    def test_flow_json_keeps_a_week(self):
        day = 24 * 3600 * 1000
        log = Path(os.environ["XDG_STATE_HOME"]) / "desk" / "messages.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps({"at": desk.iso(desk.now_ms() - age), "from": ["hub-node/t1"], "to": "model-node/t2",
                                           "desk": str(self.s4), "text": "never carried"}) + "\n"
                               for age in (8 * day, 3 * day, 0)))
        self.journal({"at": desk.iso(desk.now_ms() - 8 * day), "by": "model-node/t2", "cmd": "add", "id": "old",
                      "section": "Next", "text": "eight days ago"},
                     {"at": desk.iso(desk.now_ms() - 3 * day), "by": "model-node/t2", "cmd": "add", "id": "mid",
                      "section": "Next", "text": "three days ago"})
        flow = self.flow()
        self.assertEqual(len(flow["messages"]), 2)
        self.assertEqual({tuple(sorted(m)) for m in flow["messages"]}, {("at", "desk", "from", "to")})
        ids = [r["id"] for r in flow["journal"]]
        self.assertIn("mid", ids)
        self.assertNotIn("old", ids)

    def test_sessions_name_the_item_they_were_started_for(self):
        self.assertEqual(desk.session_item({"labels": {"item": "rel", "role": "worker"}}), "rel")
        self.assertIsNone(desk.session_item({"labels": {"role": "worker"}}))
        self.assertIsNone(desk.session_item({"labels": {"item": "Not an id; rm -rf"}}))
        self.assertIsNone(desk.session_item({}))

    def test_sessions_name_their_parent_by_address(self):
        self.assertEqual(desk.qualified_parent({"machine": "model-node", "parent": "t5"}), "model-node/t5")
        self.assertEqual(desk.qualified_parent({"machine": "model-node", "parent": "hub-node/t5"}), "hub-node/t5")
        self.assertIsNone(desk.qualified_parent({"machine": "model-node", "parent": None}))

    def test_data_readme_documents_lists_json(self):
        self.lists()
        self.assertIn("lists.json     {\"version\": 1", (self.hq / "data" / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
