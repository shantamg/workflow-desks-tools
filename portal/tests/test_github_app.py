# Review source
'test github app'
import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

from test_portal import BOT, Fixture, UnixConnection, owner, portal

github_app = portal.github_app
portal.github_app.MACHINE = "archive-node"
portal.github_app.OWNER = "demo-org"
portal.github_app.APP_NAME = "Demo-Application"

KEYS = tempfile.TemporaryDirectory(prefix="github-app-keys-")


def throwaway_key(name):

    key, pub = Path(KEYS.name) / f"{name}.pem", Path(KEYS.name) / f"{name}.pub"
    subprocess.run(["openssl", "genrsa", "-out", str(key), "2048"], check=True, capture_output=True)
    subprocess.run(["openssl", "rsa", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    return key.read_text(), pub


PEM, PUB = throwaway_key("made")
OTHER_PEM, OTHER_PUB = throwaway_key("other")
CLIENT_SECRET = "FAKECLIENTSECRET" + "c" * 24
WEBHOOK_SECRET = "FAKEWEBHOOKSECRET" + "w" * 23
CLIENT_ID = "Iv1.FAKECLIENTID"
SECRETS = (PEM.splitlines()[1], CLIENT_SECRET, WEBHOOK_SECRET, CLIENT_ID)
SLUG = "exampleuser-personal-projects"
EXPECTED_MANIFEST_KEYS = {"name", "url", "redirect_url", "setup_url", "public", "default_permissions",
                          "default_events"}

FAKE_HC = """#!{python}
import os, subprocess, sys
args = sys.argv[1:]
with open({calls!r}, "a") as log:
    log.write(" ".join(a for a in args if "\\n" not in a) + "\\n")
if args[:3] != ["exec", "--on", "archive-node"] or "-i" not in args:
    sys.exit(97)
command = args[args.index("--") + 1:]
proc = subprocess.run(command, env=dict(os.environ, HOME={home!r}), capture_output=True, text=True)
with open({out!r}, "a") as out:
    out.write(proc.stdout + proc.stderr)
sys.stdout.write(proc.stdout)
sys.stderr.write(proc.stderr)
sys.exit(proc.returncode)
"""


GITHUB_SAYS = "GITHUBFREETEXT"


class FakeGitHub(ThreadingHTTPServer):


    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeGitHubHandler)
        self.codes = {"code-good": {}, "code-other-owner": {"owner": {"login": "someone-else", "id": 2}},
                      "code-more-permissions": {"permissions": dict(github_app.PERMISSIONS, administration="write")},
                      "code-events": {"events": ["push"]}, "code-public-flag": {"public": True},
                      "code-public": {}, "code-no-key": {"pem": None},
                      "code-renamed": {"name": "Exampleuser Projects 2", "slug": "exampleuser-projects-2"}}
        self.lies = {}
        self.keys = {4242: PUB, 8008: OTHER_PUB}
        self.apps = {8008: {"id": 8008, "slug": "exampleuser-other", "name": "Exampleuser Other",
                            "owner": {"login": "demo-org", "id": 1}, "permissions": dict(github_app.PERMISSIONS),
                            "events": []}}
        self.identity = {}
        self.identity_reads = []
        self.app_busy = []
        self.public = set()
        self.busy = []

        self.made = None
        self.conversions = []
        self.app_reads = []


class FakeGitHubHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/app":
            return self.app()
        self.server.app_reads.append(self.path)
        if self.server.busy:
            answer = self.server.busy.pop(0)
            if answer == "drop":
                self.close_connection = True
                return
            if answer == "stall":
                self.close_connection = True
                try:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                    for _ in range(100):
                        self.wfile.flush()
                        time.sleep(0.2)
                        self.wfile.write(b"X-Slow: 1\r\n")
                except OSError:
                    pass
                return
            status, after = answer
            return self.reply(status, {"message": f"busy {GITHUB_SAYS}"}, {"Retry-After": after} if after else {})
        made = self.server.apps.get(4242) or {}
        shown = self.path == f"/apps/{made.get('slug')}" and self.server.made in self.server.public
        self.reply(200 if shown else 404, {"slug": SLUG} if shown else {"message": f"Not Found {GITHUB_SAYS}"})

    def do_POST(self):
        m = re.fullmatch(r"/app-manifests/([^/]+)/conversions", self.path)
        code = m and m[1]
        self.server.conversions.append(code)
        changed = self.server.codes.pop(code, None) if code else None
        if changed is None:
            return self.reply(404, {"message": f"Not Found {GITHUB_SAYS} {CLIENT_SECRET}"})
        self.server.made = code
        app = {**{"id": 4242, "slug": SLUG, "node_id": "A_1", "name": github_app.APP_NAME,
                  "owner": {"login": "demo-org", "id": 1}, "html_url": f"https://github.com/apps/{SLUG}",
                  "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                  "webhook_secret": WEBHOOK_SECRET, "pem": PEM,
                  "permissions": dict(github_app.PERMISSIONS), "events": []}, **changed}
        self.server.apps[4242] = {k: app[k] for k in ("id", "slug", "name", "owner", "permissions", "events")}
        self.reply(201, {**app, **self.server.lies.get(code, {})})

    def app(self):

        if self.server.app_busy:
            status, after = self.server.app_busy.pop(0)
            self.server.identity_reads.append("busy")
            return self.reply(status, {"message": f"busy {GITHUB_SAYS}"}, {"Retry-After": after} if after else {})
        try:
            head, claims, signature = self.headers["Authorization"].removeprefix("Bearer ").split(".")
            iss = int(json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["iss"])
            self.server.identity_reads.append(iss)
            with tempfile.NamedTemporaryFile(dir=KEYS.name) as sig:
                sig.write(base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)))
                sig.flush()
                ok = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(self.server.keys[iss]),
                                     "-signature", sig.name], input=f"{head}.{claims}".encode(),
                                    capture_output=True).returncode == 0
        except (AttributeError, ValueError, KeyError):
            ok = False
        if not ok or iss not in self.server.apps:
            return self.reply(401, {"message": f"A JSON web token could not be decoded {GITHUB_SAYS}"})
        self.reply(200, {**self.server.apps[iss], **self.server.identity})

    def reply(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PersonalAppTests(Fixture):
    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name)
        self.archive_home = root / "archive-home"
        self.archive_home.mkdir()
        self.folder = self.archive_home / ".config/personal-github-app"
        self.calls, self.hc_out = root / "hc-calls", root / "hc-out"
        hc = root / "hc"
        hc.write_text(FAKE_HC.format(python=sys.executable, calls=str(self.calls), home=str(self.archive_home),
                                     out=str(self.hc_out)))
        hc.chmod(0o755)
        self.github = FakeGitHub()
        threading.Thread(target=self.github.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.github.server_close)
        self.addCleanup(self.github.shutdown)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.logs = []
        self.app = github_app.PersonalApp(self.cfg.state, self.cfg.origin, self.logs.append,
                                          api=f"http://127.0.0.1:{self.github.server_address[1]}", hc=str(hc))
        portal.Handler.portal.github_app = self.app
        self.seen = []
        self.browsers = {}

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def req(self, path, headers=None, method="GET"):
        conn = UnixConnection(self.sock)
        try:
            conn.request(method, path, headers=owner() if headers is None else headers)
            resp = conn.getresponse()
            got = resp.status, dict(resp.getheaders()), resp.read().decode()
        finally:
            conn.close()
        self.seen.append(got)
        return got

    def form(self):
        status, headers, body = self.req(github_app.PAGE)
        self.assertEqual(status, 200)
        action = re.search(r"<form method=post action='([^']+)'>", body)[1]
        manifest = re.search(r"name=manifest value='([^']+)'", body)[1]
        state = unquote(parse_qs(urlsplit(portal.html.unescape(action)).query)["state"][0])
        self.browsers[state] = re.fullmatch(github_app.COOKIE + r"=([^;]+); .*", headers["Set-Cookie"])[1]
        return headers, action, json.loads(portal.html.unescape(manifest))

    def state(self):
        _, action, _ = self.form()
        return unquote(parse_qs(urlsplit(portal.html.unescape(action)).query)["state"][0])

    def issue(self, now):
        state, browser = self.app.issue_state(now)
        self.browsers[state] = browser
        return state

    def done(self, code, state, method="GET", browser=None):

        browser = self.browsers.get(state) if browser is None else browser
        cookie = {"Cookie": f"other=1; {github_app.COOKIE}={browser}"} if browser else {}
        return self.req(f"{github_app.DONE}?code={code}&state={state}", owner(**cookie), method=method)

    def assert_created(self, got, title="created", name=github_app.APP_NAME, slug=SLUG):

        status, headers, body = got
        self.assertEqual(status, 200, body)
        self.assertNotIn("Location", headers)
        self.assertIn(f"<h1>{github_app.APP_NAME}: {title}</h1>", body)
        self.assertIn(f"<b>{portal.html.escape(name)}</b> ({slug}, id ", body)
        self.assertIn(f"href='https://github.com/apps/{slug}/installations/new'", body)
        self.assertNotIn("<form", body)

    def hc_runs(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_page_serves_the_fixed_manifest_with_a_single_use_state(self):
        headers, action, manifest = self.form()
        self.assertTrue(action.startswith("https://github.com/settings/apps/new?state="))
        self.assertEqual(set(manifest), EXPECTED_MANIFEST_KEYS)
        self.assertEqual(manifest["name"], "Demo-Application")
        self.assertIs(manifest["public"], False)
        self.assertEqual(manifest["default_permissions"], {
            "contents": "write", "pull_requests": "write", "metadata": "read", "checks": "read",
            "statuses": "read", "actions": "read"})
        self.assertEqual(manifest["default_events"], [])
        self.assertEqual(manifest["redirect_url"], "https://node1.example.invalid/github-app/personal/done")
        csp = headers["Content-Security-Policy"]
        self.assertIn("form-action https://github.com;", csp)
        self.assertNotIn("script-src", csp)

        self.assertIn("form-action 'self' https://t.me", self.req("/")[1]["Content-Security-Policy"])
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith(github_app.COOKIE + "="))
        for part in ("Max-Age=3600", "Path=/", "Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(f"; {part}", cookie)
        states = self.cfg.state / github_app.STATES
        self.assertEqual(stat.S_IMODE(states.stat().st_mode), 0o600)
        state = self.state()
        for kept in (state, self.browsers[state]):
            self.assertNotIn(kept, states.read_text())
        self.assertEqual(self.hc_runs(), [])

    def test_only_the_owners_device_reaches_either_route(self):
        for path in (github_app.PAGE, f"{github_app.DONE}?code=code-good&state=x"):
            for headers in ({}, owner(BOT)):
                self.assertEqual(self.req(path, headers)[0], 403)
        self.assertEqual(self.hc_runs(), [])

    def test_create_exchanges_once_on_archive_bot_and_sends_him_to_install(self):
        status, headers, body = self.done("code-good", self.state())
        self.assert_created((status, headers, body))
        runs = self.hc_runs()
        self.assertEqual(len(runs), 1)
        self.assertTrue(runs[0].startswith("exec --on archive-node --timeout 90 -i -- python3 -I -c"), runs[0])
        self.assertNotIn("code-good", runs[0])
        self.assertEqual(self.github.conversions, ["code-good"])
        key = self.folder / "key.pem"
        self.assertEqual(key.read_text(), PEM)
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(json.loads((self.folder / "app.json").read_text()), {
            "id": 4242, "slug": SLUG, "name": github_app.APP_NAME, "owner": "demo-org",
            "html_url": f"https://github.com/apps/{SLUG}", "verified": True})
        self.assertEqual(json.loads((self.cfg.state / github_app.RECORD).read_text())["slug"], SLUG)
        self.assertEqual(self.logs, [f"github-app: created {SLUG} (id 4242) on archive-node"])
        self.assertIn(f"{github_app.COOKIE}=; Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.github.app_reads, [f"/apps/{SLUG}"])
        self.assertEqual(self.github.identity_reads, [4242])

    def test_a_second_visit_says_already_created_and_offers_no_form(self):
        self.done("code-good", self.state())
        before = (self.cfg.state / github_app.STATES).read_text()
        status, _, body = self.req(github_app.PAGE)
        self.assertEqual(status, 200)
        self.assertIn("already created", body)
        self.assertIn(f"https://github.com/apps/{SLUG}/installations/new", body)
        self.assertNotIn("<form", body)
        self.assertEqual((self.cfg.state / github_app.STATES).read_text(), before)

        body = self.req(f"{github_app.PAGE}?installation_id=99&setup_action=install")[2]
        self.assertNotIn("99", body)
        self.assertNotIn("Installed", body)
        self.assertIn("already created", body)
        self.assertEqual(len(self.hc_runs()), 1)

    def test_state_misuse_runs_nothing(self):
        good = self.state()
        for query in (f"code=code-good&state=forged", "code=code-good", f"code=code-good&state=",
                      f"state={good}x&code=code-good"):
            status, _, body = self.req(f"{github_app.DONE}?{query}")
            self.assertEqual(status, 400, query)
            self.assertIn("used, expired or from another browser", body)
        old = self.issue(time.time() - github_app.STATE_SECONDS - 1)
        self.assertEqual(self.done("code-good", old)[0], 400)
        self.assertEqual(self.hc_runs(), [])
        self.assertEqual(self.github.conversions, [])

        self.assert_created(self.done("code-good", good))
        self.assertEqual(self.done("code-good", good)[0], 400)
        self.assertEqual(len(self.hc_runs()), 1)

    def test_a_head_request_does_not_spend_the_state(self):
        state = self.state()
        self.assertEqual(self.done("code-good", state, method="HEAD")[0], 200)
        self.assertEqual(self.hc_runs(), [])
        self.assert_created(self.done("code-good", state))

    def test_a_replayed_code_never_makes_a_second_exchange(self):
        stale = self.issue(time.time())
        self.done("code-good", self.state())
        status, _, body = self.done("code-good", stale)
        self.assertEqual(status, 200)
        self.assertIn("already created", body)
        self.assertEqual(len(self.hc_runs()), 1)

        (self.cfg.state / github_app.RECORD).unlink()
        self.assert_created(self.done("code-good", self.state()), "already created")
        self.assertEqual(len(self.hc_runs()), 2)
        self.assertEqual(self.github.conversions, ["code-good"])
        self.assertEqual((self.folder / "key.pem").read_text(), PEM)

    def test_secrets_never_reach_hq_bot_the_browser_or_the_log(self):
        self.done("code-good", self.state())
        self.req(github_app.PAGE)
        hc_said = self.hc_out.read_text()
        self.assertEqual(len(hc_said.strip().splitlines()), 1)
        record = (self.cfg.state / github_app.RECORD).read_text()
        app_json = (self.folder / "app.json").read_text()
        everything = [hc_said, record, app_json, *self.logs] + [
            json.dumps(headers) + body for _, headers, body in self.seen]
        for secret in SECRETS:
            for text in everything:
                self.assertNotIn(secret, text)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["app.json", "key.pem"])

    def test_a_used_code_stops_and_the_page_then_says_stop(self):
        self.github.codes.clear()
        status, _, body = self.done("code-good", self.state())
        self.assertEqual(status, 200)
        self.assertIn("STOP: ", body)
        self.assertIn("GitHub refused the exchange (HTTP 404)", body)
        self.assertFalse(self.folder.joinpath("key.pem").exists())
        status, _, body = self.req(github_app.PAGE)
        self.assertIn("STOP: ", body)
        self.assertNotIn("<form", body)

    def test_an_app_made_for_another_account_keeps_no_key(self):
        status, _, body = self.done("code-other-owner", self.state())
        self.assertIn("STOP: ", body)
        self.assertIn("GitHub made the App on another account than demo-org; its key was not kept", body)
        self.assertNotIn("someone-else", body)
        self.assertFalse(self.folder.joinpath("key.pem").exists())
        self.assertFalse(self.folder.joinpath("app.json").exists())
        for text in [body, *self.logs, self.hc_out.read_text()]:
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    def test_an_unexpected_answer_from_archive_bot_is_not_shown(self):
        hc = Path(self.tmp.name) / "noisy-hc"
        hc.write_text(f"#!{sys.executable}\nprint('{PEM.splitlines()[1]} {CLIENT_SECRET}')\n"
                      "print('{\"result\": \"created\", \"id\": \"x\", \"slug\": \"Bad Slug\"}')\n")
        hc.chmod(0o755)
        self.app.hc = str(hc)
        status, _, body = self.done("code-good", self.state())
        self.assertIn("an unexpected answer from archive-node", body)
        for text in [body, *self.logs]:
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    def test_a_state_from_another_browser_is_refused_and_left_for_its_own(self):
        mine, theirs = self.state(), self.state()
        for browser in ("", self.browsers[theirs], "forged"):
            status, _, body = self.done("code-good", mine, browser=browser or "-")
            self.assertEqual(status, 400, browser)
            self.assertIn("from another browser", body)
        status, _, _ = self.req(f"{github_app.DONE}?code=code-good&state={mine}")
        self.assertEqual(status, 400)
        self.assertEqual(self.hc_runs(), [])
        self.assert_created(self.done("code-good", mine))

    def test_github_text_never_reaches_archive_bots_output_the_record_the_log_or_the_browser(self):
        self.github.codes.clear()
        status, _, body = self.done("code-good", self.state())
        self.assertIn("GitHub refused the exchange (HTTP 404)", body)
        self.assertEqual(json.loads(self.hc_out.read_text()), {"result": "error", "code": "github-http", "http": 404})
        record = json.loads((self.cfg.state / github_app.RECORD).read_text())
        self.assertEqual({k: v for k, v in record.items() if k != "at"}, {"stopped": "github-http", "http": 404})
        self.assertEqual(self.logs, ["github-app: STOP github-http (HTTP 404)"])
        for text in [self.hc_out.read_text(), json.dumps(record), *self.logs, body, self.req(github_app.PAGE)[2]]:
            self.assertNotIn(GITHUB_SAYS, text)
            self.assertNotIn(CLIENT_SECRET, text)

    def test_free_text_from_archive_bot_is_never_kept_or_shown(self):
        hc = Path(self.tmp.name) / "free-text-hc"
        hc.write_text(f"#!{sys.executable}\nimport json\n"
                      f"print(json.dumps({{'result': 'error', 'code': 'github-http {GITHUB_SAYS}', "
                      f"'why': '{GITHUB_SAYS}', 'http': '{GITHUB_SAYS}', 'slug': 'Bad {GITHUB_SAYS}'}}))\n")
        hc.chmod(0o755)
        self.app.hc = str(hc)
        body = self.done("code-good", self.state())[2]
        self.assertIn("an unexpected answer from archive-node", body)
        for text in [body, (self.cfg.state / github_app.RECORD).read_text(), *self.logs]:
            self.assertNotIn(GITHUB_SAYS, text)

    def test_an_app_unlike_the_manifest_keeps_no_key_and_he_is_told_to_delete_it(self):
        self.github.public.add("code-public")
        for code in ("code-more-permissions", "code-events", "code-public-flag", "code-public"):
            (self.cfg.state / github_app.RECORD).unlink(missing_ok=True)
            status, _, body = self.done(code, self.state())
            self.assertEqual(status, 200, code)
            self.assertIn("differs from the fixed manifest", body, code)
            self.assertIn(f"delete <a href='https://github.com/settings/apps/{SLUG}/advanced'>{SLUG}</a>", body)

            self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                             ["app.json"] if code == "code-public" else [], code)
            for secret in SECRETS:
                self.assertNotIn(secret, self.hc_out.read_text())

    def test_an_answer_without_a_key_keeps_nothing(self):
        body = self.done("code-no-key", self.state())[2]
        self.assertIn("answer had no App id, slug or key", body)
        self.assertIn("delete the App it made", body)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), [])

    def test_app_json_without_a_key_is_partial_not_exists(self):
        self.folder.mkdir(parents=True, mode=0o700)
        (self.folder / "app.json").write_text(json.dumps({"id": 4242, "slug": SLUG}))
        status, headers, body = self.done("code-good", self.state())
        self.assertEqual(status, 200)
        self.assertNotIn("Location", headers)
        self.assertIn("partial ~/.config/personal-github-app", body)
        self.assertEqual(self.github.conversions, [])
        self.assertEqual(json.loads((self.cfg.state / github_app.RECORD).read_text())["stopped"], "partial-folder")

    def test_a_failed_hc_exit_is_a_failure_whatever_it_printed(self):
        hc = Path(self.tmp.name) / "failing-hc"
        hc.write_text(f"#!{sys.executable}\nimport sys\n"
                      f"print('{{\"result\": \"created\", \"id\": 4242, \"slug\": \"{SLUG}\"}}')\nsys.exit(3)\n")
        hc.chmod(0o755)
        self.app.hc = str(hc)
        status, headers, body = self.done("code-good", self.state())
        self.assertEqual(status, 200)
        self.assertNotIn("Location", headers)
        self.assertIn("STOP: ", body)
        self.assertIn("hc exec on archive-node failed", body)
        self.assertIn("github-app: hc exec on archive-node exited 3", self.logs)
        self.assertEqual(json.loads((self.cfg.state / github_app.RECORD).read_text())["stopped"], "hc-exit")



    def app_json(self):
        return json.loads((self.folder / "app.json").read_text())

    def record_file(self):
        return {k: v for k, v in json.loads((self.cfg.state / github_app.RECORD).read_text()).items() if k != "at"}

    def test_a_busy_github_keeps_the_key_unverified_and_the_next_visit_settles_it(self):
        for busy in ([(429, "0")] * 3, [(403, None), (503, None), "drop"], ["drop"] * 3):
            (self.cfg.state / github_app.RECORD).unlink(missing_ok=True)
            for name in ("key.pem", "app.json"):
                (self.folder / name).unlink(missing_ok=True)
            self.github.codes["code-good"] = {}
            self.github.busy[:] = busy
            reads = len(self.github.app_reads)
            status, headers, body = self.done("code-good", self.state())
            self.assertEqual(status, 200, busy)
            self.assertNotIn("Location", headers)
            self.assertNotIn("STOP", body)
            self.assertIn("GitHub is busy, checking again", body)
            self.assertIn(f"<a href='{github_app.PAGE}'>Check again</a>", body)
            self.assertEqual(len(self.github.app_reads) - reads, 3, busy)
            self.assertEqual((self.folder / "key.pem").read_text(), PEM)
            self.assertIs(self.app_json()["verified"], False)
            self.assertEqual(self.record_file(), {"id": 4242, "slug": SLUG, "name": github_app.APP_NAME, "unverified": True})
            self.assertNotIn(GITHUB_SAYS, body + "".join(self.logs) + self.hc_out.read_text())

            status, _, body = self.req(github_app.PAGE)
            self.assertEqual(status, 200)
            self.assertIn("already created", body)
            self.assertNotIn("<form", body)
            self.assertIs(self.app_json()["verified"], True)
            self.assertEqual(self.record_file(), {"id": 4242, "slug": SLUG, "name": github_app.APP_NAME})
            self.assertTrue(self.hc_runs()[-1].endswith(" verify"), self.hc_runs()[-1])
        self.assertEqual(len(self.github.conversions), 3)

    def test_retry_after_is_honoured_within_one_run(self):
        self.github.busy[:] = [(429, "1")]
        started = time.monotonic()
        got = self.done("code-good", self.state())
        self.assertGreaterEqual(time.monotonic() - started, 1)
        self.assert_created(got)
        self.assertIs(self.app_json()["verified"], True)

    def test_the_budget_is_a_hard_cap_even_on_an_answer_that_never_ends(self):
        self.github.busy[:] = ["stall"]
        source = github_app.EXCHANGE
        self.assertEqual(source.count("TRIES, BUDGET = 3, 35"), 1)
        with mock.patch.object(github_app, "EXCHANGE", source.replace("TRIES, BUDGET = 3, 35", "TRIES, BUDGET = 3, 2")):
            started = time.monotonic()
            self.done("code-good", self.state())
            took = time.monotonic() - started
        self.assertLess(took, 8)
        self.assertEqual(self.record_file(), {"id": 4242, "slug": SLUG, "name": github_app.APP_NAME, "unverified": True})
        self.assertEqual(self.github.app_reads, [f"/apps/{SLUG}"])

    def test_a_visit_while_another_talks_to_github_is_told_busy_and_spends_nothing(self):
        state = self.state()
        with mock.patch.object(github_app, "LOCK_SECONDS", 0.1):
            self.app.lock.acquire()
            try:
                started = time.monotonic()
                for status, headers, body in (self.req(github_app.PAGE), self.done("code-good", state)):
                    self.assertEqual(status, 503)
                    self.assertIn("Busy, try again", body)
                    self.assertEqual(headers.get("Retry-After"), "30")
                self.assertLess(time.monotonic() - started, 5)
            finally:
                self.app.lock.release()
        self.assertEqual(self.github.conversions, [])
        self.assert_created(self.done("code-good", state))

    def test_a_visit_that_cannot_reach_archive_bot_leaves_it_unverified(self):
        self.github.busy[:] = [(429, "0")] * 3
        self.done("code-good", self.state())
        self.app.hc = str(Path(self.tmp.name) / "no-such-hc")
        body = self.req(github_app.PAGE)[2]
        self.assertIn("GitHub is busy, checking again", body)
        self.assertEqual(self.record_file(), {"id": 4242, "slug": SLUG, "name": github_app.APP_NAME, "unverified": True})

    def test_a_later_check_that_finds_the_app_public_discards_the_key_and_says_delete(self):
        self.github.busy[:] = [(500, None)] * 3
        self.done("code-good", self.state())
        self.github.public.add("code-good")
        status, _, body = self.req(github_app.PAGE)
        self.assertIn("STOP: ", body)
        self.assertIn("differs from the fixed manifest", body)
        self.assertIn(f"https://github.com/settings/apps/{SLUG}/advanced", body)
        self.assertFalse((self.folder / "key.pem").exists())
        self.assertIs(self.app_json()["public"], True)
        self.assertEqual(self.record_file(), {"stopped": "settings-differ", "slug": SLUG})
        self.assertIn("STOP: ", self.req(github_app.PAGE)[2])

    def test_a_replay_resumes_an_unverified_app_on_archive_bot(self):
        self.github.busy[:] = [(429, "0")] * 3
        self.done("code-good", self.state())
        (self.cfg.state / github_app.RECORD).unlink()
        self.assert_created(self.done("code-good", self.state()), "already created")
        self.assertEqual(self.github.conversions, ["code-good"])
        self.assertIs(self.app_json()["verified"], True)

    def test_an_answer_of_any_type_after_the_state_is_spent_is_a_bad_answer_not_a_crash(self):
        for line in ({"result": "error", "code": []}, {"result": "error", "code": {}},
                     {"result": "error", "code": 7}, {"result": [], "code": "network"},
                     {"result": {}, "id": 1, "slug": SLUG}, {"result": "unverified", "id": True, "slug": SLUG},
                     {"result": "error", "code": "network", "http": [], "slug": {}}):
            (self.cfg.state / github_app.RECORD).unlink(missing_ok=True)
            hc = Path(self.tmp.name) / "typed-hc"
            hc.write_text(f"#!{sys.executable}\nprint({json.dumps(json.dumps(line))})\n")
            hc.chmod(0o755)
            self.app.hc = str(hc)
            status, headers, body = self.done("code-good", self.state())
            self.assertEqual(status, 200, line)
            self.assertIn("STOP: ", body, line)
            want = "network" if line.get("code") == "network" and line["result"] == "error" else "bad-answer"
            self.assertEqual(self.record_file(), {"stopped": want}, line)
            self.assertIn(f"{github_app.COOKIE}=; Max-Age=0", headers["Set-Cookie"])



    def assert_wrong_app(self, got, kept_folder=("app.json",)):
        status, headers, body = got
        self.assertEqual(status, 200)
        self.assertNotIn("Location", headers)
        self.assertIn("STOP: ", body)
        self.assertIn("is not the key of the App its answer named", body)
        self.assertIn("delete the App it made", body)
        self.assertNotIn("/installations/new", body)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), list(kept_folder))
        self.assertIs(self.app_json()["wrong_app"], True)
        self.assertEqual(self.record_file(), {"stopped": "wrong-app"})
        self.assertIn("STOP: ", self.req(github_app.PAGE)[2])
        for text in [body, *self.logs, self.hc_out.read_text()]:
            self.assertNotIn(GITHUB_SAYS, text)
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    def test_an_answer_naming_another_of_his_apps_is_refused_and_its_key_discarded(self):


        self.github.lies["code-good"] = {"id": 8008, "slug": "exampleuser-other", "name": "Exampleuser Other",
                                         "html_url": "https://github.com/apps/exampleuser-other"}
        self.assert_wrong_app(self.done("code-good", self.state()))
        self.assertEqual(self.github.identity_reads, [8008])
        self.assertEqual(self.github.app_reads, [])
        self.assertNotIn("exampleuser-other", json.dumps(self.record_file()))

    def test_a_get_app_naming_another_app_is_refused(self):

        for code, identity in (("code-good", {"id": 8008, "slug": "exampleuser-other", "name": "Exampleuser Other"}),
                               ("code-good", {"slug": "exampleuser-other"}), ("code-good", {"name": "Exampleuser Other"}),
                               ("code-good", {"owner": {"login": "someone-else", "id": 2}}),
                               ("code-good", {"permissions": dict(github_app.PERMISSIONS, issues="write")}),
                               ("code-good", {"events": ["push"]}), ("code-good", {"id": True})):
            for name in ("key.pem", "app.json"):
                (self.folder / name).unlink(missing_ok=True)
            (self.cfg.state / github_app.RECORD).unlink(missing_ok=True)
            self.github.codes[code] = {}
            self.github.identity = identity
            self.assert_wrong_app(self.done(code, self.state()))

    def test_a_key_of_another_app_is_refused_at_a_later_check_too(self):

        self.github.app_busy[:] = [(429, "0")] * 3
        body = self.done("code-good", self.state())[2]
        self.assertIn("GitHub is busy, checking again", body)
        self.assertEqual(self.record_file(), {"id": 4242, "slug": SLUG, "name": github_app.APP_NAME,
                                              "unverified": True})
        self.assertEqual(self.github.app_reads, [])
        self.github.apps[4242] = {"id": 8008, "slug": "exampleuser-other", "name": "Exampleuser Other",
                                  "owner": {"login": "demo-org", "id": 1},
                                  "permissions": dict(github_app.PERMISSIONS), "events": []}
        self.assert_wrong_app(self.req(github_app.PAGE))

    def test_archive_bot_naming_another_app_never_changes_the_recorded_one(self):
        self.github.busy[:] = [(429, "0")] * 3
        self.done("code-good", self.state())
        before = self.record_file()
        hc = Path(self.tmp.name) / "other-app-hc"
        for result in ("exists", "unverified", "created"):
            hc.write_text(f"#!{sys.executable}\nprint('{{\"result\": \"{result}\", \"id\": 8008, "
                          f"\"slug\": \"exampleuser-other\", \"name\": \"Exampleuser Other\"}}')\n")
            hc.chmod(0o755)
            self.app.hc = str(hc)
            (self.cfg.state / github_app.RECORD).write_text(json.dumps(before))
            status, _, body = self.req(github_app.PAGE)
            self.assertIn("STOP: ", body, result)
            self.assertIn("named another App than the one this page recorded", body)
            self.assertNotIn("exampleuser-other", body + json.dumps(self.record_file()))
            self.assertEqual(self.record_file(), {"stopped": "record-differs"})

    def test_a_renamed_app_is_its_keys_and_the_page_shows_its_name(self):

        status, headers, body = self.done("code-renamed", self.state())
        self.assert_created((status, headers, body), name="Exampleuser Projects 2", slug="exampleuser-projects-2")
        self.assertEqual(self.app_json()["slug"], "exampleuser-projects-2")
        self.assertIs(self.app_json()["verified"], True)
        self.assertEqual(self.record_file(), {"id": 4242, "slug": "exampleuser-projects-2", "name": "Exampleuser Projects 2"})
        self.assertIn("Exampleuser Projects 2", self.req(github_app.PAGE)[2])

        for name in ("<b>x</b>", f"Bad {GITHUB_SAYS}\n", 7, None):
            self.assertEqual(github_app.named(name), {})

if __name__ == "__main__":
    import unittest
    unittest.main()
