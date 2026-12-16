# Review source
'test chat'
import json
import os
import threading
import time
from unittest import mock

from test_desk import TmpCase, call, desk

DESK = "/opt/demo/desks/tooling"
NONCE = "0123456789abcdef01234567"


class ChatTest(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.terms, self.labels = [], {}
        self.save()

    def term(self, address, created_ms=1, **labels):
        self.terms.append({"address": address, "state": "live", "cwd": DESK})
        self.labels[address] = {"desk": DESK, "role": "lead", **labels}
        (self.world / "get" / (address.replace("/", "_") + ".json")).write_text(
            json.dumps({"address": address, "created_ms": created_ms}))
        self.save()

    def save(self):
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": self.terms}))
        (self.world / "labels.json").write_text(json.dumps(self.labels))

    def links(self):
        f = self.world / "links.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def chat(self, *extra):
        code, out, err = call("chat", "--desk", DESK, "--label", "Tooling / tooling", *extra)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def assert_no_text_sent(self):
        calls = (self.world / "calls.log").read_text().split("\n") if (self.world / "calls.log").exists() else []
        self.assertFalse([c for c in calls if c.split(" ")[0] in ("send", "keys", "interrupt")], calls)
        self.assertFalse((self.world / "sends.jsonl").exists())

    def test_links_the_proven_lead_here_and_returns_its_link(self):
        self.term("t54", lead_proof="ok")
        got = self.chat()
        self.assertEqual(got, {"ok": True, "url": "https://t.me/c/1234567/100", "topic": "lead t54",
                               "lead": "hub-node/t54"})
        self.assertEqual([x["argv"] for x in self.links()], [["link", "--lead", "--terminal", "t54"]])
        self.assertEqual(self.chat()["url"], got["url"])
        self.assert_no_text_sent()

    def test_no_live_lead_says_so_and_links_nothing(self):
        got = self.chat()
        self.assertFalse(got["ok"])
        self.assertEqual(got["message"], "Tooling / tooling has no live lead right now, so there is no chat to open.")
        self.assertNotIn("url", got)
        self.assertEqual(self.links(), [])

    def test_a_lead_not_proven_or_taken_over_is_no_lead(self):
        self.term("t1", lead_proof="pending")
        self.term("t2", lead_proof="retired")
        self.term("t3", role_x="1")
        self.labels["t3"]["role"] = "worker"
        self.save()
        self.assertIn("no live lead", self.chat()["message"])
        self.term("t4", created_ms=5)
        self.term("t5", created_ms=9, lead_proof="ok")
        self.assertEqual(self.chat()["lead"], "hub-node/t5")
        self.assertEqual([x["argv"][-1] for x in self.links()], ["t5"])

    def test_a_lead_on_another_machine_is_linked_there(self):
        self.term("model-node/t17", lead_proof="ok")
        got = self.chat("--machine", "model-node")
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["lead"], "model-node/t17")
        self.assertEqual(self.links(), [{"argv": ["link", "--lead", "--terminal", "t17"], "machine": "model-node"}])
        self.assertIn("exec --on model-node --timeout", (self.world / "calls.log").read_text())
        self.assert_no_text_sent()

    def test_a_lead_on_another_machine_is_not_linked_from_here(self):
        self.term("model-node/t17", lead_proof="ok")
        self.assertIn("no live lead", self.chat()["message"])
        self.assertEqual(self.links(), [])

    def test_an_unreachable_machine_says_so(self):
        (self.world / "unreachable").write_text("model-node\n")
        got = self.chat("--machine", "model-node")
        self.assertFalse(got["ok"])
        self.assertTrue(got["message"].startswith("Could not reach model-node, where Tooling / tooling's lead runs"),
                        got)

    def test_a_failed_or_queued_link_gives_no_link(self):
        self.term("t54", lead_proof="ok")
        (self.world / "link_fail").write_text("Error: The Telegram hub is not reachable.")
        got = self.chat()
        self.assertEqual(got, {"ok": False, "message": "Could not open Tooling / tooling's topic: "
                                                      "Error: The Telegram hub is not reachable."})
        (self.world / "link_fail").unlink()
        (self.world / "link_reply").write_text(json.dumps({"queued": True}))
        self.assertIn("the Telegram hub has not answered yet", self.chat()["message"])
        (self.world / "link_reply").write_text(json.dumps({"url": "https://evil.example/c/1/2", "lead": True}))
        self.assertEqual(self.chat(), {"ok": False, "bad_url": "'https://evil.example/c/1/2'",
                                       "message": "Telegram gave back a link I can't use, so there is no chat "
                                                  "to open."})

    def test_no_herdr_telegram_says_so(self):
        self.term("t54", lead_proof="ok")
        with mock.patch.object(desk, "herdr_telegram_bin", return_value=None):
            got = self.chat()
        self.assertEqual(got["message"], "Telegram is not set up on hub-node, where Tooling / tooling's lead runs.")

    def test_queue_answers_each_request_and_empties(self):
        self.term("t54", lead_proof="ok")
        q = self.tmp / "chat-queue"
        (q / "new").mkdir(parents=True)
        other = "fedcba9876543210fedcba98"
        (q / "new" / f"{NONCE}.json").write_text(json.dumps(
            {"id": NONCE, "machine": "hub-node", "path": DESK, "label": "Tooling / tooling"}))
        (q / "new" / f"{other}.json").write_text(json.dumps(
            {"id": other, "machine": "hub-node", "path": "/opt/demo/desks/none", "label": "None / none"}))
        (q / "new" / "junk.json").write_text("{")
        code, out, err = call("chat", "--queue", str(q))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(list((q / "new").iterdir()), [])
        done = json.loads((q / "done" / f"{NONCE}.json").read_text())
        self.assertEqual((done["ok"], done["id"], done["url"]), (True, NONCE, "https://t.me/c/1234567/100"))
        self.assertIn("no live lead", json.loads((q / "done" / f"{other}.json").read_text())["message"])
        self.assertFalse((q / "done" / "junk.json").exists())
        self.assertIn("junk: unreadable request; dropped", out)
        self.assert_no_text_sent()

    def test_an_hc_failure_fails_closed(self):

        self.term("t1", lead_proof="pending")
        real = desk.run

        def pending_query_fails(argv, **kw):
            if f"{desk.LEAD_PROOF}=pending" in argv:
                raise OSError("hc ls failed")
            return real(argv, **kw)
        with mock.patch.object(desk, "run", pending_query_fails):
            got = self.chat()
        self.assertEqual(got, {"ok": False, "message": "Could not look up Tooling / tooling's lead on hub-node: "
                                                      "hc ls failed"})
        self.term("t2", lead_proof="ok")

        def ls_exits_nonzero(argv, **kw):
            if argv[:2] == ["hc", "ls"]:
                return desk.subprocess.CompletedProcess(argv, 1, "", "hub down")
            return real(argv, **kw)
        with mock.patch.object(desk, "run", ls_exits_nonzero):
            got = self.chat()
        self.assertFalse(got["ok"])
        self.assertIn("hc ls failed: hub down", got["message"])
        self.assertEqual(self.links(), [])

    def test_telegram_not_set_up_says_so_plainly(self):
        self.term("t54", lead_proof="ok")
        plain = {"ok": False, "message": "Telegram is not set up for Tooling / tooling yet, so there is no chat to open."}
        (self.world / "link_reply").write_text("Telegram is not configured on this host; nothing to do")
        self.assertEqual(self.chat(), plain)
        (self.world / "link_reply").write_text(json.dumps({"topic": "x", "url": None, "lead": True}))
        self.assertEqual(self.chat(), plain)
        (self.world / "link_reply").write_text(json.dumps({"url": "", "lead": True}))
        self.assertEqual(self.chat(), plain)
        (self.world / "link_reply").write_text(json.dumps({"url": "https://t.me/c/1/2\n", "lead": True}))
        got = self.chat()
        self.assertEqual((got["ok"], got["message"]),
                         (False, "Telegram gave back a link I can't use, so there is no chat to open."))

    def test_queue_runs_one_link_per_desk_and_keeps_the_last_answers(self):
        self.term("t54", lead_proof="ok")
        q = self.tmp / "chat-queue"
        (q / "new").mkdir(parents=True)
        (q / "done").mkdir()
        old = time.time() - desk.CHAT_EXPIRE_S - 500
        for i in range(desk.CHAT_DONE_KEEP + 5):
            (q / "done" / f"{i:024x}.json").write_text("{}")
            os.utime(q / "done" / f"{i:024x}.json", (old + i, old + i))
        ids = [f"{i:024x}" for i in range(900, 903)]
        for rid in ids:
            (q / "new" / f"{rid}.json").write_text(json.dumps(
                {"id": rid, "machine": "hub-node", "path": DESK, "label": "Tooling / tooling"}))
        code, out, err = call("chat", "--queue", str(q))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(len(self.links()), 1)
        for rid in ids:
            self.assertEqual(json.loads((q / "done" / f"{rid}.json").read_text())["url"],
                             "https://t.me/c/1234567/100")
        self.assertEqual(len(list((q / "done").glob("*.json"))), desk.CHAT_DONE_KEEP)


    def queue(self, *reqs):

        q = self.tmp / "chat-queue"
        (q / "new").mkdir(parents=True, exist_ok=True)
        for rid, path in reqs:
            (q / "new" / f"{rid}.json").write_text(json.dumps(
                {"id": rid, "machine": "hub-node", "path": path, "label": path.rsplit("/", 1)[-1]}))
        code, out, err = call("chat", "--queue", str(q))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(list((q / "new").iterdir()), [])
        return q, out

    def answer(self, q, rid):
        return json.loads((q / "done" / f"{rid}.json").read_text())

    def test_an_hc_ls_reply_of_another_shape_fails_closed(self):
        self.term("t54", lead_proof="ok")
        real = desk.run
        for reply in ("[]", '{"terminals": ["t54"]}', '{"terminals": null}', "null", '{"terminals": [{"address": 5}]}'):
            def ls(argv, **kw):
                if argv[:2] == ["hc", "ls"]:
                    return desk.subprocess.CompletedProcess(argv, 0, reply, "")
                return real(argv, **kw)
            with mock.patch.object(desk, "run", ls):
                got = self.chat()
                q, _ = self.queue((NONCE, DESK))
            self.assertFalse(got["ok"], reply)
            self.assertTrue(got["message"].startswith("Could not look up Tooling / tooling's lead on hub-node: "), got)
            self.assertFalse(self.answer(q, NONCE)["ok"], reply)
        self.assertEqual(self.links(), [])

    def test_one_desk_that_crashes_leaves_the_others_answered(self):
        other = "fedcba9876543210fedcba98"
        real = desk.chat

        def chat(machine, path, label=None):
            if path == "/opt/demo/desks/boom":
                raise KeyError("terminals")
            return real(machine, path, label)
        self.term("t54", lead_proof="ok")
        with mock.patch.object(desk, "chat", chat):
            q, out = self.queue((NONCE, DESK), (other, "/opt/demo/desks/boom"))
        self.assertEqual(self.answer(q, other), {"ok": False, "id": other,
                                                 "message": "Could not open boom's topic: 'terminals'"})
        self.assertEqual(self.answer(q, NONCE)["url"], "https://t.me/c/1234567/100")
        self.assertIn("boom's topic: 'terminals'", out)

    def test_a_bad_link_is_logged_and_kept_from_the_page(self):
        self.term("t54", lead_proof="ok")
        (self.world / "link_reply").write_text(json.dumps({"url": "https://evil.example/x", "lead": True}))
        q, out = self.queue((NONCE, DESK))
        self.assertEqual(self.answer(q, NONCE), {"ok": False, "id": NONCE, "message": "Telegram gave back a link "
                                                 "I can't use, so there is no chat to open."})
        self.assertIn("(link: 'https://evil.example/x')", out)

    def test_another_machine_sending_a_bad_link_says_so(self):
        with mock.patch.object(desk, "run", return_value=desk.subprocess.CompletedProcess(
                [], 0, json.dumps({"ok": True, "url": "javascript:alert(1)"}), "")):
            got = desk.chat("model-node", DESK, "Tooling / tooling")
        self.assertEqual((got["ok"], got["bad_url"]), (False, "'javascript:alert(1)'"))

    def test_answers_a_tap_may_still_wait_on_are_kept(self):
        q = self.tmp / "chat-queue"
        (q / "done").mkdir(parents=True)
        for i in range(desk.CHAT_DONE_KEEP + 5):
            (q / "done" / f"{i:024x}.json").write_text("{}")
        self.queue()
        self.assertEqual(len(list((q / "done").glob("*.json"))), desk.CHAT_DONE_KEEP + 5)

    def test_desks_are_linked_at_once(self):
        both = threading.Barrier(2, timeout=5)

        def chat(machine, path, label=None):
            both.wait()
            return {"ok": False, "message": f"{label}: done"}
        with mock.patch.object(desk, "chat", chat):
            q, _ = self.queue((NONCE, DESK), ("fedcba9876543210fedcba98", "/opt/demo/desks/other"))
        self.assertEqual(self.answer(q, NONCE)["message"], "tooling: done")

    def test_a_request_no_one_served_in_time_is_answered_without_a_link_run(self):
        self.term("t54", lead_proof="ok")
        q = self.tmp / "chat-queue"
        (q / "new").mkdir(parents=True)
        stale = "abcdefabcdefabcdefabcdef"
        (q / "new" / f"{stale}.json").write_text(json.dumps(
            {"id": stale, "machine": "hub-node", "path": DESK, "label": "Tooling / tooling"}))
        old = time.time() - desk.CHAT_EXPIRE_S - 5
        os.utime(q / "new" / f"{stale}.json", (old, old))
        q, out = self.queue()
        self.assertEqual(self.answer(q, stale), {"ok": False, "id": stale, "message": "That Chat tap is too old; "
                                                 "nothing was opened. Tap Chat again."})
        self.assertEqual(self.links(), [])
        self.assertIn(f"chat {stale}: expired; not run", out)
        q, _ = self.queue((NONCE, DESK))
        self.assertEqual(self.answer(q, NONCE)["url"], "https://t.me/c/1234567/100")


class InstallTimerTest(TmpCase):
    def test_systemctl_failure_is_reported(self):
        state = self.tmp / "hq-portal"
        units = self.tmp / "templates"
        units.mkdir()
        for name in desk.TIMER_UNITS:
            (units / name).write_text("[Unit]\nDescription=Offline test @OUT@\n")
        self.enterContext(mock.patch.object(desk, "unit_sources", return_value=units))
        with mock.patch.object(desk, "PORTAL_ANSWERS", state / "answers.jsonl"), \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "cfg")}):
            with self.assertRaisesRegex(desk.DeskError, "daemon-reload failed"):
                desk.install_timer(self.tmp / "reg", self.tmp / "out", systemctl=("false",))
