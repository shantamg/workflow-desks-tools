# Review source
import contextlib
import datetime as dt
import importlib.util
import io
import json
import unittest.mock
import urllib.error
import urllib.parse
from pathlib import Path

from test_desk import IsolatedCase

SPEC = importlib.util.spec_from_file_location(
    "trello_collector", Path(__file__).resolve().parents[1] / "intake" / "trello.py"
)
trello = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trello)

BOARD = "b" * 24
OTHER_BOARD = "c" * 24
LIST = "l" * 24
OWNER = "a" * 24
MORNING = trello.parse_time("2026-12-08T15:30:00Z")
MINUTE = dt.timedelta(minutes=1)


def card(title, created, **fields):
    return {
        "id": f"{int(created.timestamp()):08x}" + "0" * 16,
        "name": title,
        "url": "https://trello.com/c/NorthGate",
        "idList": LIST,
        "idMembers": [OWNER],
        "due": None,
        "dueComplete": False,
        "dateLastActivity": trello.iso(created),
        "attachments": [{"url": "https://github.com/example/demo/issues/42"}],
        "labels": [],
        **fields,
    }


class TrelloCollectorTests(IsolatedCase):
    def setUp(self):
        self.inbox = self.tmp / "inbox"
        self.inbox.mkdir()
        self.env = self.tmp / "trello.env"
        self.env.write_text("TRELLO_KEY=fixture-key\nTRELLO_TOKEN=fixture-token\n")
        self.env.chmod(0o600)
        self.args = ["--inbox", str(self.inbox), "--board-id", BOARD, "--env-file", str(self.env),
                     "--owner-member-id", OWNER, "--github-repo", "example/demo"]
        self.responses = {
            "": {"id": BOARD, "name": "Demo board", "url": "https://trello.com/b/demo", "closed": False},
            "/lists": [{"id": LIST, "name": "Someday", "closed": False}],
            "/cards": [card("Sketch north gate", MORNING - MINUTE)],
            "/actions": [],
        }
        self.requests = []

    def replay(self, request, timeout):
        self.assertEqual(request.get_method(), "GET")
        url = urllib.parse.urlsplit(request.full_url)
        self.assertEqual(url.netloc, "api.trello.com")
        self.assertEqual(url.scheme, "https")
        base = f"/1/boards/{BOARD}"
        self.assertTrue(url.path.startswith(base))
        self.assertEqual(request.get_header("Authorization"),
                         'OAuth oauth_consumer_key="fixture-key", oauth_token="fixture-token"')
        resource = url.path[len(base):]
        query = urllib.parse.parse_qs(url.query)
        self.assertNotIn("key", query)
        self.assertNotIn("token", query)
        self.requests.append((resource, query))
        response = self.responses[resource]
        if isinstance(response, Exception):
            raise response
        if resource == "/actions":
            response = [action for action in response if trello.parse_time(action["date"])
                        >= trello.parse_time(query["since"][0])]
        return io.BytesIO(json.dumps(response).encode())

    def poll(self, now=MORNING, mode="--collect-only"):
        with unittest.mock.patch.object(trello.urllib.request, "build_opener") as opener, \
             unittest.mock.patch.object(trello.dt, "datetime", wraps=dt.datetime) as clock, \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            clock.now.return_value = now
            opener.return_value.open.side_effect = self.replay
            return trello.main(self.args + [mode])

    def health(self):
        return json.loads((self.inbox / ".trello-collector/checkpoint.json").read_text())

    def state(self):
        return json.loads((self.inbox / "state.json").read_text())

    def journal(self):
        return [json.loads(line) for path in sorted(self.inbox.glob("trello-*.jsonl"))
                for line in path.read_text().splitlines()]

    def test_first_run_and_incremental_changes(self):
        sentry = {"items": {"sentry:123": {"source": "sentry"}}, "cursors": {"sentry": {"source": "watcher"}}}
        (self.inbox / "state.json").write_text(json.dumps(sentry))
        self.assertEqual(self.poll(), 0)
        [first] = self.journal()
        self.assertEqual(first["title"], "Sketch north gate")
        self.assertEqual(first["github_issue"], 42)
        self.assertTrue(first["assigned_to_owner"])
        self.assertEqual(self.state()["items"]["sentry:123"], sentry["items"]["sentry:123"])
        self.assertEqual(self.state()["cursors"]["sentry"], sentry["cursors"]["sentry"])
        self.assertEqual(self.state()["trello_snapshot"]["name"], "Demo board")
        self.assertEqual(self.health()["since"], trello.iso(MORNING))
        self.assertEqual(self.poll(mode="--check"), 0)

        self.responses["/cards"][0]["name"] = "Paint north gate"
        self.assertEqual(self.poll(MORNING + MINUTE), 0)
        self.assertEqual(self.requests[-1][1]["since"], [trello.iso(MORNING - 5 * MINUTE)])
        self.assertEqual([row["title"] for row in self.journal()], ["Sketch north gate", "Paint north gate"])
        self.assertEqual(self.poll(MORNING + 2 * MINUTE), 0)
        self.assertEqual(len(self.journal()), 2)
        self.responses["/cards"] = []
        self.assertEqual(self.poll(MORNING + 3 * MINUTE), 0)
        self.assertTrue(self.journal()[-1]["closed"])
        self.assertEqual(self.poll(MORNING + 4 * MINUTE), 0)
        self.assertEqual(len(self.journal()), 3)

    def test_card_after_morning_read_is_in_the_next_minute_poll(self):
        self.assertEqual(self.poll(), 0)
        after_digest = MORNING + dt.timedelta(seconds=1)
        self.responses["/cards"].append(card("Order lanterns", after_digest))
        self.assertEqual(self.poll(MORNING + MINUTE), 0)
        self.assertEqual(self.journal()[-1]["title"], "Order lanterns")
        self.assertEqual(self.journal()[-1]["list"], "Someday")
        self.assertEqual(len(self.state()["trello_snapshot"]["cards"]), 2)

    def test_429_waits_without_advancing_cursor(self):
        self.assertEqual(self.poll(), 0)
        self.responses["/actions"] = urllib.error.HTTPError("https://api.trello.com", 429, "",
                                                           {"Retry-After": "120"}, None)
        failed = MORNING + MINUTE
        self.assertEqual(self.poll(failed), 1)
        self.assertEqual(self.health()["consecutive_failures"], 1)
        self.assertEqual(self.health()["since"], trello.iso(MORNING))
        self.assertEqual(self.health()["retry_at"], trello.iso(failed + 2 * MINUTE))
        calls = len(self.requests)
        self.assertEqual(self.poll(failed + MINUTE), 0)
        self.assertEqual(self.poll(failed + MINUTE, mode="--check"), 1)
        self.assertEqual(len(self.requests), calls)
        self.responses["/actions"] = []
        self.assertEqual(self.poll(failed + 2 * MINUTE), 0)
        self.assertEqual(self.health()["consecutive_failures"], 0)
        self.assertIsNone(self.health()["retry_at"])
        self.assertEqual(len(self.journal()), 1)

    def test_reconcile_collects_a_late_comment_beyond_the_incremental_window(self):
        self.assertEqual(self.poll(), 0)
        self.responses["/actions"] = [{
            "type": "commentCard", "date": trello.iso(MORNING - 12 * MINUTE),
            "data": {"card": {"id": self.responses["/cards"][0]["id"]}},
        }]
        self.assertEqual(self.poll(MORNING + MINUTE), 0)
        self.assertEqual(len(self.journal()), 1)
        reconcile = MORNING + 60 * MINUTE
        self.assertEqual(self.poll(reconcile), 0)
        self.assertEqual(self.health()["last_reconcile_at"], trello.iso(reconcile))
        self.assertEqual(self.health()["last_reconcile_recovered"], 1)
        self.assertEqual(self.journal()[-1]["last_comment_at"], self.responses["/actions"][0]["date"])
        self.assertEqual(self.poll(reconcile + MINUTE), 0)
        self.assertEqual(len(self.journal()), 2)

    def test_comments_survive_closure_and_late_reconciliation(self):
        self.assertEqual(self.poll(), 0)
        card_id = self.responses["/cards"][0]["id"]
        self.responses["/cards"] = []
        first_comment = {
            "type": "commentCard", "date": trello.iso(MORNING + dt.timedelta(seconds=15)),
            "data": {"card": {"id": card_id}},
        }
        self.responses["/actions"] = [first_comment]
        self.assertEqual(self.poll(MORNING + MINUTE), 0)
        self.assertTrue(self.journal()[-1]["closed"])
        self.assertEqual(self.journal()[-1]["last_comment_at"], first_comment["date"])

        delayed = {**first_comment, "date": trello.iso(MORNING + dt.timedelta(seconds=30))}
        self.assertEqual(self.poll(MORNING + 30 * MINUTE), 0)
        self.responses["/actions"].append(delayed)
        self.assertEqual(self.poll(MORNING + 31 * MINUTE), 0)
        self.assertEqual(len(self.journal()), 2)
        self.assertEqual(self.poll(MORNING + 60 * MINUTE), 0)
        self.assertTrue(self.journal()[-1]["closed"])
        self.assertEqual(self.journal()[-1]["last_comment_at"], delayed["date"])
        self.assertEqual(self.health()["last_reconcile_recovered"], 1)
        self.assertEqual(self.poll(MORNING + 61 * MINUTE), 0)
        self.assertEqual(len(self.journal()), 3)

    def test_unexpected_board_does_not_deliver_or_advance(self):
        self.responses[""]["id"] = OTHER_BOARD
        self.assertEqual(self.poll(), 1)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.journal(), [])
        self.assertNotIn("last_success_at", self.health())

    def fail_inbox_projection(self, now):
        write = trello.save_json

        def interrupted(path, data):
            if path == self.inbox / "state.json":
                raise OSError("simulated write failure")
            return write(path, data)

        with unittest.mock.patch.object(trello, "save_json", side_effect=interrupted):
            self.assertEqual(self.poll(now), 1)

    def test_retry_after_inbox_projection_failure_does_not_duplicate_rows(self):
        self.assertEqual(self.poll(), 0)
        self.responses["/cards"][0]["name"] = "Paint north gate"
        self.fail_inbox_projection(MORNING + MINUTE)
        self.assertEqual(self.health()["since"], trello.iso(MORNING))
        self.assertEqual(self.poll(MORNING + 2 * MINUTE), 0)
        self.assertEqual([row["title"] for row in self.journal()], ["Sketch north gate", "Paint north gate"])
        self.assertEqual(self.state()["items"][self.journal()[-1]["key"]]["title"], "Paint north gate")

    def test_retry_projects_a_closure_already_in_the_journal(self):
        self.assertEqual(self.poll(), 0)
        key = self.journal()[0]["key"]
        self.responses["/cards"] = []
        self.fail_inbox_projection(MORNING + MINUTE)
        self.assertTrue(self.journal()[-1]["closed"])
        self.assertFalse(self.state()["items"][key]["closed"])
        self.assertEqual(self.poll(MORNING + 2 * MINUTE), 0)
        self.assertTrue(self.state()["items"][key]["closed"])
        self.assertEqual(self.state()["trello_snapshot"]["cards"], [])
        self.assertEqual(len(self.journal()), 2)
