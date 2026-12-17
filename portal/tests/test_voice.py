# Review source
'test voice'
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from itertools import chain, repeat
from pathlib import Path
from unittest import mock

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal and desk)

portal, desk = tp.portal, tp.desk
import voice
voice.PACIFIC = "America/Tijuana"  # noqa: E402
  # noqa: E402

M4A = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00isommp42" + b"\x5a" * 4000
FAKE_KEY = "test-key-0123456789abcdef"
SAID = "Pick up the dry cleaning on Friday and ask the tooling desk about the backup."


def tone_wav(seconds=1.5, rate=16000, hz=440):

    import io
    import math
    import struct
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * hz * i / rate)))
                               for i in range(int(seconds * rate))))
    return buf.getvalue()


TONE = tone_wav()


def fake_runtime(root, said=SAID, exit_code=0, model=True, ffmpeg=True):

    speech, bin_ = Path(root) / "speech", Path(root) / "bin"
    (speech / "venv/bin").mkdir(parents=True, exist_ok=True)
    bin_.mkdir(exist_ok=True)
    if model:
        for name in voice.MODEL_FILES:
            (speech / name).write_bytes(b"")
    py = speech / "venv/bin/python"
    py.write_text(f'#!/bin/sh\necho "$@" >> "{root}/runs"\n'
                  + (f'echo "model crashed" >&2\nexit {exit_code}\n' if exit_code else f"printf '%s\\n' '{said}'\n"))
    py.chmod(0o755)
    ff = bin_ / "ffmpeg"
    if ffmpeg:
        ff.write_text('#!/bin/sh\nwhile [ "$1" != "-i" ]; do shift; done\nin="$2"\n'
                      'for a; do out="$a"; done\ncp "$in" "$out"\n')
        ff.chmod(0o755)
    return speech, ff
UTTERANCES = [{"speaker": "A", "start": 1200, "end": 4000, "text": "Call the [PHONE_NUMBER] tomorrow."},
              {"speaker": "B", "start": 3_725_000, "end": 3_727_000, "text": "Will do."}]


class Fake:


    def __init__(self):
        self.requests = []
        self.transcripts = {}
        self.fail = {}
        self.processing = 0
        self.result = {"utterances": UTTERANCES, "text": "Call the [PHONE_NUMBER] tomorrow. Will do."}
        self.drop_create_answer = False
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def calls(self, method=None, prefix=""):
        return [r for r in self.requests if (method is None or r[0] == method) and r[1].startswith(prefix)]

    def handler(fake):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                fake.requests.append((self.command, self.path, dict(self.headers), body))
                if self.headers.get("Authorization") != FAKE_KEY:
                    return self.answer(401, {"error": "Authentication error"})
                for (m, prefix), queue in fake.fail.items():
                    if m == self.command and self.path.startswith(prefix) and queue:
                        return self.answer(queue.pop(0), {"error": "scripted"})
                if self.command == "POST" and self.path == "/v2/upload":
                    return self.answer(200, {"upload_url": f"https://cdn.fake.invalid/up/{len(fake.calls('POST', '/v2/upload'))}"})
                if self.command == "POST" and self.path == "/v2/transcript":
                    tid = f"t{len(fake.transcripts) + 1}"
                    fake.transcripts[tid] = dict(json.loads(body), id=tid, status="queued")
                    if fake.drop_create_answer:
                        fake.drop_create_answer = False
                        return self.answer(502, {"error": "the answer was lost"})
                    return self.answer(200, {"id": tid, "status": "queued"})
                if self.command == "GET" and self.path.startswith("/v2/transcript?"):
                    return self.answer(200, {"transcripts": [{"id": t, "audio_url": r["audio_url"]}
                                                             for t, r in fake.transcripts.items()]})
                tid = self.path.rsplit("/", 1)[1]
                if tid not in fake.transcripts:
                    return self.answer(404, {"error": "not found"})
                if self.command == "GET":
                    if fake.processing:
                        fake.processing -= 1
                        return self.answer(200, {"id": tid, "status": "processing"})
                    return self.answer(200, dict(fake.transcripts[tid], status="completed", audio_duration=3727,
                                                 words=[{"text": "Call", "start": 1200, "end": 1500, "speaker": "A"}],
                                                 **fake.result))
                if self.command == "DELETE":
                    fake.transcripts.pop(tid)
                    return self.answer(200, {"id": tid, "audio_url": "http://deleted_by_user", "status": "completed"})
                return self.answer(405, {})
            do_GET = do_POST = do_DELETE = go
        return H


class Base(tp.Fixture):
    req, token = tp.HttpTests.req, tp.HttpTests.token

    def setUp(self):
        tp.Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.fake = Fake()
        self.keyfile = Path(self.tmp.name) / "assemblyai.key"
        self.clock = [tp.NOW]
        self.filed, self.file_errors = [], []

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        self.fake.close()
        tp.Fixture.tearDown(self)

    def put_key(self, mode=0o600):
        self.keyfile.write_text(FAKE_KEY + "\n")
        os.chmod(self.keyfile, mode)

    def send(self, fields, files, path="/note"):
        body, ctype = tp.multipart(fields, files)
        h = tp.owner(Origin=tp.ORIGIN, **{"Content-Type": ctype, "Sec-Fetch-Site": "same-origin"})
        return self.req("POST", path, h, body)

    def memo(self, text="", desk=None, speakers=None, data=M4A, name="New Recording.m4a", meeting=True):

        fields = {"token": self.token(), "kind": "task", "text": text}
        if meeting:
            fields["meeting"] = "1"
        if desk:
            fields["desk"] = desk
        if speakers:
            fields["speakers"] = speakers
        status, headers, _ = self.send(fields, [("audio", name, "audio/x-m4a", data)])
        self.assertEqual(status, 303)
        return headers["Location"].split("=", 1)[1]

    def worker(self, **kw):
        if "local" not in kw:
            speech, ff = fake_runtime(self.tmp.name)
            kw["local"] = voice.Local(speech, ff)
        kw.setdefault("filer", self.filer)
        return voice.Worker(self.hq, self.cfg.state, key_path=str(self.keyfile), api=self.fake.url,
                            now=lambda: self.clock[0], sleep=lambda s: None, poll_every=0, **kw)

    def filer(self, desk_id, folder, data):

        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
        self.filed.append((desk_id, folder, files))
        if self.file_errors:
            raise voice.LocalFailed(self.file_errors.pop(0))
        machine, path = desk_id.split(":", 1)
        return {"result": "filed", "meeting": folder, "machine": machine, "path": f"{path}/repo/meetings/{folder}"}

    def job(self, nonce):
        return portal.read_voice_job(self.cfg.state, nonce)

    def note_paths(self):
        return sorted((self.hq / "INBOX").glob("*.md"))

    @property
    def att(self):
        return self.hq / "INBOX" / "attachments"


class UploadTests(Base):
    def test_page_offers_a_voice_memo_file_input_only(self):
        page = self.page_text()
        self.assertIn('type="file" name="audio" accept="audio/*', page)
        self.assertIn("Add a voice memo", page)
        self.assertNotIn('name="speakers"', page)
        self.assertNotIn("MediaRecorder", portal.SCRIPT)
        self.assertNotIn("getUserMedia", portal.SCRIPT)

    page_text = tp.HttpTests.page_text

    def test_memo_is_saved_at_once_as_transcribing_without_a_note_file(self):
        did = "model-node:/opt/demo/desks/product/planner"
        nonce = self.memo(desk=did, meeting=False)
        self.assertEqual((self.att / f"{nonce}-voice.m4a").read_bytes(), M4A)
        self.assertEqual(os.stat(self.att / f"{nonce}-voice.m4a").st_mode & 0o777, 0o600)
        job = json.loads((self.cfg.state / "voice-queue" / "new" / f"{nonce}.json").read_text())
        self.assertEqual((job["kind"], job["for"], job["speakers"], job["status"]),
                         ("note", f"Product / <b>planner</b> ({did})", "auto", "transcribing"))
        self.assertEqual(self.note_paths(), [])
        line = [e for e in portal.read_jsonl(self.cfg.state / "notes.jsonl") if e["nonce"] == nonce]
        self.assertEqual(len(line), 1)
        self.assertEqual(line[0]["voice"], {"audio": f"{nonce}-voice.m4a", "speakers": "auto", "engine": "local"})
        page = self.page_text()
        self.assertIn("Voice memo", page)
        self.assertIn("transcribing", page)
        self.assertIn("note · voice memo", page)

    def test_double_tap_saves_one_memo(self):
        token = self.token()
        files = [("audio", "a.m4a", "audio/mp4", M4A)]
        s1, h1, _ = self.send({"token": token, "kind": "note", "text": ""}, files)
        s2, h2, _ = self.send({"token": token, "kind": "note", "text": ""}, files)
        self.assertEqual((s1, s2, h1["Location"]), (303, 303, h2["Location"]))
        self.assertEqual(len(list((self.cfg.state / "voice-queue" / "new").iterdir())), 1)
        self.assertEqual(len(portal.read_jsonl(self.cfg.state / "notes.jsonl")), 1)

    def test_types_by_first_bytes(self):
        for data, ext in [(M4A, "m4a"), (b"\x1aE\xdf\xa3" + b"\x00" * 40, "webm"), (b"OggS" + b"\x00" * 40, "ogg"),
                          (b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 30, "wav"), (b"fLaC" + b"\x00" * 40, "flac"),
                          (b"ID3\x04" + b"\x00" * 40, "mp3"), (b"\xff\xfb\x90" + b"\x00" * 40, "mp3"),
                          (b"\xff\xf1\x50" + b"\x00" * 40, "aac")]:
            self.assertEqual(portal.audio_type(data), ext, data[:12])
        for data in [tp.PNG, tp.JPEG, tp.HEIC, b"<html>", b"#!/bin/sh\n", b"", b"\x00\x00\x00\x18ftypavif" + b"\x00" * 20,
                     b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20, b"MZ\x90\x00"]:
            self.assertIsNone(portal.audio_type(data), data[:12])

    def test_refusals_write_nothing(self):
        for name, data, want in [("x.m4a", b"<svg onload=alert(1)>", 415), ("x.m4a", tp.PNG, 415),
                                 ("x.mp3", b"#!/bin/sh\nrm -rf /\n", 415)]:
            s, _, page = self.send({"token": self.token(), "kind": "note", "text": "keep me"},
                                   [("audio", name, "audio/mpeg", data)])
            self.assertEqual(s, want, name)
            self.assertIn("not an audio file this page takes", page.decode())
            self.assertIn(">keep me</textarea>", page.decode())

        s, _, _ = self.send({"token": self.token(), "kind": "note", "text": ""},
                            [("audio", "a.m4a", "audio/mp4", M4A), ("audio", "b.m4a", "audio/mp4", M4A)])
        self.assertEqual(s, 400)
        self.write_data("asks", [tp.ask("pick", tp.NOW, "Pick one")])
        s, _, _ = self.send({"token": self.token(), "ask": "model-node:/d/s:pick", "choice": "A"},
                            [("audio", "a.m4a", "audio/mp4", M4A)], path="/answer")
        self.assertEqual(s, 400)
        self.assertEqual(list((self.cfg.state / "voice-queue").iterdir()), [])
        self.assertFalse(self.att.exists() and list(self.att.iterdir()))
        self.assertEqual(self.note_paths(), [])

    def test_named_empty_recording_preserves_the_native_note_draft(self):
        token = self.token()
        status, headers, page = self.send({"token": token, "text": "Keep this draft <please>", "meeting": "1"},
                                          [("audio", "empty.m4a", "audio/mp4", b"")])
        self.assertEqual(status, 415)
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn(b">Keep this draft &lt;please&gt;</textarea>", page)
        self.assertIn(b"That recording was empty", page)
        self.assertIn(f'name="token" value="{token}"'.encode(), page)
        self.assertFalse(portal.read_jsonl(self.cfg.state / "notes.jsonl"))
        self.assertFalse(list((self.cfg.state / "voice-queue").glob("*")))
        self.assertFalse(self.att.exists() and list(self.att.iterdir()))

    def test_configured_audio_limit_message_and_cleanup(self):
        self.cfg.meeting_max = 1048576
        msg = "The voice memo is over 1 MB. Split the recording, then use the Send to HQ Shortcut."
        for length in (self.cfg.meeting_max + 1, self.cfg.meeting_max + portal.MAX_UPLOAD + 1):
            with self.subTest(length=length):
                lead, tail, ctype = audio_envelope(self.token())
                size = length - len(lead) - len(tail) if length > portal.MAX_UPLOAD else length
                h = tp.owner(Origin=tp.ORIGIN, Accept="application/json", **{
                    "Content-Type": ctype, "Content-Length": str(len(lead) + size + len(tail))})
                status, _, reply = self.req("POST", "/note", h, audio_body(lead, tail, size), early_refusal=True)
                self.assertEqual(status, 413)
                self.assertIn(msg, reply.decode())
                self.assertEqual(self.note_paths(), [])
                self.assertEqual(list((self.cfg.state / "voice-queue").iterdir()), [])
                self.assertEqual(list(self.att.iterdir()), [])

    def test_exact_audio_limit_with_form_fields(self):
        self.cfg.meeting_max = len(M4A)
        status, _, _ = self.send({"token": self.token(), "text": "with a note"},
                                 [("audio", "m.m4a", "audio/mp4", M4A)])
        self.assertEqual(status, 303)

    def test_audio_does_not_raise_the_small_form_budget(self):
        for files in ([], [("audio", "m.m4a", "audio/mp4", M4A)]):
            with self.subTest(audio=bool(files)):
                files = files + [("images", "a.png", "image/png", tp.PNG)]
                with mock.patch.object(portal, "MAX_UPLOAD", len(tp.PNG)):
                    status, _, reply = self.send({"token": self.token(), "text": "with an image"}, files)
                self.assertEqual(status, 413)
                self.assertIn(b"per post excluding audio", reply)
                self.assertEqual(self.note_paths(), [])
                self.assertFalse(self.att.exists() and list(self.att.iterdir()))

class WorkerTests(Base):
    def test_full_lifecycle_request_redaction_deletion_and_delivery(self):
        did = "model-node:/opt/demo/desks/product/planner"
        nonce = self.memo(text="For the scheduler", desk=did)
        self.put_key()
        self.fake.processing = 2
        self.worker().run()
        up = self.fake.calls("POST", "/v2/upload")
        self.assertEqual(len(up), 1)
        self.assertEqual(up[0][3], M4A)
        self.assertEqual(up[0][2]["Authorization"], FAKE_KEY)
        create = self.fake.calls("POST", "/v2/transcript")
        self.assertEqual(len(create), 1)
        params = json.loads(create[0][3])
        self.assertEqual(params, {
            "audio_url": "https://cdn.fake.invalid/up/1", "speech_models": ["universal-3-5-pro"],
            "speaker_labels": True, "redact_pii": True,
            "redact_pii_policies": ["phone_number", "email_address", "location", "date_of_birth", "medical_condition",
                                    "us_social_security_number", "credit_card_number", "banking_information"],
            "redact_pii_sub": "entity_name"})
        self.assertNotIn("redact_pii_audio", params)
        self.assertNotIn("person_name", params["redact_pii_policies"])
        self.assertEqual(len(self.fake.calls("DELETE")), 1)
        self.assertEqual(self.fake.transcripts, {})
        txt = (self.att / f"{nonce}-voice.transcript.txt").read_text()
        self.assertEqual(txt, "[0:00:01] Speaker A: Call the [PHONE_NUMBER] tomorrow.\n"
                              "[1:02:05] Speaker B: Will do.\n")
        full = json.loads((self.att / f"{nonce}-voice.transcript.json").read_text())
        self.assertEqual((full["utterances"][0]["start"], full["words"][0]["start"]), (1200, 1200))
        for f in (f"{nonce}-voice.transcript.txt", f"{nonce}-voice.transcript.json"):
            self.assertEqual(os.stat(self.att / f).st_mode & 0o777, 0o600)
        [note] = self.note_paths()
        fields, body = desk.parse_front_matter(note.read_text())
        self.assertEqual((fields["kind"], fields["for"], fields["from"], fields["via"], fields["voice"]),
                         ("note", f"Product / <b>planner</b> ({did})", "owner", "portal", "transcribed"))
        self.assertEqual(fields["title"], "Meeting: For the scheduler")
        self.assertTrue(body.startswith("For the scheduler\n\nFiled as meeting `"))
        self.assertIn("AssemblyAI's copy (transcript and uploaded audio) was deleted at", body)
        self.assertIn(str(self.att.resolve() / f"{nonce}-voice.m4a"), body)
        self.assertNotIn(FAKE_KEY, note.read_text())
        job = self.job(nonce)
        self.assertEqual((job["status"], job["upload_url"], job["vendor_after_delete"]),
                         ("delivered", "https://cdn.fake.invalid/up/1", "http://deleted_by_user"))
        self.assertNotIn(FAKE_KEY, json.dumps(job))

        n = len(self.fake.requests)
        self.assertEqual(self.worker().run(), 0)
        self.assertEqual(len(self.fake.requests), n)

        page = self.page_text()
        self.assertIn("Meeting: For the scheduler", page)

    page_text = tp.HttpTests.page_text

    def test_the_transcript_request_has_no_speaker_count(self):

        nonce = self.memo(speakers="1")
        self.assertEqual(self.job(nonce)["speakers"], "auto")
        self.put_key()
        self.worker().run()
        params = json.loads(self.fake.calls("POST", "/v2/transcript")[0][3])
        self.assertTrue(params["speaker_labels"])
        self.assertNotIn("speakers_expected", params)
        [note] = self.note_paths()
        self.assertIn("title: Meeting: Call the [PHONE_NUMBER] tomorrow.", note.read_text())
        self.assertEqual(self.job(nonce)["status"], "delivered")

    def test_a_queued_memo_from_before_keeps_its_speaker_count(self):
        for speakers in (3, 1):
            params = voice.request_params({"upload_url": "https://cdn.fake.invalid/up/1", "speakers": speakers})
            self.assertEqual(params["speakers_expected"], speakers)

    def test_desk_announces_the_memo_once_when_its_note_is_written(self):
        (self.hq / "data" / desk.WATCH_STATE).write_text(json.dumps({"inbox": []}))
        nonce = self.memo()
        notes_path = self.cfg.state / "notes.jsonl"
        self.assertEqual(desk.note_events(self.hq, notes_path, tp.NOW * 1000), [])
        self.put_key()
        self.worker().run()
        events = desk.note_events(self.hq, notes_path, tp.NOW * 1000)
        self.assertEqual(len(events), 1)
        self.assertIn("Meeting: Call the [PHONE_NUMBER] tomorrow.", events[0]["text"])
        self.assertEqual(desk.note_events(self.hq, notes_path, tp.NOW * 1000), [])
        self.assertTrue(events[0]["id"].endswith(self.job(nonce)["file"]))

    def test_no_key_waits_and_sends_nothing(self):
        nonce = self.memo()
        for setup in (lambda: None, lambda: self.put_key(0o644)):
            setup()
            self.worker().run()
            self.assertEqual(self.fake.requests, [])
            job = self.job(nonce)
            self.assertEqual(job["status"], "waiting for key")
            self.assertFalse((self.cfg.state / "voice-queue" / "new" / f"{nonce}.json").exists())
        self.assertIn("mode 0600", self.job(nonce)["waiting"])
        self.assertIn("waiting for key: the transcription key is not set up", self.page_text())
        self.assertEqual(self.note_paths(), [])
        self.put_key()
        self.worker().run()
        self.assertEqual(self.job(nonce)["status"], "delivered")
        self.assertEqual(len(self.note_paths()), 1)

    def test_systemd_credential_is_used_first(self):
        cred = Path(self.tmp.name) / "creds"
        cred.mkdir()
        (cred / "assemblyai.key").write_text(FAKE_KEY)
        old = os.environ.get("CREDENTIALS_DIRECTORY")
        os.environ["CREDENTIALS_DIRECTORY"] = str(cred)
        try:
            self.assertEqual(voice.read_key(str(self.keyfile)), (FAKE_KEY, None))
        finally:
            os.environ.pop("CREDENTIALS_DIRECTORY")
            if old is not None:
                os.environ["CREDENTIALS_DIRECTORY"] = old

    def test_rejected_key_waits_without_counting_tries(self):
        nonce = self.memo()
        self.keyfile.write_text("wrong-key")
        os.chmod(self.keyfile, 0o600)
        self.worker().run()
        job = self.job(nonce)
        self.assertEqual((job["status"], job["waiting"], job.get("attempts")),
                         ("waiting for key", "AssemblyAI refused the key", None))
        self.assertNotIn("wrong-key", json.dumps(job))
        self.put_key()
        self.clock[0] += voice.KEY_RETRY
        self.worker().run()
        self.assertEqual(self.job(nonce)["status"], "delivered")

    def test_crash_after_create_resumes_with_the_same_transcript(self):
        nonce = self.memo()
        self.put_key()
        self.fake.drop_create_answer = True
        self.worker().run()
        job = self.job(nonce)
        self.assertEqual((job.get("transcript_id"), job["attempts"]), (None, 1))
        self.assertTrue(job["create_sent_at"])
        self.clock[0] += voice.backoff(1)
        self.worker().run()
        self.assertEqual(len(self.fake.calls("POST", "/v2/transcript")), 1)
        self.assertEqual(len(self.fake.calls("POST", "/v2/upload")), 1)
        self.assertEqual(self.job(nonce)["transcript_id"], "t1")
        self.assertEqual(len(self.note_paths()), 1)

    def test_still_processing_is_picked_up_by_the_next_run(self):
        nonce = self.memo()
        self.put_key()
        self.fake.processing = 3
        w = self.worker(poll_budget=0)
        w.run()
        self.assertEqual((self.job(nonce)["transcript_id"], self.note_paths()), ("t1", []))
        for _ in range(3):
            self.worker().run()
        self.assertEqual(len(self.note_paths()), 1)
        self.assertEqual(len(self.fake.calls("POST", "/v2/transcript")), 1)

    def test_a_killed_worker_resumes_from_every_step(self):

        for stop_after in ("upload_url", "transcript_id", "transcribed_at", "vendor_deleted_at"):
            with self.subTest(stop_after=stop_after):
                nonce = self.memo()
                self.put_key()
                orig = voice.Worker.save

                def save(w, job, _stop=stop_after, **fields):
                    orig(w, job, **fields)
                    if _stop in fields:
                        raise KeyboardInterrupt
                voice.Worker.save = save
                try:
                    with self.assertRaises(KeyboardInterrupt):
                        self.worker().run()
                finally:
                    voice.Worker.save = orig
                self.worker().run()
                self.assertEqual(self.job(nonce)["status"], "delivered")
                self.assertEqual(len([p for p in self.note_paths() if nonce[:6] in p.name]), 1)
        self.assertEqual(len(self.fake.calls("POST", "/v2/transcript")), 4)
        self.assertEqual(len(self.fake.calls("DELETE")), 4)

    def test_failed_deletion_is_recorded_retried_and_then_delivered(self):
        nonce = self.memo()
        self.put_key()
        self.fake.fail[("DELETE", "/v2/transcript/")] = [500, 503]
        self.worker().run()
        job = self.job(nonce)
        self.assertEqual((job["delete_attempts"], job.get("vendor_deleted_at"), job.get("delivered_at")), (1, None, None))
        self.assertIn("HTTP 500", job["delete_error"])
        self.worker().run()
        self.assertEqual(len(self.fake.calls("DELETE")), 1)
        self.clock[0] += voice.backoff(1)
        self.worker().run()
        self.assertEqual(self.job(nonce)["delete_attempts"], 2)
        self.clock[0] += voice.backoff(2)
        self.worker().run()
        job = self.job(nonce)
        self.assertTrue(job["vendor_deleted_at"])
        self.assertEqual(job["status"], "delivered")
        self.assertEqual(self.fake.transcripts, {})
        self.assertIn("was deleted at", self.note_paths()[0].read_text())

    def test_deletion_failing_long_delivers_the_note_and_keeps_trying(self):
        nonce = self.memo()
        self.put_key()
        self.fake.fail[("DELETE", "/v2/transcript/")] = [500] * voice.DELETE_TRIES
        for n in range(voice.DELETE_TRIES):
            self.worker().run()
            self.clock[0] += voice.backoff(n + 1)
        job = self.job(nonce)
        self.assertTrue(job["delivered_at"])
        self.assertFalse(job.get("vendor_deleted_at"))
        self.assertIn("the worker keeps trying", self.note_paths()[0].read_text())
        self.worker().run()
        self.assertTrue(self.job(nonce)["vendor_deleted_at"])
        self.assertEqual(len(self.note_paths()), 1)
        n = len(self.fake.requests)
        self.worker().run()
        self.assertEqual(len(self.fake.requests), n)

    def test_empty_transcript_is_a_visible_failure(self):
        nonce = self.memo()
        self.put_key()
        self.fake.result = {"utterances": [], "text": ""}
        self.worker().run()
        job = self.job(nonce)
        self.assertEqual(job["status"], "failed")
        self.assertIn("empty", job["failed"])
        self.assertFalse((self.att / f"{nonce}-voice.transcript.txt").exists())
        self.assertTrue(job["vendor_deleted_at"])
        text = self.note_paths()[0].read_text()
        self.assertIn("title: Voice memo, transcription failed", text)
        self.assertIn("voice: transcription failed", text)
        self.assertIn("There is no transcript.", text)

    def test_vendor_error_and_giving_up_after_the_attempt_cap(self):
        nonce = self.memo()
        self.put_key()
        self.fake.fail[("POST", "/v2/transcript")] = [503] * voice.MAX_ATTEMPTS
        for n in range(voice.MAX_ATTEMPTS):
            self.worker().run()
            self.clock[0] += voice.backoff(n + 1)
        job = self.job(nonce)
        self.assertEqual((job["status"], job["attempts"]), ("failed", voice.MAX_ATTEMPTS))
        self.assertIn("gave up after", job["failed"])
        text = self.note_paths()[0].read_text()
        self.assertIn("transcription failed", text)
        self.assertIn("deletes such uploads within 24 to 48 hours", text)
        self.assertEqual(job["upload_url"], "https://cdn.fake.invalid/up/1")
        n = len(self.fake.requests)
        self.worker().run()
        self.assertEqual(len(self.fake.requests), n)

    def test_a_second_worker_at_once_does_nothing(self):
        self.memo()
        self.put_key()
        lock = self.cfg.state / "voice-queue" / ".lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        with open(lock, "w") as fh:
            voice.fcntl.flock(fh, voice.fcntl.LOCK_EX)
            self.assertEqual(self.worker().run(), 0)
        self.assertEqual(self.fake.requests, [])

    def test_plain_http_only_to_localhost(self):
        with self.assertRaises(SystemExit):
            voice.AssemblyAI(FAKE_KEY, "http://api.assemblyai.com")
        voice.AssemblyAI(FAKE_KEY, voice.API)


class MeetingBoxTests(Base):


    page_text = tp.HttpTests.page_text

    def delivered(self):
        return [desk.parse_front_matter(p.read_text()) for p in self.note_paths()]

    def test_the_page_has_an_unticked_meeting_box_in_the_voice_dialog(self):
        page = self.page_text()
        dialog = page.split('id="d-voice"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn('<label class="meet"><input type="checkbox" name="meeting" value="1"', dialog)
        self.assertNotIn("checked", dialog)
        self.assertIn("> Meeting</label>", dialog)

    def test_unticked_is_saved_for_the_local_model_and_ticked_for_assemblyai(self):
        note = self.memo(meeting=False, data=TONE, name="memo.wav")
        meet = self.memo(meeting=True)
        self.assertEqual((self.job(note)["engine"], self.job(note)["meeting"]), ("local", False))
        self.assertEqual((self.job(meet)["engine"], self.job(meet)["meeting"], self.job(meet)["speakers"]),
                         ("assemblyai", True, "auto"))
        ledger = {e["nonce"]: e for e in portal.read_jsonl(self.cfg.state / "notes.jsonl")}
        self.assertEqual(ledger[note]["voice"]["engine"], "local")
        self.assertNotIn("meeting", ledger[note]["voice"])
        self.assertTrue(ledger[meet]["voice"]["meeting"])
        page = self.page_text()
        self.assertIn("note · meeting", page)
        self.assertIn("note · voice memo", page)

    def test_a_note_is_transcribed_locally_and_delivered_like_a_typed_note(self):
        did = "model-node:/opt/demo/desks/product/planner"
        nonce = self.memo(text="From the car", desk=did, meeting=False, data=TONE, name="memo.wav")
        self.put_key()
        self.assertEqual(self.worker().run(), 1)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.filed, [])
        [(fields, body)] = self.delivered()
        self.assertEqual((fields["kind"], fields["for"], fields["from"], fields["via"], fields["voice"],
                          fields["transcribed_by"]),
                         ("note", f"Product / <b>planner</b> ({did})", "owner", "portal", "transcribed", "hub-node (local)"))
        self.assertNotIn("meeting", fields)
        self.assertEqual(fields["title"], "Voice memo: From the car")
        self.assertTrue(body.startswith(f"From the car\n\n{SAID}\n\n## Voice memo\n"))
        self.assertIn("transcribed on hub-node by the local model (Parakeet V3)", body)
        self.assertIn("Nothing was sent out.", body)
        self.assertNotIn("AssemblyAI", body)
        self.assertEqual((self.att / f"{nonce}-voice.transcript.txt").read_text(), SAID + "\n")
        job = self.job(nonce)
        self.assertEqual((job["status"], job["duration"]), ("delivered", 1.5))
        runs = (Path(self.tmp.name) / "runs").read_text().split()
        self.assertEqual(runs[0], "-I")
        self.assertTrue(runs[1].endswith("local_transcribe.py"))
        self.assertEqual(self.worker().run(), 0)
        self.assertEqual(len((Path(self.tmp.name) / "runs").read_text().splitlines()), 1)

    def test_without_a_key_a_note_is_still_transcribed(self):
        self.memo(meeting=False, data=TONE, name="memo.wav")
        self.worker().run()
        [(fields, body)] = self.delivered()
        self.assertEqual(fields["voice"], "transcribed")
        self.assertIn(SAID, body)

    def test_title_from_the_spoken_words_when_nothing_is_typed(self):
        self.memo(meeting=False, data=TONE, name="memo.wav")
        self.worker().run()
        [(fields, _)] = self.delivered()
        self.assertTrue(fields["title"].startswith("Voice memo: Pick up the dry cleaning"))

    def assert_failed_note_and_nothing_sent(self, why):
        self.assertEqual(self.fake.requests, [])
        [(fields, body)] = self.delivered()
        self.assertEqual(fields["voice"], "transcription failed")
        self.assertTrue(fields["title"].startswith("Voice memo, transcription failed"))
        self.assertIn(why, body)
        self.assertIn("It was not sent to AssemblyAI.", body)
        self.assertRegex(body, r"- audio: `/.+-voice\.(wav|m4a)`")

    def test_model_missing_says_so_on_the_note_and_never_uses_assemblyai(self):
        nonce = self.memo(meeting=False, data=TONE, name="memo.wav")
        self.put_key()
        speech, ff = fake_runtime(self.tmp.name, model=False)
        self.worker(local=voice.Local(speech, ff)).run()
        self.assert_failed_note_and_nothing_sent("the local model is not installed on hub-node (no encoder.int8.onnx")
        self.assertEqual(self.job(nonce)["status"], "failed")
        self.assertFalse((Path(self.tmp.name) / "runs").exists())
        self.assertIn("transcription failed", self.page_text())

    def test_ffmpeg_missing_says_so(self):
        self.memo(meeting=False, data=TONE, name="memo.wav")
        self.put_key()
        speech, ff = fake_runtime(self.tmp.name, ffmpeg=False)
        self.worker(local=voice.Local(speech, ff)).run()
        self.assert_failed_note_and_nothing_sent("ffmpeg is not installed on hub-node")

    def test_a_failing_model_is_retried_then_the_note_says_it_failed(self):
        nonce = self.memo(meeting=False, data=TONE, name="memo.wav")
        self.put_key()
        speech, ff = fake_runtime(self.tmp.name, exit_code=3)
        w = self.worker(local=voice.Local(speech, ff))
        w.run()
        self.assertEqual(self.note_paths(), [])
        self.assertEqual(self.job(nonce)["attempts"], 1)
        w.run()
        self.assertEqual(self.job(nonce)["attempts"], 1)
        for _ in range(voice.LOCAL_TRIES):
            self.clock[0] += voice.BACKOFF_MAX
            w.run()
        self.assertEqual(self.job(nonce)["attempts"], voice.LOCAL_TRIES)
        self.assert_failed_note_and_nothing_sent(f"the local transcription failed {voice.LOCAL_TRIES} times: "
                                                 "the local model failed (exit 3: model crashed)")

    def test_the_model_is_given_time_in_proportion_to_the_audio(self):
        speech, ff = fake_runtime(self.tmp.name)
        given = []
        real = subprocess.run

        def run(argv, **kw):
            given.append(kw["timeout"])
            return real(argv, **kw)
        short_memo, long_memo = Path(self.tmp.name) / "short.wav", Path(self.tmp.name) / "long.wav"
        short_memo.write_bytes(TONE)
        long_memo.write_bytes(tone_wav(seconds=54 * 60, rate=50, hz=5))
        with mock.patch.object(voice.subprocess, "run", run):
            _, short = voice.Local(speech, ff).transcribe(short_memo, self.tmp.name)
            _, long_ = voice.Local(speech, ff).transcribe(long_memo, self.tmp.name)
        self.assertEqual((short, long_), (1.5, 54 * 60))
        self.assertEqual(given, [voice.DECODE_TIMEOUT, 600, voice.DECODE_TIMEOUT, voice.local_timeout(54 * 60)])
        self.assertEqual(voice.local_timeout(54 * 60), 1.5 * 54 * 60 * voice.LOCAL_CPU_FACTOR)
        self.assertGreater(voice.local_timeout(54 * 60), 54 * 60)
        self.assertEqual(voice.local_timeout(0), 600)

    def test_an_unexpected_error_in_the_local_model_counts_as_a_try_and_never_loops(self):
        nonce = self.memo(meeting=False, data=TONE, name="memo.wav")
        self.put_key()

        class Odd(voice.Local):
            def transcribe(self, audio, workdir):
                raise RuntimeError("odd")
        w = self.worker(local=Odd())
        out = []
        with mock.patch.object(voice, "log", out.append):
            for _ in range(voice.LOCAL_TRIES + 2):
                w.run()
                self.clock[0] += voice.BACKOFF_MAX
        self.assertEqual(self.job(nonce)["attempts"], voice.LOCAL_TRIES)
        self.assertTrue(any("RuntimeError: odd" in line for line in out))
        self.assert_failed_note_and_nothing_sent(f"the local transcription failed {voice.LOCAL_TRIES} times: "
                                                 "RuntimeError: odd")

    def test_a_worker_killed_during_the_local_model_counts_the_try(self):

        nonce = self.memo(meeting=False, data=TONE, name="memo.wav")

        class Killed(voice.Local):
            def transcribe(self, audio, workdir):
                raise SystemExit(143)
        for _ in range(voice.LOCAL_TRIES):
            with self.assertRaises(SystemExit):
                self.worker(local=Killed()).run()
            self.clock[0] += voice.BACKOFF_MAX
        self.worker().run()
        self.assertEqual(self.job(nonce)["attempts"], voice.LOCAL_TRIES)
        self.assert_failed_note_and_nothing_sent(f"the local transcription failed {voice.LOCAL_TRIES} times: "
                                                 "the worker stopped during the transcription")

    def test_audio_ffmpeg_cannot_turn_into_a_wav_fails_visibly(self):
        self.memo(meeting=False)
        speech, ff = fake_runtime(self.tmp.name)
        w = self.worker(local=voice.Local(speech, ff))
        for _ in range(voice.LOCAL_TRIES):
            w.run()
            self.clock[0] += voice.BACKOFF_MAX
        self.assert_failed_note_and_nothing_sent("ffmpeg made no readable audio")

    def test_a_meeting_for_a_desk_goes_to_assemblyai_and_is_filed_once(self):
        did = "model-node:/opt/demo/desks/product/planner"
        nonce = self.memo(text="Planning with Sam", desk=did, meeting=True)
        self.put_key()
        self.worker().run()
        params = json.loads(self.fake.calls("POST", "/v2/transcript")[0][3])
        self.assertTrue(params["speaker_labels"])
        self.assertNotIn("speakers_expected", params)
        self.assertEqual(len(self.fake.calls("DELETE")), 1)
        [(desk_id, folder, files)] = self.filed
        self.assertEqual(desk_id, did)
        self.assertRegex(folder, r"^20\d\d-\d\d-\d\d/planning-with-sam$")
        self.assertEqual(sorted(files), ["transcript.json", "transcript.metadata.json", "transcript.txt"])
        self.assertEqual(files["transcript.txt"], (self.att / f"{nonce}-voice.transcript.txt").read_bytes())
        meta = json.loads(files["transcript.metadata.json"])
        self.assertEqual((meta["meeting_date"], meta["speakers"]), (folder[:10], [{"label": "A"}, {"label": "B"}]))
        self.assertEqual(meta["title"], "Planning with Sam")
        desk.meeting_files(self._tar(files))
        repo = Path(self.tmp.name) / "verify-intake"
        meeting = repo / "meetings" / folder
        meeting.mkdir(parents=True)
        for name, data in files.items():
            (meeting / name).write_bytes(data)
        digest = dict.fromkeys(desk.DIGEST_TABLES, [])
        digest.update(meeting=folder, transcript_sha256=desk.file_sha256(meeting / "transcript.txt"),
                      decisions=[{"at": "1:02:05", "speaker": "Speaker B", "quote": "Will do."}])
        (meeting / "digest.json").write_text(json.dumps(digest))
        with mock.patch.object(desk, "desk_repo", return_value=repo):
            verified = desk.meeting_verify(repo, folder)
        self.assertTrue(verified["ok"], verified)
        self.assertEqual(verified["files"]["digest.json"]["counts"]["quotes_found"], 1)
        [(fields, body)] = self.delivered()
        self.assertEqual((fields["voice"], fields["transcribed_by"]), ("transcribed", "AssemblyAI"))
        self.assertEqual(fields["meeting"], f"filed model-node:/opt/demo/desks/product/planner/repo/meetings/{folder}")
        self.assertEqual(fields["title"], "Meeting: Planning with Sam")
        self.assertIn(f"Filed as meeting `{folder}` at model-node:", body)
        self.assertIn("A meeting (Meeting was ticked)", body)
        self.assertNotIn("Speaker B: Will do.", body)
        self.assertEqual(self.worker().run(), 0)
        self.assertEqual(len(self.filed), 1)

    @staticmethod
    def _tar(files):
        import io
        import tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def test_a_meeting_for_hq_carries_its_transcript_and_the_line_that_files_it(self):
        nonce = self.memo(meeting=True)
        self.put_key()
        self.worker().run()
        self.assertEqual(self.filed, [])
        [(fields, body)] = self.delivered()
        self.assertEqual(fields["meeting"], "to file")
        self.assertTrue(fields["title"].startswith("Meeting: Call the"))
        folder = self.att / f"{nonce}-meeting"
        mid = voice.meeting_id(self.job(nonce))
        self.assertIn(f"`tar c -C {folder} . | desk meeting file --desk <machine:path of the desk> --folder {mid} "
                      f"--portal-recording {nonce}`", body)
        self.assertEqual(json.loads((folder / "transcript.metadata.json").read_text())["title"], "Meeting")
        self.assertIn("[1:02:05] Speaker B: Will do.", body)
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["transcript.json", "transcript.metadata.json", "transcript.txt"])
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o700)

    def test_filing_that_keeps_failing_is_said_on_the_note(self):
        did = "model-node:/opt/demo/desks/product/planner"
        nonce = self.memo(desk=did, meeting=True, text="Budget sync")
        self.put_key()
        self.file_errors = ["desk meeting file: lab-node: unreachable"] * voice.FILE_TRIES
        w = self.worker()
        w.run()
        self.assertEqual((len(self.filed), self.note_paths()), (1, []))
        for _ in range(voice.FILE_TRIES):
            self.clock[0] += voice.BACKOFF_MAX
            w.run()
        self.assertEqual(len(self.filed), voice.FILE_TRIES)
        [(fields, body)] = self.delivered()
        self.assertEqual(fields["meeting"], "not filed")
        self.assertIn(f"failed {voice.FILE_TRIES} times: desk meeting file: lab-node: unreachable", body)
        self.assertIn(f"| desk meeting file --desk {did} --folder {self.filed[0][1]} --portal-recording {nonce}`", body)
        meta = json.loads((self.att / f"{nonce}-meeting" / "transcript.metadata.json").read_text())
        self.assertEqual(meta["title"], "Budget sync")
        self.assertIn("[1:02:05] Speaker B: Will do.", body)

    def test_a_meeting_waits_for_the_key_like_any_assemblyai_memo(self):
        nonce = self.memo(meeting=True)
        self.worker().run()
        self.assertEqual(self.job(nonce)["status"], "waiting for key")
        self.assertEqual(self.note_paths(), [])

    def test_shortcut_uploads_still_go_to_assemblyai_and_are_not_filed(self):
        h = tp.owner(**{"X-HQ-Client": "shortcut", "Content-Type": "audio/x-m4a"})
        req = "8f8c1f0e-58a4-4c3e-9a51-6b1c2d3e4f50"
        status, _, out = self.req("POST", f"/shortcut/voice?request={req}", h, M4A)
        self.assertEqual(status, 201)
        job = self.job(json.loads(out)["job"])
        self.assertEqual((job["engine"], job["meeting"]), ("assemblyai", False))

    def test_a_job_from_before_engine_existed_goes_to_assemblyai(self):
        self.assertEqual(voice.engine({"id": "x"}), "assemblyai")

    def test_meeting_ids_use_the_pacific_date_and_desks_slug_rules(self):
        job = {"created": "2026-12-06T05:30:00Z", "text": "Q1 plan: Sam & Jo!\nmore", "spoken": "ignored"}
        self.assertEqual(voice.meeting_id(job), "2026-12-05/q1-plan-sam-jo")
        self.assertEqual(voice.meeting_id({"created": "2026-12-05T20:00:00Z", "spoken": "Hello there, team."}),
                         "2026-12-05/hello-there-team")
        self.assertEqual(voice.meeting_id({"created": "2026-12-05T20:00:00Z"}), "2026-12-05/meeting")
        for j in (job, {"created": "2026-12-05T20:00:00Z", "spoken": "x" * 200}):
            desk.meeting_id(voice.meeting_id(j))


class LocalHelperTests(unittest.TestCase):
    def test_pieces_cut_at_the_quietest_point_and_cover_everything(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy is only in the speech venv")
        sys.modules.setdefault("sherpa_onnx", mock.MagicMock())
        import local_transcribe
        rate = 100
        x = np.ones(150 * rate, dtype=np.float32)
        x[55 * rate:55 * rate + 10] = 0
        parts = list(local_transcribe.pieces(x, rate))
        self.assertEqual(sum(len(p) for p in parts), len(x))
        self.assertTrue(all(len(p) <= 60 * rate for p in parts))
        self.assertEqual(len(parts[0]), 55 * rate + 5)


def audio_envelope(token):
    body, ctype = tp.multipart({"token": token, "meeting": "1", "text": "Invented meeting"},
                               [("audio", "m.m4a", "audio/mp4", M4A)])
    lead, tail = body.split(M4A)
    return lead, tail, ctype


def audio_body(lead, tail, size):
    chunk = b"x" * 65536
    count, rest = divmod(size - len(M4A), len(chunk))
    return chain((lead, M4A), repeat(chunk, count), (chunk[:rest], tail))


class MemoryTests(tp.Fixture):
    req, token = tp.HttpTests.req, tp.HttpTests.token

    def test_peak_memory_of_a_60_mib_note_recording(self):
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
            self.sock = sock
            token = self.token()
            size = 60 * 1024 * 1024
            lead, tail, ctype = audio_envelope(token)
            status, _, _ = self.req("POST", "/note", tp.owner(Origin=tp.ORIGIN, **{
                "Content-Type": ctype, "Content-Length": str(len(lead) + size + len(tail))}),
                audio_body(lead, tail, size))
            self.assertEqual(status, 303)
            self.assertEqual(list((self.cfg.state / "voice-queue").glob(".upload-*")), [])
            [stored] = (self.hq / "INBOX" / "attachments").glob("*-voice.m4a")
            self.assertEqual(stored.stat().st_size, size)
            with stored.open("rb") as f:
                self.assertEqual(f.read(len(M4A)), M4A)
                f.seek(-1, os.SEEK_END)
                self.assertEqual(f.read(), b"x")
            hwm = next(int(line.split()[1]) for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines()
                       if line.startswith("VmHWM:")) // 1024
            print(f"\nportal peak RSS for a {size / 1048576:.0f} MiB note recording: {hwm} MiB", file=sys.stderr)
            self.assertLess(hwm, 64)
        finally:
            proc.terminate()
            proc.wait(10)


if __name__ == "__main__":
    unittest.main()
