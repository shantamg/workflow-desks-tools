# Review source
'test voice review'
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice_review import ASK, ASKS, CLIPPED, App, FakeProvider, Review
from voice_relay import PORTAL_TOKEN, credential, make_listener, portal_token

TOKEN = "ab" * 32


class ReviewBrowserScriptTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_microphone_and_speech_take_turns(self):
        here = Path(__file__).resolve().parent
        subprocess.run(["node", str(here / "voice_review_harness.js"),
                        str(here.parent / "voice-review.js")], check=True, timeout=30)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakeProvider()
        self.review = Review(lambda: self.provider)

    def listen(self):
        return self.review.listen()

    def turn(self, transcript, final=True):
        self.provider.events.append((transcript, final))
        return self.review.exchange(b"", False)

    def propose(self):
        self.listen()
        return self.turn("Tuesday")

    def test_partial_and_final_never_write(self):
        self.listen()
        self.assertEqual(self.turn("Tuesday", False)["partial"], "Tuesday")
        self.assertEqual(self.turn("Tuesday")["state"], "readback")
        self.assertEqual(self.review.writes, [])

    def test_ambiguous_answer_follows_up(self):
        self.listen()
        self.assertEqual(self.turn("maybe")["state"], "followup")
        self.assertEqual(self.review.writes, [])

    def test_initial_confirm_does_not_write(self):
        self.listen()
        self.turn("confirm")
        self.assertEqual(self.review.writes, [])

    def test_confirm_before_readback_does_not_write(self):
        self.propose()
        with self.assertRaises(ValueError):
            self.review.exchange(b"", True)
        self.assertEqual(self.review.writes, [])

    def test_receipt_is_bound_and_retries_do_not_write(self):
        proposal = self.propose()["proposal"]
        with self.assertRaises(ValueError):
            self.review.listen({**proposal, "version": ASK.version + 1})
        with self.assertRaises(ValueError):
            Review(FakeProvider).listen(proposal)
        self.review.listen(proposal)
        receipt = self.turn("confirm")
        self.assertIsNone(receipt["mock"])
        with self.assertRaisesRegex(ValueError, "Not listening"):
            self.review.exchange(b"", True)
        with self.assertRaises(ValueError):
            self.review.listen(proposal)
        self.assertEqual(self.review.writes, [("Tuesday", ASK.id, ASK.version)])
        self.listen()
        self.review.listen(self.turn("afternoon")["proposal"])
        done = self.turn("confirm")
        self.assertEqual(done["mock"], "Tuesday, Afternoon")
        self.assertEqual(self.review.exchange(b"", True), {**done, "say": ""})
        self.assertEqual(self.review.listen(), {**done, "say": ""})
        self.assertEqual(self.review.writes, [("Tuesday", ASK.id, ASK.version),
                                              ("Afternoon", ASKS[1].id, ASKS[1].version)])

    def test_two_asks_in_a_row_with_spoken_receipts(self):
        first = self.propose()
        self.assertEqual(first["ask"], ASKS[0].text)
        self.review.listen(first["proposal"])
        receipt = self.turn("Confirm.")
        self.assertEqual(receipt["state"], "idle")
        self.assertEqual(receipt["say"], "Practice receipt: Tuesday, not saved anywhere. "
                                         "Next practice ask. " + ASKS[1].text)
        self.assertEqual(receipt["ask"], ASKS[1].text)
        self.listen()
        self.assertEqual(self.turn("Tuesday")["say"], ASKS[1].followup, "the second ask has its own choices")
        self.listen()
        second = self.turn("in the morning please")
        self.assertEqual((second["proposal"]["ask"], second["say"]),
                         (ASKS[1].id, "My proposed answer is Morning. Is that right?"))
        with self.assertRaises(ValueError):
            self.review.listen(first["proposal"])
        self.review.listen(second["proposal"])
        done = self.turn("confirm")
        self.assertEqual((done["state"], done["mock"]), ("written", "Tuesday, Morning"))
        self.assertEqual(done["say"], "Practice receipt: Morning, not saved anywhere. Both practice asks are done.")

    def test_clipped_confirm_does_not_write(self):
        self.review.listen(self.propose()["proposal"])
        padded = "Confirm" + " " * CLIPPED
        self.assertEqual(padded.strip().lower(), "confirm")
        result = self.turn(padded)
        self.assertEqual((result["state"], result["proposal"], self.review.writes), ("followup", None, []))

    def test_clipped_answer_is_asked_again(self):
        self.listen()
        clipped = self.turn("Tuesday " + "and some more words " * 30)
        self.assertGreaterEqual(len("Tuesday " + "and some more words " * 30), CLIPPED)
        self.assertEqual((clipped["state"], clipped["proposal"]), ("followup", None))
        self.assertTrue(clipped["say"].startswith("I may have missed the end of that."))

    def test_interrupt_requires_readback_of_new_proposal(self):
        old = self.propose()["proposal"]
        self.review.listen(interrupt=True)
        new = self.turn("Wednesday")["proposal"]
        self.assertNotEqual(new, old)
        with self.assertRaises(ValueError):
            self.review.listen(old)
        self.assertEqual(self.review.writes, [])

    def test_disconnect_requires_fresh_proposal(self):
        old = self.propose()["proposal"]
        self.review.listen(old)
        self.review.stop()
        self.assertTrue(self.provider.closed)
        with self.assertRaises(ValueError):
            self.review.listen(old)
        self.listen()
        self.turn("confirm")
        self.assertEqual(self.review.writes, [])


class ReviewPauseTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        self.now = 0
        clock = self.enterContext(patch("voice_review.time"))
        clock.monotonic.side_effect = lambda: self.now
        self.providers = []

        def open_provider():
            provider = FakeProvider()
            self.providers.append(provider)
            return provider

        self.app = App(None, None, open_provider=open_provider)

    def prompt(self, answer):
        import json

        self.app.request("page", "start", b"", None)
        turn = self.app.request("page", "listen", b"{}", None)
        self.providers[-1].events.append((answer, True))
        prompt = self.app.request("page", "send", b"", turn["epoch"])
        return json.dumps({"proposal": prompt["proposal"]}).encode()

    def test_prompt_survives_a_pause_before_the_next_turn(self):
        for elapsed in (25, 180):
            for answer in ("Tuesday", "maybe"):
                with self.subTest(elapsed=elapsed, answer=answer):
                    control = self.prompt(answer)
                    before = len(self.providers)
                    self.now += elapsed
                    self.app.request("page", "prepare", control, None)
                    self.assertEqual(len(self.providers), before)
                    result = self.app.request("page", "listen", control, None)
                    self.assertEqual(result["state"],
                                     "confirming" if answer == "Tuesday" else "answering")

    def test_expired_prompt_cannot_prepare_or_open_a_stream(self):
        for answer in ("Tuesday", "maybe"):
            with self.subTest(answer=answer):
                control = self.prompt(answer)
                before = len(self.providers)
                self.now += 601
                for action in ("prepare", "listen"):
                    with self.assertRaisesRegex(ValueError, "voice review expired"):
                        self.app.request("page", action, control, None)
                self.assertEqual(len(self.providers), before)

    def test_a_new_start_mid_sequence_begins_at_the_first_ask(self):
        import json

        control = self.prompt("Tuesday")
        turn = self.app.request("page", "listen", control, None)
        self.providers[-1].events.append(("confirm", True))
        self.assertIn("Next practice ask", self.app.request("page", "send", b"", turn["epoch"])["say"])
        restarted = self.app.request("page", "start", b"", None)
        self.assertEqual((restarted["ask"], restarted["mock"]), (ASKS[0].text, None))
        self.assertEqual(self.app.review.writes, [])
        with self.assertRaises(ValueError):
            self.app.request("page", "listen", json.dumps({"proposal": json.loads(control)["proposal"]}), None)

    def test_stream_still_has_a_short_idle_timeout(self):
        self.app.request("page", "start", b"", None)
        turn = self.app.request("page", "listen", b"{}", None)
        self.now += 25
        with self.assertRaisesRegex(ValueError, "voice review expired"):
            self.app.request("page", "send", b"", turn["epoch"])
        self.assertTrue(self.providers[-1].closed)


class RelayTests(unittest.TestCase):
    def test_missing_key_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "credential is not installed"):
            credential({})

    def test_portal_token_is_the_hex_of_32_bytes_or_nothing(self):
        directory = Path(tempfile.mkdtemp())
        env = {"CREDENTIALS_DIRECTORY": str(directory)}
        self.assertIsNone(portal_token({}))
        self.assertIsNone(portal_token(env))
        (directory / PORTAL_TOKEN).write_bytes(b"")
        self.assertIsNone(portal_token(env))
        (directory / PORTAL_TOKEN).write_bytes(bytes(range(31)))
        self.assertIsNone(portal_token(env))
        (directory / PORTAL_TOKEN).write_bytes(bytes(range(32)))
        self.assertEqual(portal_token(env), bytes(range(32)).hex())

    def test_secret_appears_whole_or_not_at_all(self):

        import test_portal as tp
        from unittest.mock import patch

        state = Path(tempfile.mkdtemp())
        seen = []
        real_link = os.link

        def link(src, dst):
            seen.append((Path(dst).exists(), len(Path(src).read_bytes()),
                         stat.S_IMODE(Path(src).stat().st_mode)))
            return real_link(src, dst)

        with patch.object(tp.portal.os, "link", link):
            key = tp.portal.load_secret(state, "voice-relay.token")
        self.assertEqual(seen, [(False, 32, 0o600)])
        self.assertEqual((state / "voice-relay.token").read_bytes(), key)
        self.assertEqual(tp.portal.load_secret(state, "voice-relay.token"), key)
        self.assertEqual([f.name for f in state.iterdir()], ["voice-relay.token"])

        other = Path(tempfile.mkdtemp())

        def lose_the_race(src, dst):
            Path(dst).write_bytes(b"x" * 32)
            return real_link(src, dst)

        with patch.object(tp.portal.os, "link", lose_the_race):
            self.assertEqual(tp.portal.load_secret(other, "voice-relay.token"), b"x" * 32)
        self.assertEqual([f.name for f in other.iterdir()], ["voice-relay.token"])

    def test_socket_is_private(self):
        path = Path(tempfile.mkdtemp()) / "relay.sock"
        with make_listener(path) as server:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.stat().st_uid, os.getuid())


class PortalReviewTests(unittest.TestCase):
    def setUp(self):
        import test_portal as tp
        import threading

        self.tp = tp
        root = Path(tempfile.mkdtemp())
        cfg = tp.portal.Config({**tp.CFG, "voice_review": True}, root / "hq", root / "state")
        cfg.hq.mkdir()
        (cfg.hq / "INBOX").mkdir()
        self.socket = root / "portal.sock"
        self.server = tp.portal.make_server(cfg, socket_path=str(self.socket))
        self.portal = tp.portal.Handler.portal
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.portal.watcher.stop)
        self.addCleanup(self.portal.flow_watcher.stop)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01},
                         daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.provider = FakeProvider()
        self.relay_open = self.portal.voice_review.open_provider
        self.portal.voice_review.open_provider = lambda: self.provider
        code, page = self.request("GET", "/voice-review")
        self.assertEqual(code, 200)
        self.token = page.split('data-token="')[1].split('"')[0]

    def request(self, method, path, data=None, *, ip=None, **headers):
        conn = self.tp.UnixConnection(str(self.socket))
        try:
            conn.request(method, path, data, self.tp.owner(ip or self.tp.IPHONE, **headers))
            response = conn.getresponse()
            return response.status, response.read().decode()
        finally:
            conn.close()

    def post(self, action, data=b"", *, epoch=None, ip=None, origin=None):
        import json

        headers = {"Origin": origin or self.tp.ORIGIN, "X-Voice-Review": self.token}
        if epoch:
            headers["X-Voice-Epoch"] = epoch
        code, body = self.request("POST", "/voice-review/" + action, data, ip=ip, **headers)
        return code, json.loads(body) if code in (200, 409) else body

    def test_auth_scope_binding_and_pcm_only(self):
        import json

        self.assertEqual(self.post("start", origin="https://foreign.test")[0], 403)
        self.assertEqual(self.post("start")[0], 200)
        _, listen = self.post("listen", b"{}")
        epoch = listen["epoch"]
        self.assertEqual(self.post("audio", b"\0\0", epoch=epoch, ip=self.tp.MAC)[0], 409)
        self.assertEqual(self.post("audio", b"\0\0", epoch="stale")[0], 409)
        self.provider.events.append(("Tuesday", True))
        _, readback = self.post("audio", b"\0\0", epoch=epoch)
        self.assertEqual(self.provider.audio, [(b"\0\0", False)])
        self.assertEqual(readback["state"], "readback")
        self.assertIsNone(readback["mock"])
        self.assertEqual(self.post("send", epoch=epoch)[0], 409)
        self.assertEqual(self.post("listen", json.dumps({"proposal": {
            **readback["proposal"], "ask": "forged"}}))[0], 409)
        _, armed = self.post("listen", json.dumps({"proposal": readback["proposal"]}))
        self.assertEqual(self.post("audio", b"confirm!", epoch=epoch)[0], 409)
        self.assertIsNone(self.post("send", epoch=armed["epoch"])[1]["mock"])
        self.provider.events.append(("confirm", True))
        _, receipt = self.post("audio", b"\0\0", epoch=armed["epoch"])
        self.assertIsNone(receipt["mock"])
        self.assertIn("Next practice ask", receipt["say"])
        self.assertEqual(self.post("send", epoch=armed["epoch"])[0], 409)
        _, turn = self.post("listen", b"{}")
        self.provider.events.append(("afternoon", True))
        _, readback = self.post("audio", b"\0\0", epoch=turn["epoch"])
        _, armed = self.post("listen", json.dumps({"proposal": readback["proposal"]}))
        self.provider.events.append(("confirm", True))
        _, saved = self.post("audio", b"\0\0", epoch=armed["epoch"])
        self.assertEqual(saved["mock"], "Tuesday, Afternoon")
        self.assertEqual(self.post("send", epoch=armed["epoch"])[1], {**saved, "say": ""})
        self.assertEqual(self.post("start")[1]["mock"], saved["mock"], "a retried Start reads the receipt")
        self.assertEqual(self.portal.voice_review.review.writes, [("Tuesday", ASK.id, ASK.version),
                                                                 ("Afternoon", ASKS[1].id, ASKS[1].version)])
        self.assertEqual(list((self.portal.cfg.hq / "INBOX").iterdir()), [])

    def test_expired_page_token_has_a_reload_message(self):
        import time

        portal = self.tp.portal
        self.token = portal.issue_token(self.portal.key, time.time() - portal.TOKEN_TTL - 60)
        code, response = self.post("start")
        self.assertEqual(code, 403)
        self.assertIn("Reload it to begin again", response)

    def test_relay_token_is_private_and_sent_by_the_portal(self):

        from unittest.mock import ANY, patch

        path = self.portal.cfg.state / "voice-relay.token"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        loaded = Path(tempfile.mkdtemp())
        (loaded / PORTAL_TOKEN).write_bytes(path.read_bytes())
        token = portal_token({"CREDENTIALS_DIRECTORY": str(loaded)})
        self.assertIsNotNone(token)
        with patch.object(self.tp.portal.voice_review, "RelayProvider") as relay:
            self.relay_open()
        relay.assert_called_once_with(ANY, token)

    def test_disabled_route_and_unauthorized_page(self):
        self.assertEqual(self.request("GET", "/voice-review", ip=self.tp.BOT)[0], 403)
        self.portal.voice_review = None
        self.assertEqual(self.request("GET", "/voice-review")[0], 404)
        self.assertEqual(self.post("start")[0], 404)


class RelayWireTests(unittest.TestCase):
    def test_missing_credential_does_not_connect(self):
        import threading
        from voice_review import RelayProvider

        path = Path(tempfile.mkdtemp()) / "relay.sock"
        called = []
        with make_listener(path, connect=called.append, token=TOKEN) as server:
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            try:
                with self.assertRaisesRegex(ValueError, "credential is installed"):
                    RelayProvider(path, TOKEN)
            finally:
                worker.join(7)
        self.assertEqual(called, [])

    def test_relay_sends_audio_and_fixed_endpoint_only(self):
        import threading
        from unittest.mock import Mock, call, patch
        from voice_review import RelayProvider

        path = Path(tempfile.mkdtemp()) / "relay.sock"
        vendor = Mock()
        vendor.recv.return_value = '{"type":"Begin"}'
        vendor.sock.pending.return_value = False
        key = "FakeCredentialForRelayOnly"
        connect = Mock(return_value=vendor)
        with make_listener(path, key, connect, token=TOKEN) as server:
            with patch("voice_relay.select.select", return_value=([], [], [])):
                worker = threading.Thread(target=server.handle_request)
                worker.start()
                provider = RelayProvider(path, TOKEN)
                try:
                    self.assertEqual(provider.exchange(b"\0\0", False), [])
                    self.assertEqual(provider.exchange(b"", True), [])
                finally:
                    provider.close()
                    worker.join(7)
        connect.assert_called_once_with(key)
        vendor.send_binary.assert_called_once_with(b"\0\0")
        self.assertEqual(vendor.send.call_args_list, [call('{"type":"ForceEndpoint"}'),
                                                     call('{"type":"Terminate"}')])
        vendor.shutdown.assert_called_once()

    def test_vendor_failure_does_not_echo_credential(self):
        import socket
        import threading

        path = Path(tempfile.mkdtemp()) / "relay.sock"
        key = "FakeCredentialMustNotBeReflected"

        def fail(secret):
            raise OSError("Vendor error containing " + secret)

        with make_listener(path, key, fail, token=TOKEN) as server, socket.socket(
                socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            peer.settimeout(3)
            peer.connect(str(path))
            peer.sendall(b"S" + TOKEN.encode())
            payload = peer.recv(4096)
            worker.join(3)
        self.assertIn(b"Voice relay disconnected", payload)
        self.assertNotIn(key.encode(), payload)

    def test_open_without_the_portal_token_is_refused(self):

        import socket
        import threading
        from unittest.mock import Mock, patch
        from voice_review import RelayProvider

        hellos = [b"S", b"S" + b"cd" * 32, b"S" + TOKEN.encode()[:-1], b"S" + TOKEN.encode() + b"0",
                  b"A" + TOKEN.encode(), TOKEN.encode()]
        for server_token, hello in [(TOKEN, h) for h in hellos] + [(None, b"S"), (None, b"SNone")]:
            with self.subTest(server_token=server_token, hello=hello):
                path = Path(tempfile.mkdtemp()) / "relay.sock"
                connect = Mock()
                with make_listener(path, "FakeVendorKey", connect, token=server_token) as server, \
                        socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                    worker = threading.Thread(target=server.handle_request)
                    worker.start()
                    peer.settimeout(3)
                    peer.connect(str(path))
                    peer.sendall(hello)
                    self.assertEqual(peer.recv(4096), b"", "refused with no reply")
                    worker.join(3)
                connect.assert_not_called()
        for close_write in (False, True):
            with self.subTest(close_write=close_write):
                path = Path(tempfile.mkdtemp()) / "relay.sock"
                connect = Mock()
                with patch("voice_relay.PEER_TIMEOUT", 0.2), \
                        make_listener(path, "FakeVendorKey", connect, token=TOKEN) as server, \
                        socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                    worker = threading.Thread(target=server.handle_request)
                    worker.start()
                    peer.settimeout(3)
                    peer.connect(str(path))
                    if close_write:
                        peer.shutdown(socket.SHUT_WR)
                    self.assertEqual(peer.recv(4096), b"", "no reply to a peer that never says hello")
                    worker.join(3)
                connect.assert_not_called()
        path = Path(tempfile.mkdtemp()) / "relay.sock"
        with make_listener(path, "FakeVendorKey", Mock(), token=TOKEN) as server:
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            try:
                with self.assertRaisesRegex(ValueError, "Voice relay unavailable"):
                    RelayProvider(path, "cd" * 32)
            finally:
                worker.join(7)

    def test_error_bearing_partial_cannot_publish_credential(self):
        self.reject_error_turn("InertCanarySecret", final=False)

    def test_error_bearing_final_cannot_confirm_proposal(self):
        self.reject_error_turn("confirm", final=True)

    def reject_error_turn(self, transcript, *, final):
        import json
        import threading
        from unittest.mock import Mock, patch
        from voice_review import RelayProvider

        path = Path(tempfile.mkdtemp()) / "relay.sock"
        key = "InertCanarySecret"

        def vendor_for(row):
            vendor = Mock()
            vendor.recv.side_effect = ['{"type":"Begin"}', json.dumps(row)]
            vendor.sock.pending.side_effect = [True, False]
            return vendor

        connect = Mock(side_effect=[
            vendor_for({"type": "Turn", "transcript": "Tuesday", "end_of_turn": True}),
            vendor_for({"type": "Turn", "transcript": transcript, "end_of_turn": final, "error": key}),
        ])
        with make_listener(path, key, connect, token=TOKEN) as server:
            worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            review = Review(lambda: RelayProvider(path, TOKEN))
            try:
                with patch("voice_relay.select.select", return_value=([], [], [])):
                    review.listen()
                    proposal = review.exchange(b"\0\0", False)["proposal"]
                    review.listen(proposal)
                    with self.assertRaisesRegex(ValueError, r"^Voice stream disconnected\."):
                        review.exchange(b"\0\0", False)
                    self.assertEqual(review.view()["partial"], "")
                    self.assertIsNone(review.view()["mock"])
            finally:
                review.stop()
                server.shutdown()
                worker.join()
