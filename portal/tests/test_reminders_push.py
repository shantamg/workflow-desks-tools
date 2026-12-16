# Review source
'test reminders push'
import base64
import datetime as dt
import json
import os
import threading
import time
import unittest
from unittest import mock
from pathlib import Path
from urllib.parse import urlencode

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)

portal, desk = tp.portal, tp.desk
import push  # noqa: E402

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature  # noqa: E402

ID1, ID2 = "a1" * 12, "b2" * 12

DAY_9AM = int(dt.datetime(2026, 12, 4, 17, 0, tzinfo=dt.timezone.utc).timestamp())


def unb(text):
    return push.unb64u(text)


def reminder(nid, due, title="Call the plumber"):
    return {"id": nid, "due": due, "title": title, "kind": "reminder", "file": f"x-{nid[:6]}.md",
            "created": "2026-12-01T10:00:00Z", "marked_at": "2026-12-04T08:00:00Z"}


class Server(tp.Fixture):


    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def req(self, method, path, headers=None, body=None):
        conn = tp.UnixConnection(self.sock)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def page(self):
        return self.req("GET", "/", tp.owner(tp.IPHONE))[2].decode()

    def token(self):
        return self.page().split('name="token" value="')[1].split('"')[0]

    def post(self, path, fields, as_json=True):
        h = tp.owner(Origin=tp.ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                          "Sec-Fetch-Site": "same-origin"})
        if as_json:
            h["Accept"] = "application/json"
        status, headers, body = self.req("POST", path, h, urlencode(fields).encode())
        if as_json and headers.get("Content-Type", "").startswith("application/json"):
            return status, json.loads(body)
        return status, headers, body


class DueGroupTests(Server):
    def setUp(self):
        super().setUp()
        self.notes.save(ID1, "Call the <plumber>\nAbout the leak under the sink", "2026-12-04",
                        None, tp.NOW)
        portal.Handler.portal.notes = portal.Notes(self.cfg)
        self.write_data("reminders", [reminder(ID1, "2026-12-04", "Call the <plumber>")])

    def test_due_group_sits_at_the_top_with_done_and_snooze(self):
        with unittest.mock.patch.object(portal.time, "time", return_value=DAY_9AM):
            page = self.page()
        self.assertIn('<section id="due" class="due"', page)
        self.assertLess(page.index('id="due"'), page.index('id="note"'))
        self.assertIn('<h2 id="due-h">Due <span class="count">1</span></h2>', page)
        self.assertIn('<span class="dwhen">Due today</span><span class="utitle">Call the &lt;plumber&gt;</span>', page)
        self.assertIn('<p class="dtext">About the leak under the sink</p>', page)
        self.assertIn('action="/reminder"', page)
        self.assertIn('<button type="submit" name="do" value="done">Done</button>', page)
        self.assertIn('name="to" value="2026-12-05" min="2026-12-05"', page)
        self.assertIn('name="do" value="snooze"', page)

    def test_late_and_none(self):
        today = dt.date(2026, 12, 4)
        self.assertEqual(portal.due_when("2026-12-04", today), "Due today")
        self.assertEqual(portal.due_when("2026-12-01", today), "Due Dec 1 · 3 days late")
        self.assertEqual(portal.due_when("2026-12-03", today), "Due Dec 3 · 1 day late")
        self.write_data("reminders", [])
        self.assertNotIn('id="due"', self.page())

    def test_done_is_recorded_once_and_hides_it(self):
        token = self.token()
        fields = {"token": token, "id": ID1, "due": "2026-12-04", "do": "done", "to": "2026-12-05"}
        status, j = self.post("/reminder", fields)
        self.assertEqual((status, j["ok"], j["kind"], j["note"], j["again"]), (200, True, "reminder", ID1, False))
        self.assertIn("Done: Call the &lt;plumber&gt;", j["toast"])
        status, j = self.post("/reminder", fields)
        self.assertEqual((status, j["again"]), (200, True))
        lines = portal.read_jsonl(self.cfg.state / "reminders.jsonl")
        self.assertEqual([(r["type"], r["note"], r["due"]) for r in lines], [("done", ID1, "2026-12-04")])
        self.assertNotIn('id="due"', self.page())

        status, j = self.post("/reminder", dict(fields, token=self.token()))
        self.assertEqual(status, 409)

    def test_snooze_needs_a_date_after_today(self):
        with unittest.mock.patch.object(portal.time, "time", return_value=DAY_9AM):
            for to, msg in [("", "Pick the date"), ("2026-12-04", "after today"), ("2026-12-03", "after today"),
                            ("2026-02-30", "not a real date"), ("2031-01-01", "too far")]:
                status, j = self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04",
                                                    "do": "snooze", "to": to})
                self.assertEqual(status, 400, to)
                self.assertIn(msg, j["error"])
            status, j = self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04",
                                                "do": "snooze", "to": "2026-12-08"})
        self.assertEqual(status, 200)
        self.assertIn("Snoozed to Tue Dec 8: Call the &lt;plumber&gt;", j["toast"])
        rec = portal.read_jsonl(self.cfg.state / "reminders.jsonl")[0]
        self.assertEqual((rec["type"], rec["due"], rec["to"]), ("snooze", "2026-12-04", "2026-12-08"))

    def test_bad_requests(self):
        base = {"token": self.token(), "id": ID1, "due": "2026-12-04"}
        self.assertEqual(self.post("/reminder", dict(base, do="nope"))[0], 400)
        self.assertEqual(self.post("/reminder", dict(base, do="done", id=ID2))[0], 409)
        self.assertEqual(self.post("/reminder", dict(base, do="done", due="2026-12-03"))[0], 409)
        self.assertEqual(self.post("/reminder", dict(base, do="done", token="x"))[0], 403)
        status, _, _ = self.req("POST", "/reminder", tp.owner(tp.BOT, Origin=tp.ORIGIN), b"x")
        self.assertEqual(status, 403)

    def test_without_script_it_redirects_with_a_message(self):
        status, headers, _ = self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04",
                                                     "do": "done"}, as_json=False)
        self.assertEqual(status, 303)
        self.assertTrue(headers["Location"].startswith("/?reminded="))
        page = self.req("GET", headers["Location"], tp.owner())[2].decode()
        self.assertIn("Done: Call the &lt;plumber&gt;", page)

    def test_desk_replays_what_the_portal_wrote(self):

        self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04", "do": "snooze",
                                "to": "2031-01-01"})
        with unittest.mock.patch.object(portal.time, "time", return_value=DAY_9AM):
            self.post("/reminder", {"token": self.token(), "id": ID1, "due": "2026-12-04", "do": "snooze",
                                    "to": "2026-12-06"})
        notes = desk.read_jsonl(self.cfg.state / "notes.jsonl")
        taps = desk.read_jsonl(self.cfg.state / "reminders.jsonl")
        self.assertEqual(desk.due_reminders(notes, taps, "2026-12-05"), [])
        got = desk.due_reminders(notes, taps, "2026-12-06")
        self.assertEqual([(r["id"], r["due"], r["title"]) for r in got], [(ID1, "2026-12-06", "Call the <plumber>")])

    def test_the_script_hides_a_tapped_card(self):
        js = self.req("GET", "/app.js", tp.owner())[2].decode()
        self.assertIn("else if(act=='/reminder'){if(j.kind=='reminder_edit')edited(f,j);else tapped(f)}", js)
        self.assertIn("function tapped(f){var c=f.closest('.dcard')", js)


class PushPageTests(Server):
    def test_service_worker_and_csp(self):
        status, headers, body = self.req("GET", "/sw.js", tp.owner(tp.IPHONE))
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertIn("showNotification", body.decode())
        self.assertIn("worker-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(self.req("GET", "/sw.js", tp.owner(tp.BOT))[0], 403)

    def test_card_without_keys_says_so(self):
        page = self.page()
        self.assertIn('<section id="push" class="card push-card"><h2>Notifications</h2>', page)
        self.assertIn("Not set up on hub-node yet", page)
        self.assertNotIn('id="push-on"', page)

    def test_card_with_keys_has_the_button_and_no_test_until_a_device(self):
        key, _ = push.init_keys(self.cfg.state)
        page = self.page()
        self.assertIn(f'id="push-on" class="secondary" hidden data-key="{key}"', page)
        self.assertIn("Off on every device", page)
        self.assertNotIn('action="/push/test"', page)
        status, j = self.post("/push/test", {"token": self.token()})
        self.assertEqual(status, 409)
        self.assertIn("Turn on notifications first", j["error"])

    def device(self, endpoint="https://web.push.apple.com/QGuD3t-abc"):
        ua = ec.generate_private_key(ec.SECP256R1())
        return ua, {"endpoint": endpoint, "p256dh": push.b64u(push.raw_public(ua)), "auth": push.b64u(os.urandom(16))}

    def test_subscribe_then_test_queues_once(self):
        push.init_keys(self.cfg.state)
        _, sub = self.device()
        status, j = self.post("/push/subscribe", dict(sub, token=self.token()))
        self.assertEqual((status, j["kind"], j["devices"]), (200, "subscribed", 1))
        page = self.page()
        self.assertIn("On for 1 device.", page)
        token = self.token()
        status, j = self.post("/push/test", {"token": token})
        self.assertEqual((status, j["kind"], j["again"]), (200, "push_test", False))
        self.assertIn("Sent to 1 device", j["toast"])
        status, j = self.post("/push/test", {"token": token})
        self.assertEqual(j["again"], True)
        self.assertEqual(len(list((self.cfg.state / "push-queue").glob("*.json"))), 1)

    def test_subscribe_refuses_unknown_hosts_and_bad_keys(self):
        _, sub = self.device()
        for bad in [dict(sub, endpoint="https://evil.example/x"), dict(sub, endpoint="http://web.push.apple.com/x"),
                    dict(sub, endpoint="https://web.push.apple.com.evil.example/x"),
                    dict(sub, endpoint="https://u:user12@example.invalid/x"),
                    dict(sub, endpoint="https://web.push.apple.com:8443/x"),
                    dict(sub, p256dh=push.b64u(b"\x04" + b"x" * 10)), dict(sub, auth="!!"),
                    dict(sub, p256dh=push.b64u(b"\x02" + b"x" * 64))]:
            status, j = self.post("/push/subscribe", dict(bad, token=self.token()))
            self.assertEqual(status, 400, bad)
        self.assertEqual(portal.active_subscriptions(self.cfg.state), [])

    def test_resubscribing_replaces_the_old_endpoint(self):
        _, a = self.device("https://web.push.apple.com/one")
        _, b = self.device("https://web.push.apple.com/two")
        self.post("/push/subscribe", dict(a, token=self.token()))
        self.post("/push/subscribe", dict(b, token=self.token(), replaces=a["endpoint"]))
        self.assertEqual([s["endpoint"] for s in portal.active_subscriptions(self.cfg.state)], [b["endpoint"]])

    def test_script_has_the_permission_tap(self):
        js = self.req("GET", "/app.js", tp.owner())[2].decode()
        self.assertIn("Notification.requestPermission()", js)
        self.assertIn("navigator.serviceWorker.register('/sw.js')", js)
        self.assertIn("applicationServerKey:b64(b.getAttribute('data-key'))", js)
        self.assertIn("fetch('/push/subscribe'", js)


class OfflineVectorTests(unittest.TestCase):

    # Disposable offline vector generated independently with Node.js crypto.
    PLAINTEXT = b"Offline reminder for the blue garden gate"
    AS_PRIVATE = "0qsAPoI-M1ytFjyAfFvHKvKuNDjwCWdoM21kc-gUCXk"
    UA_PUBLIC = "BKzZAULPmhhrDwKxEluayII3LYr2QsxZv8nDJy6WzxViY0LfkHxoZtrDQNjEwnxWkA34BAyOUQ7997bJ1-Z_LJY"
    SALT = "SYows7st544-kyNuJDZ_6g"
    AUTH = "7GKYbu3660GdXw9ZXycDjw"
    BODY = ("SYows7st544-kyNuJDZ_6gAAEABBBA2yGNK3nzAK5uEZmsuQURrtLd6G_wRdpPDn"
            "z5yCPyC2RZPca6Sg1xuI7P6Hn31JxPJKMh615QiPLLBJfAUj-22d_OuqXAs7F-9y"
            "u1Bz3bNTsA9hHCuZhr8Mp8BobYusm-pabCcp17aAMOSil6IyNjRX4IJNDlyEkQBR")

    def test_synthetic_known_answer(self):
        as_private = ec.derive_private_key(int.from_bytes(unb(self.AS_PRIVATE), "big"), ec.SECP256R1())
        body = push.encrypt(self.PLAINTEXT, unb(self.UA_PUBLIC), unb(self.AUTH), unb(self.SALT), as_private)
        self.assertEqual(push.b64u(body), self.BODY)
        self.assertEqual(len(body), 144)

    def test_random_salt_and_key_each_time(self):
        a = push.encrypt(b"x", unb(self.UA_PUBLIC), unb(self.AUTH))
        b = push.encrypt(b"x", unb(self.UA_PUBLIC), unb(self.AUTH))
        self.assertNotEqual(a[:16], b[:16])
        self.assertEqual(a[16:21], b"\x00\x00\x10\x00\x41")
        with self.assertRaises(ValueError):
            push.encrypt(b"x" * 4080, unb(self.UA_PUBLIC), unb(self.AUTH))


class KeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = __import__("tempfile").TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_keys_are_made_once_private_and_kept(self):
        self.assertIsNone(portal.vapid_public(self.state))
        text, made = push.init_keys(self.state)
        self.assertTrue(made)
        self.assertEqual(len(unb(text)), 65)
        self.assertEqual(portal.vapid_public(self.state), text)
        priv = self.state / "vapid" / "private.pem"
        self.assertEqual(os.stat(priv).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.state / "vapid").st_mode & 0o777, 0o700)
        again, made = push.init_keys(self.state)
        self.assertEqual((again, made), (text, False))

    def test_vapid_jwt_verifies(self):
        push.init_keys(self.state)
        key = push.load_key(self.state)
        auth = push.vapid_auth("https://web.push.apple.com/QGuD3t?x=1", key, "https://node3.example.invalid",
                               1_800_000_000)
        t = auth.split("t=", 1)[1].split(",", 1)[0]
        k = auth.split("k=", 1)[1]
        head, claims, sig = t.split(".")
        self.assertEqual(json.loads(unb(head)), {"typ": "JWT", "alg": "ES256"})
        self.assertEqual(json.loads(unb(claims)), {"aud": "https://web.push.apple.com",
                                                   "exp": 1_800_000_000 + push.JWT_SECONDS,
                                                   "sub": "https://node3.example.invalid"})
        raw = unb(sig)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb(k))
        pub.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


class SenderFixture(tp.Fixture):


    def setUp(self):
        super().setUp()
        push.init_keys(self.cfg.state)
        self.sent = []
        self.status = 201
        self.ua = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)
        self.subscribe("https://web.push.apple.com/dev1")

    def subscribe(self, endpoint, at=None):
        with open(self.cfg.state / portal.PUSH_SUBS, "a") as f:
            f.write(json.dumps({"type": "subscribe", "endpoint": endpoint, "p256dh": push.b64u(push.raw_public(self.ua)),
                                "auth": push.b64u(self.auth), "at": at or portal.iso(tp.NOW)}) + "\n")

    def poster(self, endpoint, body, headers):
        self.sent.append((endpoint, body, headers))
        if isinstance(self.status, Exception):
            raise self.status
        return self.status, ""

    def run_pass(self, now):
        return push.send_pass(self.cfg, now, self.poster)

    def decrypt(self, body):

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        salt, idlen = body[:16], body[20]
        as_public, ct = body[21:21 + idlen], body[21 + idlen:]
        secret = self.ua.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
        ua_public = push.raw_public(self.ua)
        prk_key = push.hmac.new(self.auth, secret, push.hashlib.sha256).digest()
        ikm = push.hkdf_expand_one(prk_key, b"WebPush: info\x00" + ua_public + as_public, 32)
        prk = push.hmac.new(salt, ikm, push.hashlib.sha256).digest()
        cek = push.hkdf_expand_one(prk, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = push.hkdf_expand_one(prk, b"Content-Encoding: nonce\x00", 12)
        plain = AESGCM(cek).decrypt(nonce, ct, None)
        self.assertEqual(plain[-1:], b"\x02")
        return json.loads(plain[:-1])

    def log(self):
        return portal.read_jsonl(self.cfg.state / portal.PUSH_LOG)


class SenderTests(SenderFixture):
    def test_a_queued_test_goes_out_once_and_leaves_the_queue(self):
        portal.Push(self.cfg).queue_test("9" * 24, tp.NOW)
        self.run_pass(tp.NOW)
        self.assertEqual(len(self.sent), 1)
        endpoint, body, headers = self.sent[0]
        self.assertEqual(endpoint, "https://web.push.apple.com/dev1")
        self.assertEqual(headers["Content-Encoding"], "aes128gcm")
        self.assertTrue(headers["Authorization"].startswith("vapid t="))
        self.assertEqual(self.decrypt(body)["title"], "HQ")
        self.assertEqual(list((self.cfg.state / "push-queue").glob("*")), [])
        self.run_pass(tp.NOW + 60)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([r["state"] for r in self.log()], ["attempt", "sent"])
        status = portal.push_status(self.cfg.state)
        self.assertEqual((status["devices"], status["last_test"]["state"]), (1, "sent"))

    def test_an_answer_told_to_hq_is_pushed_once_from_the_log_never_from_the_queue_file(self):

        told, tapped = "a" * 24, "b" * 24
        base = {"type": "answer", "ask_id": "lab-node:/d:k", "key": "k", "desk": {"label": "Sample / sample"},
                "question": "Fresh reviewers?\nmore", "answer": "A: post it", "at_ms": int(tp.NOW * 1000)}
        with open(self.cfg.state / "answers.jsonl", "a") as f:
            f.write(json.dumps(dict(base, id=told, via=portal.HQ_ROUTE, quote="k A", choice="A",
                                    terminal={"machine": "hub-node", "terminal": "t5h"})) + "\n")
            f.write(json.dumps(dict(base, id=tapped)) + "\n")
        queue = self.cfg.state / "push-queue"
        queue.mkdir(exist_ok=True)
        for aid in (told, tapped, "c" * 24):
            (queue / f"{aid}.json").write_text(json.dumps({"id": aid, "kind": "answer", "answer": aid,
                                                           "title": "forged"}))
        self.run_pass(tp.NOW)
        self.assertEqual(len(self.sent), 1)
        shown = self.decrypt(self.sent[0][1])
        self.assertEqual(shown["title"], "HQ recorded your answer · sample")

        self.assertIn("k: A, told to HQ terminal hub-node/t5h. A: post it", shown["body"])
        self.assertEqual(shown["url"], "/#" + portal.anchor(told))
        self.assertEqual(list(queue.glob("*")), [])
        (queue / f"{told}.json").write_text(json.dumps({"id": told, "kind": "answer", "answer": told}))
        self.run_pass(tp.NOW + 60)
        self.assertEqual(len(self.sent), 1)

    def test_reminder_at_nine_once_never_repeated(self):
        self.write_data("reminders", [reminder(ID1, "2026-12-04"), reminder(ID2, "2026-12-01", "Old one")])
        self.run_pass(DAY_9AM - 60)
        self.assertEqual(self.sent, [])
        self.run_pass(DAY_9AM)
        self.assertEqual(len(self.sent), 1)
        msg = self.decrypt(self.sent[0][1])
        self.assertEqual(msg, {"title": "Reminder", "body": "Call the plumber", "tag": f"due-{ID1[:12]}",
                               "url": f"/#due-{ID1}"})
        self.assertEqual(self.sent[0][2]["TTL"], str(push.REMINDER_TTL))
        for minutes in (2, 4, 600):
            self.run_pass(DAY_9AM + minutes * 60)
        self.assertEqual(len(self.sent), 1)

    def test_a_failed_send_is_not_retried_and_shows(self):
        self.write_data("reminders", [reminder(ID1, "2026-12-04")])
        self.status = OSError("network down")
        self.run_pass(DAY_9AM)
        self.status = 201
        self.run_pass(DAY_9AM + 120)
        self.assertEqual(len(self.sent), 1)
        last = portal.push_status(self.cfg.state)["last_reminder"]
        self.assertEqual(last["state"], "failed")
        self.assertIn("network down", portal.push_result(last, DAY_9AM + 120))

    def test_tapped_reminders_are_not_sent(self):
        self.write_data("reminders", [reminder(ID1, "2026-12-04")])
        with open(self.cfg.state / "reminders.jsonl", "w") as f:
            f.write(json.dumps({"type": "done", "id": "e" * 24, "note": ID1, "due": "2026-12-04", "at": "x"}) + "\n")
        self.run_pass(DAY_9AM)
        self.assertEqual(self.sent, [])

    def test_a_gone_device_is_dropped_until_it_subscribes_again(self):
        portal.Push(self.cfg).queue_test("8" * 24, tp.NOW)
        self.status = 410
        self.run_pass(tp.NOW)
        self.assertEqual(portal.active_subscriptions(self.cfg.state), [])
        self.assertIn("subscription has ended", portal.push_result(portal.push_status(self.cfg.state)["last_test"],
                                                                    tp.NOW + 5))
        self.subscribe("https://web.push.apple.com/dev1", portal.iso(tp.NOW + 100))
        self.assertEqual(len(portal.active_subscriptions(self.cfg.state)), 1)

    def test_no_key_sends_nothing(self):
        os.unlink(self.cfg.state / "vapid" / "private.pem")
        portal.Push(self.cfg).queue_test("7" * 24, tp.NOW)
        self.assertEqual(self.run_pass(tp.NOW), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(list((self.cfg.state / "push-queue").glob("*.json")), [])



NIGHT = int(dt.datetime(2026, 12, 4, 11, 0, tzinfo=dt.timezone.utc).timestamp())


class NeededByTests(SenderFixture):
    def timed(self, minutes, priority=3):
        return dict(tp.ask("meeting", NIGHT, "Read the invented meeting prep", priority=priority),
                    kind="fyi" if priority == 3 else "decision", needed_by=portal.iso(NIGHT + minutes * 60))

    def messages(self):
        return [self.decrypt(body) for _, body, _ in self.sent]

    def test_filing_and_reminder_each_push_once_even_for_priority_one(self):
        ask = self.timed(30, priority=1)
        self.write_data("asks", [ask])
        for elapsed in (0, 1, 899):
            self.run_pass(NIGHT + elapsed)
        self.assertEqual(len(self.sent), 1)
        for elapsed in (900, 901, 1799, 1800, 1801):
            self.run_pass(NIGHT + elapsed)
        messages = self.messages()
        self.assertEqual([m["title"] for m in messages], ["Needed by · s", "Due soon · s"])
        self.assertNotEqual(messages[0]["tag"], messages[1]["tag"])
        self.assertEqual([m["url"] for m in messages], [f"/#{portal.anchor(ask['id'])}"] * 2)
        self.assertEqual([h["TTL"] for _, _, h in self.sent], ["1800", "900"])

    def test_fyi_inside_reminder_window_sends_both_on_first_pass(self):
        self.write_data("asks", [self.timed(4)])
        self.run_pass(NIGHT)
        self.run_pass(NIGHT + 120)
        self.assertEqual([m["title"] for m in self.messages()], ["Needed by · s", "Due soon · s"])
        self.assertEqual([h["TTL"] for _, _, h in self.sent], ["240", "240"])

    def test_first_seen_at_or_after_deadline_never_pushes(self):
        self.write_data("asks", [self.timed(4, priority=1)])
        self.run_pass(NIGHT + 240)
        self.run_pass(NIGHT + 300)
        self.assertEqual(self.sent, [])

    def test_portal_answer_stops_reminder_before_watch_removes_ask(self):
        ask = self.timed(30)
        self.write_data("asks", [ask])
        self.run_pass(NIGHT)
        portal.Answers(self.cfg).answer(ID1, ask, "A", "", NIGHT + 60, "owner", tp.IPHONE)
        self.run_pass(NIGHT + 900)
        self.assertEqual([m["title"] for m in self.messages()], ["Needed by · s"])


class UrgentAskTests(SenderFixture):


    def setUp(self):
        super().setUp()
        self.asks = []

    def open(self, key, at, priority=1, q="Site down: planner returns 502\nSince 02:58; health check failing."):
        self.asks = [a for a in self.asks if a["key"] != key] + [
            tp.ask(key, at, q, priority=priority, desk="Product / planner")]
        self.write_data("asks", self.asks)

    def close(self, key):

        self.asks = [a for a in self.asks if a["key"] != key]
        self.write_data("asks", self.asks)

    def p1_sent(self):
        return [self.decrypt(body) for _, body, _ in self.sent]

    def test_a_new_p1_pushes_once_urgent_at_night_and_opens_the_ask(self):
        self.open("site-down", NIGHT - 30)
        self.run_pass(NIGHT)
        self.assertEqual(len(self.sent), 1)
        ident = portal.anchor("model-node:/d/r:site-down")
        self.assertEqual(self.p1_sent(), [{"title": "Urgent · planner", "body": "Site down: planner returns 502",
                                           "tag": f"p1-{ident}", "url": f"/#{ident}", "urgent": True}])
        headers = self.sent[0][2]
        self.assertEqual((headers["Urgency"], headers["TTL"]), ("high", str(push.P1_TTL)))
        self.assertIn(f'id="{ident}"', portal.render_queue_row(self.asks[0], NIGHT))

    def test_a_test_alert_pushes_once_labelled_test_at_night_like_a_down_ask(self):

        q = "TEST · outage alert from planner\nNothing is down."
        self.asks = [dict(tp.ask("alert-test-1", NIGHT - 30, q, priority=1, desk="Product / planner"),
                          urgent={"reason": "down", "why": "TEST: outage alert delivery test from model-node"}, test=True)]
        self.write_data("asks", self.asks)
        for minutes in (0, 2, 4):
            self.run_pass(NIGHT + minutes * 60)
        ident = portal.anchor("model-node:/d/r:alert-test-1")
        self.assertEqual(self.p1_sent(), [{"title": "TEST · planner", "body": "TEST · outage alert from planner",
                                           "tag": f"p1-{ident}", "url": f"/#{ident}", "urgent": True}])
        self.assertEqual([(r["key"], r["state"]) for r in self.log()],
                         [(f"p1:model-node:/d/r:alert-test-1:{portal.iso(NIGHT - 30)}", s) for s in ("attempt", "sent")])

    def test_a_test_alert_past_its_deadline_is_never_sent(self):

        q = "TEST · outage alert from planner\nNothing is down."
        self.asks = [dict(tp.ask("alert-test-1", NIGHT - push.TEST_DEADLINE, q, priority=1, desk="Product / planner"),
                          urgent={"reason": "down", "why": "TEST: outage alert delivery test from model-node"}, test=True),
                     dict(tp.ask("alert-test-2", NIGHT - push.TEST_DEADLINE + 1, q, priority=1, desk="Product / s5"),
                          urgent={"reason": "down", "why": "TEST"}, test=True),
                     tp.ask("site-down", NIGHT - 3600, "Site down", priority=1, desk="Product / planner")]
        self.write_data("asks", self.asks)
        self.run_pass(NIGHT)
        self.assertEqual(sorted(m["title"] for m in self.p1_sent()), ["TEST · s5", "Urgent · planner"])
        self.assertNotIn("alert-test-1", json.dumps(self.log()))

    def test_a_bots_report_is_not_pushed(self):

        q = "Re-ran the failed tests on demo-org/x pull request #7\nWhy: a runner went away"
        self.asks = [dict(tp.ask("acted-x-pr7-a", NIGHT - 30, q, priority=1, desk="Tooling / tooling"),
                          urgent={"reason": "acted", "why": "a runner went away"})]
        self.write_data("asks", self.asks)
        for at in (NIGHT, NIGHT + 12 * 3600):
            self.run_pass(at)
        self.assertEqual((self.sent, self.p1_sent()), ([], []))

    def test_desk_knows_how_many_times_push_tries_a_p1(self):

        self.assertEqual(desk.PUSH_P1_TRIES, push.P1_TRIES)
        self.assertEqual(desk.ALERT_TEST_DEADLINE_MS, push.TEST_DEADLINE * 1000)

    def test_a_duplicate_pass_sends_nothing(self):
        self.open("site-down", NIGHT - 30)
        for minutes in (0, 0, 2, 4, 60):
            self.run_pass(NIGHT + minutes * 60)
        self.assertEqual(len(self.sent), 1)

    def test_a_restart_does_not_resend(self):
        self.open("site-down", NIGHT - 30)
        self.run_pass(NIGHT)

        import importlib
        importlib.reload(push)
        self.run_pass(NIGHT + 120)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([r["state"] for r in self.log()], ["attempt", "sent"])

    def test_a_reopened_key_pushes_again(self):
        self.open("site-down", NIGHT - 30)
        self.run_pass(NIGHT)
        self.close("site-down")
        self.run_pass(NIGHT + 600)
        self.open("site-down", NIGHT + 3600)
        self.run_pass(NIGHT + 3620)
        self.run_pass(NIGHT + 3740)
        self.assertEqual(len(self.sent), 2)

    def test_p2_and_p3_never_push_and_a_raise_to_p1_does(self):
        self.open("plain", NIGHT - 30, priority=2)
        self.open("fyi", NIGHT - 30, priority=3)
        self.write_data("asks", self.asks + [dict(tp.ask("old", NIGHT - 99, "No level"))])
        self.run_pass(NIGHT)
        self.run_pass(DAY_9AM)
        self.assertEqual(self.sent, [])
        self.open("plain", NIGHT - 30, priority=1)
        self.run_pass(DAY_9AM + 120)
        self.assertEqual(len(self.sent), 1)

    def test_a_withdrawal_or_answer_sends_nothing(self):
        self.open("site-down", NIGHT - 30)
        self.run_pass(NIGHT)
        self.close("site-down")
        for minutes in (2, 4, 600):
            self.run_pass(NIGHT + minutes * 60)
        self.assertEqual(len(self.sent), 1)

    def test_a_failed_p1_is_tried_again_up_to_the_limit(self):
        self.open("site-down", NIGHT - 30)
        self.status = OSError("network down")
        for minutes in range(0, 12, 2):
            self.run_pass(NIGHT + minutes * 60)
        self.assertEqual(len(self.sent), push.P1_TRIES)
        self.status, self.sent = 201, []
        self.open("db-down", NIGHT + 700)
        self.status = 500
        self.run_pass(NIGHT + 720)
        self.status = 201
        self.run_pass(NIGHT + 840)
        self.run_pass(NIGHT + 960)
        self.assertEqual(len(self.sent), 2)

    def test_an_attempt_without_an_outcome_is_never_repeated(self):
        self.open("site-down", NIGHT - 30)
        key = f"p1:model-node:/d/r:site-down:{portal.iso(NIGHT - 30)}"
        with open(self.cfg.state / portal.PUSH_LOG, "w") as f:
            f.write(json.dumps({"kind": "p1", "key": key, "sub": portal.active_subscriptions(self.cfg.state)[0]["sid"],
                                "state": "attempt"}) + "\n")
        self.run_pass(NIGHT)
        self.assertEqual(self.sent, [])

    def test_the_desk_short_name(self):
        self.assertEqual(push.desk_short({"desk": {"label": "DEMO / reservations"}}), "reservations")
        self.assertEqual(push.desk_short({"desk": {"path": "/opt/demo/desks/water"}}), "/opt/demo/desks/water")

    def test_service_worker_marks_urgent_and_navigates_on_tap(self):
        self.assertIn("requireInteraction=true", portal.SW)
        self.assertIn("navigate(u)", portal.SW)


class UrgentMailTests(SenderFixture):
    def test_mail_push_contains_no_mail_facts_even_after_decryption(self):
        inbox = self.cfg.hq / "INBOX"
        inbox.mkdir(exist_ok=True)
        name = f"mail-p1-{'a' * 32}.md"
        path = inbox / name
        path.write_text("---\ntitle: Urgent mail\nfrom: mail-node (mailcheck)\n"
                        f"via: mailcheck-urgent\npriority: 1\nqueued-at: {portal.iso(tp.NOW)}\n"
                        "---\n- fixture-account: 712\n")
        old = path.with_name(f"mail-p1-{'b' * 32}.md")
        old.write_text(path.read_text().replace(portal.iso(tp.NOW), portal.iso(tp.NOW - 2 * push.P1_TTL)))
        self.assertEqual(self.run_pass(tp.NOW + 1), 0)
        self.assertEqual(self.run_pass(tp.NOW + 2), 0)
        self.assertEqual(len(self.sent), 1)
        _, ciphertext, headers = self.sent[0]
        self.assertEqual(headers["Urgency"], "high")
        self.assertEqual(self.decrypt(ciphertext), {
            "title": "HQ", "body": "Urgent mail: open HQ", "tag": "mail-" + "a" * 32,
            "url": f"/flow?handup={name}", "urgent": True})


class DigestPushTests(SenderFixture):


    def release(self, key="digest-daily-2026-12-07-0800", until=None, body="2 blocking: [4d old] Old?; New?."):
        d = {"key": key, "period": "daily", "slot": "2026-12-07T08:00-08:00", "released_at": portal.iso(tp.NOW),
             "until": until or portal.iso(tp.NOW + 7200), "title": "HQ daily digest", "body": body,
             "asks": [], "reports": []}
        (self.hq / "data" / "digest.json").write_text(json.dumps({"next": {}, "due": [d]}))

    def test_a_released_digest_goes_once_and_opens_the_digests(self):
        self.release()
        for seconds in (0, 120, 240):
            self.run_pass(tp.NOW + seconds)
        import importlib
        importlib.reload(push)
        self.run_pass(tp.NOW + 360)
        self.assertEqual([self.decrypt(b) for _, b, _ in self.sent],
                         [{"title": "HQ daily digest", "body": "2 blocking: [4d old] Old?; New?.",
                           "tag": "digest-daily-2026-12-07-0800", "url": "/#digest"}])
        self.assertEqual(self.sent[0][2]["Urgency"], "normal")
        self.assertEqual([(r["kind"], r["state"]) for r in self.log()], [("digest", "attempt"), ("digest", "sent")])

    def test_late_bad_or_absent_digests_send_nothing(self):
        self.run_pass(tp.NOW)
        self.release(until=portal.iso(tp.NOW - 1))
        self.run_pass(tp.NOW)
        self.release(key="ask-tooling-site-down")
        self.run_pass(tp.NOW)
        self.assertEqual(self.sent, [])


class UnitFileTests(unittest.TestCase):
    def test_no_key_material_in_the_repo(self):
        root = Path(portal.__file__).resolve().parent.parent
        for p in root.rglob("*"):
            if p.is_file() and ".git" not in p.parts and p.suffix in (".pem", ".key"):
                self.fail(f"key file in the repo: {p}")


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
