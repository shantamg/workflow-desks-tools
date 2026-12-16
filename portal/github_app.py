# Review source
'github app'
import contextlib
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import parse_qs, quote

PAGE = "/github-app/personal"
DONE = PAGE + "/done"
MACHINE = ""
OWNER = ""
APP_NAME = ""

PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read", "checks": "read",
               "statuses": "read", "actions": "read"}
STATE_SECONDS = 3600
EXCHANGE_SECONDS = 90
LOCK_SECONDS = 2
STATES = "github-app-states.json"
RECORD = "github-app-personal.json"
COOKIE = "__Host-github-app-state"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,99}")
CODE = re.compile(r"[A-Za-z0-9_-]{1,100}")


def failure_messages():
    return {
    "bad-code": "the code from GitHub had an unexpected form",
    "partial-folder": f"{MACHINE} has a partial ~/.config/personal-github-app (app.json or key.pem missing "
                      "or unreadable)",
    "folder-open": f"~/.config/personal-github-app on {MACHINE} is open to others",
    "github-http": "GitHub refused the exchange",
    "network": f"{MACHINE} could not reach GitHub",
    "no-key": "GitHub's answer had no App id, slug or key",
    "wrong-owner": f"GitHub made the App on another account than {OWNER}; its key was not kept",
    "settings-differ": "the App GitHub made differs from the fixed manifest (owner, permissions, events or "
                       "private); its key was not kept",
    "wrong-app": "the key GitHub gave is not the key of the App its answer named (GET /app, signed with the "
                 "key, disagrees); the key was not kept",
    "record-differs": f"{MACHINE} named another App than the one this page recorded; nothing was changed",
    "no-app": f"{MACHINE} has no Personal Projects App key to check",
    "unexpected": f"an unexpected error on {MACHINE}",
    "hc-failed": f"hc exec on {MACHINE} could not run",
    "hc-exit": f"hc exec on {MACHINE} failed",
    "no-answer": f"no answer from {MACHINE}",
    "bad-answer": f"an unexpected answer from {MACHINE}",
}
REMOTE_CODES = {"bad-code", "partial-folder", "folder-open", "github-http", "network", "no-key", "wrong-owner",
                "settings-differ", "wrong-app", "no-app", "unexpected"}
MADE_AN_APP = {"no-key", "wrong-owner", "settings-differ", "wrong-app"}
PASSING = {"hc-failed", "hc-exit", "no-answer"}






EXCHANGE = r'''
import base64, json, os, re, signal, subprocess, sys, time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

api, owner, expected, mode = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
folder = Path.home() / ".config/personal-github-app"
slug_re = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
name_re = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,99}")   # a name printed only in this form
TRIES, BUDGET = 3, 35


def done(**fields):
    print(json.dumps(fields))
    sys.exit(0)


def named(app):
    """The fields printed for a kept App: id, slug, and its name when it has the printable form."""
    name = app.get("name")
    return {"id": app["id"], "slug": app["slug"],
            **({"name": name} if isinstance(name, str) and name_re.fullmatch(name) else {})}


def fail(code, **more):
    done(result="error", code=code, **more)


def create(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def rewrite(path, data):
    temp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}")
    create(temp, data, 0o600)
    os.replace(temp, path)


def ask(path, final, deadline, token=None):
    """(status, body bytes or None): the first answer that is a 200 or in `final`. Anything else (403 or 429
    rate limits, 5xx, a dropped connection, a timeout) settles nothing: up to TRIES asks, waiting Retry-After,
    until `deadline`; then (None, the last HTTP status). Under verify()'s alarm."""
    wait, status = 1, None
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "personal-github-app",
               **({"Authorization": "Bearer " + token} if token else {})}
    for attempt in range(TRIES):
        if attempt:
            if time.monotonic() + wait >= deadline:
                break
            time.sleep(wait)
        try:
            with urlopen(Request(api + path, headers=headers),
                         timeout=max(1, min(10, deadline - time.monotonic()))) as response:
                return response.status, response.read()
        except HTTPError as e:
            if e.code in final:
                return e.code, None
            status, after = e.code, (e.headers.get("Retry-After") or "").strip()
            wait = int(after) if after.isdigit() else wait * 2
        except Exception:
            status, wait = None, wait * 2
    return None, status


def jwt(app_id):
    """A JWT for App `app_id`, signed with the key this exchange kept: GitHub accepts it only if the key is
    that App's."""
    now = int(time.time())
    b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=")
    unsigned = b"eyJhbGciOiJSUzI1NiJ9." + b64(json.dumps({"iat": now - 60, "exp": now + 540,
                                                          "iss": str(app_id)}).encode())
    signed = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(folder / "key.pem")], input=unsigned,
                            capture_output=True, timeout=10, check=True).stdout
    return (unsigned + b"." + b64(signed)).decode()


def identity(app, deadline):
    """"same", "differs" or None (no definitive answer). GET /app, authenticated as the App by the kept key,
    names the App that key belongs to: its id, slug, name, owner, permissions and events must be exactly the
    conversion's and the manifest's. A 401 is a key that is not App `id`'s."""
    status, raw = ask("/app", {401}, deadline, token=jwt(app["id"]))
    if status is None:
        return None
    try:
        got = json.loads(raw) if status == 200 else None
    except ValueError:
        got = None
    if not isinstance(got, dict):
        return "differs"
    owner_login = (got.get("owner") or {}).get("login") if isinstance(got.get("owner"), dict) else None
    same = (type(got.get("id")) is int and got["id"] == app["id"] and got.get("slug") == app["slug"]
            and got.get("name") == app["name"] and owner_login == owner and matches(got))
    return "same" if same else "differs"


def matches(seen):
    """The manifest's fixed parts beside the owner: permissions and events. The name is the owner's to edit
    on GitHub's page (names are global), so it and the slug are pinned from the key, not the manifest."""
    return seen.get("permissions") == expected["permissions"] and seen.get("events") == expected["events"]


def visibility(slug, deadline):
    """"private", "public" or None, and the last HTTP status. GitHub shows an App to an unauthenticated
    GET /apps/{slug} only when it is public: 404 is private, 200 public."""
    status, _ = ask(f"/apps/{slug}", {404}, deadline)
    return {200: "public", 404: "private"}.get(status), status


class Late(BaseException):
    """BUDGET ran out (SIGALRM): past `except Exception`, so no ask outlives it."""


def late(*_):
    raise Late()


def verify(app):
    """Settle an App whose key is kept but not yet shown to be private: app.json says verified, or, for a
    public App, the key goes and app.json says public. No definitive answer changes nothing."""
    deadline = time.monotonic() + BUDGET
    signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, BUDGET)   # the hard cap on both asks: a slow answer is cut off too
    try:
        same = identity(app, deadline)
        if same == "differs":
            (folder / "key.pem").unlink(missing_ok=True)
            rewrite(folder / "app.json", json.dumps(dict(app, verified=False, wrong_app=True), indent=1) + "\n")
            fail("wrong-app")
        seen, status = visibility(app["slug"], deadline) if same == "same" else (None, None)
    except Late:
        seen, status = None, None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if seen == "private":
        rewrite(folder / "app.json", json.dumps(dict(app, verified=True), indent=1) + "\n")
        return True
    if seen == "public":
        (folder / "key.pem").unlink(missing_ok=True)
        rewrite(folder / "app.json", json.dumps(dict(app, verified=False, public=True), indent=1) + "\n")
        fail("settings-differ", slug=app["slug"])
    done(result="unverified", **named(app), **({"http": status} if status else {}))


try:
    os.umask(0o077)
    code = sys.stdin.read().strip()
    if mode == "exchange" and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", code):
        fail("bad-code")
    if (folder / "app.json").exists() or (folder / "key.pem").exists():
        try:
            app = json.loads((folder / "app.json").read_text())
            assert isinstance(app["id"], int) and slug_re.fullmatch(app["slug"])
        except Exception:
            fail("partial-folder")
        if app.get("public") is True:
            fail("settings-differ", slug=app["slug"])
        if app.get("wrong_app") is True:
            fail("wrong-app")
        try:
            assert (folder / "key.pem").read_text().startswith("-----BEGIN")
        except Exception:
            fail("partial-folder")
        if app.get("verified") is not True:
            verify(app)
        done(result="exists", **named(app))
    if mode != "exchange":
        fail("no-app")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        fail("folder-open")
    request = Request(f"{api}/app-manifests/{code}/conversions", data=b"", method="POST", headers={
        "Accept": "application/vnd.github+json", "User-Agent": "personal-github-app"})
    try:
        with urlopen(request, timeout=30) as response:
            body = json.load(response)
    except HTTPError as e:
        fail("github-http", http=e.code)
    except Exception:
        fail("network")
    if not isinstance(body, dict):
        fail("no-key")
    pem = body.get("pem")
    seen = {"id": body.get("id"), "slug": body.get("slug"), "name": body.get("name"),
            "owner": (body.get("owner") or {}).get("login") if isinstance(body.get("owner"), dict) else None,
            "html_url": body.get("html_url"), "permissions": body.get("permissions"),
            "events": body.get("events"), "public": body.get("public", False)}
    body.clear()  # the client and webhook secrets go no further
    if not (type(seen["id"]) is int and isinstance(seen["slug"], str) and slug_re.fullmatch(seen["slug"])
            and isinstance(seen["name"], str) and seen["name"] and isinstance(pem, str)
            and pem.startswith("-----BEGIN")):
        fail("no-key")
    slug = seen["slug"]
    if seen["owner"] != owner:
        fail("wrong-owner", slug=slug)
    if not matches(seen) or seen["public"] is not False:
        fail("settings-differ", slug=slug)
    # Kept before GitHub is asked whose key it is and whether the App is private: the code is spent, and a busy
    # GitHub must not cost a good key. Unverified, it mints nothing (auth.py) until verify() settles it.
    create(folder / "key.pem", pem, 0o600)
    pem = None
    app = {k: seen[k] for k in ("id", "slug", "name", "owner", "html_url")}
    create(folder / "app.json", json.dumps(dict(app, verified=False), indent=1) + "\n", 0o600)
    verify(app)
    done(result="created", **named(app))
except SystemExit:
    raise
except BaseException:
    print(json.dumps({"result": "error", "code": "unexpected"}))
'''


def e(text):
    return html.escape(str(text), quote=True)


def manifest(origin):
    return {
        "name": APP_NAME,
        "url": f"https://github.com/{OWNER}",
        "redirect_url": origin + DONE,
        "setup_url": origin + PAGE,
        "public": False,
        "default_permissions": PERMISSIONS,
        "default_events": [],
    }


def install_url(slug):
    return f"https://github.com/apps/{slug}/installations/new"


def page(title, body):
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{e(title)}</title><link rel=stylesheet href=/style.css></head>"
            f"<body><main><h1>{e(title)}</h1>{body}<p><a href=/>Back to HQ</a></p></main></body></html>")


class PersonalApp:


    def __init__(self, state_dir, origin, log, *, run=subprocess.run, api="https://api.github.com", hc=None):
        self.state = Path(state_dir)
        self.origin = origin
        self.log = log
        self.run = run
        self.api = api
        self.hc = hc
        self.lock = threading.Lock()

    def hc_path(self):
        if self.hc:
            return self.hc
        local = Path.home() / ".local/bin/hc"
        return str(local) if local.is_file() else shutil.which("hc") or "hc"



    def _read(self, name):
        try:
            return json.loads((self.state / name).read_text())
        except (FileNotFoundError, ValueError):
            return None

    def _write(self, name, data):
        tmp = self.state / f".{name}.{secrets.token_hex(6)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        tmp.replace(self.state / name)

    def record(self):

        data = self._read(RECORD)
        if not isinstance(data, dict):
            return None
        if type(data.get("id")) is int and SLUG.fullmatch(str(data.get("slug"))):
            return {"id": data["id"], "slug": data["slug"], **named(data.get("name")),
                    **({"unverified": True} if data.get("unverified") else {})}
        if "stopped" in data:
            return failure(data.get("stopped"), data.get("http"), data.get("slug"))
        return None

    def issue_state(self, now):

        state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.locked() as held:
            if not held:
                return None, None
            states = {h: v for h, v in (self._read(STATES) or {}).items()
                      if isinstance(v, dict) and isinstance(v.get("exp"), (int, float)) and v["exp"] > now}
            states[sha256(state)] = {"exp": now + STATE_SECONDS, "browser": sha256(browser)}
            self._write(STATES, states)
        return state, browser

    def _consume(self, state, browser, now):

        states = self._read(STATES) or {}
        entry = states.get(sha256(state))
        if not isinstance(entry, dict) or not isinstance(entry.get("browser"), str):
            return False
        if not browser or not hmac.compare_digest(entry["browser"], sha256(browser)):
            return False
        del states[sha256(state)]
        self._write(STATES, states)
        return isinstance(entry.get("exp"), (int, float)) and entry["exp"] > now

    @contextlib.contextmanager
    def locked(self):

        held = self.lock.acquire(timeout=LOCK_SECONDS)
        try:
            yield held
        finally:
            if held:
                self.lock.release()



    def waiting(self):
        return 503, page("Busy, try again", (
            "<p>Another visit to this page is talking to GitHub. Nothing was done; "
            "reload this page in a minute.</p>")), {"Retry-After": "30", "Cache-Control": "no-store"}

    def made(self, rec, just=False):
        url = install_url(rec["slug"])
        title = f"{APP_NAME}: created" if just else f"{APP_NAME}: already created"
        return 200, page(title, (
            f"<p>The App <b>{e(rec.get('name') or rec['slug'])}</b> ({e(rec['slug'])}, id {e(rec['id'])}) "
            f"{'was made on ' + e(OWNER) if just else 'exists'}, GitHub confirmed its key and that it is "
            f"private, and its key is on {MACHINE}. Nothing here makes a second one.</p>"
            f"<p><a href='{e(url)}'>Install it on {e(OWNER)}</a>: choose <b>Only select repositories</b>, "
            "pick the repositories, then <b>Install</b>. To add a repository later, use the same link. "
            "Tooling checks which repositories it covers with <code>desk github-app install</code>.</p>")), {}

    def stopped(self, rec):
        why = failure_messages()[rec["stopped"]] + (f" (HTTP {rec['http']})" if rec.get("http") else "")
        delete = ""
        if rec["stopped"] in MADE_AN_APP:
            where = (f"<a href='https://github.com/settings/apps/{e(rec['slug'])}/advanced'>{e(rec['slug'])}</a>"
                     if rec.get("slug") else "the App it made")
            delete = (f"<p>GitHub made an App this page will not use: delete {where} on GitHub "
                      "(Developer settings, GitHub Apps, the App, Advanced, Delete GitHub App).</p>")
        return 200, page("STOP", (
            f"<p>STOP: the last attempt to make the {e(APP_NAME)} App did not finish: {e(why)}.</p>" + delete +
            "<p>Nothing more happens from this page. Tooling looks at it and tells you what is next.</p>")), {}

    def busy(self, rec):
        why = f" (HTTP {rec['http']})" if rec.get("http") else ""
        return 200, page("GitHub is busy, checking again", (
            f"<p>The App <b>{e(rec.get('name') or rec['slug'])}</b> ({e(rec['slug'])}, id {e(rec['id'])}) is "
            f"made and its key is kept on {MACHINE}, but GitHub did not yet confirm that the key is that App's "
            f"and that it is private{e(why)}. Until it does, no token is made "
            "from it.</p>"
            f"<p><a href='{PAGE}'>Check again</a> in a minute.</p>")), {"Cache-Control": "no-store"}

    def settle(self, result, now, verifying):

        kept = self.record() if verifying else None
        if kept and "id" in kept and "id" in result and (result["id"], result["slug"]) != (kept["id"], kept["slug"]):
            result = {"result": "error", **failure("record-differs")}
        if result["result"] in ("created", "exists"):
            rec = {"id": result["id"], "slug": result["slug"], **named(result.get("name"))}
            self._write(RECORD, {**rec, "at": int(now)})
            self.log(f"github-app: {result['result']} {rec['slug']} (id {rec['id']}) on {MACHINE}")
            return self.made(rec, just=result["result"] == "created")
        if result["result"] == "unverified" or (verifying and result.get("stopped") in PASSING):
            rec = kept if verifying else {"id": result["id"], "slug": result["slug"], **named(result.get("name"))}
            rec = {**rec, "unverified": True, **({"http": result["http"]} if result.get("http") else {})}
            self._write(RECORD, {k: rec[k] for k in ("id", "slug", "name", "unverified") if k in rec}
                        | {"at": int(now)})
            self.log(f"github-app: {rec['slug']} kept, not yet shown private"
                     + (f" (HTTP {rec['http']})" if rec.get("http") else "")
                     + (f" ({result['stopped']})" if result.get("stopped") else ""))
            return self.busy(rec)
        rec = {k: v for k, v in result.items() if k in ("stopped", "http", "slug") and v is not None}
        self._write(RECORD, {**rec, "at": int(now)})
        self.log(f"github-app: STOP {rec['stopped']}" + (f" (HTTP {rec['http']})" if "http" in rec else ""))
        return self.stopped(rec)

    def get_page(self, query, now):
        if not (OWNER and APP_NAME and MACHINE):
            return 404, b"", {}
        with self.locked() as held:
            if not held:
                return self.waiting()
            rec = self.record()
            if rec and rec.get("unverified"):
                return self.settle(self.exchange("", verify=True), now, verifying=True)
        if rec and "stopped" in rec:
            return self.stopped(rec)
        if rec:
            return self.made(rec)
        state, browser = self.issue_state(now)
        if state is None:
            return self.waiting()
        action = "https://github.com/settings/apps/new?state=" + quote(state)
        body = (
            f"<p>This makes a private GitHub App, <b>{e(APP_NAME)}</b>, on {e(OWNER)}: Contents and Pull requests "
            "read and write; Metadata, Checks, Commit statuses and Actions read. No Workflows, no Administration, "
            f"no webhook. Its key is made on {MACHINE} and stays there.</p>"
            f"<form method=post action='{e(action)}'>"
            f"<input type=hidden name=manifest value='{e(json.dumps(manifest(self.origin)))}'>"
            f"<button type=submit>Create {e(APP_NAME)}</button></form>"
            f"<p>On GitHub, tap <b>Create GitHub App for {e(OWNER)}</b> without changing anything: an App that "
            "differs from this one is not used. You come back here, then go on to its install page.</p>")

        csp = ("default-src 'none'; style-src 'self'; form-action https://github.com; "
               "base-uri 'none'; frame-ancestors 'none'")
        return 200, page(f"Create {APP_NAME}", body), {
            "Content-Security-Policy": csp, "Cache-Control": "no-store",
            "Set-Cookie": f"{COOKIE}={browser}; Max-Age={STATE_SECONDS}; Path=/; Secure; HttpOnly; SameSite=Lax"}

    def get_done(self, query, now, method="GET", cookie=None):
        if not (OWNER and APP_NAME and MACHINE):
            return 404, b"", {}
        q = parse_qs(query)
        state, code = (q.get("state") or [""])[0], (q.get("code") or [""])[0]
        if method != "GET":
            return 200, page(APP_NAME, ""), {}
        clear = {"Set-Cookie": f"{COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax"}
        with self.locked() as held:
            if not held:
                return self.waiting()
            if not state or not self._consume(state, browser_of(cookie), now):
                self.log("github-app: done refused (state unknown, used, expired or from another browser)")
                return 400, page("This link is used, expired or from another browser", (
                    f"<p>Nothing was done. Open <a href='{PAGE}'>{PAGE}</a> again, in this browser.</p>")), {}
            rec = self.record()
            if rec and "stopped" in rec:
                return (*self.stopped(rec)[:2], clear)
            if rec and rec.get("unverified"):
                return (*self.busy(rec)[:2], clear)
            if rec:
                return (*self.made(rec)[:2], clear)
            if not CODE.fullmatch(code):
                self.log("github-app: done refused (no code)")
                return 400, page("No code from GitHub", (
                    f"<p>Nothing was done. Open <a href='{PAGE}'>{PAGE}</a> again.</p>")), clear
            status, body, headers = self.settle(self.exchange(code), now, verifying=False)
            return status, body, {**headers, **clear}

    def exchange(self, code, verify=False):

        argv = [self.hc_path(), "exec", "--on", MACHINE, "--timeout", str(EXCHANGE_SECONDS), "-i", "--",
                "python3", "-I", "-c", EXCHANGE, self.api, OWNER,
                json.dumps({"permissions": PERMISSIONS, "events": []}), "verify" if verify else "exchange"]
        try:
            proc = self.run(argv, input=code, capture_output=True, text=True, timeout=EXCHANGE_SECONDS + 30)
        except (OSError, subprocess.TimeoutExpired):
            return {"result": "error", **failure("hc-failed")}
        if not isinstance(proc.returncode, int) or proc.returncode != 0:
            exit_code = proc.returncode if isinstance(proc.returncode, int) else None
            self.log(f"github-app: hc exec on {MACHINE} exited {exit_code}")
            return {"result": "error", **failure("hc-exit")}
        lines = (proc.stdout or "").strip().splitlines()
        try:
            data = json.loads(lines[-1]) if lines else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return {"result": "error", **failure("no-answer")}
        result, code = data.get("result"), data.get("code")
        kept = (isinstance(data.get("id"), int) and not isinstance(data.get("id"), bool)
                and isinstance(data.get("slug"), str) and SLUG.fullmatch(data["slug"]))
        if result in ("created", "exists", "unverified") and kept:
            http = failure("", data.get("http")).get("http") if result == "unverified" else None
            return {"result": result, "id": data["id"], "slug": data["slug"], **named(data.get("name")),
                    **({"http": http} if http else {})}
        if result == "error" and isinstance(code, str) and code in REMOTE_CODES:
            return {"result": "error", **failure(code, data.get("http"), data.get("slug"))}
        return {"result": "error", **failure("bad-answer")}


def named(name):

    return {"name": name} if isinstance(name, str) and NAME.fullmatch(name) else {}


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def failure(code, http=None, slug=None):

    rec = {"stopped": code if isinstance(code, str) and code in failure_messages() else "bad-answer"}
    if isinstance(http, int) and not isinstance(http, bool) and 100 <= http <= 599:
        rec["http"] = http
    if isinstance(slug, str) and SLUG.fullmatch(slug):
        rec["slug"] = slug
    return rec


def browser_of(header):

    for part in (header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE and CODE.fullmatch(value):
            return value
    return None
