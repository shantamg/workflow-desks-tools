#!/usr/bin/env python3
'voice'

import argparse
import datetime as dt
import fcntl
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portal  # noqa: E402


if not Path(__file__).with_name("meeting_speakers.py").is_file():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desk"))
from meeting_speakers import speaker_records  # noqa: E402

API = "https://api.assemblyai.com"
KEY_FILE = "~/.config/hq-portal/assemblyai.key"
CREDENTIAL = "assemblyai.key"
SPEECH_MODELS = ["universal-3-5-pro"]
PII_POLICIES = ["phone_number", "email_address", "location", "date_of_birth", "medical_condition",
                "us_social_security_number", "credit_card_number", "banking_information"]
MAX_ATTEMPTS = 6
DELETE_TRIES = 3
BACKOFF = 60
BACKOFF_MAX = 3600
KEY_RETRY = 600
POLL_EVERY = 5
POLL_BUDGET = 25 * 60
TIMEOUT = 120
UPLOAD_TIMEOUT = 1800
STATUS_WAIT = "waiting for key"

SPEECH_DIR = "~/.local/share/demo-relay/speech"
MODEL_FILES = ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
FFMPEG = "/usr/bin/ffmpeg"
HELPER = Path(__file__).resolve().with_name("local_transcribe.py")
LOCAL_TRIES = 3
LOCAL_TIMEOUT_MIN = 10 * 60
LOCAL_CPU_FACTOR = 1.0

LOCAL_THREADS = 2
DECODE_TIMEOUT = 300
DESK_BIN = "~/.local/bin/desk"
FILE_TRIES = 3
FILE_TIMEOUT = 300
PACIFIC = "UTC"


def log(msg):
    print(msg, flush=True)


class Retry(Exception):
    pass


class Refused(Exception):
    pass


class KeyRejected(Exception):
    pass


class LocalMissing(Exception):
    pass


class LocalFailed(Exception):
    pass


def engine(job):

    return job.get("engine") or portal.ENGINE_CLOUD




class Local:


    def __init__(self, speech=SPEECH_DIR, ffmpeg=FFMPEG, timeout=None, threads=LOCAL_THREADS):

        self.speech, self.ffmpeg = Path(os.path.expanduser(speech)), Path(ffmpeg)
        self.timeout, self.threads = timeout, threads

    def missing(self):

        python = self.speech / "venv/bin/python"
        gone = [n for n in MODEL_FILES if not (self.speech / n).is_file()]
        if gone:
            return f"the local model is not installed on hub-node (no {', '.join(gone)} in {self.speech})"
        if not os.access(python, os.X_OK):
            return f"the local model's Python is not installed on hub-node ({python})"
        if not os.access(self.ffmpeg, os.X_OK):
            return f"ffmpeg is not installed on hub-node ({self.ffmpeg})"
        if not HELPER.is_file():
            return f"the transcription helper is missing ({HELPER})"
        return None

    def transcribe(self, audio, workdir):

        why = self.missing()
        if why:
            raise LocalMissing(why)
        with tempfile.TemporaryDirectory(prefix="local-", dir=workdir) as tmp:
            wav = Path(tmp) / "memo.wav"
            out = self._run([str(self.ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i",
                             str(audio), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)],
                            DECODE_TIMEOUT, "ffmpeg could not decode the audio")
            try:
                with wave.open(str(wav)) as w:
                    seconds = w.getnframes() / w.getframerate()
            except (OSError, EOFError, wave.Error):
                raise LocalFailed("ffmpeg made no readable audio") from None
            out = self._run([str(self.speech / "venv/bin/python"), "-I", str(HELPER), str(self.speech), str(wav),
                             str(self.threads)], self.timeout or local_timeout(seconds), "the local model failed")
            return " ".join(out.split()), seconds

    @staticmethod
    def _run(argv, timeout, what):
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise LocalFailed(f"{what}: no answer in {timeout} s") from None
        except OSError as exc:
            raise LocalFailed(f"{what}: {exc.strerror}") from None
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            raise LocalFailed(f"{what} (exit {proc.returncode}" + (f": {portal.one_line(err[-1], 160)})" if err else ")"))
        return proc.stdout.decode("utf-8", "replace")


def local_timeout(seconds):

    return max(LOCAL_TIMEOUT_MIN, 1.5 * seconds * LOCAL_CPU_FACTOR)




def meeting_id(job):

    try:
        from zoneinfo import ZoneInfo
        day = dt.datetime.fromisoformat(job["created"].replace("Z", "+00:00")).astimezone(ZoneInfo(PACIFIC))
    except Exception:
        day = dt.datetime.fromisoformat(job["created"].replace("Z", "+00:00"))
    words = (job.get("filename") or job.get("text") or "").split("\n", 1)[0] or job.get("spoken") or ""
    slug = re.sub(r"[^a-z0-9]+", "-", " ".join(words.split()[:8]).lower()).strip("-")[:60].strip("-")
    return f"{day.date().isoformat()}/{slug or 'meeting'}"


def file_with_desk(desk_bin, desk_id, folder, data):

    try:
        proc = subprocess.run([os.path.expanduser(desk_bin), "meeting", "file", "--desk", desk_id, "--folder", folder],
                              input=data, capture_output=True, timeout=FILE_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise LocalFailed(f"desk meeting file: no answer in {FILE_TIMEOUT} s") from None
    except OSError as exc:
        raise LocalFailed(f"desk meeting file: {exc.strerror}") from None
    out = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    if proc.returncode != 0:
        err = (proc.stderr.decode("utf-8", "replace").strip() or "\n".join(out)).splitlines()
        raise LocalFailed("desk meeting file: " + portal.one_line(err[-1] if err else f"exit {proc.returncode}", 200))
    try:
        res = json.loads(out[-1])
        assert isinstance(res, dict) and res.get("path")
    except (ValueError, IndexError, AssertionError):
        raise LocalFailed("desk meeting file: an unreadable answer") from None
    return res




def read_key(path):

    cred = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred and os.path.isfile(os.path.join(cred, CREDENTIAL)):
        path = os.path.join(cred, CREDENTIAL)
    else:
        path = os.path.expanduser(path)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None, f"no key file ({path})"
        except OSError as exc:
            return None, f"key file unreadable ({exc.strerror})"
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return None, f"key file must be a regular file of this user's, mode 0600 ({path})"
    try:
        with open(path, encoding="ascii") as fh:
            key = fh.read(4096).strip()
    except (OSError, UnicodeDecodeError):
        return None, "key file unreadable"
    if not key or any(c.isspace() or not c.isprintable() for c in key):
        return None, "key file is empty or not one line"
    return key, None




class AssemblyAI:
    def __init__(self, key, base=API):
        u = urlsplit(base)
        if u.scheme != "https" and not (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")):
            raise SystemExit("the API must be https (plain http only to a local test server)")
        self.key, self.u = key, u

    def _scrub(self, text):
        return portal.one_line(text.replace(self.key, "[key]"), 300)

    def call(self, method, path, body=None, ctype=None, length=None, timeout=TIMEOUT, ok404=False):

        cls = http.client.HTTPSConnection if self.u.scheme == "https" else http.client.HTTPConnection
        kw = {"context": ssl.create_default_context()} if self.u.scheme == "https" else {}
        conn = cls(self.u.hostname, self.u.port, timeout=timeout, blocksize=portal.CHUNK, **kw)
        headers = {"Authorization": self.key, "Accept": "application/json", "User-Agent": "hq-portal-voice"}
        if ctype:
            headers["Content-Type"] = ctype
        if length is not None:
            headers["Content-Length"] = str(length)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise Retry(f"{method} {path.split('?')[0]}: {type(exc).__name__}") from None
        finally:
            conn.close()
        text = data.decode("utf-8", "replace")
        if resp.status in (401, 403):
            raise KeyRejected(f"{method} {path.split('?')[0]}: HTTP {resp.status}")
        if resp.status == 404 and ok404:
            return None
        if resp.status == 429 or resp.status >= 500:
            raise Retry(f"{method} {path.split('?')[0]}: HTTP {resp.status} {self._scrub(text)}")
        if not 200 <= resp.status < 300:
            raise Refused(f"{method} {path.split('?')[0]}: HTTP {resp.status} {self._scrub(text)}")
        try:
            return json.loads(text) if text.strip() else {}
        except ValueError:
            raise Retry(f"{method} {path.split('?')[0]}: an answer that is not JSON") from None

    def upload(self, path):

        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            out = self.call("POST", "/v2/upload", fh, "application/octet-stream", size, timeout=UPLOAD_TIMEOUT)
        url = out.get("upload_url")
        if not isinstance(url, str) or not url:
            raise Retry("POST /v2/upload: no upload_url in the answer")
        return url

    def create(self, params):
        out = self.call("POST", "/v2/transcript", json.dumps(params).encode(), "application/json")
        if not isinstance(out.get("id"), str) or not out["id"]:
            raise Retry("POST /v2/transcript: no id in the answer")
        return out["id"]

    def get(self, tid):
        return self.call("GET", f"/v2/transcript/{tid}")

    def find(self, upload_url):

        out = self.call("GET", "/v2/transcript?" + urlencode({"limit": 200}))
        for t in out.get("transcripts") or []:
            if isinstance(t, dict) and t.get("audio_url") == upload_url and isinstance(t.get("id"), str):
                return t["id"]
        return None

    def delete(self, tid):

        return self.call("DELETE", f"/v2/transcript/{tid}", ok404=True) or {}


def request_params(job):

    params = {"audio_url": job["upload_url"], "speech_models": SPEECH_MODELS, "speaker_labels": True,
              "redact_pii": True, "redact_pii_policies": PII_POLICIES, "redact_pii_sub": "entity_name"}
    speakers = job.get("speakers")
    if isinstance(speakers, int) and not isinstance(speakers, bool):
        params["speakers_expected"] = speakers
    if job.get("keyterms_prompt"):
        params["keyterms_prompt"] = job["keyterms_prompt"]
    if job.get("redact_pii") is False:
        for key in ("redact_pii", "redact_pii_policies", "redact_pii_sub"):
            del params[key]
    return params




def clock(ms):

    s = int(ms or 0) // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def transcript_text(result):

    lines = [f"[{clock(u.get('start'))}] Speaker {u.get('speaker') or '?'}: {' '.join(str(u.get('text') or '').split())}"
             for u in result.get("utterances") or [] if isinstance(u, dict) and str(u.get("text") or "").strip()]
    if not lines and str(result.get("text") or "").strip():
        lines = [f"[{clock(0)}] Speaker ?: {' '.join(str(result['text']).split())}"]
    return "\n".join(lines)


def spoken_title(result):
    for u in result.get("utterances") or []:
        if isinstance(u, dict) and str(u.get("text") or "").strip():
            return " ".join(str(u["text"]).split())
    return " ".join(str(result.get("text") or "").split())


def write_private(path, data):

    tmp = path.with_name(f".voice-{os.getpid()}-{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)




class Spool:
    def __init__(self, state):
        self.root = Path(state) / portal.VOICE_QUEUE
        self.new, self.jobs = self.root / "new", self.root / "jobs"

    def take_new(self):

        self.jobs.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path in sorted(self.new.glob("*.json")) if self.new.is_dir() else []:
            if not portal.NONCE_RE.match(path.stem):
                continue
            try:
                os.link(path, self.jobs / path.name)
            except FileExistsError:
                pass
            path.unlink()

    def all(self):
        out = []
        for path in sorted(self.jobs.glob("*.json")) if self.jobs.is_dir() else []:
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                log(f"{path.name}: unreadable job, skipped")
                continue
            if isinstance(job, dict) and job.get("id") == path.stem:
                out.append(job)
        return out

    def save(self, job):
        write_private(self.jobs / f"{job['id']}.json", json.dumps(job, ensure_ascii=False, indent=1).encode())


def finished(job):
    return bool(job.get("delivered_at")) and (not job.get("transcript_id") or bool(job.get("vendor_deleted_at")))


def backoff(n):
    return min(BACKOFF * 2 ** max(n - 1, 0), BACKOFF_MAX)


class Worker:
    def __init__(self, hq, state, key_path=KEY_FILE, api=API, kick=False, now=time.time, sleep=time.sleep,
                 poll_every=POLL_EVERY, poll_budget=POLL_BUDGET, client=None, local=None, filer=None,
                 desk_bin=DESK_BIN):

        self.hq, self.state = Path(hq), Path(state)
        self.spool = Spool(state)
        self.att = self.hq / "INBOX" / portal.ATTACHMENTS
        self.key_path, self.api_base, self.kick = key_path, api, kick
        self.now, self.sleep = now, sleep
        self.poll_every, self.poll_budget = poll_every, poll_budget
        self.client = client
        self.local = local or Local()
        self.filer = filer or (lambda desk_id, folder, data: file_with_desk(desk_bin, desk_id, folder, data))

    def run(self):

        self.spool.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.spool.root / ".lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log("another run is going; this one stops")
                return 0
            self.spool.take_new()
            if self.client is not None:
                api, why = self.client, None
            else:
                key, why = read_key(self.key_path)
                api = AssemblyAI(key, self.api_base) if key else None
            changed = 0
            for job in self.spool.all():
                if finished(job):
                    continue
                before = json.dumps(job, sort_keys=True)
                self.advance(job, api, why)
                if json.dumps(job, sort_keys=True) != before:
                    changed += 1
            return changed

    def save(self, job, **fields):
        job.update(fields)
        self.spool.save(job)

    def advance(self, job, api, why):
        now = self.now()
        if not job.get("transcribed_at") and not job.get("failed") and engine(job) == portal.ENGINE_LOCAL:
            if (job.get("next_at") or 0) > now or not self.transcribe_local(job):
                return
        elif not job.get("transcribed_at") and not job.get("failed"):
            if api is None:
                if job.get("status") != STATUS_WAIT or job.get("waiting") != why:
                    self.save(job, status=STATUS_WAIT, waiting=why)
                    log(f"{job['id'][:8]} waiting for key: {why}")
                return
            if job.get("status") == STATUS_WAIT and not job.get("key_rejected_at"):
                self.save(job, status="transcribing", waiting=None)
            if (job.get("next_at") or 0) > now:
                return
            if not self.transcribe(job, api):
                return
        if job.get("transcript_id") and not job.get("vendor_deleted_at"):
            if api is not None and (job.get("delete_next_at") or 0) <= now:
                self.delete_vendor_copy(job, api)
        if not self.meeting_settled(job):
            if (job.get("file_next_at") or 0) > now or not self.file_meeting(job):
                return
        if not job.get("delivered_at") and (job.get("vendor_deleted_at") or not job.get("transcript_id")
                                            or (job.get("delete_attempts") or 0) >= DELETE_TRIES):
            self.deliver(job)

    def transcribe_local(self, job):

        jid = job["id"][:8]
        n = (job.get("attempts") or 0) + 1
        if n > LOCAL_TRIES:
            return self.local_gave_up(job, n - 1, "the worker stopped during the transcription")
        self.save(job, attempts=n)
        try:
            text, seconds = self.local.transcribe(self.att / job["audio"], self.spool.root)
            if not text:
                raise LocalMissing("the local model heard no speech")
        except LocalMissing as exc:
            self.save(job, failed=str(exc), last_error=str(exc), status="failed")
            log(f"{jid} local transcription impossible: {exc}")
            return True
        except Exception as exc:
            why = str(exc) if isinstance(exc, LocalFailed) else f"{type(exc).__name__}: {exc}"
            if n >= LOCAL_TRIES:
                return self.local_gave_up(job, n, why)
            self.save(job, last_error=why, next_at=self.now() + backoff(n))
            log(f"{jid} local try {n} failed, again in {backoff(n)} s: {why}")
            return False
        base = self.att / job["audio"].rsplit(".", 1)[0]
        write_private(base.with_name(base.name + ".transcript.txt"), (text + "\n").encode())
        self.save(job, transcribed_at=portal.iso(self.now()), duration=round(seconds, 1),
                  spoken=portal.one_line(text, 120), last_error=None, status="transcribing")
        log(f"{jid} transcribed on this machine ({seconds:.0f} s of audio)")
        return True

    def local_gave_up(self, job, n, why):
        self.save(job, last_error=why, status="failed", failed=f"the local transcription failed {n} times: {why}")
        log(f"{job['id'][:8]} local transcription gave up after {n} tries: {why}")
        return True

    @staticmethod
    def meeting_settled(job):

        return (not job.get("meeting") or bool(job.get("failed")) or not job.get("transcribed_at")
                or not job.get("desk") or bool(job.get("filed")) or bool(job.get("file_failed")))

    def meeting_folder(self, job):

        base = self.att / job["audio"].rsplit(".", 1)[0]
        folder = self.att / f"{job['id']}-meeting"
        if (folder / "transcript.metadata.json").is_file():
            return folder
        portal.private_attachments(folder)
        result = json.loads(Path(f"{base}.transcript.json").read_text(encoding="utf-8"))
        labels = sorted({str(u["speaker"]) for u in result.get("utterances") or []
                         if isinstance(u, dict) and u.get("speaker") and str(u["speaker"]).strip()})
        speakers = speaker_records(labels)
        mid = meeting_id(job)
        typed = job.get("text") or ""
        meta = {"title": job.get("filename") and job["title"] or (portal.title_of(typed) if typed.strip() else "Meeting"), "meeting_date": mid.split("/")[0],
                "filing_date": portal.iso(self.now())[:10], "date_basis": "upload time (Pacific)",
                "timezone": PACIFIC, "source": "Send to HQ Shortcut" if job.get("shortcut") else "HQ portal voice memo, Meeting ticked",
                "source_audio": str(self.att / job["audio"]), "transcribed_at": job.get("transcribed_at"),
                "transcriber": "AssemblyAI universal-3-5-pro (speaker labels, PII redacted)",
                "files": ["transcript.txt", "transcript.json", "transcript.metadata.json"],
                "participants": [], "speakers": speakers,
                "portal_recording": job["id"], "speaker_details": portal.speaker_details(job),
                "speaker_warning": job.get("speaker_warning", False)}
        for ext in ("txt", "json"):
            write_private(folder / f"transcript.{ext}", Path(f"{base}.transcript.{ext}").read_bytes())
        write_private(folder / "transcript.metadata.json", json.dumps(meta, ensure_ascii=False, indent=1).encode())
        return folder

    def file_meeting(self, job):

        jid = job["id"][:8]
        folder = self.meeting_folder(job)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name in ("transcript.txt", "transcript.json", "transcript.metadata.json"):
                tar.add(folder / name, arcname=name)
        try:
            res = self.filer(job["desk"], meeting_id(job), buf.getvalue())
        except LocalFailed as exc:
            n = (job.get("file_attempts") or 0) + 1
            if n >= FILE_TRIES:
                self.save(job, file_attempts=n, file_error=str(exc), file_failed=f"failed {n} times: {exc}")
                log(f"{jid} filing the meeting gave up after {n} tries: {exc}")
                return True
            self.save(job, file_attempts=n, file_error=str(exc), file_next_at=self.now() + backoff(n))
            log(f"{jid} filing the meeting failed (try {n}), again in {backoff(n)} s: {exc}")
            return False
        self.save(job, filed={"meeting": res.get("meeting"), "machine": res.get("machine"), "path": res["path"]},
                  filed_at=portal.iso(self.now()), file_error=None)
        log(f"{jid} filed as meeting {res.get('meeting')} at {res.get('machine')}")
        return True

    def transcribe(self, job, api):

        jid = job["id"][:8]
        try:
            if not job.get("upload_url"):
                url = api.upload(self.att / job["audio"])
                self.save(job, upload_url=url, uploaded_at=portal.iso(self.now()), status="transcribing")
                log(f"{jid} uploaded")
            if not job.get("transcript_id"):
                tid = api.find(job["upload_url"]) if job.get("create_sent_at") else None
                if tid:
                    log(f"{jid} found the transcript an interrupted run created")
                else:
                    marker, lock_path = portal.speaker_decision(self.state, job["id"])
                    with open(lock_path, "a") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        if not job.get("create_sent_at") and marker.exists() and job.get("proposed_speakers"):
                            job["speakers"] = job["proposed_speakers"]
                        self.save(job, create_sent_at=portal.iso(self.now()))
                    tid = api.create(request_params(job))
                self.save(job, transcript_id=tid)
                log(f"{jid} transcript created")
            result = self.poll(api, job["transcript_id"])
            if result is None:
                return False
            if result.get("status") == "error":
                raise Refused("AssemblyAI could not transcribe it: " + portal.one_line(str(result.get("error")), 200))
            base = self.att / job["audio"].rsplit(".", 1)[0]
            write_private(base.with_name(base.name + ".transcript.json"),
                          json.dumps(result, ensure_ascii=False, indent=1).encode())
            text = transcript_text(result)
            if not text:
                raise Refused("the transcript is empty: AssemblyAI heard no speech")
            write_private(base.with_name(base.name + ".transcript.txt"), (text + "\n").encode())
            duration = result.get("audio_duration")
            speaker_warning = (job.get("speakers", portal.SPEAKERS_AUTO) == portal.SPEAKERS_AUTO
                               and (job.get("shortcut") or job.get("meeting"))
                               and isinstance(duration, (int, float))
                               and duration > job.get("unknown_speaker_seconds", 600))
            self.save(job, transcribed_at=portal.iso(self.now()), duration=duration,
                      transcript_sha256=hashlib.sha256((text + "\n").encode()).hexdigest(),
                      speaker_warning=bool(speaker_warning),
                      meeting=bool(job.get("meeting") or (job.get("shortcut") and speaker_warning)),
                      spoken=portal.one_line(spoken_title(result), 120), key_rejected_at=None, last_error=None)
            log(f"{jid} transcribed")
            return True
        except KeyRejected as exc:
            self.save(job, status=STATUS_WAIT, waiting="AssemblyAI refused the key", key_rejected_at=portal.iso(self.now()),
                      next_at=self.now() + KEY_RETRY, last_error=str(exc))
            log(f"{jid} key refused: {exc}")
            return False
        except Refused as exc:
            self.save(job, failed=str(exc), last_error=str(exc), status="failed")
            log(f"{jid} failed: {exc}")
            return True
        except Retry as exc:
            n = (job.get("attempts") or 0) + 1
            if n >= MAX_ATTEMPTS:
                self.save(job, attempts=n, last_error=str(exc), status="failed",
                          failed=f"gave up after {n} tries: {exc}")
                log(f"{jid} gave up after {n} tries: {exc}")
                return True
            self.save(job, attempts=n, last_error=str(exc), next_at=self.now() + backoff(n))
            log(f"{jid} try {n} failed, again in {backoff(n)} s: {exc}")
            return False

    def poll(self, api, tid):

        start = self.now()
        while True:
            result = api.get(tid)
            if result.get("status") in ("completed", "error"):
                return result
            if self.now() - start >= self.poll_budget:
                return None
            self.sleep(self.poll_every)

    def delete_vendor_copy(self, job, api):
        jid = job["id"][:8]
        try:
            out = api.delete(job["transcript_id"])
        except (Retry, Refused, KeyRejected) as exc:
            n = (job.get("delete_attempts") or 0) + 1
            self.save(job, delete_attempts=n, delete_error=str(exc), delete_next_at=self.now() + backoff(n))
            log(f"{jid} DELETE failed (try {n}), again in {backoff(n)} s: {exc}")
            return
        self.save(job, vendor_deleted_at=portal.iso(self.now()), delete_error=None,
                  vendor_after_delete=portal.one_line(str(out.get("audio_url") or "gone (404)"), 100))
        log(f"{jid} AssemblyAI copy deleted (transcript and uploaded audio)")

    def note_text(self, job):

        typed = job.get("text") or ""
        audio = self.att / job["audio"]
        base = str(audio).rsplit(".", 1)[0]
        local, meeting = engine(job) == portal.ENGINE_LOCAL, bool(job.get("meeting"))
        if job.get("failed"):
            title = job["title"] if job.get("filename") else (
                "Voice memo, transcription failed" + (f": {portal.title_of(typed)}" if typed else ""))
            body = f"Voice memo: the transcription failed ({job['failed']}). There is no transcript."
            if local:
                body += (" It was not sent to AssemblyAI. The audio is kept (below); it can be transcribed "
                         "once the local model works on hub-node.")
        else:
            title = job.get("title") or "Voice memo"
            if title == "Voice memo" and job.get("spoken"):
                title = "Voice memo: " + job["spoken"]
            if meeting and not job.get("filename"):
                title = "Meeting" + title[len("Voice memo"):] if title.startswith("Voice memo") else "Meeting: " + title
            body = Path(base + ".transcript.txt").read_text(encoding="utf-8").rstrip("\n")
        title = portal.one_line(title, portal.TITLE_LEN)
        files = [f"- audio: `{audio}`"]
        if not job.get("failed"):
            files.append(f"- transcript: `{base}.transcript.txt`")
            if not local:
                files.append(f"- AssemblyAI's full result (words and utterances with times): `{base}.transcript.json`")
        dur = f", {clock((job.get('duration') or 0) * 1000)}" if job.get("duration") else ""
        if local:
            about = (f"## Voice memo\n\nA note from the owner, uploaded through the portal{dur}; "
                     + ("not transcribed. " if job.get("failed") else
                        "transcribed on hub-node by the local model (Parakeet V3), word for word, with no speaker "
                        "labels and no redaction. ")
                     + "Nothing was sent out.\n\n" + "\n".join(files))
        else:
            if job.get("vendor_deleted_at"):
                vendor = f"AssemblyAI's copy (transcript and uploaded audio) was deleted at {job['vendor_deleted_at']}."
            elif job.get("transcript_id"):
                vendor = (f"Deleting AssemblyAI's copy failed {job.get('delete_attempts')} times "
                          f"({job.get('delete_error')}); the worker keeps trying.")
            elif job.get("upload_url"):
                vendor = ("No transcript was made, so the uploaded audio could not be deleted with one; "
                          "AssemblyAI deletes such uploads within 24 to 48 hours.")
            else:
                vendor = "Nothing was sent to AssemblyAI."
            if job.get("shortcut"):
                source = "A meeting uploaded through Send to HQ" if meeting else "Uploaded through Send to HQ"
            else:
                source = "A meeting (Meeting was ticked), uploaded through the portal" if meeting else "Uploaded through the portal"
            about = (f"## Voice memo\n\n{source}{dur}; transcribed by AssemblyAI. Each line is "
                     "[h:mm:ss from the start] Speaker letter: words. Phone numbers, emails, places, dates of birth, "
                     f"medical, ID and bank details are redacted (shown as their kind).\n\n" + "\n".join(files)
                     + f"\n\n{vendor}")
        if meeting and not job.get("failed"):
            filed = job.get("filed")
            if filed:
                body = (f"Filed as meeting `{filed.get('meeting')}` at {filed.get('machine')}:`{filed['path']}`; "
                        "its review is queued at that desk (meeting intake). The transcript is in that folder.")
            else:
                folder = self.meeting_folder(job)
                to = job["desk"] if job.get("file_failed") else "<machine:path of the desk>"
                how = (f"`tar c -C {folder} . | desk meeting file --desk {to} --folder {meeting_id(job)} "
                       f"--portal-recording {job['id']}`")
                if job.get("file_failed"):
                    lead = f"Filing this meeting at {job.get('for') or job['desk']} {job['file_failed']}. File it by hand: "
                else:
                    lead = "A meeting for HQ to route. Once routed, file it at that desk (meeting intake): "
                body = lead + how + "\n\n" + body
        details = portal.speaker_details(job)
        text = (typed + "\n\n" if typed else "") + "\n\n".join([body, *details, about])
        return title, text + portal.image_lines(job.get("images") or [], portal.Attachments(_Cfg(self.hq)))

    def deliver(self, job):
        inbox = self.hq / "INBOX"
        name = job["file"]
        if not ((inbox / name).exists() or (inbox / "triaged" / name).exists()):
            title, text = self.note_text(job)
            fields = {"title": title, "from": "owner", "via": "portal", "machine": job.get("machine") or "local",
                      "date": job["created"][:10], "created": job["created"], "kind": job["kind"],
                      "nonce": job["id"], "living_with": "yes" if job.get("living_with") else None,
                      "due": job.get("due"), "for": job.get("for"), "images": len(job.get("images") or []) or None,
                      "recording": job["id"], "audio_state": job.get("audio_state", "kept"),
                      "voice": "transcription failed" if job.get("failed") else "transcribed",
                      "transcribed_by": "hub-node (local)" if engine(job) == portal.ENGINE_LOCAL else "AssemblyAI",
                      "meeting": (job.get("meeting") or None) and (
                          f"filed {job['filed']['machine']}:{job['filed']['path']}" if job.get("filed")
                          else "not filed" if job.get("file_failed") or job.get("failed") else "to file")}
            tmp = inbox / f".voice-{os.getpid()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(portal.note_markdown(fields, text))
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.link(tmp, inbox / name)
                except FileExistsError:
                    pass
            finally:
                os.unlink(tmp)
            job["title"] = title
        self.save(job, delivered_at=portal.iso(self.now()), status="failed" if job.get("failed") else "delivered")
        log(f"{job['id'][:8]} delivered as INBOX/{name}")
        if self.kick:
            try:
                subprocess.run(["systemctl", "--user", "start", "--no-block", "desk-deliver.service"],
                               timeout=30, check=False, capture_output=True)
            except (OSError, subprocess.TimeoutExpired):
                pass


class _Cfg:

    def __init__(self, hq):
        self.hq = hq


def main(argv=None):
    ap = argparse.ArgumentParser(description="HQ portal: voice memo worker")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--hq", required=True)
    r.add_argument("--state", required=True)
    r.add_argument("--key", default=KEY_FILE)
    r.add_argument("--api", default=API, help=argparse.SUPPRESS)
    r.add_argument("--kick", action="store_true", help="start desk-deliver.service after a note is written")
    r.add_argument("--speech", default=SPEECH_DIR, help=f"the local model's folder (default {SPEECH_DIR})")
    r.add_argument("--ffmpeg", default=FFMPEG, help=f"default {FFMPEG}")
    r.add_argument("--desk-bin", dest="desk_bin", default=DESK_BIN, help=f"desk, to file meetings (default {DESK_BIN})")
    s = sub.add_parser("status")
    s.add_argument("--state", required=True)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        for job in Spool(os.path.expanduser(args.state)).all():
            step = ("delivered" if job.get("delivered_at") else "transcribed" if job.get("transcribed_at")
                    else "created" if job.get("transcript_id") else "uploaded" if job.get("upload_url") else "queued")
            vendor = ("vendor copy deleted" if job.get("vendor_deleted_at") else
                      f"vendor DELETE pending ({job.get('delete_attempts') or 0} failed)" if job.get("transcript_id")
                      else "orphan upload" if job.get("upload_url") else "nothing sent")
            if engine(job) == portal.ENGINE_LOCAL:
                vendor = "local model, nothing sent"
            if job.get("meeting"):
                vendor += " · meeting " + ("filed" if job.get("filed") else "not filed" if job.get("file_failed")
                                           else "to file" if job.get("desk") else "for HQ to file")
            print(f"{job['id']} {job.get('status')} · {step} · {vendor} · {job.get('last_error') or ''}".rstrip(" ·"))
        return 0
    os.umask(0o077)
    w = Worker(os.path.expanduser(args.hq), os.path.expanduser(args.state), args.key, args.api, args.kick,
               local=Local(args.speech, args.ffmpeg), desk_bin=args.desk_bin)
    n = w.run()
    if n:
        log(f"{n} job(s) moved on")
    return 0


if __name__ == "__main__":
    sys.exit(main())
