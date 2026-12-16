# Review source
'test meeting uploads'
import errno
import hashlib
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal)
import test_shortcut as ts  # noqa: E402
from test_voice import M4A  # noqa: E402
import voice
import voice_smoke

portal = tp.portal


def head(sock_path, url, length, ctype=None):

    raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    raw.settimeout(60)
    raw.connect(sock_path)
    headers = ts.sc(**{"Content-Length": str(length)}, **({"Content-Type": ctype} if ctype else {}))
    lines = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    raw.sendall(f"POST {url} HTTP/1.1\r\nHost: x\r\n{lines}\r\n".encode())
    return raw


def answer(raw):
    data = b""
    while chunk := raw.recv(65536):
        data += chunk
    raw.close()
    status_line, _, rest = data.partition(b"\r\n")
    return int(status_line.split()[1]), json.loads(rest.split(b"\r\n\r\n", 1)[1])


class StreamTests(ts.ShortcutFixture):

    def partials(self):
        return sorted(p.name for p in (self.cfg.state / "voice-queue").glob(".upload-*"))

    def test_a_meeting_over_the_old_25_mib_limit_is_saved_byte_for_byte(self):
        data = M4A + os.urandom(30 * 1048576)
        status, _, receipt = self.upload(data=data, speakers="2", title="Exampleuser, Morgan")
        self.assertEqual(status, 201, receipt)
        job = portal.read_voice_job(self.cfg.state, receipt["job"])
        saved = self.hq / "INBOX" / "attachments" / job["audio"]
        self.assertEqual(hashlib.sha256(saved.read_bytes()).hexdigest(), hashlib.sha256(data).hexdigest())
        self.assertEqual(os.stat(saved).st_mode & 0o777, 0o600)
        self.wait_unreserved()

    def test_multipart_is_parsed_right_whatever_the_chunk_size(self):
        audio = M4A + bytes(range(256)) * 40 + b"\r\n--not-the-boundary\r\n"
        note = "Exampleuser, Morgan: pricing"
        data, ctype = tp.multipart({"note": note}, [("audio", "meeting.m4a", "audio/mp4", audio)])
        for chunk in (1, 2, 7, 64, 4096):
            with self.subTest(chunk=chunk), mock.patch.object(portal, "CHUNK", chunk):
                status, _, receipt = self.upload(data, ts.sc(**{"Content-Type": ctype}))
                self.assertEqual(status, 201, receipt)
                job = portal.read_voice_job(self.cfg.state, receipt["job"])
                self.assertEqual(job["text"], note)
                self.assertEqual((self.hq / "INBOX" / "attachments" / job["audio"]).read_bytes(), audio)

    def test_a_note_over_16_kib_is_refused_while_streaming_and_nothing_kept(self):
        data, ctype = tp.multipart({"note": "x" * (portal.MAX_BODY + 1)}, [("audio", "m.m4a", "audio/mp4", M4A)])
        with mock.patch.object(portal, "CHUNK", 1000):
            self.assert_error(self.upload(data, ts.sc(**{"Content-Type": ctype})), 400, "bad_note")
        self.assert_nothing_written()
        self.wait_unreserved()

    def test_disconnect_mid_upload_leaves_nothing(self):
        for ctype in (None, "multipart/form-data; boundary=b0und"):
            with self.subTest(ctype=ctype):
                raw = head(self.sock, self.voice_url(), 50 * 1048576, ctype)
                start = b"--b0und\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"m.m4a\"\r\n\r\n" \
                    if ctype else b""
                raw.sendall(start + M4A + b"\x00" * (5 * 1048576))
                for _ in range(100):
                    if self.partials():
                        break
                    time.sleep(0.05)
                self.assertEqual(len(self.partials()), 1)
                raw.close()
                for _ in range(200):
                    if not self.partials() and portal.UPLOADING["bytes"] == 0:
                        break
                    time.sleep(0.05)
                self.assertEqual(self.partials(), [])
                self.assertEqual(portal.UPLOADING["bytes"], 0)
                self.assert_nothing_written()
        self.assertEqual(self.upload()[0], 201)

    def test_too_little_disk_is_507_no_space_before_reading(self):
        free = portal.DISK_FLOOR + len(M4A) - 1
        with mock.patch.object(portal, "free_bytes", lambda path: free):
            self.assert_error(self.upload(), 507, "no_space")
            self.assert_nothing_written()
        with mock.patch.object(portal, "free_bytes", lambda path: free + 1):
            self.assertEqual(self.upload()[0], 201)

    def test_uploads_in_progress_count_against_the_free_space(self):
        size = 4 * 1048576
        with mock.patch.object(portal, "free_bytes", lambda path: portal.DISK_FLOOR + size + size // 2):
            raw = head(self.sock, self.voice_url(), size)
            raw.sendall(M4A)
            for _ in range(100):
                if portal.UPLOADING["bytes"]:
                    break
                time.sleep(0.05)
            self.assertEqual(answer(head(self.sock, self.voice_url(), size + 1))[1]["error"], "no_space")
            raw.sendall(b"\x00" * (size - len(M4A)))
            self.assertEqual(answer(raw)[0], 201)
        self.wait_unreserved()

    def test_a_retry_needs_no_free_space(self):
        request = str(uuid.uuid4())
        first = self.upload(request=request)
        with mock.patch.object(portal, "free_bytes", lambda path: 0):
            again = self.upload(request=request)
        self.assertEqual((first[0], again[0], first[2]), (201, 200, again[2]))

    def test_a_known_request_id_is_200_before_any_length_or_form_check(self):

        request = str(uuid.uuid4())
        first = self.upload(request=request)
        bnd = "rb0und"
        audio_head = f'--{bnd}\r\nContent-Disposition: form-data; name="audio"; filename="m.m4a"\r\n\r\n'.encode()
        other = M4A + b"\x22" * 4000
        cases = {
            "no Content-Length": (None, other, None),
            "over the cap, nothing sent": (portal.MEETING_MAX + 1, b"", None),
            "a negative Content-Length": (-5, b"", None),
            "malformed multipart (no close)": (None, audio_head + other, f"multipart/form-data; boundary={bnd}"),
            "multipart without a boundary": (None, audio_head + other + f"\r\n--{bnd}--\r\n".encode(),
                                             "multipart/form-data"),
            "a note over 16 KiB": (None, f'--{bnd}\r\nContent-Disposition: form-data; name="note"\r\n\r\n'.encode()
                                   + b"x" * (portal.MAX_BODY + 1) + b"\r\n" + audio_head + other
                                   + f"\r\n--{bnd}--\r\n".encode(), f"multipart/form-data; boundary={bnd}"),
            "other audio, a note over 8,000 characters": (
                None, f'--{bnd}\r\nContent-Disposition: form-data; name="note"\r\n\r\n'.encode() + b"x" * 9000
                + b"\r\n" + audio_head + other + f"\r\n--{bnd}--\r\n".encode(), f"multipart/form-data; boundary={bnd}"),
            "other audio, a note not UTF-8": (
                None, f'--{bnd}\r\nContent-Disposition: form-data; name="note"\r\n\r\n'.encode() + b"\xff\xfe"
                + b"\r\n" + audio_head + other + f"\r\n--{bnd}--\r\n".encode(), f"multipart/form-data; boundary={bnd}"),
            "an empty body": (0, b"", None),
            "a body that is not audio": (None, b"hello", None),
        }
        for name, (length, data, ctype) in cases.items():
            with self.subTest(name):
                raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                raw.settimeout(30)
                raw.connect(self.sock)
                headers = ts.sc(Connection="close", **({"Content-Type": ctype} if ctype else {}))
                if length is not None or name != "no Content-Length":
                    headers["Content-Length"] = str(len(data) if length is None else length)
                lines = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                raw.sendall(f"POST {self.voice_url(request, speakers='99', desk='gone')} HTTP/1.1\r\n"
                            f"Host: x\r\n{lines}\r\n".encode() + data)
                self.assertEqual(answer(raw), (200, first[2]))
        self.assert_error(self.upload(data=other, request=request), 409, "request_reused")
        w = self.written()
        self.assertEqual((len(w["ledger"]), len(w["jobs"]), len(w["audio"])), (1, 1, 1))
        self.wait_unreserved()

    def test_a_body_that_trickles_is_cut_off(self):

        with mock.patch.object(portal, "SLOW_WINDOW", 0.5):
            raw = head(self.sock, self.voice_url(), 10 * 1048576)
            raw.sendall(M4A)
            closed = False
            for _ in range(40):
                time.sleep(0.1)
                try:
                    raw.sendall(b"\x00")
                except OSError:
                    closed = True
                    break
                raw.settimeout(0.01)
                try:
                    closed = raw.recv(1) == b""
                except socket.timeout:
                    pass
                except OSError:
                    closed = True
                raw.settimeout(60)
                if closed:
                    break
            raw.close()
        self.assertTrue(closed)
        for _ in range(100):
            if not self.partials() and portal.UPLOADING["bytes"] == 0:
                break
            time.sleep(0.05)
        self.assertEqual((self.partials(), portal.UPLOADING["bytes"]), ([], 0))
        self.assert_nothing_written()

    def test_a_pause_shorter_than_the_window_does_not_end_the_upload(self):

        with mock.patch.object(portal, "SOCKET_TIMEOUT", 0.2), mock.patch.object(portal, "SLOW_WINDOW", 2):
            raw = head(self.sock, self.voice_url(), len(M4A) + 4)
            raw.sendall(M4A)
            time.sleep(1)
            raw.sendall(b"\x00" * 4)
            self.assertEqual(answer(raw)[0], 201)

    def wait_unreserved(self):

        for _ in range(100):
            if portal.UPLOADING["bytes"] == 0 and not self.partials():
                break
            time.sleep(0.05)
        self.assertEqual((portal.UPLOADING["bytes"], self.partials()), (0, []))

    def test_no_reservation_is_left_when_the_upload_file_cannot_be_opened(self):
        def fail(*args):
            raise OSError(errno.EMFILE, "too many open files")
        with mock.patch.object(portal.AudioSink, "__init__", fail), mock.patch.object(portal, "log"), \
                mock.patch("sys.stderr"):
            raw = head(self.sock, self.voice_url(), len(M4A))
            try:
                raw.sendall(M4A)
                while raw.recv(65536):
                    pass
            except OSError:
                pass
            raw.close()
        self.wait_unreserved()
        self.assert_nothing_written()

    def test_no_reservation_is_left_when_the_disk_fills(self):
        class Full:
            def __init__(self, fh):
                self.fh, self.left = fh, 2

            def write(self, data):
                self.left -= 1
                if not self.left:
                    raise OSError(errno.ENOSPC, "no space left on device")
                return self.fh.write(data)

            def __getattr__(self, name):
                return getattr(self.fh, name)
        opened = portal.AudioSink.__init__

        def full_disk(sink, path=None):
            opened(sink, path)
            sink.fh = Full(sink.fh) if sink.fh else None
        with mock.patch.object(portal.AudioSink, "__init__", full_disk), mock.patch.object(portal, "log"), \
                mock.patch("sys.stderr"):
            raw = head(self.sock, self.voice_url(), 4 * 1048576)
            try:
                raw.sendall(M4A + b"\x00" * (4 * 1048576 - len(M4A)))
                while raw.recv(65536):
                    pass
            except OSError:
                pass
            raw.close()
        self.wait_unreserved()
        self.assert_nothing_written()

    def test_bytes_already_written_are_not_reserved_again(self):

        mib = 1048576
        base = portal.DISK_FLOOR + 20 * mib

        def used():
            return sum(f.stat().st_size for d in (self.cfg.state / "voice-queue", self.hq / "INBOX" / "attachments")
                       if d.exists() for f in d.iterdir() if f.is_file() and not f.name.endswith(".json"))
        with mock.patch.object(portal, "free_bytes", lambda path: base - used()):
            a = head(self.sock, self.voice_url(), 10 * mib)
            self.addCleanup(a.close)
            a.sendall(M4A + b"\x00" * (9 * mib - len(M4A)))
            for _ in range(200):
                if used() >= 9 * mib and portal.UPLOADING["bytes"] == 10 * mib - used():
                    break
                time.sleep(0.05)
            self.assertEqual(portal.UPLOADING["bytes"], 10 * mib - used())

            self.assertEqual(self.upload(data=M4A + b"\x01" * (6 * mib - len(M4A)))[0], 201)
            a.sendall(b"\x00" * (mib))
            self.assertEqual(answer(a)[0], 201)
        self.wait_unreserved()

    def test_the_cut_short_log_counts_the_bytes_received(self):
        sent = M4A + b"\x00" * (2 * 1048576)
        with mock.patch.object(portal, "log") as log:
            raw = head(self.sock, self.voice_url(), 50 * 1048576)
            raw.sendall(sent)
            for _ in range(100):
                if self.partials() and (self.cfg.state / "voice-queue" / self.partials()[0]).stat().st_size \
                        >= len(sent) - 1048576:
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            raw.close()
            for _ in range(100):
                if any("cut short" in c.args[0] for c in log.call_args_list):
                    break
                time.sleep(0.05)
        [line] = [c.args[0] for c in log.call_args_list if "cut short" in c.args[0]]
        self.assertIn(f"after {len(sent)} of {50 * 1048576} bytes", line)

    def test_a_refusal_for_size_reads_a_small_body_so_the_client_gets_the_answer(self):
        for _ in range(20):
            with mock.patch.object(portal, "free_bytes", lambda path: 0):
                raw = head(self.sock, self.voice_url(), 32 * 1024)
                raw.sendall(M4A + b"\x00" * (32 * 1024 - len(M4A)))
                self.assertEqual(answer(raw)[1]["error"], "no_space")

    def test_the_limit_is_meeting_max_from_the_config(self):
        cfg = portal.Config(dict(tp.CFG, meeting_max_mb=1), self.hq, self.cfg.state)
        self.assertEqual(cfg.meeting_max, 1048576)
        self.assertEqual(portal.Config(tp.CFG, self.hq, self.cfg.state).meeting_max, 300 * 1048576)
        self.cfg.meeting_max = 1048576
        self.assertEqual(answer(head(self.sock, self.voice_url(), 1048576 + 1)), (413, mock.ANY))
        self.assertEqual(self.upload(data=M4A + b"\x00" * (1048576 - len(M4A)))[0], 201)

    def test_a_restart_removes_partial_uploads(self):
        stale = self.cfg.state / "voice-queue" / ".upload-0123456789abcdef"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"half")
        self.tearDown_server()
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.assertFalse(stale.exists())

    def test_place_file_copies_when_it_cannot_link(self):
        src = Path(self.tmp.name) / "src"
        src.write_bytes(b"audio" * 1000)
        dest = Path(self.tmp.name) / "dest"
        dest.mkdir()
        link = os.link

        def no_link_from_src(a, b):
            if Path(a) == src:
                raise OSError(18, "Invalid cross-device link")
            return link(a, b)
        with mock.patch.object(portal.os, "link", no_link_from_src):
            portal.place_file(dest, "x.m4a", src)
            portal.place_file(dest, "x.m4a", src)
        self.assertEqual([p.name for p in dest.iterdir()], ["x.m4a"])
        self.assertEqual((dest / "x.m4a").read_bytes(), src.read_bytes())

    def test_place_file_reports_the_real_error_when_it_cannot_copy(self):
        src = Path(self.tmp.name) / "src"
        src.write_bytes(b"audio")
        dest = Path(self.tmp.name) / "ro"
        dest.mkdir()
        os.chmod(dest, 0o500)

        def no_link(a, b):
            raise OSError(18, "Invalid cross-device link")
        try:
            with mock.patch.object(portal.os, "link", no_link), self.assertRaises(PermissionError):
                portal.place_file(dest, "x.m4a", src)
        finally:
            os.chmod(dest, 0o700)


class MeetingMemoryTest(tp.Fixture):

    req = tp.HttpTests.req

    def test_peak_memory_of_a_300_mb_streamed_meeting(self):
        root = Path(self.tmp.name)
        (root / "config.json").write_text(json.dumps(tp.CFG))
        sock = str(root / "p.sock")


        run = ("import sys; sys.path.insert(0, sys.argv[1]); import portal; "
               "portal.free_bytes = lambda path: 1 << 50; portal.main(sys.argv[2:])")
        proc = subprocess.Popen([sys.executable, "-I", "-c", run, str(Path(portal.__file__).parent),
                                 "--config", str(root / "config.json"),
                                 "--hq", str(self.hq), "--state", str(self.cfg.state), "--socket", sock],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if os.path.exists(sock):
                    break
                time.sleep(0.05)
            size = portal.MEETING_MAX
            raw = head(sock, f"/shortcut/voice?request={uuid.uuid4()}&speakers=2", size)
            block, digest = bytes(range(256)) * 4096, hashlib.sha256()
            sent = 0
            for piece in (M4A, ):
                raw.sendall(piece)
                digest.update(piece)
                sent += len(piece)
            while sent < size:
                piece = block[:size - sent]
                raw.sendall(piece)
                digest.update(piece)
                sent += len(piece)
            with raw, http.client.HTTPResponse(raw) as response:
                response.begin()
                receipt = response.read()
                self.assertEqual(response.status, 201, receipt)
                self.assertEqual(list((self.cfg.state / "voice-queue").glob(".upload-*")), [])
            hwm = next(int(line.split()[1]) for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines()
                       if line.startswith("VmHWM:")) // 1024
            print(f"\nportal peak RSS for a {size / 1048576:.0f} MiB streamed upload: {hwm} MiB", file=sys.stderr)
            [audio] = (self.hq / "INBOX" / "attachments").glob("*-voice.m4a")
            self.assertEqual(audio.stat().st_size, size)
            [line] = portal.read_jsonl(self.cfg.state / "notes.jsonl")
            self.assertEqual(line["voice"]["sha256"], digest.hexdigest())
            self.assertLess(hwm, 64)
        finally:
            proc.terminate()
            proc.wait(10)


TWO = {"utterances": [{"speaker": s, "text": t, "start": i * 5000} for i, (s, t) in enumerate((
    ("A", "Hey Morgan, did you look at the numbers?"), ("B", "I'm Morgan. Yes, they look fine."),
    ("A", "Good. Can we ship on Friday, Morgan?"), ("B", "Friday works for me.")))]}


class LettersOnlyTests(ts.ShortcutFixture):
    def test_a_meeting_titled_with_names_is_delivered_with_letters_only(self):

        status, _, receipt = self.upload(speakers="2", title="Exampleuser, Morgan")
        self.assertEqual(status, 201)
        fake = voice_smoke.FakeAssemblyAI()
        fake.crash_after_create = False
        with mock.patch.object(voice_smoke.FakeAssemblyAI, "get",
                               lambda self, tid: dict(TWO, id=tid, status="completed", text="...")):
            voice.Worker(self.hq, self.cfg.state, client=fake, sleep=lambda _: None).run()
        self.assertNotIn("names", portal.read_voice_job(self.cfg.state, receipt["job"]))
        [note] = (self.hq / "INBOX").glob("*.md")
        body = note.read_text()
        self.assertIn("[0:00:00] Speaker A: Hey Morgan, did you look at the numbers?", body)
        self.assertIn("[0:00:05] Speaker B: I'm Morgan. Yes, they look fine.", body)
        self.assertNotIn("probably", body)
        self.assertNotIn("guess", body)


if __name__ == "__main__":
    unittest.main()
