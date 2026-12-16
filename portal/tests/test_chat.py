# Review source
'test chat'
import hashlib
import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_portal as tp
from test_portal import portal

HQ = "hub-node:/opt/demo/desks/hq"
SCHED = "model-node:/opt/demo/desks/product/planner"
URL = "https://t.me/c/1234567/42"


class ChatTests(tp.Fixture):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.queue = self.cfg.state / portal.CHAT_QUEUE
        self.queue.mkdir(parents=True)
        bindir = Path(self.tmp.name) / "bin"
        bindir.mkdir()
        self.active = bindir / "active"
        self.active.touch()
        systemctl = bindir / "systemctl"
        systemctl.write_text(
            '#!/bin/sh\n[ "$*" = "--user is-active --quiet desk-chat.path" ] || exit 1\n'
            '[ -f "${0%/*}/active" ] || exit 3\n'
        )
        systemctl.chmod(0o700)
        self.enterContext(mock.patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ['PATH']}"}))
        self.seen, self.reply, self.stop = [], {"ok": True, "url": URL, "topic": "HQ lead"}, threading.Event()
        wait = mock.patch.object(portal, "CHAT_WAIT", 3)
        wait.start()
        self.addCleanup(wait.stop)

    def tearDown(self):
        self.stop.set()
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def desk(self):

        def loop():
            while not self.stop.is_set():
                for f in sorted((self.queue / "new").glob("*.json")) if (self.queue / "new").is_dir() else []:
                    req = json.loads(f.read_text())
                    self.seen.append(req)
                    (self.queue / "done" / f.name).write_text(json.dumps(dict(self.reply, id=req["id"])))
                    f.unlink()
                time.sleep(0.02)
        threading.Thread(target=loop, daemon=True).start()

    def req(self, method, path, headers=None, body=None):
        conn = tp.UnixConnection(self.sock)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data.decode()

    def chat_form(self, desk_id):
        page = self.req("GET", "/", tp.owner(tp.IPHONE))[2]
        form = page.split(f'name="desk" value="{desk_id}"')[1]
        return {"desk": desk_id, "token": form.split('name="token" value="')[1].split('"')[0]}

    def post(self, fields, headers=None):
        h = tp.owner(tp.IPHONE, Origin=tp.ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                                     "Sec-Fetch-Site": "same-origin"})
        h.update(headers or {})
        return self.req("POST", "/chat", h, tp.urlencode(fields).encode())

    def test_active_unit_without_marker_shows_each_chat_button(self):
        self.assertFalse((self.queue / "ready").exists())
        page = self.req("GET", "/", tp.owner())[2]
        sec = page.split('<dialog id="chat-sheet"')[1].split("</dialog>")[0]
        self.assertIn('<h2 id="chat-sheet-h">Chat with a desk</h2>', sec)
        self.assertEqual(re.findall(r'name="desk" value="([^"]+)"', sec), [HQ, SCHED])
        self.assertEqual(sec.count('action="/chat"'), 2)
        self.assertIn("Product / &lt;b&gt;planner&lt;/b&gt;<span class=\"cmach\">model-node</span>", sec)
        self.assertNotIn("<b>planner", sec)

        self.assertIn('<a class="act" href="#chat-sheet" data-open="chat-sheet">Chat</a>', page)
        self.assertLess(page.index("</main>"), page.index('<dialog id="chat-sheet"'))

    def test_flow_shell_chat_follows_the_live_unit(self):
        self.assertFalse((self.queue / "ready").exists())
        status, _, page = self.req("GET", "/flow", tp.owner())
        self.assertEqual(status, 200)
        sheet = page.split('<dialog id="chat-sheet"')[1].split("</dialog>")[0]
        self.assertEqual(sheet.count('action="/chat"'), 2)

        self.active.rename(self.active.with_name("inactive"))
        (self.queue / "ready").write_text("legacy marker")
        status, _, page = self.req("GET", "/flow", tp.owner())
        self.assertEqual(status, 200)
        sheet = page.split('<dialog id="chat-sheet"')[1].split("</dialog>")[0]
        self.assertIn("Chat opens once Telegram is set up.", sheet)
        self.assertNotIn('action="/chat"', sheet)

    def test_chat_redirects_to_the_lead_topic(self):
        self.desk()
        fields = self.chat_form(HQ)
        status, headers, _ = self.post(fields)
        self.assertEqual((status, headers["Location"]), (303, URL))
        self.assertEqual([(r["machine"], r["path"], r["label"]) for r in self.seen],
                         [("hub-node", "/opt/demo/desks/hq", "HQ / Headquarters")])
        nonce = portal.check_token(portal.Handler.portal.key, fields["token"], time.time())
        self.assertEqual(self.seen[0]["id"], hashlib.sha256(f"{nonce}\0{HQ}".encode()).hexdigest()[:24])
        self.assertEqual(set(self.seen[0]), {"id", "machine", "path", "label", "at"})

        self.assertEqual(self.post(fields)[1]["Location"], URL)
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(list((self.queue / "new").iterdir()), [])

    def test_no_live_lead_says_so_without_a_link(self):
        self.reply = {"ok": False, "message": "Product / planner has no live lead right now, so there is no chat "
                                              "to open."}
        self.desk()
        status, headers, page = self.post(self.chat_form(SCHED))
        self.assertEqual(status, 409)
        self.assertNotIn("Location", headers)
        self.assertIn("Product / planner has no live lead right now, so there is no chat to open.", page)
        self.assertNotIn("t.me", page)
        self.assertEqual(self.seen[0]["machine"], "model-node")

    def test_only_a_t_me_link_is_followed(self):
        self.reply = {"ok": True, "url": "https://evil.example/x"}
        self.desk()
        status, headers, page = self.post(self.chat_form(HQ))
        self.assertEqual(status, 409)
        self.assertNotIn("Location", headers)

    def test_a_link_with_anything_after_it_is_not_followed(self):
        self.reply = {"ok": True, "url": URL + "\n"}
        self.desk()
        self.assertEqual(self.post(self.chat_form(HQ))[0], 409)

    def test_one_desks_link_never_answers_a_tap_on_another(self):
        self.desk()
        hq = self.chat_form(HQ)
        self.assertEqual(self.post(hq)[1]["Location"], URL)
        self.reply = {"ok": True, "url": "https://t.me/c/999/1"}
        status, headers, _ = self.post(dict(hq, desk=SCHED))
        self.assertEqual((status, headers["Location"]), (303, "https://t.me/c/999/1"))
        self.assertEqual([r["machine"] for r in self.seen], ["hub-node", "model-node"])

    def test_taps_on_one_desk_share_its_pending_request(self):
        forms = [self.chat_form(HQ) for _ in range(5)]
        res = []
        taps = [threading.Thread(target=lambda f=f: res.append(self.post(f)[:2])) for f in forms]
        for t in taps:
            t.start()
        deadline = time.monotonic() + 2
        while not list((self.queue / "new").glob("*.json")) and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.3)
        self.desk()
        for t in taps:
            t.join()
        self.assertEqual(len(self.seen), 1)
        self.assertEqual([(s, h["Location"]) for s, h in res], [(303, URL)] * 5)

    def test_no_answer_in_time(self):
        with mock.patch.object(portal, "CHAT_WAIT", 0.3):
            status, headers, page = self.post(self.chat_form(HQ))
        self.assertEqual(status, 504)
        self.assertIn("HQ / Headquarters: Telegram did not answer in time. Try again.", page)
        self.assertEqual(len(list((self.queue / "new").glob("*.json"))), 1)

    def test_a_request_no_one_serves_expires(self):
        (self.queue / "new").mkdir(parents=True)
        stuck = self.queue / "new" / ("f" * 24 + ".json")
        stuck.write_text(json.dumps({"id": "f" * 24, "machine": "hub-node", "path": "/opt/demo/desks/hq"}))
        with mock.patch.object(portal, "CHAT_WAIT", 0.3):
            old = time.time() - portal.CHAT_WAIT - 30
            os.utime(stuck, (old, old))
            self.post(self.chat_form(HQ))
            self.assertEqual([f.name for f in (self.queue / "new").glob("*.json")], [stuck.name])
            old = time.time() - portal.CHAT_EXPIRE - 1
            os.utime(stuck, (old, old))
            self.post(self.chat_form(HQ))
            left = list((self.queue / "new").glob("*.json"))
            self.assertEqual(len(left), 1)
            self.assertNotEqual(left[0].name, stuck.name)

    def test_the_queue_never_grows_past_one_live_request_per_desk(self):
        with mock.patch.object(portal, "CHAT_WAIT", 0.05):
            for _ in range(6):
                for d in (HQ, SCHED):
                    self.assertEqual(self.post(self.chat_form(d))[0], 504)
                for f in (self.queue / "new").glob("*.json"):
                    old = time.time() - portal.CHAT_EXPIRE - 1
                    os.utime(f, (old, old))
        self.assertLessEqual(len(list((self.queue / "new").glob("*.json"))), 2)

    def test_not_ready_shows_one_quiet_line_and_queues_nothing(self):
        self.active.unlink()
        (self.queue / "ready").write_text("legacy marker")
        page = self.req("GET", "/", tp.owner())[2]
        sec = page.split('<dialog id="chat-sheet"')[1].split("</dialog>")[0]
        self.assertIn('<p class="hint">Chat opens once Telegram is set up.</p>', sec)
        self.assertNotIn("<form", sec)
        self.assertNotIn("<button", sec)
        self.assertNotIn('class="count"', sec)
        token = page.split('name="token" value="')[1].split('"')[0]
        status, headers, body = self.post({"desk": HQ, "token": token}, {"Accept": "application/json"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "Chat opens once Telegram is set up.")
        self.assertFalse((self.queue / "new").exists())

    def test_the_pages_fetch_gets_json(self):
        self.desk()
        status, headers, body = self.post(self.chat_form(HQ), {"Accept": "application/json"})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True, "url": URL}))
        self.assertNotIn("Location", headers)
        with mock.patch.object(portal, "CHAT_WAIT", 0.2):
            self.stop.set()
            time.sleep(0.1)
            status, _, body = self.post(self.chat_form(SCHED), {"Accept": "application/json"})
        self.assertEqual(status, 504)
        self.assertEqual(json.loads(body)["error"], "Product / <b>planner</b>: Telegram did not answer in time. "
                                                    "Try again.")

    def test_a_tap_waits_less_than_the_pages_time_limit(self):
        self.assertLess(portal.CHAT_WAIT * 1000, portal.CHAT_CLIENT_MS - 2000)
        self.assertIn("CHAT_MS=%d" % portal.CHAT_CLIENT_MS,
                      portal.SCRIPT % (portal.MAX_IMAGE, portal.MAX_IMAGES, portal.MAX_UPLOAD, portal.MEETING_MAX,
                                       portal.CHAT_CLIENT_MS))

    def test_a_queue_that_cannot_be_written_gives_a_plain_error_page(self):
        (self.queue / "new").write_text("")
        status, headers, page = self.post(self.chat_form(HQ))
        self.assertEqual(status, 503)
        self.assertNotIn("Location", headers)
        self.assertIn("HQ / Headquarters: the portal could not ask for the chat. Try again.", page)
        self.assertIn('id="chat"', page)

    def test_refusals_queue_nothing(self):
        good = self.chat_form(HQ)
        cases = [
            (good, {"Origin": "https://evil.example"}, 403),
            (good, {"Sec-Fetch-Site": "cross-site"}, 403),
            (good, {"X-Forwarded-For": tp.BOT}, 403),
            (good, {"Tailscale-User-Login": "user8@example.invalid"}, 403),
            (dict(good, token="1.2.3"), {}, 403),
            (dict(good, desk="mac:/etc"), {}, 409),
            (dict(good, desk=""), {}, 409),
        ]
        for fields, headers, want in cases:
            self.assertEqual(self.post(fields, headers)[0], want, (fields, headers))
        self.assertFalse((self.queue / "new").exists() and list((self.queue / "new").iterdir()))

    def test_csp_lets_the_form_go_to_telegram_only(self):
        csp = self.req("GET", "/", tp.owner())[1]["Content-Security-Policy"]
        self.assertIn("form-action 'self' https://t.me;", csp)


if __name__ == "__main__":
    unittest.main()
