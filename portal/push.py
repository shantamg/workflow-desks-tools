#!/usr/bin/env python3
'push'

import argparse
import base64
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import struct
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portal  # noqa: E402

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402

RECORD_SIZE = 4096
MAX_PAYLOAD = 3000
JWT_SECONDS = 12 * 3600
REMINDER_TTL = 20 * 3600
TEST_TTL = 600
ANSWER_TTL = 3600
P1_TTL = 24 * 3600
P1_TRIES = 3
TEST_DEADLINE = 600
SEND_TIMEOUT = 15
DIGEST_TTL = 2 * 3600
DIGEST_KEY = __import__("re").compile(r"digest-(daily|weekly)-\d{4}-\d\d-\d\d-\d{4}")
NOTIFY_HOUR = 9


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text):
    text = "".join(str(text).split())
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def raw_public(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def key_paths(state):
    d = Path(state) / "vapid"
    return d, d / "private.pem", d / portal.VAPID_PUBLIC


def init_keys(state):

    d, priv, pub = key_paths(state)
    if priv.is_file():
        key = load_key(state)
        text = b64u(raw_public(key))
        if (pub.read_text().strip() if pub.is_file() else "") != text:
            write_private(pub, text + "\n", 0o644)
        return text, False
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    write_private(priv, pem.decode(), 0o600)
    text = b64u(raw_public(key))
    write_private(pub, text + "\n", 0o644)
    return text, True


def write_private(path, text, mode):
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_key(state):
    _, priv, _ = key_paths(state)
    return serialization.load_pem_private_key(priv.read_bytes(), password=None)


def hkdf_expand_one(prk, info, length):
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload, ua_public, auth_secret, salt=None, as_private=None):

    if len(payload) > RECORD_SIZE - 17:
        raise ValueError("payload too large for one record")
    salt = salt or os.urandom(16)
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = raw_public(as_private)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh_secret = as_private.exchange(ec.ECDH(), ua_key)
    prk_key = hmac.new(auth_secret, ecdh_secret, hashlib.sha256).digest()
    ikm = hkdf_expand_one(prk_key, b"WebPush: info\x00" + ua_public + as_public, 32)
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    cek = hkdf_expand_one(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf_expand_one(prk, b"Content-Encoding: nonce\x00", 12)
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack(">IB", RECORD_SIZE, len(as_public)) + as_public
    return header + ciphertext


def vapid_auth(endpoint, key, sub, now):

    parts = urlsplit(endpoint)
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(now) + JWT_SECONDS,
                              "sub": sub}, separators=(",", ":")).encode())
    signing = f"{head}.{claims}".encode()
    r, s = decode_dss_signature(key.sign(signing, ec.ECDSA(hashes.SHA256())))
    jwt = f"{head}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={b64u(raw_public(key))}"


def post(endpoint, body, headers, timeout=SEND_TIMEOUT):

    parts = urlsplit(endpoint)
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout)
    try:
        conn.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body=body,
                     headers=dict(headers, **{"Content-Length": str(len(body))}))
        resp = conn.getresponse()
        return resp.status, resp.read(2000).decode("utf-8", "replace")[:200]
    finally:
        conn.close()


class Sender:
    def __init__(self, cfg, now, poster=post, clock=None):
        self.cfg, self.now, self.poster = cfg, now, poster
        self.state = cfg.state
        self.clock = clock or (lambda: self.now)
        self.log_path = self.state / portal.PUSH_LOG
        self.key = load_key(self.state)
        self.sub = cfg.origin
        self.history = {}
        for r in portal.read_jsonl(self.log_path):
            self.history.setdefault((r.get("key"), r.get("sub")), []).append(r.get("state"))

    def log(self, **rec):
        rec = dict({"at": portal.iso(self.now)}, **rec)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def due(self, key, sid, tries):

        states = self.history.get((key, sid), [])
        attempts = states.count("attempt")
        if not attempts:
            return True
        outcomes = [s for s in states if s != "attempt"]
        return attempts < tries and len(outcomes) == attempts and set(outcomes) == {"failed"}

    def send(self, kind, key, message, ttl, urgency="normal", tries=1, *, until=None):

        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()[:MAX_PAYLOAD]
        out = []
        for sub in portal.active_subscriptions(self.state):
            sid = sub["sid"]
            if not self.due(key, sid, tries):
                continue
            if until is not None and until <= self.clock():
                break
            self.history.setdefault((key, sid), []).append("attempt")
            self.log(kind=kind, key=key, sub=sid, state="attempt")
            try:
                body = encrypt(payload, unb64u(sub["p256dh"]), unb64u(sub["auth"]))
                if until is not None:
                    remaining = until - self.clock()
                    if remaining <= 0:
                        break
                    ttl = int(remaining)
                status, text = self.poster(sub["endpoint"], body, {
                    "Authorization": vapid_auth(sub["endpoint"], self.key, self.sub, self.now),
                    "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                    "TTL": str(ttl), "Urgency": urgency})
            except (OSError, ValueError, http.client.HTTPException) as exc:
                status, text = None, f"{type(exc).__name__}: {exc}"[:200]
            state = "sent" if status in (200, 201, 202) else "gone" if status in (404, 410) else "failed"
            self.history[(key, sid)].append(state)
            self.log(kind=kind, key=key, sub=sid, state=state, status=status, detail=text if state != "sent" else None)
            portal.log(f"push {kind} {key[:40]} to {sid}: {state} {status}")
            out.append((sid, state))
        return out

    def tests(self):
        queue = self.state / portal.PUSH_QUEUE
        for path in sorted(queue.glob("*.json")) if queue.is_dir() else []:
            try:
                req = json.loads(path.read_text())
            except (OSError, ValueError):
                req = {}
            path.unlink(missing_ok=True)
            rid = str(req.get("id") or path.stem)
            if not portal.NONCE_RE.match(rid):
                continue
            if req.get("kind") == "answer":
                self.told_hq(rid)
                continue
            self.send("test", f"test:{rid}", {"title": "HQ", "body": "Test notification: reminders from the HQ "
                                              "page will arrive like this.", "tag": f"test-{rid[:8]}", "url": "/"},
                      TEST_TTL, "high")

    def told_hq(self, aid):

        rec = next((r for r in portal.read_jsonl(self.state / "answers.jsonl")
                    if r.get("type") == "answer" and r.get("id") == aid and r.get("via") == portal.HQ_ROUTE), None)
        if rec is None:
            return
        term = rec.get("terminal") if isinstance(rec.get("terminal"), dict) else {}
        where = f"{term.get('machine') or '?'}/{term.get('terminal') or '?'}"
        said = f"{rec['choice']}" if rec.get("choice") else "a reply"
        self.send("answer", f"answer:{aid}",
                  {"title": f"HQ recorded your answer · {desk_short(rec)}",
                   "body": portal.one_line(f"{rec.get('key') or '?'}: {said}, told to HQ terminal {where}. "
                                           f"{rec.get('answer') or ''}. Undo or Wait, no in HQ.", 240),
                   "tag": f"answer-{aid[:12]}", "url": f"/#{portal.anchor(aid)}"}, ANSWER_TTL)

    def urgent_asks(self):

        asks, _ = portal.read_asks(self.cfg.hq)
        answered = (portal.Answers(self.cfg).live_ask_ids()
                    if any(a.get("needed_by") for a in asks) else set())
        for a in asks:
            deadline = portal.iso_ts(a.get("needed_by"))
            if deadline is not None:
                if a["id"] not in answered:
                    self.timed_ask(a, deadline)
                continue
            if portal.priority_of(a) != 1:
                continue
            if portal.urgent_of(a)[0] == "acted":
                continue
            title, _ = portal.split_question(a.get("question"))
            ident = portal.anchor(a["id"])
            test = a.get("test") is True
            asked = portal.iso_ts(a.get("asked_at"))
            if test and (asked is None or self.now - asked >= TEST_DEADLINE):
                continue
            head = "TEST" if test else "Urgent"
            self.send("p1", f"p1:{a['id']}:{a.get('asked_at') or ''}",
                      {"title": f"{head} · {desk_short(a)}", "body": portal.one_line(title or "An urgent ask", 180),
                       "tag": f"p1-{ident}", "url": f"/#{ident}", "urgent": True},
                      P1_TTL, "high", P1_TRIES)

    def timed_ask(self, ask, deadline):
        if deadline <= self.clock():
            return
        title, _ = portal.split_question(ask.get("question"))
        ident = portal.anchor(ask["id"])
        key = f"needed-by:{ask['id']}:{ask.get('asked_at') or ''}"
        body = portal.one_line(title or "A time-bound ask", 180)
        for phase, label in (("filed", "Needed by"), ("reminder", "Due soon")):
            if phase == "reminder" and deadline - self.clock() > 15 * 60:
                break
            self.send("needed-by", f"{key}:{phase}",
                      {"title": f"{label} · {desk_short(ask)}", "body": body,
                       "tag": f"needed-by-{ident}-{phase}", "url": f"/#{ident}", "urgent": True},
                      0, "high", until=deadline)

    def urgent_mail(self):

        inbox = self.cfg.hq / "INBOX"
        for path in sorted(inbox.glob("mail-p1-*.md")):
            match = re.fullmatch(r"mail-p1-([a-f0-9]{32})\.md", path.name)
            if not match or path.is_symlink():
                continue
            fields, _ = portal.read_front(path)
            if not fields or (fields.get("from"), fields.get("via"), fields.get("priority")) != (
                    "mail-node (mailcheck)", "mailcheck-urgent", "1"):
                continue
            queued_at = portal.iso_ts(fields.get("queued-at"))
            if queued_at is None or not 0 <= self.now - queued_at < P1_TTL:
                continue
            ref = match[1]
            self.send("p1", f"mail-p1:{ref}",
                      {"title": "HQ", "body": "Urgent mail: open HQ", "tag": f"mail-{ref}",
                       "url": f"/flow?handup={path.name}", "urgent": True},
                      max(1, int(P1_TTL - (self.now - queued_at))), "high", P1_TRIES)

    def digests(self):

        for d in portal.read_digest(self.cfg.hq).get("due") or []:
            until = portal.iso_ts(d.get("until"))
            if not DIGEST_KEY.fullmatch(str(d.get("key") or "")) or until is None or self.now >= until:
                continue
            self.send("digest", f"digest:{d['key']}",
                      {"title": portal.one_line(d.get("title") or "HQ digest", 60),
                       "body": portal.one_line(d.get("body") or "", 480), "tag": d["key"], "url": "/#digest"},
                      max(60, min(DIGEST_TTL, int(until - self.now))), "normal", P1_TRIES)

    def reminders(self):
        local = portal.owner_now(self.now)
        if local.hour < NOTIFY_HOUR:
            return
        today = local.date().isoformat()
        taps = portal.Reminders(self.cfg)
        for r in portal.read_reminders(self.cfg.hq):
            if r["due"] != today or taps.is_closed(r):
                continue
            self.send("reminder", f"reminder:{r['id']}:{r['due']}",
                      {"title": "Reminder", "body": portal.one_line(r.get("title") or "A reminder is due", 180),
                       "tag": f"due-{r['id'][:12]}", "url": f"/#due-{r['id']}"}, REMINDER_TTL)


def desk_short(ask):

    desk = ask.get("desk") or {}
    label = " ".join(portal.CONTROL_RE.sub("", str(desk.get("label") or desk.get("path") or "?")).split())
    return label.rsplit(" / ", 1)[-1].strip() or label


def send_pass(cfg, now=None, poster=post):
    cfg.state.mkdir(parents=True, exist_ok=True)
    _, priv, _ = key_paths(cfg.state)
    if not priv.is_file():

        queue = cfg.state / portal.PUSH_QUEUE
        for path in queue.glob("*.json") if queue.is_dir() else []:
            path.unlink(missing_ok=True)
        portal.log("push: no VAPID key yet (push.py init-keys); nothing sent")
        return 1
    with open(cfg.state / "push.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sender = Sender(cfg, time.time() if now is None else now, poster,
                        clock=time.time if now is None else None)
        sender.urgent_asks()
        sender.urgent_mail()
        sender.digests()
        sender.tests()
        sender.reminders()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="HQ portal: Web Push keys and sender")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init-keys")
    p.add_argument("--state", required=True)
    p = sub.add_parser("send")
    p.add_argument("--config", required=True)
    p.add_argument("--hq", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--now", type=float)
    args = ap.parse_args(argv)
    if args.cmd == "init-keys":
        text, made = init_keys(Path(os.path.expanduser(args.state)))
        print(f"{'made' if made else 'kept'} the VAPID key pair; public key {text[:12]}…")
        return 0
    cfg = portal.Config.load(args.config, os.path.expanduser(args.hq), os.path.expanduser(args.state))
    return send_pass(cfg, args.now)


if __name__ == "__main__":
    sys.exit(main())
