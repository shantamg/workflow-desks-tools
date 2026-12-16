# Review source
'test unified'
import ast
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import flow  # noqa: E402
import portal  # noqa: E402
import flow_world  # noqa: E402
from test_portal import CFG, BOT, MAC, IPHONE, ORIGIN, UnixConnection, owner  # noqa: E402

TOOLING = "hub-node:/opt/demo/desks/tooling"
GARDEN_PLANNER = "green-bot:/opt/demo/desks/garden/planner"


def iid(ask_id):
    return portal.item_id(ask_id)


TOKEN_RE = re.compile(r'name="token" value="[^"]*"')


def untokened(text):
    return TOKEN_RE.sub('name="token" value=""', text)


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.world = flow_world.build(self.tmp.name)
        self.hq = Path(self.world["hq"])
        self.cfg = portal.Config(CFG, self.world["hq"], self.world["state"])
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        portal.Handler.portal.flow_watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def req(self, method, path, headers=None, body=None):
        conn = UnixConnection(self.sock)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data.decode("utf-8", "replace")

    def get(self, path, headers=None):
        return self.req("GET", path, headers or owner())

    def asks(self):
        return json.loads((self.hq / "data" / "asks.json").read_text())

    def set_asks(self, asks):
        data = self.asks()
        data["asks"] = asks
        (self.hq / "data" / "asks.json").write_text(json.dumps(data))

    def answer(self, ask_id, choice="A", accept_json=True):
        _, _, frag = self.get(f"/item/{iid(ask_id)}?frag=1")
        token = frag.split('name="token" value="')[1].split('"')[0]
        asked_at = frag.split('name="asked_at" value="')[1].split('"')[0]
        h = owner(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                    "Sec-Fetch-Site": "same-origin"})
        if accept_json:
            h["Accept"] = "application/json"
        return self.req("POST", "/answer", h, urlencode({"token": token, "ask": ask_id, "asked_at": asked_at,
                                                         "choice": choice}).encode())


class MacRunAnswerTests(Server):
    def test_stale_mac_run_view_cannot_record_an_answer(self):
        asks = self.asks()["asks"]
        ask = next(a for a in asks if a["key"] == "cache-size")
        ask["mac_run"] = "m-123456789abc"
        ask["mac_run_revision"] = "2026-12-08T19:00:00Z"
        self.set_asks(asks)
        folder = self.hq / "MAC" / "requests"
        folder.mkdir(parents=True)
        record = folder / (ask["mac_run"] + ".json")
        record.write_text(json.dumps({"ask_revision": "2026-12-08T20:00:00Z"}))
        code, _, body = self.answer(ask["id"])
        self.assertEqual(code, 409, body)
        self.assertIn("Mac run changed", body)
        ask["mac_run_revision"] = "2026-12-08T20:00:00Z"
        self.set_asks(asks)
        code, _, body = self.answer(ask["id"])
        self.assertEqual(code, 200, body)


class ItemIdTests(unittest.TestCase):
    def test_item_id_is_opaque_stable_and_matches_flow(self):
        a = portal.item_id(f"{TOOLING}:cache-size")
        self.assertRegex(a, r"^[0-9a-f]{16}$")
        self.assertEqual(a, portal.item_id(f"{TOOLING}:cache-size"))
        self.assertEqual("ask=" + a, flow.ask_ref(f"{TOOLING}:cache-size"))
        self.assertNotIn("cache", a)


class ItemRouteTests(Server):
    def test_owner_gets_a_standalone_page_with_the_answer_form(self):
        status, _, page = self.get(f"/item/{iid(TOOLING + ':gate-merge')}")
        self.assertEqual(status, 200)
        self.assertIn("<!doctype html>", page)
        self.assertIn("Gate fix: merge toolbox#12 before the release?", page)
        self.assertIn('<form class="answer"', page)
        self.assertIn('action="/answer"', page)
        self.assertIn(f'name="ask" value="{TOOLING}:gate-merge"', page)
        self.assertIn('name="choice" value="A"', page)
        self.assertIn('id="actions"', page)

    def test_fragment_is_one_article_for_the_dialog(self):
        status, _, frag = self.get(f"/item/{iid(TOOLING + ':gate-merge')}?frag=1")
        self.assertEqual(status, 200)
        self.assertTrue(frag.lstrip().startswith('<article class="sheet'), frag[:80])
        self.assertNotIn("<html", frag)
        self.assertIn('<form class="answer"', frag)

    def test_flow_queue_and_search_open_the_same_dialog(self):
        ref = iid(TOOLING + ":gate-merge")
        _, _, from_item = self.get(f"/item/{ref}?frag=1")
        _, _, from_flow = self.get(f"/flow?ask={ref}&frag=1")
        self.assertEqual(untokened(from_item), untokened(from_flow))
        _, _, queue = self.get("/")
        self.assertIn(f'data-sheet="ask={ref}"', queue)
        _, _, found = self.get("/search?frag=1&q=gate-merge", owner(**{"Sec-Fetch-Site": "same-origin"}))
        self.assertIn(f'data-sheet="ask={ref}"', found)

    def test_only_the_owner(self):
        ref = iid(TOOLING + ":gate-merge")
        for path in [f"/item/{ref}", f"/item/{ref}?frag=1", "/search?q=gate"]:
            for headers in [{}, owner(BOT), {"Tailscale-User-Login": "casey@example.invalid"},
                            owner(MAC, **{"Tailscale-User-Login": "user11@example.invalid"})]:
                status, _, body = self.req("GET", path, headers)
                self.assertEqual((status, body), (403, "Forbidden\n"), (path, headers))

    def test_script_fetches_refuse_cross_site(self):
        ref = iid(TOOLING + ":gate-merge")
        for path in [f"/item/{ref}?frag=1", "/search?frag=1&q=gate"]:
            for h in [{"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.example"}]:
                self.assertEqual(self.req("GET", path, owner(**h))[0], 403, (path, h))

        self.assertEqual(self.req("GET", f"/item/{ref}", owner(**{"Sec-Fetch-Site": "cross-site"}))[0], 200)

    def test_unknown_or_malformed_ids(self):
        for ref in ["0" * 16, "nothex", "a" * 17, "../etc", "%2e%2e"]:
            status, _, body = self.get(f"/item/{ref}?frag=1")
            self.assertEqual(status, 404, ref)
            self.assertIn("Not here any more", body)

    def test_question_text_is_escaped_and_links_go_through_the_allowlist(self):
        asks = self.asks()["asks"]
        asks[0] = dict(asks[0], question='Ship <script>alert(1)</script>?\nSee javascript:alert(2) and '
                                         'https://user:user13@example.invalid/x and https://github.com/o/r/pull/3')
        self.set_asks(asks)
        _, _, frag = self.get(f"/item/{iid(asks[0]['id'])}?frag=1")
        self.assertNotIn("<script>", frag)
        self.assertIn("&lt;script&gt;", frag)
        self.assertNotIn("user:pw", frag)
        self.assertNotIn('href="javascript:', frag)
        self.assertIn('href="https://github.com/o/r/pull/3"', frag)

    def test_answer_in_place_then_the_item_shows_its_receipt(self):
        ask_id = TOOLING + ":gate-merge"
        status, _, body = self.answer(ask_id)
        self.assertEqual(status, 200, body)
        res = json.loads(body)
        self.assertTrue(res["ok"])
        self.assertIn("strip", res)
        status, _, frag = self.get(f"/item/{iid(ask_id)}?frag=1")
        self.assertEqual(status, 200)
        self.assertIn("You answered", frag)
        self.assertIn('action="/undo"', frag)
        self.assertNotIn('<form class="answer"', frag)

    def test_a_second_dialog_open_before_the_answer_gets_a_stale_page_notice(self):
        ask_id = TOOLING + ":gate-merge"
        _, _, stale = self.get(f"/item/{iid(ask_id)}?frag=1")
        stale_token = stale.split('name="token" value="')[1].split('"')[0]
        self.assertEqual(self.answer(ask_id, "A")[0], 200)
        h = owner(Origin=ORIGIN, Accept="application/json", **{"Content-Type": "application/x-www-form-urlencoded",
                                                              "Sec-Fetch-Site": "same-origin"})
        asked_at = stale.split('name="asked_at" value="')[1].split('"')[0]
        for choice in ("B", "A"):
            status, _, body = self.req("POST", "/answer", h, urlencode(
                {"token": stale_token, "ask": ask_id, "asked_at": asked_at, "choice": choice}).encode())
            res = json.loads(body)
            self.assertEqual((status, res["ok"]), (409, False), choice)
            self.assertEqual(res["error"], "Already answered or acknowledged; this page is out of date.")
        ledger = [r for r in portal.Handler.portal.answers.all() if r["ask_id"] == ask_id]
        self.assertEqual(len(ledger), 1)

    def test_an_answered_ask_leaves_queue_flow_and_search_at_once(self):
        ask_id = TOOLING + ":gate-merge"
        ref = iid(ask_id)
        _, _, before = self.get("/flow")
        n_before = int(re.search(r'<p class="ybig"><b>(\d+)</b>', before).group(1))
        self.answer(ask_id)
        _, _, queue = self.get("/")
        self.assertNotIn(f'data-sheet="ask={ref}"', queue)
        _, _, after = self.get("/flow")
        self.assertEqual(int(re.search(r'<p class="ybig"><b>(\d+)</b>', after).group(1)), n_before - 1)
        _, _, found = self.get("/search?frag=1&q=gate-merge", owner(**{"Sec-Fetch-Site": "same-origin"}))
        self.assertNotIn(f'data-kind="ask" data-sheet="ask={ref}"', found)

    def test_a_closed_ask_leaves_the_list_on_the_next_gather(self):

        ask_id = "mac:/opt/demo/desks/life:trip"
        ref = iid(ask_id)
        self.assertIn(f'data-sheet="ask={ref}"', self.get("/")[2])
        self.set_asks([a for a in self.asks()["asks"] if a["id"] != ask_id])
        self.assertNotIn(f'data-sheet="ask={ref}"', self.get("/")[2])
        status, _, frag = self.get(f"/item/{ref}?frag=1")
        self.assertEqual(status, 404)
        self.assertIn("This ask was already answered, acknowledged or closed. This page is up to date.", frag)
        status, _, page = self.get(f"/item/{ref}")
        self.assertEqual(status, 404)
        self.assertIn("This ask was already answered, acknowledged or closed. This page is up to date.", page)

    def test_a_meeting_review_opens_its_card(self):
        asks = self.asks()["asks"]
        review = dict(asks[1], key="review-2026-12-03-pantry", kind="review",
                      review={"meeting": "pantry crew", "items": [], "state": {}, "rev": "r1"})
        self.set_asks(asks + [dict(review, id=review["id"].rsplit(":", 1)[0] + ":review-2026-12-03-pantry")])
        rid = review["id"].rsplit(":", 1)[0] + ":review-2026-12-03-pantry"
        status, _, frag = self.get(f"/item/{iid(rid)}?frag=1")
        self.assertEqual(status, 200)
        self.assertIn(f'href="/review/{portal.anchor(rid)}"', frag)
        self.assertNotIn('<form class="answer"', frag)


class _Forms(HTMLParser):

    def __init__(self):
        super().__init__()
        self.forms, self.cur = [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and (a.get("enctype") or "").lower() == "multipart/form-data":
            self.cur = (a.get("action"), [])
            self.forms.append(self.cur)
        elif self.cur and tag in ("input", "textarea", "select", "button") and a.get("name"):
            if a["name"] not in [n for n, _ in self.cur[1]]:
                self.cur[1].append((a["name"], tag == "input" and a.get("type") == "file"))

    def handle_endtag(self, tag):
        if tag == "form":
            self.cur = None


class MultipartFormTests(Server):


    def pages(self):
        import test_review_card as rc
        self.set_asks(self.asks()["asks"] + [rc.review_ask()])
        paths = ["/", "/flow"]
        for a in self.asks()["asks"]:
            paths += [f"/item/{iid(a['id'])}", f"/item/{iid(a['id'])}?frag=1"]
        for p in paths:
            status, _, body = self.get(p, owner(**{"User-Agent": IPHONE}))
            self.assertEqual(status, 200, p)
            yield p, body

    def test_every_multipart_form_the_portal_draws_posts_only_fields_the_server_accepts(self):
        seen = 0
        for path, body in self.pages():
            parser = _Forms()
            parser.feed(body)
            for action, fields in parser.forms:
                seen += 1
                boundary = "----hqformtest"
                parts = []
                for name, is_file in fields:
                    disp = f'form-data; name="{name}"' + ('; filename=""' if is_file else "")
                    parts.append(f"--{boundary}\r\nContent-Disposition: {disp}\r\n\r\n\r\n".encode())
                raw = b"".join(parts) + f"--{boundary}--\r\n".encode()
                with self.subTest(page=path, action=action, fields=[n for n, _ in fields]):
                    try:
                        portal.form_from_parts(portal.parse_multipart(raw, boundary))
                    except ValueError as e:
                        self.fail(f"{action} on {path} posts a field the server refuses: {e}")
        self.assertGreater(seen, 5, "the world draws multipart forms (answer, note)")


class QueueTests(Server):
    def test_queue_groups_by_topic_with_unsorted_fallback(self):
        asks = self.asks()["asks"]
        asks[2] = dict(asks[2], topic_id="merge-path")
        self.set_asks(asks)
        _, _, page = self.get("/")
        self.assertIn('id="topic-merge-path"', page)
        self.assertIn('id="topic-unsorted"', page)
        merge = re.search(r'id="topic-merge-path".*?</details>', page, re.S).group(0)
        self.assertIn(iid(TOOLING + ":gate-merge"), merge)

    def test_rows_link_to_the_item_page_and_keep_their_old_anchor(self):
        ask_id = TOOLING + ":gate-merge"
        _, _, page = self.get("/")
        row = re.search(rf'<li[^>]* id="{portal.anchor(ask_id)}"[^>]*>.*?</li>', page, re.S).group(0)
        self.assertIn(f'href="/item/{iid(ask_id)}"', row)
        self.assertIn(f'data-sheet="ask={iid(ask_id)}"', row)

    def test_fyi_stays_apart_from_decisions(self):
        _, _, page = self.get("/")
        fyi = re.search(r'id="fyi".*?</details>', page, re.S).group(0)
        self.assertIn(iid(TOOLING + ":gate-order"), fyi)

    def test_action_bar_search_and_dialogs(self):
        for path in ["/", "/flow", f"/flow?desk={quote(TOOLING[0:0] + 'hub-node:/opt/demo/desks/tooling', safe=':/')}"]:
            status, _, page = self.get(path)
            self.assertEqual(status, 200, path)
            bar = re.search(r'<nav id="actions".*?</nav>', page, re.S).group(0)
            for label in ("Add note", "Chat", "Search"):
                self.assertIn(label, bar, path)
            self.assertIn('id="fsheet"', page, path)
            self.assertIn('id="note-sheet"', page, path)
            self.assertIn('id="search-sheet"', page, path)
            self.assertIn('/sheet.js', page, path)

        _, _, page = self.get("/flow")
        note = re.search(r'<dialog id="note-sheet".*?<dialog id="chat-sheet"', page, re.S).group(0)
        self.assertIn('action="/note"', note)
        self.assertIn('enctype="multipart/form-data"', note)
        self.assertIn('name="token"', note)

    def test_no_second_grouping_or_filter(self):
        _, _, page = self.get("/")
        self.assertNotIn('name="groupby"', page)

    def test_reminders_are_one_compact_panel(self):
        (self.hq / "data" / "reminders.json").write_text(json.dumps({"reminders": [
            {"id": "c" * 24, "due": "2026-12-01", "title": "Water the <ferns>", "kind": "reminder"}]}))
        _, _, page = self.get("/")
        panel = re.search(r'<details class="sec reminders" id="reminders" data-keep>.*?</details>', page, re.S).group(0)
        self.assertIn("1 due", panel)
        self.assertRegex(panel, r"next: [^,<]+, Water the &lt;ferns&gt;")
        self.assertIn('<section id="due"', panel)
        self.assertIn('action="/reminder"', panel)

    def test_digest_links_use_the_flow_allowlist(self):
        (self.hq / "data" / "digest.json").write_text(json.dumps({"next": {}, "due": [
            {"period": "daily", "slot": "2026-12-07T08:00", "asks": [], "reports": [
                {"title": "Good", "link": "https://github.com/o/r/pull/9", "desk": {"label": "T"}},
                {"title": "Creds", "link": "https://user:user13@example.invalid/", "desk": {"label": "T"}},
                {"title": "Plain", "link": "http://evil.example/", "desk": {"label": "T"}},
                {"title": "Quote", "link": 'https://x.example/"onmouseover="a', "desk": {"label": "T"}}]}]}))
        _, _, page = self.get("/")
        sec = re.search(r'id="digest".*?</details></details>', page, re.S).group(0)
        self.assertIn('href="https://github.com/o/r/pull/9"', sec)
        self.assertNotIn("user:pw", sec)
        self.assertNotIn('href="http://evil.example/', sec)
        self.assertNotIn('"onmouseover', sec)


class FlowTests(Server):
    def test_you_is_a_count_and_a_queue_link_not_a_second_inbox(self):
        _, _, page = self.get("/flow")
        you = re.search(r'<section class="you.*?</section>', page, re.S).group(0)
        self.assertRegex(you, r'<p class="ybig"><b>\d+</b>')
        self.assertIn('href="/"', you)
        self.assertNotIn('class="qlist c-needs"', you)

    def test_ask_sheet_answers_in_place(self):
        ref = iid(TOOLING + ":gate-merge")
        _, _, frag = self.get(f"/flow?ask={ref}&frag=1")
        self.assertIn('<form class="answer"', frag)
        self.assertNotIn("on the Asks tab", frag)

    def test_agent_sheet_links_its_open_asks_to_the_same_dialog(self):
        addr = self.world["addresses"]["gate-fix"]
        _, _, frag = self.get(f"/flow?agent={addr}&frag=1")
        self.assertIn(f'data-sheet="ask={iid(TOOLING + ":gate-merge")}"', frag)


class SearchTests(Server):
    def search(self, q):
        status, _, body = self.get("/search?frag=1&" + urlencode({"q": q}), owner(**{"Sec-Fetch-Site": "same-origin"}))
        return status, body

    def test_exact_key_comes_first(self):
        _, body = self.search("gate-merge")
        first = re.search(r'data-sheet="([^"]+)"', body).group(1)
        self.assertEqual(first, "ask=" + iid(TOOLING + ":gate-merge"))

    def test_finds_asks_notes_answers_desks_sessions_and_items(self):
        kinds = set()
        for q in ["cabin", "gate queue fair", "queue a line", "garden", "gate-fix", "gate"]:
            _, body = self.search(q)
            kinds |= set(re.findall(r'data-kind="(\w+)"', body))
        self.assertTrue({"ask", "note", "answer", "desk", "session", "item"} <= kinds, kinds)

    def test_every_word_must_match_and_case_is_ignored(self):
        _, body = self.search("CABIN march")
        self.assertIn("Book the cabin for March?", body)
        _, body = self.search("cabin september")
        self.assertNotIn("Book the cabin", body)

    def test_results_quote_the_matching_text_and_say_how_fresh(self):
        _, body = self.search("frost")
        self.assertIn('<span class="rsnip">The frost hit it twice.</span>', body)
        self.assertRegex(body, r"questions as of [^.;]+ ago")

    def test_unreadable_questions_never_read_as_no_match(self):
        (self.hq / "data" / "asks.json").write_text("{not json")
        _, body = self.search("zzqx")
        self.assertIn("in what could be searched", body)
        self.assertIn("Unreachable: questions", body)

    def test_a_topic_finds_its_questions_by_its_other_words(self):
        asks = self.asks()["asks"]
        asks[3] = dict(asks[3], topic_id="email-pilot")
        self.set_asks(asks)
        _, body = self.search("inbox pilot")
        self.assertIn(f'data-sheet="ask={iid(asks[3]["id"])}"', body)
        self.assertIn("Email pilot", body)

    def test_no_match_says_what_was_searched(self):
        _, body = self.search("zebra-unicorn")
        self.assertIn("No match", body)
        self.assertIn('class="coverage"', body)
        self.assertIn("not searched", body.lower())

    def test_results_are_escaped(self):
        asks = self.asks()["asks"]
        asks[0] = dict(asks[0], question="Pick <img src=x onerror=alert(1)> now?")
        self.set_asks(asks)
        _, body = self.search("pick")
        self.assertNotIn("<img src=x", body)
        self.assertIn("&lt;img src=x", body)

    def test_limits(self):
        self.assertEqual(self.search("x" * 201)[0], 400)
        status, body = self.search("")
        self.assertEqual(status, 200)
        self.assertNotIn("data-sheet", body)

    def test_no_message_bodies_or_hidden_sources(self):
        _, body = self.search("currency")
        self.assertNotIn("data-sheet", body)



class AskVisibilityBoundaryTests(unittest.TestCase):
    def test_owner_views_and_handlers_cannot_bypass_ask_visibility(self):
        tree = ast.parse((HERE.parent / "portal.py").read_text())
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

        def enclosing(node, kind):
            while node in parents:
                node = parents[node]
                if isinstance(node, kind):
                    return node.name
            return None

        raw_reads, raw_view_uses, handler_writes, handler_calls = [], [], [], []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                    and node.value.id == "view" and isinstance(node.slice, ast.Constant) and node.slice.value == "asks"):
                call = parents[node]
                raw_view_uses.append(ast.unparse(call.func) if isinstance(call, ast.Call) else None)
            if not isinstance(node, ast.Call):
                continue
            callee = ast.unparse(node.func)
            caller = enclosing(node, ast.FunctionDef)
            if callee in ("read_asks", "lowered_view"):
                raw_reads.append((callee, caller))
            if enclosing(node, ast.ClassDef) == "Handler":
                if callee in {"self.portal.answers.answer", "self.portal.answers.answer_item", "self.portal.answers.mark"}:
                    handler_writes.append((callee, caller))
                if callee in {"self._answer", "self._answer_item", "self._mark"}:
                    handler_calls.append((callee, caller))



        self.assertCountEqual(raw_reads, [("read_asks", "view"), ("read_asks", "owner_asks"),
                                          ("lowered_view", "owner_ask_lists")])
        self.assertCountEqual(raw_view_uses, ["owner_ask_lists", "mac_sync_age", "note_steps"])
        self.assertCountEqual(handler_writes, [("self.portal.answers.answer", "_answer"),
                                              ("self.portal.answers.answer_item", "_answer_item"),
                                              ("self.portal.answers.mark", "_mark")])
        self.assertCountEqual(handler_calls, [("self._answer", "_ask_post"), ("self._mark", "_ask_post"),
                                             ("self._answer_item", "_answer")])


class SheetScriptTests(unittest.TestCase):
    def test_a_refill_in_flight_never_replaces_a_draft_typed_meanwhile(self):
        import subprocess
        p = subprocess.run(["node", str(HERE / "sheet_draft_harness.js"), str(HERE.parent / "static" / "sheet.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_a_redraw_after_a_tap_keeps_every_unsent_draft_in_the_dialog_and_on_the_item_page(self):
        import subprocess
        p = subprocess.run(["node", str(HERE / "sheet_redraw_drafts_harness.js"), str(HERE.parent / "static" / "sheet.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_fills_answered_out_of_order_keep_the_newest_dialog_item_page_and_search(self):
        import subprocess
        p = subprocess.run(["node", str(HERE / "fill_order_harness.js"), str(HERE.parent / "static" / "sheet.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_only_the_draft_guarded_fallback_can_reload_the_portal(self):
        reload = re.compile(r"\blocation\s*(?:\.\s*(?:reload|replace|assign)|\[\s*['\"](?:reload|replace|assign))")
        strip_comments = lambda src: re.sub(r"(^|\s)//[^\n]*", r"\1", src)
        app = strip_comments(portal.SCRIPT)
        fallback = re.search(r"function reloadSafely\(\)\{.*?\nwindow\.HQReload", app, re.S).group()
        self.assertEqual(len(reload.findall(fallback)), 1)
        self.assertRegex(fallback, r"if\(busy\(\)\).*?return false")
        sources = [app.replace(fallback, ""), strip_comments(flow.SCRIPT)]
        sources.extend(strip_comments(p.read_text()) for p in (HERE.parent / "static").glob("*.js"))
        self.assertEqual(reload.findall("\n".join(sources)), [])

    def test_every_fragment_replacement_goes_through_the_one_swap(self):

        import flow
        code = lambda src: re.sub(r"(^|\s)//[^\n]*", r"\1", src)
        sheet = code((HERE.parent / "static" / "sheet.js").read_text())
        replace = re.compile(r"innerHTML\s*=|outerHTML|insertAdjacentHTML|replaceChildren|replaceWith")
        put = re.search(r"function put\(.*?\nfunction ", sheet, re.S).group(0)
        self.assertTrue(replace.search(put))
        self.assertEqual(replace.findall(sheet.replace(put, "")), [], "sheet.js replaces markup outside put()")
        for name, src in (("app.js", portal.SCRIPT), ("flow.js", flow.SCRIPT)):
            self.assertEqual(replace.findall(code(src)), [], f"{name} replaces markup itself, not through HQSwap")

        self.assertEqual(len(re.findall(r"\bfetch\(", sheet)), 1)
        self.assertIn("function fetched(o,signal){return fetch(", sheet)

        posts = [portal.SCRIPT[m.start():m.start() + 40] for m in re.finditer(r"\bfetch\(", portal.SCRIPT)]
        self.assertEqual(len(posts), 3, posts)
        self.assertTrue(all(p.startswith(("fetch(here(),{cache", "fetch(act,{method:'P", "fetch('/push/subscri"))
                            for p in posts), posts)

        self.assertEqual(len(re.findall(r"\bfetch\(", flow.SCRIPT)), 1)

        uses = re.findall(r"\bget\(url\)|get:get\b|get:held304\b", flow.SCRIPT)
        self.assertEqual(sorted(uses), ["get(url)", "get(url)", "get:get", "get:get", "get:held304", "get:held304"], uses)
        self.assertNotIn("DOMParser", flow.SCRIPT)
        self.assertNotIn("HQLatest", portal.SCRIPT + flow.SCRIPT + sheet)

    def test_an_item_opened_from_search_returns_to_the_result_row(self):
        import subprocess
        p = subprocess.run(["node", str(HERE / "sheet_search_focus_harness.js"), str(HERE.parent / "static" / "sheet.js")],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


