#!/usr/bin/env python3
'portal'

import argparse
import fcntl
import base64
import calendar
import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import html
import importlib.util
import json
import math
import os
import re
import secrets
import socketserver
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

KINDS = ("note", "idea", "reminder", "task")
MAX_BODY = 16 * 1024
MAX_IMAGE = 10 * 1024 * 1024
MAX_IMAGES = 8
MAX_UPLOAD = 25 * 1024 * 1024
ATTACHMENTS = "attachments"
CHAT_NOTES = "chat-notes.jsonl"
IMAGE_TYPES = {"jpg": "image/jpeg", "png": "image/png", "heic": "image/heic", "webp": "image/webp",
               "gif": "image/gif"}
IMAGE_NAME_RE = re.compile(r"^[0-9a-f]{24}-[1-9][0-9]{0,2}\.(?:jpg|png|heic|webp|gif)$")
DOC_NAME_RE = re.compile(r"^[0-9a-f]{24}-1\.md$")
MAX_DOC = 1024 * 1024
MEETING_MAX = 300 * 1024 * 1024
DISK_FLOOR = 1024 ** 3
CHUNK = 1024 * 1024
SLOW_WINDOW = 60
SLOW_BYTES = 64 * 1024
SOCKET_TIMEOUT = 20
REFUSAL_DRAIN = 64 * 1024
UNSIZED_PAUSE = 1
UPLOAD_PREFIX = ".upload-"
AUDIO_FIELD = "audio"
VOICE_QUEUE = "voice-queue"
SPEAKER_WARNING = "speaker count unknown: confirm the attendees"
SPEAKERS_AUTO = "auto"
ENGINE_LOCAL = "local"
ENGINE_CLOUD = "assemblyai"
MAX_TEXT = 8000


MAX_REMINDER_BODY = 2 * MAX_TEXT * 12 + 4096
TITLE_LEN = 80
TOKEN_TTL = 30 * 86400
RECENT = 20
NONCE_RE = re.compile(r"^[0-9a-f]{24}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
WATCH_INTERVAL = 1.0
HEARTBEAT = 20
MAX_STREAMS = 8
STREAM_SECONDS = 15 * 60
CHAT_QUEUE = "chat-queue"
CHAT_WAIT = 15
CHAT_EXPIRE = 300
CHAT_CLIENT_MS = 20000
CHAT_POLL = 0.2
TME_URL = re.compile(r"https://t\.me/[A-Za-z0-9_/]+")
CHAT_LOCK = threading.Lock()
SHORTCUT_CLIENT = "shortcut"
SHORTCUT_HQ = {"id": "hq", "label": "HQ decides"}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SHORTCUT_ERRORS = {400: "bad_request", 403: "forbidden", 404: "not_found", 405: "method_not_allowed",
                   409: "request_reused", 411: "length_required", 413: "too_large", 507: "no_space"}
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f  ]")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; "
                               "img-src 'self' blob:; manifest-src 'self'; connect-src 'self'; worker-src 'self'; "
                               "form-action 'self' https://t.me; "
                               "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",


    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",

    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
}


GZIP_MIN = 1024
GZIP_TYPES = {"text/html", "text/css", "text/javascript", "text/plain", "application/json",
              "application/manifest+json", "image/svg+xml"}



FLOW_DRAWN = re.compile(rb'"now": \d+|data-events="[^"]*"|name="token" value="[^"]*"')


def accepts_gzip(headers):

    wildcard = False
    for part in (headers.get("Accept-Encoding") or "").split(","):
        name, sep, params = part.strip().partition(";")
        name = name.strip().lower()
        if name not in ("gzip", "*"):
            continue
        q = re.fullmatch(r"q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", params.strip(), re.I)
        accepted = not sep or bool(q and float(q[1]) > 0)
        if name == "gzip":
            return accepted
        wildcard = accepted
    return wildcard


def log(msg):
    sys.stderr.write(msg[:300].replace("\n", " ") + "\n")
    sys.stderr.flush()


def utc(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


def iso(ts):
    return utc(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ts(text):
    try:
        return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def one_line(text, limit):
    text = " / ".join(line.strip() for line in str(text or "").splitlines() if line.strip())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def fmt_age(seconds):
    if seconds is None:
        return "?"
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes} min"
    hours = seconds / 3600
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} d"




class Config:
    def __init__(self, data, hq, state):
        self.viewers = {v.strip().lower() for v in data["viewers"]}
        self.viewer_ips = set(data["viewer_ips"])
        if not self.viewers or not self.viewer_ips:
            raise SystemExit("config needs at least one viewer and one viewer IP")
        self.origin = data["origin"].rstrip("/")
        self.machine = data["machine"]
        self.unknown_speaker_minutes = float(data.get("unknown_speaker_minutes", 10))
        self.meeting_max = int(data.get("meeting_max_mb") or MEETING_MAX // 1048576) * 1048576

        self.owner_names = [str(n) for n in data.get("owner_names") or [] if str(n).strip()]
        self.voice_review = data.get("voice_review") is True

        self.voice_review_real = self.voice_review and data.get("voice_review_real") is True
        self.hq = Path(hq)
        self.state = Path(state)

    @classmethod
    def load(cls, path, hq, state):
        with open(path) as fh:
            return cls(json.load(fh), hq, state)




def client_ip(headers):

    xff = headers.get("X-Forwarded-For") or ""
    return xff.split(",")[-1].strip() or None


def access_ok(headers, cfg):

    login = (headers.get("Tailscale-User-Login") or "").strip().lower()
    return login in cfg.viewers and client_ip(headers) in cfg.viewer_ips


def same_origin(headers, cfg):

    if (headers.get("Origin") or "").rstrip("/") != cfg.origin:
        return False
    site = headers.get("Sec-Fetch-Site")
    return site is None or site == "same-origin"


def not_cross_site(headers, cfg):

    origin = headers.get("Origin")
    if origin is not None and origin.rstrip("/") != cfg.origin:
        return False
    site = headers.get("Sec-Fetch-Site")
    return site is None or site == "same-origin"


def shortcut_client(headers, cfg):

    if (headers.get("X-HQ-Client") or "").strip() != SHORTCUT_CLIENT:
        return False
    origin = headers.get("Origin")
    if origin is not None and origin.rstrip("/") != cfg.origin:
        return False
    return headers.get("Sec-Fetch-Site") in (None, "same-origin", "none")


def load_secret(state, name="form-key"):

    path = Path(state) / name
    try:
        return path.read_bytes()
    except FileNotFoundError:
        pass


    key = secrets.token_bytes(32)
    tmp = path.with_name(f".{name}-{secrets.token_hex(6)}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
        fh.write(key)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.link(tmp, path)
    except FileExistsError:
        return path.read_bytes()
    finally:
        tmp.unlink()
    return key


def issue_token(key, now):
    payload = f"{int(now)}.{secrets.token_hex(12)}"
    return payload + "." + hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()[:32]


def check_token(key, token, now):

    parts = (token or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit() or not NONCE_RE.match(parts[1]):
        return None
    want = hmac.new(key, f"{parts[0]}.{parts[1]}".encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(want, parts[2]):
        return None
    if not (0 <= now - int(parts[0]) <= TOKEN_TTL):
        return None
    return parts[1]




class Invalid(Exception):

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status




HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx"}


def image_type(data):

    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp":
        size = int.from_bytes(data[:4], "big")
        if 16 <= size <= min(len(data), 4096) and size % 4 == 0:
            major = data[8:12]
            compatible = {data[i:i + 4] for i in range(16, size, 4)}
            if major in HEIF_BRANDS or (major in (b"mif1", b"msf1") and compatible & HEIF_BRANDS):
                return "heic"
    return None


def check_images(files):

    if len(files) > MAX_IMAGES:
        raise Invalid(f"That is {len(files)} images; the limit is {MAX_IMAGES} at a time.", 413)
    out = []
    for n, data in enumerate(files, 1):
        if len(data) > MAX_IMAGE:
            raise Invalid(f"Image {n} is {len(data) / 1048576:.1f} MB; the limit is "
                          f"{MAX_IMAGE // 1048576} MB per image.", 413)
        ext = image_type(data)
        if ext is None:
            raise Invalid(f"Image {n} is not a JPEG, PNG, HEIC, WebP or GIF image.", 415)
        out.append((ext, data))
    return out




MP4_AUDIO_BRANDS = {b"M4A ", b"M4B ", b"mp41", b"mp42", b"isom", b"iso2", b"iso5", b"iso6", b"3gp4", b"3gp5",
                    b"3gp6", b"3g2a", b"qt  ", b"dash", b"MSNV", b"avc1"}


def audio_type(data):

    if data[4:8] == b"ftyp" and data[8:12] in MP4_AUDIO_BRANDS:
        return "m4a"
    if data[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    if data[:4] == b"OggS":
        return "ogg"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"fLaC":
        return "flac"
    if data[:3] == b"ID3":
        return "mp3"
    if len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0:
        return "aac" if data[1] & 0x06 == 0 else "mp3"
    return None


BAD_AUDIO = "The voice memo is not an audio file this page takes (m4a, mp3, wav, WebM, Ogg, FLAC)."


def audio_limit_message(limit):
    return f"The voice memo is over {limit // 1048576} MB. Split the recording, then use the Send to HQ Shortcut."


def write_file(directory, name, content):

    tmp = directory / f".portal-{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, directory / name)
        except FileExistsError:
            pass
    finally:
        os.unlink(tmp)
    return directory / name


def place_file(directory, name, src):

    try:
        os.link(src, directory / name)
    except FileExistsError:
        pass
    except OSError:
        tmp = directory / f".portal-{secrets.token_hex(6)}.tmp"
        try:
            with open(src, "rb") as fin, os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                                                   "wb") as fout:
                while piece := fin.read(CHUNK):
                    fout.write(piece)
                fout.flush()
                os.fsync(fout.fileno())
            try:
                os.link(tmp, directory / name)
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
    return directory / name


def read_voice_job(state, nonce):
    root = Path(state) / VOICE_QUEUE


    for sub in ("jobs", "new", "jobs"):
        try:
            return json.loads((root / sub / f"{nonce}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            return None
    return None


def speaker_decision(state, nonce):
    root = Path(state) / VOICE_QUEUE
    return root / "speaker-confirmations" / nonce, root / f"{nonce}.speaker-lock"


def private_attachments(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def recording_filename(value):
    name = (value or "").replace(chr(92), "/").rsplit("/", 1)[-1]
    return " ".join(CONTROL_RE.sub(" ", name).split())[:TITLE_LEN]


def filename_speakers(filename):
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", filename)
    people = stem.rsplit(" - ", 1)[-1]
    if people == stem and re.search(r"\b(?:voice|memo|meeting|recording|sync|new)\b", stem, re.I):
        return None
    names = re.split(r"\s*,\s*", people) if "," in people else people.split()
    if (2 <= len(names) <= 10 and len(set(names)) == len(names)
            and all(re.fullmatch(r"[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?: [A-Z][a-z]+)*", n) for n in names)):
        return len(names)
    return None


def speaker_details(job):
    proposed = job.get("proposed_speakers")
    return ([f"speakers: {proposed} (from the file name)"] if proposed else []) + (
        [SPEAKER_WARNING] if job.get("speaker_warning") else [])


class Attachments:


    def __init__(self, cfg):
        self.dir = Path(os.path.abspath(cfg.hq)) / "INBOX" / ATTACHMENTS

    def save(self, nonce, images):

        if not images:
            return []
        private_attachments(self.dir)
        names, n = [], 0
        for ext, data in images:
            tmp = self.dir / f".portal-{secrets.token_hex(6)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                while True:
                    n += 1
                    name = f"{nonce}-{n}.{ext}"
                    if not IMAGE_NAME_RE.match(name):
                        raise Invalid("Too many images under one form token. Reload.")
                    try:
                        os.link(tmp, self.dir / name)
                        break
                    except FileExistsError:
                        continue
            finally:
                os.unlink(tmp)
            names.append(name)
        return names

    def abs_path(self, name):
        return str(self.dir / name)

    def find(self, name):

        if not isinstance(name, str) or not IMAGE_NAME_RE.match(name):
            return None
        path = self._regular(name)
        return path and (path, IMAGE_TYPES[name.rsplit(".", 1)[1]])

    def find_doc(self, name):

        if not isinstance(name, str) or not DOC_NAME_RE.match(name):
            return None
        return self._regular(name)

    def _regular(self, name):
        path = self.dir / name
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode) or path.resolve().parent != self.dir.resolve():
            return None
        return path


def image_lines(names, attachments):

    if not names:
        return ""
    rows = "".join(f"- ![image {i}]({ATTACHMENTS}/{n}) `{attachments.abs_path(n)}`\n"
                   for i, n in enumerate(names, 1))
    return (f"\n\n## Images ({len(names)})\n\nIn INBOX/{ATTACHMENTS}/ on hub-node (the link is relative to "
            f"INBOX/; the path stays right after the note is moved):\n\n{rows}").rstrip("\n")




BOUNDARY_RE = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{0,69}[0-9A-Za-z'()+_,\-./:=?]$")
PARAM_RE = re.compile(r';\s*([A-Za-z0-9_.*-]+)\s*=\s*(?:"((?:[^"\\\r\n]|\\.)*)"|([^;\s"]*))')
FILE_FIELD = "images"
TEXT_FIELDS = ("token", "kind", "text", "due", "desk", "ask", "asked_at", "choice", "meeting", "back",
               "living_with", "re", "speakers")


def header_params(value):

    head, _, rest = value.partition(";")
    params = {}
    for m in PARAM_RE.finditer(";" + rest):
        key = m.group(1).lower()
        val = m.group(2) if m.group(2) is not None else m.group(3)
        if m.group(2) is not None:
            val = re.sub(r"\\(.)", r"\1", val)
        params.setdefault(key, val)
    return head.strip().lower(), params


def boundary_of(content_type):
    _, params = header_params(content_type)
    boundary = params.get("boundary") or ""
    if not BOUNDARY_RE.match(boundary):
        raise ValueError("bad multipart boundary")
    return boundary


def parse_multipart(body, boundary, max_parts=MAX_IMAGES + len(TEXT_FIELDS) + 4):

    delim = b"\r\n--" + boundary.encode("ascii")
    pieces = (b"\r\n" + body).split(delim)
    if pieces[0]:
        raise ValueError("text before the first boundary")
    out, closed = [], False
    for piece in pieces[1:]:
        if piece.startswith(b"--"):
            closed = True
            break
        eol = piece.find(b"\r\n")
        if eol < 0 or piece[:eol].strip(b" \t"):
            raise ValueError("boundary not followed by a line end")
        head, sep, content = piece[eol + 2:].partition(b"\r\n\r\n")
        if not sep:
            raise ValueError("part without a blank line after its headers")
        out.append((*part_name(head), content))
        if len(out) > max_parts:
            raise ValueError("too many parts")
    if not closed:
        raise ValueError("no closing boundary")
    return out


def part_name(head):

    headers = {}
    for line in head.split(b"\r\n"):
        key, colon, value = line.partition(b":")
        if not colon or not key.strip():
            raise ValueError("bad part header")
        headers[key.strip().lower().decode("ascii")] = value.strip().decode("utf-8")
    kind, params = header_params(headers.get("content-disposition", ""))
    if kind != "form-data" or not params.get("name"):
        raise ValueError("part is not form-data with a name")
    return params["name"], params.get("filename")


def form_from_parts(parts):

    form, files, audio = {}, [], None
    for name, filename, content in parts:
        if filename is not None:
            if name not in (FILE_FIELD, AUDIO_FIELD):
                raise ValueError("unexpected file field")
            if filename == "" and not content:
                continue
            if name == AUDIO_FIELD:
                if audio is not None:
                    raise ValueError("more than one voice memo")
                audio = content
            else:
                files.append(content)
        else:
            if name not in TEXT_FIELDS or name in form or len(content) > MAX_BODY:
                raise ValueError("unexpected, repeated or long field")
            form[name] = content.decode("utf-8")
    return form, files, audio









class CutShort(Exception):
    pass


class NoteTooLarge(ValueError):
    pass


class Body:


    def __init__(self, rfile, length):
        self.rfile, self.length, self.left = rfile, length, length
        self.window, self.in_window = time.monotonic(), 0

    def read(self):

        if self.left <= 0:
            return b""
        try:
            piece = self.rfile.read1(min(self.left, CHUNK))
        except OSError as exc:
            raise CutShort(str(exc)) from None
        if not piece:
            raise CutShort("the connection closed")
        self.left -= len(piece)
        self.in_window += len(piece)
        now = time.monotonic()
        if now - self.window >= SLOW_WINDOW:
            if self.in_window < SLOW_BYTES:
                raise CutShort(f"{self.in_window} bytes in {now - self.window:.0f} s")
            self.window, self.in_window = now, 0
        return piece

    def received(self):
        return self.length - self.left

    def drain(self):

        try:
            while self.read():
                pass
            return True
        except CutShort:
            return False


def note_fits(note):

    try:
        return len(note.decode("utf-8")) <= MAX_TEXT
    except UnicodeDecodeError:
        return False


class AudioSink:


    def __init__(self, path=None):
        self.filename = None
        self.path, self.size, self.head, self.hash = path, 0, b"", hashlib.sha256()
        self.fh = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") if path else None

    def write(self, data):
        if not data:
            return
        if len(self.head) < 64:
            self.head += data[:64 - len(self.head)]
        if self.fh:
            self.fh.write(data)
            release_space(len(data))
        self.hash.update(data)
        self.size += len(data)

    def finish(self):

        if self.fh:
            self.fh.flush()
            os.fsync(self.fh.fileno())
            self.fh.close()
            self.fh = None
        return self.hash.hexdigest()

    def discard(self):
        if self.fh:
            self.fh.close()
            self.fh = None
        if self.path:
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass


class Capped:


    def __init__(self, limit, error=ValueError):
        self.data, self.limit, self.error = b"", limit, error

    def add(self, data):
        if len(self.data) + len(data) > self.limit:
            raise self.error("part too long")
        self.data += data


class Scanner:


    def __init__(self, body, start=b""):
        self.body, self.buf = body, start

    def more(self):
        piece = self.body.read()
        if not piece:
            raise ValueError("no closing boundary")
        self.buf += piece

    def until(self, sep, sink):

        keep = len(sep) - 1
        while True:
            i = self.buf.find(sep)
            if i >= 0:
                sink(self.buf[:i])
                self.buf = self.buf[i + len(sep):]
                return
            if len(self.buf) > keep:
                sink(self.buf[:-keep])
                self.buf = self.buf[-keep:]
            self.more()


def stream_multipart(body, boundary, read_part, max_parts):

    delim = b"\r\n--" + boundary.encode("ascii")
    scan = Scanner(body, b"\r\n")

    def nothing(data):
        if data:
            raise ValueError("text before the first boundary")
    scan.until(delim, nothing)
    for i in range(max_parts + 1):
        while len(scan.buf) < 2:
            scan.more()
        if scan.buf.startswith(b"--"):
            while body.read():
                pass
            return
        if i == max_parts:
            raise ValueError("too many parts")
        line, head = Capped(1024), Capped(MAX_BODY)
        scan.until(b"\r\n", line.add)
        if line.data.strip(b" \t"):
            raise ValueError("boundary not followed by a line end")
        scan.until(b"\r\n\r\n", head.add)
        read_part(*part_name(head.data), lambda write: scan.until(delim, write))


def stream_shortcut_form(body, boundary, audio):

    seen, note, named = set(), Capped(MAX_BODY, NoteTooLarge), Capped(MAX_BODY, NoteTooLarge)

    def read_part(name, filename, read):
        if name not in (AUDIO_FIELD, "note", "filename") or name in seen or (name == AUDIO_FIELD) != (filename is not None):
            raise ValueError("unexpected or repeated field")
        seen.add(name)
        read(audio.write if name == AUDIO_FIELD else named.add if name == "filename" else note.add)

    stream_multipart(body, boundary, read_part, 3)
    if "filename" in seen:
        try:
            audio.filename = named.data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("filename is not UTF-8") from exc
    if AUDIO_FIELD not in seen:
        raise ValueError("missing audio field")
    return note.data


def stream_note_form(body, boundary, open_audio, audio_limit):

    fields, images, sink = {}, [], None
    empty_audio = False
    small_bytes = 0

    def read_small(read, limit):
        part = Capped(limit)

        def write(data):
            nonlocal small_bytes
            small_bytes += len(data)
            if small_bytes > MAX_UPLOAD:
                raise Invalid(f"Too large: at most {MAX_UPLOAD // 1048576} MB per post excluding audio.", 413)
            part.add(data)

        read(write)
        return part.data

    def read_part(name, filename, read):
        nonlocal empty_audio
        if filename is None:
            if name not in TEXT_FIELDS or name in fields:
                raise ValueError("unexpected or repeated field")
            limit = 4 * MAX_TEXT if name == "text" else MAX_BODY
            fields[name] = read_small(read, limit).decode("utf-8")
        elif name == FILE_FIELD:
            image = read_small(read, MAX_UPLOAD)
            if filename or image:
                images.append(image)
        elif name == AUDIO_FIELD:
            def write(data):
                nonlocal sink
                if not data:
                    return
                if (sink.size if sink else 0) + len(data) > audio_limit:
                    raise Invalid(audio_limit_message(audio_limit), 413)
                if sink is None:
                    sink = open_audio()
                    sink.filename = filename
                sink.write(data)

            if sink is not None or empty_audio:
                if filename:
                    raise ValueError("more than one voice memo")

                def empty_only(data):
                    if data:
                        raise ValueError("more than one voice memo")
                read(empty_only)
                return
            read(write)
            empty_audio = bool(filename) and sink is None
        else:
            raise ValueError("unexpected file field")

    stream_multipart(body, boundary, read_part, MAX_IMAGES + len(TEXT_FIELDS) + 4)
    if body.length - (sink.size if sink else 0) > MAX_UPLOAD:
        raise Invalid(f"Too large: at most {MAX_UPLOAD // 1048576} MB per post excluding audio.", 413)
    return fields, images, sink, empty_audio


def stream_raw(body, audio):
    while piece := body.read():
        audio.write(piece)
    return b""


def free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


UPLOADING = {"bytes": 0}
UPLOADING_LOCK = threading.Lock()


def reserve_space(dirs, length):

    with UPLOADING_LOCK:
        devices = {os.stat(d).st_dev: d for d in dirs}
        if any(free_bytes(d) - UPLOADING["bytes"] - length < DISK_FLOOR for d in devices.values()):
            return False
        UPLOADING["bytes"] += length
        return True


def release_space(length):
    with UPLOADING_LOCK:
        UPLOADING["bytes"] -= length


def sweep_partial_uploads(state):

    for path in (Path(state) / VOICE_QUEUE).glob(UPLOAD_PREFIX + "*"):
        try:
            path.unlink()
            log(f"removed a partial upload left by a restart ({path.name})")
        except OSError:
            pass


def clean_text(text):

    text = CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise Invalid("Write something first.")
    if len(text) > MAX_TEXT:
        raise Invalid(f"That is {len(text)} characters; the limit is {MAX_TEXT}.")
    return text


def title_of(text):
    first = next(line for line in text.split("\n") if line.strip())
    first = " ".join(first.split())
    return first if len(first) <= TITLE_LEN else first[:TITLE_LEN - 1].rstrip() + "…"


def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].strip("-") or "note"


def note_markdown(fields, text):

    head = "".join(f"{k}: {v}\n" for k, v in fields.items() if v)
    return f"---\n{head}---\n{text}\n"


def parse_due(value):
    value = (value or "").strip()
    if not value:
        return None
    if not DATE_RE.match(value):
        raise Invalid("Due date must look like 2026-12-31.")
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        raise Invalid("Due date is not a real date.")













REMIND_RE = re.compile(r"\bremind\s+(?:me|us|\w+\s+to)\b|^\W*reminder\s*[:—–-]"
                       r"|\b(?:set|add|make|create)\s+(?:a\s+|me\s+a\s+)?reminder\b"
                       r"|\breminder\s+to\b|\bdon[’']?t\s+(?:let\s+me\s+)?forget\b", re.I)
QUOTED_RE = re.compile(r"(?m)^\s*>.*$|\"[^\"\n]*\"|“[^”\n]*”|‘[^’\n]*’")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
           "eight": 8, "nine": 9, "ten": 10}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_NUM = r"(\d{1,3}|a|an|one|two|three|four|five|six|seven|eight|nine|ten)"
DATE_PATTERNS = (
    ("iso", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    ("after", re.compile(r"\b(?:the\s+)?day\s+after\s+tomorrow\b", re.I)),
    ("today", re.compile(r"\b(today|tonight|this\s+(?:morning|afternoon|evening))\b", re.I)),
    ("tomorrow", re.compile(r"\b(tomorrow|tmrw|tmr)\b", re.I)),
    ("in", re.compile(rf"\bin\s+{_NUM}\s+(day|week|month)s?\b", re.I)),
    ("weekday", re.compile(r"\b(?:(next|this|on)\s+)?(mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\b", re.I)),
    ("nextweek", re.compile(r"\bnext\s+week\b", re.I)),
    ("weekend", re.compile(r"\b(?:this\s+|the\s+|next\s+)?weekend\b", re.I)),
    ("monthday", re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", re.I)),
    ("daymonth", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}(?:\s+(\d{{4}}))?\b", re.I)),
    ("slash", re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?(?![\d/])")),
)
TIME_PATTERNS = (
    re.compile(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?(?![a-z])", re.I),
    re.compile(r"\bat\s+(\d{1,2}):(\d{2})\b", re.I),
    re.compile(r"\b(?:at\s+)?(noon|midday)\b", re.I),
)


def _weekday_index(word):
    word = word.lower()
    return next(i for i, d in enumerate(WEEKDAYS) if d.startswith(word[:3]))


def _date_from(kind, m, today):

    try:
        if kind == "iso":
            return dt.date(int(m[1]), int(m[2]), int(m[3]))
        if kind == "after":
            return today + dt.timedelta(days=2)
        if kind == "today":
            return today
        if kind == "tomorrow":
            return today + dt.timedelta(days=1)
        if kind == "in":
            n = NUMBERS.get(m[1].lower()) or int(m[1])
            unit = m[2].lower()
            if unit == "month":
                month = today.month - 1 + n
                year, month = today.year + month // 12, month % 12 + 1
                return dt.date(year, month, min(today.day, calendar.monthrange(year, month)[1]))
            return today + dt.timedelta(days=n * (7 if unit == "week" else 1))
        if kind == "weekday":
            ahead = (_weekday_index(m[2]) - today.weekday()) % 7 or 7
            return today + dt.timedelta(days=ahead)
        if kind == "nextweek":
            return today + dt.timedelta(days=7 - today.weekday())
        if kind == "weekend":
            return today + dt.timedelta(days=(5 - today.weekday()) % 7 or 7)
        if kind in ("monthday", "daymonth"):
            mon, day = (m[1], m[2]) if kind == "monthday" else (m[2], m[1])
            month = MONTHS.index(mon.lower()[:3]) + 1
            if m[3]:
                return dt.date(int(m[3]), month, int(day))
            day = dt.date(today.year, month, int(day))
            return day if day >= today else dt.date(today.year + 1, month, day.day)
        if kind == "slash":
            month, day = int(m[1]), int(m[2])
            if m[3]:
                year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
                return dt.date(year, month, day)
            day = dt.date(today.year, month, day)
            return day if day >= today else dt.date(today.year + 1, month, day.day)
    except (ValueError, StopIteration):
        return None
    return None


def _time_from(text):

    for rx in TIME_PATTERNS:
        m = rx.search(text)
        if not m:
            continue
        if m[1].lower() in ("noon", "midday"):
            return "12:00"
        hour, minute = int(m[1]), int(m[2] or 0)
        if rx is TIME_PATTERNS[0]:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if m[3].lower() == "p" else 0)
        if hour < 24 and minute < 60:
            return f"{hour:02d}:{minute:02d}"
    return None


def infer_reminder(text, now):

    if not REMIND_RE.search(QUOTED_RE.sub(" ", text)):
        return None
    today = owner_today(now)
    found = []
    for kind, rx in DATE_PATTERNS:
        for m in rx.finditer(text):
            if kind == "weekday" and not m[1] and not m[0].lower().endswith("day"):
                continue
            day = _date_from(kind, m, today)
            if day is not None:
                found.append((m.start(), day))
    time_of = _time_from(text)
    due = min(found)[1] if found else None
    if due is None and time_of:
        clock = owner_now(now).strftime("%H:%M")
        due = today if time_of > clock else today + dt.timedelta(days=1)
    if due is not None and (due < today or (due - today).days > SNOOZE_MAX_DAYS):
        due = None
    return {"due": due.isoformat() if due else None, "time": time_of}


def when_date(value, now):

    value = (value or "").strip()
    if not DATE_RE.match(value):
        raise Invalid("Pick the date to be reminded.")
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        raise Invalid("That date is not a real date.")
    today = owner_today(now)
    if day < today:
        raise Invalid("Pick today or a later date.")
    if (day - today).days > SNOOZE_MAX_DAYS:
        raise Invalid("That date is too far ahead.")
    return day.isoformat()


def write_new(directory, base, text):

    tmp = directory / f".portal-{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        n = 1
        while True:
            name = base + (f"-{n}" if n > 1 else "") + ".md"
            try:
                os.link(tmp, directory / name)
                return name
            except FileExistsError:
                n += 1
    finally:
        os.unlink(tmp)


class Notes:


    def __init__(self, cfg):
        self.cfg = cfg
        self.inbox = cfg.hq / "INBOX"
        self.ledger = cfg.state / "notes.jsonl"
        self.chat_ledger = cfg.state / CHAT_NOTES
        self.attachments = Attachments(cfg)
        self.lock = threading.Lock()
        self.chat_lock = threading.Lock()
        self.chat_sig, self.chat_entries = None, []
        self.entries = []
        if self.ledger.exists():
            for line in self.ledger.read_text(encoding="utf-8").splitlines():
                try:
                    self.entries.append(json.loads(line))
                except ValueError:
                    log("notes.jsonl: skipped an unreadable line")
        self.own_by_nonce = {e["nonce"]: e for e in self.entries}

    def chat(self):

        try:
            st = os.stat(self.chat_ledger)
            sig = (st.st_size, st.st_mtime_ns, st.st_ino)
        except OSError:
            sig = None
        with self.chat_lock:
            if sig != self.chat_sig:
                found = []
                try:
                    lines = self.chat_ledger.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
                for line in lines:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and NONCE_RE.match(str(e.get("nonce") or "")) \
                            and isinstance(e.get("file"), str) and "/" not in e["file"] and e.get("created"):
                        found.append(e)
                self.chat_sig, self.chat_entries = sig, found
            return list(self.chat_entries)

    @property
    def by_nonce(self):
        return {**{e["nonce"]: e for e in self.chat()}, **self.own_by_nonce}

    def merged(self):

        with self.lock:
            own = list(self.entries)
        return sorted(own + self.chat(), key=lambda e: str(e.get("created") or ""))

    def save(self, nonce, text, due, for_desk, now, images=(), voice=None, meeting=False, living_with=False, about=None,
             filename=None):

        if voice:
            return self.save_voice(nonce, "note", text, due, for_desk, now, images, voice, SPEAKERS_AUTO,
                                   engine=ENGINE_CLOUD if meeting else ENGINE_LOCAL, meeting=meeting,
                                   living_with=living_with, filename=filename)
        if images and not CONTROL_RE.sub("", text or "").strip():
            text = f"{len(images)} image{'s' if len(images) > 1 else ''}, no text."
        text = clean_text(text)
        due = None if about else parse_due(due)
        remind = None if about else {"due": due, "time": None} if due else infer_reminder(text, now)
        kind = "reminder" if remind else "note"
        due, at = (remind["due"], remind["time"]) if remind else (None, None)
        with self.lock:
            if nonce in self.own_by_nonce:
                return self.own_by_nonce[nonce], False
            title = title_of(text)
            created = iso(now)
            self.inbox.mkdir(parents=True, exist_ok=True)
            names = self.attachments.save(nonce, images)
            fields = {"title": title, "from": "owner", "via": "portal", "machine": self.cfg.machine,
                      "date": created[:10], "created": created, "kind": kind, "due": due,
                      "nonce": nonce, "living_with": "yes" if living_with else None,
                      "due_time": due and at, "for": for_desk and f"{for_desk['label']} ({for_desk['id']})",
                      "images": len(names) or None, "reminder": about}
            name = write_new(self.inbox, f"{created[:10]}-owner-{slug(title)}-{nonce[:6]}",
                             note_markdown(fields, text + image_lines(names, self.attachments)))
            entry = {"nonce": nonce, "file": name, "created": created, "kind": kind, "due": due,
                     "for": for_desk and for_desk["label"], "title": title, "text": text}
            if due and at:
                entry["due_time"] = at
            if names:
                entry["images"] = names
            if about:
                entry["reminder"] = about
            with open(self.ledger, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self.entries.append(entry)
            self.own_by_nonce[nonce] = entry
            return entry, True

    def save_voice(self, nonce, kind, text, due, for_desk, now, images, voice, speakers, title=None, digest=None,
                   engine=ENGINE_CLOUD, meeting=False, living_with=False, filename=None, shortcut=False):

        text = CONTROL_RE.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()
        if len(text) > MAX_TEXT:
            raise Invalid(f"That is {len(text)} characters; the limit is {MAX_TEXT}.")
        due = parse_due(due)
        ext, content = voice
        with self.lock:
            if nonce in self.own_by_nonce:
                return self.own_by_nonce[nonce], False
            created = iso(now)
            filename = recording_filename(filename)
            proposed = filename_speakers(filename) if speakers == SPEAKERS_AUTO else None
            title = " ".join(CONTROL_RE.sub(" ", title or "").split()) or filename or "Voice memo" + (
                f": {title_of(text)}" if text else "")
            title = title if len(title) <= TITLE_LEN else title[:TITLE_LEN - 1].rstrip() + "…"
            att = self.attachments.dir
            private_attachments(att)
            audio = f"{nonce}-voice.{ext}"
            (place_file if isinstance(content, Path) else write_file)(att, audio, content)
            names = self.attachments.save(nonce, images)
            file = f"{created[:10]}-owner-voice-memo-{nonce[:6]}.md"
            job = {"v": 1, "id": nonce, "file": file, "created": created, "kind": kind, "due": due,
                   "for": for_desk and f"{for_desk['label']} ({for_desk['id']})", "machine": self.cfg.machine,
                   "desk": for_desk and for_desk["id"], "text": text, "title": title, "audio": audio, "images": names,
                   "speakers": speakers, "engine": engine, "meeting": bool(meeting), "living_with": bool(living_with),
                   "status": "transcribing", "audio_state": "kept", "filename": filename,
                   "shortcut": shortcut, "proposed_speakers": proposed,
                   "unknown_speaker_seconds": self.cfg.unknown_speaker_minutes * 60}
            queue = self.cfg.state / VOICE_QUEUE / "new"
            queue.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_file(queue, f"{nonce}.json", json.dumps(job, ensure_ascii=False, indent=1).encode())
            entry = {"nonce": nonce, "file": file, "created": created, "kind": kind, "due": due,
                     "for": for_desk and for_desk["label"], "title": title, "text": text,
                     "voice": {"audio": audio, "speakers": speakers, "engine": engine,
                               **({"meeting": True} if meeting else {}), **({"sha256": digest} if digest else {})}}
            if names:
                entry["images"] = names
            with open(self.ledger, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self.entries.append(entry)
            self.own_by_nonce[nonce] = entry
            return entry, True

    def state_of(self, entry):

        if (self.inbox / entry["file"]).is_file():
            return "new", None
        done = self.inbox / "triaged" / entry["file"]
        if done.is_file():
            to = front_field(done, "routed_to")
            return ("sent", to) if to else ("triaged", None)
        if entry.get("voice"):
            job = read_voice_job(self.cfg.state, entry["nonce"]) or {}
            return job.get("status") or "transcribing", None
        return "moved", None

    def all(self):
        return self.merged()

    def recent(self, n=RECENT):
        last = list(reversed(self.merged()[-n:]))
        return [dict(e, state=s, routed_to=to, **voice_view(self.cfg.state, e))
                for e in last for s, to in [self.state_of(e)]]











POKES = "pokes.jsonl"
POKE_AGAIN = 3600
STEPS = ("sent", "asked", "answered", "done")


def note_steps(n, asks, answers):

    nonce = str(n.get("nonce") or "")
    if not NONCE_RE.match(nonce):
        return set()
    rx = re.compile(rf"(?<![0-9a-f])(?:{nonce}|{nonce[:6]})(?![0-9a-f])")
    got = {"sent"} if n.get("routed_to") else set()
    for text in [a.get("question") for a in asks] + [r.get("question") for r in answers]:
        text = str(text or "")
        if not rx.search(text):
            continue
        m = REPLY_RE.match(text)
        if not m:
            got.add("asked")
            continue



        if m.group(1) and m.group(1).lower() not in (nonce, nonce[:6]):
            continue
        got.add("answered")
        if m.group(2):
            got.add("done")
    return got


class Pokes:


    def __init__(self, cfg):
        self.ledger = cfg.state / POKES
        self.lock = threading.Lock()
        self.by_id, self.last = {}, {}
        for rec in read_jsonl(self.ledger):
            self._take(rec)

    def _take(self, rec):
        if rec.get("type") == "poke" and rec.get("id") and rec.get("note"):
            self.by_id[rec["id"]] = rec
            self.last[rec["note"]] = rec

    def poke(self, nonce, note, now):

        with self.lock:
            if nonce in self.by_id:
                return self.by_id[nonce], False
            last = self.last.get(note["nonce"])
            if last and now - last["at_ms"] / 1000 < POKE_AGAIN:
                raise Invalid(f"Poked {fmt_age(now - last['at_ms'] / 1000)} ago already; give the desk time to answer.", 409)
            rec = {"type": "poke", "id": nonce, "note": note["nonce"], "file": note["file"],
                   "title": one_line(note.get("title"), 120), "at": iso(now), "at_ms": int(now * 1000)}
            with open(self.ledger, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._take(rec)
            return rec, True


def read_poke_results(hq):

    items, _ = read_json(hq / "data" / "pokes.json", "pokes")
    return {r["id"]: r for r in items if isinstance(r, dict) and r.get("id")}


POKE_TEXT = {"sending": "sending", "sent": "the desk was asked for a status reply",
             "relayed": "HQ was asked to get a status reply", "failed": "not delivered"}


def voice_view(state, entry):

    if not entry.get("voice"):
        return {}
    job = read_voice_job(state, entry["nonce"]) or {}
    marker, _ = speaker_decision(state, entry["nonce"])
    return {"title": job.get("title") or entry["title"], "speaker_details": speaker_details(job),
            "can_confirm_speakers": job.get("proposed_speakers") if not (
                marker.exists() or job.get("create_sent_at") or job.get("transcript_id") or job.get("failed")) else None,
            "audio_state": job.get("audio_state", "kept"), "filed_meeting": bool(job.get("meeting"))}


def front_field(path, key, limit=8192):

    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(limit)
    except OSError:
        return None
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        k, sep, v = line.partition(":")
        if sep and k.strip() == key:
            return one_line(v, 200) or None
    return None




OWNER_TZ = "UTC"
SNOOZE_MAX_DAYS = 3 * 366


def owner_now(now):
    return dt.datetime.fromtimestamp(now, ZoneInfo(OWNER_TZ))


def owner_today(now):
    return owner_now(now).date()


def read_reminders(hq, key="reminders"):

    items, _ = read_json(hq / "data" / "reminders.json", key)
    return reminder_rows(items, key)


def reminder_rows(items, key):
    return [r for r in items if isinstance(r, dict) and NONCE_RE.match(str(r.get("id") or ""))
            and ((key != "undated" and DATE_RE.match(str(r.get("due") or "")))
                 or (key in ("withdrawn", "undated") and r.get("due") is None))
            and (key != "withdrawn" or isinstance(r.get("withdrawn"), dict))]


class Reminders:


    CLOSING = ("done", "snooze", "when", "none")

    def __init__(self, cfg):
        self.ledger = cfg.state / "reminders.jsonl"
        self.hq = cfg.hq
        self.watch_data = cfg.hq / "data" / "reminders.json"
        self.lead_ledger = cfg.hq / "REMINDER-CHANGES.jsonl"
        self.lock = threading.Lock()
        self.by_id, self.closed, self.edits, self.seq = {}, set(), {}, 0
        if self.ledger.exists():
            for line in self.ledger.read_text(encoding="utf-8").splitlines():
                try:
                    self._take(json.loads(line))
                except (ValueError, TypeError, KeyError):
                    log("reminders.jsonl: skipped an unreadable line")

    def _take(self, rec):
        self.by_id[rec["id"]] = rec
        seq = rec.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            self.seq = max(self.seq, seq)
        if rec["type"] in self.CLOSING:
            self.closed.add((rec["note"], rec["due"]))
        elif rec["type"] == "edit":
            self.edits[rec["note"]] = rec

    def is_closed(self, reminder):
        return (reminder.get("id"), reminder.get("due")) in self.closed

    def record(self, rec):

        lock_fd = os.open(self.hq, os.O_RDONLY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            changes = read_jsonl(self.lead_ledger)
            if rec["type"] in ("snooze", "when", "none") and rec["note"] in withdrawal_rows(changes, self.edits):
                raise Invalid("A desk withdrew that reminder. Reload to see why.", 409)
            rec = dict(rec, seq=max(self.seq, self.lead_seq(changes)) + 1)
            with open(self.ledger, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._take(rec)
            return rec
        finally:
            os.close(lock_fd)

    def lead_seq(self, changes):

        seqs = [r.get("seq") for r in changes]
        watch, _ = read_json(self.watch_data, "seq")
        return max([n for n in seqs + [watch] if isinstance(n, int) and not isinstance(n, bool)], default=0)

    def tap(self, nonce, kind, reminder, to, now):

        with self.lock:
            if nonce in self.by_id:
                return self.by_id[nonce], False
            if self.is_closed(reminder):
                raise Invalid("That reminder was already done or snoozed. Reload.", 409)
            rec = {"type": kind, "id": nonce, "note": reminder["id"], "due": reminder["due"],
                   "title": one_line(reminder.get("title"), 120), "at": iso(now)}
            if kind in ("snooze", "when"):
                rec["to"] = to
            return self.record(rec), True

    def edit(self, nonce, reminder, text, comment, file_note, now):

        with self.lock:
            rec = self.by_id.get(nonce)
            created = rec is None
            if created:
                if self.is_closed(reminder):
                    raise Invalid("That reminder was already done or snoozed. Reload.", 409)
                rec = {"type": "edit" if text else "comment", "id": nonce, "note": reminder["id"],
                       "due": reminder["due"], "at": iso(now),
                       "title": one_line(title_of(text) if text else reminder.get("title"), 120),
                       "filed": hashlib.sha256(f"{nonce}:reminder-note".encode()).hexdigest()[:24],
                       "desk": reminder.get("desk")}
                if text:
                    rec["text"] = text
                if comment:
                    rec["comment"] = comment
                self.record(rec)
        file_note(rec["filed"])
        return rec, created

    def shown_text(self, r):

        mine = self.edits.get(r["id"])


        changes = r.get("changes") or []
        last = max((c["seq"] for c in changes if isinstance(c.get("seq"), int)), default=0)

        if mine and mine["id"] not in {c.get("id") for c in changes} and mine.get("seq", 0) >= last:
            change = {"type": "edit", "id": mine["id"], "seq": mine.get("seq"), "by": "owner", "at": mine.get("at"),
                      "reason": mine.get("comment")}
            return dict(r, text=mine["text"], title=one_line(title_of(mine["text"]), 120),
                        changes=list(r.get("changes") or []) + [change])
        return r


def lead_withdraws(hq, edits=None):

    return withdrawal_rows(read_jsonl(hq / "REMINDER-CHANGES.jsonl"), edits)


def withdrawal_rows(changes, edits=None):
    edits = edits or {}
    out = {}
    for c in changes:
        nid = str(c.get("note") or "")
        if (c.get("type") == "withdraw" and NONCE_RE.match(nid) and nid not in out
                and (nid not in edits or edits[nid].get("seq", 0) < (c.get("seq") or 0))):
            by = c.get("by") if isinstance(c.get("by"), dict) else {}
            out[nid] = {"by": one_line(str(by.get("desk") or "a desk"), 80), "at": c.get("at"),
                        "reason": one_line(str(c.get("reason") or ""), 500)}
            if "desk" in c:
                out[nid]["desk"] = c["desk"]
    return out


def asking_when(notes, reminders, withdrawn=()):

    return [n for n in reversed(notes) if n.get("kind") == "reminder" and not n.get("due")
            and not n.get("voice") and not reminders.is_closed({"id": n["nonce"], "due": None})
            and n["nonce"] not in withdrawn]


def snooze_date(value, now):

    value = (value or "").strip()
    if not DATE_RE.match(value):
        raise Invalid("Pick the date to snooze to.")
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        raise Invalid("That snooze date is not a real date.")
    today = owner_today(now)
    if day <= today:
        raise Invalid("Snooze to a date after today.")
    if (day - today).days > SNOOZE_MAX_DAYS:
        raise Invalid("That snooze date is too far ahead.")
    return day.isoformat()


def due_when(due, today):

    late = (today - dt.date.fromisoformat(due)).days
    if late <= 0:
        return "Due today"
    day = dt.date.fromisoformat(due)
    return f"Due {day.strftime('%b')} {day.day} · {late} day{'s' if late != 1 else ''} late"


def day_text(value):

    day = dt.date.fromisoformat(value)
    return f"{day.strftime('%a %b')} {day.day}"


def reminder_line(rec):
    if rec["type"] in ("edit", "comment"):
        sent = " · sent to the desk" if rec.get("comment") else ""
        what = "Changed" if rec["type"] == "edit" else "Comment saved"
        return f"{what}: {one_line(rec.get('title'), 70)}{sent}"
    if rec["type"] == "done":
        return f"Done: {one_line(rec.get('title'), 80)}"
    if rec["type"] == "none":
        return f"Kept as a note: {one_line(rec.get('title'), 70)}"
    lead = "Reminder set for" if rec["type"] == "when" else "Snoozed to"
    return f"{lead} {day_text(rec['to'])}: {one_line(rec.get('title'), 70)}"


def reminder_desk(owner):

    if not isinstance(owner, dict) or not owner.get("machine") or not str(owner.get("path") or "").startswith("/"):
        return None
    ident = f"{owner['machine']}:{owner['path']}"
    return {"id": ident, "label": one_line(str(owner.get("label") or ident), 120)}


def reminder_note(shown, before, text, comment, desk_label):

    rid = shown["id"][:6]
    title = one_line(shown.get("title") or title_of(before or "A reminder"), 60)
    tail = (f"(Reminder {rid}{', for ' + desk_label if desk_label else ''}. The desk can correct or retire it: "
            f"`desk reminder edit {rid} --text ... --reason ...` or `desk reminder withdraw {rid} --reason ...`.)")

    def build(parts):
        head = f"About my reminder \u201c{title}\u201d ({rid}): {parts['comment']}" if parts["comment"] else \
            f"I changed my reminder \u201c{title}\u201d ({rid})."
        body = ["", "It now reads:", parts["text"], "", "It read:", parts["before"]] if parts["text"] else []
        return "\n".join([head] + body + ["", tail])

    parts = {"comment": comment or "", "text": text or "", "before": before or ""}
    note = build(parts)
    for key in ("before", "text", "comment"):
        over = len(note) - MAX_TEXT
        if over <= 0:
            break
        if parts[key]:
            parts[key] = parts[key][:max(0, len(parts[key]) - over - len(NOTE_CUT))].rstrip() + NOTE_CUT
            note = build(parts)
    return note


NOTE_CUT = " [\u2026 cut to fit a note]"















VAPID_PUBLIC = "public.txt"
PUSH_SUBS = "push-subscriptions.jsonl"
PUSH_LOG = "push-log.jsonl"
PUSH_QUEUE = "push-queue"
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com",
              "notify.windows.com")
B64U_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def read_chat_result(path):

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_jsonl(path):
    out = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def b64u_bytes(text, size):

    text = str(text or "")
    if not B64U_RE.match(text) or len(text) > 200:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        return None
    return raw if len(raw) == size else None


def push_endpoint_ok(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and len(url) <= 1024 and not parts.username and not parts.password
            and parts.port in (None, 443) and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS))


def sub_id(endpoint):
    return hashlib.sha256(endpoint.encode()).hexdigest()[:12]


def active_subscriptions(state):

    subs = {}
    for rec in read_jsonl(Path(state) / PUSH_SUBS):
        ep = rec.get("endpoint")
        if rec.get("type") == "subscribe" and push_endpoint_ok(ep) and b64u_bytes(rec.get("p256dh"), 65) \
                and b64u_bytes(rec.get("auth"), 16):
            subs[ep] = dict(rec, sid=sub_id(ep))
        elif rec.get("type") == "unsubscribe":
            subs.pop(ep, None)
    gone = {}
    for rec in read_jsonl(Path(state) / PUSH_LOG):
        if rec.get("state") == "gone":
            gone[rec.get("sub")] = rec.get("at") or ""
    return [s for s in subs.values() if s["sid"] not in gone or gone[s["sid"]] < (s.get("at") or "")]


def vapid_public(state):

    try:
        text = (Path(state) / "vapid" / VAPID_PUBLIC).read_text().strip()
    except OSError:
        return None
    return text if b64u_bytes(text, 65) else None


class Push:


    def __init__(self, cfg):
        self.state = cfg.state
        self.lock = threading.Lock()

    def subscribe(self, form, now):
        ep = (form.get("endpoint") or "").strip()
        if not push_endpoint_ok(ep):
            raise Invalid("That push address is not one of the known push services.")
        p256dh, auth = form.get("p256dh"), form.get("auth")
        if b64u_bytes(p256dh, 65) is None or b64u_bytes(p256dh, 65)[0] != 4 or b64u_bytes(auth, 16) is None:
            raise Invalid("That subscription's keys are not valid.")
        lines = []
        old = (form.get("replaces") or "").strip()
        if old and old != ep and push_endpoint_ok(old):
            lines.append({"type": "unsubscribe", "endpoint": old, "at": iso(now)})
        lines.append({"type": "subscribe", "endpoint": ep, "p256dh": p256dh, "auth": auth, "at": iso(now)})
        with self.lock:
            with open(self.state / PUSH_SUBS, "a", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(x) + "\n" for x in lines))
                fh.flush()
                os.fsync(fh.fileno())
        return len(active_subscriptions(self.state))

    def queue_test(self, nonce, now):

        queue = self.state / PUSH_QUEUE
        queue.mkdir(mode=0o700, exist_ok=True)
        target = queue / f"{nonce}.json"
        tmp = queue / f".{nonce}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": nonce, "at": iso(now)}))
        try:
            os.link(tmp, target)
            return True
        except FileExistsError:
            return False
        finally:
            os.unlink(tmp)


def push_status(state):

    log_lines = read_jsonl(Path(state) / PUSH_LOG)
    last = {}
    for rec in log_lines:
        if rec.get("state") in ("sent", "failed", "gone"):
            last[rec.get("kind")] = rec
    return {"devices": len(active_subscriptions(state)), "key": vapid_public(state),
            "last_test": last.get("test"), "last_reminder": last.get("reminder")}


SW = """\
self.addEventListener('install',function(){self.skipWaiting()});
self.addEventListener('activate',function(e){e.waitUntil(self.clients.claim())});
self.addEventListener('push',function(e){var d={};
try{d=e.data?e.data.json():{}}catch(_){d={body:e.data?e.data.text():''}}
var u=typeof d.url=='string'&&d.url.charAt(0)=='/'&&d.url.charAt(1)!='/'?d.url:'/';
var o={body:d.body||'',tag:d.tag||undefined,icon:'/icon-180.png',data:{url:u}};
if(d.urgent){o.requireInteraction=true;o.renotify=!!o.tag}
e.waitUntil(self.registration.showNotification(d.title||'HQ',o))});
self.addEventListener('notificationclick',function(e){e.notification.close();var u=(e.notification.data&&e.notification.data.url)||'/';
e.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(function(cs){
for(var i=0;i<cs.length;i++){if('focus' in cs[i]){var c=cs[i];return c.focus().then(function(w){w=w||c;
return 'navigate' in w?w.navigate(u).catch(function(){}):null})}}return self.clients.openWindow(u)}))});
"""




UNDO_DEFAULT = 10
UNDO_SECONDS = UNDO_DEFAULT
SETTINGS = "settings.json"
UNDO_RANGE = (5, 600)


def read_undo_seconds(hq, default=UNDO_DEFAULT):

    try:
        value = json.loads((Path(hq) / SETTINGS).read_text()).get("undo_seconds")
    except (OSError, ValueError, AttributeError):
        return default
    ok = isinstance(value, int) and not isinstance(value, bool) and UNDO_RANGE[0] <= value <= UNDO_RANGE[1]
    return value if ok else default


_undo_setting = None


def refresh_undo_seconds(hq):

    global UNDO_SECONDS, _undo_setting
    value = read_undo_seconds(hq, default=None)
    if value is not None:
        UNDO_SECONDS = value
    elif _undo_setting is not None:
        UNDO_SECONDS = UNDO_DEFAULT
    _undo_setting = value
RECENT_ANSWERS = 20
OPTION_LABEL = re.compile(r"^([A-Za-z0-9]{1,12}):\s")
PRIORITIES = {1: "Urgent", 2: "Blocking", 3: "Can wait"}
DEFAULT_PRIORITY = 2
URGENT_REASONS = ("security", "money", "down", "acted")
URGENT_LABELS = {"acted": "a bot acted"}
LEVEL_TEXT_MAX = 300
STATE_TEXT = {
    "pending": "answered · undo possible",
    "delivering": "answered, delivering",
    "waiting_for_mac": "answered, delivering",
    "waiting_for_machine": "answered, delivering",
    "delivered": "delivered",
    "asker_gone": "asker gone, recorded",
    "not_applied": "not applied",
    "retracting": "Wait, no sent · restoring",
    "restored": "restored",
    "not_restored": "Wait, no sent · not restored",
}


def option_label(option):

    m = OPTION_LABEL.match(option or "")
    return m.group(1) if m else (option or "").strip()


def images_line(paths):

    if not paths:
        return None
    n = len(paths)
    return (f"[{n} image{'s' if n > 1 else ''} attached, on hub-node (open with your file tools): "
            + ", ".join(paths) + "]")


def compose_answer(ask, choice, text, image_paths=()):

    options = [str(o) for o in ask.get("options") or []]
    picked = None
    if choice == "Done" and ask.get("kind") == "hands":
        choice = None
        text = "\n".join(part for part in ("Done", text) if part)
    if choice:
        found = [o for o in options if option_label(o) == choice]
        if not found:
            raise Invalid("That option is not offered for this question any more. Reload.")
        picked = found[0]
    text = CONTROL_RE.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n")).strip() or None
    if text and len(text) > MAX_TEXT:
        raise Invalid(f"That reply is {len(text)} characters; the limit is {MAX_TEXT}.")
    if not picked and not text and not image_paths:
        raise Invalid("Tap an option or type a reply first.")
    answer = "\n".join(x for x in (picked, images_line(image_paths), text) if x)
    if len(answer) > MAX_TEXT:
        raise Invalid(f"With the option and the image paths that answer is {len(answer)} characters; "
                      f"the limit is {MAX_TEXT}.")
    return choice if picked else None, text, answer


MARK_TYPES = ("ack", "lower")
HQ_ROUTE = "hq-terminal"
ANSWERS_LOCK = "answers.lock"


class Answers:


    def __init__(self, cfg):
        self.path = cfg.state / "answers.jsonl"
        self.hq = cfg.hq
        self.attachments = Attachments(cfg)
        self.lock = threading.RLock()
        self.entries, self.by_id, self.undone = [], {}, {}
        self.marks, self.marks_by_id = [], {}
        self.retracted, self.retracts_by_id = {}, {}
        self.offset = 0
        with self.locked():
            pass

    @contextlib.contextmanager
    def locked(self):

        with self.lock, open(self.path.parent / ANSWERS_LOCK, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            self._settle()
            yield

    def _end_tail(self):

        try:


            with open(self.path, "rb") as fh:
                size = fh.seek(0, os.SEEK_END)
                if not size:
                    return
                fh.seek(size - 1)
                if fh.read(1) == b"\n":
                    return
            with open(self.path, "ab") as fh:
                fh.write(b"\n")
                fh.flush()
                os.fsync(fh.fileno())
        except FileNotFoundError:
            pass

    def _settle(self):

        try:
            self._end_tail()
        except OSError as e:
            log(f"answers.jsonl: could not end the last line: {e}")
        self._sync()

    def _sync(self):

        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except FileNotFoundError:
            return
        end = data.rfind(b"\n") + 1
        for line in data[:end].decode("utf-8", "replace").split("\n"):
            if not line.strip():
                continue
            try:
                self._take(json.loads(line))
            except (ValueError, KeyError, TypeError):
                log("answers.jsonl: skipped an unreadable line")
        self.offset += end

    def _taken(self, rec):

        return {"answer": self.by_id, "undo": self.undone, "retract": self.retracts_by_id,
                **dict.fromkeys(MARK_TYPES, self.marks_by_id)}.get(rec["type"], {}).get(rec.get("id"))

    def _take(self, rec):
        if self._taken(rec) is not None:
            return
        if rec["type"] == "answer":
            self.entries.append(rec)
            self.by_id[rec["id"]] = rec
        elif rec["type"] in MARK_TYPES:
            if not isinstance(rec.get("ask_id"), str):
                raise KeyError("ask_id")
            self.marks.append(rec)
            self.marks_by_id[rec["id"]] = rec
        elif rec["type"] == "undo":
            self.undone[rec["id"]] = rec
        elif rec["type"] == "retract":
            self.retracted.setdefault(rec["answer"], rec)
            self.retracts_by_id[rec["id"]] = rec

    def _append(self, rec):

        self._end_tail()
        self._sync()
        if (on_file := self._taken(rec)) is not None:
            return on_file
        try:
            with open(self.path, "ab") as fh:
                fh.write((json.dumps(rec, ensure_ascii=False) + "\n").encode())
                fh.flush()
                os.fsync(fh.fileno())
        finally:
            self._settle()
        return self._taken(rec) or rec

    def refused_hq(self):

        told = {r["id"] for r in self.entries if r.get("via") == HQ_ROUTE}
        if not told:
            return set()
        return {i for i, d in read_delivery(self.hq).items() if i in told and d.get("state") == "not_applied"}

    def live_for(self, ask_id, item=None, item_ask=None):

        refused = self.refused_hq()
        for rec in reversed(self.entries):
            if (rec["ask_id"] != ask_id or rec.get("item") != item or rec["id"] in self.undone
                    or rec["id"] in self.retracted or rec["id"] in refused):
                continue
            if item is None:
                if not str(rec.get("key") or "").startswith(REVIEW_KEY_PREFIX):
                    return rec
            elif review_tap_current(item_ask, item, rec) and review_tap_decides(review_item(item_ask, item) or {}, rec):
                return rec
        return None

    def answer(self, nonce, ask, choice, text, now, who, ip, images=()):


        compose_answer(ask, choice, text, [self.attachments.abs_path(f"{nonce}-{i}.{ext}")
                                           for i, (ext, _) in enumerate(images, 1)])
        with self.locked():
            if nonce in self.by_id:
                return self.by_id[nonce], False
            if nonce in self.retracts_by_id or nonce in self.marks_by_id:
                raise Invalid("That form was already used. Reload.")
            live = self.live_for(ask["id"])
            if live is not None:
                return live, False
            if rid := ask.get("mac_run"):

                if not isinstance(rid, str) or not re.fullmatch(r"m-[0-9a-f]{12}", rid):
                    raise Invalid(STALE_ASK, 409)
                revision, _ = read_json(self.hq / "MAC" / "requests" / f"{rid}.json", "ask_revision")
                if revision != ask.get("mac_run_revision"):
                    raise Invalid("The Mac run changed since this page was loaded. Reload.", 409)
            names = self.attachments.save(nonce, images)
            choice, text, answer = compose_answer(ask, choice, text,
                                                  [self.attachments.abs_path(n) for n in names])
            desk = ask.get("desk") or {}
            rec = {"type": "answer", "id": nonce, "ask_id": ask["id"], "key": ask.get("key"),
                   "desk": {"machine": desk.get("machine"), "path": desk.get("path"), "label": desk.get("label")},
                   "asked_at": ask.get("asked_at"), "question": ask.get("question"),
                   "options": list(ask.get("options") or []),
                   "asked_by": (ask.get("asked_by") or {}).get("label"),
                   "choice": choice, "text": text, "answer": answer, "at": iso(now), "at_ms": int(now * 1000),
                   "by": who, "device": ip}
            if rid:
                rec["mac_run_revision"] = revision
            if approves_of(ask):
                rec["approves"] = approves_of(ask)
            if names:
                rec["images"] = names
            return self._append(rec), True

    def answer_item(self, nonce, ask, item, choice, text, rev, now, who, ip, decided_by=None):

        fields = compose_review_answer(ask, item, choice, text, rev)
        choice = fields["choice"]
        with self.locked():
            if nonce in self.by_id:
                return self.by_id[nonce], False
            if nonce in self.retracts_by_id or nonce in self.marks_by_id:
                raise Invalid("That form was already used. Reload.")
            decided = self.live_for(ask["id"], item, ask) is not None or \
                bool(decided_by and decided_by not in self.retracted and decided_by not in self.undone)
            if choice == "reply" and (decided or not review_decides(review_item(ask, item), choice)):
                fields["decides"] = False
            elif decided and review_decides(review_item(ask, item), choice):
                raise Invalid(f"{item} is already decided. Tap Wait, no on it first.")
            desk = ask.get("desk") or {}
            rec = {"type": "answer", "id": nonce, "ask_id": ask["id"], "key": ask.get("key"),
                   "desk": {"machine": desk.get("machine"), "path": desk.get("path"), "label": desk.get("label")},
                   "asked_at": ask.get("asked_at"), "question": ask.get("question"),
                   "options": list(ask.get("options") or []),
                   "asked_by": (ask.get("asked_by") or {}).get("label"), **fields,
                   "at": iso(now), "at_ms": int(now * 1000), "by": who, "device": ip}
            return self._append(rec), True

    def batch_live(self, ask, bulk, now):

        recs = [r for r in self.entries if r.get("bulk") == bulk and r["ask_id"] == ask["id"]]
        return bool(NONCE_RE.fullmatch(bulk or "") and any(r["id"] not in self.undone for r in recs)
                    and now < min(r["at_ms"] for r in recs) / 1000 + UNDO_SECONDS)

    def confirm_agents(self, nonce, ask, items, rev, now, who, ip, join=None):

        states = ask["review"].get("state") if isinstance(ask["review"].get("state"), dict) else {}
        with self.locked():
            ids = {iid: hashlib.sha256(f"{nonce}\n{iid}".encode()).hexdigest()[:24] for iid in items}
            done = [iid for iid, rid in ids.items() if rid in self.by_id]
            if len(done) == len(ids):
                return [self.by_id[rid] for rid in ids.values()], False
            if not done and (nonce in self.by_id or nonce in self.marks_by_id or nonce in self.retracts_by_id):
                raise Invalid("That form was already used. Reload.")

            def refuse(why, status=400):
                if done:
                    why += f" Recorded already: {', '.join(done)}; not recorded: " \
                           f"{', '.join(i for i in ids if i not in done)}."
                raise Invalid(why, status)

            if str(rev) != str(ask["review"].get("rev")):
                refuse("This review changed since the page was loaded. Reload.")
            batch = join if join and self.batch_live(ask, join, now) else nonce
            desk = ask.get("desk") or {}
            recs = []
            for iid, rid in ids.items():
                if rid in self.by_id:
                    continue
                item = review_item(ask, iid)
                choice = review_agent(item) if item else None
                if choice is None:
                    refuse(f"{iid} is not an agent item any more. Reload.")
                st = states.get(iid) if isinstance(states.get(iid), dict) else {}
                if self.live_for(ask["id"], iid, ask) is not None or (
                        st.get("state") in REVIEW_FINAL and st.get("answer_id") not in self.retracted):
                    continue
                recs.append({"type": "answer", "id": rid, "ask_id": ask["id"], "key": ask.get("key"),
                             "desk": {"machine": desk.get("machine"), "path": desk.get("path"),
                                      "label": desk.get("label")},
                             "asked_at": ask.get("asked_at"), "question": ask.get("question"),
                             "options": list(ask.get("options") or []),
                             "asked_by": (ask.get("asked_by") or {}).get("label"),
                             **compose_review_answer(ask, iid, choice, "", rev), "bulk": batch, "draft": True,
                             "at": iso(now), "at_ms": int(now * 1000), "by": who, "device": ip})
            for rec in recs:
                try:
                    self._append(rec)
                except OSError:
                    self._settle()
                    raise Invalid(self.confirm_stopped(ids, rec["id"]), 503) from None
            return [self.by_id[rid] for rid in ids.values() if rid in self.by_id], bool(recs)

    def confirm_stopped(self, ids, failed):

        read = {iid for iid, rid in ids.items() if rid in self.by_id}
        unknown = [iid for iid, rid in ids.items() if rid == failed and iid in read]
        parts = [(label, got) for label, got in (
            ("Recorded already", [i for i in ids if i in read and i not in unknown]),
            ("not known", [f"{i} (the same tap checks it)" for i in unknown]),
            ("not recorded", [i for i in ids if i not in read])) if got]
        head = "Nothing was recorded: tap Confirm all again." if not read else \
            "Not all were recorded: tap Confirm all again to record the rest."
        body = "; ".join(f"{label}: {', '.join(got)}" for label, got in parts)
        return f"{head} {body[0].upper()}{body[1:]}."

    def undo_agents(self, bulk, now):

        with self.locked():
            recs = [r for r in self.entries if r.get("bulk") == bulk and r["type"] == "answer"]
            if not recs or not NONCE_RE.fullmatch(bulk or ""):
                raise Invalid("There is no such confirm.")
            if now >= min(r["at_ms"] for r in recs) / 1000 + UNDO_SECONDS:
                raise Invalid("Too late to undo all: delivery has started. Use Wait, no on each item.")
            for r in recs:
                if r["id"] not in self.undone:
                    self._append({"type": "undo", "id": r["id"], "at": iso(now)})
            return recs

    def mark_for(self, ask, kind):

        for rec in reversed(self.marks):
            if (rec["ask_id"] == ask["id"] and rec["type"] == kind and rec["id"] not in self.undone
                    and (kind != "ack" or rec.get("asked_at") == ask.get("asked_at"))):
                return rec
        return None

    def mark(self, kind, nonce, ask, now, who, ip):

        with self.locked():
            if nonce in self.marks_by_id or nonce in self.by_id:
                rec = self.marks_by_id.get(nonce) or self.by_id[nonce]
                if rec["type"] != kind:
                    raise Invalid("That form was already used. Reload.")
                return rec, False
            live = self.mark_for(ask, kind)
            if live is not None:
                return live, False
            desk = ask.get("desk") or {}
            reason, why = urgent_of(ask)
            rec = {"type": kind, "id": nonce, "ask_id": ask["id"], "key": ask.get("key"),
                   "desk": {"machine": desk.get("machine"), "path": desk.get("path"), "label": desk.get("label")},
                   "asked_at": ask.get("asked_at"), "question": ask.get("question"),
                   "priority": priority_of(ask), "reason": reason}
            if kind == "lower":
                blocks = blocks_of(ask)
                rec.update(to=2 if blocks else 3, blocks=blocks)
            rec.update({"at": iso(now), "at_ms": int(now * 1000), "by": who, "device": ip})
            return self._append(rec), True

    def get(self, rec_id):

        return self.by_id.get(rec_id) or self.marks_by_id.get(rec_id)

    def live_marks(self, kind):

        with self.locked():
            out = {}
            for rec in self.marks:
                if rec["type"] == kind and rec["id"] not in self.undone:
                    out[rec["ask_id"]] = rec
            return out

    def pending_marks(self, now):

        with self.locked():
            return [r for r in reversed(self.marks)
                    if r["id"] not in self.undone and now < r["at_ms"] / 1000 + UNDO_SECONDS]

    def undo(self, answer_id, now):

        with self.locked():
            rec = self.by_id.get(answer_id) or self.marks_by_id.get(answer_id)
            if rec is None:
                raise Invalid("There is no such answer.")
            if answer_id in self.undone:
                return rec
            if now >= rec["at_ms"] / 1000 + UNDO_SECONDS:
                raise Invalid("Too late to undo: delivery has started.")
            self._append({"type": "undo", "id": answer_id, "at": iso(now)})
            return rec

    def retract(self, nonce, answer_id, now, who, ip):

        with self.locked():
            rec = self.by_id.get(answer_id)
            if rec is None:
                raise Invalid("There is no such answer.")
            if answer_id in self.undone:
                return rec, "undone"
            if answer_id in self.retracted:
                return self.retracted[answer_id], "retracted"
            if nonce in self.by_id or nonce in self.marks_by_id or nonce in self.retracts_by_id:
                raise Invalid("That form was already used. Reload.")
            if now < rec["at_ms"] / 1000 + UNDO_SECONDS:
                self._append({"type": "undo", "id": answer_id, "at": iso(now)})
                return rec, "undone"
            r = {"type": "retract", "id": nonce, "answer": answer_id, "ask_id": rec["ask_id"], "key": rec.get("key"),
                 "desk": rec.get("desk"), "asked_at": rec.get("asked_at"), "question": rec.get("question"),
                 "at": iso(now), "at_ms": int(now * 1000), "by": who, "device": ip}
            self._append(r)
            return r, "retracted"

    def is_undone(self, answer_id):
        return answer_id in self.undone

    def restored(self):

        with self.locked():
            return {r["ask_id"]: r for r in self.retracted.values() if "item" not in self.by_id.get(r["answer"], {})}

    def live_ask_ids(self, reviews=()):

        with self.locked():
            refused = self.refused_hq()
            return {r["ask_id"] for r in self.entries
                    if r["id"] not in self.undone and r["id"] not in self.retracted and "item" not in r
                    and r["id"] not in refused
                    and r["ask_id"] not in reviews}

    def recent(self, n=RECENT_ANSWERS):
        with self.locked():
            return [r for r in reversed(self.entries) if r["id"] not in self.undone][:n]

    def all(self):
        return self.recent(None)


def answer_state(rec, delivery, now, retract=None):

    if retract is not None:
        d = delivery.get(retract["id"]) or {}
        if d.get("state") not in ("delivered", "asker_gone", "not_applied"):
            return "retracting", (f"retraction failed {d['attempts']} time(s): {d.get('last_error') or '?'}"
                                  if d.get("attempts") else None)
        return ("restored", d.get("detail")) if d.get("restored") else ("not_restored", d.get("detail"))
    if now < rec["at_ms"] / 1000 + UNDO_SECONDS:
        return "pending", None
    d = delivery.get(rec["id"]) or {}
    state = d.get("state") or "delivering"
    detail = d.get("detail")
    if state == "delivering" and d.get("attempts"):
        nxt = iso_ts(d.get("next_try_at"))
        when = f"; next try in {fmt_age(max(0, nxt - now))}" if nxt else ""
        detail = f"delivery failed {d['attempts']} time(s): {d.get('last_error') or '?'}{when}"
    return state, detail




LAST_READ = {}
LAST_READ_LOCK = threading.Lock()


def read_json(path, key):

    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        got = (data.get(key) or [], data.get("generated_at"))
    except (OSError, ValueError, AttributeError, RecursionError):
        with LAST_READ_LOCK:
            return LAST_READ.get((str(path), key), ([], None))
    with LAST_READ_LOCK:
        LAST_READ[(str(path), key)] = got
    return got


def answer_form_stamp(ask):
    return ask.get("mac_run_revision") or ask.get("asked_at")


def priority_of(ask):
    p = ask.get("priority")
    return p if p in PRIORITIES else DEFAULT_PRIORITY


def urgent_of(ask):

    u = ask.get("urgent")
    if priority_of(ask) != 1 or not isinstance(u, dict):
        return None, None
    reason = u.get("reason") if u.get("reason") in URGENT_REASONS else None
    why = " ".join(CONTROL_RE.sub(" ", str(u.get("why") or "")).split())[:LEVEL_TEXT_MAX] or None
    return reason, why


def urgent_label(reason):
    return URGENT_LABELS.get(reason, reason or "urgent")


def blocks_of(ask):

    b = ask.get("blocks")
    b = " ".join(CONTROL_RE.sub(" ", b).split())[:LEVEL_TEXT_MAX] if isinstance(b, str) else ""
    return b or None


def lowered_view(asks, lowered, delivery):

    out = []
    for a in asks:
        rec = lowered.get(a.get("id"))
        done = (delivery.get(rec["id"]) or {}).get("state") in ("delivered", "asker_gone", "not_applied") \
            if rec else True
        if not done and priority_of(a) == 1:
            a = dict(a, priority=3 if a.get("blocking") is False else rec.get("to") or 3, lowered_by_you=rec)
        out.append(a)
    return sorted(out, key=ask_sort_key)


def owner_ask_lists(asks, lowered, delivery, live, restored, acks, now):

    back = {aid: r for aid, r in (restored or {}).items() if answer_state(None, delivery, now, r)[0] == "restored"}
    held = set(restored or {}) - set(back)
    waiting, closing = [], []
    for a in lowered_view(asks, lowered or {}, delivery):
        aid = a["id"]
        if aid in live:
            closing.append(a)
        elif aid not in held and not (aid in acks and acks[aid].get("asked_at") == a.get("asked_at")):
            waiting.append(dict(a, restored=True) if aid in back and back[aid].get("asked_at") == a.get("asked_at")
                           else a)
    return waiting, closing


def ask_sort_key(ask):

    order = ask.get("order")
    order = order if isinstance(order, int) and not isinstance(order, bool) else None
    return (priority_of(ask), order is None, order or 0, ask.get("asked_at") or "", ask.get("key") or "")


def read_asks(hq):

    asks, at = read_json(Path(hq) / "data/asks.json", "asks")
    asks = [a for a in asks if isinstance(a, dict) and a.get("id")]
    journal = []
    if any(a.get("blocks") or a.get("options") for a in asks):
        flow_data = read_json(Path(hq) / "data/flow.json", "flow")[0]
        journal = flow_data.get("journal") if isinstance(flow_data, dict) else []
    asks = flow.owner_view(asks, read_json(Path(hq) / "data/lists.json", "desks")[0],
                           journal if isinstance(journal, list) else [])
    return sorted(asks, key=ask_sort_key), at


def read_delivery(hq):

    recs, _ = read_json(Path(hq) / "data/answers.json", "answers")
    return {r["id"]: r for r in recs if isinstance(r, dict) and r.get("id")}


def read_backlog(hq):
    items, _ = read_json(Path(hq) / "data/backlog.json", "backlog")
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("desk"), dict)]


def read_desks(hq):

    desks, _ = read_json(Path(hq) / "data/desks.json", "desks")
    out = []
    for d in desks:
        if isinstance(d, dict) and d.get("machine") and d.get("path"):
            ident = f"{d['machine']}:{d['path']}"
            label = " ".join(CONTROL_RE.sub("", str(d.get("label") or ident)).split())
            out.append({"id": ident, "label": label})
    return out


def shortcut_desks(desks):

    out, taken = [SHORTCUT_HQ], {SHORTCUT_HQ["label"]}
    for d in desks:
        base = f"{d['label']} ({d['id'].split(':', 1)[0]})"
        label, n = base, 1
        while label in taken:
            n += 1
            label = f"{base} {n}"
        taken.add(label)
        out.append({"id": d["id"], "label": label})
    return out


def request_nonce(request):

    return hashlib.sha256(b"shortcut-request:" + request.encode()).hexdigest()[:24]




def _sibling(name):

    path = Path(__file__).resolve().with_name(name + ".py")
    spec = importlib.util.spec_from_file_location("hq_portal_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return path, module


FLOW_FILE, flow = _sibling("flow")
TOPICS_FILE, topics = _sibling("topics")
SEARCH_FILE, search = _sibling("search")
GITHUB_APP_FILE, github_app = _sibling("github_app")
STATIC_DIR = Path(__file__).resolve().with_name("static")
VOICE_REVIEW_FILE = FLOW_FILE.with_name("voice_review.py")
_spec = importlib.util.spec_from_file_location("hq_portal_voice_review", VOICE_REVIEW_FILE)
voice_review = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = voice_review
_spec.loader.exec_module(voice_review)
EVENTS_TAIL = 64 * 1024


def read_events_tail(path, size=EVENTS_TAIL):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            end = fh.tell()
            fh.seek(max(0, end - size))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[1:] if end > size else lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def read_front(path, limit=16384):

    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(limit)
    except OSError:
        return None, None
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    fields = {}
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == "---":
            return fields, "\n".join(lines[i + 1:]).strip()
        k, sep, v = line.partition(":")
        if sep:
            fields[k.strip()] = one_line(v, 300)
    return fields, ""


def read_inbox_files(hq, names=None):

    inbox = Path(hq) / "INBOX"
    out = []
    if names is None:
        try:
            names = sorted(p.name for p in inbox.glob("*.md"))
        except OSError:
            names = []
        places = (inbox,)
    else:
        places = (inbox, inbox / "triaged")
    for name in names:
        if "/" in name or not name.endswith(".md"):
            continue
        for place in places:
            fields, body = read_front(place / name)
            if fields is None:
                continue
            if fields.get("from") != "owner":
                out.append({"file": name, "title": fields.get("title") or name, "from": fields.get("from"),
                            "machine": fields.get("machine"), "desk": fields.get("desk"),
                            "session": fields.get("session"), "body": body,
                            "urgent_mail": fields.get("via") == "mailcheck-urgent" and fields.get("priority") == "1"})
            break
    return out


class FlowSeen:


    def __init__(self):
        self.lock = threading.Lock()
        self.first = {}
        self.looked = None

    def update(self, addresses, now_ms):
        with self.lock:
            fresh = self.looked is not None and now_ms - self.looked < flow.ARROW_MS
            for a in addresses:
                if a not in self.first:
                    self.first[a] = now_ms if fresh else 0
            for a in list(self.first):
                if a not in addresses:
                    del self.first[a]
            self.looked = now_ms
            return [(a, t) for a, t in self.first.items() if t]


def flow_paths(cfg):

    data = cfg.hq / "data"
    return watched_paths(cfg) + [data / "sessions.json", data / "decisions.json", data / "events.jsonl",
                                 data / "ready.json"]


def flow_when(ts, now):

    zone = ZoneInfo(OWNER_TZ)
    when, today = dt.datetime.fromtimestamp(ts, zone), dt.datetime.fromtimestamp(now, zone)
    year = f" {when.year}" if when.year != today.year else ""
    return f"{when:%b} {when.day}{year}, {when:%H:%M} {when:%Z}"




def watched_paths(cfg):

    data = cfg.hq / "data"
    return [data / "asks.json", data / "lists.json", data / "flow.json", data / "answers.json", data / "backlog.json", data / "desks.json",
            data / "reminders.json", data / "note-receipts.json", data / "mac.json", cfg.hq / "MAC" / "requests", cfg.hq / "INBOX", cfg.hq / "INBOX" / "triaged",
            cfg.state / "answers.jsonl", cfg.state / "notes.jsonl", cfg.state / CHAT_NOTES, cfg.state / "reminders.jsonl",
            cfg.state / POKES, data / "pokes.json",
            cfg.state / PUSH_SUBS, cfg.state / PUSH_LOG,
            cfg.state / VOICE_QUEUE / "new", cfg.state / VOICE_QUEUE / "jobs",
            cfg.state / VOICE_QUEUE / "speaker-confirmations"]


def page_version(paths):

    sig = []
    for path in paths:
        try:
            st = os.stat(path)
            sig.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            sig.append(None)
    return hashlib.sha256(repr(sig).encode()).hexdigest()[:16]


class Watcher:


    def __init__(self, paths, interval=WATCH_INTERVAL, cap=MAX_STREAMS):
        self.paths, self.interval, self.cap = paths, interval, cap
        self.cond = threading.Condition()
        self.version = page_version(paths)
        self.streams = 0
        self.stopped = False
        self.thread = None

    def join(self):
        with self.cond:
            if self.stopped or self.streams >= self.cap:
                return False
            self.streams += 1
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="portal-watch", daemon=True)
                self.thread.start()

            self.version = page_version(self.paths)
            self.cond.notify_all()
            return True

    def leave(self):
        with self.cond:
            self.streams -= 1
            self.cond.notify_all()

    def stop(self):
        with self.cond:
            self.stopped = True
            self.cond.notify_all()

    def wait(self, seen, timeout):

        with self.cond:
            self.cond.wait_for(lambda: self.stopped or self.version != seen, timeout)
            return None if self.stopped else self.version

    def _run(self):
        while True:
            with self.cond:
                self.cond.wait_for(lambda: self.stopped or self.streams > 0)
                if self.stopped:
                    return
            version = page_version(self.paths)
            with self.cond:
                if version != self.version:
                    self.version = version
                    self.cond.notify_all()
                if self.cond.wait_for(lambda: self.stopped, self.interval):
                    return




def e(value):
    return html.escape("" if value is None else str(value), quote=True)


def anchor(ident):
    return "a" + hashlib.sha256(str(ident).encode()).hexdigest()[:10]


def desk_name(ask):

    desk = ask.get("desk") or {}
    name = str(desk.get("label") or desk.get("path") or "?")
    if desk.get("pushed_at"):
        name += " · on the Mac" if desk.get("machine") == "mac" else f" · on {desk.get('machine')}"
    return name


def age_short(seconds):
    if seconds is None:
        return "?"
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    return f"{hours} h" if hours < 48 else f"{hours // 24} d"





INLINE_MAX = 2000
URL_SHOW = 56
_CODE = r"`([^`\n]+)`"
_BOLD = r"\*\*(?=\S)(.+?)(?<=\S)\*\*"
_URL = r"((?i:https?)://[^\s<>\"`]+)"
_REF = r"(?<![\w/#])#(\d{1,6})\b"
INLINE = re.compile("|".join((_CODE, _BOLD, _URL, _REF)))
INLINE_IN_BOLD = re.compile("|".join((_CODE, r"(?!)(.)", _URL, _REF)))
LIST_OL = re.compile(r"^(\d{1,3})[.)]\s+(\S.*)$")
LIST_UL = re.compile(r"^[-•]\s+(\S.*)$")


def link_parts(raw):

    url, tail = flow.url_punctuation(raw)
    return flow.safe_link(url), tail


def render_inline(text, pattern=INLINE):

    text = flow.redact_urls(text)
    if len(text) > INLINE_MAX:
        return e(text)
    out, pos = [], 0
    for m in pattern.finditer(text):
        code, bold, url, ref = m.groups()
        if url is not None:
            link, tail = link_parts(url)
            if link is None:
                piece = flow.REDACTED_URL + e(tail)
            else:
                shown = link if len(link) <= URL_SHOW else link[:URL_SHOW - 1] + "…"
                piece = f'<a href="{e(link)}" rel="noopener noreferrer" target="_blank">{e(shown)}</a>{e(tail)}'
        elif code is not None:
            piece = f"<code>{e(code)}</code>"
        elif bold is not None:
            piece = f"<strong>{render_inline(bold, INLINE_IN_BOLD)}</strong>"
        else:
            piece = f'<span class="ref">#{e(ref)}</span>'
        out.append(e(text[pos:m.start()]))
        out.append(piece)
        pos = m.end()
    out.append(e(text[pos:]))
    return "".join(out)


def render_text(text):

    blocks, para, items, kind = [], [], [], None

    def flush():
        nonlocal para, items, kind
        if para:
            inner = "<br>".join(render_inline(x) for x in para)
            only = para[0].strip() if len(para) == 1 else ""
            link, tail = link_parts(only) if re.fullmatch(_URL, only) else (None, "")
            cls = ' class="linkline"' if link and not tail else ""
            blocks.append(f"<p{cls}>{inner}</p>")
        if items:
            tag = "ol" if kind == "ol" else "ul"
            lis = "".join(f'<li value="{n}">{body}</li>' if n else f"<li>{body}</li>" for n, body in items)
            blocks.append(f"<{tag}>{lis}</{tag}>")
        para, items, kind = [], [], None

    for raw in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            flush()
            continue
        indented = line[:1] in " \t"
        body = line.strip()
        ol, ul = LIST_OL.match(body), LIST_UL.match(body)
        if ol or ul:
            want = "ol" if ol else "ul"
            if kind != want:
                flush()
                kind = want
            items.append((int(ol.group(1)) if ol else 0, render_inline((ol or ul).group(2 if ol else 1))))
        elif indented and items:
            n, prev = items[-1]
            items[-1] = (n, prev + "<br>" + render_inline(body))
        else:
            if items:
                flush()
            para.append(body)
    flush()
    return "".join(blocks)


QUESTION_FENCE = re.compile(
    r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*[A-Za-z0-9_+.-]*[ \t]*\n"
    r"(.*?)^[ \t]{0,3}\1[ \t]*(?:\n|$)", re.MULTILINE | re.DOTALL)


def render_question(text):
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    parts = []
    end = 0
    for fence in QUESTION_FENCE.finditer(text):
        parts.append(render_text(text[end:fence.start()]))
        command = flow.redact_urls(fence.group(2).removesuffix("\n"))
        parts.append(
            '<div class="ask-code"><pre><code>' + e(command) + '</code></pre>'
            f'<button type="button" class="copy code-copy" data-copy="{e(command)}">'
            'Copy<span class="ctxt" aria-live="polite"></span></button></div>')
        end = fence.end()
    parts.append(render_text(text[end:]))
    return "".join(parts)


def split_question(text):

    lines = str(text or "").strip().split("\n")
    return lines[0].strip(), "\n".join(lines[1:]).strip("\n")


def is_fyi(ask):

    if priority_of(ask) == 1:
        return False
    if ask.get("kind") == "fyi":
        return True
    labels = {option_label(str(o)).lower() for o in ask.get("options") or []}
    return labels == {"ok", "object"} and len(ask.get("options") or []) == 2


def level_line(ask):

    if ask.get("lowered_by_you"):
        return '<span class="lvl low">Not urgent: you lowered it</span>'
    p = priority_of(ask)
    if p == 1:
        reason, why = urgent_of(ask)
        return (f'<span class="lvl p1"><b>{e(urgent_label(reason))}</b>'
                + (f": {e(why)}" if why else "") + "</span>")
    if p == 2 and ask.get("blocks_line") and not is_fyi(ask):
        return f'<span class="lvl p2">{e(ask["blocks_line"])}</span>'
    return ""


def live_attrs(kind, state, say, urgent=False):

    sig = hashlib.sha256("\x1f".join(map(str, state)).encode()).hexdigest()[:10]
    return (f' data-kind="{kind}" data-sig="{sig}" data-say="{e(one_line(say, 120))}"'
            + (" data-urgent" if urgent else ""))


def status_mark(kind, label=None):

    shape = f'<span class="st st-{kind}" aria-hidden="true"></span>'
    return shape + (f'<span class="sr">{e(label)}. </span>' if label else "")


APPROVES_TEXT = "approves the browser change"


def approves_of(ask):

    label = ask.get("approves")
    labels = [option_label(str(o)) for o in ask.get("options") or []]
    return label if isinstance(label, str) and label in labels and not is_reply(ask) else None


def render_option(option, rec, approves=None, words=""):

    label = option_label(option)
    m = OPTION_LABEL.match(option)
    mark = rec is not None and label == rec
    badge = f'<span class="k">{e(label)}</span>' if m else ""
    text = option[m.end():] if m else option
    tag = '<span class="tag">Recommended</span>' if mark else ""
    if approves is not None and label == approves:
        tag += f'<span class="approves"> ({APPROVES_TEXT})</span>'
    return (f'<button class="opt{" rec" if mark else ""}" type="submit" name="choice" value="{e(label)}">'
            f'{badge}<span class="t">{e(text)}'
            + (f'<span class="owords">{e(words)}</span>' if words else "") + f'{tag}</span></button>')


def render_thumbs(names):

    names = [n for n in names or [] if isinstance(n, str) and IMAGE_NAME_RE.match(n)]
    if not names:
        return ""
    return ('<span class="thumbs">' + "".join(
        f'<a href="/attachments/{e(n)}"><img src="/attachments/{e(n)}" '
        f'alt="Image {i}" loading="lazy" width="72" height="72"></a>' for i, n in enumerate(names, 1)) + "</span>")


COPY_ICON = ('Copy')
DOC_ICON = ('File')


def copy_text(ask):

    title, body = split_question(ask.get("question"))
    parts = [title] + ([body.strip()] if body.strip() else [])
    rec = ask.get("recommend")
    opts = [" ".join(str(o).split()) for o in ask.get("options") or []]
    if opts:
        parts.append("\n".join(o + (" (recommended)" if rec is not None and option_label(o) == rec else "")
                               for o in opts))
    return "\n\n".join(parts)


def copy_button(ask):

    return (f'<button type="button" class="copy" data-copy="{e(flow.redact_urls(copy_text(ask)))}" aria-label="Copy question" '
            f'title="Copy question">{COPY_ICON}<span class="ctxt" aria-live="polite"></span></button>')


def ask_files(ask):

    out = []
    for f in ask.get("files") or []:
        if not isinstance(f, dict) or not isinstance(f.get("file"), str):
            continue
        kind = f.get("type")
        if (kind == "md" and DOC_NAME_RE.match(f["file"])) or (kind != "md" and IMAGE_NAME_RE.match(f["file"])):
            out.append({"name": " ".join(CONTROL_RE.sub("", str(f.get("name") or "")).split())[:120] or f["file"],
                        "file": f["file"], "type": "md" if kind == "md" else "image"})
    return out


def render_docs(ask):

    docs = [f for f in ask_files(ask) if f["type"] == "md"]
    if not docs:
        return ""
    return ('<ul class="docs">' + "".join(
        f'<li><a class="doc" href="/doc/{e(f["file"])}">{DOC_ICON}<span>{e(f["name"])}</span></a></li>'
        for f in docs) + "</ul>")









MD_DEPTH = 8
_MD_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_MD_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_MD_RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_MD_ITEM = re.compile(r"^( {0,12})([-*+]|\d{1,9}[.)])(?:[ \t]+(.*))?$")
_MD_QUOTE = re.compile(r"^ {0,3}> ?(.*)$")
_MD_TABLE_SEP = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_MD_INLINE = re.compile(
    r"(?P<tick>`{1,3})(?P<code>[^\n]{1,2000}?)(?P=tick)"
    r"|!\[(?P<alt>[^\]\n]{0,300})\]\((?P<src>[^)\s]{1,500})(?:[ \t]+\"[^\"\n]{0,200}\")?\)"
    r"|\[(?P<text>[^\]\n]{1,500})\]\((?P<href>[^)\s]{1,2000})(?:[ \t]+\"[^\"\n]{0,200}\")?\)"
    r"|<(?P<auto>https://[^\s<>\"]{1,2000})>"
    r"|(?P<url>https://[^\s<>\"'`]{1,2000}[^\s<>\"'`.,;:!?)\]])")
_MD_EMPHASIS = [(re.compile(r"\*\*(?=\S)([^\n]{1,500}?)(?<=\S)\*\*"), "strong"),
                (re.compile(r"(?<!\w)__(?=\S)([^\n]{1,500}?)(?<=\S)__(?!\w)"), "strong"),
                (re.compile(r"(?<![*\w])\*(?=[^\s*])([^\n]{1,500}?)(?<=[^\s*])\*(?![*\w])"), "em"),
                (re.compile(r"(?<!\w)_(?=[^\s_])([^\n]{1,500}?)(?<=[^\s_])_(?!\w)"), "em"),
                (re.compile(r"~~(?=\S)([^\n]{1,500}?)(?<=\S)~~"), "del")]


def _md_text(text):

    out = e(flow.redact_urls(text))
    for pattern, tag in _MD_EMPHASIS:
        out = pattern.sub(lambda m, t=tag: f"<{t}>{m.group(1)}</{t}>", out)
    return out


def md_inline(text, images, links=True):

    out, pos = [], 0
    for m in _MD_INLINE.finditer(text):
        if not links and (m.group("href") or m.group("auto") or m.group("url")):
            continue
        out.append(_md_text(text[pos:m.start()]))
        pos = m.end()
        if m.group("tick"):
            out.append(f"<code>{e(m.group('code').strip())}</code>")
        elif m.group("src") is not None:
            src = m.group("src")
            src = src[2:] if src.startswith("./") else src
            served = images.get(src)
            alt = m.group("alt").strip()
            out.append(f'<img src="/attachments/{e(served)}" alt="{e(alt)}" loading="lazy">'
                       if served and IMAGE_NAME_RE.match(served)
                       else f'<span class="mdmiss">[image: {e(alt or src)}]</span>')
        elif m.group("href") is not None:
            label = md_inline(m.group("text"), images, links=False)
            href = flow.safe_link(m.group("href"))
            out.append(f'<a href="{e(href)}" rel="noopener noreferrer" target="_blank">{label}</a>' if href else label)
        else:
            url = m.group("auto") or m.group("url")
            href = flow.safe_link(url)
            out.append(f'<a href="{e(href)}" rel="noopener noreferrer" target="_blank">{e(url)}</a>'
                       if href else flow.REDACTED_URL)
    out.append(_md_text(text[pos:]))
    return "".join(out)


def _md_cells(line):

    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line)]


def _md_table(head, sep, rows, images):
    aligns = []
    for c in _md_cells(sep):
        left, right = c.startswith(":"), c.endswith(":")
        aligns.append(' class="al-c"' if left and right else ' class="al-r"' if right else "")
    n = len(aligns)

    def row(cells, tag):
        cells = (cells + [""] * n)[:n]
        return "<tr>" + "".join(f"<{tag}{a}>{md_inline(c, images)}</{tag}>" for c, a in zip(cells, aligns)) + "</tr>"

    body = "".join(row(_md_cells(r), "td") for r in rows)
    return (f'<div class="tbl"><table><thead>{row(_md_cells(head), "th")}</thead>'
            + (f"<tbody>{body}</tbody>" if body else "") + "</table></div>")


def _md_list(lines, images, depth):

    first = _MD_ITEM.match(lines[0])
    indent, ordered = len(first.group(1)), not first.group(2)[0] in "-*+"
    items = []
    for line in lines:
        m = _MD_ITEM.match(line)
        if m and len(m.group(1)) <= indent + 1 and (not m.group(2)[0] in "-*+") == ordered:
            items.append([m.group(3) or "", int(m.group(2)[:-1]) if ordered else None])
        else:
            items[-1].append(line[indent + 2:] if line[:indent + 2].strip() == "" else line.lstrip())
    out = []
    for item in items:
        text, num, rest = item[0], item[1], item[2:]
        box = re.match(r"\[([ xX])\][ \t]+", text)
        if box:
            text = ("☑ " if box.group(1) != " " else "☐ ") + text[box.end():]
        inner = _md_blocks([text] + rest, images, depth + 1)
        if inner.startswith("<p>") and inner.count("<p>") == 1:
            inner = inner[3:].replace("</p>", "", 1)
        out.append((num, inner))
    tag = "ol" if ordered else "ul"
    start = f' start="{out[0][0]}"' if ordered and out[0][0] not in (None, 1) else ""
    return f"<{tag}{start}>" + "".join(f"<li>{inner}</li>" for _, inner in out) + f"</{tag}>"


def _md_blocks(lines, images, depth=0):
    out, i, para = [], 0, []

    def flush():
        if para:
            out.append("<p>" + "<br>".join(md_inline(x, images) for x in para) + "</p>")
            para.clear()

    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush()
            i += 1
            continue
        fence = _MD_FENCE.match(line)
        if fence:
            flush()
            mark, code = fence.group(1), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                code.append(lines[i])
                i += 1
            out.append(f"<pre><code>{e(chr(10).join(code))}</code></pre>")
            i += 1
            continue
        heading = _MD_HEADING.match(line)
        if heading:
            flush()
            n = len(heading.group(1))
            out.append(f"<h{n}>{md_inline(heading.group(2) or '', images)}</h{n}>")
            i += 1
            continue
        if _MD_RULE.match(line):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if depth < MD_DEPTH and _MD_QUOTE.match(line):
            flush()
            quoted = []
            while i < len(lines) and lines[i].strip() and _MD_QUOTE.match(lines[i]):
                quoted.append(_MD_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append(f"<blockquote>{_md_blocks(quoted, images, depth + 1)}</blockquote>")
            continue
        if ("|" in line and i + 1 < len(lines) and "-" in lines[i + 1] and _MD_TABLE_SEP.match(lines[i + 1])
                and len(_md_cells(lines[i + 1])) == len(_md_cells(line))):
            flush()
            head, sep, rows = line, lines[i + 1], []
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append(lines[i])
                i += 1
            out.append(_md_table(head, sep, rows, images))
            continue
        item = _MD_ITEM.match(line)
        if depth < MD_DEPTH and item:
            flush()
            block, indent = [line], len(item.group(1))
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if not nxt.strip():

                    j = i
                    while j < len(lines) and not lines[j].strip():
                        j += 1
                    if j < len(lines) and (lines[j][:indent + 2].strip() == "" or
                                           (_MD_ITEM.match(lines[j]) and len(_MD_ITEM.match(lines[j]).group(1)) <= indent + 1)):
                        block += lines[i:j]
                        i = j
                        continue
                    break
                m = _MD_ITEM.match(nxt)
                if m or nxt[:indent + 2].strip() == "" or not (
                        _MD_FENCE.match(nxt) or _MD_HEADING.match(nxt) or _MD_RULE.match(nxt) or _MD_QUOTE.match(nxt)):
                    if m and len(m.group(1)) <= indent + 1 and (m.group(2)[0] in "-*+") != (item.group(2)[0] in "-*+"):
                        break
                    block.append(nxt)
                    i += 1
                    continue
                break
            out.append(_md_list(block, images, depth))
            continue
        para.append(line.strip())
        i += 1
    flush()
    return "".join(out)


def render_markdown(text, images=None):

    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "�").split("\n")
    return _md_blocks(lines, images or {})


def doc_view(title, body, back):

    return (f'<div class="docview" id="docview" role="dialog" aria-modal="true" aria-labelledby="docview-h">'
            f'<div class="dbar"><h2 id="docview-h">{e(title)}</h2>'
            f'<a class="dclose" href="{e(back)}" data-back="any" aria-label="Close {e(title)}">Close</a></div>'
            f'<div class="md" tabindex="0"><article class="mdin">{body}</article></div></div>')


def doc_page(view, build=None):

    v = f"?v={e(build)}" if build else ""
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
            '<meta name="color-scheme" content="light dark">'
            f'<link rel="stylesheet" href="/style.css{v}"><title>HQ Portal</title></head>'
            f'<body class="docpage">{view}<script src="/sheet.js{v}"></script></body></html>\n')


def file_input(ident, label="Add images"):

    return (f'<label class="files" for="f-{ident}"><span>{label}</span>'
            f'<input id="f-{ident}" type="file" name="{FILE_FIELD}" accept="image/*" multiple></label>'
            f'<p class="fhint">Up to {MAX_IMAGES} images, {MAX_IMAGE // 1048576} MB each, '
            f'{MAX_UPLOAD // 1048576} MB in all.</p>')


IMAGE_ICON = ('Add')
MIC_ICON = ('Talk')


def image_dialog():

    return ('<button type="button" class="icon-btn" data-open="d-images" aria-haspopup="dialog" '
            f'aria-label="Add images" title="Add images">{IMAGE_ICON}<span class="badge" hidden></span></button>'
            '<dialog class="pick" id="d-images" aria-labelledby="d-images-h"><h3 id="d-images-h">Add images</h3>'
            '<label class="pickbtn" for="f-note" role="button" tabindex="0">Choose images</label>'
            f'<input id="f-note" class="sr" type="file" name="{FILE_FIELD}" accept="image/*" multiple '
            'aria-hidden="true" tabindex="-1"><p class="derr" role="alert" hidden></p>'
            '<ul class="flist" hidden></ul>'
            f'<p class="fhint">Up to {MAX_IMAGES} images, {MAX_IMAGE // 1048576} MB each, '
            f'{MAX_UPLOAD // 1048576} MB in all.</p>'
            '<button type="button" class="secondary done" data-close>Done</button></dialog>')


def voice_dialog(meeting_max):

    return ('<button type="button" class="icon-btn" data-open="d-voice" aria-haspopup="dialog" '
            f'aria-label="Add a voice memo" title="Add a voice memo">{MIC_ICON}<span class="badge" hidden></span></button>'
            '<dialog class="pick" id="d-voice" aria-labelledby="d-voice-h"><h3 id="d-voice-h">Add a voice memo</h3>'
            '<label class="pickbtn" for="f-voice" role="button" tabindex="0">Choose a recording</label>'
            f'<input id="f-voice" class="sr" type="file" name="{AUDIO_FIELD}" '
            'accept="audio/*,.m4a,.mp3,.wav,.webm,.ogg,.flac" aria-hidden="true" tabindex="-1">'
            '<p class="derr" role="alert" hidden></p><p class="fname" hidden></p>'
            '<label class="meet"><input type="checkbox" name="meeting" value="1" aria-describedby="d-voice-m"> Meeting</label>'
            f'<p class="fhint" id="d-voice-m">A meeting goes to AssemblyAI. Otherwise it is a note from you, '
            f'transcribed on hub-node. Up to {meeting_max // 1048576} MB.</p>'
            '<button type="button" class="secondary done" data-close>Done</button></dialog>')


def note_attachments(meeting_max):

    return '<div class="attach">' + image_dialog() + voice_dialog(meeting_max) + '</div>'


def space_of(ask):

    desk = ask.get("desk") or {}
    label = " ".join(CONTROL_RE.sub("", str(desk.get("label") or desk.get("path") or "Other")).split())
    return label.split(" / ", 1)[0].strip() or "Other"


def item_id(ask_id):

    return hashlib.sha256(str(ask_id).encode()).hexdigest()[:16]


ITEM_ID_RE = re.compile(r"^[0-9a-f]{16}$")


def render_item_body(ask, now, token, marks="", review="", mac_releases=()):

    by = ask.get("asked_by") or {}
    asked = iso_ts(ask.get("asked_at"))
    options = [str(o) for o in ask.get("options") or []]
    _, body = split_question(flow.redact_urls(str(ask.get("question") or "")))
    ident = anchor(ask.get("id"))
    rows = [f'<div class="item" data-item="{item_id(ask.get("id"))}" data-rev="{e(ask.get("asked_at"))}">'
            f'<div class="fromrow"><p class="from">{e(desk_name(ask))} · asked '
            f'{e(fmt_age(None if asked is None else now - asked))} ago · by {e(by.get("label") or "?")}</p>'
            f'{copy_button(ask)}</div>']
    level = level_line(ask)
    if level:
        rows.append(f'<p class="ilevel">{level}</p>')
    rows.append(marks)
    if body.strip():
        rows.append(f'<div class="prose">{render_question(body)}</div>')
    rows.append(render_thumbs(ask.get("images")))
    rows.append(render_docs(ask))
    rows.extend(f'<p class="mac-release">{e(line)}</p>' for line in mac_releases)
    missing = ask.get("images_missing")
    if isinstance(missing, int) and not isinstance(missing, bool) and missing > 0:
        rows.append(f'<p class="fhint">{missing} more image{"s" if missing > 1 else ""} on '
                    f'{e((ask.get("desk") or {}).get("machine") or "the desk's machine")}, not at HQ yet.</p>')
    if is_review(ask):
        rows.append((review or f'<p class="sact"><a class="btn" href="/review/{anchor(ask.get("id"))}">'
                     'Open the meeting review</a></p>') + "</div>")
        return "".join(rows)
    rows += ['<form class="answer" method="post" action="/answer" enctype="multipart/form-data">', ITEM_BACK,
             f'<input type="hidden" name="token" value="{e(token)}">',
             f'<input type="hidden" name="ask" value="{e(ask.get("id"))}">',
             f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(ask))}">']
    hands = ask.get("kind") == "hands"
    if hands:
        rows.append('<p class="lbl">Tap Done when it\'s finished</p><div class="opts">'
                    '<button class="opt" type="submit" name="choice" value="Done">Done</button></div>')
    elif options:
        rows.append('<p class="lbl">Your answer</p><div class="opts">'
                    + "".join(render_option(o, ask.get("recommend"), approves_of(ask),
                                            (ask.get("option_words") or {}).get(o, "")) for o in options) + "</div>")
    has_buttons = hands or bool(options)
    note = "Add a note or reply instead" if has_buttons else "Your answer"
    area = (f'<label class="sr" for="r-{ident}">Reply</label>'
            f'<textarea id="r-{ident}" name="text" rows="3" maxlength="{MAX_TEXT}" '
            f'placeholder="{"Type a note or a reply" if has_buttons else "Type your answer"}"></textarea>'
            + file_input(ident) +
            f'<button class="send" type="submit">{"Send reply" if has_buttons else "Send answer"}</button>')
    rows.append(f'<details class="reply"><summary>{note}</summary>{area}</details>' if has_buttons
                else f'<p class="lbl">{note}</p>{area}')
    rows.append('<p class="ierr" role="alert" hidden></p></form></div>')
    return "".join(rows)


def needed_by_line(deadline, now):
    if deadline is None:
        return ""
    local = owner_now(deadline).strftime("%a %b %-d, %-I:%M %p %Z")
    if deadline <= now:
        return f'<span class="sub"><strong>Missed</strong> · needed by {e(local)}</span>'
    minutes = math.ceil((deadline - now) / 60)
    return f'<span class="sub">Needed by {e(local)} (in {minutes} min)</span>'


def render_answered_item(rec, now, undo_token, wait_token, state_text):

    left_ms = int((rec["at_ms"] / 1000 + UNDO_SECONDS - now) * 1000) if undo_token else 0
    return (f'<div class="item answered" data-item="{item_id(rec["ask_id"])}">'
            f'<p class="ireceipt">{status_mark("delivered")}You answered: <b>{e(one_line(rec.get("answer"), 200))}</b>'
            f' <span class="gsub">{e(state_text)}</span></p>'
            f'<ul class="rows">{render_strip(rec, undo_token, wait_token, left_ms, ITEM_BACK)}</ul>'
            f'<p class="lbl">The question</p><div class="prose">{render_question(rec.get("question"))}</div></div>')


def render_queue_row(ask, now):

    title, _ = split_question(flow.redact_urls(str(ask.get("question") or "")))
    asked = iso_ts(ask.get("asked_at"))
    desk = (ask.get("desk") or {}).get("label") or (ask.get("desk") or {}).get("path") or "?"
    ref = item_id(ask.get("id"))
    deadline = iso_ts(ask.get("needed_by"))
    live = live_attrs("ask", (ask.get("question"), ask.get("options"), priority_of(ask), ask.get("kind"),
                              ask.get("blocks_words"), ask.get("option_words"), approves_of(ask), ask.get("needed_by")),
                      title, deadline > now if deadline is not None else priority_of(ask) == 1)
    key = ask.get("key") or ""
    return (f'<li class="row qrow" id="{anchor(ask.get("id"))}" data-prio="{priority_of(ask)}"'
            f'{" data-fyi" if is_fyi(ask) else ""}{live}>'
            f'<a class="qlink" href="/item/{ref}" data-sheet="ask={ref}">{status_mark("open", "Open")}'
            f'<span class="sum"><span class="title">{e(title)}</span>{level_line(ask)}'
            + needed_by_line(deadline, now)
            + ('<span class="rtag">Restored: you said Wait, no</span>' if ask.get("restored") else "") +
            "".join(f'<span class="sub mac-release">{e(line)}</span>' for line in ask.get("mac_releases", ())) +
            f'<span class="sub">{e(desk)} · {e(key)} · {e(age_short(None if asked is None else now - asked))}</span>'
            '</span></a></li>')


GROUPS = {1: ("Urgent", "security, money, down or a bot acted"), 2: ("Blocking", "a desk item waits on you"),
          3: ("Can wait", "")}
FYI_GROUP = ("FYI", "no action unless you object")


def render_group(gid, name, sub, items, now, is_open, hint=None, cls=""):
    head = (f'<summary><span class="gname">{e(name)}</span>'
            f'{f"<span class=gsub>{e(sub)}</span>" if sub else ""}<span class="count">{len(items)}</span></summary>')
    body = f'<p class="hint">{e(hint)}</p>' if hint else ""
    return (f'<details class="grp{cls}" id="{gid}" data-keep{" open" if is_open else ""}>{head}{body}<ul class="rows">'
            + "".join(render_queue_row(a, now) for a in items) + "</ul></details>")


def topic_sub(asks):

    n1 = len([a for a in asks if priority_of(a) == 1])
    n2 = len([a for a in asks if priority_of(a) == 2])
    return " · ".join(x for x in (f"{n1} urgent" if n1 else "", f"{n2} blocking" if n2 else "") if x)


def render_waiting(asks, now, view=None, catalog=None):

    reviews = [a for a in asks if is_review(a)]
    asks = [a for a in asks if not is_review(a)]
    fyi = [a for a in asks if is_fyi(a)]
    real = [a for a in asks if not is_fyi(a)]
    out, first = [render_meetings(reviews, view, now)] if reviews else [], not reviews
    for g in topics.group(real, catalog or topics.DEFAULT_CATALOG):
        out.append(render_group(f"topic-{g['id']}", g["label"], topic_sub(g["asks"]), g["asks"], now, first,
                                cls=" topic"))
        first = False
    if fyi:
        out.append(render_group("fyi", FYI_GROUP[0], FYI_GROUP[1], fyi, now, False,
                                hint="Nothing to decide. Open one to tap OK, or Object if you disagree.", cls=" fyi"))
    return "".join(out)














REVIEW_KINDS = {"decision": "Decision", "action": "Action", "plan": "Plan", "idea": "Idea",
                "discussion": "Discussion", "question": "Open question", "other_desk": "For another desk",
                "publish_request": "Publish request", "contradiction": "Contradiction"}
REVIEW_BADGES = {"checked": "checked", "added": "added by check", "corrected": "corrected", "disputed": "disputed"}
REVIEW_DISMISS = "not-action-item"
REVIEW_ITEM_ID = re.compile(r"[DAPITQXRC][1-9][0-9]{0,4}")
REVIEW_DONE_ALREADY = "done-already"
REVIEW_DONE_REPLY = re.compile(
    r"(?:^|[.!]\s+)(?:(?:it|this|that) (?:is|was|has been) |(?:it|this|that)'s )?"
    r"(?:already )?(?:done|completed)(?: already)?(?=[.!]?(?:$|\s+and\s))",
    re.I,
)
REVIEW_BUTTON = {REVIEW_DONE_ALREADY: "Done already", REVIEW_DISMISS: "Not an action item", "confirm": "Confirm", "wrong": "Wrong", "do": "Do", "plan-first": "Plan first",
                 "not-now": "Not now", "someone-else": "Someone else", "send": "Send to {desk}",
                 "answer": "Answer", "first": "First", "second": "Second", "neither": "Neither", "reply": "Reply"}
REVIEW_DONE = {REVIEW_DONE_ALREADY: "Done", REVIEW_DISMISS: "Moved to meeting notes", "confirm": "Confirmed", "wrong": "Wrong", "do": "Do", "plan-first": "Plan first",
               "not-now": "Not now", "someone-else": "Someone else", "send": "Sent to {desk}",
               "answer": "Answered", "first": "First reading", "second": "Second reading", "neither": "Neither",
               "reply": "Replied"}


REVIEW_EFFECT = {REVIEW_DONE_ALREADY: "Closed as done; nothing starts.",
                 REVIEW_DISMISS: "Moves to the meeting's notes; nothing starts.",
                 "confirm": "Recorded as confirmed; the desk's lead routes it.",
                 "wrong": "Recorded as wrong; nothing starts.",
                 "do": "The desk's lead routes it as work.",
                 "plan-first": "The desk plans it first and asks you before any work.",
                 "not-now": "Nothing happens; it stays in the meeting's ledger.",
                 "someone-else": "You pick a desk or a person; nothing starts here.",
                 "send": "The desk's lead hands it to {desk}.",
                 "answer": "Your answer goes to the desk's lead.",
                 "first": "The first reading stands.", "second": "The second reading stands.",
                 "neither": "Neither reading stands; nothing starts."}

REVIEW_AGENT_FIRST = {"action": "do", "other_desk": "send"}
REVIEW_BULK_MAX = 200
REVIEW_REPLY_DECIDES = ("question", "discussion")
REVIEW_KEY_PREFIX = "review-"
REVIEW_TEXT_NEEDED = ("answer", "reply")
REVIEW_FILTERS = {"undecided": "Undecided", "all": "All", "disputed": "Disputed", "yours": "Yours"}
REVIEW_FINAL = ("decided", "parked", "routed", "dismissed")
CONTEXT_LINE = re.compile(r"\[(\d{1,2}:\d{2}:\d{2})(?:[.,]\d+)?\]\s*(?:([^:\n]{1,40}):\s*)?(.*)")
CLOCK_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})")


def is_review(ask):
    rv = ask.get("review")
    return ask.get("kind") == "review" and isinstance(rv, dict) and isinstance(rv.get("items"), list)


def review_item(ask, iid):
    return next((it for it in ask["review"]["items"] if isinstance(it, dict) and it.get("id") == iid), None)


def review_decides(item, choice):

    return choice != "reply" or (item.get("kind") in REVIEW_REPLY_DECIDES and item.get("badge") != "disputed")


def review_tap_current(ask, iid, rec):

    review = ask["review"]
    states = review.get("state")
    state = states.get(iid) if isinstance(states, dict) else None
    state = state if isinstance(state, dict) else {}
    first, last = state.get("rev", review.get("rev")), review.get("rev")
    seen = rec.get("review_rev")
    return all(type(rev) is int for rev in (first, seen, last)) and first <= seen <= last


def review_tap_decides(item, rec):

    return rec.get("decides") is not False and review_decides(item, rec.get("choice"))


def review_desk(item):

    d = item.get("desk")
    return d if isinstance(d, str) and d not in ("this", "") and not d.startswith("person:") else None


def choice_text(table, choice, item):
    return table.get(choice, choice).format(desk=review_desk(item) or "the desk")


def review_choices(item):
    choices = list(item.get("choices") or [])

    if item.get("kind") == "action" and REVIEW_DONE_ALREADY not in choices:
        choices.insert(choices.index("reply") if "reply" in choices else len(choices), REVIEW_DONE_ALREADY)
    return choices


def review_agent(item):

    first = REVIEW_AGENT_FIRST.get(item.get("kind"))
    ok = (first and item.get("agent") is True and item.get("propose") == first and item.get("badge") != "disputed"
          and item.get("owner_attention") is not True and first in review_choices(item)
          and isinstance(item.get("desk"), str) and not item["desk"].startswith("person:"))
    return first if ok else None


def review_route(ask, item):

    here = space_of(ask)
    if item.get("desk") == "this":
        return f"a ready STATUS line at {here} starts it"
    return f"a ready STATUS line at {here} hands it to {review_desk(item)} through HQ"


def review_effect(ask, item, choice, route=True):

    effects = item.get("effects") if isinstance(item.get("effects"), dict) else {}
    line = effects.get(choice) if isinstance(effects.get(choice), str) and effects[choice].strip() else None
    if choice == "reply":
        line = "Your words go to the desk; " + ("that answers it." if review_decides(item, "reply")
                                                else "it stays undecided.")
    line = " ".join((line or choice_text(REVIEW_EFFECT, choice, item)).split())
    if route and choice == review_agent(item):
        line = line.rstrip(".") + f" ({review_route(ask, item)})."
    return line


def review_label(item, choice):

    return "Confirm" if choice == review_agent(item) else choice_text(REVIEW_BUTTON, choice, item)


def compose_review_answer(ask, iid, choice, text, rev):

    item = review_item(ask, iid) if isinstance(iid, str) and REVIEW_ITEM_ID.fullmatch(iid) else None
    if item is None:
        raise Invalid("That item is not in this review any more. Reload.")
    if str(rev) != str(ask["review"].get("rev")):
        raise Invalid("This review changed since the page was loaded. Reload.")
    reply_done = choice == "reply-done"
    if reply_done:
        choice = REVIEW_DONE_ALREADY
    if choice != REVIEW_DISMISS and choice not in review_choices(item):
        raise Invalid("That choice is not offered for this item. Reload.")
    text = CONTROL_RE.sub("", (text or "").replace("\r\n", "\n").replace("\r", "\n")).strip()
    if (choice in REVIEW_TEXT_NEEDED or reply_done) and not text:
        raise Invalid("Type your answer first." if choice == "answer" else "Type your reply first.")
    if len(text) > MAX_TEXT:
        raise Invalid(f"That reply is {len(text)} characters; the limit is {MAX_TEXT}.")
    return {"item": iid, "choice": choice, "text": text, "review_rev": ask["review"]["rev"],
            "answer": f"{iid}: {choice}" + (f": {text}" if text else "")}


def review_items(ask, log, delivery, retracted, now):

    rv, out = ask["review"], []
    state = rv.get("state") if isinstance(rv.get("state"), dict) else {}
    mine = [r for r in log if r.get("ask_id") == ask.get("id") and isinstance(r.get("item"), str)]
    for it in rv["items"]:
        if not isinstance(it, dict) or not isinstance(it.get("id"), str):
            continue
        ds = state.get(it["id"]) if isinstance(state.get(it["id"]), dict) else {}
        v = {"state": "open", "choice": None, "text": None, "answer_id": None, "rec": None, "left_ms": 0,
             "routed": [r for r in ds.get("routed") or [] if isinstance(r, str)], "refused": None,
             "replies": []}
        taps = sorted((r for r in mine if r["item"] == it["id"] and review_tap_current(ask, it["id"], r)), key=lambda r: r.get("at_ms") or 0)
        live = None
        for r in taps:
            d = delivery.get(r["id"]) or {}
            if r["id"] in retracted:
                continue
            if d.get("state") == "not_applied":
                v["refused"] = d.get("detail") or "desk did not apply it"
                continue
            if review_tap_decides(it, r):
                live, v["refused"] = r, None
            else:
                v["replies"].append(dict(r, left_ms=max(0, int(((r.get("at_ms") or 0) / 1000 + UNDO_SECONDS - now) * 1000))))
        seen = {r["id"] for r in v["replies"]}
        for r in ds.get("replies") or []:
            aid = r.get("answer_id")
            if aid and aid not in seen and aid not in retracted:
                v["replies"].append(dict(r, id=aid, left_ms=0))
        if live is not None:
            v.update(state={"not-now": "parked", REVIEW_DISMISS: "dismissed"}.get(live.get("choice"), "decided"), choice=live.get("choice"),
                     text=live.get("text"), answer_id=live["id"], rec=live,
                     left_ms=max(0, int((live["at_ms"] / 1000 + UNDO_SECONDS - now) * 1000)))
            if ds.get("answer_id") == live["id"] and ds.get("state") in REVIEW_FINAL:
                v["state"] = ds["state"]
        elif ds.get("state") in REVIEW_FINAL and ds.get("answer_id") not in retracted:
            v.update(state=ds["state"], choice=ds.get("choice"), text=ds.get("text"), answer_id=ds.get("answer_id"))
        elif ds.get("state") == "superseded":
            v["state"] = "superseded"
        if v["state"] == "open":
            v["routed"] = []
        out.append((it, v))
    return out


def review_counts(rows):
    live = [(it, v) for it, v in rows if v["state"] != "superseded"]
    return len(live), sum(v["state"] == "open" for _, v in live)


def asks_needing_attention(asks, log, delivery, retracted, now):

    return [a for a in asks if not is_review(a) or
            review_counts(review_items(a, log, delivery, retracted, now))[1]]


def meeting_title(ask):

    rv = ask["review"]
    ref, date = str(rv.get("meeting") or ""), str(rv.get("date") or "")
    name = ""
    if "/" in ref:
        date, _, name = ref.partition("/")
        ref = ""
    else:
        question = str(ask.get("question") or "")
        folder = re.search(r"\n\n\d+ items from meetings/(\d{4}-\d{2}-\d{2})/"
                           r"([a-z0-9][a-z0-9-]{0,59}(?:-[0-9]{1,16})?)/"
                           r" to decide one by one: ",
                           question)
        if folder and folder[1] == date:
            slug = folder[2]
            digest = hashlib.sha256(f"{date}/{slug}".encode()).hexdigest()[:12]
            label = f"{date} {slug.replace('-', ' ')}"
            if ref == f"m-{digest}" and question.partition("\n")[0] in (f"Meeting review: {label}", label):
                name = slug
    try:
        when = dt.datetime.strptime(date, "%Y-%m-%d")
        date = f"{when:%b} {when.day}"
    except ValueError:
        pass
    if name:
        return f"Meeting {date}: {name.replace('-', ' ')}"
    return " · ".join(x for x in (f"Meeting {date}".strip(), ref) if x)


def clock_seconds(text):
    m = CLOCK_RE.fullmatch(str(text or ""))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def short_clock(text):

    s = clock_seconds(text)
    return f"{s // 3600}:{s % 3600 // 60:02d}" if s is not None else ""


def review_span(ask):

    secs = [s for s in ask["review"].get("sections") or [] if isinstance(s, dict)]
    a = clock_seconds(secs[0].get("at")) if secs else None
    b = clock_seconds(secs[-1].get("until")) if secs else None
    if a is None or b is None or b <= a:
        return None
    m = (b - a + 30) // 60
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def full_speaker(name, people):

    name = str(name or "unknown")
    hits = [p for p in people if p == name or p.split(" ")[0] == name]
    return hits[0] if len(hits) == 1 else name


def is_yours(item, names):
    who = {str(item.get(k) or "").strip().lower() for k in ("speaker", "owner")} - {""}
    first = {w.split(" ")[0] for w in who}
    return any(n in who or n.split(" ")[0] in first for n in names)


def review_anchor(ask, iid):
    return "i" + anchor(f"{ask.get('id')}/{iid}")[1:]


def review_schedule_line(item):
    date = item.get("due_date") or item.get("event_date")
    if not date:
        return ""
    label = "Due" if item.get("due_date") else "Event"
    timing = " ".join(str(x) for x in (date, item.get("time"), item.get("timezone")) if x)
    tentative = "Tentative · " if item.get("certainty") == "tentative" else ""
    return f"{tentative}{label} {timing}"


def review_commitment_deadline(item):

    date = item.get("due_date") or item.get("event_date")
    zone = item.get("timezone") or OWNER_TZ
    if not date or not isinstance(zone, str):
        return None
    try:
        day = dt.date.fromisoformat(date)
        clock = item.get("time")
        if zone.startswith(("+", "-")):
            tz = dt.time.fromisoformat(f"00:00{zone}").tzinfo
        else:
            tz = ZoneInfo(zone)
        if clock:
            return dt.datetime.combine(day, dt.time.fromisoformat(clock), tz).timestamp()
        return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), tz).timestamp()
    except (TypeError, ValueError, OverflowError, ZoneInfoNotFoundError):
        return None


def render_review_commitment(ask, item):
    title = flow.redact_urls(str(review_headline(item)[0]))
    schedule = review_schedule_line(item)
    iid = review_anchor(ask, item["id"])
    live = live_attrs("ask", (title, schedule), title)
    tentative = ' tentative' if item.get("certainty") == "tentative" else ''
    return (f'<li class="row commitment{tentative}" id="commitment-{iid}"{live}>'
            f'<a class="qlink" href="/review/{anchor(ask.get("id"))}#{iid}">'
            f'{status_mark("open", "Open")}<span class="sum">'
            f'<strong class="commitment-time">{e(schedule)}</strong>'
            f'<span class="title">{e(title)}</span>'
            f'<span class="sub">Meeting commitment · {e(meeting_title(ask))} · {e(item["id"])}</span></span></a></li>')


def review_commitments(waiting, view, now):
    for ask in waiting:
        if not is_review(ask):
            continue
        for item, state in review_items(ask, view.get("answer_log") or [], view["delivery"],
                                        view.get("retracted") or {}, now):
            if (item.get("owner_attention") is not True or state["state"] != "open"
                    or item.get("badge") == "disputed"):
                continue
            deadline = review_commitment_deadline(item)
            if deadline is not None and now < deadline <= now + 7 * 86400:
                yield deadline, render_review_commitment(ask, item)


def render_meeting_row(ask, rows, now):

    total, left = review_counts(rows)
    disputed = sum(it.get("badge") == "disputed" and v["state"] == "open" for it, v in rows)
    asked = iso_ts(ask.get("asked_at"))
    done = 0 if not total else round(100 * (total - left) / total, 1)
    title = meeting_title(ask)
    sub = [f"{left} of {total} undecided"] + ([f"{disputed} disputed"] if disputed else []) + \
          [space_of(ask), age_short(None if asked is None else now - asked) + " ago"]
    details = (ask.get("review") or {}).get("speaker_details") or []
    sub.extend(details)
    live = live_attrs("ask", (left, total, disputed, details), title)
    return (f'<li class="row mrow" id="{anchor(ask.get("id"))}" data-space="{e(space_of(ask))}" '
            f'data-prio="{priority_of(ask)}"{live}><a class="mlink" href="/review/{anchor(ask.get("id"))}">'
            '<svg class="ring" viewBox="0 0 36 36" width="34" height="34" aria-hidden="true">'
            '<circle class="rt" cx="18" cy="18" r="15.9155"/>'
            f'<circle class="rf" cx="18" cy="18" r="15.9155" stroke-dasharray="{done} 100" '
            'transform="rotate(-90 18 18)"/></svg>'
            f'<span class="sum"><span class="title">{e(title)}</span>'
            f'<span class="sub">{e(" · ".join(sub))}</span></span></a>'
            + (f'<a class="mnext" href="/item/{item_id(ask.get("id"))}" '
               f'data-sheet="ask={item_id(ask.get("id"))}">Next unanswered item</a>' if left else "")
            + '</li>')


def render_meetings(reviews, view, now):

    rows = [(a, review_items(a, view.get("answer_log") or [], view["delivery"], view.get("retracted") or {}, now))
            for a in reviews]
    left = sum(review_counts(r)[1] for _, r in rows)
    head = (f'<summary><span class="gname">Meetings</span><span class="count">{len(rows)}</span>'
            f'<span class="gsub">{left} item{"" if left == 1 else "s"} undecided</span></summary>')
    return (f'<details class="grp meetings" id="gm" data-keep open>{head}<ul class="rows">'
            + "".join(render_meeting_row(a, r, now) for a, r in rows) + "</ul></details>")


def render_context(item, people):

    lo, hi = clock_seconds(item.get("at")), clock_seconds(item.get("until"))
    out = []
    for line in item.get("context") or []:
        m = CONTEXT_LINE.fullmatch(str(line).strip())
        if not m:
            out.append(f'<span class="cl"><span class="ct">{e(line)}</span></span>')
            continue
        t, who, words = m.groups()
        s = clock_seconds(t)
        own = lo is not None and s is not None and lo <= s <= (hi if hi is not None else lo)
        out.append(f'<span class="cl{" own" if own else ""}"><span class="cw">{e(t)}</span> '
                   + (f'<span class="cw">{e(str(who).split(" ")[0])}</span> ' if who else "")
                   + f'<span class="ct">{e(words)}</span></span>')
    return "".join(out)


def review_readings(item):

    chk = item.get("check") if isinstance(item.get("check"), dict) else {}
    was = chk.get("was") if isinstance(chk.get("was"), dict) else {}
    res = chk.get("result")
    if res == "wrong-due":
        return f"Due: {was.get('due') or 'not said'}.", f"Due: {item.get('due') or 'not said'}."
    if res == "wrong-why":
        return (f"Recommended: {choice_text(REVIEW_BUTTON, was.get('propose'), item)}. {was.get('why') or ''}",
                f"Recommended: {choice_text(REVIEW_BUTTON, item.get('propose'), item)}. {item.get('why') or ''}")
    second = {"restated": chk.get("text"),
              "not-said": "The check found no support for this in the transcript.",
              "wrong-time": "The words are said, but not where these lines put them."}.get(res) or chk.get("text")
    return was.get("text") or item.get("text"), second or "The check read it differently."


def review_headline(item):

    chk = item.get("check") if isinstance(item.get("check"), dict) else {}
    rec = item.get("reconcile") if isinstance(item.get("reconcile"), dict) else {}
    text = item.get("text") or ""
    if item.get("badge") != "corrected":
        return text, None
    if rec.get("result") == "merged" and chk.get("result") == "restated" and rec.get("text"):
        return rec["text"], text
    if rec.get("result") == "second" and chk.get("result") == "restated" and chk.get("text"):
        return chk["text"], text
    return text, None


def review_kind_notes(item):

    kind = item.get("kind")
    kept = REVIEW_KINDS.get(kind, kind)
    notes = []
    for stage in ("check", "reconcile"):
        result = item.get(stage)
        readings = result.get("kind_disputes") if isinstance(result, dict) else None
        if not isinstance(readings, list):
            continue
        for reading in readings:
            if not isinstance(reading, dict) or not isinstance(other := reading.get("kind"), str):
                continue
            label = REVIEW_KINDS.get(other, other)
            note = f"Kind disagreement ({kept} / {label}). {reading.get('text') or ''}".strip()
            if note not in notes:
                notes.append(note)
    rec = item.get("reconcile")
    for reading in (rec.get("folded") if isinstance(rec, dict) else None) or []:
        if isinstance(reading, dict):
            notes.append(f"Folded in {reading.get('id')} (same work: {reading.get('why') or ''}). "
                         f"{reading.get('text') or ''}".strip())
    return notes


def review_copy_text(item, people):

    text, was = review_headline(item)
    head = f'{item.get("id")} {REVIEW_KINDS.get(item.get("kind"), item.get("kind"))}' + \
        (f" · {item_where(item)}" if item_where(item) else "")
    parts = [head, text] + ([f"Was: {was}"] if was else [])
    if item.get("badge") == "disputed":
        one, two = review_readings(item)
        parts += [f"First reading: {one}", f"Second reading: {two}"]
    parts += review_kind_notes(item)
    if item.get("quote"):
        parts.append(f'{full_speaker(item.get("speaker"), people)}, {item.get("at")}: “{item["quote"]}”')
    if item.get("propose") and item.get("badge") != "disputed":
        parts.append(f"Recommended: {choice_text(REVIEW_BUTTON, item['propose'], item)}"
                     + (f" ({item['why']})" if item.get("why") else ""))
    return "\n\n".join(parts)


def item_copy_button(item, people):
    return (f'<button type="button" class="copy" data-copy="{e(review_copy_text(item, people))}" '
            f'aria-label="Copy item {e(item.get("id"))}" title="Copy item">{COPY_ICON}'
            '<span class="ctxt" aria-live="polite"></span></button>')


def item_where(item):
    d = item.get("desk")
    if d == "this":
        return "This desk"
    if isinstance(d, str) and d.startswith("person:"):
        return d[len("person:"):]
    return d if isinstance(d, str) and d else None


ITEM_BACK = '<input type="hidden" name="back" value="item">'















DIALOG_ACTIONS = (
    {"name": "answer", "post": "/answer", "form": "answer", "ask": "plain", "after": None, "undo": "receipt", "stale": "asked_at"},
    {"name": "receipt undo", "post": "/undo", "form": "sundo", "ask": "plain", "after": "answer", "undo": None, "stale": "used"},
    {"name": "receipt wait-no", "post": "/retract", "form": "swait", "ask": "plain", "after": "answer", "undo": None, "stale": "used"},
    {"name": "review tap", "post": "/answer", "form": "ranswer", "ask": "review", "after": None, "undo": "strip", "stale": "rev"},
    {"name": "review undo", "post": "/undo", "form": "sundo", "ask": "review", "after": "review tap", "undo": None, "stale": "used"},
    {"name": "review wait-no", "post": "/retract", "form": "swait", "ask": "review", "after": "review tap", "undo": None, "stale": "used"},
    {"name": "review reply", "post": "/answer", "form": "ranswer", "choice": "reply", "ask": "review", "after": "review tap", "undo": "reply", "stale": "rev"},
    {"name": "reply undo", "post": "/undo", "form": "undo", "ask": "review", "after": "review reply", "undo": None, "stale": "used"},
    {"name": "acknowledge", "post": "/ack", "form": "umark", "ask": "urgent", "after": None, "undo": "mark", "stale": "asked_at"},
    {"name": "not urgent", "post": "/lower", "form": "umark", "ask": "urgent", "after": None, "undo": "mark", "stale": "asked_at"},
    {"name": "mark undo", "post": "/undo", "form": "undo", "ask": "urgent", "after": "acknowledge", "undo": None, "stale": "used"},
    {"name": "lower undo", "post": "/undo", "form": "undo", "ask": "urgent", "after": "not urgent", "undo": None, "stale": "used"},
)
DIALOG_POSTS = sorted({a["post"] for a in DIALOG_ACTIONS})


def render_review_item(ask, item, v, token, people, desks, first, hidden=False, via="", reply_undo=None):

    iid, ident = item["id"], review_anchor(ask, item["id"])
    badge = item.get("badge") if item.get("badge") in REVIEW_BADGES else "checked"
    text, was = review_headline(item)
    where = item_where(item)
    choices = [c for c in review_choices(item) if isinstance(c, str)] + [REVIEW_DISMISS]
    done_reply = REVIEW_DONE_ALREADY in choices and any(
        r.get("choice") == "reply" and REVIEW_DONE_REPLY.search((r.get("text") or "").strip())
        for r in v["replies"])
    rec = item.get("propose") if item.get("propose") in choices and badge != "disputed" and not done_reply else None
    head = (f'<p class="rhead"><span class="rkind">{e(iid)} {e(REVIEW_KINDS.get(item.get("kind"), item.get("kind")))}'
            + (f" · {e(where)}" if where else "") + f'</span><span class="rb b-{badge}">{REVIEW_BADGES[badge]}</span>'
            + item_copy_button(item, people) + "</p>")
    rows = [f'<li class="ritem" id="{ident}" data-item="{e(iid)}" data-state="open" data-badge="{badge}"'
            f'{" data-yours" if v.get("yours") else ""}{" hidden" if hidden else ""}>', head]
    if badge != "disputed":
        rows.append(f'<p class="rtext">{e(text)}</p>')
    if isinstance(item.get("acts"), str) and item["acts"].strip():
        rows.append(f'<p class="racts"><span class="lbl">Who acts</span> {e(item["acts"].strip())}</p>')
    if schedule := review_schedule_line(item):
        rows.append(f'<p class="rnote">{e(schedule)}</p>')
    if item.get("quote"):
        rows.append(f'<blockquote class="rquote"><b>{e(full_speaker(item.get("speaker"), people))}, '
                    f'{e(item.get("at"))}</b> “{e(item["quote"])}”</blockquote>')
    if was:
        rows.append(f'<p class="rwas"><s>Was: {e(was)}</s></p>')
    if (item.get("check") or {}).get("result") == "not-said" and badge == "corrected":
        rows.append('<p class="rnote">The check found no support for this; confirm Wrong or keep it.</p>')
    if badge == "disputed":
        one, two = review_readings(item)
        rows.append(f'<div class="rread"><p class="lbl">First reading</p><p>{e(one)}</p></div>'
                    f'<div class="rread"><p class="lbl">Second reading</p><p>{e(two)}</p></div>')
    rows += [f'<p class="rnote">{e(note)}</p>' for note in review_kind_notes(item)]
    if item.get("context"):
        span = item.get("at") if item.get("at") == item.get("until") else f'{item.get("at")} to {item.get("until")}'
        rows.append(f'<details class="rctx" id="c{ident}" data-keep{" open" if first or badge == "disputed" else ""}>'
                    f'<summary>Transcript around {e(span)}</summary>'
                    f'<pre class="ctx">{render_context(item, people)}</pre></details>')
    agent = review_agent(item)
    if rec and rec != agent:
        rows.append(f'<p class="rrec">Recommended: <b>{e(choice_text(REVIEW_BUTTON, rec, item))}</b>'
                    + (f" ({e(item['why'])})" if item.get("why") else "") + "</p>")
    if v.get("refused"):
        rows.append(f'<p class="rnote err">Your last answer was not applied: {e(v["refused"])}</p>')
    for r in v.get("replies") or []:
        rows.append(f'<p class="rnote">Your reply: {e(one_line(r.get("text"), 200))}</p>')
    rows += ['<form class="ranswer" method="post" action="/answer">',
             f'<input type="hidden" name="token" value="{e(token)}">',
             f'<input type="hidden" name="ask" value="{e(ask.get("id"))}">',
             f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(ask))}">',
             f'<input type="hidden" name="item" value="{e(iid)}">',
             f'<input type="hidden" name="review_rev" value="{e(ask["review"].get("rev"))}">', via]
    buttons = [c for c in choices if c not in ("reply", "answer")]
    if done_reply:
        buttons.remove(REVIEW_DONE_ALREADY)
        buttons.insert(0, REVIEW_DONE_ALREADY)
    if agent in buttons and not done_reply:
        buttons.remove(agent)
        rows.append(f'<div class="rbtns n1"><button type="submit" name="choice" value="{e(agent)}" '
                    f'class="ropt rec ragent" data-decides>{e(review_effect(ask, item, agent, route=False))}'
                    ' <span aria-hidden="true">★</span><span class="sr"> (recommended)</span></button></div>')
    if buttons:
        rows.append(f'<div class="rbtns n{min(len(buttons), 3)}">' + "".join(
            f'<button type="submit" name="choice" value="{e(c)}" class="ropt{" rec" if c == rec or (done_reply and c == REVIEW_DONE_ALREADY) else ""}"'
            + (' data-pick' if c == "someone-else" else "") + f' data-decides>{e("Mark done" if c == REVIEW_DONE_ALREADY and done_reply else choice_text(REVIEW_BUTTON, c, item))}'
            + (' <span aria-hidden="true">★</span><span class="sr"> (recommended)</span>' if c == rec else "")
            + "</button>" for c in buttons) + "</div>")
    rows.append('<div class="reffects" role="group" aria-label="What each answer does">' + "".join(
        f'<p><b>{e(review_label(item, c))}</b>: {e(review_effect(ask, item, c))}</p>'
        for c in [*([agent] if agent else []), *[c for c in choices if c not in ("reply", agent)], "reply"]
        if c in choices) + "</div>")
    if "someone-else" in choices:
        opts = "".join(f'<option value="desk: {e(d["label"])}">{e(d["label"])}</option>' for d in desks)
        rows.append(f'<div class="rpick" hidden><label class="lbl" for="w{ident}">Who takes it</label>'
                    f'<select id="w{ident}" data-ui><option value="">A desk, or a person…</option>{opts}'
                    '<option value="person">A person (type the name)</option></select>'
                    f'<input type="text" class="rperson" data-ui placeholder="Their name" aria-label="Their name" hidden>'
                    '<button type="button" class="rpicked">Send to them</button></div>')
    asks_answer = "answer" in choices
    summary = ("Answer the question…" if badge == "disputed" and item.get("kind") == "question" else
               "Answer…" if asks_answer else
               "Reply or correct…" if item.get("kind") in ("decision", "plan", "contradiction") else "Reply…")
    rows.append(f'<details class="rreply"{" open" if asks_answer and not buttons else ""}><summary>{e(summary)}</summary>'
                f'<label class="sr" for="r-{ident}">Your reply</label>'
                f'<textarea id="r-{ident}" name="text" rows="3" maxlength="{MAX_TEXT}" '
                f'placeholder="{"Your answer" if asks_answer else "Your reply or correction"}"></textarea>'
                '<div class="rbtns n2">')
    if asks_answer:
        rows.append('<button type="submit" name="choice" value="answer" class="rsend" data-decides>Send answer</button>')
    elif rec and rec != "someone-else":
        rows.append(f'<button type="submit" name="choice" value="{e(rec)}" class="rsend" data-decides>'
                    f'{e(choice_text(REVIEW_BUTTON, rec, item))}, with this note</button>')
    if REVIEW_DONE_ALREADY in choices:
        rows.append('<button type="submit" name="choice" value="reply-done" '
                    'class="rsend" data-decides>Send reply and mark done</button>')
    if "reply" in choices and not asks_answer:
        rows.append(f'<button type="submit" name="choice" value="reply" class="rsend alt"'
                    f'{" data-decides" if review_decides(item, "reply") else ""}>Send reply only</button>')
    rows.append("</div>")
    if badge == "disputed":
        rows.append('<p class="hint">Or tap First, Second or Neither above: your words go with it.</p>')
    rows.append("</details></form>")
    if reply_undo:
        rows.extend(undo_form(reply_undo(), r["id"], -(-r["left_ms"] // 1000), via)
                    for r in v["replies"] if r["left_ms"])
    rows.append("</li>")
    return "".join(rows)


def render_review_strip(ask, item, v, undo_token, wait_token, reply_token, hidden=False, via="", token=None):

    iid, ident = item["id"], review_anchor(ask, item["id"])
    text, _ = review_headline(item)
    done = choice_text(REVIEW_DONE, v.get("choice"), item)
    if v.get("choice") == "someone-else" and v.get("text"):
        done = f"Someone else: {one_line(re.sub(r'^(desk|person):\s*', '', v['text']), 40)}"
    if v.get("routed"):
        done += " → " + ", ".join(v["routed"])
    rec = v.get("rec")
    left = v["left_ms"] if rec is not None and undo_token else 0

    def form(cls, action, token, label, hidden=False):
        return (f'<form class="{cls}" method="post" action="{action}"{" hidden" if hidden else ""}>'
                f'<input type="hidden" name="token" value="{e(token)}">'
                f'<input type="hidden" name="answer" value="{e(v["answer_id"])}">{via}'
                f'<button type="submit" class="secondary">{label}</button></form>')
    undo = form("sundo", "/undo", undo_token, '<span class="sfill"></span><span class="slabel">Undo</span>') \
        if left else ""
    wait = form("swait", "/retract", wait_token, "Wait, no", hidden=bool(undo)) if rec is not None else ""
    for r in v.get("replies") or []:
        if r.get("left_ms") and token:
            wait += undo_form(token(), r["id"], -(-r["left_ms"] // 1000), via).replace(">Undo<", ">Undo reply<")
    more = [f'<p class="prose">{e(text)}</p>']
    if v.get("text"):
        more.append(f'<p class="lbl">Your words</p><p class="prose">{e(v["text"])}</p>')
    for r in v.get("replies") or []:
        more.append(f'<p class="rnote">Your reply: {e(one_line(r.get("text"), 200))}</p>')
    if v.get("state") == "parked":
        more.append('<p class="from">Parked: kept in the meeting\'s ledger.</p>')
    if "reply" in (item.get("choices") or []):
        more.append('<form class="ranswer" method="post" action="/answer">'
                    f'<input type="hidden" name="token" value="{e(reply_token)}">'
                    f'<input type="hidden" name="ask" value="{e(ask.get("id"))}">'
                    f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(ask))}">'
                    f'<input type="hidden" name="item" value="{e(iid)}">'
                    f'<input type="hidden" name="review_rev" value="{e(ask["review"].get("rev"))}">{via}'
                    '<details class="rreply"><summary>Reply…</summary>'
                    f'<label class="sr" for="r-{ident}">Your reply</label>'
                    f'<textarea id="r-{ident}" name="text" rows="3" maxlength="{MAX_TEXT}" '
                    'placeholder="Your reply (it decides nothing)"></textarea><div class="rbtns n2">'
                    '<button type="submit" name="choice" value="reply" class="rsend alt">Send reply</button>'
                    '</div></details></form>')
    return (f'<li class="strip rstrip{" just" if left else ""}" id="{ident}" data-item="{e(iid)}" '
            f'data-state="{e(v["state"])}" data-badge="{e(item.get("badge"))}"{" data-yours" if v.get("yours") else ""} '
            f'data-left-ms="{left}" data-undo-ms="{UNDO_SECONDS * 1000}"{" hidden" if hidden else ""}>'
            '<div class="sbar"><span class="scheck" aria-hidden="true"></span>'
            '<button type="button" class="stoggle" aria-expanded="false">'
            f'<span class="stitle"><b>{e(iid)}</b> {e(text)}</span><span class="sstate">{e(done)}</span></button>'
            + undo + wait + '</div><div class="smore" hidden>' + "".join(more) + "</div></li>")


def review_filter_of(value, yours_ok):
    return value if value in REVIEW_FILTERS and (value != "yours" or yours_ok) else "undecided"


def review_shown(f, item, v):
    return (f == "all" or f == "undecided" and v["state"] == "open"
            or f == "disputed" and item.get("badge") == "disputed" or f == "yours" and v.get("yours"))


def review_sections(rv, rows):

    have = {it["id"] for it, _ in rows}
    sections, placed = [], set()
    for s in rv.get("sections") or []:
        if not isinstance(s, dict):
            continue
        ids = [i for i in s.get("items") or [] if i in have and i not in placed]
        placed.update(ids)
        if ids:
            sections.append((s, ids))
    rest = [it["id"] for it, _ in rows if it["id"] not in placed]
    if rest:
        sections.append(({"topic": "Other items" if sections else "Items"}, rest))
    return sections


def render_agents_bulk(ask, rows, log, now, tokens):

    open_ids = [it["id"] for it, v in rows if v["state"] == "open" and review_agent(it)]
    batches = {}
    for r in log:
        if r.get("ask_id") == ask.get("id") and isinstance(r.get("bulk"), str) and isinstance(r.get("item"), str):
            batches.setdefault(r["bulk"], []).append(r)
    left, last = 0, None
    for bulk, recs in batches.items():
        ms = int((min(r.get("at_ms") or 0 for r in recs) / 1000 + UNDO_SECONDS - now) * 1000)
        if ms > left:
            left, last = ms, (bulk, recs)
    if not open_ids and not last:
        return ""
    hidden = (f'<input type="hidden" name="ask" value="{e(ask.get("id"))}">'
              f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(ask))}">'
              f'<input type="hidden" name="review_rev" value="{e(ask["review"].get("rev"))}">')
    out = ['<section class="card ragents" aria-label="Agent items">']
    if last:
        n = len(last[1])
        out.append(f'<form class="rundo-all" method="post" action="/undo-agents">'
                   f'<input type="hidden" name="token" value="{e(next(tokens))}">{hidden}'
                   f'<input type="hidden" name="bulk" value="{e(last[0])}">'
                   f'<p>Confirmed {n} agent item{"" if n == 1 else "s"}: each starts as its line says.</p>'
                   f'<button type="submit" class="secondary" data-left-ms="{left}">Undo all '
                   f'({-(-left // 1000)} s)</button></form>')
    if open_ids:
        n = len(open_ids)
        out.append(f'<form class="rconfirm-all" method="post" action="/confirm-agents">'
                   f'<input type="hidden" name="token" value="{e(next(tokens))}">{hidden}'
                   f'<input type="hidden" name="items" value="{e(",".join(open_ids))}">'
                   + (f'<input type="hidden" name="bulk" value="{e(last[0])}">' if last else "") +
                   f'<p class="meta">{n} item{"" if n == 1 else "s"} {"is" if n == 1 else "are"} a desk\'s own work '
                   f'({e(", ".join(open_ids))}). Confirming starts each as its line says; items that need your '
                   f'own decision are left out. '
                   + ("Undo all then takes these back with the ones above." if last else
                      f"Undo all for {UNDO_SECONDS} s.") + '</p>'
                   f'<button type="submit">Confirm all agent items ({n})</button></form>')
    out.append("</section>")
    return "".join(out)


def render_review_next(ask, view, now, tokens, owner_names=()):

    rv = ask["review"]
    people = [p for p in rv.get("participants") or [] if isinstance(p, str)]
    rows = [(it, v) for it, v in review_items(ask, view.get("answer_log") or [], view["delivery"],
                                              view.get("retracted") or {}, now) if v["state"] != "superseded"]
    total, left = review_counts(rows)
    by_id = {it["id"]: (it, v) for it, v in rows}
    order = [by_id[i] for _, ids in review_sections(rv, rows) for i in ids]
    card = f"/review/{anchor(ask.get('id'))}"
    out = [f'<p class="rcount"><b>{total - left} of {total} decided</b><span>{left} left</span></p>',
           '<ul class="rows ritems">']
    nxt = next(((it, v) for it, v in order if v["state"] == "open"), None)
    if nxt:
        out.append(render_review_item(ask, nxt[0], nxt[1], next(tokens), people, view.get("desks") or [], True,
                                      via=ITEM_BACK, reply_undo=lambda: next(tokens)))
    for it, v in order:
        if v["state"] != "open" and v["rec"] is not None and v["left_ms"]:
            out.append(render_review_strip(ask, it, v, next(tokens), next(tokens), next(tokens), via=ITEM_BACK,
                                           token=lambda: next(tokens)))
    out.append("</ul>")
    earlier = [(it, v) for it, v in order if v["state"] != "open" and v["rec"] is not None and not v["left_ms"]]
    if earlier:
        out.append('<p class="lbl">Decided here</p><ul class="rows ritems">' + "".join(
            render_review_strip(ask, it, v, None, next(tokens), next(tokens), via=ITEM_BACK, token=lambda: next(tokens))
            for it, v in earlier)
            + "</ul>")
    if not nxt:
        out.append(f'<p class="snote">All {total} items are decided.</p>')
    out.append(f'<p class="sact"><a href="{card}">Review all items</a> · '
               f'<a href="{card}/doc">The whole document</a></p>')
    return "".join(out)


def render_review(ask, view, now, tokens, owner_names=(), f="undecided"):

    rv = ask["review"]
    people = [p for p in rv.get("participants") or [] if isinstance(p, str)]
    rows = review_items(ask, view.get("answer_log") or [], view["delivery"], view.get("retracted") or {}, now)
    names = [n.strip().lower() for n in owner_names if n.strip()]
    for it, v in rows:
        v["yours"] = bool(names) and is_yours(it, names)
    rows = [(it, v) for it, v in rows if v["state"] != "superseded"]
    total, left = review_counts(rows)
    f = review_filter_of(f, bool(names))
    badges = {b: sum(it.get("badge") == b for it, _ in rows) for b in REVIEW_BADGES}
    counts = rv.get("counts") if isinstance(rv.get("counts"), dict) else {}
    asked = iso_ts(ask.get("asked_at"))
    sub = [f"{space_of(ask)} desk"] + ([review_span(ask)] if review_span(ask) else []) + \
          ([", ".join(people)] if people else []) + [f"filed {age_short(None if asked is None else now - asked)} ago"]
    out = ['<p class="back"><a href="/#waiting">‹ Waiting on you</a></p>',
           f'<header class="rhd"><h1>{e(meeting_title(ask))}</h1></header>',
           f'<div class="fromrow"><p class="meta">{e(" · ".join(sub))}</p>{copy_button(ask)}</div>',
           render_thumbs(ask.get("images")), render_docs(ask),
           '<section class="card rprogress">',
           f'<p class="rcount"><b>{total - left} of {total} decided</b><span>{left} left</span></p>',
           f'<progress class="rprog" value="{total - left}" max="{max(total, 1)}">{total - left} of {total}</progress>',
           '<p class="rbadges">' + "".join(f'<span class="rb b-{b}">{n} {REVIEW_BADGES[b]}</span>'
                                            for b, n in badges.items() if n) + "</p>"]
    if counts.get("quotes") is not None:
        out.append(f'<p class="meta">Quotes found in the transcript: {e(counts.get("quotes_found"))} of '
                   f'{e(counts.get("quotes"))}. Checked by a second session that did not see the first one\'s notes. '
                   f'<a href="/review/{anchor(ask.get("id"))}/doc">Whole document</a></p>')
    out.append("</section>")
    out.append(render_agents_bulk(ask, rows, view.get("answer_log") or [], now, tokens))
    nums = {"undecided": left, "all": total, "disputed": badges["disputed"],
            "yours": sum(bool(v.get("yours")) for _, v in rows)}
    out.append('<nav class="rfilters" aria-label="Show">' + "".join(
        f'<a href="?f={k}" data-f="{k}" class="chip{" on" if k == f else ""}"'
        f'{" aria-current=true" if k == f else ""}>{name} {nums[k]}</a>'
        for k, name in REVIEW_FILTERS.items() if k != "yours" or names) + "</nav>")
    by_id = {it["id"]: (it, v) for it, v in rows}
    sections = review_sections(rv, rows)
    first_open = next((i for _, ids in sections for i in ids if by_id[i][1]["state"] == "open"), None)
    opened = False
    desks = view.get("desks") or []
    for n, (s, ids) in enumerate(sections):
        here = [by_id[i] for i in ids]
        sl = sum(v["state"] == "open" for _, v in here)
        is_open = bool(sl) and not opened
        opened = opened or is_open
        shown = any(review_shown(f, it, v) for it, v in here)
        sid = "s" + anchor(f"{ask.get('id')}/{n}/{s.get('topic')}")[1:]
        out.append(f'<details class="sec rsec" id="{sid}" data-keep{" open" if is_open else ""}'
                   f'{"" if shown else " hidden"}><summary><span class="gname">'
                   f'{e(" ".join(x for x in (short_clock(s.get("at")), str(s.get("topic") or "")) if x))}</span>'
                   f'<span class="count" data-left="{sl}">{f"{sl} left" if sl else "done"}</span></summary><ul class="rows">')
        for it, v in here:
            hide = not review_shown(f, it, v) and not (v["rec"] is not None and v["left_ms"])
            if v["state"] == "open":
                out.append(render_review_item(ask, it, v, next(tokens), people, desks, it["id"] == first_open, hide,
                                              reply_undo=lambda: next(tokens)))
            else:
                out.append(render_review_strip(ask, it, v, next(tokens) if v["left_ms"] else None, next(tokens),
                                               next(tokens), hide, token=lambda: next(tokens)))
        out.append("</ul></details>")
    none = rv.get("checked_none") if isinstance(rv.get("checked_none"), dict) else {}
    if none:
        out.append('<details class="sec rsec rnone" id="s-none" data-keep><summary><span class="gname">Nothing found'
                   f'</span><span class="count">{len(none)} kind{"" if len(none) == 1 else "s"}</span></summary><ul class="rows">')
        for kind, span in none.items():
            span = span if isinstance(span, dict) else {}
            out.append(f'<li class="rnone-row"><b>{e(REVIEW_KINDS.get(kind, kind))}</b>: none. Checked '
                       f'{e(span.get("at"))} to {e(span.get("until"))} by both passes.</li>')
        out.append("</ul></details>")
    first = f"#{review_anchor(ask, first_open)}" if first_open else "#"
    out.append(f'<div class="rdock"><span class="rleft">{left} left</span>'
               f'<a class="rnext" href="{first}" data-next{"" if left else " hidden"}>'
               'Next undecided <span aria-hidden="true">↓</span></a>'
               f'<span class="rnext done"{" hidden" if left else ""}>All decided</span></div>')
    return "\n".join(out)


def render_review_doc(ask, view, now):

    rv = ask["review"]
    people = [p for p in rv.get("participants") or [] if isinstance(p, str)]
    items = {it["id"]: it for it in rv["items"] if isinstance(it, dict) and isinstance(it.get("id"), str)}
    out = [f'<p class="back"><a href="/review/{anchor(ask.get("id"))}">‹ {e(meeting_title(ask))}</a></p>',
           f'<header class="rhd"><h1>{e(meeting_title(ask))}: the whole review</h1></header>']
    rows = review_items(ask, view.get("answer_log") or [], view["delivery"], view.get("retracted") or {}, now)
    dismissed = [it["id"] for it, state in rows if state["state"] == "dismissed"]
    notes = [*(rv.get("notes") or []), *(review_headline(items.pop(i))[0] for i in dismissed)]
    placed = set()
    for s in list(rv.get("sections") or []) + [{"topic": "Other items", "items": list(items)}]:
        if not isinstance(s, dict):
            continue
        ids = [i for i in s.get("items") or [] if i in items and i not in placed]
        placed.update(ids)
        if not ids and not (s.get("none") or s.get("notes")):
            continue
        span = " to ".join(x for x in (s.get("at"), s.get("until")) if x)
        out.append(f'<h2>{e(s.get("topic"))}' + (f' <span class="count">{e(span)}</span>' if span else "") + "</h2>")
        if s.get("notes"):
            out.append(f'<p class="rnote">{e(s["notes"])}</p>')
        if not ids and s.get("none"):
            out.append(f'<p class="meta">No items: {e(s.get("none"))}</p>')
        for i in ids:
            it = items[i]
            text, was = review_headline(it)
            out.append(f'<div class="card rdoc"><p class="rhead"><span class="rkind">{e(i)} '
                       f'{e(REVIEW_KINDS.get(it.get("kind"), it.get("kind")))}</span>'
                       f'<span class="rb b-{e(it.get("badge"))}">{e(REVIEW_BADGES.get(it.get("badge"), ""))}</span></p>'
                       f'<p class="rtext">{e(text)}</p>'
                       + (f'<p class="rwas"><s>Was: {e(was)}</s></p>' if was else "")
                       + "".join(f'<p class="rnote">{e(note)}</p>' for note in review_kind_notes(it))
                       + (f'<blockquote class="rquote"><b>{e(full_speaker(it.get("speaker"), people))}, {e(it.get("at"))}'
                          f'</b> “{e(it.get("quote"))}”</blockquote>' if it.get("quote") else "")
                       + (f'<p class="meta">Proposed: {e(choice_text(REVIEW_BUTTON, it.get("propose"), it))}'
                          + (f' ({e(it["why"])})' if it.get("why") else "") + "</p>" if it.get("propose") else "")
                       + "</div>")
    if notes:
        out.append("<h2>Meeting notes</h2>")
        out.extend(f'<p class="rnote">{e(note)}</p>' for note in notes)
    none = rv.get("checked_none") if isinstance(rv.get("checked_none"), dict) else {}
    if none:
        out.append("<h2>Nothing found</h2>")
        out += [f'<p class="meta"><b>{e(REVIEW_KINDS.get(k, k))}</b>: none. Checked {e((v or {}).get("at"))} to '
                f'{e((v or {}).get("until"))} by both passes.</p>' for k, v in none.items()]
    return "\n".join(out)


def mark_form(action, token, ask, label, cls):
    return (f'<form class="umark" method="post" action="{action}">{ITEM_BACK}'
            f'<input type="hidden" name="token" value="{e(token)}">'
            f'<input type="hidden" name="ask" value="{e(ask.get("id"))}">'
            f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(ask))}">'
            f'<button type="submit" class="{cls}">{label}</button></form>')


def render_urgent(asks, now):

    if not asks:
        return ""
    out = ['<section id="urgent" class="urgent" aria-labelledby="urgent-h">',
           f'<h2 id="urgent-h">Urgent <span class="count">{len(asks)}</span></h2><ul class="ustrip">']
    for a in asks:
        title, _ = split_question(a.get("question"))
        reason, _ = urgent_of(a)
        asked = iso_ts(a.get("asked_at"))
        desk = (a.get("desk") or {}).get("label") or (a.get("desk") or {}).get("path") or "?"
        ref = item_id(a["id"])
        out.append(f'<li id="u-{anchor(a["id"])}" data-ask="{e(a["id"])}"><a class="ulink" href="/item/{ref}" '
                   f'data-sheet="ask={ref}"><span class="ureason">{e(urgent_label(reason))}</span>'
                   f'<span class="utitle">{e(title)}</span><span class="usub">{e(desk)} · '
                   f'{e(age_short(None if asked is None else now - asked))} ago</span></a></li>')
    out.append("</ul></section>")
    return "".join(out)


def urgent_marks(a, tokens):

    _, why = urgent_of(a)
    to = 2 if blocks_of(a) and a.get("blocking") is not False else 3
    return (f'<div class="umarks">' + (f'<p class="uwhy">{e(why)}</p>' if why else "")
            + '<div class="uacts">'
            + mark_form("/ack", next(tokens), a, "Acknowledge", "uack")
            + mark_form("/lower", next(tokens), a, "Not urgent", "secondary")
            + f'</div><p class="uhint">Not urgent moves it to {e(GROUPS[to][0])}.</p></div>')


def render_when_card(n, now, tokens):
    today = owner_today(now)
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    last = (today + dt.timedelta(days=SNOOZE_MAX_DAYS)).isoformat()
    return (
        f'<div class="dcard" id="when-{e(n["nonce"])}">'
        f'<p class="uhead"><span class="utitle">{e(n["title"])}</span></p>'
        f'<p class="usub">your note said to remind you, but not when · written {e(n["created"][:10])}</p>'
        f'<form class="dform" method="post" action="/reminder">'
        f'<input type="hidden" name="token" value="{e(next(tokens))}">'
        f'<input type="hidden" name="id" value="{e(n["nonce"])}">'
        '<div class="uacts">'
        f'<label class="dsnooze"><span class="sr">Remind me on</span><input type="date" name="to" value="{tomorrow}" '
        f'min="{today.isoformat()}" max="{last}"></label>'
        '<button type="submit" name="do" value="when">Remind me</button>'
        '<button type="submit" name="do" value="none" class="secondary">Not a reminder</button></div></form></div>')


def render_when(notes, now, tokens):

    if not notes:
        return ""
    return ('<section id="when" class="due when" aria-labelledby="when-h">'
            f'<h2 id="when-h">When should I remind you? <span class="count">{len(notes)}</span></h2>'
            + "".join(render_when_card(n, now, tokens) for n in notes) + "</section>")











REPLY_RE = re.compile(r"^\s*answer to your note(?:\s+([0-9a-f]{24}|[0-9a-f]{6})(?![0-9a-f]))?(\s*\(done\))?\s*[:.,-]?\s*", re.I)
SEEN_TEXT = "Seen."


def is_reply(ask):
    return bool(REPLY_RE.match(str(ask.get("question") or "")))


def reply_note(ask, notes):

    m = REPLY_RE.match(str(ask.get("question") or ""))
    rid = m and m.group(1)
    return next((n for n in reversed(notes) if rid and str(n.get("nonce") or "").startswith(rid.lower())), None)


def got_it_choice(ask):

    labels = [option_label(str(o)) for o in ask.get("options") or []]
    labels = [x for x in labels if x]
    return "OK" if "OK" in labels else ask.get("recommend") if ask.get("recommend") in labels else (labels or [None])[0]


def got_it_field(ask):
    pick = got_it_choice(ask)
    return (f'<input type="hidden" name="choice" value="{e(pick)}">' if pick
            else f'<input type="hidden" name="text" value="{SEEN_TEXT}">')


def render_replies(replies, notes, now, tokens, mac_requests=()):
    if not replies:
        return ""
    out = ['<section id="answers" class="answers" aria-labelledby="answers-h">',
           f'<h2 id="answers-h">Answers <span class="count">{len(replies)}</span></h2>',
           '<p class="hint">Replies to your notes. Swipe one away when read, or reply.</p><ul class="rows">']
    for a in replies:
        q = REPLY_RE.sub("", str(a.get("question") or ""), count=1)
        note = reply_note(a, notes)
        asked = iso_ts(a.get("asked_at"))
        desk = (a.get("desk") or {}).get("label") or (a.get("desk") or {}).get("path") or "?"
        head = f"Re: {note['title']}" if note else "Re: your note"
        def hidden():
            return (f'<input type="hidden" name="token" value="{e(next(tokens))}">'
                    f'<input type="hidden" name="ask" value="{e(a.get("id"))}">'
                    f'<input type="hidden" name="asked_at" value="{e(answer_form_stamp(a))}">')
        ident = anchor(a.get("id"))
        pick = got_it_choice(a)
        reply_actions = {"Answer": "Tap Got it or reply", f"Tap {pick}": "Tap Got it",
                         "Reply": "Reply" if pick else "Tap Got it or reply"}
        releases = mac_release_lines(a, mac_requests, reply_actions)
        options_link = ""
        if any(line.startswith("Tap ") and not line.startswith("Tap Got it") for line in releases):
            ref = item_id(a["id"])
            options_link = f'<p><a href="/item/{ref}" data-sheet="ask={ref}">Open answer choices</a></p>'
        out.append(
            f'<li class="row reply" id="{ident}"{live_attrs("reply", (q, a.get("options")), split_question(q)[0])}>'
            f'<div class="rcard"><p class="uhead"><span class="utitle">{e(head)}</span></p>'
            f'<div class="prose">{render_question(q)}</div>{render_thumbs(a.get("images"))}'
            f'<p class="usub">{e(desk)} · {e(age_short(None if asked is None else now - asked))} ago</p>'
            + "".join(f'<p class="mac-release">{e(line)}</p>' for line in releases) + options_link +
            f'<div class="uacts"><form class="umark gotit" method="post" action="/answer" enctype="multipart/form-data">'
            f'{hidden()}{got_it_field(a)}<button type="submit" class="secondary">Got it</button></form></div>'
            '<details class="rreply"><summary>Reply</summary>'
            '<form class="answer" method="post" action="/answer" enctype="multipart/form-data">'
            + hidden() + f'<label class="sr" for="r-{ident}">Reply</label>'
            f'<textarea id="r-{ident}" name="text" rows="3" maxlength="{MAX_TEXT}" placeholder="Type a reply"></textarea>'
            '<button class="send" type="submit">Send reply</button></form></details></div></li>')
    out.append("</ul></section>")
    return "".join(out)


def change_line(r):

    if r.get("withdrawn"):
        w = r["withdrawn"]
        return f"{w.get('by') or 'A desk'} withdrew this: {w.get('reason') or 'no reason given'}"
    last = (r.get("changes") or [None])[-1]
    if not isinstance(last, dict):
        return ""
    by, why = last.get("by") or "A desk", last.get("reason")
    if by == "owner":
        return f"You commented: {why}" if last.get("type") == "comment" else "You changed this"
    return f"{by} corrected this" + (f": {why}" if why else "")


def render_due_card(r, note, now, tokens):

    today = owner_today(now)
    tomorrow = (today + dt.timedelta(days=1)).isoformat()
    last = (today + dt.timedelta(days=SNOOZE_MAX_DAYS)).isoformat()
    text = str(r.get("text") or note.get("text") or "").strip()
    rest = text.split("\n", 1)[1].strip() if "\n" in text else ""
    first = str(r.get("first_text") or (note.get("text") if r.get("changes") else "") or "").strip()
    kind = r.get("kind") if r.get("kind") in KINDS else "note"
    gone = bool(r.get("withdrawn"))
    why = change_line(r)
    when = due_when(r["due"], today) if r.get("due") else "No date"

    def hidden():
        return (f'<input type="hidden" name="token" value="{e(next(tokens))}">'
                f'<input type="hidden" name="id" value="{e(r["id"])}">'
                f'<input type="hidden" name="due" value="{e(r.get("due") or "")}">')
    acts = ('<button type="submit" name="do" value="done">Got it</button>' if gone else
            '<button type="submit" name="do" value="done">Done</button>'
            f'<label class="dsnooze"><span class="sr">Snooze to</span><input type="date" name="to" value="{tomorrow}" '
            f'min="{tomorrow}" max="{last}"></label>'
            '<button type="submit" name="do" value="snooze" class="secondary">Snooze</button>')
    ident = e(r["id"])
    return (
        f'<div class="dcard{" dgone" if gone else ""}" id="due-{ident}">'
        f'<p class="uhead"><span class="dwhen">{e("Withdrawn" if gone else when)}</span>'
        f'<span class="utitle">{e(r.get("title") or "A reminder")}</span></p>'
        + (f'<p class="dtext">{e(one_line(rest, 240))}</p>' if rest else "")
        + (f'<p class="dchange">{e(why)}</p>' if why else "")
        + (f'<details class="dfirst"><summary>What you first wrote</summary><p>{e(first)}</p></details>'
           if first and first != text else "")
        + f'<p class="usub">your {e(kind)}{" · written " + e(note["created"][:10]) if note.get("created") else ""}</p>'
        f'<form class="dform" method="post" action="/reminder">{hidden()}<div class="uacts">{acts}</div></form>'
        + ('<p class="uhint">Edit or comment after the next update.</p>' if r.get("desk_pending") else
        f'<details class="dedit"><summary>Edit or comment</summary>'
        f'<form class="dform dedit-form" method="post" action="/reminder">{hidden()}'
        f'<label for="dt-{ident}">Reminder</label>'
        f'<input type="hidden" name="base" value="{hashlib.sha256(text.encode()).hexdigest()}">'
        f'<textarea id="dt-{ident}" name="text" rows="3" maxlength="{MAX_TEXT}" data-reminder-text>{e(text)}</textarea>'
        f'<label for="dc-{ident}">Comment for the desk</label>'
        f'<textarea id="dc-{ident}" name="comment" rows="2" maxlength="{MAX_TEXT}" '
        'placeholder="e.g. That was a miscommunication; there is no such person."></textarea>'
        '<p class="uhint">Saving keeps what it said before and sends your words to the desk as a note.</p>'
        '<div class="uacts"><button type="submit" name="do" value="edit">Save</button></div></form></details>') + "</div>")


def render_reminders(asking, due, notes_by_id, now, tokens, withdrawn=()):

    if not asking and not due and not withdrawn:
        return ""
    today = owner_today(now)
    nxt = min(due, key=lambda r: r["due"]) if due else None
    first = (nxt.get("title") if nxt else asking[0].get("title") if asking else withdrawn[0].get("title")) or "A reminder"
    when = due_when(nxt["due"], today) if nxt else "no date yet" if asking else "withdrawn"
    line = " · ".join(x for x in (f"{len(due)} due" if due else "",
                                   f"{len(asking)} without a date" if asking else "",
                                   f"{len(withdrawn)} withdrawn" if withdrawn else "") if x)
    return (f'<details class="sec reminders" id="reminders" data-keep><summary><span class="gname">Reminders</span>'
            f'<span class="gsub">{e(line)} · next: {e(when)}, {e(one_line(first, 60))}</span>'
            f'<span class="count">{len(due) + len(asking) + len(withdrawn)}</span></summary>'
            + render_when(asking, now, tokens) + render_due(due, notes_by_id, now, tokens, withdrawn) + "</details>")


def render_due(reminders, notes_by_id, now, tokens, withdrawn=()):

    cards = list(reminders) + list(withdrawn)
    if not cards:
        return ""
    out = ['<section id="due" class="due" aria-labelledby="due-h">',
           f'<h2 id="due-h">Due <span class="count">{len(cards)}</span></h2>']
    out += [render_due_card(r, notes_by_id.get(r["id"]) or {}, now, tokens) for r in cards]
    out.append("</section>")
    return "".join(out)


def push_result(rec, now):
    when = iso_ts(rec.get("at"))
    ago = "just now" if when is not None and now - when < 60 else f"{age_short(None if when is None else now - when)} ago"
    if rec.get("state") == "sent":
        return f"delivered to the push service {ago}"
    if rec.get("state") == "gone":
        return f"that device's subscription has ended ({ago}); turn notifications on there again"
    return f"failed {ago}: {one_line(rec.get('status') or '', 10)} {one_line(rec.get('detail') or '', 120)}".replace("  ", " ")


def render_push(status, now, token):

    n = status["devices"]
    out = ['<section id="push" class="card push-card"><h2>Notifications</h2>']
    if not status["key"]:
        out.append('<p class="hint">Not set up on hub-node yet: the push keys are made when the portal is '
                   "installed (deploy.sh install).</p></section>")
        return "".join(out)
    out.append(f'<p class="sub">{"On for " + str(n) + " device" + ("s" if n != 1 else "") if n else "Off on every device"}. '
               "A reminder arrives once, at 9:00 on its due day; it stays under Due until you tap Done or Snooze.</p>")
    out.append(f'<button type="button" id="push-on" class="secondary" hidden data-key="{e(status["key"])}" '
               f'data-token="{e(token)}">Turn on notifications</button>')
    out.append('<p id="push-hint" class="hint" hidden></p>')
    if n:
        out.append('<form method="post" action="/push/test" class="push-test">'
                   f'<input type="hidden" name="token" value="{e(token)}">'
                   '<button type="submit" class="secondary">Send test notification</button></form>')
    for label, key in (("Last test", "last_test"), ("Last reminder", "last_reminder")):
        if status.get(key):
            out.append(f'<p class="hint">{label}: {e(push_result(status[key], now))}.</p>')
    out.append("</section>")
    return "".join(out)


def mark_line(rec):

    title = one_line(split_question(rec.get("question"))[0], 64) or "An urgent ask"
    if rec["type"] == "ack":
        return f"{title}. No more re-sends to your phone."
    return f"{title} → {GROUPS[rec.get('to') or 3][0]}."


MARK_LEAD = {"ack": "Acknowledged", "lower": "Not urgent"}
MARK_TOAST = {"ack": "k", "lower": "l"}
MARK_THEN = {"ack": "", "lower": ", then the desk is told"}


def mark_banner(rec, now, token, lead=None):

    left = int(rec["at_ms"] / 1000 + UNDO_SECONDS - now)
    live = token if left > 0 else None
    return render_banner("answered", lead or MARK_LEAD[rec["type"]], mark_line(rec), live,
                         rec["id"] if live else None, left if live else None,
                         MARK_TOAST[rec["type"]] + rec["id"], MARK_THEN[rec["type"]])


ANSWER_MARK = {"pending": "answered", "delivered": "delivered", "asker_gone": "gone", "not_applied": "failed",
               "retracting": "open", "restored": "open", "not_restored": "failed"}


def answer_title(rec, limit=70):
    return one_line(split_question(rec.get("question"))[0], limit) or "A question"


def undo_form(token, answer_id, left, via=""):

    return (f'<form class="undo" method="post" action="/undo" data-left="{int(left)}">'
            f'<input type="hidden" name="token" value="{e(token)}">'
            f'<input type="hidden" name="answer" value="{e(answer_id)}">{via}'
            '<button type="submit" class="secondary">Undo</button></form>')


def render_answer(rec, delivery, now, mac_sync, token=None, retract=None):
    state, detail = answer_state(rec, delivery, now, retract)
    mark = ANSWER_MARK.get(state, "sending")
    if state in ("waiting_for_mac", "waiting_for_machine") and not detail:
        detail = "waiting for the Mac to fetch it"
    if state == "waiting_for_mac" and mac_sync:
        detail = f"{detail}; the Mac last synced {mac_sync} ago"
    at = iso_ts(rec.get("at"))
    label = STATE_TEXT.get(state, state)
    when = age_short(None if at is None else now - at)
    live = live_attrs("answer", (state, detail), f"Your answer, {label}: {answer_title(rec, 60)}")
    rows = [f'<li class="row" id="{anchor(rec["id"])}" data-state="{e(state)}"{live}><details class="ask done">'
            f'<summary>{status_mark(mark)}'
            f'<span class="sum"><span class="title">{e(answer_title(rec))}</span>'
            f'<span class="sub"><b class="stext">{e(label)}</b> · {e(when)} ago</span></span></summary>'
            f'<div class="detail"><p class="lbl">The question</p>'
            f'<div class="prose">{render_question(rec.get("question"))}</div>'
            f'<p class="lbl">Your answer</p><div class="prose">{render_text(rec.get("answer"))}</div>'
            f'{render_thumbs(rec.get("images"))}',
            f'<p class="from">{e((rec.get("desk") or {}).get("label"))}</p>']
    if rec.get("via") == HQ_ROUTE:
        where = "on Telegram" if rec.get("prompt_kind") == "owner-telegram" else "in its terminal"
        rows.append(f'<p class="from">Told HQ {where}: “{e(one_line(rec.get("quote"), 200))}”</p>')
    if detail:
        rows.append(f'<p class="from">{e(detail)}</p>')
    if state == "pending" and token:
        rows.append(undo_form(token, rec["id"], rec["at_ms"] / 1000 + UNDO_SECONDS - now))
    rows.append("</div></details></li>")
    return "".join(rows)


def read_digest(hq):

    try:
        data = json.loads((Path(hq) / "data" / "digest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    nxt = data.get("next") if isinstance(data.get("next"), dict) else {}
    due = data.get("due") if isinstance(data.get("due"), list) else []
    happened = data.get("happened") if isinstance(data.get("happened"), list) else []
    return {"next": {k: v for k, v in nxt.items() if k in ("daily", "weekly") and isinstance(v, dict)},
            "due": [d for d in due if isinstance(d, dict)],
            "happened": [h for h in map(happened_line, happened) if h]}


POLICY_IDS = ("P1", "P2", "P3", "P4")


def happened_line(raw):

    if not isinstance(raw, dict) or raw.get("policy") not in POLICY_IDS:
        return None
    desk = raw.get("desk") if isinstance(raw.get("desk"), dict) else {}
    line, uid = " ".join(CONTROL_RE.sub("", str(raw.get("line") or "")).split()), str(raw.get("uid") or "")
    if not line or not uid or not desk.get("machine") or not desk.get("path"):
        return None
    link = str(raw.get("link") or "")
    return {"uid": uid[:400], "policy": raw["policy"], "line": line[:700],
            "link": flow.safe_link(link) if len(link) <= 300 else None,
            "desk": {"id": f"{desk['machine']}:{desk['path']}", "label": str(desk.get("label") or desk["path"])},
            "added_at": str(raw.get("added_at") or ""), "sent": bool(raw.get("sent"))}


def render_happened(lines, now, tokens):

    if not lines:
        return ""
    groups = {}
    for h in lines:
        groups.setdefault(h["desk"]["id"], []).append(h)
    fresh = sum(1 for h in lines if not h["sent"])
    out = [f'<details class="sec" id="happened"{" open" if fresh else ""}><summary><span class="gname">What happened'
           f'</span>{f"<span class={chr(34)}gsub{chr(34)}>{fresh} new</span>" if fresh else ""}'
           f'<span class="count">{len(lines)}</span></summary>',
           '<p class="hint">What desks did on their own under your standing policies (P1-P4), each with the '
           'check that proved it. Reply to send that desk a note.</p>']
    for rows in groups.values():
        out.append(f'<details class="sub-sec" open><summary>{e(rows[0]["desk"]["label"])} '
                   f'<span class="count">{len(rows)}</span></summary><ul class="plain happened">')
        for h in rows:
            ts = iso_ts(h["added_at"])
            when = f' <span class="gsub">{e(fmt_age(now - ts))} ago</span>' if ts else ""
            link = f' <a href="{e(h["link"])}" rel="noopener noreferrer">open</a>' if h["link"] else ""
            out.append(f'<li><b class="pol">{e(h["policy"])}</b> {e(h["line"])}{link}{when}'
                       '<details class="reply"><summary>Reply</summary>'
                       '<form method="post" action="/note" enctype="multipart/form-data">'
                       f'<input type="hidden" name="token" value="{e(next(tokens))}">'
                       f'<input type="hidden" name="desk" value="{e(h["desk"]["id"])}">'
                       f'<input type="hidden" name="re" value="{e(h["uid"])}">'
                       f'<textarea name="text" rows="2" maxlength="{MAX_TEXT - len(digest_reply_quote(h))}" aria-label="Reply" '
                       'placeholder="A note to this desk"></textarea>'
                       '<button class="send" type="submit">Send to the desk</button></form></details></li>')
        out.append("</ul></details>")
    out.append("</details>")
    return "".join(out)


def digest_reply_quote(line):
    return f"\n\n(Reply to the digest line {line['policy']} {line['line']})"


def digest_rows(d):
    rows = []
    for a in [a for a in d.get("asks") or [] if isinstance(a, dict)]:
        aged = f"<b>{e(round((a.get('age_hours') or 0) / 24))}d old</b> " if a.get("aged") else ""
        cls = ' class="aged"' if aged else ""
        rows.append(f'<li{cls}>{aged}{e(a.get("title"))} <span class="gsub">{e(a.get("desk"))}</span></li>')
    for r in [r for r in d.get("reports") or [] if isinstance(r, dict)]:
        link = flow.safe_link(str(r.get("link") or ""))
        rows.append(f"<li>Report: {e(r.get('title'))} <span class=\"gsub\">{e((r.get('desk') or {}).get('label'))}"
                    f"</span>{' ' + e(r.get('summary')) if r.get('summary') else ''}"
                    + (f' <a href="{e(link)}" rel="noopener noreferrer">open</a>'
                       if link else "") + "</li>")
    for h in filter(None, map(happened_line, d.get("happened") or [])):
        link = f' <a href="{e(h["link"])}" rel="noopener noreferrer">open</a>' if h["link"] else ""
        rows.append(f'<li><b class="pol">{e(h["policy"])}</b> {e(h["line"])} '
                    f'<span class="gsub">{e(h["desk"]["label"])}</span>{link}</li>')
    return rows


def render_digest(digest):

    if not digest or not (digest.get("next") or digest.get("due")):
        return ""
    names = {"daily": "Daily (blocking)", "weekly": "Weekly (can wait)"}
    due = digest.get("due") or []
    out = [f'<details class="sec" id="digest"{" open" if due else ""}><summary><span class="gname">Digests</span>'
           '</summary>', '<p class="hint">The push digests to your phone: the one just sent, and what the next '
           'carries as of now.</p>']
    for d in due:
        rows = digest_rows(d)
        out.append(f'<details class="sub-sec" open><summary>Sent: {e(names.get(d.get("period"), "Digest"))}, '
                   f'{e(str(d.get("slot") or "?").replace("T", " ")[:16])} <span class="count">{len(rows)}</span>'
                   f'</summary><ul class="plain">{"".join(rows)}</ul></details>')
    for period in ("daily", "weekly"):
        d = (digest.get("next") or {}).get(period)
        if not d:
            continue
        rows = digest_rows(d)
        out.append(f'<details class="sub-sec"><summary>Next: {e(names[period])}, '
                   f'{e(str(d.get("at") or "?").replace("T", " ")[:16])} <span class="count">{len(rows)}</span>'
                   '</summary>' + (f'<ul class="plain">{"".join(rows)}</ul>' if rows
                                   else '<p class="empty">Nothing open: not sent.</p>') + "</details>")
    out.append("</details>")
    return "".join(out)


def render_backlog(items):
    groups = {}
    for i in items:
        groups.setdefault(str(i["desk"].get("label") or i["desk"].get("path") or "?"), []).append(i)
    out = [f'<details class="sec" id="backlog" data-keep><summary><span class="gname">Backlog from desks</span>'
           f'<span class="count">{len(items)}</span></summary>',
           '<p class="hint">Lines under "Waiting on owner" in the bots\' STATUS.md files. They are not asks yet, so '
           'there is nothing to answer here; desk leads turn them into asks at cutover.</p>']
    if not groups:
        out.append('<p class="empty">None.</p>')
    for name, rows in groups.items():
        out.append(f'<details class="sub-sec"><summary>{e(name)} <span class="count">{len(rows)}</span></summary>'
                   '<ul class="plain">' + "".join(f"<li>{render_inline(str(r.get('text') or ''))}</li>"
                                                  for r in rows) + "</ul></details>")
    out.append("</details>")
    return "".join(out)


def chat_ready():

    try:
        return subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", "desk-chat.path"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=0.5,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def render_chat(desks, tokens, ready=True):

    if not desks:
        return ""
    if not ready:
        return '<div id="chat"><p class="hint">Chat opens once Telegram is set up.</p></div>'
    rows = "".join(
        f'<li class="crow"><span class="cname">{e(d["label"])}<span class="cmach">{e(d["id"].split(":", 1)[0])}'
        '</span></span><form class="chat" method="post" action="/chat">'
        f'<input type="hidden" name="desk" value="{e(d["id"])}">'
        f'<input type="hidden" name="token" value="{e(next(tokens))}">'
        f'<button type="submit" class="secondary small" aria-label="Chat with {e(d["label"])} in Telegram">Chat'
        '</button></form></li>' for d in desks)
    return ('<div id="chat"><p class="hint">Opens the desk lead\'s topic in Telegram, and links one if it has none. '
            f'Then you talk to the lead there.</p><ul class="rows">{rows}</ul></div>')


NOTE_MARK = {"new": "open", "triaged": "delivered", "sent": "delivered", "moved": "gone",
             "transcribing": "open", "waiting for key": "open", "failed": "failed"}
VOICE_STATE_TEXT = {"waiting for key": "waiting for key: the transcription key is not set up on hub-node, "
                                       "so the memo waits and nothing is sent out"}


STEP_TEXT = {"sent": "Sent", "asked": "Question asked", "answered": "Answered", "done": "Done"}


def render_steps(n):
    steps = n.get("steps") or set()
    return ('<span class="steps">' + "".join(
        f'<span class="step{" on" if k in steps else ""}">{STEP_TEXT[k]}</span>' for k in STEPS) + "</span>")


def render_poke(n, now, token):

    rec, res = n.get("poke"), n.get("poke_result") or {}
    out = ""
    if rec:
        at = rec["at_ms"] / 1000
        text = POKE_TEXT.get(res.get("state"), "sending")
        out = (f'<span class="poked">Poked {e(age_short(now - at))} ago · {e(text)}'
               + (f': {e(one_line(res.get("detail"), 160))}' if res.get("state") == "failed" and res.get("detail") else "")
               + "</span>")
    again = not rec or now - rec["at_ms"] / 1000 >= POKE_AGAIN
    if token and again and "done" not in (n.get("steps") or set()) and n.get("state") in ("sent", "new", "triaged"):
        out += (f'<form class="poke" method="post" action="/poke"><input type="hidden" name="token" value="{e(token)}">'
                f'<input type="hidden" name="note" value="{e(n["nonce"])}">'
                '<button type="submit" class="secondary small">Poke</button></form>')
    return f'<span class="pokebox">{out}</span>' if out else ""


RECEIPT_LABELS = {"now": "Done now", "owner": "Owner", "date": "Date of the lasting fix", "done": "Done"}


def read_note_receipts(hq):
    try:
        records = json.loads((hq / "data" / "note-receipts.json").read_text())
    except (OSError, ValueError):
        return {}
    return records if isinstance(records, dict) else {}


def render_note_receipts(rows):
    if not isinstance(rows, list):
        return ""
    out = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            continue
        kind = row.get("kind")
        label = RECEIPT_LABELS.get(kind) if isinstance(kind, str) else None
        if label is None:
            continue
        if kind == "date" and row.get("no_safe_interim") is True:
            label = "No safe interim · date of the lasting fix"
        out.append(f'<li><b>{e(label)}</b> · {e(row["text"])}</li>')
    return '<ul class="note-receipts">' + "".join(out) + "</ul>" if out else ""


def render_note(n, now, token=None):
    voice = n.get("voice") or {}
    bits = [n["kind"] + ((" · meeting" if voice.get("meeting") or n.get("filed_meeting") else " · voice memo") if voice else "")
            + (" · from chat" if n.get("via") == "chat" else ""),
            fmt_age(now - iso_ts(n["created"])) + " ago"]
    bits.extend(n.get("speaker_details") or [])
    if n.get("audio_state"):
        bits.append("audio " + n["audio_state"])
    if n.get("due"):
        bits.append(due_text(n) or "due " + str(n["due"]))
    if n.get("for"):
        bits.append("for " + n["for"])

    sent = (f'<span class="sent">Sent to <span class="to">{e(n["routed_to"])}</span></span>'
            if n.get("routed_to") else "")
    state = "" if sent else f'<b class="stext">{e(VOICE_STATE_TEXT.get(n["state"], n["state"]))}</b> · '
    steps = n.get("steps") or set()
    furthest = next((STEP_TEXT[k].lower() for k in reversed(STEPS) if k in steps and k != "sent"), None)
    said = furthest or (f"sent to {n['routed_to']}" if n.get("routed_to") else n["state"])
    poke = (n.get("poke_result") or {}).get("state")
    live = live_attrs("note", (n["state"], n.get("routed_to"), sorted(steps), poke, n.get("speaker_details"),
                              n.get("audio_state"), n.get("can_confirm_speakers"), n.get("filed_meeting")), f"Your note, {said}: {n['title']}")
    confirm = ""
    count = n.get("can_confirm_speakers")
    if token and count:
        confirm = (f'<form method="post" action="/confirm-speakers">'
                   f'<input type="hidden" name="token" value="{e(token)}">'
                   f'<input type="hidden" name="note" value="{e(n["nonce"])}">'
                   f'<button class="secondary small" type="submit">Confirm {e(count)} speakers</button></form>')
    return (f'<li class="row note" id="n-{e(n["nonce"])}"{live}>{status_mark(NOTE_MARK.get(n["state"], "gone"))}<span class="sum">'
            f'<span class="title">{e(n["title"])}</span>{sent}<span class="sub">{state}'
            f'{e(" · ".join(bits))}</span>{render_thumbs(n.get("images"))}'
            f'{render_steps(n)}{render_note_receipts(n.get("receipts"))}{render_poke(n, now, token)}{confirm}</span></li>')


def render_notes(sec_id, name, notes, now, hint=None, tokens=None):
    return (f'<details class="sec" id="{sec_id}" data-keep><summary><span class="gname">{name}</span>'
            f'<span class="count">{len(notes)}</span></summary>'
            + (f'<p class="hint">{hint}</p>' if hint else "")
            + '<ul class="rows">' + "".join(render_note(n, now, tokens and next(tokens)) for n in notes)
            + "</ul></details>")


def mac_sync_age(asks, now):
    stamps = [iso_ts((a.get("desk") or {}).get("pushed_at")) for a in asks]
    stamps = [s for s in stamps if s]
    return fmt_age(now - max(stamps)) if stamps else None


def render_banner(kind, lead, text, undo_token=None, undo_id=None, left=None, key=None,
                  then=", then it goes to the session that asked"):

    mark = {"ok": "delivered", "err": "failed", "answered": "answered", "undone": "open"}[kind]
    body = (f"<strong>{e(lead)}:</strong> " if lead else "") + e(text)
    out = [f'<div class="banner {"err" if kind == "err" else "ok"}" role="{"alert" if kind == "err" else "status"}"'
           + (f' data-toast="{e(key)}"' if key else "") + ">",
           f'{status_mark(mark)}<p class="btxt">{body}'
           + (f'<span class="bsub">Undo for about {left} s{e(then)}.</span>'
              if undo_id else "") + "</p>"]
    if undo_id:
        out.append(undo_form(undo_token, undo_id, left))
    out.append("</div>")
    return "".join(out)


def render_strip(rec, undo_token, wait_token, left_ms, via=""):

    def form(cls, action, token, label, hidden=False):
        return (f'<form class="{cls}" method="post" action="{action}"{" hidden" if hidden else ""}>'
                f'<input type="hidden" name="token" value="{e(token)}">'
                f'<input type="hidden" name="answer" value="{e(rec["id"])}">{via}'
                f'<button type="submit" class="secondary">{label}</button></form>')
    left_ms = max(0, int(left_ms))

    undo = (form("sundo", "/undo", undo_token, '<span class="sfill"></span><span class="slabel">Undo</span>')
            if undo_token and left_ms else "")
    return (f'<li class="strip" data-strip="{e(rec["id"])}" data-left-ms="{left_ms if undo else 0}" '
            f'data-undo-ms="{UNDO_SECONDS * 1000}" '
            f'data-row="{anchor(rec["id"])}" data-ask-row="{anchor(rec["ask_id"])}">'
            '<div class="sbar"><span class="scheck" aria-hidden="true"></span>'
            '<button type="button" class="stoggle" aria-expanded="false">'
            f'<span class="stitle">{e(answer_title(rec, 80))}</span>'
            f'<span class="sstate">Answered: {e(one_line(rec.get("choice") or rec.get("answer"), 40))}</span></button>'
            + undo + form("swait", "/retract", wait_token, "Wait, no", hidden=bool(undo)) + "</div>"
            '<div class="smore" hidden><p class="lbl">The question</p>'
            f'<div class="prose">{render_question(rec.get("question"))}</div>'
            f'<p class="lbl">Your answer</p><div class="prose">{render_text(rec.get("answer"))}</div></div></li>')


def undone_line(rec):

    if rec.get("type") == "ack":
        return f"{answer_title(rec)}. Not acknowledged: the phone re-sends go on."
    if rec.get("type") == "lower":
        return f"{answer_title(rec)}. It is urgent again."
    return f"{answer_title(rec)}. It is back in the list."


def answered_line(rec):
    return f"{answer_title(rec, 56)} → {one_line(rec['answer'], 64)}"


def due_text(n):

    if not n.get("due") or not DATE_RE.match(str(n["due"])):
        return ""
    return "due " + day_text(n["due"])


def saved_line(saved):
    when = due_text(saved) or ("you will be asked when" if saved.get("kind") == "reminder" else "")
    meta = " · ".join([saved["kind"]] + ([when] if when else [])
                      + ([f"{len(saved['images'])} image(s)"] if saved.get("images") else [])
                      + (["voice memo, transcribing"] if saved.get("voice") else []))
    return f"{one_line(saved['title'], 90)} ({meta})"


def sent_line(saved):

    return f"Saved to HQ inbox: {saved_line(saved)}"


BANNER_KEY = {"answered": "a", "undone": "u"}


def render_header(current):

    return f'<header><h1>HQ Portal</h1>{flow.tabs(current)}{ACTIONS}</header>'



ACTIONS = ('<nav id="actions" class="actions" aria-label="Actions">'
           '<a class="act" href="#note-sheet" data-open="note-sheet">Add note</a>'
           '<a class="act" href="#chat-sheet" data-open="chat-sheet">Chat</a>'
           '<a class="act" href="#search-sheet" data-open="search-sheet" aria-keyshortcuts="/">Search</a></nav>')


def action_sheet(ident, title, body, is_open=False):
    return (f'<dialog id="{ident}" class="asheet" aria-labelledby="{ident}-h"{" open" if is_open else ""}>'
            f'<div class="fs-in"><div class="fs-bar"><h2 id="{ident}-h">{e(title)}</h2><span class="fs-sp"></span>'
            f'<a class="secondary fs-close" href="#" data-close>Close</a></div><div class="fs-body">{body}</div></div>'
            '</dialog>')


def render_note_form(desks, token, draft=None, error=None, saved=None, *, meeting_max=MEETING_MAX):

    draft = draft or {}
    picked = draft.get("desk") or ""
    desk_opts = '<option value="">HQ decides</option>' + "".join(
        f'<option value="{e(d["id"])}"{" selected" if d["id"] == picked else ""}>{e(d["label"])}</option>'
        for d in desks)
    return "".join([
        '<section id="note" class="capture-card">',
        '<form class="capture" method="post" action="/note" enctype="multipart/form-data">',
        '<label class="sr" for="text">Note</label>',
        f'<textarea id="text" name="text" rows="4" maxlength="{MAX_TEXT}" enterkeyhint="done"'
        f'{" autofocus" if error else ""} '
        f'placeholder="Write a note. &quot;Remind me Friday to …&quot; makes it a reminder.">'
        f'{e(draft.get("text"))}</textarea>',
        note_attachments(meeting_max),
        '<label><input type="checkbox" name="living_with" value="1"'
        + (' checked' if draft.get("living_with") == "1" else '')
        + '> This is a problem I’m living with now</label>',
        f'<details class="more"{" open" if picked else ""}><summary>More: pick a desk</summary>',
        f'<div class="row2"><label>For desk<select name="desk">{desk_opts}</select></label></div></details>',
        f'<input type="hidden" name="token" value="{e(token)}">',
        f'<p class="nerr" role="alert"{"" if error else " hidden"}>{e(error)}</p>',
        f'<p class="sr nstatus" role="status">{e(sent_line(saved)) if saved else ""}</p>',
        f'<button type="submit" class="primary{" sent" if saved else ""}">{"Sent" if saved else "Save to HQ"}</button>',
        "</form></section>"])


SEARCH_FORM = ('<form class="sform" method="get" action="/search" role="search">'
               '<label class="sr" for="sq">Search everything</label>'
               '<input id="sq" name="q" type="search" data-ui placeholder="Questions, notes, desks, sessions, items" '
               f'autocomplete="off" autocapitalize="off" spellcheck="false" enterkeyhint="search" maxlength="{search.MAX_QUERY}">'
               '<button type="submit" class="secondary">Search</button></form>'
               '<div id="sout" aria-live="polite"></div>')


def render_dialogs(desks, tokens, chat_ready, draft=None, error=None, saved=None, note_token=None, *,
                   meeting_max=MEETING_MAX):

    chat = render_chat(desks, tokens, chat_ready)
    return "".join([
        flow.DIALOG,
        action_sheet("note-sheet", "Add a note", render_note_form(desks, note_token or next(tokens), draft, error, saved,
                                                  meeting_max=meeting_max), is_open=bool(error)),
        action_sheet("chat-sheet", "Chat with a desk", chat or '<p class="empty">No desks.</p>'),
        action_sheet("search-sheet", "Search", SEARCH_FORM)])


def shell_scripts(asset_v):
    return [f'<script src="/sheet.js{asset_v}"></script>', f'<script src="/app.js{asset_v}"></script>']


def page_head(asset_v):
    return ["<!doctype html>",
            '<html lang="en"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
            '<meta name="color-scheme" content="light dark">',
            '<meta name="apple-mobile-web-app-capable" content="yes">',
            '<meta name="mobile-web-app-capable" content="yes">',
            '<meta name="apple-mobile-web-app-title" content="HQ Portal">',
            '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">',
            '<meta name="theme-color" content="#f4f3ee" media="(prefers-color-scheme: light)">',
            '<meta name="theme-color" content="#121316" media="(prefers-color-scheme: dark)">',
            '<link rel="apple-touch-icon" href="/icon-180.png">',
            '<link rel="icon" href="/icon-180.png">',
            '<link rel="manifest" href="/manifest.webmanifest">',
            f'<link rel="stylesheet" href="/style.css{asset_v}">']


def render_shell(title, view, tokens, body, attrs=""):

    build = view.get("build")
    asset_v = f"?v={e(build)}" if build else ""
    return "\n".join([
        *page_head(asset_v), f"<title>{e(title)}</title></head>",
        f'<body{attrs}{f" data-build={chr(34)}{e(build)}{chr(34)}" if build else ""}'
        + (f' data-version="{e(view["version"])}" data-events="/events?token={e(next(tokens))}"'
           if view.get("version") else "") + "><main>",
        body, "</main>", *shell_scripts(asset_v), "</body></html>"]) + "\n"


def back_to(form, rec, elsewhere=None):

    if form is not None and form.get("back") == "item":
        return f"/item/{item_id(rec['ask_id'])}"
    return elsewhere or review_url(rec)


def review_url(rec):

    return f"/review/{anchor(rec['ask_id'])}#{review_anchor({'id': rec['ask_id']}, rec['item'])}"


MAC_ID_RE = re.compile(r"m-[0-9a-f]{12}")


def held_mac_requests(hq):

    held = []
    for row in read_json(Path(hq) / "data/mac.json", "requests")[0]:
        rid = row.get("id") if isinstance(row, dict) else None
        if (not isinstance(rid, str) or not MAC_ID_RE.fullmatch(rid) or not isinstance(row.get("title"), str)
                or not str(row.get("reason") or "").startswith("waiting on ") or row.get("withdrawn")
                or row.get("status", "held") != "held"):
            continue
        try:
            rec = json.loads((Path(hq) / "MAC" / "requests" / f"{rid}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not (isinstance(rec, dict) and rec.get("id") == rid and rec.get("status") == "held"
                and not rec.get("withdrawn")):
            continue
        hold = rec.get("hold") if isinstance(rec.get("hold"), dict) else {}
        if not hold.get("cap") and not hold.get("duplicate_of"):
            held.append(row)
    return held


MAC_LINE_RE = re.compile(r"mac-(m-[0-9a-f]{12})")
MAC_NOTICE_RE = re.compile(r"mac-stale-(m-[0-9a-f]{12})-\d+\.md")


def mac_request_live(hq, rid):

    try:
        rec = json.loads((Path(hq) / "MAC" / "requests" / f"{rid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(rec, dict) and rec.get("id") == rid and rec.get("status") != "withdrawn"
            and not rec.get("withdrawn"))


def mac_notice_live(hq, file):

    m = MAC_NOTICE_RE.fullmatch(str(file or ""))
    return not m or mac_request_live(hq, m[1])


def mac_line_live(hq, row):

    m = MAC_LINE_RE.fullmatch(str(row.get("id") or "")) if isinstance(row, dict) else None
    return not m or mac_request_live(hq, m[1])


def live_mac_lines(hq, desks):

    def live(item):
        return mac_line_live(hq, item)
    out = []
    for d in desks:
        if isinstance(d, dict):
            d = dict(d)
            for key in ("now", "next", "waiting_on_owner"):
                block = d.get(key)
                if isinstance(block, dict) and isinstance(block.get("items"), list):
                    kept = [i for i in block["items"] if live(i)]
                    gone = len(block["items"]) - len(kept)
                    if gone:
                        d[key] = dict(block, items=kept)
                        if isinstance(block.get("total"), int):
                            d[key]["total"] = max(0, block["total"] - gone)
        out.append(d)
    return out


def mac_release_lines(ask, requests, action_labels=None):

    action_labels = action_labels or {}
    return [f'{action_labels.get(action, action)} to release: {request["title"]}'
            for request in requests if isinstance(request.get("release_hints"), dict)
            for action in request["release_hints"].get(ask["id"], ())]


def render_page(cfg, tokens, view, now, saved=None, error=None, draft=None, banner=None, note_token=None):

    draft = draft or {}
    waiting, _ = owner_ask_lists(view["asks"], view.get("lowered"), view["delivery"], view["live"],
                                 view.get("restored"), view.get("acks") or {}, now)
    waiting = asks_needing_attention(waiting, view.get("answer_log") or [], view["delivery"],
                                    view.get("retracted") or {}, now)
    mac_requests = view.get("mac_requests") or []
    waiting = [dict(a, mac_releases=mac_release_lines(a, mac_requests)) for a in waiting]
    deadlines = {a["id"]: iso_ts(a.get("needed_by")) for a in waiting}
    replies = [a for a in waiting if deadlines[a["id"]] is None and is_reply(a)]
    timed = [a for a in waiting if deadlines[a["id"]] is not None and deadlines[a["id"]] > now]
    needed = [(deadlines[a["id"]], render_queue_row(a, now)) for a in timed]
    needed.extend(review_commitments(waiting, view, now))
    needed.sort(key=lambda row: row[0])
    pinned = {a["id"] for a in timed}
    elsewhere = pinned | {a["id"] for a in replies}
    waiting = [a for a in waiting if a["id"] not in elsewhere]
    needs = [a for a in waiting + timed if not is_fyi(a)]
    urgent = [a for a in waiting if priority_of(a) == 1 and deadlines[a["id"]] is None]
    marks = view.get("marks") or []
    answers = view["answers"]
    pending = [r for r in answers if now < r["at_ms"] / 1000 + UNDO_SECONDS]
    reload_in = min((int(r["at_ms"] / 1000 + UNDO_SECONDS - now) + 2 for r in pending), default=None)
    if needed:
        deadline_in = math.ceil(needed[0][0] - now)
        reload_in = min(60, deadline_in, reload_in or 60)
    title = f"<title>HQ Portal ({len(needs)})</title></head>" if needs else "<title>HQ Portal</title></head>"
    build = view.get("build")
    asset_v = f"?v={e(build)}" if build else ""
    out = [
        *page_head(asset_v),
        title,
        f'<body{" data-saved" if saved else ""}{f" data-build={chr(34)}{e(build)}{chr(34)}" if build else ""}'
        f'{f" data-reload-in={chr(34)}{reload_in}{chr(34)}" if reload_in else ""}'
        + (f' data-version="{e(view["version"])}" data-events="/events?token={e(next(tokens))}"'
           if view.get("version") else "") + "><main>",
    ]

    covered = None
    if banner and banner[0] == "mark":
        covered = banner[1]["id"]
        out.append(mark_banner(banner[1], now, next(tokens), banner[2]))
    elif banner:
        covered = banner[3] if len(banner) > 3 else None
        live = next((r for r in pending if r["id"] == covered), None)
        key = BANNER_KEY[banner[0]] + covered if covered and banner[0] in BANNER_KEY else None
        out.append(render_banner(banner[0], banner[1], banner[2], next(tokens) if live else None,
                                 covered if live else None,
                                 int(live["at_ms"] / 1000 + UNDO_SECONDS - now) if live else None, key))
    for r in pending:
        if r["id"] != covered:
            out.append(render_banner("answered", "Answered", answered_line(r), next(tokens), r["id"],
                                     int(r["at_ms"] / 1000 + UNDO_SECONDS - now), "a" + r["id"]))
    for r in marks:
        if r["id"] != covered:
            out.append(mark_banner(r, now, next(tokens)))
    out.append(render_header("Queue"))
    out.append(f'<p id="ask-not-open" class="hint" role="status" hidden>{ASK_NOT_OPEN}</p>')
    if needed:
        out.append('<section id="needed-by" class="card"><h2>Needed by</h2><ul class="rows">'
                   + "".join(row for _, row in needed) + "</ul></section>")
    out.append(render_urgent(urgent, now))
    out.append(render_replies(replies, view.get("all_notes") or view["notes"], now, tokens, mac_requests))
    out.append(render_reminders(view.get("asking") or [], view.get("reminders") or [],
                                {n["nonce"]: n for n in view.get("all_notes") or []}, now, tokens,
                                view.get("withdrawn") or []))
    sync = mac_sync_age(view["asks"], now)
    out.append(render_happened((view.get("digest") or {}).get("happened") or [], now, tokens))
    out.append('<section id="waiting"><h2>Waiting on you'
               + (f' <span class="count">{len(needs)}</span>' if needs else "") + "</h2>")
    out.append(render_waiting(waiting, now, view, topics.load_catalog(cfg.hq)) if waiting
               else '' if timed else '<p class="empty">Nothing is waiting on you.</p>')
    hint = []
    if iso_ts(view["asks_at"]):
        hint.append(f"Bot desks as of {fmt_age(now - iso_ts(view['asks_at']))} ago.")
    if sync:
        hint.append(f"Mac desks as of {sync} ago.")
    out.append(f'<p class="hint">{e(" ".join(hint))}</p></section>' if hint else "</section>")
    out.append('<section id="more-below"><h2 class="quiet">Earlier</h2>')
    if answers:
        extra = f'<span class="gsub">{len(pending)} can be undone</span>' if pending else ""
        out.append(f'<details class="sec" id="answered"{" open" if pending else ""}><summary>'
                   f'<span class="gname">Answered recently</span>{extra}<span class="count">{len(answers)}</span>'
                   "</summary><ul class=\"rows\">"
                   + "".join(render_answer(r, view["delivery"], now, sync, next(tokens) if r in pending else None,
                                           (view.get("retracted") or {}).get(r["id"]))
                             for r in answers) + "</ul></details>")
    else:
        out.append('<p class="empty">No answers yet.</p>')

    pokes, poked = view.get("pokes") or {}, view.get("poke_results") or {}
    log = view.get("answer_log") or answers
    receipts = view.get("note_receipts") or {}
    shown = [dict(n, steps=note_steps(n, view["asks"], log), poke=pokes.get(n["nonce"]),
                  receipts=receipts.get(n.get("file")),
                  poke_result=poked.get((pokes.get(n["nonce"]) or {}).get("id"))) for n in view["notes"]]
    notes = [n for n in shown if not n.get("routed_to")]
    sent = [n for n in shown if n.get("routed_to")]
    if notes:
        out.append(render_notes("notes", "Recent notes", notes, now, tokens=tokens))
    elif not sent:
        out.append('<p class="empty">No notes yet.</p>')
    if sent:
        out.append(render_notes("sent", "Sent to sessions", sent, now,
                                "Notes HQ has passed to a session. Poke one to ask that session where it stands; "
                                "the reply comes under Answers.", tokens))
    out.append(render_digest(view.get("digest") or {}))
    out.append(render_backlog(view["backlog"]))
    if view.get("push"):
        out.append(render_push(view["push"], now, next(tokens)))
    out.append("</section></main>")
    out.append(render_dialogs(view["desks"], tokens, view["chat_ready"], draft, error, saved, note_token,
                              meeting_max=cfg.meeting_max))
    out += shell_scripts(asset_v)
    out.append("</body></html>")
    return "\n".join(x for x in out if x) + "\n"


STYLE = """\
:root{--bg:#f4f3ee;--fg:#1c1c1e;--muted:#5b5b63;--card:#fff;--soft:#f4f3ee;--line:#dcdad2;--accent:#2a55c9;--on-accent:#fff;--tint:#eaf0fd;--ok:#17703f;--on-ok:#fff;--ok-bg:#e6f3ea;--warn:#7d5200;--err:#b3261e;--err-bg:#fbebe9;--code:#eceae3}
@media (prefers-color-scheme:dark){:root{--bg:#121316;--fg:#ececef;--muted:#a4a4ae;--card:#1c1d22;--soft:#26272d;--line:#34353c;--accent:#8aaeff;--on-accent:#0b1330;--tint:#1d2744;--ok:#62d092;--on-ok:#0b2416;--ok-bg:#16291e;--warn:#f2bb55;--err:#ff8f85;--err-bg:#33191a;--code:#2a2b32}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;overflow-anchor:none}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;overflow-wrap:anywhere;-webkit-tap-highlight-color:transparent}
main{max-width:640px;margin:0 auto;padding:max(10px,env(safe-area-inset-top)) max(14px,env(safe-area-inset-right)) max(32px,env(safe-area-inset-bottom)) max(14px,env(safe-area-inset-left))}
header{display:flex;align-items:center;min-height:44px;padding-top:min(40px,env(safe-area-inset-top))}
h1{font-size:22px;line-height:1.2;margin:0}
.tabs{display:flex;gap:3px;margin-left:auto;padding:3px;background:var(--soft);border:1px solid var(--line);border-radius:11px}
.tabs a{display:flex;align-items:center;min-height:44px;padding:0 14px;border-radius:8px;text-decoration:none;color:var(--muted);font-weight:600;font-size:15px}
.tabs a[aria-current=page]{background:var(--card);color:var(--fg);box-shadow:0 1px 2px rgba(0,0,0,.12)}
h2{font-size:18px;line-height:1.3;margin:24px 0 10px}
h2 .count{font-size:16px}
h2.quiet{font-size:14px;font-weight:600;color:var(--muted);margin:28px 0 8px;letter-spacing:.02em}
a{color:var(--accent);text-underline-offset:2px}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
::selection{background:var(--tint)}
textarea,select,input[type=date]{caret-color:var(--accent)}
::placeholder{color:var(--muted);opacity:1}
form{margin:0}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px}
.hint,.empty,.meta,.from,.sub{font-size:14px;color:var(--muted)}
.hint{margin:10px 2px 0}
.empty{margin:6px 2px}
.count{font-weight:500;color:var(--muted);font-variant-numeric:tabular-nums}

/* the note form */
.capture-card{padding:12px 14px 14px;margin-top:6px}
.capture-card h2{font-size:16px;margin:0 0 8px}
#needed-by{margin:0 0 12px}
#needed-by h2{margin:12px 14px 0}
.capture{display:flex;flex-direction:column;gap:10px}
textarea,select,input[type=date]{font:inherit;font-size:17px;color:var(--fg);background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:10px 12px;width:100%;max-width:100%}
.capture textarea{min-height:6.5em;resize:vertical}
.more summary{display:flex;align-items:center;min-height:44px;color:var(--accent);font-weight:600;cursor:pointer}
.row2{display:grid;grid-template-columns:1fr 1fr;gap:10px;padding-bottom:4px}
.row2 label{display:flex;flex-direction:column;gap:4px;font-size:14px;color:var(--muted);min-width:0}
input[type=date],select{min-height:46px}
input[type=date],select{-webkit-appearance:none;appearance:none}
select{padding-right:34px;background-image:linear-gradient(45deg,transparent 50%,var(--muted) 50%),linear-gradient(135deg,var(--muted) 50%,transparent 50%);background-position:calc(100% - 19px) 52%,calc(100% - 14px) 52%;background-size:5px 5px;background-repeat:no-repeat}
button{font:inherit;font-size:17px;font-weight:600;padding:12px 16px;border:0;border-radius:12px;background:var(--accent);color:var(--on-accent);min-height:48px;cursor:pointer}
button:disabled{opacity:.6}
button.primary{min-height:52px;width:100%}
button.primary.sent{background:var(--ok);color:var(--on-ok)}
.nerr{margin:0 0 10px;padding:10px 12px;border-radius:10px;background:var(--err-bg);color:var(--err);font-size:15px}
button.secondary{background:transparent;color:var(--accent);border:1px solid var(--accent);min-height:44px;padding:8px 18px}

/* summaries: one look for groups, sections and rows */
summary{list-style:none;cursor:pointer}
summary::-webkit-details-marker{display:none}
.grp>summary,.sec>summary,.sub-sec>summary,.ask>summary{display:flex;align-items:center;gap:10px;min-height:52px;padding:8px 14px}
.grp>summary::after,.sec>summary::after,.sub-sec>summary::after,.ask>summary::after,.more>summary::after,.reply>summary::after{content:"";flex:none;width:8px;height:8px;margin-left:8px;margin-right:4px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg)}
[open]>summary::after{transform:rotate(-135deg)}
.more>summary,.reply>summary{padding-right:0}
.grp,.sec{background:var(--card);border:1px solid var(--line);border-radius:14px;margin-bottom:10px;overflow:hidden}
.grp[open]>summary,.sec[open]>summary{border-bottom:1px solid var(--line)}
.gname{font-weight:700;font-size:16px;overflow-wrap:break-word}
.gsub{font-size:14px;color:var(--muted)}
li.aged{color:var(--err)}
summary .count{margin-left:auto;font-size:15px}
.fyi{background:var(--soft);border-style:dashed}
.happened li{margin:6px 0}
.pol{display:inline-block;min-width:2.2em;font-size:13px;color:var(--accent)}
.happened .reply textarea{width:100%;margin:6px 0}
.fyi>.hint{margin:0;padding:10px 14px 0}
.sub-sec>summary{min-height:48px;font-weight:600;padding-left:14px;border-top:1px solid var(--line)}
.sec>.hint{padding:10px 14px 0;margin:0}
.sec>.empty{padding:10px 14px}

/* rows */
ul{list-style:none;margin:0;padding:0}
.rows>li{border-top:1px solid var(--line)}
.grp>.hint+.rows>li:first-child,.rows>li:first-child{border-top:0}
.grp[open]>.rows{border-top:0}
.ask>summary{align-items:flex-start;padding:12px 14px}
.ask>summary::after{margin-top:9px}
.sum{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1}
.title{font-weight:600;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.ask[open]>summary .title{-webkit-line-clamp:unset;display:block;font-size:17px}
.sub{line-height:1.35}
.stext{color:var(--fg);font-weight:600}
.sent{font-size:15px;line-height:1.35}
.sent .to{font-weight:600;-webkit-user-select:all;user-select:all}
.row.note{display:flex;align-items:flex-start;gap:10px;padding:10px 14px}
.detail{padding:2px 14px 16px}
.from{margin:0 0 12px}
.lbl{margin:16px 0 6px;font-size:13px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
ul.plain{margin:0}
ul.plain li{font-size:15px;padding:10px 14px 10px 14px;border-top:1px solid var(--line)}
.sub-sec>.plain li:first-child{border-top:1px solid var(--line)}

/* status marks: a shape, never colour alone (the words sit beside it) */
.st{flex:none;position:relative;display:inline-block;width:16px;height:16px;margin-top:3px;border:2px solid var(--muted);border-radius:50%;color:var(--muted)}
.st-open{border-color:var(--accent)}
.st-answered{border-color:var(--accent);background:linear-gradient(90deg,var(--accent) 50%,transparent 50%)}
.st-sending{border-color:var(--warn);border-style:dashed}
.st-delivered{border-color:var(--ok);background:var(--ok)}
.st-delivered::after{content:"";position:absolute;left:3.5px;top:.5px;width:4px;height:8px;border:solid var(--card);border-width:0 2px 2px 0;transform:rotate(45deg)}
.st-gone{border-color:var(--muted);border-radius:3px;transform:rotate(45deg)}
.st-gone::after{content:"";position:absolute;left:2px;top:5px;width:8px;border-top:2px solid var(--muted)}
.st-failed{border-color:var(--err);border-radius:3px;background:var(--err)}
.st-failed::after{content:"";position:absolute;left:3px;top:5px;width:6px;border-top:2px solid var(--card)}

/* banners */
.banner{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 12px;margin:0 0 10px;border:1px solid var(--ok);border-radius:14px;background:var(--ok-bg)}
.banner.err{border-color:var(--err);background:var(--err-bg)}
.banner .st{margin-top:0}
.btxt{flex:1 1 12rem;margin:0;min-width:0}
.bsub{display:block;font-size:14px;color:var(--muted)}
.banner .undo{flex:none}

/* an open question */
.prose{max-width:62ch;line-height:1.55}
.ask-code{min-width:0;max-width:100%;margin:0 0 .8em;padding:10px;background:var(--bg);border:1px solid var(--line);border-radius:8px}
.ask-code pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.ask-code pre code{padding:0;background:none;font-size:.9em}
.ask-code button.copy{margin:8px 0 0}
@media (scripting:none){.ask-code button.copy{display:none}}
.prose p{margin:0 0 .8em}
.prose ol,.prose ul{margin:0 0 .8em;padding-left:1.5em}
.prose ul{list-style:disc}
.prose ol{list-style:decimal}
.prose li{margin:0 0 .5em;padding-left:.2em}
.prose li::marker{color:var(--muted);font-variant-numeric:tabular-nums}
.prose>:last-child{margin-bottom:0}
code{font:.88em ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--code);padding:1px 5px;border-radius:5px}
strong{font-weight:650}
.ref{font-weight:600;font-variant-numeric:tabular-nums}
.prose .linkline a{display:flex;align-items:center;min-height:44px}
.answer{display:flex;flex-direction:column;gap:10px}
.opts{display:flex;flex-direction:column;gap:8px}
button.opt{display:flex;align-items:flex-start;gap:12px;width:100%;text-align:left;font-weight:500;font-size:16px;background:var(--soft);color:var(--fg);border:1px solid var(--line);padding:12px 14px;line-height:1.35;min-height:52px}
button.opt.rec{border:2px solid var(--accent);background:var(--tint);padding:11px 13px}
button.opt:active{background:var(--accent);color:var(--on-accent)}
.k{flex:none;min-width:26px;height:26px;padding:0 6px;display:inline-flex;align-items:center;justify-content:center;border-radius:8px;background:var(--card);border:1px solid var(--line);font-weight:700;font-size:14px}
.t{flex:1;min-width:0}
.tag{display:block;margin-top:2px;font-size:13px;font-weight:700;color:var(--accent)}
.owords{display:block;margin-top:2px;font-size:14px;opacity:.75;overflow-wrap:anywhere}
button.opt:active .tag{color:var(--on-accent)}
.reply textarea{min-height:5em;margin-bottom:10px;resize:vertical}
.reply>summary{display:flex;align-items:center;min-height:44px;color:var(--accent);font-weight:600}
button.send{align-self:flex-end;min-height:48px}
.answer>textarea{min-height:5em}

/* images: picker and thumbnails */
.files{display:flex;align-items:center;gap:10px;flex-wrap:wrap;min-height:44px;font-size:15px;color:var(--muted)}
.files span{font-weight:600;color:var(--accent)}
.files input{font:inherit;font-size:16px;color:var(--fg);max-width:100%}
.fhint{margin:-6px 0 0;font-size:13px;color:var(--muted)}
.reply .fhint{margin:4px 0 10px}
.attach{display:flex;gap:8px;margin:10px 0 2px}
.icon-btn{position:relative;display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;min-height:44px;padding:0;border:1px solid var(--line);border-radius:12px;background:var(--soft);color:var(--accent)}
.icon-btn.has{background:var(--tint);border-color:var(--accent)}
.icon-btn .badge{position:absolute;top:-6px;right:-6px;min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--accent);color:var(--on-accent);font-size:12px;font-weight:700;line-height:18px}
dialog.pick{width:min(calc(100vw - 32px),420px);max-width:none;margin:auto;padding:16px 18px 18px;border:1px solid var(--line);border-radius:16px;background:var(--card);color:var(--fg)}
dialog.pick::backdrop{background:rgba(0,0,0,.45)}
dialog.pick h3{margin:0 0 6px;font-size:17px}
dialog.pick .pickbtn{display:flex;align-items:center;justify-content:center;min-height:48px;margin:10px 0 8px;border-radius:12px;background:var(--tint);color:var(--accent);font-weight:600;font-size:16px;cursor:pointer}
dialog.pick .derr{margin:0 0 8px;padding:8px 12px;border-radius:10px;background:var(--err-bg);color:var(--err);font-size:15px;overflow-wrap:anywhere}
dialog.pick .fname{margin:0 0 6px;font-size:15px;overflow-wrap:anywhere}
dialog.pick .meet{display:flex;align-items:center;gap:10px;min-height:44px;margin:0 0 6px;font-size:16px}
dialog.pick .meet input{width:22px;height:22px;margin:0;accent-color:var(--accent)}
.flist{list-style:none;margin:0 0 8px;padding:0;max-height:40vh;overflow-y:auto}
.flist li{display:flex;align-items:center;gap:10px;min-height:48px;font-size:15px}
.flist img{flex:none;width:40px;height:40px;border-radius:8px;object-fit:cover;background:var(--soft)}
.flist span{flex:1;min-width:0;overflow-wrap:anywhere}
.flist button{flex:none;width:44px;height:44px;min-height:44px;padding:0;border:0;background:none;color:var(--muted);font-size:22px}
dialog.pick .fhint{margin:2px 0 14px}
dialog.pick .done{width:100%}
.thumbs{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 4px}
.thumbs a{display:block;width:72px;height:72px;border-radius:10px;overflow:hidden;border:1px solid var(--line);background:var(--soft)}
.thumbs img{display:block;width:72px;height:72px;object-fit:cover}
.fromrow{display:flex;align-items:flex-start;gap:8px;margin:0 0 12px}
.fromrow .from{flex:1;min-width:0;margin:0}
button.copy{flex:none;display:inline-flex;align-items:center;gap:4px;min-height:32px;min-width:32px;padding:0 8px;margin:-4px 0 0;border:1px solid var(--line);border-radius:16px;background:transparent;color:var(--muted);font-size:13px;font-weight:600;line-height:1}
button.copy svg{flex:none}
button.copy.done{color:var(--ok);border-color:var(--ok)}
button.copy.fail{color:var(--err);border-color:var(--err)}
.copy .ctxt:empty{display:none}
.copysrc{position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;border:0;padding:0}
.docs{list-style:none;margin:10px 0 4px;padding:0;display:flex;flex-wrap:wrap;gap:8px}
a.doc{display:inline-flex;align-items:center;gap:6px;max-width:100%;min-height:40px;padding:6px 12px;border:1px solid var(--line);border-radius:20px;background:var(--soft);color:var(--fg);text-decoration:none;font-size:15px;font-weight:500}
a.doc svg{flex:none;color:var(--accent)}
a.doc span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.docview{position:fixed;inset:0;z-index:30;display:flex;flex-direction:column;background:var(--bg);color:var(--fg)}
.docview .dbar{flex:none;display:flex;align-items:center;gap:12px;padding:calc(8px + env(safe-area-inset-top)) max(12px,env(safe-area-inset-right)) 8px max(16px,env(safe-area-inset-left));border-bottom:1px solid var(--line);background:var(--card)}
.docview h2{flex:1;min-width:0;margin:0;font-size:17px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
a.dclose{flex:none;display:inline-flex;align-items:center;justify-content:center;min-height:44px;min-width:44px;padding:0 16px;border-radius:22px;background:var(--soft);border:1px solid var(--line);color:var(--fg);font-weight:600;text-decoration:none}
.docview .md{flex:1;min-height:0;overflow:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;padding:16px max(16px,env(safe-area-inset-right)) calc(32px + env(safe-area-inset-bottom)) max(16px,env(safe-area-inset-left))}
.mdin{max-width:760px;margin:0 auto;line-height:1.55;font-size:16px;overflow-wrap:break-word}
.mdin>:first-child{margin-top:0}
.mdin h1{font-size:24px;margin:20px 0 10px}.mdin h2{font-size:20px;margin:22px 0 8px}.mdin h3{font-size:17px;margin:18px 0 6px}
.mdin h4,.mdin h5,.mdin h6{font-size:16px;margin:16px 0 6px}
.mdin p,.mdin ul,.mdin ol,.mdin blockquote,.mdin pre,.mdin .tbl{margin:0 0 12px}
.mdin ul,.mdin ol{padding-left:1.5em}.mdin ul{list-style:disc}.mdin ol{list-style:decimal}.mdin ul ul{list-style:circle}.mdin li::marker{color:var(--muted)}.mdin li{margin:0 0 4px}.mdin li>ul,.mdin li>ol{margin:4px 0 0}
.mdin code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.9em;background:var(--code);padding:1px 4px;border-radius:4px}
.mdin pre{overflow:auto;background:var(--code);padding:12px;border-radius:8px;line-height:1.4}
.mdin pre code{background:none;padding:0;font-size:13px}
.mdin blockquote{padding-left:12px;border-left:3px solid var(--line);color:var(--muted)}
.mdin hr{border:0;border-top:1px solid var(--line);margin:16px 0}
.mdin .tbl{overflow-x:auto}
.mdin table{border-collapse:collapse;font-size:15px}
.mdin th,.mdin td{border:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}
.mdin th{background:var(--soft)}
.mdin .al-r{text-align:right}.mdin .al-c{text-align:center}
.mdin img{max-width:100%;height:auto;border-radius:6px}
.mdin a{overflow-wrap:anywhere}
.mdmiss{color:var(--muted);font-style:italic}
.viewer{position:fixed;inset:0;z-index:30;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.92);padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);touch-action:pinch-zoom;cursor:zoom-out}
.viewer img{display:block;max-width:100%;max-height:100%;object-fit:contain}
.viewer button{position:absolute;min-width:44px;min-height:44px;padding:0 12px;border:0;border-radius:22px;background:rgba(40,40,40,.72);color:#fff;font-size:22px;line-height:44px;cursor:pointer}
.viewer .vx{top:max(10px,env(safe-area-inset-top));right:max(10px,env(safe-area-inset-right))}
.viewer .vp,.viewer .vn{top:50%;margin-top:-22px}
.viewer .vp{left:max(10px,env(safe-area-inset-left))}
.viewer .vn{right:max(10px,env(safe-area-inset-right))}
.vcount{position:absolute;left:0;right:0;bottom:max(12px,env(safe-area-inset-bottom));text-align:center;color:#fff;font-size:14px;font-variant-numeric:tabular-nums;pointer-events:none}

/* live updates: shown instead of swapping the page while the owner is typing or reading */
.live-note{position:fixed;top:calc(env(safe-area-inset-top) + 10px);right:calc(env(safe-area-inset-right) + 12px);z-index:30;height:40px;min-height:0;padding:0 14px 0 11px;gap:7px;border-radius:20px;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 8px rgba(0,0,0,.28);touch-action:manipulation;-webkit-tap-highlight-color:transparent;transition:transform .08s ease,filter .08s ease}
.live-note .ntxt{font-size:14px;font-weight:600;line-height:1;white-space:nowrap}
.live-note .ic{flex:none;width:18px;height:18px;border:2.5px solid currentColor;border-top-color:transparent;border-radius:50%;position:relative}
.live-note .ic::after{content:"";position:absolute;top:-4px;right:-1px;border:4px solid transparent;border-left:5px solid currentColor;transform:rotate(-30deg)}
.live-note.press,.live-note:active{transform:scale(.86);filter:brightness(.85)}
.live-note.busy .ic{animation:spin .7s linear infinite}
.live-note.busy .ic::after{display:none}
.live-note.off{background:var(--err);color:var(--card)}
.live-note:disabled{opacity:1}
.live-note:not(.off):not(.build){width:40px;padding:0}.live-note:not(.off):not(.build) .ntxt{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
li.strip{list-style:none;border-top:1px solid var(--line);overflow:hidden;padding:0 14px}
li.row,li.strip{scroll-margin-top:calc(env(safe-area-inset-top) + 12px)}
.rows>li.strip:first-child{border-top:0}
li.strip.go{transition:height .28s ease}
.sbar{display:flex;align-items:center;gap:10px;min-height:52px;padding:6px 0}
.scheck{flex:none;width:22px;height:22px;border-radius:50%;background:var(--ok);position:relative}
.scheck::after{content:"";position:absolute;left:7.5px;top:3.5px;width:5px;height:10px;border:solid var(--card);border-width:0 2.5px 2.5px 0;transform:rotate(45deg)}
li.strip.gone .scheck{background:var(--muted)}
li.strip.gone .scheck::after{left:5px;top:5px;width:8px;height:8px;border:2.5px solid var(--card);border-top-color:transparent;border-radius:50%;transform:none}
.stoggle{flex:1;min-width:0;display:flex;flex-direction:column;align-items:flex-start;gap:1px;background:none;color:var(--fg);border:0;padding:4px 0;min-height:0;text-align:left;font-weight:600;font-size:15px}
.stitle{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sstate{font-size:13px;font-weight:500;color:var(--ok)}
li.strip.gone .sstate{color:var(--muted)}
.sbar form{flex:none}
.sbar button.secondary{position:relative;overflow:hidden;min-height:38px;padding:6px 14px;font-size:15px;border-radius:19px;isolation:isolate}
.sfill{position:absolute;inset:0;z-index:-1;background:var(--tint);transform:scaleX(0);transform-origin:left center;animation-name:sfill;animation-timing-function:linear;animation-fill-mode:forwards}
@keyframes sfill{to{transform:scaleX(1)}}
.swait button.secondary{border-color:var(--err);color:var(--err)}
.smore{padding:0 0 12px 32px;overflow-wrap:anywhere}
.smore .lbl:first-child{margin-top:4px}
.rtag{align-self:flex-start;display:inline-block;margin:3px 0 1px;padding:1px 8px;border-radius:10px;font-size:13px;font-weight:600;background:var(--tint);color:var(--accent)}
ul.strips{margin:0 0 8px}

/* floating messages (the script lifts each .banner here); swipe or close to dismiss */
#toasts{position:fixed;top:0;left:0;right:0;z-index:20;display:flex;flex-direction:column;align-items:center;gap:8px;padding:max(8px,env(safe-area-inset-top)) max(10px,env(safe-area-inset-right)) 0 max(10px,env(safe-area-inset-left));pointer-events:none}
.banner.toast{pointer-events:auto;width:100%;max-width:620px;margin:0;padding-right:4px;box-shadow:0 6px 22px rgba(0,0,0,.22);touch-action:none;transition:transform .25s ease,opacity .25s ease;flex-wrap:nowrap}
.banner.toast .btxt{flex:1 1 auto}
.toast.in,.toast.out{opacity:0;transform:translateY(-130%)}
.toast.drag{transition:none}
.tclose{flex:none;background:transparent;color:var(--muted);border:0;min-width:44px;min-height:44px;padding:0;font-size:24px;font-weight:400;line-height:1}
/* an answered question leaves in place: collapse and fade */
li.row.go{overflow:hidden;opacity:0;transition:height .3s ease,opacity .25s ease;border-top-color:transparent}
li.row.back{animation:back .4s ease}
@keyframes back{from{opacity:0}to{opacity:1}}
.sec .undo{margin-top:8px}

/* group by urgency or project, and search */
.tools{display:flex;flex-direction:column;gap:8px;margin:0 0 12px}
.tools[hidden]{display:none}
.seg{display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:3px;background:var(--soft);border:1px solid var(--line);border-radius:12px}
.seg label{position:relative;display:block}
.seg input{position:absolute;opacity:0;inset:0;width:100%;height:100%;margin:0}
.seg span{display:flex;align-items:center;justify-content:center;min-height:40px;border-radius:9px;font-size:15px;font-weight:600;color:var(--muted)}
.seg input:checked+span{background:var(--card);color:var(--fg);box-shadow:0 1px 3px rgba(0,0,0,.15)}
.seg input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
.search{position:relative}
.search input{font:inherit;font-size:17px;width:100%;min-height:46px;padding:10px 48px 10px 12px;color:var(--fg);background:var(--soft);border:1px solid var(--line);border-radius:10px;-webkit-appearance:none;appearance:none}
.search input::-webkit-search-cancel-button{-webkit-appearance:none;display:none}
.search .clear{position:absolute;right:1px;top:1px;bottom:1px;min-height:0;min-width:46px;padding:0;background:transparent;color:var(--muted);font-size:22px;font-weight:400}
.search .clear[hidden],#nomatch[hidden]{display:none}
.grp.off,.nomatch{display:none}
.pmode li[data-prio="1"] .sub::before{content:"Urgent · ";font-weight:600;color:var(--err)}
.pmode li[data-prio="2"]:not([data-fyi]) .sub::before{content:"Blocking · "}
/* urgent asks, pinned at the top (not a .banner: those become toasts) */
.urgent{border:2px solid var(--err);border-radius:14px;background:var(--err-bg);padding:4px 12px 2px;margin:6px 0 14px}
.urgent>h2{margin:8px 2px 6px;color:var(--err)}
.ustrip{list-style:none;margin:0;padding:0}
.ustrip li+li{border-top:1px solid var(--line)}
a.ulink{display:flex;flex-wrap:wrap;gap:2px 8px;align-items:baseline;min-height:44px;padding:8px 2px;color:inherit;text-decoration:none}
a.ulink .usub{flex:1 1 100%;margin:0}
.umarks{border:2px solid var(--err);border-radius:12px;background:var(--err-bg);padding:4px 12px 10px;margin:0 0 12px}
.uhead{margin:0;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.ureason{flex:none;font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--card);background:var(--err);border-radius:6px;padding:1px 7px}
.utitle{font-weight:600;line-height:1.35}
.uwhy{margin:4px 0 0;line-height:1.4}
.usub{margin:4px 0 0;font-size:14px;color:var(--muted)}
.useen{color:var(--ok);font-weight:600}
.useen .st{margin:0 5px -1px 0}
.uacts{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}
.uacts form{margin:0}
button.uack{background:var(--err);color:var(--card);min-height:44px;padding:8px 18px}
.uhint{margin:6px 2px 0;font-size:13px;color:var(--muted)}
.steps{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.step{font-size:12px;line-height:1.2;padding:3px 8px;border-radius:10px;border:1px solid var(--line);color:var(--muted)}
.step.on{background:var(--ok-bg);border-color:var(--ok);color:var(--ok);font-weight:600}
.pokebox{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:6px}
.poked{font-size:13px;color:var(--muted)}
.poke{margin:0}
.crow{display:flex;align-items:center;gap:10px;padding:8px 14px;min-height:56px}
.cname{flex:1;min-width:0;font-weight:600}
.cmach{display:block;font-weight:400;font-size:13px;color:var(--muted)}
.chat{margin:0;flex:none}
.chat button.small{min-height:40px;padding:6px 18px;font-size:15px}
.poke button.small{min-height:36px;padding:4px 14px;font-size:14px}
.answers{border:2px solid var(--ok);border-radius:14px;background:var(--ok-bg);padding:4px 12px 2px;margin:6px 0 14px}
.answers>h2{margin:8px 2px 2px;color:var(--ok)}
.answers>.hint{margin:0 2px 4px}
.answers .rows{margin:0}
.row.reply{display:block;padding:10px 2px 12px;border-top:1px solid var(--line);touch-action:pan-y;transition:transform .2s,opacity .2s}
.answers .rows>.row.reply:first-child{border-top:0;padding-top:2px}
.row.reply .prose{margin-top:4px}
.row.reply.drag{transition:none}
.rreply>summary{cursor:pointer;color:var(--accent);min-height:44px;display:flex;align-items:center;font-weight:600}
.rreply textarea{width:100%}
.due{border:2px solid var(--accent);border-radius:14px;background:var(--tint);padding:4px 12px 2px;margin:6px 0 14px}
.due>h2{margin:8px 2px 6px;color:var(--accent)}
.dcard{padding:10px 2px 12px;border-top:1px solid var(--line)}
.due>h2+.dcard{border-top:0;padding-top:2px}
.dwhen{flex:none;font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--card);background:var(--accent);border-radius:6px;padding:1px 7px}
.dtext{margin:4px 0 0;line-height:1.4}
.dchange{margin:4px 0 0;font-weight:600}
.dcard.dgone .utitle{text-decoration:line-through;opacity:.7}
.dform{margin:0}
.dsnooze input{min-height:44px}
.dcard.leaving{opacity:.4}
.dchange{margin:4px 0 0;font-weight:600}
.dcard.dgone .utitle{text-decoration:line-through;opacity:.7}
.dfirst,.dedit{margin:6px 0 0}
.dedit>summary,.dfirst>summary{cursor:pointer;color:var(--accent);min-height:44px;display:flex;align-items:center;font-weight:600}
.dfirst p{margin:4px 0 0;white-space:pre-wrap;opacity:.8}
.dedit-form label{display:block;margin:8px 0 2px}
.dedit-form textarea{width:100%;box-sizing:border-box}
.push-card{padding:12px 14px;margin:18px 0}
.push-card h2{margin:0 0 6px}
.push-card .sub{margin:0 0 10px}
.push-test{margin:8px 0 0}
.lvl{font-size:14px;line-height:1.35;color:var(--muted)}
.lvl.p1{color:var(--err)}
.lvl.p1 b{text-transform:uppercase;font-size:12px;letter-spacing:.05em}
.lvl.low{font-style:italic}
/* the meeting review card (DESIGN meeting-review section 3): Meetings rows, then /review/<id> */
:root{--warn-bg:#faf0dc}
@media (prefers-color-scheme:dark){:root{--warn-bg:#33270f}}
.grp>summary .gname{flex:none;overflow-wrap:normal}
.meetings>summary .count{margin-left:0}
.meetings>summary .gsub::before{content:"· "}
.mnext{display:inline-flex;align-items:center;min-height:44px;margin-left:60px}
.mrow .mlink{display:flex;align-items:flex-start;gap:12px;padding:12px 14px;color:var(--fg);text-decoration:none;min-height:52px}
.ring{flex:none}
.ring circle{fill:none;stroke-width:4}
.ring .rt{stroke:var(--line)}
.ring .rf{stroke:var(--ok)}
.back{margin:0}
.back a{display:inline-flex;align-items:center;min-height:44px;font-size:17px;text-decoration:none}
header.rhd{min-height:0;padding-top:0}
.rhd h1{font-size:24px;line-height:1.25;margin:2px 0 4px}
.rprogress{padding:14px;margin:12px 0}
.rcount{display:flex;justify-content:space-between;gap:10px;margin:0 0 10px;font-size:17px}
.rprog{-webkit-appearance:none;appearance:none;display:block;width:100%;height:8px;border:0;border-radius:4px;background:var(--soft);box-shadow:inset 0 0 0 1px var(--line);overflow:hidden;color:var(--ok)}
.rprog::-webkit-progress-bar{background:var(--soft);border-radius:4px;box-shadow:inset 0 0 0 1px var(--line)}
.rprog::-webkit-progress-value{background:var(--ok);border-radius:4px}
.rprog::-moz-progress-bar{background:var(--ok);border-radius:4px}
.rbadges{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 6px}
.rb{display:inline-block;padding:2px 10px;border-radius:12px;font-size:14px;font-weight:700;white-space:nowrap}
.b-checked{background:var(--ok-bg);color:var(--ok)}
.b-added{background:var(--tint);color:var(--accent)}
.b-corrected{background:var(--warn-bg);color:var(--warn)}
.b-disputed{background:var(--err-bg);color:var(--err)}
.rprogress .meta{margin:4px 0 0}
.rfilters{display:flex;gap:8px;overflow-x:auto;margin:0 -14px 12px;padding:2px 14px;scrollbar-width:none}
.rfilters::-webkit-scrollbar{display:none}
.chip{flex:none;display:inline-flex;align-items:center;min-height:44px;padding:0 16px;border:1px solid var(--line);border-radius:22px;background:var(--card);color:var(--fg);font-weight:700;text-decoration:none;white-space:nowrap}
.chip.on{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.rsec>summary{align-items:flex-start;padding:12px 14px}
.rsec>summary::after{margin-top:9px}
.rsec>summary .gname{font-size:17px;line-height:1.35}
.rsec>summary .count{white-space:nowrap;font-weight:500}
.ritem{padding:14px;scroll-margin-top:calc(env(safe-area-inset-top) + 12px)}
li.rstrip{scroll-margin-top:calc(env(safe-area-inset-top) + 12px)}
.rhead{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin:0 0 6px}
.rkind{font-size:13px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.rhead .rb{font-size:13px}
.rhead button.copy{margin:0 0 0 auto}
.fromrow .meta{flex:1;min-width:0;margin:0}
.rtext{font-size:18px;font-weight:700;line-height:1.3;margin:0 0 8px}
.rquote{margin:0 0 8px;padding:0 0 0 10px;border-left:3px solid var(--line);color:var(--muted);font-size:15px;line-height:1.45}
.rquote b{color:var(--fg)}
.rwas{margin:0 0 8px;font-size:14px;color:var(--muted)}
.rnote{margin:0 0 8px;font-size:14px;color:var(--muted)}
.rnote.err{color:var(--err)}
.rread{border:1px solid var(--line);border-radius:12px;padding:8px 12px;margin:0 0 8px}
.rread .lbl{margin:0 0 2px}
.rread p:last-child{margin:0}
.rctx>summary{display:inline-flex;align-items:center;min-height:40px;font-size:14px;font-weight:600;color:var(--accent)}
.ctx{margin:0 0 8px;padding:8px 10px;border-radius:12px;background:var(--soft);font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
.cl{display:block;padding:1px 4px;border-radius:4px}
.cl.own{background:var(--tint)}
.cw{color:var(--muted)}
.rrec{margin:4px 0 10px;font-size:15px}
.rrec b{color:var(--accent)}
.racts{margin:0 0 8px;font-size:15px}
.racts .lbl{display:inline;margin:0 6px 0 0}
button.ropt.ragent{min-height:56px;padding:10px 12px;text-align:left;font-weight:700}
.reffects{margin:8px 0 0;font-size:13px;line-height:1.4;color:var(--muted)}
.reffects p{margin:0 0 2px}
.reffects b{color:var(--fg);font-weight:600}
.ragents{display:grid;gap:8px;padding:14px;margin:0 0 12px}
.ragents form{display:grid;gap:8px}
.ragents button{width:100%}
.ragents p{margin:0}
.rbtns{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
.rbtns.n2{grid-template-columns:repeat(2,minmax(0,1fr))}
.rbtns.n1{grid-template-columns:minmax(0,1fr)}
button.ropt{background:var(--soft);color:var(--fg);border:1px solid var(--line);padding:10px 6px;min-height:52px;font-size:16px;line-height:1.2}
button.ropt.rec{border:2px solid var(--accent);background:var(--tint);color:var(--accent);padding:9px 5px}
li[data-item] button:active,li[data-item] button.rpressed{background:var(--accent);color:var(--on-accent);opacity:1}
li[data-item] button.rpressed{box-shadow:inset 0 0 0 2px currentColor}
button.rsend{padding:10px 8px;font-size:16px;line-height:1.2}
button.rsend.alt{background:var(--soft);color:var(--fg);border:1px solid var(--line)}
.rreply>summary{display:inline-flex;align-items:center;min-height:44px;margin-top:6px;color:var(--accent);font-weight:700;text-decoration:underline;text-underline-offset:3px}
.rreply textarea{margin:6px 0 8px;min-height:5em;resize:vertical}
.rreply .hint{margin:8px 0 0}
.rpick{display:grid;gap:8px;margin:10px 0 0}
.rpick[hidden]{display:none}
.rpick .lbl{margin:0}
.rperson{font:inherit;font-size:17px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--soft);color:var(--fg)}
li.rstrip .stitle b{margin-right:2px}
.rnone-row{padding:10px 14px;font-size:15px}
.rdoc{padding:12px 14px;margin:0 0 10px}
.rdock{position:fixed;left:0;right:0;bottom:0;z-index:10;display:flex;align-items:center;gap:12px;padding:10px max(14px,calc((100% - 612px)/2)) max(10px,env(safe-area-inset-bottom));background:var(--card);border-top:1px solid var(--line)}
.rleft{color:var(--muted);white-space:nowrap}
.rnext{flex:1;display:flex;align-items:center;justify-content:center;gap:6px;min-height:50px;border-radius:12px;background:var(--accent);color:var(--on-accent);font-weight:700;font-size:17px;text-decoration:none}
.rdock [hidden]{display:none}
.rnext.done{background:var(--ok-bg);color:var(--ok)}
body[data-review] main{padding-bottom:calc(96px + env(safe-area-inset-bottom))}
@media (max-width:359px){.rbtns{grid-template-columns:repeat(2,minmax(0,1fr))}.rhd h1{font-size:22px}}
@media (prefers-reduced-motion:reduce){.banner.toast,li.row.go,li.strip.go{transition:none}li.row.back{animation:none}.live-note.busy .ic{animation-duration:2s}}
"""




















































SCRIPT = """\
var MI=%d,MN=%d,MU=%d,MA=%d,B=document.body,timer=0,es=null,wait=1000,again=0,owed=false,newBuild=null,poll=0,quiet=0,back=1000,retry=0,said=null;
var LIVE=!!(window.EventSource&&window.fetch&&window.DOMParser);
var FETCH=!!(window.fetch&&window.FormData&&window.DOMParser),CHAT_MS=%d;
var CALM=!!(window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches);
function load(st,k,d){try{return JSON.parse(st.getItem(k)||'null')||d}catch(_){return d}}
function store(st,k,v){try{st.setItem(k,JSON.stringify(v))}catch(_){}}
var s=load(sessionStorage,'hq-open',{}),gone=load(sessionStorage,'hq-gone',{}),shown={},removed={};
// On a Flow page this script only serves the shared dialogs' forms: flow.js keeps that page live.
var FLOWPAGE=B.classList.contains('flowpage');
function here(){return location.pathname+location.search}
function each(sel,f,root){Array.prototype.forEach.call((root||document).querySelectorAll(sel),f)}
function setOpen(d,v){if(d.open!=v){d._auto=true;d.open=v}}
function keep(d){if(d._k)return;d._k=1;if(d.id in s)d.open=s[d.id];
d.addEventListener('toggle',function(){if(d._auto){d._auto=false;return}s[d.id]=d.open;store(sessionStorage,'hq-open',s)})}
function setup(){
var t=document.getElementById('text');
if(t){if(B.hasAttribute('data-saved'))localStorage.removeItem('hq-draft');
else if(!t.value)t.value=localStorage.getItem('hq-draft')||'';
t.addEventListener('input',function(){localStorage.setItem('hq-draft',t.value)});}
replies();
each('input[type=file][name=images]',function(i){if(i.closest('form.capture'))return;i.addEventListener('change',function(){var fs=i.files,t=0,m='';for(var k=0;k<fs.length;k++){t+=fs[k].size;if(fs[k].size>MI)m='Image '+(k+1)+' is over '+(MI>>20)+' MB.'}if(fs.length>MN)m='At most '+MN+' images.';else if(!m&&t>MU)m='Over '+(MU>>20)+' MB in all.';if(m){alert(m);i.value=''}})});
each('details[data-keep]',keep);
clearTimeout(timer);var n=parseInt(B.getAttribute('data-reload-in')||'0',10);
if(n>0&&!FLOWPAGE)timer=setTimeout(function(){if(!busy())refresh(location.pathname)},n*1000);
expire(document.querySelector('main'));
each('main .banner',toast);
each('#waiting li.qrow',function(li){li._home=li.parentNode});
each('#answers li.row',function(li){li._home=li.parentNode;swipeAway(li)});
recount();pushSetup();voiceSetup();keepStrips();review();
}
function dirty(x){if(x.type=='hidden'||x.type=='submit'||x.hasAttribute('data-ui'))return false;if(x.type=='file')return !!(x.files&&x.files.length);
if(x.type=='radio'||x.type=='checkbox')return x.checked!=x.defaultChecked;
if(x.tagName=='SELECT'){var d=0;for(var j=0;j<x.options.length;j++)if(x.options[j].defaultSelected){d=j;break}return x.selectedIndex!=d}
return x.value!=x.defaultValue}
function activeDraft(x,ignoreClosedSheet){var d=x.closest('dialog');return !x.closest('.leaving')&&
  !(ignoreClosedSheet&&d&&d.id==='fsheet'&&!d.open)}
function busy(ignoreClosedSheet){if(!ignoreClosedSheet&&window.HQSheet&&HQSheet.hasParkedDrafts())return true;var a=document.activeElement;if(a&&/^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName)&&!(a.hasAttribute('data-ui')&&a.type!='search'))return true;
// the page and every dialog (the item dialog and Add note, Chat live outside <main>, in the shell)
if(document.querySelector('main li.row:not(.leaving)>details.ask[open],dialog[open],form.sending'))return true;
var r=document.querySelectorAll('main textarea,dialog textarea');for(var i=0;i<r.length;i++)if((r[i].hasAttribute('data-reminder-text')?dirty(r[i]):r[i].value)&&activeDraft(r[i],ignoreClosedSheet))return true;
var fs=document.querySelectorAll('main input,main select,main textarea,dialog input,dialog select,dialog textarea');for(var j=0;j<fs.length;j++)if(activeDraft(fs[j],ignoreClosedSheet)&&dirty(fs[j]))return true;return false}
// ---- unsent replies: a reply typed in a question (textarea r-*) is kept in localStorage 'hq-replies' as he types,
// like the note's hq-draft, and put back (its question opened) when the page, or the item dialog, draws its question
// again. Questions live in dialogs and a meeting's items come one at a time, so a reply whose question is not drawn
// now is kept, not forgotten: it goes when sent (cleared(), inSheet) or after REPLY_DAYS untouched.
var REPLY_DAYS=7;
function replies(){var d=load(localStorage,'hq-replies',{}),k,t,x,now=Date.now();
for(k in d){x=d[k];if(typeof x=='string')x=d[k]={v:x,t:now};
if(!x||!x.v||now-(x.t||0)>REPLY_DAYS*864e5){delete d[k];continue}
t=document.getElementById(k);if(!t||t.value)continue;t.value=x.v;
for(var p=t.parentNode;p&&p!=document&&p.tagName;p=p.parentNode)if(p.tagName=='DETAILS')setOpen(p,true)}
store(localStorage,'hq-replies',d)}
function reply(t,v){var d=load(localStorage,'hq-replies',{});if(v)d[t.id]={v:v,t:Date.now()};else delete d[t.id];store(localStorage,'hq-replies',d)}
document.addEventListener('input',function(ev){var t=ev.target;if(t&&t.tagName=='TEXTAREA'&&/^r-/.test(t.id||''))reply(t,t.value)});
// The only full reload fallback. File inputs cannot survive navigation.
function reloadSafely(){
if(navigator.onLine===false){notice(true,'No connection, tap to try again');return false}
if(busy()){notice(true,'Update waiting for unsent work');return false}
location.reload();return true}
window.HQReload=reloadSafely;
function notice(on,txt){var b=document.getElementById('live-note');
if(!on){if(b)b.remove();return}
if(!b){b=document.createElement('button');b.id='live-note';b.type='button';b.className='live-note';say(b,'Updated, tap to refresh');
var ic=document.createElement('span');ic.className='ic';ic.setAttribute('aria-hidden','true');b.appendChild(ic);
b._lbl=document.createElement('span');b._lbl.className='ntxt';b._lbl.setAttribute('aria-hidden','true');b.appendChild(b._lbl);
var press=function(){b.classList.add('press')},lift=function(){b.classList.remove('press')};
b.addEventListener('touchstart',press,{passive:true});b.addEventListener('pointerdown',press);
b.addEventListener('touchend',lift);b.addEventListener('touchcancel',lift);b.addEventListener('pointerup',lift);b.addEventListener('pointercancel',lift);
b.addEventListener('click',function(){b.classList.remove('off');b.classList.add('busy');unstrip();if(newBuild){if(!reloadSafely()&&navigator.onLine!==false)later();return}
owed=false;if(FLOWPAGE&&window.HQApply){notice(false);HQApply();return}b.disabled=true;say(b,'Refreshing\\u2026');refresh(here(),true)});B.appendChild(b)}
if(newBuild&&!/^No connection/.test(txt||''))txt='New version of the portal, tap to reload';
if(txt){say(b,txt);b.disabled=false;b.classList.remove('busy');b.classList.toggle('off',/^No connection/.test(txt))}
b.classList.toggle('build',!!newBuild);b._lbl.textContent=b.classList.contains('off')?'No connection':newBuild?'New version':'Updated';
if(newBuild&&said!=newBuild){said=newBuild;announce('New version available')}}
// A polite live region (VoiceOver reads it without moving focus); filled a moment after it exists, or it is not read.
function announce(t){var r=document.getElementById('live-say');
if(!r){r=document.createElement('div');r.id='live-say';r.className='sr';r.setAttribute('role','status');r.setAttribute('aria-live','polite');B.appendChild(r)}
r.textContent='';setTimeout(function(){r.textContent=t},150)}
function say(b,t){b.setAttribute('aria-label',t);b.title=t}
function later(){clearInterval(poll);poll=0;if(!newBuild&&!owed){notice(false);return}
if(!busy(!newBuild)){if(newBuild){upThenReload();return}owed=false;refresh(here(),false,true);return}
if(newBuild)notice(true);
poll=setInterval(function(){if(!busy(!newBuild))later()},1500)}
// The auto reload for new code: never into an error page. Offline it waits for 'online'; it reloads only once
// a fetch of the page works (the server may be restarting), retrying with backoff (1 s doubling to 60 s).
function upThenReload(){clearTimeout(retry);if(navigator.onLine===false){notice(true,'No connection, tap to try again');return}
fetch(here(),{cache:'no-store',credentials:'same-origin'}).then(function(r){if(!r.ok)throw r;back=1000;if(busy())later();else reloadSafely()})
.catch(function(){retry=setTimeout(later,back);back=Math.min(back*2,60000)})}
function build(v){if(!v||v==B.getAttribute('data-build'))return;newBuild=v;later()}
window.HQBuild=build;  // Flow's stream (flow.js) hands new code here: the same wait for unsaved work
// Queue's redraw goes through HQSwap (sheet.js), as every fragment: the ticket, drafts and the rest are its
// (its 10 s timeout too: a redraw a newer one replaced never fails, nor reloads, after the newer one drew)
function refresh(url,force,own){if(!LIVE){if(force||own)reloadSafely();else notice(true);return}
var ns=null,nt=null,n=moved,held=[],was={};
function fail(){if(force)reloadSafely();else notice(true)}
function ready(h){
if(!force&&!own){if(new DOMParser().parseFromString(h,'text/html').body.getAttribute('data-version')!==B.getAttribute('data-version'))notice(true);return false}
if(busy(true)){owed=true;if(force)notice(true,'Update waiting for unsent work');else hint(h);later();return false}
var d=new DOMParser().parseFromString(h,'text/html'),nb=d.body.getAttribute('data-build');
if(!force&&B.hasAttribute('data-review')&&d.body.getAttribute('data-version')===B.getAttribute('data-version'))return false;
if(!d.querySelector('main')||nb&&B.getAttribute('data-build')&&nb!=B.getAttribute('data-build')){if(nb)build(nb);if(force)fail();return false}
ns=document.querySelector('form.capture button.sent');nt=ns&&ns.form.querySelector('.nstatus');
for(var id in strips)if(strips[id].classList.contains('open')&&inSight(strips[id]))held.push(strips[id]);
was=openSet();return true}
function drew(m,d){document.title=d.title;
if(ns){var nf=document.querySelector('form.capture');if(nf)noteSent(nf,nt&&nt.textContent)}
['data-saved','data-reload-in','data-version','data-events'].forEach(function(k){if(d.body.hasAttribute(k))B.setAttribute(k,d.body.getAttribute(k));else B.removeAttribute(k)});
notice(false);setup();reopen(was);if(n==moved&&!scrolling())held.forEach(inView);if(url!=here())history.replaceState(null,'',url)}
HQSwap({view:'main',url:url,timeout:10000,ok:ready,pick:function(d){return d.querySelector('main')},
at:{into:document.querySelector('main')},unwrap:true,done:drew,fail:fail})}
function changed(v){if(v==B.getAttribute('data-version'))return;
if(window.HQSheet)HQSheet.refill(false);refresh(here())}
// what he had open (details by id) is put back after a tap's swap and after a reload of the same page; a box
// with text in it is never shut
function openSet(){var m={};each('main details',function(x){if(x.id)m[x.id]=x.open});return m}
function reopen(m){each('main details',function(x){if(!x.id||!(x.id in m)||x.open==m[x.id])return;
if(!m[x.id]){var ts=x.querySelectorAll('textarea');for(var i=0;i<ts.length;i++)if(ts[i].value)return}setOpen(x,m[x.id])})}
document.addEventListener('hq:sheet-close',function(){if(!FLOWPAGE&&owed)later()});
// ---- what changed under him. Rows carry data-kind, data-sig (their state) and data-say. While he
// is busy the banner names a change only when he can see it (a row in an open group, a new question
// in an open group, the question he is reading closed elsewhere) or it is a new urgent question;
// anything else waits quietly for the swap once he is not busy, as does new code.
function seen(x){for(var d=x;d&&d!=document&&d.tagName;d=d.parentNode){if(d.hidden)return false;if(d.tagName=='DETAILS'&&d!=x&&!d.open)return false}return true}
function rowsOf(root){var r={};each('[data-sig]',function(x){var g=x.parentNode;while(g&&g.tagName&&!(g.tagName=='DETAILS'&&g.id))g=g.parentNode;
r[x.id]={kind:x.getAttribute('data-kind'),sig:x.getAttribute('data-sig'),say:x.getAttribute('data-say')||'',urgent:x.hasAttribute('data-urgent'),
group:g&&g.id?g.id:'',seen:seen(x),reading:!!(window.HQSheet&&x.querySelector('a[data-sheet]')&&x.querySelector('a[data-sheet]').getAttribute('data-sheet')===HQSheet.current())}},root);return r}
function whatChanged(a,b,open){var out=[],id;
for(id in b){var o=a[id],n=b[id];if(!o){if(n.kind=='reply'||n.kind=='ask'&&(n.urgent||open(n)))out.push(['new',n])}
else if(o.sig!=n.sig&&o.seen)out.push(['changed',n])}
for(id in a)if(!(id in b)&&a[id].reading)out.push(['gone',a[id]]);return out}
var SAY={'new':{ask:'New question',reply:'New reply'},changed:{ask:'Question changed'},gone:{ask:'Closed elsewhere',reply:'Gone'}};
function sayOf(c){var p=(SAY[c[0]]||{})[c[1].kind];return p?p+': '+c[1].say:c[1].say}
function label(list){return list.length?sayOf(list[0])+(list.length>1?' (and '+(list.length-1)+' more)':'')+' \u00b7 tap to show':''}
function openNow(n){var id=n.group;
var g=id&&document.getElementById(id);return !!g&&g.open&&seen(g)}
function hint(h){if(Date.now()<quiet)return;var d=new DOMParser().parseFromString(h,'text/html'),m=d.querySelector('main');if(!m)return;
var t=label(whatChanged(rowsOf(document.querySelector('main')),rowsOf(m),openNow));if(t)notice(true,t)}
function connect(){var u=B.getAttribute('data-events');if(FLOWPAGE||!LIVE||!u||es)return;clearTimeout(again);
es=new EventSource(u);es.addEventListener('open',function(){wait=1000});
es.addEventListener('changed',function(m){changed(m.data)});
es.addEventListener('build',function(m){build(m.data)});
es.addEventListener('error',function(){if(es&&es.readyState==2){es.close();es=null;
if(document.visibilityState!='hidden')again=setTimeout(connect,wait);wait=Math.min(wait*2,60000)}})}
function disconnect(){clearTimeout(again);if(es){es.close();es=null}}
// ---- image viewer: openImages(urls,i) shows urls[i] full screen over the page (on <body>,
// outside <main>). Tap, a swipe up or down, or Escape closes it; with more than one image a
// swipe left or right or the arrow keys move between them. Reusable for any list of URLs.
function shut(){var v=document.getElementById('viewer');if(v)v.remove()}
function openImages(urls,i){shut();if(!urls||!urls.length)return;
var v=document.createElement('div'),im=document.createElement('img'),n=document.createElement('span'),x0=null,y0=null;
v.id='viewer';v.className='viewer';v.setAttribute('role','dialog');v.setAttribute('aria-label','Image, tap to close');
im.alt='';v.appendChild(im);if(urls.length>1){n.className='vcount';v.appendChild(n)}
function go(k){i=(k+urls.length)%%urls.length;im.src=urls[i];n.textContent=(i+1)+' / '+urls.length}
v._step=function(d){if(urls.length>1)go(i+d)};go(Math.max(0,Math.min(urls.length-1,i|0)));
v.addEventListener('click',function(ev){if(ev.target.tagName!='BUTTON')shut()});
function btn(c,t,l,f){var b=document.createElement('button');b.type='button';b.className=c;b.textContent=t;b.setAttribute('aria-label',l);
b.addEventListener('click',f);v.appendChild(b);return b}
if(urls.length>1){btn('vp','\\u2039','Previous image',function(){v._step(-1)});btn('vn','\\u203a','Next image',function(){v._step(1)})}
var x=btn('vx','\\u2715','Close',shut);
v.addEventListener('touchstart',function(ev){var t=ev.touches[0];if(ev.touches.length==1){x0=t.clientX;y0=t.clientY}else x0=y0=null},{passive:true});
v.addEventListener('touchend',function(ev){if(y0===null)return;var t=ev.changedTouches[0],dx=t.clientX-x0,dy=t.clientY-y0;x0=y0=null;
if(Math.abs(dy)>60&&Math.abs(dy)>Math.abs(dx))shut();else if(urls.length>1&&Math.abs(dx)>60){v._step(dx<0?1:-1)}});
(window.HQLayer?HQLayer():B).appendChild(v);x.focus()}
document.addEventListener('click',function(ev){var a=ev.target.closest&&ev.target.closest('.thumbs a');if(!a)return;ev.preventDefault();
var all=Array.prototype.slice.call(a.parentNode.querySelectorAll('a'));openImages(all.map(function(x){return x.getAttribute('href')}),all.indexOf(a))});
document.addEventListener('keydown',function(ev){var v=document.getElementById('viewer');if(!v)return;
if(ev.key=='Escape')shut();else if(ev.key=='ArrowRight'||ev.key=='ArrowLeft')v._step(ev.key=='ArrowRight'?1:-1)});
// ---- documents: a Markdown chip is a plain link to its page (/doc/<name>); its Close is the browser's
// Back (sheet.js, data-back), which returns to the item, its dialog reopened from the address, in its place.
// ---- copy: the question's button puts its data-copy on the clipboard (navigator.clipboard, else a
// selected textarea and execCommand, which the iPhone's home-screen app may need) and says Copied for 1.5 s.
function legacyCopy(t){var a=document.createElement('textarea'),ok=false;a.value=t;a.setAttribute('readonly','');a.className='copysrc';
B.appendChild(a);a.select();try{a.setSelectionRange(0,t.length)}catch(_){}try{ok=document.execCommand('copy')}catch(_){}a.remove();return ok}
function copyText(t){if(navigator.clipboard&&navigator.clipboard.writeText&&window.isSecureContext!==false)
return navigator.clipboard.writeText(t).catch(function(){if(!legacyCopy(t))throw 0});
return legacyCopy(t)?Promise.resolve():Promise.reject(0)}
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('button.copy');if(!b)return;ev.preventDefault();
var l=b.querySelector('.ctxt');function say(c,t){clearTimeout(b._t);b.classList.remove('done','fail');b.classList.add(c);if(l)l.textContent=t;
b._t=setTimeout(function(){b.classList.remove(c);if(l)l.textContent=''},1500)}
copyText(b.getAttribute('data-copy')||'').then(function(){say('done','Copied')},function(){say('fail','Not copied')})});
// ---- toasts
function stack(){var t=document.getElementById('toasts');if(!t){t=document.createElement('div');t.id='toasts';B.appendChild(t)}return t}
function fromHTML(h){var d=new DOMParser().parseFromString('<!doctype html><body>'+h,'text/html');return d.body.firstElementChild}
function errBanner(msg){var b=document.createElement('div'),p=document.createElement('p');b.className='banner err';b.setAttribute('role','alert');p.className='btxt';p.textContent=msg;b.appendChild(p);return b}
function expire(root){if(!root)return;each('form.undo[data-left]',function(f){var n=parseInt(f.getAttribute('data-left'),10);f.removeAttribute('data-left');
setTimeout(function(){var bn=f.closest('.banner');f.remove();if(bn)each('.bsub',function(x){x.remove()},bn)},Math.max(0,n)*1000)},root)}
function toast(b){if(!b)return;var k=b.getAttribute('data-toast')||'';
if(k&&(gone[k]||shown[k])){b.remove();return}
if(k)shown[k]=b;b.classList.add('toast');if(!CALM)b.classList.add('in');
var x=document.createElement('button');x.type='button';x.className='tclose';x.setAttribute('aria-label','Close');x.textContent='\\u00d7';
x.addEventListener('click',function(){drop(b,0)});b.appendChild(x);
stack().appendChild(b);expire(b);
var hold=function(){clearTimeout(b._h);b._h=0};
if(!b.classList.contains('err'))b._h=setTimeout(function(){drop(b,0)},b.querySelector('form.undo')?9000:5000);
b.addEventListener('focusin',hold);b.addEventListener('mouseenter',hold);swipe(b,hold);
if(!CALM)requestAnimationFrame(function(){requestAnimationFrame(function(){b.classList.remove('in')})})}
function drop(b,dx){clearTimeout(b._h);var k=b.getAttribute('data-toast');
if(k){gone[k]=1;if(shown[k]==b)delete shown[k];store(sessionStorage,'hq-gone',gone)}
if(CALM||!b.parentNode){b.remove();return}
b.classList.add('out');b.style.transform=dx?'translateX('+(dx>0?110:-110)+'vw)':'';setTimeout(function(){b.remove()},300)}
function swipe(b,hold){var x0=null,y0=0,dx=0,dy=0;
function reset(){x0=null;b.classList.remove('drag');b.style.opacity='';b.style.transform=''}
b.addEventListener('touchstart',function(ev){hold();if(ev.touches.length!=1)return;x0=ev.touches[0].clientX;y0=ev.touches[0].clientY;dx=dy=0;b.classList.add('drag')},{passive:true});
b.addEventListener('touchmove',function(ev){if(x0===null)return;dx=ev.touches[0].clientX-x0;dy=ev.touches[0].clientY-y0;
if(Math.abs(dx)>Math.abs(dy)){b.style.transform='translateX('+dx+'px)';b.style.opacity=String(Math.max(.2,1-Math.abs(dx)/320))}else if(dy<0)b.style.transform='translateY('+dy+'px)'},{passive:true});
b.addEventListener('touchend',function(){if(x0===null)return;var h=Math.abs(dx)>Math.abs(dy);b.classList.remove('drag');x0=null;b.style.opacity='';
if(h&&Math.abs(dx)>70)drop(b,dx);else if(!h&&dy<-30){b.style.transform='';drop(b,0)}else b.style.transform=''});
b.addEventListener('touchcancel',reset)}
// ---- posting with fetch
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('button');if(b&&b.form&&b.type=='submit')b.form._by=b},true);
document.addEventListener('submit',function(ev){var f=ev.target,act=f.getAttribute('action')||'';
if(f._sending||f._stale||f.closest('li.ritem[data-saving],li.rstrip[data-saving]')){ev.preventDefault();return}
var v=act=='/note'&&document.getElementById('f-voice'),file=v&&v.files[0];
if(file&&file.size>MA){ev.preventDefault();noteErr(f,voiceLimit());return}
if(!FETCH||!/^\\/(answer|note|undo|retract|ack|lower|reminder|poke|push\\/test|chat)$/.test(act)){setTimeout(function(){each('button',function(b){b.disabled=true},f)},0);return}
ev.preventDefault();send(f,act,ev.submitter||f._by)});
function send(f,act,by){var row=f.closest('li.ritem,li.rstrip');if(f._stale||row&&row.hasAttribute('data-saving'))return;
var fd=new FormData(f);f._by=null;
if(by&&by.name)fd.append(by.name,by.value);
if(row&&(act==='/answer'||act==='/undo'||act==='/retract'))reviewPending(row,f,act,by);
var body=/^\\/(undo|retract|ack|lower|reminder|poke|push\\/test|chat)$/.test(act)||f.classList.contains('ranswer')?new URLSearchParams(fd):fd;
f._sending=true;f.classList.add('sending');each('button',function(b){b.disabled=true},f);
// Chat waits on desk and Telegram: a time limit, so a backend that never answers costs one toast (d33177).
var ctl=act=='/chat'&&window.AbortController?new AbortController():null,late=false,
tm=act=='/chat'?setTimeout(function(){late=true;if(ctl)ctl.abort();done(f,act,{ok:false,error:chatLate(f)})},CHAT_MS):0;
if(act=='/chat')chatLabel(f,'Opening\\u2026');
fetch(act,{method:'POST',body:body,credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'},signal:ctl?ctl.signal:undefined}).then(function(r){
var ct=r.headers.get('Content-Type')||'';
if(ct.indexOf('application/json')>=0)return r.json().then(function(j){if(r.status===409)j.conflict=true;return j});
return r.text().then(function(t){return {ok:false,error:(t||'').trim()||('Not sent (error '+r.status+').')}})
}).catch(function(){return {ok:false,error:'Not sent: no connection. Try again.'}}).then(function(j){clearTimeout(tm);if(!late)done(f,act,j)})}
function chatLabel(f,t){var b=f.querySelector('button');if(b)b.textContent=t}
function chatLate(f){var n=f.closest('li');n=n&&n.querySelector('.cname');n=n&&n.firstChild?n.firstChild.textContent:'The desk';
return n+': Telegram did not answer in time. Try again.'}
function askWrite(act){return act==='/answer'||act==='/ack'||act==='/lower'}
function done(f,act,j){f._sending=false;f.classList.remove('sending');
var dialog=f.closest('#fsheet'),page=f.closest('.sheetpage'),region=dialog||page;
var row=f.closest('li.ritem,li.rstrip');if(row&&row.hasAttribute('data-saving'))reviewSettled(row);

if(j&&j.conflict&&askWrite(act)&&region&&window.HQSheet){
  each('form',function(old){if(!askWrite(old.getAttribute('action')))return;
    old._stale=true;each('button',function(b){b.disabled=true},old)},region);
  if(dialog)HQSheet.refill(true);else HQSheet.page()
}else if(!f._stale)each('button',function(b){b.disabled=false},f);
if(act=='/chat')chatLabel(f,'Chat');
if(!j||!j.ok){if(act=='/note'&&f.classList.contains('capture')){noteBack(f);noteErr(f,(j&&j.error)||'Something went wrong.');return}
if(dialog){var er=f.querySelector('.ierr');if(!er){er=document.createElement('p');er.className='ierr';er.setAttribute('role','alert');f.appendChild(er)}
er.textContent=(j&&j.error)||'Something went wrong.';er.hidden=false;return}
toast(j&&j.toast?fromHTML(j.toast):errBanner((j&&j.error)||'Something went wrong.'));return}
quiet=Date.now()+4000;
if(B.hasAttribute('data-review')&&row){if(j.review_row)reviewed(f,j,row);else refresh(here(),true);return}
if(dialog&&DIALOG_POSTS.test(act)){inSheet(f,act,j);return}
if(page&&DIALOG_POSTS.test(act)){sent(f);if(window.HQSheet)receipt(HQSheet.page(),page);return}  // the item's own page
if(act=='/answer'){if(j.strip)shrink(f.closest('li.row'),j);else leave(f.closest('li.row'),j.id)}
else if(act=='/note'&&!f.classList.contains('capture')){var sd=document.createElement('span');sd.className='poked';sd.textContent='Sent to the desk as a note';f.parentNode.replaceChild(sd,f)}
else if(act=='/note'){cleared(f,j.token);noteSent(f,j.status)}
else if(act=='/undo'){if(strips[j.id])j.toast=null;undone(j)}
else if(act=='/retract'){if(j.kind=='undone')undone(j);else retracted(f,j)}
else if(act=='/ack')acked(f);
else if(act=='/lower')lowered(f,j.id);
else if(act=='/reminder'){if(j.kind=='reminder_edit')edited(f,j);else tapped(f)}
else if(act=='/poke'){var sp=document.createElement('span');sp.className='poked';sp.textContent='Poked just now \\u00b7 sending';f.parentNode.replaceChild(sp,f)}
else if(act=='/push/test'){var k=f.querySelector('input[name=token]');if(k&&j.token)k.value=j.token}
else if(act=='/chat'&&/^https:\\/\\/t\\.me\\/[A-Za-z0-9_\\/]+$/.test(j.url||'')){location.href=j.url;return}
if(j.toast)toast(fromHTML(j.toast));
if(owed||newBuild)later()}
// Answered (or undone, or taken back) in the item dialog: the dialog shows the server's state of the item
// (his receipt with Undo, or the question again), and the list under it follows.
// The form just sent is emptied first: the redraw keeps every other draft in the dialog (sheet.js), never what was sent.
function sent(f){each('textarea',function(t){t.value='';reply(t,'')},f);each('input[type=file]',function(x){x.value=''},f)}
function inSheet(f,act,j){var it=f.closest('.item'),ref=it&&it.getAttribute('data-item');sent(f);
if(act=='/answer'){var a=ref&&document.querySelector('main li.qrow a[data-sheet="ask='+ref+'"]');if(a)shrink(a.closest('li'),j)}
if(window.HQSheet)receipt(HQSheet.refill(true),document.getElementById('fsheet'));if(FLOWPAGE){if(window.HQApply){notice(false);HQApply()}return}if(act!='/answer'||f.classList.contains('ranswer'))refresh(here(),false,true);if(owed||newBuild)later()}
// His receipt (the Answered strip with Undo) after a post from the item dialog or the item's own page. The redraw keeps
// the scroll, so answered from the buttons under a long question the strip would sit above the frame: the dialog's
// body scrolls it to 12 px under its top, the item's page goes through inView. A strip in view does not move, and
// nothing moves if he has touched, wheeled or typed since the post came back.
function receipt(p,region){var n=moved;if(!p||!p.then||!region)return;p.then(function(){if(n!=moved||scrolling())return;
var st=region.querySelector('li.strip');if(!st||!st.getBoundingClientRect().height)return;var box=st.closest('.fs-body');if(!box){inView(st);return}
var top=st.getBoundingClientRect().top-box.getBoundingClientRect().top;if(top>=0)return;
var y=Math.max(0,box.scrollTop+top-12);if(box.scrollTo)box.scrollTo({top:y,behavior:CALM?'auto':'smooth'});else box.scrollTop=y})}
function leave(li,id){if(!li)return;var a=document.activeElement;if(a&&li.contains(a))a.blur();removed[id]=li;li.classList.add('leaving');recount();
var end=function(){if(li.classList.contains('leaving')){li.remove();li.classList.remove('go');li.style.height=''}};
if(CALM){end();return}
li.style.height=li.offsetHeight+'px';void li.offsetHeight;li.classList.add('go');li.style.height='0px';setTimeout(end,380)}
// ---- the answer strip (owner, portal batch 3): an answered question shrinks where it was into a
// strip (green check, title, Undo filling left to right over the undo window), then Undo becomes
// "Wait, no" (posts /retract) and stays until he refreshes (the refresh icon, or a reload): live
// swaps put each strip back where it was, and its state follows the answer's row under "Answered
// recently". When the restored ask shows again in the list, its strip goes. A tap shows the
// question and his answer.
var strips={};
function shrink(li,j){var st=fromHTML(j.strip);if(!li||!st){leave(li,j.id);return}
var a=document.activeElement;if(a&&li.contains(a))a.blur();
var h=li.offsetHeight,prev=li.previousElementSibling,g=li.closest('details[id]');
st._prev=prev&&prev.id||'';st._grp=g&&g.id||'';st._list=li.parentNode;
removed[j.id]=li;li.parentNode.replaceChild(st,li);strips[j.id]=st;stripSetup(st);recount();
gone['a'+j.id]=1;store(sessionStorage,'hq-gone',gone);  // the strip says it: no "Answered" message after a live swap
if(CALM){inView(st);return}var to=st.offsetHeight,n=moved;st.style.height=h+'px';void st.offsetHeight;st.classList.add('go');st.style.height=to+'px';
setTimeout(function(){st.classList.remove('go');st.style.height='';if(n==moved)inView(st)},320)}
// After a row changes height (answered into a strip, Undo, "Wait, no", a strip opened or closed) its top stays
// in view: pushed above the viewport or under the status band, it scrolls to just below the band; anywhere lower
// (below the frame too) it stays put. A live swap does it only for an open strip that was in view before the swap
// (held in refresh): one he scrolled away from stays where he left it, and none moves if he touched, wheeled or
// pressed a key since the swap's fetch began (n, moved then), or is scrolling now (scrolling(): a finger down, or
// his scroll in the last 300 ms, the momentum of a fling or a wheel; his means a scroll while a finger is down or
// chained to one of his within 300 ms, never ours, so a page shortening under a still page does not count). The fingers
// down are the touches of his last touch event. Its touchmove/touchend/touchcancel go to the node the touch began on, and
// a swap may have detached that node from the page, so window never sees them: each touchstart's target gets the
// listeners too. A still finger sends no touch event, so silence is not a lift: a lost touchend is recovered only
// from what is sure, a touch pointerup (one finger fewer), the page hidden or left, the next touch event's touches,
// or 10 s with no touch event at all. Not a pointercancel: the browser sends it when it takes over a pan, the
// finger still down. The band is the row's scroll-margin-top
// (env(safe-area-inset-top) plus 12 px, from the CSS) less those 12 px. A row not drawn (in a closed group,
// filtered out) is left alone. A touch, wheel or key during the 320 ms collapse cancels it (moved counts them):
// he has moved on; so does a touchmove or pointerdown. Plain scroll events don't count: the page shortening under him fires them too. One that comes
// while our smooth scroll runs (ours, set for its longest run) stops it where it is, once: his own scroll that
// follows is his, and a page left still by ours has nothing to stop. A wheel stops it where the wheel takes the
// page (the stop would otherwise swallow that wheel's distance).
var moved=0,ours=false,oursT,down=0,downAt=0,his=-1e9;['touchstart','pointerdown','wheel','keydown'].forEach(function(t){addEventListener(t,function(ev){moved++;
if(t=='touchstart')touched(ev);if(t=='wheel')his=Date.now();stop(t=='wheel'?wheelPx(ev):0)},{passive:true,capture:true})});
['touchmove','touchend','touchcancel'].forEach(function(t){addEventListener(t,touched,{passive:true,capture:true})});
function stop(px){if(ours){clearTimeout(oursT);ours=false;window.scrollTo({top:scrollY+px,behavior:'auto'})}}
function touched(ev){down=ev.touches?ev.touches.length:0;downAt=Date.now();var x=ev.target;if(ev.type=='touchmove'){moved++;stop(0)}
if(ev.type=='touchstart'&&x&&x!=window&&x.addEventListener)['touchmove','touchend','touchcancel'].forEach(function(t){x.addEventListener(t,touched,{passive:true})})}
addEventListener('pointerup',function(ev){if(ev.pointerType=='touch')down=Math.max(0,down-1)},{passive:true,capture:true});
addEventListener('pagehide',function(){down=0});document.addEventListener('visibilitychange',function(){if(document.visibilityState=='hidden')down=0});
function fingers(){return down>0&&Date.now()-downAt<10000}
addEventListener('scroll',function(){if(!ours&&(fingers()||Date.now()-his<300))his=Date.now()},{passive:true});
function wheelPx(ev){return ev.deltaY*(ev.deltaMode==1?40:ev.deltaMode==2?innerHeight:1)}
function scrolling(){return fingers()||Date.now()-his<300}
function band(x){return(parseFloat(getComputedStyle(x).scrollMarginTop)||12)-12}
function inSight(x){var r=x.getBoundingClientRect();return!!r.height&&r.top>=band(x)&&r.top<innerHeight}
function inView(x){if(!x||!document.contains(x))return;var r=x.getBoundingClientRect(),m=band(x)+12;
if(!r.height||r.top>=m-12)return;window.scrollTo({top:Math.max(0,scrollY+r.top-m),behavior:CALM?'auto':'smooth'});
if(!CALM){clearTimeout(oursT);ours=true;oursT=setTimeout(function(){ours=false},1500)}}
function stripSetup(st){if(st._s)return;st._s=1;var more=st.querySelector('.smore'),tg=st.querySelector('.stoggle');
var flip=function(ev){if(ev.target.closest&&ev.target.closest('form'))return;var open=!!more.hidden;more.hidden=!open;st.classList.toggle('open',open);if(tg)tg.setAttribute('aria-expanded',String(open));inView(st)};
st.querySelector('.sbar').addEventListener('click',flip);
var left=Math.max(0,parseInt(st.getAttribute('data-left-ms')||'0',10));st._end=Date.now()+left;fill(st);
st._t=setTimeout(function(){waitNo(st)},left)}
// The Undo button fills left to right over the window: set from here (the CSP refuses style attributes),
// and again whenever a swap moves the strip, which restarts its animation.
function fill(st){var f=st.querySelector('.sfill');if(!f)return;var all=parseInt(st.getAttribute('data-undo-ms')||'0',10)||1;
f.style.animationDuration=all+'ms';f.style.animationDelay=-Math.min(all,all-(st._end-Date.now()))+'ms'}
function waitNo(st){var u=st.querySelector('form.sundo'),w=st.querySelector('form.swait');if(u&&u._sending)return;
if(u)u.remove();if(w&&!st.classList.contains('gone'))w.hidden=false;st.classList.add('waitno')}
function sstate(st,t){var x=st.querySelector('.sstate');if(x)x.textContent=t}
var RSTATE={retracting:'Wait, no sent \\u00b7 restoring',restored:'Restored',not_restored:'Wait, no sent \\u00b7 not restored'};
function retracted(f,j){var st=f.closest('li.strip');if(!st)return;f.remove();st.classList.add('gone');sstate(st,RSTATE.retracting);inView(st)}
function keepStrips(){var m=document.querySelector('main');for(var id in strips){var st=strips[id];
if(document.getElementById(st.getAttribute('data-ask-row'))){clearTimeout(st._t);st.remove();delete strips[id];delete removed[id];continue}
var p=st._prev&&document.getElementById(st._prev),g=st._grp&&document.getElementById(st._grp),ul=g&&g.querySelector('ul');
if(p&&p.parentNode)p.parentNode.insertBefore(st,p.nextSibling);else if(ul)ul.insertBefore(st,ul.firstChild);else home(m).appendChild(st);
fill(st);
var r=document.getElementById(st.getAttribute('data-row')),s=r&&r.getAttribute('data-state');if(RSTATE[s]){st.classList.add('gone');sstate(st,RSTATE[s]);var w=st.querySelector('form.swait');if(w)w.remove()}}}
function home(m){var u=document.getElementById('strips');if(u)return u;u=document.createElement('ul');u.id='strips';u.className='rows strips';
var w=document.getElementById('waiting'),h=w&&w.querySelector('h2');if(h)w.insertBefore(u,h.nextSibling);else m.insertBefore(u,m.firstChild);return u}
function unstrip(){for(var id in strips){clearTimeout(strips[id]._t);strips[id].remove();delete removed[id]}strips={}}
function acked(f){var s=document.createElement('span');s.className='useen';s.textContent='Acknowledged; no more re-sends';f.parentNode.replaceChild(s,f)}
function lowered(f,id){var m=f.closest('.umarks');if(m)m.hidden=true}
function edited(f,j){var c=f.closest('.dcard');if(!c)return;
if(!j.card){tapped(f);return}
sent(f);
var p=j.panel&&c.closest('#reminders'),target=p||c,open=p&&p.open;
HQSwap({view:'reminder:'+target.id,get:function(){return {text:p?j.panel:j.card}},at:{over:target},
pick:function(d){return d.body.firstElementChild},fail:function(){refresh(here(),true)},
done:function(n){if(p){n.open=open;keep(n)}}})}
function tapped(f){var c=f.closest('.dcard');if(!c)return;c.classList.add('leaving');
setTimeout(function(){c.hidden=true;var sec=c.closest('section');if(!sec)return;
var n=sec.querySelectorAll('.dcard:not([hidden])').length,k=sec.querySelector('h2 .count');if(k)k.textContent=n;if(!n)sec.hidden=true},CALM?0:300)}
function opener(a){var li=document.getElementById((a.getAttribute('href')||'').slice(1));if(!li)return false;
var k=li.querySelector('a[data-sheet]');if(k&&window.HQSheet){HQSheet.open(k.getAttribute('data-sheet'),k,a.hasAttribute('data-hash'));return true}
for(var d=li.parentNode;d&&d!=document;d=d.parentNode)if(d.tagName=='DETAILS')setOpen(d,true);
var x=li.querySelector('details.ask');if(x)x.open=true;li.scrollIntoView({block:'start',behavior:CALM?'auto':'smooth'});return true}
function hashed(){var h=location.hash,msg=document.getElementById('ask-not-open');if(msg)msg.hidden=true;
if(!/^#a[0-9a-f]{10}$/.test(h))return;
var a=document.createElement('a');a.setAttribute('href',h);a.setAttribute('data-hash','');
if(!opener(a)&&msg){msg.hidden=false;msg.scrollIntoView({block:'nearest'})}}
// every Undo drawn in the item dialog or on the item's own page ends with its window (DIALOG_ACTIONS): a mark's
// (form.undo[data-left]) is removed, an answer's or a meeting item's strip (data-left-ms) turns to Wait, no
function timers(root){if(!root)return;expire(root);each('li.strip',stripSetup,root)}
document.addEventListener('hq:sheet',function(){replies();timers(document.getElementById('fsheet'));timers(document.querySelector('.sheetpage'))});
if(document.querySelector('.sheetpage'))timers(document.querySelector('.sheetpage'));
window.addEventListener('hashchange',hashed);hashed();
function undone(j){['a','k','l'].forEach(function(p){var t=shown[p+j.id];if(t)drop(t,0)});var li=removed[j.id];delete removed[j.id];
var st=strips[j.id];delete strips[j.id];if(st)clearTimeout(st._t);
var there=st&&st.parentNode&&document.contains(st);
if(!li||!there&&(!li._home||!document.contains(li._home))){if(st)st.remove();refresh(here(),false,true);return}
li.classList.remove('leaving','go');li.style.height='';if(there)st.parentNode.replaceChild(li,st);else li._home.appendChild(li);
var k=li.querySelector('input[name=token]');if(k&&j.token)k.value=j.token;
each('button',function(b){b.disabled=false},li);recount();inView(li);
if(!CALM){li.classList.add('back');setTimeout(function(){li.classList.remove('back')},400)}}
function cleared(f,tk){f.reset();var t=f.querySelector('textarea');if(t){t.value='';t.defaultValue=''}
each('input[type=date]',function(x){x.value='';x.defaultValue=''},f);
var k=f.querySelector('input[name=token]');if(k&&tk)k.value=tk;
try{localStorage.removeItem('hq-draft')}catch(_){}var m=f.querySelector('details.more');if(m)m.open=false;
if(t&&/^r-/.test(t.id||''))reply(t,'');
var a=document.activeElement;if(a&&f.contains(a))a.blur()}
// ---- the meeting review card (README "The meeting review card"): each tap, Undo or Wait, no swaps in the card
// as the server now shows it (an item folds to its strip, or opens again); filters, Next undecided and the
// Someone else picker. Items decided in this visit stay in the Undecided filter (Undo, then Wait, no) until he leaves.
var RF='',rjust={};
function review(){var m=document.querySelector('main');if(!m||!B.hasAttribute('data-review'))return;
each('li.rstrip',function(st){if(rjust[st.getAttribute('data-item')])st.classList.add('just');stripSetup(st)},m);
var on=m.querySelector('.chip.on');rfilter(RF||(on?on.getAttribute('data-f'):'undecided'))}
function rshown(f,li){var st=li.getAttribute('data-state');return f=='all'||f=='undecided'&&(st=='open'||li.classList.contains('just'))||
f=='disputed'&&li.getAttribute('data-badge')=='disputed'||f=='yours'&&li.hasAttribute('data-yours')}
function rfilter(f){var m=document.querySelector('main');if(!m.querySelector('.chip[data-f="'+f+'"]'))f='undecided';
each('.rfilters .chip',function(c){var on=c.getAttribute('data-f')==f;c.classList.toggle('on',on);if(on)c.setAttribute('aria-current','true');else c.removeAttribute('aria-current')},m);
each('details.rsec:not(.rnone)',function(sec){var any=false;each('li[data-item]',function(li){var ok=rshown(f,li);li.hidden=!ok;if(ok)any=true},sec);sec.hidden=!any},m)}
function reviewPending(row,f,act,by){
row.setAttribute('data-saving','');var b=by||f.querySelector('button');
if(b){b.classList.add('rpressed');b.setAttribute('aria-busy','true')}
if(act==='/answer'&&row.dataset.state==='open'&&b&&b.hasAttribute('data-decides'))
row.dataset.pendingState='decided';
else if(act!=='/answer'&&f.matches('.sundo,.swait'))row.dataset.pendingState='open';
reviewProgress()}
function reviewSettled(row){row.removeAttribute('data-saving');delete row.dataset.pendingState;
each('.rpressed',function(b){b.classList.remove('rpressed');b.removeAttribute('aria-busy')},row);reviewProgress()}
function reviewProgress(){
if(!B.hasAttribute('data-review'))return;
var rows=document.querySelectorAll('main li.ritem,main li.rstrip'),left=0;
each('main .rsec:not(.rnone)',function(sec){
var n=sec.querySelectorAll('li[data-state="open"]:not([data-pending-state]),li[data-pending-state="open"]').length;left+=n;
var c=sec.querySelector('summary .count');c.textContent=n?n+' left':'done';c.dataset.left=n});
var count=document.querySelector('.rprogress .rcount'),p=document.querySelector('.rprog');if(!count||!p)return;
var done=rows.length-left;count.querySelector('b').textContent=done+' of '+rows.length+' decided';
count.querySelector('span').textContent=left+' left';p.value=done;
var c=document.querySelector('.rfilters [data-f="undecided"]');if(c)c.textContent='Undecided '+left;
var dock=document.querySelector('.rdock'),link=dock.querySelector('[data-next]');
dock.querySelector('.rleft').textContent=left+' left';
var next=document.querySelector('main li:is([data-state="open"]:not([data-pending-state]),[data-pending-state="open"])');
if(next)link.href='#'+next.id;
link.hidden=!next;dock.querySelector('.rnext.done').hidden=!!next
}
function reviewed(f,j,row){
if(j.review_version)B.setAttribute('data-version',j.review_version);
if(j.id){gone['a'+j.id]=1;store(sessionStorage,'hq-gone',gone)}
sent(f);
var open=row.querySelector('.rreply[open]'),ctx=row.querySelector('.rctx[open]');
HQSwap({view:'review:'+row.id,get:function(){return {text:j.review_row}},at:{over:row},
pick:function(d){return d.body.firstElementChild},fail:function(){refresh(here(),true)},
done:function(next){
if(open&&next.querySelector('.rreply')&&next.dataset.state==='open')next.querySelector('.rreply').open=true;
if(ctx&&next.querySelector('.rctx'))next.querySelector('.rctx').open=true;
if(next.dataset.state!=='open'){rjust[next.dataset.item]=1;next.classList.add('just');stripSetup(next)}
each('details[data-keep]',keep,next);expire(next);
reviewProgress();var chip=document.querySelector('.rfilters .chip.on');if(chip)rfilter(chip.dataset.f)
}})
}
document.addEventListener('click',function(ev){var t=ev.target,c=t.closest&&t.closest('.rfilters .chip');
if(c){ev.preventDefault();RF=c.getAttribute('data-f');rfilter(RF);return}
var a=t.closest&&t.closest('a[data-next]');if(a){ev.preventDefault();nextOpen();return}
var p=t.closest&&t.closest('button[data-pick]');if(p){var x=p.form.querySelector('textarea');if(x&&x.value.trim())return;
ev.preventDefault();var k=p.form.querySelector('.rpick');if(k){k.hidden=false;k.querySelector('select').focus()}return}
var s=t.closest&&t.closest('button.rpicked');if(s){var w=s.closest('.rpick'),sel=w.querySelector('select'),nm=w.querySelector('.rperson'),
v=sel.value=='person'?(nm.value.trim()?'person: '+nm.value.trim():''):sel.value;if(!v){(sel.value=='person'?nm:sel).focus();return}
var fm=s.form,ta=fm.querySelector('textarea'),b=fm.querySelector('button[data-pick]');ta.value=v;
if(FETCH)send(fm,'/answer',b);else{b.removeAttribute('data-pick');b.click()}}});
document.addEventListener('change',function(ev){var t=ev.target;if(!t.closest||!t.closest('.rpick')||t.tagName!='SELECT')return;
var nm=t.closest('.rpick').querySelector('.rperson');nm.hidden=t.value!='person';if(!nm.hidden)nm.focus()});
function nextOpen(){var m=document.querySelector('main'),all=Array.prototype.slice.call(m.querySelectorAll('li.ritem[data-state=open]'));if(!all.length)return;
var go=all.filter(function(li){return !li.hidden&&li.getBoundingClientRect().top>120})[0]||all.filter(function(li){return !li.hidden})[0];
if(!go){RF='undecided';rfilter(RF);go=all[0]}
for(var d=go.parentNode;d&&d!=document;d=d.parentNode)if(d.tagName=='DETAILS')setOpen(d,true);
var c=go.querySelector('details.rctx');if(c)c.open=true;go.scrollIntoView({block:'start',behavior:CALM?'auto':'smooth'})}
// ---- voice memo: one picked file, checked against the size limit before it is sent
function voiceLimit(){return 'The voice memo is over '+Math.floor(MA/1048576)+' MB. Split the recording, then use the Send to HQ Shortcut.'}
function voiceSetup(){var inp=document.getElementById('f-voice');if(!inp||inp._v)return;inp._v=1;
inp.addEventListener('change',function(){var x=inp.files[0];if(x&&x.size>MA){inp.value='';pickErr(inp,voiceLimit());badge(inp)}else pickErr(inp,'')})}
// ---- the note composer's icon buttons: each opens its dialog (Done, Escape or a tap outside closes it).
// In it, one button (a label for the hidden file input; Enter or Space too) opens the picker. The picked
// images are listed under it, each with a remove button, and a second pick adds to them (DataTransfer;
// without it a pick replaces, as a file input does); a pick over the limits is dropped and named in the
// dialog, under its button, then above Save once the dialog closes. The badge counts what is picked; a
// reset (a saved note) clears it all.
document.addEventListener('click',function(ev){var t=ev.target,o=t.closest&&t.closest('[data-open]'),d;
if(o){d=document.getElementById(o.getAttribute('data-open'));if(d&&d.showModal&&!d.open)d.showModal();return}
d=t.closest&&t.closest('dialog');if(d&&(t==d||t.closest('[data-close]')))d.close()});
document.addEventListener('keydown',function(ev){var l=ev.target;if((ev.key=='Enter'||ev.key==' ')&&l.matches&&l.matches('label.pickbtn[for]')){
ev.preventDefault();var i=document.getElementById(l.getAttribute('for'));if(i)i.click()}});
function pickErr(inp,msg){var d=inp.closest('dialog'),p=d&&d.querySelector('.derr'),f=inp.closest('form.capture');
if(p){p.textContent=msg;p.hidden=!msg}else if(f)noteErr(f,msg);else if(msg)alert(msg)}
document.addEventListener('close',function(ev){var d=ev.target,p=d&&d.querySelector&&d.querySelector('.derr'),f=p&&d.closest('form.capture');
if(p&&!p.hidden&&f){noteErr(f,p.textContent);p.textContent='';p.hidden=true}},true);
var DT=(function(){try{return !!new DataTransfer().items}catch(_){return false}})();
function setFiles(inp,list){if(!DT)return;var dt=new DataTransfer();list.forEach(function(x){dt.items.add(x)});inp.files=dt.files}
function overLimit(list){var t=0,i;if(list.length>MN)return 'At most '+MN+' images.';
for(i=0;i<list.length;i++){t+=list[i].size;if(list[i].size>MI)return (list[i].name||'Image '+(i+1))+' is over '+(MI>>20)+' MB.'}
return t>MU?'Over '+(MU>>20)+' MB in all.':''}
function badge(inp){var d=inp.closest('dialog'),b=d&&document.querySelector('[data-open="'+d.id+'"]');if(!b)return;
var fs=inp.files?Array.prototype.slice.call(inp.files):[],n=fs.length,s=b.querySelector('.badge');
b.classList.toggle('has',n>0);if(s){s.textContent=n;s.hidden=!n}b.setAttribute('aria-label',b.title+(n?', '+n+' chosen':''));
var fn=d.querySelector('.fname');if(fn){fn.textContent=n?fs[0].name:'';fn.hidden=!n}
var ul=d.querySelector('.flist');if(!ul)return;each('img',function(im){URL.revokeObjectURL(im.src)},ul);ul.textContent='';ul.hidden=!n;
fs.forEach(function(x,k){var li=document.createElement('li'),im=document.createElement('img'),nm=document.createElement('span'),rm=document.createElement('button');
im.alt='';im.src=URL.createObjectURL(x);nm.textContent=x.name;rm.type='button';rm.textContent='×';rm.setAttribute('aria-label','Remove '+x.name);
rm.addEventListener('click',function(){var l=fs.slice();l.splice(k,1);if(DT)setFiles(inp,l);else inp.value='';inp._picked=l;badge(inp)});
li.appendChild(im);li.appendChild(nm);if(DT)li.appendChild(rm);ul.appendChild(li)})}
document.addEventListener('change',function(ev){var t=ev.target,f=t.closest&&t.closest('form.capture');if(t.type!='file'||!f)return;
if(t.name=='images'){var prev=t._picked||[],got=Array.prototype.slice.call(t.files||[]),all=DT?prev.concat(got):got,m=overLimit(all);
pickErr(t,m);if(m){if(DT)setFiles(t,prev);else t.value=''}else{if(DT&&prev.length)setFiles(t,all);t._picked=all}}
badge(t)});
document.addEventListener('reset',function(ev){setTimeout(function(){each('form.capture input[type=file]',function(i){i._picked=[];pickErr(i,'');badge(i)},ev.target)},0)},true);
// ---- a saved note (owner, 2026-12-05): no banner; the Save button turns green and reads "Sent"
// until he focuses, taps, types in or changes anything in the form (a tap on "Sent" itself only
// turns it back, it does not post). An error shows just above the button until he edits.
function noteSent(f,msg){var b=f.querySelector('button.primary');if(!b)return;b.classList.add('sent');b.textContent='Sent';
var s=f.querySelector('.nstatus');if(s)s.textContent=msg||'Sent';noteErr(f,'')}
function noteErr(f,msg){var p=f.querySelector('.nerr');if(p){p.textContent=msg;p.hidden=!msg}}
function noteBack(f){var b=f.querySelector('button.primary.sent');if(!b)return;b.classList.remove('sent');b.textContent='Save to HQ';
var s=f.querySelector('.nstatus');if(s)s.textContent=''}
['focusin','pointerdown','input','change'].forEach(function(k){document.addEventListener(k,function(ev){var t=ev.target,f=t.closest&&t.closest('form.capture');
if(!f||(k=='focusin'||k=='pointerdown')&&t.closest('button.primary'))return;noteBack(f);if(k=='input'||k=='change')noteErr(f,'')},true)});
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('form.capture button.primary.sent');if(b){ev.preventDefault();noteBack(b.form)}},true);
// ---- group and search
// ---- Answers: a card swiped sideways is "Got it" (its first form), with the usual Undo
function swipeAway(li){if(li._sw)return;li._sw=1;var x0=null,y0=0,dx=0,dy=0;
li.addEventListener('touchstart',function(ev){if(ev.touches.length!=1||(ev.target.closest&&ev.target.closest('textarea,button,a,summary,input')))return;x0=ev.touches[0].clientX;y0=ev.touches[0].clientY;dx=dy=0;li.classList.add('drag')},{passive:true});
li.addEventListener('touchmove',function(ev){if(x0===null)return;dx=ev.touches[0].clientX-x0;dy=ev.touches[0].clientY-y0;
if(Math.abs(dx)>Math.abs(dy)){li.style.transform='translateX('+dx+'px)';li.style.opacity=String(Math.max(.2,1-Math.abs(dx)/320))}},{passive:true});
function end(){if(x0===null)return;var go=Math.abs(dx)>90&&Math.abs(dx)>Math.abs(dy);x0=null;li.classList.remove('drag');li.style.opacity='';li.style.transform='';
var f=go&&li.querySelector('form.gotit');if(!f)return;if(FETCH)send(f,'/answer',null);else f.submit()}
li.addEventListener('touchend',end);li.addEventListener('touchcancel',function(){dx=0;end()})}
function recount(){var r=document.getElementById('answers');if(r){var k=r.querySelectorAll('li.row:not(.leaving)').length,rc=r.querySelector('h2 .count');if(rc)rc.textContent=k;r.hidden=!k&&!r.querySelector('li.strip')}
var pin=document.getElementById('needed-by');if(pin)pin.hidden=!pin.querySelector('li.row:not(.leaving),li.strip');
var w=document.getElementById('waiting');if(!w)return;
each('details.grp',function(g){var n=g.querySelectorAll('li.row:not(.leaving)').length,c=g.querySelector('summary .count');if(c)c.textContent=n;g.hidden=!n&&!g.querySelector('li.strip')},w);
var n=document.querySelectorAll('#waiting li.qrow:not(.leaving):not([data-fyi]),#needed-by li.qrow:not(.leaving):not([data-fyi])').length,h=w.querySelector('h2 .count');
if(h)h.textContent=n;document.title=n?'HQ ('+n+')':'HQ'}
// ---- notifications (Web Push): the service worker shows them; the tap must ask for permission
function b64(k){var p='='.repeat((4-k.length%%4)%%4),r=atob((k+p).replace(/-/g,'+').replace(/_/g,'/')),a=new Uint8Array(r.length);
for(var i=0;i<r.length;i++)a[i]=r.charCodeAt(i);return a}
function pushHint(t){var h=document.getElementById('push-hint');if(h){h.textContent=t;h.hidden=!t}}
function pushSetup(){var b=document.getElementById('push-on');if(!b||b._p)return;b._p=1;
var ok=('serviceWorker' in navigator)&&('PushManager' in window)&&('Notification' in window);
var ios=/iPhone|iPad|iPod/.test(navigator.userAgent),home=navigator.standalone===true||(window.matchMedia&&matchMedia('(display-mode: standalone)').matches);
if(!ok){pushHint(ios&&!home?'On the iPhone, open HQ from its Home Screen icon (iOS 16.4 or later), then tap Turn on notifications here.':'This browser cannot show notifications from this page.');return}
navigator.serviceWorker.register('/sw.js').then(function(reg){return reg.pushManager.getSubscription()}).then(function(sub){
b.hidden=false;if(sub&&Notification.permission=='granted')b.textContent='Notifications are on here: renew'}).catch(function(){pushHint('Could not start notifications here.')});
if(Notification.permission=='denied')pushHint('Notifications are blocked for HQ: allow them in Settings, Notifications, HQ.');
b.addEventListener('click',function(){var old='';b.disabled=true;
Notification.requestPermission().then(function(p){if(p!='granted')throw new Error('Notifications were not allowed. Allow them in Settings, Notifications, HQ.');
return navigator.serviceWorker.ready}).then(function(reg){return reg.pushManager.getSubscription().then(function(s){
if(!s)return null;old=s.endpoint;return s.unsubscribe()}).then(function(){
return reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:b64(b.getAttribute('data-key'))})})}).then(function(sub){
var j=sub.toJSON(),fd=new URLSearchParams();fd.append('token',b.getAttribute('data-token'));fd.append('endpoint',j.endpoint);
fd.append('p256dh',j.keys.p256dh);fd.append('auth',j.keys.auth);if(old)fd.append('replaces',old);
return fetch('/push/subscribe',{method:'POST',body:fd,credentials:'same-origin',cache:'no-store',headers:{'Accept':'application/json'}})}).then(function(r){
return r.json()}).then(function(j){b.disabled=false;pushHint('');toast(j&&j.toast?fromHTML(j.toast):errBanner((j&&j.error)||'Not saved.'));if(j&&j.ok)refresh(here(),true)}).catch(function(err){
b.disabled=false;pushHint((err&&err.message)||'Could not turn on notifications.')})})}
setup();
if(!FLOWPAGE){var was0=load(sessionStorage,'hq-was',null);if(was0&&was0.at==here())reopen(was0.open);try{sessionStorage.removeItem('hq-was')}catch(_){}
window.addEventListener('pagehide',function(){store(sessionStorage,'hq-was',{at:here(),open:openSet()})})}
window.HQUpdated=function(){notice(true)};
if(!FLOWPAGE&&location.search&&window.history&&history.replaceState)history.replaceState(null,'',location.pathname+location.hash);
connect();
document.addEventListener('visibilitychange',function(){if(FLOWPAGE)return;if(document.visibilityState=='visible'){if(newBuild)later();else changed('');connect()}else disconnect()});
window.addEventListener('pagehide',disconnect);
window.addEventListener('online',function(){back=1000;var b=document.getElementById('live-note');if(b&&b.classList.contains('off'))notice(true,'Updated, tap to refresh');if(newBuild)later()});
// Chat posts with fetch (send): the page stays live while desk links the topic, and Telegram opens once
// the link comes. Back from Telegram (a page from the back-forward cache) the buttons work again.
window.addEventListener('pageshow',function(ev){if(!ev.persisted)return;
each('form.chat',function(f){f._sending=false;f.classList.remove('sending');chatLabel(f,'Chat');each('button',function(b){b.disabled=false},f)});connect()});
"""

SCRIPT = SCRIPT.replace("var FLOWPAGE=", "var DIALOG_POSTS=/^(" + "|".join(re.escape(p).replace("/", "\\/")
                                                                       for p in DIALOG_POSTS) + ")$/;var FLOWPAGE=", 1)


def manifest(cfg):
    return json.dumps({
        "name": "HQ Portal", "short_name": "HQ Portal", "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#16171a", "theme_color": "#16171a",
        "icons": [{"src": "/icon-180.png", "sizes": "180x180", "type": "image/png"},
                  {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}],
    })


def icon_png(size):

    glyph = ("11110", "10001", "10001", "10001", "11110")
    rows = []
    for y in range(size):
        line = glyph[y * 7 // size - 1] if 1 <= y * 7 // size <= 5 else "00000"
        pixels = ("0" + line + "0")
        rows.append(bytes([0]) + b"".join(bytes([245] * 3 if pixels[x * 7 // size] == "1" else [24, 51, 75])
                                         for x in range(size)))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))




def build_id(code_paths, static):

    h = hashlib.sha256()
    for path in code_paths:
        h.update(Path(path).read_bytes())
    for route in sorted(static):
        h.update(route.encode() + b"\0" + static[route][1] + b"\0")
    return h.hexdigest()[:12]


ASK_NOT_OPEN = "This ask was already answered, acknowledged or closed. This page is up to date."
ASK_WRITES = ("/answer", "/ack", "/lower")
REVIEW_BULK = ("/confirm-agents", "/undo-agents")
STALE_ASK = "Already answered or acknowledged; this page is out of date."
ASK_NOT_OPEN_COPY = f'<p class="snote" data-ask-closed>{ASK_NOT_OPEN}</p>'
NOT_HERE = '<article class="sheet"><h2 id="sheet-h">Not here any more</h2>' + ASK_NOT_OPEN_COPY + '</article>'


class VoiceDesk:


    def __init__(self, portal):
        self.portal = portal

    @property
    def undo_seconds(self):
        return UNDO_SECONDS

    def held(self):

        out = set()
        for path in sorted((self.portal.cfg.hq / "MAC" / "requests").glob("m-*.json")):
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rec, dict) or rec.get("status") != "held" or not isinstance(rec.get("after"), list):
                continue
            frm = rec.get("from") if isinstance(rec.get("from"), dict) else {}
            for text in rec["after"]:
                kind, _, value = str(text).partition(":")
                if kind.strip().lower() == "ask":
                    out.add(f"{frm.get('machine')}:{frm.get('desk')}:{value.partition('=')[0].strip()}")
        for request in held_mac_requests(self.portal.cfg.hq):
            if isinstance(request.get("release_hints"), dict):
                out.update(request["release_hints"])
        return out

    def records(self):

        recs, _ = read_json(self.portal.cfg.hq / "data/asks.json", "asks")
        return {a["id"]: a for a in recs if isinstance(a, dict) and isinstance(a.get("id"), str)}

    def readable(self, ask, records, held):

        rec = records.get(ask["id"])
        if rec is None or is_review(rec) or is_review(ask):
            return None
        return voice_review.voice_ask(rec, rec["id"] in held)

    def asks(self):
        records, held = self.records(), self.held()
        return [v for a in self.portal.waiting(time.time()) if (v := self.readable(a, records, held))]

    def lookup(self, op):
        with self.portal.answers.locked():
            rec = self.portal.answers.get(op)
            return None if rec is None or self.portal.answers.is_undone(op) else rec

    def commit(self, pending, login, ip):

        ledger, op = self.portal.answers, pending["op"]
        now = time.time()
        try:
            with ledger.lock:
                with ledger.locked():
                    rec = ledger.get(op)
                if rec is not None:
                    if rec["type"] != "answer" or rec["ask_id"] != pending["ask"] or ledger.is_undone(op):
                        return "gone", None
                    return "recorded", rec
                ask = next((a for a in self.portal.waiting(now) if a["id"] == pending["ask"]), None)
                if ask is None:
                    return "gone", None
                view = self.readable(ask, self.records(), self.held())
                if view is None or view["revision"] != pending["revision"]:
                    return "changed", view
                rec, created = ledger.answer(op, ask, pending["label"], None, now, login, ip)
                if not created or rec["id"] != op:
                    return "gone", None
            with ledger.locked():
                if ledger.get(op) is None:
                    return "failed", None
        except (Invalid, OSError) as exc:
            log(f"voice answer {op[:8]} not recorded cleanly: {exc}")
            try:
                with ledger.locked():
                    written = ledger.get(op) is not None
            except OSError:
                written = True
            return ("unsure" if written else "failed"), None
        log(f"voice answer {op[:8]} recorded for {rec.get('key')}")
        return "recorded", rec


def wants_json(headers):

    return "application/json" in (headers.get("Accept") or "").lower()


class Portal:
    def __init__(self, cfg):
        self.cfg = cfg
        cfg.state.mkdir(parents=True, exist_ok=True)
        self.key = load_secret(cfg.state)
        self.notes = Notes(cfg)
        self.answers = Answers(cfg)
        self.reminders = Reminders(cfg)
        self.pokes = Pokes(cfg)
        self.push = Push(cfg)
        (cfg.state / PUSH_QUEUE).mkdir(mode=0o700, exist_ok=True)
        self.attachments = Attachments(cfg)
        self.watcher = Watcher(watched_paths(cfg))
        self.flow_watcher = Watcher(flow_paths(cfg))
        self.flow_seen = FlowSeen()
        self.static = {
            "/style.css": ("text/css; charset=utf-8", STYLE.encode() + (STATIC_DIR / "shell.css").read_bytes()),
            "/app.js": ("text/javascript; charset=utf-8", (SCRIPT % (MAX_IMAGE, MAX_IMAGES, MAX_UPLOAD, cfg.meeting_max, CHAT_CLIENT_MS)).encode()),
            "/sheet.js": ("text/javascript; charset=utf-8", (STATIC_DIR / "sheet.js").read_bytes()),
            "/manifest.webmanifest": ("application/manifest+json", manifest(cfg).encode()),
            "/sw.js": ("text/javascript; charset=utf-8", SW.encode()),
            "/flow.css": ("text/css; charset=utf-8", flow.STYLE.encode()),
            "/flow.js": ("text/javascript; charset=utf-8", flow.SCRIPT.encode()),
            "/icon-180.png": ("image/png", icon_png(180)),
            "/icon-512.png": ("image/png", icon_png(512)),
        }
        self.voice_review = None
        self.github_app = github_app.PersonalApp(cfg.state, cfg.origin, log)
        build_files = [os.path.abspath(__file__), FLOW_FILE, TOPICS_FILE, SEARCH_FILE, GITHUB_APP_FILE]
        if cfg.voice_review:
            build_files.append(VOICE_REVIEW_FILE)
            runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
            self.voice_review = voice_review.App(runtime / "hq-portal-voice-relay" / "relay.sock",
                                                 load_secret(cfg.state, voice_review.RELAY_TOKEN_FILE).hex(),
                                                 desk=VoiceDesk(self) if cfg.voice_review_real else None)
            for name in ("voice-review.js", "voice-review-pcm.js"):
                data = VOICE_REVIEW_FILE.with_name(name).read_bytes()
                self.static[f"/{name}"] = ("text/javascript; charset=utf-8", data)
        self.build = build_id(build_files, self.static)

    def view(self, now=None):
        version = page_version(self.watcher.paths)
        asks, asks_at = read_asks(self.cfg.hq)
        notes = self.notes.all()
        due, asking, withdrawn = self.reminder_groups(notes)
        return {"asks": asks, "asks_at": asks_at, "answers": self.answers.recent(),
                "delivery": read_delivery(self.cfg.hq), "backlog": read_backlog(self.cfg.hq),
                "digest": read_digest(self.cfg.hq),
                "mac_requests": held_mac_requests(self.cfg.hq),
                "notes": self.notes.recent(), "note_receipts": read_note_receipts(self.cfg.hq), "desks": read_desks(self.cfg.hq),
                "chat_ready": chat_ready(),
                "live": self.answers.live_ask_ids({a.get("id") for a in asks if is_review(a)}), "acks": self.answers.live_marks("ack"),
                "retracted": dict(self.answers.retracted), "restored": self.answers.restored(),
                "lowered": self.answers.live_marks("lower"),
                "marks": self.answers.pending_marks(time.time() if now is None else now),
                "reminders": due, "all_notes": notes, "withdrawn": withdrawn, "asking": asking,
                "answer_log": self.answers.all(), "pokes": dict(self.pokes.last),
                "poke_results": read_poke_results(self.cfg.hq),
                "push": push_status(self.cfg.state),
                "version": version, "build": self.build}

    def flow_inputs(self, now, review_ref=None):

        hq, data = self.cfg.hq, self.cfg.hq / "data"
        events = [ev for ev in read_events_tail(data / "events.jsonl")
                  if ev.get("kind") != "inbox_new" or mac_notice_live(hq, str(ev.get("id") or "").split(":", 1)[-1])]
        notes = self.notes.recent()
        for n in notes:
            if n.get("routed_to"):
                try:
                    n["routed_at_ms"] = int((hq / "INBOX" / "triaged" / n["file"]).stat().st_mtime * 1000)
                except OSError:
                    pass
        recent = [str(ev.get("id") or "").split(":", 1)[-1] for ev in events
                  if ev.get("kind") == "inbox_new" and (iso_ts(ev.get("at")) or 0) * 1000 > now * 1000 - flow.HISTORY_MS]
        flow_data, _ = read_json(data / "flow.json", "flow")
        if isinstance(flow_data, dict) and isinstance(flow_data.get("journal"), list):
            flow_data = dict(flow_data, journal=[r for r in flow_data["journal"] if mac_line_live(hq, r)])
        waiting, closing = self.owner_asks(now)
        asks = [dict(a, cat="reply" if is_reply(a) else "fyi" if is_fyi(a) else "needs",
                     question=flow.redact_urls(str(a.get("question") or "")),
                     docs=[{"name": f["name"], "href": "/doc/" + f["file"]} for f in ask_files(a) if f["type"] == "md"])
                for a in waiting]
        visible = asks_needing_attention(asks, self.answers.all(), read_delivery(hq), dict(self.answers.retracted), now)
        if review_ref:
            opened = next((a for a in asks if is_review(a) and item_id(a["id"]) == review_ref), None)
            if opened and opened not in visible:
                visible.append(opened)
        return {"hq": {"machine": self.cfg.machine, "path": str(hq)},
                "desks": read_json(data / "desks.json", "desks")[0],
                "sessions": read_json(data / "sessions.json", "sessions")[0],
                "lists": flow.scrub_flow(live_mac_lines(hq, read_json(data / "lists.json", "desks")[0])),
                "asks": visible,
                "closing": [flow.ask_title(dict(a, question=flow.redact_urls(str(a.get("question") or ""))))
                            for a in closing],
                "decisions": read_json(data / "decisions.json", "decisions")[0],
                "ready": flow.scrub_flow([r for r in read_json(data / "ready.json", "ready")[0] if mac_line_live(hq, r)]),
                "events": events, "flow": flow.scrub_flow(flow_data) if isinstance(flow_data, dict) else {},
                "notes": notes, "answers": [a for a in self.answers.all() if a["id"] not in self.answers.undone],
                "inbox": [i for i in read_inbox_files(hq) if mac_notice_live(hq, i["file"])],
                "inbox_meta": read_inbox_files(hq, recent),
                "waiting": len([a for a in visible if a["cat"] == "needs"])}

    def flow_page(self, now, desk=None, token=None, sheet=None, frag=False, hfilter=None, opened=None,
                  rows=None, hist=False, anchored=False):

        version = page_version(self.flow_watcher.paths)
        inp = self.flow_inputs(now, review_ref=sheet[1] if sheet and sheet[0] == "ask" else None)
        tree = flow.build_tree(inp)
        now_ms = int(now * 1000)
        spawned = self.flow_seen.update(set(tree["sessions"]), now_ms)
        events = flow.flow_events(inp, tree, spawned, now_ms, since_ms=now_ms - flow.HISTORY_MS)
        live = self.flow_live(now, version, token)
        tokens = self.tokens(now)
        ctx = {"text_html": render_text, "ask_href": lambda a: "/item/" + item_id(a.get("id")),
               "desk_href": lambda d: "/flow?desk=" + quote(d["id"][2:], safe=":/"),
               "when": lambda ms: flow_when(ms / 1000, now),
               "ago": lambda ms: "" if not ms else "just now" if now - ms / 1000 < 60 else f"{fmt_age(now - ms / 1000)} ago",
               "item_html": lambda a: self.item_body(a, now, tokens)}
        shell = {} if frag or rows is not None or hist else self.shell_ctx(now, tokens)
        if sheet is not None:
            sh = flow.render_sheet(tree, inp, events, sheet[0], sheet[1], **ctx)
            if sh is None:
                return None
            return sh["html"] if frag else flow.render_sheet_page(sh, build=self.build, live_attrs=live, **ctx, **shell)
        d = None if desk is None else tree["desks"].get("d:" + desk)
        if desk is not None and d is None:
            return None
        if rows is not None or hist:
            return flow.render_part(tree, events, d, rows, hist, anchored, **ctx)
        kw = dict(ctx, build=self.build, live_attrs=live, hfilter=hfilter, opened=opened, **shell)
        if desk is None:
            sessions_at = read_json(self.cfg.hq / "data" / "sessions.json", "sessions")[1]
            stamp = f"Sessions as of {fmt_age(now - iso_ts(sessions_at))} ago." if iso_ts(sessions_at) else ""
            return flow.render_tree_page(tree, events, now_ms, stamp=stamp, closing=inp["closing"], **kw)
        return flow.render_desk_page(d, tree, events, now_ms, decisions=inp["decisions"], **kw)

    def flow_live(self, now, version, token=None):
        return (f' data-version="{e(version)}" data-build="{e(self.build)}" data-tag=""'
                f' data-events="/events?token={e(token or issue_token(self.key, now))}"')

    def shell_ctx(self, now, tokens):

        v = f"?v={e(self.build)}"
        return {"actions": ACTIONS,
                "shell": [render_dialogs(read_desks(self.cfg.hq), tokens, chat_ready(), meeting_max=self.cfg.meeting_max),
                          *shell_scripts(v)]}

    def waiting(self, now):
        return self.owner_asks(now)[0]

    def owner_asks(self, now):
        asks = read_asks(self.cfg.hq)[0]
        reviews = {a.get("id") for a in asks if is_review(a)}
        return owner_ask_lists(asks, self.answers.live_marks("lower"), read_delivery(self.cfg.hq),
                               self.answers.live_ask_ids(reviews), self.answers.restored(),
                               self.answers.live_marks("ack"), now)

    def item_mark(self, rec, now, tokens):
        left = rec and rec["at_ms"] / 1000 + UNDO_SECONDS - now
        if not left or left <= 0:
            return ""
        kind = rec["type"]
        return (f'<div class="umarked" data-mark="{e(kind)}"><p><strong>{e(MARK_LEAD[kind])}:'
                f'</strong> {e(mark_line(rec))}</p>{undo_form(next(tokens), rec["id"], left, ITEM_BACK)}</div>')

    def item_body(self, a, now, tokens):

        marks = self.item_mark(self.answers.live_marks("lower").get(a.get("id")), now, tokens)
        review = ""
        if priority_of(a) == 1:
            marks += urgent_marks(a, tokens)
        if is_review(a):
            review = render_review_next(a, self.view(now), now, tokens, self.cfg.owner_names)
        requests = held_mac_requests(self.cfg.hq)
        return render_item_body(a, now, next(tokens), marks, review, mac_release_lines(a, requests))

    def item(self, ref, now, frag):

        if not ITEM_ID_RE.match(ref or ""):
            return None
        version = None if frag else page_version(self.flow_watcher.paths)
        if any(item_id(a.get("id")) == ref for a in self.waiting(now)):
            page = self.flow_page(now, sheet=("ask", ref), frag=frag)
            if page is not None:
                return page
        rec = next((r for r in self.answers.all() if "item" not in r and item_id(r["ask_id"]) == ref), None)
        retract = self.answers.retracted.get(rec["id"]) if rec else None
        ack = next((r for aid, r in self.answers.live_marks("ack").items() if item_id(aid) == ref), None)
        if ack and (rec is None or retract and ack["at_ms"] >= retract["at_ms"]):
            tokens = self.tokens(now)
            body = ('<div data-ack-receipt role="status">' + ASK_NOT_OPEN_COPY
                    + self.item_mark(ack, now, tokens) + '</div>')
            sh = flow.sheet("ask=" + ref, "fyi", "Acknowledged", "No longer open", [body], ("/", "Queue"))
            return sh["html"] if frag else flow.render_sheet_page(
                sh, build=self.build, live_attrs=self.flow_live(now, version), **self.shell_ctx(now, tokens))
        if rec is None:
            return None
        state, detail = answer_state(rec, read_delivery(self.cfg.hq), now, retract)
        live = state == "pending" and not retract
        body = render_answered_item(rec, now, issue_token(self.key, now) if live else None,
                                    None if retract else issue_token(self.key, now),
                                    STATE_TEXT.get(state, state) + (f": {detail}" if detail else ""))
        sh = flow.sheet("ask=" + ref, "yours", "Answered · " + str((rec.get("desk") or {}).get("label") or ""),
                        answer_title(rec, 120), [ASK_NOT_OPEN_COPY, body], ("/", "Queue"))
        if frag:
            return sh["html"]
        tokens = self.tokens(now)
        return flow.render_sheet_page(sh, build=self.build, live_attrs=self.flow_live(now, version),
                                      **self.shell_ctx(now, tokens))

    def search_docs(self, now):

        inp = self.flow_inputs(now)
        tree = flow.build_tree(inp)
        docs = []
        catalog = topics.load_catalog(self.cfg.hq)
        by_topic = {t["id"]: t for t in catalog}
        for a in inp["asks"]:
            title, body = split_question(a.get("question"))
            label = (a.get("desk") or {}).get("label") or ""
            ref = item_id(a.get("id"))
            t = topics.assign(a, catalog)
            tags = [t["label"], *by_topic.get(t["id"], {}).get("aliases", [])] if t["id"] != topics.UNSORTED else []
            blocks = f" · {a['blocks_line']}" if priority_of(a) == 2 and a.get("blocks_line") and not is_fyi(a) else ""
            docs.append(search.doc("ask", title, body, f"{label} · {a.get('key')} · {t['label']}{blocks}", ref="ask=" + ref,
                                   href="/item/" + ref, keys=(a.get("key"), ref), tags=tags))
        notes = self.notes.recent()
        for n in notes:
            docs.append(search.doc("note", flow.note_title(n), n.get("text") if not (n.get("voice") or {}).get("meeting")
                                   else "", n.get("routed_to") or "", ref=f"note={n.get('nonce')}",
                                   href=flow.sheet_href(f"note={n.get('nonce')}"), keys=(n.get("nonce"),)))
        answers = self.answers.recent()
        for r in answers:
            if "item" in r:
                continue
            ref = item_id(r["ask_id"])
            docs.append(search.doc("answer", answer_title(r, 120), r.get("answer"),
                                   "you answered: " + one_line(r.get("answer"), 60), ref="ask=" + ref,
                                   href="/item/" + ref))
        for d in tree["desks"].values():
            docs.append(search.doc("desk", d["label"], d["id"], "desk", href="/flow?desk=" + quote(d["id"][2:], safe=":/"),
                                   keys=(d["label"],)))
        for s_ in tree["sessions"].values():
            docs.append(search.doc("session", s_["name"], " ".join(str(x or "") for x in (s_["address"], s_["role"])),
                                   f"{flow.STATUS_TEXT.get(s_['status'], s_['status'])} · {s_['address']}",
                                   ref=f"agent={s_['address']}", href=flow.sheet_href(f"agent={s_['address']}"),
                                   keys=(s_["address"], s_["name"])))
        for (did, key), it in tree["items"].items():
            d = tree["desks"].get(did)
            if not d:
                continue
            ref = flow.item_ref(d, key)
            docs.append(search.doc("item", str(it.get("text") or flow.NO_TEXT)[:200], "", f"^{key} · {d['label']} · {it.get('where')}",
                                   ref=ref, href=flow.sheet_href(ref), keys=(key, "^" + key)))
        missing = [name for name, part in (("sessions", "sessions"), ("desk lists", "lists")) if not inp.get(part)]
        fresh = []
        for name, file, key in (("questions", "asks.json", "asks"), ("sessions", "sessions.json", "sessions")):
            at = iso_ts(read_json(self.cfg.hq / "data" / file, key)[1])
            if at:
                fresh.append(f"{name} as of {fmt_age(now - at)} ago")
            elif name == "questions":
                missing.insert(0, "questions")
        coverage = {"counts": [("questions", len(inp["asks"])), ("recent notes", len(notes)),
                               ("recent answers", len([r for r in answers if "item" not in r])),
                               ("desks", len(tree["desks"])), ("sessions", len(tree["sessions"])),
                               ("items", len(tree["items"]))], "missing": missing, "fresh": fresh}
        return docs, coverage

    def search_page(self, query, now, frag):
        docs, coverage = self.search_docs(now)
        out = search.render(query, search.run(query, docs), coverage)
        if frag:
            return out
        tokens = self.tokens(now)
        sh = flow.sheet("search", "bots", "Search", f"Search: {query.strip()}" if query.strip() else "Search",
                        [SEARCH_FORM.replace('maxlength', f'value="{e(query)}" maxlength', 1)
                         .replace('"sq"', '"sq-page"').replace('id="sout"', 'id="sout-page"'), out], ("/", "Queue"))
        return flow.render_sheet_page(sh, build=self.build, **self.shell_ctx(now, tokens))

    def reminder_groups(self, notes):

        hq = self.cfg.hq
        try:
            with open(hq / "data" / "reminders.json", encoding="utf-8") as fh:
                snapshot = json.load(fh)
            due = reminder_rows(snapshot.get("reminders") or [], "reminders")
            withdrawn = reminder_rows(snapshot.get("withdrawn") or [], "withdrawn")
            undated = {r["id"]: r for r in reminder_rows(snapshot.get("undated") or [], "undated")}
        except (OSError, ValueError, AttributeError):
            due, withdrawn, undated = [], [], {}

        gone = lead_withdraws(hq, self.reminders.edits)
        still_withdrawn = []
        for r in withdrawn:
            nid = r["id"]
            mine = self.reminders.edits.get(nid)
            last = max((c.get("seq", 0) for c in r.get("changes", []) if c.get("type") == "withdraw"), default=0)
            if nid not in gone and mine and mine.get("seq", 0) >= last:
                revived = {k: v for k, v in r.items() if k != "withdrawn"}
                if r.get("due"):
                    due.append(revived)
                else:
                    undated[nid] = revived
            else:
                still_withdrawn.append(dict(r, withdrawn=gone.get(nid, r["withdrawn"])))
        withdrawn = still_withdrawn
        seen = {r["id"] for r in withdrawn}
        for r in due:
            nid = r["id"]
            if nid in gone and nid not in seen:
                withdrawn.append(dict(r, withdrawn=gone[nid]))
                seen.add(nid)
        asking = []
        for n in asking_when(notes, self.reminders, seen):
            nid = n["nonce"]
            row = self.reminders.shown_text(dict(n, id=nid) | undated.get(nid, {}))
            if nid in gone:
                row["withdrawn"] = gone[nid]
                if "desk" not in row:
                    row["desk"] = gone[nid].get("desk")
                    row["desk_pending"] = "desk" not in gone[nid]
                withdrawn.append(row)
                seen.add(nid)
            else:
                asking.append(row)
        return ([self.reminders.shown_text(r) for r in due if r["id"] not in seen and not self.reminders.is_closed(r)], asking,
                [self.reminders.shown_text(r) for r in withdrawn if not self.reminders.is_closed(r)])

    def doc(self, name, now):

        path = self.attachments.find_doc(name)
        if path is None:
            return None
        for ask in self.waiting(now):
            files = ask_files(ask)
            doc = next((f for f in files if f["type"] == "md" and f["file"] == name), None)
            if doc is None:
                continue
            try:
                if path.stat().st_size > MAX_DOC:
                    return None
                text = path.read_bytes().decode("utf-8", "replace")
            except OSError:
                return None
            images = {f["name"]: f["file"] for f in files if f["type"] == "image"}
            return doc_view(doc["name"], render_markdown(text, images), f"/item/{item_id(ask.get('id'))}")
        return None

    def tokens(self, now):
        while True:
            yield issue_token(self.key, now)

    def page(self, now, saved=None, error=None, draft=None, token=None, banner=None):
        return render_page(self.cfg, self.tokens(now), self.view(now), now, saved, error, draft, banner, token)

    def review_page(self, ask, now, f, doc=False):
        view, tokens = self.view(now), self.tokens(now)
        body = (render_review_doc(ask, view, now) if doc else
                render_review(ask, view, now, tokens, self.cfg.owner_names, f))
        title = meeting_title(ask) + (": the whole review" if doc else "")
        return render_shell(title, view, tokens, body, ' data-review' if not doc else "")


class Handler(BaseHTTPRequestHandler):
    server_version = "hq-portal"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    portal = None
    _uploads = None

    def log_message(self, fmt, *args):
        pass

    def address_string(self):
        return "local"

    def _send(self, status, body, ctype="text/plain; charset=utf-8", extra=None):

        if self._uploads is not None:
            self._uploads.close()
        body = body.encode() if isinstance(body, str) else body
        zipped = len(body) >= GZIP_MIN and ctype.split(";")[0] in GZIP_TYPES and accepts_gzip(self.headers)
        if zipped:
            z = zlib.compressobj(6, zlib.DEFLATED, 31)
            body = z.compress(body) + z.flush()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if zipped:
            self.send_header("Content-Encoding", "gzip")
        if ctype.split(";")[0] in GZIP_TYPES:
            self.send_header("Vary", "Accept-Encoding")
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_tagged(self, body, ctype):

        raw = body.encode() if isinstance(body, str) else body
        tag = 'W/"' + hashlib.sha256(FLOW_DRAWN.sub(b"", raw)).hexdigest()[:24] + '"'
        raw = raw.replace(b' data-tag=""', f' data-tag="{e(tag)}"'.encode(), 1)
        held = [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]
        if tag not in held:
            return self._send(200, raw, ctype, extra={"ETag": tag})
        self.send_response(304)
        self.send_header("ETag", tag)
        if ctype.split(";")[0] in GZIP_TYPES:
            self.send_header("Vary", "Accept-Encoding")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def _deny(self, status, reason, text="Forbidden\n", code=None):

        log(f"{self.command} {self.path.split('?', 1)[0][:60]} rejected ({status}): {reason}")
        self._drain()
        self.close_connection = True
        if self.path.startswith("/shortcut/"):
            body = json.dumps({"v": 1, "error": code or SHORTCUT_ERRORS[status], "message": text.strip()})
            return self._send(status, body, "application/json; charset=utf-8", extra={"Connection": "close"})
        self._send(status, text, extra={"Connection": "close"})

    def _drain(self):

        self._drained = True
        if self.command != "POST" or getattr(self, "_body_read", False):
            return
        self._body_read = True
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._drained = False
            self.connection.settimeout(UNSIZED_PAUSE)
            left = REFUSAL_DRAIN
            try:
                while left > 0 and (chunk := self.rfile.read1(left)):
                    left -= len(chunk)
            except OSError:
                pass
            return
        if 0 < length <= getattr(self, "_drain_max", MAX_BODY):
            if self._drain_max == REFUSAL_DRAIN:
                self.connection.settimeout(UNSIZED_PAUSE)
            try:
                while length > 0:
                    chunk = self.rfile.read(min(length, 65536))
                    if not chunk:
                        break
                    length -= len(chunk)
            except OSError:
                pass
        self._drained = length <= 0

    def _allowed(self):
        refresh_undo_seconds(self.portal.cfg.hq)
        if access_ok(self.headers, self.portal.cfg):
            return True
        self._deny(403, f"not the owner's device (ip {client_ip(self.headers)})")
        return False

    def do_GET(self):
        if not self._allowed():
            return
        path, _, query = self.path.partition("?")
        if path.startswith("/shortcut/"):
            return self._shortcut_get(path)
        if path in self.portal.static:
            ctype, data = self.portal.static[path]
            return self._send(200, data, ctype)
        if path.startswith("/attachments/"):
            return self._attachment(path[len("/attachments/"):])
        if path in (github_app.PAGE, github_app.DONE):
            app = self.portal.github_app
            cookie = self.headers.get("Cookie")
            status, body, headers = (app.get_page(query, time.time()) if path == github_app.PAGE
                                     else app.get_done(query, time.time(), self.command, cookie))
            return self._send(status, body or "", "text/html; charset=utf-8", extra=headers)
        if path.startswith("/doc/"):
            view = self.portal.doc(path[len("/doc/"):], time.time())
            if view is None:
                return self._send(404, "Not found\n")
            return self._send(200, doc_page(view, self.portal.build), "text/html; charset=utf-8")
        if path == "/voice-review" and self.portal.voice_review is not None:
            token = issue_token(self.portal.key, time.time())
            return self._send(200, voice_review.page(token, self.portal.cfg.voice_review_real),
                              "text/html; charset=utf-8")
        if path == "/events":
            return self._events(query)
        if path == "/flow":
            q = parse_qs(query)
            sheet = next(((k, q[k][0]) for k in flow.SHEETS if k in q), None)
            body = self.portal.flow_page(time.time(), q.get("desk", [None])[0], sheet=sheet,
                                         frag=q.get("frag") == ["1"], hfilter=q.get("h", [None])[0],
                                         opened=q.get("q", [None])[0], rows=q.get("rows", [None])[0],
                                         hist=q.get("hist") == ["1"], anchored=q.get("a") == ["1"])
            if body is None:
                return self._send(404, "Not here any more\n" if sheet else "No such desk\n")
            return self._send_tagged(body, "text/html; charset=utf-8")
        if path.startswith("/review/"):
            return self._review(path[len("/review/"):], query)
        if path.startswith("/item/") or path == "/search":
            frag = parse_qs(query).get("frag") == ["1"]

            if frag and not not_cross_site(self.headers, self.portal.cfg):
                return self._deny(403, f"cross-site fetch of {path[:7]}")
            if path == "/search":
                q = (parse_qs(query).get("q") or [""])[0]
                if len(q) > search.MAX_QUERY:
                    return self._send(400, "That search is too long.\n")
                return self._send(200, self.portal.search_page(q, time.time(), frag), "text/html; charset=utf-8")
            body = self.portal.item(path[len("/item/"):], time.time(), frag)
            if body is None:
                return self._send(404, NOT_HERE if frag else self.portal.page(time.time(), banner=(
                    "err", "", ASK_NOT_OPEN)),
                                  "text/html; charset=utf-8")
            return self._send(200, body, "text/html; charset=utf-8")
        if path != "/":
            return self._send(404, "Not found\n")
        saved, banner = None, None
        q = parse_qs(query)
        nonce = q.get("saved", [""])[0]
        if NONCE_RE.match(nonce):
            saved = self.portal.notes.by_nonce.get(nonce)
        answered, undone = q.get("answered", [""])[0], q.get("undone", [""])[0]
        if NONCE_RE.match(answered) and answered in self.portal.answers.by_id:
            rec = self.portal.answers.by_id[answered]
            banner = ("answered", "Already answered" if q.get("again") else "Answered", answered_line(rec), rec["id"])
        elif NONCE_RE.match(undone) and self.portal.answers.is_undone(undone) and self.portal.answers.get(undone):
            banner = ("undone", "Undone", undone_line(self.portal.answers.get(undone)), undone)
        elif NONCE_RE.match(q.get("retracted", [""])[0]) and q["retracted"][0] in self.portal.answers.retracted:
            rec = self.portal.answers.get(q["retracted"][0])
            banner = ("ok", "Wait, no", f"{answer_title(rec, 70)}: sent. The desk is told to stop and restore it.")
        elif NONCE_RE.match(q.get("reminded", [""])[0]) and q["reminded"][0] in self.portal.reminders.by_id:
            banner = ("ok", "", reminder_line(self.portal.reminders.by_id[q["reminded"][0]]))
        elif NONCE_RE.match(q.get("poked", [""])[0]) and q["poked"][0] in self.portal.pokes.by_id:
            banner = ("ok", "Poked", f"{one_line(self.portal.pokes.by_id[q['poked'][0]]['title'], 80)}: the desk is "
                                     "asked where it stands; the reply comes under Answers.")
        else:
            marked = q.get("acked", q.get("lowered", [""]))[0]
            rec = self.portal.answers.marks_by_id.get(marked) if NONCE_RE.match(marked) else None
            if rec is not None and not self.portal.answers.is_undone(marked):
                banner = ("mark", rec, ("Already acknowledged" if rec["type"] == "ack" else "Already lowered")
                          if q.get("again") else None)
        self._send(200, self.portal.page(time.time(), saved=saved, banner=banner), "text/html; charset=utf-8")

    do_HEAD = do_GET

    def _review(self, rest, query):

        ident, _, doc = rest.partition("/")
        now = time.time()
        ask = next((a for a in self.portal.waiting(now) if is_review(a) and anchor(a.get("id")) == ident), None)
        if doc not in ("", "doc") or ask is None:
            page = self.portal.page(now, banner=("err", "", "That meeting review is not open (all decided, or "
                                                            "withdrawn). Its items are in the meeting's ledger."))
            return self._send(404, page, "text/html; charset=utf-8")
        f = (parse_qs(query).get("f") or [""])[0]
        self._send(200, self.portal.review_page(ask, now, f, doc == "doc"), "text/html; charset=utf-8")

    def do_OPTIONS(self):

        if self._allowed():
            self._deny(405, "OPTIONS", "Method not allowed\n")

    def _events(self, query):

        if not not_cross_site(self.headers, self.portal.cfg):
            return self._deny(403, f"cross-site stream (origin {self.headers.get('Origin')!r:.80})")
        token = parse_qs(query).get("token", [""])[0]
        if check_token(self.portal.key, token, time.time()) is None:
            return self._deny(403, "stream without a good token", "This page is stale: reload it.\n")
        flow_channel = parse_qs(query).get("flow") == ["1"]
        watcher = self.portal.flow_watcher if flow_channel else self.portal.watcher
        name = b"flow" if flow_channel else b"changed"
        if self.command == "HEAD":
            return self._send(200, b"", "text/event-stream; charset=utf-8")
        if not watcher.join():
            return self._busy()
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"retry: 3000\n\n")

            self.wfile.write(f"event: build\ndata: {self.portal.build}\n\n".encode())
            sent = None
            end = time.monotonic() + STREAM_SECONDS
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    break
                version = watcher.wait(sent, min(HEARTBEAT, left))
                if version is None:
                    break
                if version != sent:
                    self.wfile.write(b"event: " + name + f"\ndata: {version}\n\n".encode())
                    sent = version
                elif time.monotonic() < end:
                    self.wfile.write(b": keep-alive\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            watcher.leave()

    def _busy(self):
        log(f"/events refused (503): {self.portal.watcher.cap} streams already open")
        self.close_connection = True
        self._send(503, "Too many open pages\n", extra={"Retry-After": "10", "Connection": "close"})

    def _attachment(self, name):

        found = self.portal.attachments.find(name)
        if found is None:
            return self._send(404, "Not found\n")
        path, ctype = found
        try:
            data = path.read_bytes()
        except OSError:
            return self._send(404, "Not found\n")
        self._send(200, data, ctype, extra={"Content-Disposition": "inline"})

    def do_POST(self):
        with contextlib.ExitStack() as self._uploads:
            try:
                return self._post()
            finally:
                self._uploads = None

    def _post(self):
        self._body_read = False
        self._drain_max = MAX_BODY
        if not self._allowed():
            return
        if self.path.startswith("/voice-review/"):
            return self._voice_review_post(self.path.removeprefix("/voice-review/"))
        self._drain_max = MAX_UPLOAD
        if self.path.startswith("/shortcut/"):
            self.connection.settimeout(SLOW_WINDOW)
            try:
                return self._shortcut_post()
            finally:
                self.connection.settimeout(SOCKET_TIMEOUT)
        if self.path not in ASK_WRITES + REVIEW_BULK + ("/note", "/undo", "/retract", "/reminder", "/poke",
                             "/push/subscribe", "/push/test", "/chat", "/confirm-speakers"):
            return self._deny(404, "unknown path", "Not found\n")
        if not same_origin(self.headers, self.portal.cfg):
            return self._deny(403, f"cross-origin post (origin {self.headers.get('Origin')!r:.80})")
        ctype = self.headers.get("Content-Type") or ""
        mtype = ctype.split(";")[0].strip().lower()
        multipart = mtype == "multipart/form-data" and self.path in ("/note", "/answer")
        if mtype != "application/x-www-form-urlencoded" and not multipart:
            return self._deny(415, "not a form post", "Expected a form post\n")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._deny(411, "no length", "Length required\n")
        if multipart and self.path == "/note":
            return self._stream_note_post(ctype, length)
        limit = MAX_UPLOAD if multipart else MAX_REMINDER_BODY if self.path == "/reminder" else MAX_BODY
        if not 0 < length <= limit:
            self._drain_max = 0
            return self._deny(413, f"body of {length} bytes",
                              f"Too large: at most {limit // 1048576 or limit // 1024} {'MB' if multipart else 'KB'} "
                              "per post.\n")
        self._body_read = True
        raw = self.rfile.read(length)
        files, audio = [], None
        try:
            if multipart:
                form, files, audio = form_from_parts(parse_multipart(raw, boundary_of(ctype)))
                del raw
                if audio is not None:
                    raise ValueError("a voice memo goes with a note")
            else:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=10)
                if any(len(v) > 1 for v in form.values()):
                    return self._deny(400, "repeated field", "Bad form\n")
                form = {k: v[0] for k, v in form.items()}
        except (UnicodeDecodeError, ValueError):
            return self._deny(400, "unreadable form", "Bad form\n")
        return self._form_post(form, files)

    def _stream_note_post(self, ctype, length):
        limit = self.portal.cfg.meeting_max
        if not 0 < length <= limit + MAX_UPLOAD:
            self._drain_max = 0
            return self._deny(413, f"body of {length} bytes", audio_limit_message(limit) + "\n")
        self._body_read = True
        self.connection.settimeout(SLOW_WINDOW)
        body = Body(self.rfile, length)
        try:
            form, files, sink, empty_audio = stream_note_form(
                body, boundary_of(ctype),
                lambda: self._uploads.enter_context(self._audio_upload(length)), limit)
        except CutShort:
            self.close_connection = True
            return
        except ValueError:
            body.drain()
            return self._deny(400, "unreadable form", "Bad form\n")
        except Invalid as exc:
            body.drain()
            return self._error_page(exc.status, time.time(), str(exc))
        finally:
            self.connection.settimeout(SOCKET_TIMEOUT)
        return self._form_post(form, files, sink, empty_audio=empty_audio)

    def _form_post(self, form, files, sink=None, *, empty_audio=False):
        now = time.time()
        nonce = check_token(self.portal.key, form.get("token"), now)
        if nonce is None:
            return self._deny(403, "bad or expired form token", "This form is stale: reload the page.\n")
        if self.path == "/undo":
            return self._undo(form, now)
        if self.path in REVIEW_BULK:
            return self._agents(form, nonce, now)
        if self.path == "/retract":
            return self._retract(form, nonce, now)
        if self.path in ASK_WRITES:
            return self._ask_post(form, nonce, now, files)
        if self.path == "/reminder":
            return self._reminder(form, nonce, now)
        if self.path == "/confirm-speakers":
            return self._confirm_speakers(form, now)
        if self.path == "/poke":
            return self._poke(form, nonce, now)
        if self.path == "/chat":
            return self._chat(form, nonce, now)
        if self.path == "/push/subscribe":
            return self._subscribe(form, now)
        if self.path == "/push/test":
            return self._push_test(nonce, now)
        try:
            if empty_audio:
                raise Invalid("That recording was empty. Choose another recording or save the note without audio.", 415)
            images = check_images(files)
            voice, filename = None, None
            if sink is not None:
                if form.get("meeting") == "1":
                    name = recording_filename(sink.filename)
                    filename = name if filename_speakers(name) else None
                ext = audio_type(sink.head)
                if ext is None:
                    raise Invalid(BAD_AUDIO, 415)
                sink.finish()
                voice = ext, sink.path
        except Invalid as exc:
            log(f"{self.path} upload refused ({exc.status})")
            if wants_json(self.headers):
                return self._error_page(exc.status, now, str(exc))
            page = self.portal.page(now, error=str(exc), draft=form, token=form["token"])
            return self._send(exc.status, page, "text/html; charset=utf-8")
        desks = {d["id"]: d for d in read_desks(self.portal.cfg.hq)}
        for_desk = None
        try:
            if form.get("desk"):
                for_desk = desks.get(form["desk"])
                if for_desk is None:
                    raise Invalid("That desk is not in the desk list any more.")
            if form.get("re"):
                line = next((h for h in read_digest(self.portal.cfg.hq).get("happened") or []
                             if h["uid"] == form["re"]), None)
                if line is None or for_desk is None or line["desk"]["id"] != for_desk["id"]:
                    raise Invalid("That digest line is not in the portal any more: reload.")
                if not form.get("text", "").strip():
                    raise Invalid("Type the reply first.")
                form["text"] = form["text"].strip() + digest_reply_quote(line)
            entry, created = self.portal.notes.save(nonce, form.get("text", ""), form.get("due"), for_desk,
                                                    now, images, voice, meeting=form.get("meeting") == "1",
                                                    living_with=form.get("living_with") == "1", filename=filename)
        except Invalid as exc:
            if wants_json(self.headers):
                return self._error_page(exc.status, now, str(exc))
            page = self.portal.page(now, error=str(exc), draft=form, token=form["token"])
            return self._send(exc.status, page, "text/html; charset=utf-8")
        if not created:
            log("repeat post of a saved note; not written again")
        if wants_json(self.headers):

            return self._json(200, {"ok": True, "kind": "saved", "nonce": entry["nonce"], "again": not created,
                                    "token": issue_token(self.portal.key, now), "status": sent_line(entry)})
        self._send(303, "Saved\n", extra={"Location": f"/?saved={entry['nonce']}"})


    def _shortcut_ok(self):
        if shortcut_client(self.headers, self.portal.cfg):
            return True
        self._deny(403, f"not the Shortcut (client {self.headers.get('X-HQ-Client')!r:.20}, origin "
                        f"{self.headers.get('Origin')!r:.80}, site {self.headers.get('Sec-Fetch-Site')!r:.20})")
        return False

    def _shortcut_get(self, path):

        if not self._shortcut_ok():
            return
        if path == "/shortcut/desks":
            desks = shortcut_desks(read_desks(self.portal.cfg.hq))
            return self._json(200, {"v": 1, "request": str(uuid.uuid4()), "desks": desks,
                                    "choices": {d["label"]: d["id"] for d in desks}})
        job = path[len("/shortcut/voice/"):] if path.startswith("/shortcut/voice/") else ""
        entry = self.portal.notes.by_nonce.get(job) if NONCE_RE.match(job) else None
        if entry is None or not entry.get("voice"):
            return self._deny(404, "no such job", "No such job.")
        data = read_voice_job(self.portal.cfg.state, job) or {}
        self._json(200, {"v": 1, "job": job, "status": data.get("status") or "transcribing",
                         "for": self._shortcut_label(entry, data), "delivered_at": data.get("delivered_at"),
                         "speakers": entry["voice"].get("speakers", SPEAKERS_AUTO)})

    def _shortcut_label(self, entry, job):

        label, full = entry.get("for"), job.get("for") or ""
        if not label:
            return SHORTCUT_HQ["label"]
        if not (full.startswith(label + " (") and full.endswith(")")):
            return label
        desk = full[len(label) + 2:-1]
        listed = {d["id"]: d["label"] for d in shortcut_desks(read_desks(self.portal.cfg.hq))}
        return listed.get(desk) or f"{label} ({desk.split(':', 1)[0]})"

    def _shortcut_post(self):

        path, _, query = self.path.partition("?")
        if path != "/shortcut/voice":
            return self._deny(404, "unknown path", "Not found.")
        if not self._shortcut_ok():
            return
        try:
            q = {key: values[0] for key, values in parse_qs(query, keep_blank_values=True, max_num_fields=10).items()}
        except ValueError:
            q = {}
        request = (q.get("request") or "").lower()
        if not UUID_RE.match(request):
            return self._deny(400, "bad request id", "request must be the uuid from /shortcut/desks.",
                              "bad_request_id")
        nonce, now, cfg = request_nonce(request), time.time(), self.portal.cfg
        entry = self.portal.notes.by_nonce.get(nonce)
        if entry is not None:
            return self._shortcut_retry(entry)
        requested_speakers = q.get("speakers", SPEAKERS_AUTO)
        if requested_speakers != SPEAKERS_AUTO and not re.fullmatch(r"[1-9]|10", requested_speakers):
            return self._deny(400, "invalid speaker count", "Choose 1 to 10 speakers or Automatic.", "bad_speakers")
        speakers = SPEAKERS_AUTO if requested_speakers == SPEAKERS_AUTO else int(requested_speakers)
        for_desk = None
        if (q.get("desk") or "hq") != "hq":
            for_desk = next((d for d in read_desks(cfg.hq) if d["id"] == q["desk"]), None)
            if for_desk is None:
                return self._deny(400, "unknown desk", "That desk is not in the desk list any more.", "bad_desk")
        try:
            length, boundary = self._shortcut_body()
        except ValueError as exc:
            return self._deny(*exc.args)
        if boundary == "":
            return self._deny(400, "bad shortcut form", "Send one audio file and an optional note.", "bad_form")
        self._body_read = True
        body = Body(self.rfile, length)
        try:
            sink = self._uploads.enter_context(self._audio_upload(length))
        except Invalid as exc:
            self._body_read = False
            self._drain_max = REFUSAL_DRAIN
            return self._deny(exc.status, f"no room for {length} bytes", str(exc), "no_space")
        try:
            note = stream_shortcut_form(body, boundary, sink) if boundary else stream_raw(body, sink)
        except CutShort as exc:
            log(f"shortcut memo {nonce[:8]} cut short after {body.received()} of {length} bytes "
                f"({one_line(str(exc), 60)}); nothing kept")
            self.close_connection = True
            return
        except NoteTooLarge:
            self._drained = body.drain()
            return self._deny(400, "shortcut note too large", "The note must be at most 16 KiB.", "bad_note")
        except ValueError:
            self._drained = body.drain()
            return self._deny(400, "bad shortcut form", "Send one audio file and an optional note.", "bad_form")
        digest = sink.finish()
        ext = audio_type(sink.head) if sink.size else None
        if ext is None:
            reason = "unsupported audio signature" if sink.size else "empty audio body"
            return self._deny(400, f"bad audio ({reason})",
                              "Share the actual recording file from Voice Memos. A title, link or transcript is not "
                              "audio. Supported files include m4a, mp3, wav, WebM, Ogg, AAC and FLAC.", "bad_audio")
        try:
            text = note.decode("utf-8")
            entry, created = self.portal.notes.save_voice(
                nonce, "note", text, None, for_desk, now, (), (ext, sink.path), speakers,
                q.get("title"), digest=digest, engine=ENGINE_CLOUD, filename=sink.filename or q.get("filename"),
                shortcut=True, meeting=q.get("meeting") == "1")
        except UnicodeDecodeError:
            return self._deny(400, "bad shortcut note encoding", "The note must be UTF-8.", "bad_note")
        except Invalid as exc:
            return self._deny(400, "bad shortcut note", str(exc), "bad_note")
        if not created:
            return self._shortcut_answer_retry(entry, digest)
        log(f"shortcut memo {nonce[:8]} saved ({sink.size / 1048576:.1f} MB)")
        self._shortcut_job(201, entry)

    @contextlib.contextmanager
    def _audio_upload(self, length):
        queue, att = self.portal.cfg.state / VOICE_QUEUE, self.portal.notes.attachments.dir
        for folder in (queue, att):
            private_attachments(folder)
        if not reserve_space((queue, att), length):
            raise Invalid(f"The server is short of disk space; it keeps {DISK_FLOOR // 1024 ** 3} GB free.", 507)
        sink = None
        try:
            sink = AudioSink(queue / f"{UPLOAD_PREFIX}{secrets.token_hex(8)}")
            yield sink
        finally:
            try:
                if sink:
                    sink.discard()
            finally:
                release_space(length - (sink.size if sink else 0))

    def _shortcut_body(self):

        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            raise ValueError(411, "no length", "Content-Length is required.")
        if length > self.portal.cfg.meeting_max:
            self._drain_max = REFUSAL_DRAIN
            raise ValueError(413, f"body of {length} bytes",
                             f"At most {self.portal.cfg.meeting_max // 1048576} MB per recording.")
        content_type = self.headers.get("Content-Type", "")
        if content_type.partition(";")[0].strip().lower() != "multipart/form-data":
            return length, None
        try:
            return length, boundary_of(content_type)
        except ValueError:
            return length, ""

    def _shortcut_retry(self, entry):

        try:
            length, boundary = self._shortcut_body()
        except ValueError:
            self._drain_max = REFUSAL_DRAIN
            self._drain()
            self.close_connection = True
            return self._shortcut_answer_retry(entry, None)
        self._body_read = True
        body, sink, digest = Body(self.rfile, length), AudioSink(), None
        try:
            if boundary == "":
                raise ValueError("no usable boundary")
            note = stream_shortcut_form(body, boundary, sink) if boundary else stream_raw(body, sink)
            if sink.size and audio_type(sink.head) and note_fits(note):
                digest = sink.finish()
        except CutShort as exc:
            log(f"shortcut memo {entry['nonce'][:8]} retry cut short ({one_line(str(exc), 60)})")
            self.close_connection = True
            return
        except ValueError:
            if not body.drain():
                self.close_connection = True
                return
        return self._shortcut_answer_retry(entry, digest)

    def _shortcut_answer_retry(self, entry, digest):

        first = (entry.get("voice") or {}).get("sha256")
        if first and digest and first != digest:
            return self._deny(409, "request id reused for other audio",
                              "That request id was already used for another recording; get a new one from "
                              "/shortcut/desks.")
        log(f"shortcut memo {entry['nonce'][:8]} repeated, not saved again")
        return self._shortcut_job(200, entry)

    def _shortcut_job(self, status, entry):
        self._json(status, {"v": 1, "job": entry["nonce"], "status": "transcribing",
                            "status_url": f"/shortcut/voice/{entry['nonce']}"},
                   {"Connection": "close"} if self.close_connection else None)

    def _voice_review_post(self, action):
        app = self.portal.voice_review
        if app is None:
            return self._deny(404, "voice review disabled", "Not found\n")
        if not same_origin(self.headers, self.portal.cfg):
            return self._deny(403, "cross-origin voice review")
        token = self.headers.get("X-Voice-Review")

        page_id = check_token(self.portal.key, token, time.time())
        if page_id is None:
            self.close_connection = True
            return self._json(403, {"error": "This voice review page expired. Reload it to begin again.",
                                    "reload": True})
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._deny(411, "voice review length required")
        if not 0 <= length <= voice_review.MAX_AUDIO or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self._json(413, {"error": "Invalid voice review frame size."})
        self._body_read = True
        raw = self.rfile.read(length)
        if len(raw) != length:
            return self._json(400, {"error": "Incomplete voice review frame."})
        try:
            owner = (self.headers["Tailscale-User-Login"].strip().lower(), client_ip(self.headers), page_id)
            return self._json(200, app.request(owner, action, raw, self.headers.get("X-Voice-Epoch")))
        except ValueError as exc:
            return self._json(409, {"error": str(exc)})

    def _json(self, status, payload, extra=None):
        return self._send(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8", extra)

    def _error_page(self, status, now, message):
        if wants_json(self.headers):
            return self._json(status, {"ok": False, "error": message, "toast": render_banner("err", "", message)})
        page = self.portal.page(now, banner=("err", "", message))
        return self._send(status, page, "text/html; charset=utf-8")

    def _review_receipt(self, rec, now, form):
        iid = rec.get("item")
        if iid is None or (form or {}).get("back") == "item":
            return {}
        cfg, answers = self.portal.cfg, self.portal.answers
        version = page_version(self.portal.watcher.paths)
        ask = next((a for a in self.portal.waiting(now) if a["id"] == rec["ask_id"] and is_review(a)), None)
        if ask is None:
            return {}
        rows = review_items(ask, answers.all(), read_delivery(cfg.hq), dict(answers.retracted), now)
        pair = next(((it, v) for it, v in rows if it["id"] == iid and v["state"] != "superseded"), None)
        if pair is None:
            return {}
        it, v = pair
        names = [n.strip().lower() for n in cfg.owner_names if n.strip()]
        v["yours"] = bool(names) and is_yours(it, names)
        tokens = self.portal.tokens(now)
        if v["state"] == "open":
            people = [p for p in ask["review"].get("participants") or [] if isinstance(p, str)]
            row = render_review_item(ask, it, v, next(tokens), people, read_desks(cfg.hq), False,
                                     reply_undo=lambda: next(tokens))
        else:
            row = render_review_strip(ask, it, v, next(tokens), next(tokens), next(tokens),
                                      token=lambda: next(tokens))
        return {"review_row": row, "review_version": version}

    def _answered(self, rec, created, now, form=None):

        again = not created
        if rec.get("item") is not None:
            if not wants_json(self.headers):
                return self._send(303, "Answered\n", extra={"Location": back_to(form, rec)})
            return self._json(200, {"ok": True, "kind": "answered", "id": rec["id"], "ask": rec["ask_id"],
                                    "item": rec["item"], "again": again, **self._review_receipt(rec, now, form)})
        if not wants_json(self.headers):
            return self._send(303, "Answered\n", extra={"Location": back_to(
                form, rec, f"/?answered={rec['id']}{'&again=1' if again else ''}")})
        left_ms = int((rec["at_ms"] / 1000 + UNDO_SECONDS - now) * 1000)
        left = left_ms // 1000
        token = issue_token(self.portal.key, now) if left_ms > 0 and not self.portal.answers.is_undone(rec["id"]) else None

        strip = render_strip(rec, token, issue_token(self.portal.key, now), left_ms if token else 0)
        return self._json(200, {"ok": True, "kind": "answered", "id": rec["id"], "ask": rec["ask_id"],
                                "again": again, "undo_left": max(0, left) if token else 0,
                                "undo_left_ms": max(0, left_ms) if token else 0, "strip": strip})

    def _ask_post(self, form, nonce, now, files):
        kind = self.path[1:]
        ask_id = form.get("ask")
        ledger = self.portal.answers


        try:
            with ledger.lock:
                rec = ledger.get(nonce)
                created = False
                if rec is not None:

                    if rec["type"] != kind or rec["ask_id"] != ask_id or rec.get("item") != form.get("item"):
                        raise Invalid("That form was already used. Reload.", 409)
                else:
                    ask = next((a for a in self.portal.waiting(now) if a["id"] == ask_id), None)
                    if ask is None:
                        raise Invalid(STALE_ASK, 409)
                    if ((form.get("asked_at") or ask.get("mac_run"))
                            and form.get("asked_at") != answer_form_stamp(ask)):
                        raise Invalid("That question changed since this page was loaded. Reload.", 409)
                    if kind == "answer":
                        rec, created = self._answer(form, nonce, ask, now, check_images(files))
                    else:
                        rec, created = self._mark(kind, nonce, ask, now)
        except Invalid as exc:
            return self._error_page(exc.status, now, str(exc))
        if kind == "answer":
            log(f"answer {rec['id'][:8]} {'recorded' if created else 'already there'} for {rec.get('key')}")
            return self._answered(rec, created, now, form)
        return self._marked(kind, form, rec, created, now)

    def _answer(self, form, nonce, ask, now, images):
        if form.get("item") is not None:
            return self._answer_item(form, nonce, ask, now, images)
        if is_review(ask):
            raise Invalid("That is a meeting review: answer each item on its card. Reload.", 409)
        rec, created = self.portal.answers.answer(
            nonce, ask, form.get("choice"), form.get("text"), now,
            (self.headers.get("Tailscale-User-Login") or "").strip().lower(), client_ip(self.headers), images)
        if not created:
            raise Invalid(STALE_ASK, 409)
        return rec, created

    def _answer_item(self, form, nonce, ask, now, images):

        if not is_review(ask) or images:
            raise Invalid("That is not a meeting review. Reload.")
        st = (ask["review"].get("state") or {}).get(form["item"]) or {}
        try:
            return self.portal.answers.answer_item(
                nonce, ask, form["item"], form.get("choice"), form.get("text"), form.get("review_rev"), now,
                (self.headers.get("Tailscale-User-Login") or "").strip().lower(), client_ip(self.headers),
                st.get("answer_id") if st.get("state") in REVIEW_FINAL else None)
        except Invalid as exc:
            if "Reload" in str(exc) or "Wait, no" in str(exc):
                raise Invalid(str(exc), 409) from exc
            raise

    def _mark(self, kind, nonce, ask, now):
        if priority_of(ask) != 1:
            raise Invalid("That question is not urgent any more. Reload.", 409)
        try:
            return self.portal.answers.mark(
                kind, nonce, ask, now, (self.headers.get("Tailscale-User-Login") or "").strip().lower(),
                client_ip(self.headers))
        except Invalid as exc:
            raise Invalid(str(exc), 409) from exc

    def _marked(self, kind, form, rec, created, now):
        log(f"{kind} {rec['id'][:8]} {'recorded' if created else 'repeated, not recorded'} for {rec.get('key')}")
        again = not created
        param = "acked" if kind == "ack" else "lowered"
        if not wants_json(self.headers):
            return self._send(303, "Recorded\n", extra={"Location": back_to(
                form, rec, f"/?{param}={rec['id']}{'&again=1' if again else ''}")})
        left = int(rec["at_ms"] / 1000 + UNDO_SECONDS - now)
        token = issue_token(self.portal.key, now) if left > 0 else None
        lead = ("Already acknowledged" if kind == "ack" else "Already lowered") if again else None
        return self._json(200, {"ok": True, "kind": param, "id": rec["id"], "ask": rec["ask_id"], "again": again,
                                "to": rec.get("to"), "undo_left": max(0, left) if token else 0,
                                "toast": mark_banner(rec, now, token, lead)})

    def _confirm_speakers(self, form, now):
        note = form.get("note") or ""
        state = self.portal.cfg.state
        if not NONCE_RE.fullmatch(note) or note not in self.portal.notes.by_nonce:
            return self._error_page(404, now, "Recording not found.")
        marker, lock_path = speaker_decision(state, note)
        if not lock_path.parent.is_dir():
            return self._error_page(409, now, "No speaker proposal for this note.")
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            job = read_voice_job(state, note) or {}
            if not marker.exists():
                if not job.get("proposed_speakers") or any(job.get(k) for k in (
                        "create_sent_at", "transcript_id", "failed")):
                    return self._error_page(409, now, "The proposal is no longer available to confirm.")
                marker.parent.mkdir(exist_ok=True, mode=0o700)
                write_file(marker.parent, marker.name, b"confirmed\n")
        return self._send(303, "Confirmed\n", extra={"Location": f"/#n-{note}"})

    def _poke(self, form, nonce, now):

        rec, created = self.portal.pokes.by_id.get(nonce), False
        if rec is None:
            note = self.portal.notes.by_nonce.get(form.get("note") or "")
            if note is None or self.portal.notes.state_of(note)[0] not in ("new", "sent", "triaged"):
                return self._error_page(409, now, "That note is not in HQ's inbox any more. Reload.")
            try:
                rec, created = self.portal.pokes.poke(nonce, note, now)
            except Invalid as exc:
                return self._error_page(exc.status, now, str(exc))
        log(f"poke {rec['id'][:8]} on note {rec['note'][:8]} {'recorded' if created else 'repeated, not recorded'}")
        if not wants_json(self.headers):
            return self._send(303, "Poked\n", extra={"Location": f"/?poked={rec['id']}"})
        return self._json(200, {"ok": True, "kind": "poked", "id": rec["id"], "note": rec["note"], "again": not created,
                                "toast": render_banner("ok", "Poked", f"{one_line(rec['title'], 80)}: the desk is asked "
                                                       "where it stands; the reply comes under Answers.",
                                                       key="p" + rec["id"])})

    def _chat(self, form, nonce, now):

        if not chat_ready():
            return self._error_page(409, now, "Chat opens once Telegram is set up.")
        d = {x["id"]: x for x in read_desks(self.portal.cfg.hq)}.get(form.get("desk") or "")
        if d is None:
            return self._error_page(409, now, "That desk is not in the desk list any more. Reload.")
        q = self.portal.cfg.state / CHAT_QUEUE
        machine, _, path = d["id"].partition(":")

        rid = hashlib.sha256(f"{nonce}\0{d['id']}".encode()).hexdigest()[:24]
        result = read_chat_result(q / "done" / f"{rid}.json")
        if not (result or {}).get("ok"):
            try:
                rid = self._chat_ask(q, rid, machine, path, d, now)
            except OSError as exc:
                log(f"chat {rid[:8]} for {d['id']}: could not queue: {exc}")
                return self._error_page(503, now, f"{d['label']}: the portal could not ask for the chat. Try again.")
            end = time.monotonic() + CHAT_WAIT
            while (result := read_chat_result(q / "done" / f"{rid}.json")) is None and time.monotonic() < end:
                time.sleep(CHAT_POLL)
        if result is None:
            return self._error_page(504, now, f"{d['label']}: Telegram did not answer in time. Try again.")
        url = result.get("url")
        if result.get("ok") and isinstance(url, str) and TME_URL.fullmatch(url):
            log(f"chat {rid[:8]}: {d['id']} -> {url}")
            if wants_json(self.headers):
                return self._json(200, {"ok": True, "url": url})
            return self._send(303, "Opening Telegram\n", extra={"Location": url})
        why = one_line(str(result.get("message") or "Could not open the chat."), 300)
        log(f"chat {rid[:8]}: {d['id']}: {why}")
        return self._error_page(409, now, why)

    @staticmethod
    def _chat_ask(q, rid, machine, path, d, now):

        with CHAT_LOCK:
            Handler._chat_expire(q)
            pending = Handler._chat_pending(q, machine, path)
            if pending:
                return pending
            (q / "new").mkdir(parents=True, exist_ok=True)
            (q / "done").mkdir(parents=True, exist_ok=True)
            (q / "done" / f"{rid}.json").unlink(missing_ok=True)
            write_file(q / "new", f"{rid}.json", json.dumps(
                {"id": rid, "machine": machine, "path": path, "label": d["label"], "at": iso(now)}).encode())
            log(f"chat {rid[:8]} queued for {d['id']}")
            return rid

    @staticmethod
    def _chat_expire(q):

        stale = time.time() - CHAT_EXPIRE
        for f in (q / "new").glob("*.json") if (q / "new").is_dir() else []:
            with contextlib.suppress(OSError):
                if f.stat().st_mtime < stale:
                    f.unlink()
                    log(f"chat {f.stem[:8]}: expired, no one served it")

    @staticmethod
    def _chat_pending(q, machine, path):

        stale = time.time() - CHAT_EXPIRE
        for f in sorted((q / "new").glob("*.json")):
            try:
                if f.stat().st_mtime < stale:
                    continue
            except OSError:
                continue
            req = read_chat_result(f)
            if req and (req.get("machine"), req.get("path")) == (machine, path):
                return f.stem
        return None

    def _reminder(self, form, nonce, now):

        rec, created = self.portal.reminders.by_id.get(nonce), False
        kind = (rec or {}).get("type") or form.get("do")
        if kind in ("edit", "comment"):
            return self._reminder_edit(form, nonce, now)
        if rec is None:
            if kind not in ("done", "snooze", "when", "none"):
                return self._error_page(400, now, "Tap Done or Snooze.")
            due_items, asking, withdrawn = self.portal.reminder_groups(self.portal.notes.all())
            if kind in ("when", "none"):
                shown = next(({"id": n["nonce"], "due": None, "title": n["title"]}
                              for n in asking
                              if n["nonce"] == form.get("id")), None)
            else:
                due = form.get("due") or None
                items = due_items + (withdrawn if kind == "done" else [])
                shown = next((r for r in items if r["id"] == form.get("id") and r.get("due") == due), None)
            if shown is None:
                return self._error_page(409, now, "That reminder is not due any more. Reload.")
            try:
                to = (snooze_date(form.get("to"), now) if kind == "snooze" else
                      when_date(form.get("to"), now) if kind == "when" else None)
                rec, created = self.portal.reminders.tap(nonce, kind, shown, to, now)
            except Invalid as exc:
                return self._error_page(exc.status, now, str(exc))
        log(f"reminder {rec['note'][:8]} {rec['type']} {'recorded' if created else 'repeated, not recorded'}")
        if not wants_json(self.headers):
            return self._send(303, "Recorded\n", extra={"Location": f"/?reminded={rec['id']}"})
        return self._json(200, {"ok": True, "kind": "reminder", "id": rec["id"], "note": rec["note"],
                                "again": not created,
                                "toast": render_banner("ok", "", reminder_line(rec), key="r" + rec["id"])})

    def _shown(self, form, withdrawn=True):

        due = form.get("due") or None
        due_items, _, gone = self.portal.reminder_groups(self.portal.notes.all())
        items = due_items + (gone if withdrawn else [])
        return next((r for r in items if r["id"] == form.get("id") and r.get("due") == due), None)

    def _reminder_edit(self, form, nonce, now):

        portal = self.portal
        rec = portal.reminders.by_id.get(nonce)
        shown = None
        if rec is None:
            shown = self._shown(form)
            if shown is None:
                return self._error_page(409, now, "That reminder is not due any more. Reload.")
            if shown.get("desk_pending"):
                return self._error_page(409, now, "Wait for the next reminder update before editing or commenting.")
        else:
            shown = {"id": rec["note"], "due": rec["due"], "title": rec.get("title"), "desk": rec.get("desk")}
        note = portal.notes.by_nonce.get(shown["id"]) or {}
        try:
            before = str(shown.get("text") or note.get("text") or "").strip()
            if rec is None:
                text = clean_text(form.get("text") or "") if (form.get("text") or "").strip() else None
                if text is not None and hashlib.sha256(text.encode()).hexdigest() == form.get("base"):
                    text = None
                text = None if text is None or text == before else text
                comment = CONTROL_RE.sub("", (form.get("comment") or "").replace("\r\n", "\n")).strip() or None
                if comment and len(comment) > MAX_TEXT:
                    raise Invalid(f"That comment is {len(comment)} characters; the limit is {MAX_TEXT}.")
                if not text and not comment:
                    raise Invalid("Change the reminder's text or write a comment first.")
            else:
                text, comment = rec.get("text"), rec.get("comment")
            for_desk = reminder_desk(shown.get("desk"))

            body = clean_text(reminder_note(shown, before, text, comment, for_desk and for_desk["label"]))

            def file_note(note_nonce):
                portal.notes.save(note_nonce, body, None, for_desk, now, about=shown["id"])
            rec, created = portal.reminders.edit(nonce, shown, text, comment, file_note, now)
        except Invalid as exc:
            return self._error_page(exc.status, now, str(exc))
        log(f"reminder {rec['note'][:8]} {rec['type']} {'recorded' if created else 'repeated, not recorded'}")
        if not wants_json(self.headers):
            return self._send(303, "Recorded\n", extra={"Location": f"/?reminded={rec['id']}"})
        notes = portal.notes.all()
        due_items, asking, gone = portal.reminder_groups(notes)
        fresh = next((r for r in due_items + gone if r["id"] == rec["note"]), None)
        tokens = portal.tokens(now)
        card = render_due_card(fresh, portal.notes.by_nonce.get(rec["note"]) or {}, now, tokens) if fresh else ""
        revived = next((n for n in asking if n["nonce"] == rec["note"]), None)
        panel = ""
        if revived:
            card = render_when_card(revived, now, tokens)
            panel = render_reminders(asking, due_items, {n["nonce"]: n for n in notes}, now, tokens, gone)
        return self._json(200, {"ok": True, "kind": "reminder_edit", "id": rec["id"], "note": rec["note"],
                                "again": not created, "card": card, "panel": panel,
                                "toast": render_banner("ok", "", reminder_line(rec), key="r" + rec["id"])})

    def _subscribe(self, form, now):

        try:
            devices = self.portal.push.subscribe(form, now)
        except Invalid as exc:
            return self._error_page(exc.status, now, str(exc))
        log(f"push subscription recorded ({devices} device(s))")
        return self._json(200, {"ok": True, "kind": "subscribed", "devices": devices,
                                "toast": render_banner("ok", "Notifications on",
                                                       "Now tap Send test notification to check this device.")})

    def _push_test(self, nonce, now):

        devices = len(active_subscriptions(self.portal.cfg.state))
        if not devices:
            return self._error_page(409, now, "No device has notifications on yet: tap Turn on notifications first.")
        created = self.portal.push.queue_test(nonce, now)
        log(f"push test {nonce[:8]} {'queued' if created else 'repeated, not queued'}")
        text = (f"Sent to {devices} device{'s' if devices != 1 else ''}; it should arrive within a minute. "
                "The result shows under Notifications.")
        if not wants_json(self.headers):
            return self._send(303, "Queued\n", extra={"Location": "/#push"})
        return self._json(200, {"ok": True, "kind": "push_test", "again": not created,
                                "token": issue_token(self.portal.key, now),
                                "toast": render_banner("ok", "Test notification", text, key="t" + nonce)})

    def _agents(self, form, nonce, now):

        ledger = self.portal.answers
        try:
            ask = next((a for a in self.portal.waiting(now) if a["id"] == form.get("ask") and is_review(a)), None)
            if ask is None:
                raise Invalid(STALE_ASK, 409)
            if form.get("asked_at") != answer_form_stamp(ask):
                raise Invalid("That review changed since this page was loaded. Reload.", 409)
            if self.path == "/undo-agents":
                recs = ledger.undo_agents(form.get("bulk") or "", now)
                log(f"confirm {str(form.get('bulk'))[:8]}: {len(recs)} agent items undone")
            else:
                items = [i for i in (form.get("items") or "").split(",") if i]
                if not items or len(items) > REVIEW_BULK_MAX or len(set(items)) != len(items):
                    raise Invalid("No agent items to confirm. Reload.")
                recs, created = ledger.confirm_agents(
                    nonce, ask, items, form.get("review_rev"), now,
                    (self.headers.get("Tailscale-User-Login") or "").strip().lower(), client_ip(self.headers),
                    join=form.get("bulk"))
                log(f"confirm {nonce[:8]}: {len(recs)} agent items {'recorded' if created else 'already there'}")
        except Invalid as exc:
            return self._error_page(409 if "Reload" in str(exc) or "late" in str(exc) else exc.status, now, str(exc))
        where = f"/review/{anchor(ask['id'])}"
        if wants_json(self.headers):
            return self._json(200, {"ok": True, "kind": self.path[1:], "count": len(recs), "location": where})
        return self._send(303, "Recorded\n", extra={"Location": where})

    def _undo(self, form, now):
        try:
            rec = self.portal.answers.undo(form.get("answer") or "", now)
        except Invalid as exc:
            return self._error_page(409, now, str(exc))
        log(f"{rec['type']} {rec['id'][:8]} undone")
        if wants_json(self.headers):

            return self._json(200, {"ok": True, "kind": "undone", "id": rec["id"], "ask": rec["ask_id"],
                                    "token": issue_token(self.portal.key, now), **self._review_receipt(rec, now, form),
                                    "toast": render_banner("undone", "Undone", undone_line(rec),
                                                           key="u" + rec["id"])})
        self._send(303, "Undone\n", extra={"Location": back_to(form, rec, None if rec.get("item") else f"/?undone={rec['id']}")})


    def _retract(self, form, nonce, now):

        aid = form.get("answer") or ""
        try:
            rec, kind = self.portal.answers.retract(nonce, aid, now,
                                                    (self.headers.get("Tailscale-User-Login") or "").strip().lower(),
                                                    client_ip(self.headers))
        except Invalid as exc:
            return self._error_page(409, now, str(exc))
        answer = self.portal.answers.get(aid)
        log(f"answer {aid[:8]} {kind} (Wait, no)")
        if wants_json(self.headers):
            return self._json(200, {"ok": True, "kind": kind, "id": aid, "ask": answer["ask_id"],
                                    "retract": rec["id"] if kind == "retracted" else None, **self._review_receipt(answer, now, form),
                                    "token": issue_token(self.portal.key, now)})
        if answer.get("item") is not None:
            return self._send(303, "Wait, no\n", extra={"Location": back_to(form, answer)})
        self._send(303, "Wait, no\n", extra={"Location": back_to(
            form, answer, f"/?{'retracted' if kind == 'retracted' else 'undone'}={aid}")})


class UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):
        sock, _ = super().get_request()
        sock.settimeout(SOCKET_TIMEOUT)
        return sock, ("local", 0)


class LocalHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True


def make_server(cfg, socket_path=None, port=None):
    Handler.portal = Portal(cfg)
    sweep_partial_uploads(cfg.state)
    if socket_path:
        try:
            os.unlink(socket_path)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            server = UnixHTTPServer(socket_path, Handler)
        finally:
            os.umask(old)
        os.chmod(socket_path, 0o600)
        return server
    return LocalHTTPServer(("127.0.0.1", port), Handler)


def main(argv=None):
    ap = argparse.ArgumentParser(description="HQ portal: the owner's capture page")
    ap.add_argument("--config", required=True)
    ap.add_argument("--hq", required=True, help="the HQ desk folder, e.g. ~/desks/hq")
    ap.add_argument("--state", required=True, help="private state folder (form key, notes.jsonl)")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--socket", help="Unix socket path")
    group.add_argument("--port", type=int, help="TCP port on 127.0.0.1 (testing)")
    args = ap.parse_args(argv)
    cfg = Config.load(args.config, os.path.expanduser(args.hq), os.path.expanduser(args.state))
    server = make_server(cfg, args.socket, args.port)
    log(f"hq portal listening on {args.socket or f'127.0.0.1:{args.port}'}, writing to {cfg.hq / 'INBOX'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
