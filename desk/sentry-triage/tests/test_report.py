import contextlib
import datetime as dt
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sentry_report", ROOT / "report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

NOW = dt.datetime(2026, 1, 31, tzinfo=dt.timezone.utc)
TOKEN = "invented-token-value-0123456789"


def row(id="101", count="5", first="2026-01-30T12:00:00Z", **extra):
    return {"id": id, "shortId": f"INVENTED-{id}", "count": count, "userCount": 2,
            "firstSeen": first, "lastSeen": "2026-01-30T18:00:00.123456Z", "status": "unresolved",
            "project": {"slug": "invented-project"}, **extra}


class Response(io.BytesIO):
    def __init__(self, rows, link):
        super().__init__(json.dumps(rows).encode())
        self.headers = {} if link is None else {"Link": link}

    def __exit__(self, *args):
        self.seek(0)


def link(cursor, more):
    return (f'<https://sentry.io/x?cursor=0:0:1>; rel="previous"; results="false"; cursor="0:0:1", '
            f'<https://elsewhere.invalid/x>; rel="next"; results="{more}"; cursor="{cursor}"')


class ReportCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.work / "home"
        (self.home / "desks/invented").mkdir(parents=True)
        (self.home / "desks/invented/DESK.md").write_text("")
        self.private = self.work / "private"
        self.private.mkdir(mode=0o700)
        self.token = self.private / "token"
        self.token.write_text(TOKEN + "\n")
        self.token.chmod(0o600)
        self.requests = []

    def run_main(self, *argv, opener=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = report.main(["--org", "invented-org", "--project", "invented-project", *argv],
                               opener=opener or self.refuse, home=self.home, now=NOW)
        return code, out.getvalue(), err.getvalue()

    def refuse(self, request, timeout):
        self.fail("no request expected")

    def live(self, *pages, argv=()):
        pages = list(pages)

        def opener(request, timeout):
            self.requests.append(request)
            page = pages.pop(0)
            if isinstance(page, Exception):
                raise page
            return page
        return self.run_main("--token-file", str(self.token), *argv, opener=opener)

    def assert_failed(self, result, code):
        self.assertEqual(result[0], 1)
        self.assertEqual(result[1], "")
        self.assertEqual(json.loads(result[2]), {"status": "failed", "code": code})
        self.assertNotIn(TOKEN, result[2])


class SnapshotTest(ReportCase):
    def snapshot(self, rows, **overrides):
        path = self.work / "snapshot.json"
        path.write_text(json.dumps({"org": "invented-org", "project": "invented-project",
                                    "environment": "production", "complete": True,
                                    "observed_at": "2026-01-31T00:00:00Z", "issues": rows, **overrides}))
        return path

    def cli(self, path, *argv):
        return subprocess.run([sys.executable, str(ROOT / "report.py"), "--org", "invented-org",
                               "--project", "invented-project", "--snapshot", str(path), *argv],
                              text=True, capture_output=True, env={"PATH": os.environ.get("PATH", "")})

    def test_groups_by_count_and_age(self):
        rows = [row("1", "9", "2026-01-30T00:00:01Z"),
                row("2", "10", "2026-01-30T00:00:00Z"),
                row("3", 99, "2026-01-24T00:00:01Z"),
                row("4", "100", "2026-01-24T00:00:00Z"),
                row("5", "999", "2026-01-01T00:00:01Z"),
                row("6", "1000", "2026-01-01T00:00:00Z"),
                row("7", "250000", "2024-01-01T00:00:00+00:00", userCount=None, shortId=None),
                row("8", "0", "2026-02-01T00:00:00Z")]
        result = self.cli(self.snapshot(rows), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual((data["total_issues"], data["total_events"], data["as_of"]),
                         (8, 252217, "2026-01-31T00:00:00Z"))
        self.assertEqual([(g["count_band"], g["age_band"], [i["id"] for i in g["issues"]])
                          for g in data["groups"]],
                         [("1000+ events", "30+ days", ["6", "7"]),
                          ("100-999 events", "7-29 days", ["4", "5"]),
                          ("10-99 events", "1-6 days", ["2", "3"]),
                          ("under 10 events", "under 1 day", ["1", "8"])])
        oldest = data["groups"][0]["issues"][1]
        self.assertEqual(oldest, {"id": "7", "short_id": None, "events": 250000, "users": None,
                                  "first_seen": "2024-01-01T00:00:00Z",
                                  "last_seen": "2026-01-30T18:00:00Z", "age_days": 761})

    def test_text_report_has_a_grid_and_no_private_fields(self):
        rows = [row("1", "1200", "2025-12-01T00:00:00Z", title="invented private title",
                    culprit="private/path.py", metadata={"value": "nobody@example.invalid"},
                    permalink="https://elsewhere.invalid/private"),
                row("2", "3", userCount=None, shortId=None), row("2", "3")]
        for flags in ((), ("--json",)):
            result = self.cli(self.snapshot(rows), *flags)
            self.assertEqual(result.returncode, 0, result.stderr)
            for private in ("private", "nobody@", "elsewhere"):
                self.assertNotIn(private, result.stdout)
        text = self.cli(self.snapshot(rows)).stdout
        self.assertIn("# Open Sentry issues: invented-org/invented-project (production)", text)
        self.assertIn("As of 2026-01-31T00:00:00Z: 2 open issues, 1203 events.", text)
        self.assertIn("| Events | under 1 day | 1-6 days | 7-29 days | 30+ days | All |", text)
        self.assertIn("| 1000+ events | 0 | 0 | 0 | 1 | 1 |", text)
        self.assertIn("| under 10 events | 1 | 0 | 0 | 0 | 1 |", text)
        self.assertIn("| All | 1 | 0 | 0 | 1 | 2 |", text)
        self.assertIn("## 1000+ events, 30+ days old (1)", text)
        self.assertIn("| INVENTED-1 | 1200 | 2 | 61 | 2025-12-01T00:00:00Z | 2026-01-30T18:00:00Z |", text)
        self.assertIn("| 2 | 3 | unknown | 0 |", text)

    def test_empty_project(self):
        result = self.cli(self.snapshot([]))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 open issues, 0 events", result.stdout)
        self.assertIn("| All | 0 | 0 | 0 | 0 | 0 |", result.stdout)

    def test_bad_snapshots_print_no_report(self):
        cases = [({"complete": False}, [], "incomplete_read"),
                 ({"project": "other"}, [], "wrong_scope"),
                 ({"environment": "staging"}, [], "wrong_scope"),
                 ({"observed_at": "2026-01-31Z"}, [], "invalid_timestamp"),
                 ({"issues": {}}, [], "invalid_read"),
                 ({}, [row(project={"slug": "other-project"})], "wrong_scope"),
                 ({}, [row(status="resolved")], "wrong_scope"),
                 ({}, [row(count="-1")], "invalid_counts"),
                 ({}, [row(count=True)], "invalid_counts"),
                 ({}, [row(userCount="2")], "invalid_counts"),
                 ({}, [row(firstSeen="invalid-private-value")], "invalid_timestamp"),
                 ({}, [row(lastSeen=None)], "invalid_timestamp"),
                 ({}, [row(id="1 | injected")], "invalid_read"),
                 ({}, [row(shortId="<b>")], "invalid_read"),
                 ({}, ["not-a-row"], "invalid_read")]
        for overrides, rows, code in cases:
            with self.subTest(overrides=overrides, rows=rows):
                result = self.cli(self.snapshot([row("ok")] + rows, **overrides))
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertEqual(json.loads(result.stderr), {"status": "failed", "code": code})
        path = self.work / "broken.json"
        path.write_text("{malformed")
        for target in (path, self.work / "absent.json"):
            self.assertEqual(json.loads(self.cli(target).stderr)["code"], "invalid_read")
        self.assertEqual(self.cli(self.snapshot([]), "--token-file", str(self.token)).returncode, 2)

    def test_snapshot_mode_writes_nothing(self):
        path = self.snapshot([row()])
        before = sorted(p.name for p in self.work.rglob("*"))
        self.assertEqual(self.cli(path).returncode, 0)
        self.assertEqual(sorted(p.name for p in self.work.rglob("*")), before)


class LiveTest(ReportCase):
    def test_reads_every_page_with_get_only(self):
        code, out, err = self.live(Response([row("1", "50"), row("2", "5")], link("0:100:0", "true")),
                                   Response([row("2", "5"), row("3", "7")], link("0:200:0", "false")),
                                   argv=("--json", "--origin", "https://de.sentry.io/"))
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual((data["total_issues"], data["as_of"]), (3, "2026-01-31T00:00:00Z"))
        self.assertNotIn(TOKEN, out + err)
        first, second = self.requests
        for request in self.requests:
            url = urllib.parse.urlsplit(request.full_url)
            self.assertEqual((request.get_method(), request.data, url.scheme, url.netloc, url.path),
                             ("GET", None, "https", "de.sentry.io",
                              "/api/0/projects/invented-org/invented-project/issues/"))
            self.assertEqual(request.unredirected_hdrs, {"Authorization": "Bearer " + TOKEN})
            self.assertNotIn(TOKEN, request.full_url)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(second.full_url).query)
        self.assertEqual((query["query"], query["environment"], query["cursor"]),
                         (["is:unresolved"], ["production"], ["0:100:0"]))
        self.assertNotIn("cursor", urllib.parse.parse_qs(urllib.parse.urlsplit(first.full_url).query))

    def test_failed_or_partial_reads_print_no_report(self):
        def http(status):
            return urllib.error.HTTPError("https://sentry.io/", status, "invented", {}, io.BytesIO(b"private body"))
        good = Response([row()], link("0:100:0", "true"))
        cases = [([http(401)], "auth_failed"), ([http(403)], "auth_failed"),
                 ([http(429)], "rate_limited"), ([http(500)], "http_error"),
                 ([http(302)], "redirect_refused"),
                 ([good, TimeoutError()], "network_error"),
                 ([good, urllib.error.URLError("invented")], "network_error"),
                 ([good, Response({"detail": "private"}, link("0:0:0", "false"))], "invalid_read"),
                 ([good, Response([row("2")], None)], "invalid_read"),
                 ([good, Response([row("2")], '<https://sentry.io/x>; rel="next"; results="true"')],
                  "invalid_read"),
                 ([good, Response([row("2", project={"slug": "other"})], link("0:0:0", "false"))],
                  "wrong_scope"),
                 ([good] * report.MAX_PAGES, "too_many_pages")]
        for pages, code in cases:
            with self.subTest(code=code, pages=len(pages)):
                result = self.live(*pages)
                self.assert_failed(result, code)
                self.assertNotIn("private", result[2])

    def test_unsafe_token_files_are_refused_before_any_request(self):
        def loosen():
            self.token.chmod(0o640)

        def open_directory():
            self.private.chmod(0o750)

        def symlink():
            real = self.private / "real"
            self.token.rename(real)
            self.token.symlink_to(real)

        def hard_link():
            os.link(self.token, self.private / "second-name")

        def directory():
            self.token.unlink()
            self.token.mkdir()

        def missing():
            self.token.unlink()

        def blank():
            self.token.write_text("two words\n")

        def empty():
            self.token.write_text("")

        opened = []
        real_open = os.open

        def record(path, *args, **kwargs):
            opened.append(os.fspath(path))
            return real_open(path, *args, **kwargs)

        cases = [(loosen, "unsafe_token_file"), (open_directory, "unsafe_token_file"),
                 (symlink, "unsafe_token_file"), (hard_link, "unsafe_token_file"),
                 (directory, "unsafe_token_file"), (missing, "unsafe_token_file"),
                 (blank, "invalid_token_file"), (empty, "invalid_token_file")]
        for change, code in cases:
            with self.subTest(change=change.__name__):
                self.setUp()
                change()
                del opened[:]
                with unittest.mock.patch.object(os, "open", record):
                    self.assert_failed(self.run_main("--token-file", str(self.token)), code)
                self.assertEqual(str(self.token) in opened, code == "invalid_token_file")

    def test_account_shared_by_desks_is_refused_before_the_token_is_opened(self):
        (self.home / "desks/other").mkdir()
        (self.home / "desks/other/DESK.md").write_text("")
        self.token.unlink()
        self.assert_failed(self.run_main("--token-file", str(self.token)), "shared_account")

    def test_unreadable_desk_inventory_is_refused_before_the_token_is_opened(self):
        self.token.unlink()
        blocked = self.home / "desks/invented"
        for target in (blocked, self.home / "desks"):
            with self.subTest(target=target.name):
                target.chmod(0)
                self.addCleanup(target.chmod, 0o700)
                self.assert_failed(self.run_main("--token-file", str(self.token)), "shared_account")
                target.chmod(0o700)

    def test_account_without_a_desks_folder_may_use_a_token(self):
        self.home = self.work / "no-desks-home"
        self.home.mkdir()
        code, out, err = self.live(Response([], link("0:0:0", "false")))
        self.assertEqual(code, 0, err)
        self.assertIn("0 open issues", out)

    def test_untrusted_origins_are_refused_before_the_token_is_opened(self):
        self.token.unlink()
        for value in ("http://sentry.io", "https://sentry.io.elsewhere.invalid", "https://elsewhere.invalid",
                      "https://sentry.io:8443", "https://user1@example.invalid", "https://sentry.io/path",
                      "https://a.b.sentry.io", "https://docs.sentry.io", "https://invented.sentry.io", "https://sentry.io:x", "sentry.io"):
            with self.subTest(origin=value):
                self.assert_failed(self.run_main("--token-file", str(self.token), "--origin", value),
                                   "untrusted_origin")

    def test_identifiers_are_checked_before_anything_is_read(self):
        for flag in ("--org", "--project", "--environment"):
            with self.subTest(flag=flag):
                self.assert_failed(self.run_main("--token-file", str(self.token), flag, "../other"),
                                   "invalid_identifier")

    def test_default_opener_refuses_a_redirect_and_does_not_forward_the_token(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/start":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/start")
            request.add_unredirected_header("Authorization", "Bearer " + TOKEN)
            with self.assertRaises(report.Invalid) as raised:
                report.open_url(request, 5)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
        self.assertEqual(str(raised.exception), "redirect_refused")
        self.assertEqual(seen, [("/start", "Bearer " + TOKEN)])


if __name__ == "__main__":
    unittest.main()
