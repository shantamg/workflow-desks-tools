'verify'
import hashlib
import json
import os
import subprocess
import tempfile

NAMESPACE = "hq-answer@v1"
IDENTITY = "hq-portal"
ALLOWED_SIGNERS = "/etc/hq-answer/allowed_signers"
MODE_FILE = "/etc/hq-answer/mode"
MODES = ("shadow", "enforce")
OWNER, DELEGATE = "owner", "owner-agent"
_cache = {}


def canonical(obj):

    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def q_sha256(question, options):

    shown = {"options": list(options or []), "question": question or ""}
    return hashlib.sha256(canonical(shown).encode("utf-8")).hexdigest()


def read_mode(path=MODE_FILE):

    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8").strip()
    except FileNotFoundError:
        return "shadow"
    except (OSError, ValueError):
        return "enforce"
    return text if text in MODES else "enforce"


def verify_signature(signed, sig, allowed_signers=ALLOWED_SIGNERS):

    if not isinstance(signed, str) or not isinstance(sig, str) or "BEGIN SSH SIGNATURE" not in sig:
        return False, "no signature"
    if not os.path.isfile(allowed_signers):
        return False, f"no allowed_signers at {allowed_signers}"
    try:
        with open(allowed_signers, "rb") as f:
            pinned = f.read()
    except OSError as e:
        return False, f"allowed_signers unreadable: {e.strerror}"
    key = hashlib.sha256(b"\0".join([pinned, signed.encode("utf-8"), sig.encode("ascii", "replace")])).hexdigest()
    if key in _cache:
        return _cache[key]
    with tempfile.TemporaryDirectory(prefix="hq-answer-") as tmp:
        sig_path = os.path.join(tmp, "sig")
        with open(sig_path, "w", encoding="ascii", errors="replace") as f:
            f.write(sig)
        try:
            proc = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", allowed_signers, "-I", IDENTITY,
                                   "-n", NAMESPACE, "-s", sig_path], input=signed.encode("utf-8"),
                                  capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"ssh-keygen did not run: {e}"
    out = (False, "bad signature: not by the pinned hq-portal key") if proc.returncode else (True, "signed")
    _cache[key] = out
    return out


def check_answer(ask, ask_id, record, *, allowed_signers=ALLOWED_SIGNERS, revoked=(), allow_delegate=False):

    if not isinstance(record, dict) or not isinstance(record.get("signed"), str):
        return False, None, "unsigned: no portal signature"
    good, why = verify_signature(record["signed"], record.get("sig"), allowed_signers)
    if not good:
        return False, None, why
    try:
        body = json.loads(record["signed"])
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("v") != 1 or body.get("type") != "answer":
        return False, None, "signed, but not a v1 answer record"
    signer = body.get("signer")
    if signer not in (OWNER, DELEGATE):
        return False, signer, f"signed for signer {signer!r}, not the owner"
    if signer == DELEGATE and not allow_delegate:
        return False, signer, "answered by the owner's agent, not by the owner"
    if body.get("ask_id") != ask_id:
        return False, signer, f"signed for ask {body.get('ask_id')!r}, not {ask_id!r}"
    if body.get("asked_at") != ask.get("asked_at"):
        return False, signer, f"the ask was asked again ({ask.get('asked_at')}) after the signed one ({body.get('asked_at')})"
    if body.get("q_sha256") != q_sha256(ask.get("question"), ask.get("options")):
        return False, signer, "the question or its options changed after he answered"
    if not isinstance(body.get("answer"), str) or body["answer"].strip() != str(ask.get("answer") or "").strip():
        return False, signer, "the ask's answer is not the signed answer"
    if body.get("id") in set(revoked):
        return False, signer, "he undid it or took it back (Wait, no)"
    return True, signer, "signed by the portal"
