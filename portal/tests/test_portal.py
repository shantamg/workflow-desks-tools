# Review source
'test portal'
import http.client
import importlib.util
import itertools
import json
import os
import re
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zlib
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import portal  # noqa: E402

os.environ["DESK_ONLY_HC"] = "/nonexistent/hc"
os.environ.pop("HC_TERMINAL_ID", None)
spec = importlib.util.spec_from_file_location("desk", HERE.parent.parent / "desk" / "desk.py")
desk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desk)

portal.OWNER_TZ = "America/Tijuana"
OWNER = "casey@example.invalid"
MAC, IPHONE, BOT = "192.0.2.1", "192.0.2.3", "192.0.2.4"
ORIGIN = "https://node1.example.invalid"
CFG = {"viewers": [OWNER], "viewer_ips": [MAC, IPHONE], "origin": ORIGIN,
       "usage_url": "https://node2.example.invalid", "machine": "hub-node"}
NOW = 1_796_000_000


def owner(ip=MAC, **extra):
    return dict({"Tailscale-User-Login": OWNER, "X-Forwarded-For": ip}, **extra)


class Fixture(unittest.TestCase):
    def setUp(self):
        free = mock.patch.object(portal, "free_bytes", lambda path: 1 << 50)
        free.start()
        self.addCleanup(free.stop)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.hq = root / "hq"
        (self.hq / "INBOX").mkdir(parents=True)
        (self.hq / "data").mkdir()
        self.cfg = portal.Config(CFG, self.hq, root / "state")
        self.cfg.state.mkdir()
        self.notes = portal.Notes(self.cfg)
        self.desks = [{"machine": "hub-node", "path": "/opt/demo/desks/hq", "label": "HQ / Headquarters"},
                      {"machine": "model-node", "path": "/opt/demo/desks/product/planner",
                       "label": "Product / <b>planner</b>"}]
        self.write_data("desks", self.desks)
        self.write_data("asks", [])

    def tearDown(self):
        self.tmp.cleanup()

    def write_data(self, name, items):
        (self.hq / "data" / f"{name}.json").write_text(
            json.dumps({"generated_at": portal.iso(NOW - 60), name: items}))


class AccessTests(unittest.TestCase):
    cfg = portal.Config(CFG, "/x", "/y")

    def test_owner_from_mac_or_iphone(self):
        self.assertTrue(portal.access_ok(owner(MAC), self.cfg))
        self.assertTrue(portal.access_ok(owner(IPHONE), self.cfg))
        self.assertTrue(portal.access_ok(owner(MAC, **{"Tailscale-User-Login": " Casey@example.invalid "}), self.cfg))

    def test_bot_logged_in_as_owner_is_refused(self):
        self.assertFalse(portal.access_ok(owner(BOT), self.cfg))

    def test_missing_or_wrong_identity(self):
        self.assertFalse(portal.access_ok({"X-Forwarded-For": MAC}, self.cfg))
        self.assertFalse(portal.access_ok(owner(MAC, **{"Tailscale-User-Login": "user8@example.invalid"}), self.cfg))
        self.assertFalse(portal.access_ok({"Tailscale-User-Login": OWNER}, self.cfg))
        self.assertFalse(portal.access_ok({}, self.cfg))

    def test_last_forwarded_hop_decides(self):
        self.assertTrue(portal.access_ok(owner(f"{BOT}, {MAC}"), self.cfg))
        self.assertFalse(portal.access_ok(owner(f"{MAC}, {BOT}"), self.cfg))

    def test_config_needs_ips(self):
        with self.assertRaises(SystemExit):
            portal.Config(dict(CFG, viewer_ips=[]), "/x", "/y")

    def test_csp_stays_strict(self):
        csp = portal.SECURITY_HEADERS["Content-Security-Policy"]
        self.assertEqual(csp, "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' blob:; "
                              "manifest-src 'self'; connect-src 'self'; worker-src 'self'; form-action 'self' https://t.me; "
                              "base-uri 'none'; "
                              "frame-ancestors 'none'")

    def test_referrer_policy_lets_browsers_send_origin(self):


        self.assertEqual(portal.SECURITY_HEADERS["Referrer-Policy"], "same-origin")

    def test_same_origin(self):
        ok = portal.same_origin
        self.assertTrue(ok({"Origin": ORIGIN}, self.cfg))
        self.assertTrue(ok({"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}, self.cfg))
        self.assertFalse(ok({}, self.cfg))
        self.assertFalse(ok({"Origin": "null"}, self.cfg))
        self.assertFalse(ok({"Origin": "https://node2.example.invalid"}, self.cfg))
        self.assertFalse(ok({"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"}, self.cfg))
        self.assertFalse(ok({"Origin": ORIGIN, "Sec-Fetch-Site": "same-site"}, self.cfg))


class TokenTests(unittest.TestCase):
    key = b"k" * 32

    def test_round_trip(self):
        token = portal.issue_token(self.key, NOW)
        nonce = portal.check_token(self.key, token, NOW + 5)
        self.assertRegex(nonce, portal.NONCE_RE)
        self.assertNotEqual(nonce, portal.check_token(self.key, portal.issue_token(self.key, NOW), NOW))

    def test_refused(self):
        token = portal.issue_token(self.key, NOW)
        ts, nonce, sig = token.split(".")
        for bad in ["", "x", f"{ts}.{nonce}", f"{ts}.{nonce}.{'0' * 32}", f"{int(ts) + 1}.{nonce}.{sig}",
                    f"{ts}.{'a' * 24}.{sig}", token + "x"]:
            self.assertIsNone(portal.check_token(self.key, bad, NOW), bad)
        self.assertIsNone(portal.check_token(b"other" * 7, token, NOW))
        self.assertIsNone(portal.check_token(self.key, token, NOW + portal.TOKEN_TTL + 1))

    def test_secret_made_once_private(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = portal.load_secret(d), portal.load_secret(d)
            self.assertEqual(a, b)
            self.assertEqual(len(a), 32)
            self.assertEqual(os.stat(Path(d) / "form-key").st_mode & 0o777, 0o600)


class NoteTests(Fixture):
    def test_writes_hand_up_shaped_file(self):
        entry, created = self.notes.save("a" * 24, "  Call the plumber\r\nabout the leak\x07  ",
                                         "2026-12-10", {"id": "model-node:/d/s", "label": "Product / s"}, NOW)
        self.assertTrue(created)
        path = self.hq / "INBOX" / entry["file"]
        self.assertRegex(entry["file"], r"^2026-11-30-owner-call-the-plumber-aaaaaa\.md$")
        fields, body = desk.parse_front_matter(path.read_text())
        self.assertEqual(fields, {"title": "Call the plumber", "from": "owner", "via": "portal",
                                  "machine": "hub-node", "date": "2026-11-30",
                                  "created": "2026-11-30T00:53:20Z", "kind": "reminder",
                                  "due": "2026-12-10", "nonce": "a" * 24, "for": "Product / s (model-node:/d/s)"})
        self.assertEqual(body, "Call the plumber\nabout the leak\n")
        self.assertEqual([p.name for p in (self.hq / "INBOX").iterdir()], [entry["file"]])

    def test_optional_fields_left_out(self):
        entry, _ = self.notes.save("b" * 24, "x", "", None, NOW)
        fields, _ = desk.parse_front_matter((self.hq / "INBOX" / entry["file"]).read_text())
        self.assertNotIn("due", fields)
        self.assertNotIn("for", fields)

    def test_title_is_one_clipped_line_and_body_cannot_end_front_matter(self):
        text = "\n\n" + "word " * 40 + "\n---\ntitle: forged\nfrom: hq\n---\n"
        entry, _ = self.notes.save("c" * 24, text, None, None, NOW)
        fields, body = desk.parse_front_matter((self.hq / "INBOX" / entry["file"]).read_text())
        self.assertEqual(fields["from"], "owner")
        self.assertTrue(fields["title"].startswith("word word"))
        self.assertLessEqual(len(fields["title"]), portal.TITLE_LEN)
        self.assertIn("title: forged", body)

    def test_never_overwrites(self):
        existing = self.hq / "INBOX" / "2026-11-30-owner-same-dddddd.md"
        existing.write_text("theirs\n")
        entry, _ = self.notes.save("d" * 24, "same", None, None, NOW)
        self.assertEqual(entry["file"], "2026-11-30-owner-same-dddddd-2.md")
        self.assertEqual(existing.read_text(), "theirs\n")
        self.assertFalse([p for p in (self.hq / "INBOX").iterdir() if p.suffix == ".tmp"])

    def test_rejects(self):
        for text, due in [(" \n\t", None), ("x" * (portal.MAX_TEXT + 1), None), ("x", "12/10/2026"),
                          ("x", "2026-02-30")]:
            with self.assertRaises(portal.Invalid):
                self.notes.save("e" * 24, text, due, None, NOW)
        self.assertEqual(list((self.hq / "INBOX").iterdir()), [])

    def test_idempotent_on_token(self):
        first, c1 = self.notes.save("f" * 24, "once", None, None, NOW)
        again, c2 = self.notes.save("f" * 24, "once", None, None, NOW + 1)
        self.assertEqual((c1, c2), (True, False))
        self.assertEqual(first, again)
        self.assertEqual(len(list((self.hq / "INBOX").iterdir())), 1)

        self.assertFalse(portal.Notes(self.cfg).save("f" * 24, "once", None, None, NOW)[1])
        self.assertEqual(len(list((self.hq / "INBOX").iterdir())), 1)

    def test_idempotent_under_concurrent_taps(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(
            self.notes.save("9" * 24, "tap", None, None, NOW))) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len(list((self.hq / "INBOX").iterdir())), 1)
        self.assertEqual(len(self.cfg.state.joinpath("notes.jsonl").read_text().splitlines()), 1)

    def test_states(self):
        a, _ = self.notes.save("1" * 24, "first", None, None, NOW)
        b, _ = self.notes.save("2" * 24, "second", None, None, NOW + 1)
        c, _ = self.notes.save("3" * 24, "third", None, None, NOW + 2)
        (self.hq / "INBOX" / "triaged").mkdir()
        os.replace(self.hq / "INBOX" / a["file"], self.hq / "INBOX" / "triaged" / a["file"])
        os.unlink(self.hq / "INBOX" / b["file"])
        recent = self.notes.recent()
        self.assertEqual([(n["title"], n["state"]) for n in recent],
                         [("third", "new"), ("second", "moved"), ("first", "triaged")])

    def test_recent_is_last_twenty(self):
        for i in range(25):
            self.notes.save(f"{i:024x}", f"n{i}", None, None, NOW + i)
        recent = self.notes.recent()
        self.assertEqual(len(recent), 20)
        self.assertEqual(recent[0]["title"], "n24")
        self.assertEqual(recent[-1]["title"], "n5")


class DeskWatchTests(Fixture):


    def inbox_view(self):
        inbox = self.hq / "INBOX"
        items = [(p.name, desk.parse_front_matter(p.read_text())[0], False) for p in sorted(inbox.glob("*.md"))]
        return desk.build_view([], [], items, NOW * 1000)

    def test_one_event_then_none(self):
        _, state = desk.diff_events(None, self.inbox_view(), NOW * 1000)

        (self.hq / "INBOX" / ".portal-abc.tmp").write_text("---\ntitle: half\n")
        entry, _ = self.notes.save("4" * 24, "Batch the <weekly> review", None, None, NOW)
        events, state = desk.diff_events(state, self.inbox_view(), NOW * 1000)
        self.assertEqual([(ev["kind"], ev["id"]) for ev in events], [("inbox_new", f"inbox_new:{entry['file']}")])
        self.assertEqual(events[0]["text"], 'new inbox item "Batch the <weekly> review" from owner')
        line = desk.notify_line(events)
        self.assertTrue(line.startswith(desk.WATCH_MARK))
        self.assertEqual(desk.prompt_kind(line), "agent")
        events, state = desk.diff_events(state, self.inbox_view(), NOW * 1000)
        self.assertEqual(events, [])
        (self.hq / "INBOX" / "triaged").mkdir()
        os.replace(self.hq / "INBOX" / entry["file"], self.hq / "INBOX" / "triaged" / entry["file"])
        self.assertEqual(self.inbox_view()["inbox"], [])
        self.assertEqual(desk.diff_events(state, self.inbox_view(), NOW * 1000)[0], [])

    def test_master_renders_it(self):
        self.notes.save("5" * 24, "Renew the domain", "2026-12-20", None, NOW)
        view = self.inbox_view()
        self.assertEqual(view["inbox"][0]["from"], "owner")
        self.assertEqual(view["inbox"][0]["kind"], "reminder")
        items = [(i["file"], desk.parse_front_matter((self.hq / "INBOX" / i["file"]).read_text())[0], False)
                 for i in view["inbox"]]
        self.assertIn("- [Renew the domain](INBOX/", desk.render_master([], [], items, NOW * 1000, "test"))


def view_of(hq, notes, answers):
    asks, at = portal.read_asks(hq)
    return {"asks": asks, "asks_at": at, "answers": answers.recent(), "delivery": portal.read_delivery(hq),
            "backlog": portal.read_backlog(hq), "notes": notes.recent(), "desks": portal.read_desks(hq),
            "chat_ready": True, "live": answers.live_ask_ids()}


def ask(key, at, q, options=("A: yes", "B: <no>"), priority=None, order=None, desk="Product / s", recommend=None):
    a = {"id": f"model-node:/d/{desk[-1]}:{key}", "key": key,
         "desk": {"machine": "model-node", "path": f"/d/{desk[-1]}", "label": desk}, "question": q,
         "options": list(options), "recommend": recommend, "asked_at": portal.iso(at),
         "asked_by": {"label": "Product / w (model-node/t5)", "link": "https://herdr.invalid/model-node/t5"}}
    if priority is not None:
        a["priority"] = priority
    if order is not None:
        a["order"] = order
    return a


def qrow(ask_id):

    return f'<li class="row qrow" id="{portal.anchor(ask_id)}"'


class RenderTests(Fixture):
    def page(self, now=NOW, **kw):
        answers = portal.Answers(self.cfg)
        return portal.render_page(self.cfg, itertools.repeat("TOKEN"), view_of(self.hq, self.notes, answers),
                                  now, **kw)

    def test_timed_asks_pin_by_deadline_and_move_to_waiting_when_missed(self):
        now = portal.iso_ts("2026-12-08T18:00:00Z")
        fyi = dict(ask("prep", now, "Read meeting prep", priority=3), kind="fyi",
                   needed_by="2026-12-08T18:06:00Z")
        decision = dict(ask("booking", now, "Pick a room", priority=2), needed_by="2026-12-08T18:30:00Z")
        urgent = ask("down", now, "Unrelated urgent item", priority=1)
        self.write_data("asks", [urgent, decision, fyi])
        anchors = [f'id="{portal.anchor(a["id"])}"' for a in (fyi, decision)]
        page = self.page(now)
        self.assertLess(page.index(anchors[0]), page.index(anchors[1]))
        self.assertLess(page.index(anchors[1]), page.index('id="urgent"'))
        self.assertEqual([page.count(a) for a in anchors], [1, 1])
        self.assertIn("Needed by Tue Dec 8, 10:06 AM PST (in 6 min)", page)
        self.assertIn("Needed by Tue Dec 8, 10:06 AM PST (in 1 min)", self.page(now + 330))
        page = self.page(now + 360)
        self.assertLess(page.index(anchors[1]), page.index('id="urgent"'))
        self.assertLess(page.index('id="waiting"'), page.index(anchors[0]))
        self.assertIn("<strong>Missed</strong> · needed by Tue Dec 8, 10:06 AM PST", page)

    def test_timed_reply_pins_then_shows_missed_in_waiting(self):
        now = portal.iso_ts("2026-12-08T18:00:00Z")
        timed = dict(ask("timed-reply", now, "Answer to your note abc123: Update", priority=3),
                     kind="fyi", needed_by="2026-12-08T18:06:00Z")
        untimed = dict(ask("untimed-reply", now, "Answer to your note abc124: Another update", priority=3),
                       kind="fyi")
        self.write_data("asks", [timed, untimed])
        row = f'id="{portal.anchor(timed["id"])}"'
        page = self.page(now)
        self.assertLess(page.index('id="needed-by"'), page.index(row))
        self.assertEqual(page.count(row), 1)
        self.assertIn("Another update", page)
        page = self.page(now + 360)
        self.assertNotIn('id="needed-by"', page)
        self.assertLess(page.index('id="waiting"'), page.index(row))
        self.assertEqual(page.count(row), 1)
        self.assertIn("<strong>Missed</strong> · needed by Tue Dec 8, 10:06 AM PST", page)

    def test_home_screen_and_form(self):
        page = self.page()
        for needle in ['name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"',
                       'name="apple-mobile-web-app-capable" content="yes"',
                       'name="apple-mobile-web-app-title" content="HQ Portal"',
                       'rel="apple-touch-icon" href="/icon-180.png"', 'rel="manifest"', "<title>HQ Portal</title>",
                       'action="/note"', 'name="token" value="TOKEN"',
                       '<details class="more"><summary>More: pick a desk</summary>',
                       '<option value="">HQ decides</option>',
                       'value="model-node:/opt/demo/desks/product/planner">Product / &lt;b&gt;planner&lt;/b&gt;',
                       "Nothing is waiting on you.", "No notes yet."]:
            self.assertIn(needle, page)
        self.assertNotIn("<b>", page)
        self.assertNotIn("archive-node", page)
        self.assertNotIn("Usage", page)

        self.assertIn('<a class="act" href="#note-sheet" data-open="note-sheet">Add note</a>', page)
        self.assertLess(page.index("</main>"), page.index('<dialog id="note-sheet" class="asheet"'))
        self.assertLess(page.index('<dialog id="note-sheet"'), page.index('id="note"'))
        self.assertNotIn('name="kind"', page)
        self.assertNotIn("<style", page)
        self.assertNotIn(' style="', page)
        self.assertNotIn(" onclick", page)
        self.assertEqual(re.findall(r"<script[^>]*>", page), ['<script src="/sheet.js">', '<script src="/app.js">'])

    def test_asks_are_rows_oldest_first_and_their_dialogs_answer_forms_escaped(self):
        newer, older = ask("newer", NOW - 600, "second?"), ask("older", NOW - 7200, "<img src=x onerror=1>",
                                                                 recommend="B")
        self.write_data("asks", [newer, older])
        page = self.page()
        self.assertLess(page.index("&lt;img src=x onerror=1&gt;"), page.index("second?"))
        self.assertNotIn("<img", page)
        self.assertIn('<span class="sub">Product / s · older · 2 h</span>', page)
        self.assertNotIn('action="/answer"', page)
        self.assertIn("<title>HQ Portal (2)</title>", page)
        self.assertNotIn('<a href="https://herdr.invalid', page)
        body = portal.render_item_body(older, NOW, "TOKEN")
        self.assertNotIn("<img", body)
        self.assertIn("&lt;img src=x onerror=1&gt;", body)
        self.assertIn("asked 2.0 h ago · by Product / w (model-node/t5)", body)
        self.assertIn("asked 10 min ago · by Product / w (model-node/t5)", portal.render_item_body(newer, NOW, "TOKEN"))
        self.assertIn('<button class="opt" type="submit" name="choice" value="A"><span class="k">A</span>'
                      '<span class="t">yes</span></button>', body)
        self.assertIn('<button class="opt rec" type="submit" name="choice" value="B"><span class="k">B</span>'
                      '<span class="t">&lt;no&gt;<span class="tag">Recommended</span></span></button>', body)
        self.assertEqual(body.count('action="/answer"'), 1)
        self.assertIn('name="token" value="TOKEN"', body)
        self.assertIn('name="ask" value="model-node:/d/s:older"', body)
        self.assertNotIn('<a href="https://herdr.invalid', body)

    def test_groups_by_topic_most_pressing_open_rest_collapsed(self):
        self.write_data("asks", [
            dict(ask("p2-old", NOW - 9000, "p2 old"), blocks="the gate release"),
            ask("p3", NOW - 99999, "p3 oldest", priority=3),
            ask("p1-second", NOW - 100, "p1 b", priority=1, order=2, desk="Tooling / t"),
            ask("p1-first", NOW - 50, "p1 a", priority=1, order=1, desk="Tooling / t"),
            ask("p1-unordered", NOW - 99999, "p1 c", priority=1, desk="Other / o"),
            dict(ask("p2-new", NOW - 60, "p2 new"), blocks="the gate release"),
            ask("merge", NOW - 999999, "Turn on the merge path ruleset?", priority=3)])
        page = self.page()
        listed = page[page.index('id="waiting"'):]
        order = [listed.index(x) for x in ('id="topic-unsorted"', "p1 a", "p1 b", "p1 c", "p2 old", "p2 new",
                                           "p3 oldest", 'id="topic-merge-path"', "merge path ruleset")]
        self.assertEqual(order, sorted(order))
        self.assertIn('<details class="grp topic" id="topic-unsorted" data-keep open><summary>'
                      '<span class="gname">Unsorted</span><span class=gsub>3 urgent · 2 blocking</span>'
                      '<span class="count">6</span></summary>', page)
        self.assertIn('<details class="grp topic" id="topic-merge-path" data-keep><summary>'
                      '<span class="gname">Merge path</span><span class="count">1</span></summary>', page)
        self.assertEqual(re.findall(r'<details class="grp[^"]*" id="([^"]+)"', page),
                         ["topic-unsorted", "topic-merge-path"])
        self.assertEqual(page.count(" data-keep open><summary><span class=\"gname\">"), 1)
        self.assertIn('<h2>Waiting on you <span class="count">7</span></h2>', page)

    def test_without_urgent_asks_the_first_group_present_is_open(self):
        self.write_data("asks", [ask("p3", NOW - 60, "only low", priority=3)])
        self.assertIn('id="topic-unsorted" data-keep open', self.page())

    def test_no_action_unless_you_object_is_apart_and_collapsed(self):
        self.write_data("asks", [
            ask("real", NOW - 60, "A real decision", priority=3),
            ask("fyi1", NOW - 50, "16. Just so you know", options=["OK", "Object"], priority=3),
            ask("fyi2", NOW - 40, "17. Also this", options=["ok", "Object"], priority=2),
            ask("three", NOW - 30, "Not an FYI: three options", options=["OK", "Object", "Later"], priority=3),
            ask("other", NOW - 20, "Not an FYI: other words", options=["Yes", "No"], priority=3)])
        page = self.page()
        self.assertTrue(portal.is_fyi(ask("x", NOW, "q", options=["OK", "Object"])))
        self.assertFalse(portal.is_fyi(ask("x", NOW, "q", options=["OK", "Object", "Later"])))
        self.assertFalse(portal.is_fyi(ask("x", NOW, "q", options=["OK"])))
        self.assertIn('<details class="grp fyi" id="fyi" data-keep><summary><span class="gname">FYI</span>'
                      '<span class=gsub>no action unless you object</span><span class="count">2</span></summary>', page)
        topic = page.split('id="topic-unsorted"')[1].split("</ul></details>")[0]
        self.assertIn("A real decision", topic)
        self.assertNotIn("Just so you know", topic)
        self.assertEqual(re.findall(r'<details class="grp[^"]*" id="([^"]+)"', page), ["topic-unsorted", "fyi"])
        self.assertIn('<h2>Waiting on you <span class="count">3</span></h2>', page)
        self.assertIn("<title>HQ Portal (3)</title>", page)

    def test_only_fyi_asks_means_nothing_needs_a_decision(self):
        self.write_data("asks", [ask("fyi", NOW - 50, "Just so you know", options=["OK", "Object"])])
        page = self.page()
        self.assertIn("<title>HQ Portal</title>", page)
        self.assertIn('id="fyi"', page)
        self.assertNotIn('class="grp topic"', page)

    def test_pushed_desks_say_where_they_are(self):
        a = ask("m", NOW - 60, "from the Mac", desk="Tooling / tooling")
        a["desk"].update(machine="mac", pushed_at=portal.iso(NOW - 180))
        b = ask("b", NOW - 60, "from a bot", desk="Tooling / tooling")
        self.write_data("asks", [a, b])
        self.assertIn("Tooling / tooling · on the Mac · asked 1 min ago", portal.render_item_body(a, NOW, "T"))
        self.assertIn("Tooling / tooling · asked 1 min ago", portal.render_item_body(b, NOW, "T"))
        self.assertIn("Mac desks as of 3 min ago.", self.page())

    def test_multiline_question_keeps_its_steps(self):
        a = ask("steps", NOW - 60, "11. DO: Rotate it\n1. Open <Slack>\n2. Click & copy", options=["Done"])
        self.write_data("asks", [a])
        self.assertIn('<span class="title">11. DO: Rotate it</span>', self.page())
        body = portal.render_item_body(a, NOW, "T")
        self.assertIn('<div class="prose"><ol><li value="1">Open &lt;Slack&gt;</li>'
                      '<li value="2">Click &amp; copy</li></ol></div>', body)
        self.assertIn('value="Done"><span class="t">Done</span></button>', body)

    def test_backlog_is_read_only_and_counted_per_desk(self):
        self.write_data("backlog", [{"desk": {"label": "Sample / sample"}, "text": "decide <x>"},
                                    {"desk": {"label": "Sample / sample"}, "text": "y"},
                                    {"desk": {"label": "DEMO / water"}, "text": "z"}])
        page = self.page()
        self.assertIn('<summary><span class="gname">Backlog from desks</span><span class="count">3</span></summary>', page)
        self.assertIn('<details class="sub-sec"><summary>Sample / sample <span class="count">2</span></summary>', page)
        self.assertNotIn('id="backlog" data-keep open', page)
        self.assertIn("<li>decide &lt;x&gt;</li>", page)
        section = page.split('id="backlog"')[1].split("</section>")[0]
        self.assertIn('<li>decide &lt;x&gt;</li>', section)
        self.assertNotIn("<form", section)
        self.assertNotIn("<button", section)

    def test_answered_ask_leaves_the_list_and_shows_its_state(self):
        a = ask("k", NOW - 600, "Pick one", recommend="A")
        self.write_data("asks", [a])
        answers = portal.Answers(self.cfg)
        rec, _ = answers.answer("a" * 24, a, "A", "and <hurry>", NOW, OWNER, MAC)

        def page(now, delivery=None, **kw):
            if delivery is not None:
                self.write_data("answers", [dict(delivery, id=rec["id"])])
            return portal.render_page(self.cfg, itertools.repeat("TOKEN"), view_of(self.hq, self.notes, answers),
                                      now, **kw)
        p = page(NOW + 5)
        self.assertIn("Nothing is waiting on you.", p)
        self.assertIn("<title>HQ Portal</title>", p)
        self.assertIn('<b class="stext">answered · undo possible</b>', p)
        self.assertIn('class="st st-answered"', p)
        self.assertIn('<details class="sec" id="answered" open>', p)


        self.assertEqual(p.count('action="/undo"'), 2)
        self.assertEqual(p.count('<form class="undo" method="post" action="/undo" data-left="5">'), 2)
        self.assertIn(f'<div class="banner ok" role="status" data-toast="a{rec["id"]}">', p)
        self.assertLess(p.split('id="answered"')[1].index('action="/undo"'), p.split('id="answered"')[1].index("</details>"))
        self.assertLess(p.index('class="banner ok"'), p.index("<header>"))
        self.assertLess(p.index('action="/undo"'), p.index("<header>"))
        self.assertIn("<strong>Answered:</strong> Pick one → A: yes / and &lt;hurry&gt;", p)
        self.assertIn("Undo for about 5 s", p)
        self.assertIn('data-reload-in="7"', p)
        self.assertIn('<p class="lbl">Your answer</p><div class="prose"><p>A: yes<br>and &lt;hurry&gt;</p></div>', p)
        p = page(NOW + 61)
        self.assertIn('<b class="stext">answered, delivering</b>', p)
        self.assertIn('class="st st-sending"', p)
        self.assertNotIn('action="/undo"', p)
        self.assertNotIn('class="banner', p)
        self.assertNotIn('id="answered" open', p)
        p = page(NOW + 200, {"state": "delivering", "attempts": 2, "last_error": "model-node: unreachable",
                             "next_try_at": portal.iso(NOW + 440)})
        self.assertIn("delivery failed 2 time(s): model-node: unreachable; next try in 4 min", p)
        p = page(NOW + 300, {"state": "delivered", "detail": "closed; told once"})
        self.assertIn('<b class="stext">delivered</b>', p)
        self.assertIn('class="st st-delivered"', p)
        p = page(NOW + 300, {"state": "asker_gone", "detail": "gone"})
        self.assertIn('<b class="stext">asker gone, recorded</b>', p)
        self.assertIn('class="st st-gone"', p)
        p = page(NOW + 300, {"state": "not_applied", "detail": "ask changed"})
        self.assertIn('<b class="stext">not applied</b>', p)
        self.assertIn('class="st st-failed"', p)
        p = page(NOW + 300, {"state": "waiting_for_mac"})
        self.assertIn("waiting for the Mac to fetch it", p)

    def test_each_state_has_its_own_shape_and_words(self):
        shapes = {}
        for state in ("pending", "delivering", "delivered", "asker_gone", "not_applied"):
            shapes[state] = portal.ANSWER_MARK.get(state, "sending")
        self.assertEqual(len(set(shapes.values())), 5)
        self.assertEqual(len({portal.STATE_TEXT[k] for k in ("pending", "delivering", "delivered",
                                                             "asker_gone", "not_applied")}), 5)
        for kind in set(shapes.values()) | {"open"}:
            self.assertIn(f".st-{kind}{{", portal.STYLE)

    def test_banners_message_first_undo_only_inside_the_window(self):
        a = ask("k", NOW - 600, "Pick <one>")
        b2 = ask("j", NOW - 500, "Second")
        self.write_data("asks", [a, b2])
        answers = portal.Answers(self.cfg)
        r1, _ = answers.answer("a" * 24, a, "A", "", NOW, OWNER, MAC)
        r2, _ = answers.answer("b" * 24, b2, "B", "", NOW + 2, OWNER, MAC)

        def page(now, **kw):
            return portal.render_page(self.cfg, itertools.repeat("TOKEN"), view_of(self.hq, self.notes, answers),
                                      now, **kw)

        p = page(NOW + 3, banner=("answered", "Answered", portal.answered_line(r1), r1["id"]))
        self.assertEqual(p.count('class="banner ok"'), 2)
        self.assertEqual(p.count('action="/undo"'), 4)
        self.assertEqual(p.count(f'name="answer" value="{r1["id"]}"'), 2)
        self.assertEqual(p.count(f'name="answer" value="{r2["id"]}"'), 2)
        self.assertEqual(p.split("<header>")[0].count('action="/undo"'), 2)
        self.assertIn("<strong>Answered:</strong> Pick &lt;one&gt; → A: yes", p)

        p = page(NOW + 11, banner=("answered", "Answered", portal.answered_line(r1), r1["id"]))
        self.assertEqual(p.count('action="/undo"'), 2)
        self.assertIn(f'name="answer" value="{r2["id"]}"', p)
        self.assertIn("Pick &lt;one&gt; → A: yes", p)
        self.assertIn('data-reload-in="', p)

        p = page(NOW + 100, banner=("answered", "Already answered", portal.answered_line(r1), r1["id"]))
        self.assertNotIn('action="/undo"', p)
        self.assertNotIn("data-reload-in", p)
        self.assertIn("<strong>Already answered:</strong>", p)

        p = page(NOW + 100, banner=("undone", "Undone", "Pick. It is back in the list."))
        self.assertIn('class="st st-open"', p.split("<header>")[0])
        p = page(NOW + 100, error="<b>bad</b>")
        self.assertNotIn('class="banner err"', p)
        self.assertLess(p.index('<p class="nerr" role="alert">&lt;b&gt;bad&lt;/b&gt;</p>'), p.index('class="primary"'))
        self.assertNotIn("<b>bad", p)
        entry, _ = self.notes.save("6" * 24, "A <new> idea\nsecond line", "2026-12-20", None, NOW)
        p = page(NOW + 100, saved=entry)
        self.assertNotIn('class="banner', p)
        self.assertIn('<button type="submit" class="primary sent">Sent</button>', p)
        self.assertIn('role="status">Saved to HQ inbox: A &lt;new&gt; idea (reminder · due Sun Dec 20)</p>', p)
        self.assertNotIn(" autofocus", p)
        self.assertIn("data-saved", p)
        self.assertIn('makes it a reminder."></textarea>', p)
        self.assertNotIn("second line", p)

    def test_note_text_escaped_everywhere(self):
        evil = '<script>alert("x")</script> & \'q\''
        entry, _ = self.notes.save("6" * 24, evil, None, None, NOW)
        page = self.page(saved=entry, draft={"text": evil, "kind": "idea", "desk": '"><x', "due": "x\"y"}, error="<bad>")
        self.assertEqual(re.findall(r"<script[^>]*>", page), ['<script src="/sheet.js">', '<script src="/app.js">'])
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#x27;q&#x27;", page)
        self.assertIn("Saved to HQ inbox", page)
        self.assertIn("&lt;bad&gt;", page)
        self.assertIn("data-saved", page)
        self.assertIn('<details class="more" open>', page)

    def test_unreadable_data_is_empty(self):
        (self.hq / "data" / "asks.json").write_text("{not json")
        (self.hq / "data" / "answers.json").write_text("[1, 2]")
        (self.hq / "data" / "backlog.json").write_text('{"backlog": [1, {"desk": "x"}]}')
        (self.hq / "data" / "desks.json").unlink()
        page = self.page()
        self.assertIn("Nothing is waiting on you.", page)

    def test_icon_is_a_png(self):
        png = portal.icon_png(180)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", png[16:24])
        self.assertEqual((w, h), (180, 180))
        raw = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
        self.assertEqual(len(raw), 180 * (1 + 180 * 3))

    def test_header_names_the_portal_clears_the_status_bar_and_has_no_refresh(self):
        page = self.page()
        self.assertIn('<header><h1>HQ Portal</h1><nav class="tabs" aria-label="Portal">', page)
        self.assertNotIn("Refresh<", page)
        self.assertNotIn('class="refresh"', page)
        self.assertNotIn(".refresh{", portal.STYLE)
        header_rule = re.search(r"(?m)^header\{[^}]*\}", portal.STYLE).group(0)
        self.assertIn("padding-top:min(40px,env(safe-area-inset-top))", header_rule)
        self.assertNotIn("sticky", portal.STYLE)
        m = json.loads(portal.manifest(self.cfg))
        self.assertEqual((m["name"], m["short_name"]), ("HQ Portal", "HQ Portal"))

    def test_style_keeps_inputs_16px_and_both_schemes(self):
        self.assertIn("prefers-color-scheme:dark", portal.STYLE)
        self.assertIn("textarea,select,input[type=date]{font:inherit;font-size:17px;", portal.STYLE)
        self.assertIn("button{font:inherit;font-size:17px;", portal.STYLE)
        self.assertIn("viewport-fit=cover", self.page())
        self.assertIn("env(safe-area-inset-bottom)", portal.STYLE)
        self.assertIn("::placeholder{color:var(--muted);opacity:1}", portal.STYLE)
        self.assertIn("overflow-wrap:anywhere", portal.STYLE)


class TextFormatTests(unittest.TestCase):

    rt, ri = staticmethod(portal.render_text), staticmethod(portal.render_inline)
    ALLOWED = re.compile(r'</?(?:p|ol|ul|li|strong|code|br)(?: class="linkline")?(?: value="\d{1,3}")?>|</?span[^<>]*>'
                         r'|<a href="https?://[^"<>]+" rel="noopener noreferrer" target="_blank">|</a>')

    def assert_only_known_tags(self, out):
        left = self.ALLOWED.sub("", out)
        self.assertNotIn("<", left, out[:200])
        self.assertNotIn(">", left, out[:200])
        for href in re.findall(r'href="([^"]*)"', out):
            self.assertRegex(href, r"^https?://", out[:200])

    def test_paragraphs_and_line_breaks(self):
        self.assertEqual(self.rt("one\n\ntwo\nthree"), "<p>one</p><p>two<br>three</p>")
        self.assertEqual(self.rt("  \n\n "), "")
        self.assertEqual(self.rt(None), "")
        self.assertEqual(self.rt("a\r\n\r\nb\rc"), "<p>a</p><p>b<br>c</p>")

    def test_numbered_steps_keep_their_numbers_and_a_plain_line_ends_the_list(self):
        out = self.rt("Intro\n1. First\n2) Second\n7. Seventh\nCaution: after")
        self.assertEqual(out, '<p>Intro</p><ol><li value="1">First</li><li value="2">Second</li>'
                              '<li value="7">Seventh</li></ol><p>Caution: after</p>')
        self.assertEqual(self.rt("1.not a step\n1999. year"), "<p>1.not a step<br>1999. year</p>")

    def test_bullets_and_indented_continuation(self):
        out = self.rt("- one\n- two\n  carries on\n• three\n\n-not a bullet")
        self.assertEqual(out, "<ul><li>one</li><li>two<br>carries on</li><li>three</li></ul><p>-not a bullet</p>")
        self.assertEqual(self.rt("1. a\n- b\n2. c"), '<ol><li value="1">a</li></ol><ul><li>b</li></ul>'
                                                    '<ol><li value="2">c</li></ol>')

    def test_inline_code_bold_refs(self):
        self.assertEqual(self.ri("run `rm -rf <x>` now"), "run <code>rm -rf &lt;x&gt;</code> now")
        self.assertEqual(self.ri("a **bold** b"), "a <strong>bold</strong> b")
        self.assertEqual(self.ri("**#39, gate `x`**"), '<strong><span class="ref">#39</span>, gate <code>x</code></strong>')
        self.assertEqual(self.ri("PR #92's README, issue#5, /x/#7"), 'PR <span class="ref">#92</span>\'s README, issue#5, /x/#7'.replace("'", "&#x27;"))
        self.assertEqual(self.ri("`a **b** c`"), "<code>a **b** c</code>")
        self.assertEqual(self.ri("**a **b** c**"), "<strong>a **b</strong> c**")

    def test_unbalanced_and_odd_markers_stay_literal(self):
        for text in ["**not closed", "`not closed", "a ** b ** c", "****", "**", "``", "** spaced **", "1 * 2 * 3",
                     "x ** y", "`", "*", "**a\nb**"]:
            out = self.ri(text) if "\n" not in text else self.rt(text)
            self.assertNotIn("<strong>", out, text)
        self.assertEqual(self.ri("**not closed"), "**not closed")
        self.assertEqual(self.ri("5 ** 3 and **x**"), "5 ** 3 and <strong>x</strong>")

    def test_credential_urls_render_as_redacted_text(self):
        for idx, url in enumerate(("https://user:user5@example.invalid/", "http://user5@example.invalid/",
                                   "https://user%40x:user5@example.invalid/", "https://example.org%40SAMPLE/",
                                   "https://example.org%2540SAMPLE/", "https://user:SAMPLE@[::1]/",
                                   "https://[::ffff:SAMPLE@x]/", "https://example.org＠SAMPLE/",
                                   r"https://example.org\@SAMPLE.evil/", "HTTPS://user:user5@example.invalid/")):
            with self.subTest(variant=idx):
                out = self.rt(f"See ({url}).")
                self.assertFalse("href=" in out)
                self.assertFalse("SAMPLE" in out)
                self.assertEqual(out, "<p>See ([redacted URL]).</p>")
        self.assertIn('href="https://example.org/path@tag?q=a@b"', self.rt("https://example.org/path@tag?q=a@b"))

    def test_urls_become_safe_links_only_for_https(self):
        link = lambda u, shown=None: (f'<a href="{u}" rel="noopener noreferrer" target="_blank">{shown or u}</a>')
        self.assertEqual(self.ri("see https://api.slack.com/apps."), "see " + link("https://api.slack.com/apps") + ".")
        self.assertEqual(self.ri("(http://a.b/c)"), "([redacted URL])")
        self.assertEqual(self.ri("https://en.wikipedia.org/wiki/A_(b)"), link("https://en.wikipedia.org/wiki/A_(b)"))
        self.assertEqual(self.ri("a https://x.y/?a=1&b=2, b"), "a " + link("https://x.y/?a=1&amp;b=2") + ", b")
        long = "https://example.com/" + "a" * 100
        out = self.ri(long)
        self.assertIn(f'href="{long}"', out)
        self.assertIn("…</a>", out)
        self.assertLess(len(re.sub("<[^>]+>", "", out)), 60)
        for bad in ["javascript:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,<script>1</script>", "ftp://x.y/z",
                    "file:///etc/passwd", "//evil.example/x", "http:// x", "https://", "http://[bad", "vbscript:x",
                    "[click](javascript:alert(1))", "https:\\evil.example"]:
            out = self.ri(bad)
            self.assertNotIn("<a ", out, bad)
            self.assertNotIn("href", out, bad)
        self.assertNotIn("<a ", self.ri("http://ex\u202eample.com/"))
        self.assertNotIn("<a ", self.ri("https://ex\u00e4mple.com/"))

    def test_ask_body_links_require_an_allowed_authority(self):
        ask = {"id": "ask", "question": "Links\nhttps://example_test.invalid/path\n"
               "https://docs.example:443/café?q=two+words"}
        out = portal.render_item_body(ask, 0, "form")
        self.assertFalse("example_test.invalid" in out)
        self.assertIn("[redacted URL]", out)
        self.assertIn('href="https://docs.example:443/caf%C3%A9?q=two+words"', out)

    def test_markdown_uses_the_same_https_policy(self):
        out = portal.render_markdown("[old](http://old.example.invalid/doc)\n\n"
                                     '[new](https://docs.example:443/café?q=a%20b)\n\n'
                                     '[quoted](https://docs.example/14")', {})
        self.assertFalse("old.example.invalid" in out)
        self.assertIn("old", out)
        self.assertIn('href="https://docs.example:443/caf%C3%A9?q=a%20b"', out)
        self.assertIn('href="https://docs.example/14%22"', out)

    def test_a_url_alone_on_a_line_is_a_big_tap_target(self):
        self.assertTrue(self.rt("https://hub-node.example/x").startswith('<p class="linkline"><a href='))
        self.assertTrue(self.rt("see https://hub-node.example/x").startswith("<p>see <a href="))
        self.assertTrue(self.rt("https://a.b/c.").startswith("<p><a href="))

    def test_html_is_never_passed_through(self):
        for text in ['<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '"><svg/onload=alert(1)>',
                     "<a href='javascript:alert(1)'>x</a>", "&lt;b&gt; &amp; &#60;i&#62;", "- <b>x</b>\n1. <i>y</i>",
                     '**<u>b</u>** `<s>c</s>` https://x.y/"onmouseover="alert(1)', "<!-- c -->", "<style>*{}</style>"]:
            out = self.rt(text)
            self.assert_only_known_tags(out)
            self.assertNotIn("<script", out)
            self.assertNotIn("<img", out)
            self.assertNotIn("<svg", out)
        self.assertIn("&lt;script&gt;", self.rt("<script>"))
        self.assertIn("&amp;lt;b&amp;gt;", self.rt("&lt;b&gt;"))
        out = self.ri('https://x.y/"onmouseover="alert(1)')
        self.assertEqual(out.count("<a "), 1)
        self.assertNotIn('"onmouseover', out.split("</a>")[0])

    def test_random_hostile_text_only_ever_makes_known_tags(self):
        import random
        rng = random.Random(7)
        parts = ["**", "`", "<", ">", "&", '"', "'", "- ", "1. ", "  ", "\n", "\n\n", "http://", "https://a.b/", "javascript:",
                 "#12", "x", " ", "(", ")", "[", "]", "\u202e", "é", "</p>", "<a href=x>"]
        for _ in range(400):
            text = "".join(rng.choice(parts) for _ in range(rng.randint(1, 40)))
            out = self.rt(text)
            self.assert_only_known_tags(out)
            self.assertEqual(out.count("<p"), out.count("</p>"))
            self.assertEqual(out.count("<li"), out.count("</li>"))
            self.assertEqual(out.count("<a "), out.count("</a>"))
            self.assertEqual(out.count("<strong>"), out.count("</strong>"))
            self.assertEqual(out.count("<code>"), out.count("</code>"))

    def test_very_long_lines_are_fast_and_lose_nothing(self):
        for text in ["x" * 200_000, "**a " * 50_000, "`a" * 100_000, "http://a.b/" * 20_000, "- " + "y" * 150_000,
                     "1. " + "z " * 80_000, "\n".join("w" * 500 for _ in range(500)), "** " * 90_000]:
            t0 = time.time()
            out = self.rt(text)
            self.assertLess(time.time() - t0, 2.0, text[:12])
            self.assert_only_known_tags(out)
        out = self.rt("x" * 5000 + " **bold**")
        self.assertNotIn("<strong>", out)
        self.assertIn("**bold**", out)
        self.assertIn("<strong>", self.rt("x" * 1000 + " **bold**"))
        out = self.rt("http://" + "a" * 6000 + ".example/")
        self.assertNotIn("<a ", out)

    def test_real_slack_token_question_reads_as_steps(self):
        q = ("11. DO: Rotate the Slack bot token\nYou asked for instructions. It is stored in `~/.claude.json` under "
             "`mcpServers → slack`.\n1. Open https://api.slack.com/apps and sign in.\n2. Press \"Revoke\".\n3. Copy it.\n"
             "4. Run `! open -e ~/.claude.json`.\n5. Restart Claude Code sessions.\nCaution: if the same app also "
             "powers something else, tell me first.")
        title, body = portal.split_question(q)
        self.assertEqual(title, "11. DO: Rotate the Slack bot token")
        out = self.rt(body)
        self.assertEqual(out.count("<li"), 5)
        self.assertEqual(re.findall(r'<li value="(\d)"', out), ["1", "2", "3", "4", "5"])
        self.assertTrue(out.startswith("<p>You asked for instructions."))
        self.assertTrue(out.endswith("</ol><p>Caution: if the same app also powers something else, tell me first.</p>"))
        self.assertIn('<a href="https://api.slack.com/apps" rel="noopener noreferrer" target="_blank">', out)
        self.assertEqual(portal.split_question("Only a title"), ("Only a title", ""))
        self.assertEqual(portal.split_question("  \n"), ("", ""))


class RenderBitsTests(unittest.TestCase):
    def test_age_short(self):
        self.assertEqual([portal.age_short(x) for x in (None, 0, 90, 3600, 7200 + 59, 47 * 3600, 49 * 3600, 9 * 86400)],
                         ["?", "0 min", "1 min", "1 h", "2 h", "47 h", "2 d", "9 d"])

    def test_option_buttons(self):
        self.assertEqual(portal.render_option("A: Yes <now>", "A"),
                         '<button class="opt rec" type="submit" name="choice" value="A"><span class="k">A</span>'
                         '<span class="t">Yes &lt;now&gt;<span class="tag">Recommended</span></span></button>')
        self.assertEqual(portal.render_option("Done", None),
                         '<button class="opt" type="submit" name="choice" value="Done"><span class="t">Done</span></button>')
        self.assertIn("Recommended", portal.render_option("Done", "Done"))
        self.assertNotIn("Recommended", portal.render_option("B: x", "A"))


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.path)


class HttpTests(Fixture):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def req(self, method, path, headers=None, body=None, *, early_refusal=False):
        conn = UnixConnection(self.sock)
        try:
            try:
                conn.request(method, path, body=body, headers=headers or {})
            except (BrokenPipeError, ConnectionResetError):
                if not early_refusal:
                    raise

            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()
        finally:
            conn.close()

    def token(self):
        _, _, page = self.req("GET", "/", owner())
        return page.decode().split('name="token" value="')[1].split('"')[0]

    def post(self, fields, headers=None):
        body = urlencode(fields).encode()
        h = owner(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                    "Sec-Fetch-Site": "same-origin"})
        h.update(headers or {})
        return self.req("POST", "/note", h, body)

    def test_socket_is_private(self):
        self.assertEqual(os.stat(self.sock).st_mode & 0o777, 0o600)

    def test_every_route_needs_the_owner(self):
        for path in ["/", "/style.css", "/app.js", "/icon-180.png", "/icon-512.png", "/manifest.webmanifest",
                     "/nope", "/?saved=" + "0" * 24]:
            for headers in [{}, owner(BOT), {"Tailscale-User-Login": OWNER},
                            owner(MAC, **{"Tailscale-User-Login": "user11@example.invalid"})]:
                status, _, body = self.req("GET", path, headers)
                self.assertEqual((status, body), (403, b"Forbidden\n"), (path, headers))
        self.assertEqual(self.req("POST", "/note", owner(BOT, Origin=ORIGIN), b"")[0], 403)
        self.assertEqual(self.req("HEAD", "/", {})[0], 403)

    def test_owner_gets_everything(self):
        status, headers, body = self.req("GET", "/", owner(IPHONE))
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store, no-cache, must-revalidate, max-age=0")
        for path, ctype in [("/style.css", "text/css"), ("/app.js", "text/javascript"),
                            ("/icon-180.png", "image/png"), ("/icon-512.png", "image/png"),
                            ("/manifest.webmanifest", "application/manifest+json")]:
            status, headers, _ = self.req("GET", path, owner())
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(ctype), path)
        self.assertEqual(self.req("GET", "/nope", owner())[0], 404)
        self.assertEqual(json.loads(self.req("GET", "/manifest.webmanifest", owner())[2])["display"], "standalone")

    def test_post_saves_once_and_shows_it(self):
        token = self.token()
        fields = {"text": "Ask about <the> water tank", "kind": "task", "due": "", "desk": "", "token": token}
        s1, h1, _ = self.post(fields)
        s2, h2, _ = self.post(fields)
        self.assertEqual((s1, s2), (303, 303))
        self.assertEqual(h1["Location"], h2["Location"])
        files = list((self.hq / "INBOX").glob("*.md"))
        self.assertEqual(len(files), 1)
        self.assertIn("from: owner\nvia: portal\n", files[0].read_text())
        status, _, page = self.req("GET", h1["Location"], owner())
        page = page.decode()
        self.assertIn("Saved to HQ inbox", page)
        self.assertIn("Ask about &lt;the&gt; water tank", page)
        self.assertIn('<b class="stext">new</b> · note', page)
        self.assertIn('role="status">Saved to HQ inbox: Ask about &lt;the&gt; water tank (note)</p>', page)
        self.assertIn('<button type="submit" class="primary sent">Sent</button>', page)
        self.assertNotIn(f'value="{token}"', page)

    def test_post_for_a_desk(self):
        fields = {"text": "for scheduler", "kind": "note", "token": self.token(),
                  "desk": "model-node:/opt/demo/desks/product/planner"}
        self.assertEqual(self.post(fields)[0], 303)
        text = next((self.hq / "INBOX").glob("*.md")).read_text()
        self.assertIn("for: Product / <b>planner</b> (model-node:/opt/demo/desks/product/planner)\n", text)
        status, _, page = self.post(dict(fields, token=self.token(), desk="mac:/etc"))
        self.assertEqual(status, 400)
        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 1)

    def test_post_refusals_write_nothing(self):
        good = {"text": "x", "kind": "note", "token": self.token()}
        cases = [
            ({}, {"Origin": ""}, 403),
            ({}, {"Origin": "https://evil.example"}, 403),
            ({}, {"Sec-Fetch-Site": "cross-site"}, 403),
            ({}, {"Content-Type": "text/plain"}, 415),
            ({}, {"Content-Type": "multipart/form-data; boundary=x"}, 400),
            ({"token": "1.2.3"}, {}, 403),
            ({"token": ""}, {}, 403),
            ({"text": "   "}, {}, 400),
        ]
        for change, headers, want in cases:
            status, _, _ = self.post(dict(good, **change), headers)
            self.assertEqual(status, want, (change, headers))
        h = owner(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded"})

        self.assertEqual(self.req("POST", "/note", dict(h, **{"Content-Length": str(portal.MAX_BODY + 1)}),
                                  b"x", early_refusal=True)[0], 413)
        repeated = (urlencode(good) + "&kind=idea").encode()
        self.assertEqual(self.req("POST", "/note", h, repeated)[0], 400)
        self.assertEqual(self.req("POST", "/other", h, urlencode(good).encode())[0], 404)
        self.assertEqual(list((self.hq / "INBOX").glob("*.md")), [])

    def test_invalid_post_keeps_the_draft(self):
        token = self.token()
        status, _, page = self.post({"text": "keep <me>", "kind": "note", "due": "soon", "token": token})
        self.assertEqual(status, 400)
        page = page.decode()
        self.assertIn(">keep &lt;me&gt;</textarea>", page)
        self.assertIn(f'value="{token}"', page)
        self.assertEqual(self.post({"text": "keep <me>", "kind": "note", "token": token})[0], 303)



    def page_text(self, path="/", ip=MAC):
        return self.req("GET", path, owner(ip))[2].decode()

    def item_text(self, ask_id, ip=MAC):

        status, _, body = self.req("GET", f"/item/{portal.item_id(ask_id)}?frag=1",
                                   owner(ip, **{"Sec-Fetch-Site": "same-origin"}))
        assert status == 200, (status, ask_id)
        return body.decode()

    def answer_token(self, ask_id, ip=MAC):

        form = self.item_text(ask_id, ip).split('action="/answer"', 1)[1]
        assert f'name="ask" value="{portal.e(ask_id)}"' in form, ask_id
        return form.split('name="token" value="')[1].split('"')[0]

    def post_to(self, path, fields, headers=None):
        h = owner(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                    "Sec-Fetch-Site": "same-origin"})
        h.update(headers or {})
        return self.req("POST", path, h, urlencode(fields).encode())

    def test_answer_once_then_undo_then_answer(self):
        a = ask("pick", NOW, "Pick <one>", recommend="A")
        a["asked_at"] = portal.iso(time.time() - 60)
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"], IPHONE), "ask": a["id"], "asked_at": a["asked_at"],
                  "choice": "B", "text": ""}
        s1, h1, _ = self.post_to("/answer", fields, {"X-Forwarded-For": IPHONE})
        s2, h2, _ = self.post_to("/answer", fields, {"X-Forwarded-For": IPHONE})
        self.assertEqual((s1, s2), (303, 303))
        self.assertEqual(h1["Location"].split("#")[0].split("&")[0], h2["Location"].split("#")[0].split("&")[0])
        other = dict(fields, choice="A", token=self.token())
        s3, _, body3 = self.post_to("/answer", other)
        self.assertEqual(s3, 409)
        self.assertIn("Already answered or acknowledged; this page is out of date.", body3.decode())
        ledger = (self.cfg.state / "answers.jsonl").read_text().splitlines()
        self.assertEqual(len(ledger), 1)
        rec = json.loads(ledger[0])
        self.assertEqual((rec["answer"], rec["by"], rec["device"]), ("B: <no>", OWNER, IPHONE))
        self.assertNotIn("#", h1["Location"])
        shown = self.page_text(h1["Location"])
        self.assertIn("<strong>Answered:</strong> Pick &lt;one&gt; → B: &lt;no&gt;", shown)
        self.assertLess(shown.index('action="/undo"'), shown.index("<header>"))
        self.assertIn("Nothing is waiting on you.", shown)
        self.assertIn("answered · undo possible", shown)
        undo_token = shown.split('action="/undo"')[1].split('name="token" value="')[1].split('"')[0]
        s, h, _ = self.post_to("/undo", {"token": undo_token, "answer": rec["id"]})
        self.assertEqual((s, h["Location"]), (303, f"/?undone={rec['id']}"))
        shown = self.page_text(h["Location"])
        self.assertIn("<strong>Undone:</strong> Pick &lt;one&gt;. It is back in the list.", shown)
        self.assertIn(qrow(a["id"]), shown)
        fields2 = dict(fields, token=self.answer_token(a["id"]), choice="", text="my words")
        self.assertEqual(self.post_to("/answer", fields2)[0], 303)
        log = desk.read_portal_answers(self.cfg.state / "answers.jsonl")
        self.assertEqual([x["answer"] for x in log.values()], ["my words"])

    def test_answer_refusals_record_nothing(self):
        a = ask("pick", NOW, "Pick one")
        self.write_data("asks", [a])
        good = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"], "choice": "A"}
        cases = [
            ({}, {"X-Forwarded-For": "192.0.2.5"}, 403),
            ({}, {"X-Forwarded-For": BOT}, 403),
            ({}, {"Tailscale-User-Login": ""}, 403),
            ({}, {"Origin": "https://evil.example"}, 403),
            ({}, {"Sec-Fetch-Site": "cross-site"}, 403),
            ({"token": "1.2.3"}, {}, 403),
            ({"ask": "model-node:/d/s:gone"}, {}, 409),
            ({"asked_at": "2020-01-01T00:00:00Z"}, {}, 409),
            ({"choice": "Z"}, {}, 400),
            ({"choice": "", "text": "  "}, {}, 400),
        ]
        for change, headers, want in cases:
            status, _, _ = self.post_to("/answer", dict(good, **change), headers)
            self.assertEqual(status, want, (change, headers))
        self.assertFalse((self.cfg.state / "answers.jsonl").exists()
                         and (self.cfg.state / "answers.jsonl").read_text().strip())
        no_header = {"X-Forwarded-For": MAC, "Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.req("POST", "/answer", no_header, urlencode(good).encode())[0], 403)

    def test_undo_too_late_is_refused(self):
        a = ask("pick", NOW, "Pick one")
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"], "choice": "A"}
        self.assertEqual(self.post_to("/answer", fields)[0], 303)
        rec = json.loads((self.cfg.state / "answers.jsonl").read_text())
        old = portal.UNDO_SECONDS
        portal.UNDO_SECONDS = 0
        try:
            status, _, body = self.post_to("/undo", {"token": self.token(), "answer": rec["id"]})
        finally:
            portal.UNDO_SECONDS = old
        self.assertEqual(status, 409)
        self.assertIn("Too late to undo", body.decode())
        self.assertEqual(len((self.cfg.state / "answers.jsonl").read_text().splitlines()), 1)


class AnswerLedgerTests(Fixture):
    ASK = ask("pick", NOW - 600, "Pick one", options=["A: Abort it", "B: Finish it", "Done"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "desk-deliver.path uses Linux inotify")
    def test_only_answer_writes_wake_delivery(self):
        import ctypes

        answers = portal.Answers(self.cfg)
        answers.path.touch()
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        self.assertGreaterEqual(fd, 0)
        self.addCleanup(os.close, fd)

        opened, close_write = 0x20, 0x08
        self.assertGreaterEqual(libc.inotify_add_watch(fd, bytes(answers.path), opened | close_write), 0)

        def wakes():
            try:
                events = os.read(fd, 65536)
            except BlockingIOError:
                return 0

            return sum(mask == close_write for _, mask, _, _ in struct.iter_unpack("iIII", events))

        with answers.locked():
            self.assertIsNone(answers.live_for(self.ASK["id"]))
        self.assertEqual(wakes(), 0)
        rec, _ = answers.answer("1" * 24, self.ASK, "A", "", NOW, OWNER, MAC)
        self.assertEqual(wakes(), 1)
        for _ in range(6):
            with answers.locked():
                self.assertEqual(answers.live_for(self.ASK["id"]), rec)
            self.assertEqual(wakes(), 0)
        answers.undo(rec["id"], NOW + 1)
        self.assertEqual(wakes(), 1)
        answers.undo(rec["id"], NOW + 2)
        self.assertEqual(wakes(), 0)


        pending = dict(rec, id="2" * 24)
        with answers.path.open("a") as fh:
            fh.write(json.dumps(pending))
        self.assertEqual(wakes(), 1)
        with mock.patch.object(os, "fsync", wraps=os.fsync) as sync:
            with answers.locked():
                self.assertEqual(answers.live_for(self.ASK["id"]), pending)
            sync.assert_called_once()
        self.assertEqual(wakes(), 1)
        self.assertTrue(answers.path.read_bytes().endswith(b"\n"))
        self.assertEqual(portal.Answers(self.cfg).entries, [rec, pending])
        self.assertEqual(wakes(), 0)

    def test_compose(self):
        c = portal.compose_answer
        self.assertEqual(c(self.ASK, "B", ""), ("B", None, "B: Finish it"))
        self.assertEqual(c(self.ASK, "Done", None), ("Done", None, "Done"))
        self.assertEqual(c(self.ASK, "A", " but\r\nkeep notes\x07 "), ("A", "but\nkeep notes", "A: Abort it\nbut\nkeep notes"))
        self.assertEqual(c(self.ASK, None, "my own words"), (None, "my own words", "my own words"))
        for choice, text in [("C", ""), (None, "  "), ("", ""), ("A: Abort it", "")]:
            with self.assertRaises(portal.Invalid):
                c(self.ASK, choice, text)
        with self.assertRaises(portal.Invalid):
            c(self.ASK, None, "x" * (portal.MAX_TEXT + 1))

    def test_one_live_answer_per_ask_and_per_token(self):
        answers = portal.Answers(self.cfg)
        first, created = answers.answer("1" * 24, self.ASK, "A", "", NOW, OWNER, MAC)
        self.assertTrue(created)
        self.assertEqual(answers.answer("1" * 24, self.ASK, "B", "", NOW + 1, OWNER, MAC), (first, False))
        self.assertEqual(answers.answer("2" * 24, self.ASK, "B", "", NOW + 1, OWNER, IPHONE), (first, False))
        lines = (self.cfg.state / "answers.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual((rec["type"], rec["ask_id"], rec["answer"], rec["by"], rec["device"], rec["at_ms"]),
                         ("answer", self.ASK["id"], "A: Abort it", OWNER, MAC, NOW * 1000))
        self.assertEqual(rec["question"], "Pick one")
        self.assertEqual(rec["asked_at"], self.ASK["asked_at"])


        self.assertEqual(rec["options"], self.ASK["options"])

    def test_the_approving_option_is_marked_and_recorded(self):
        marked = dict(self.ASK, id="model-node:/d/s:flip", key="flip", approves="B")
        html = portal.render_item_body(marked, NOW, "TOKEN")
        self.assertEqual(html.count("(approves the browser change)"), 1)
        self.assertIn('value="B"><span class="k">B</span><span class="t">Finish it'
                      '<span class="approves"> (approves the browser change)</span>', html)
        self.assertNotIn("approves the browser change", portal.render_item_body(self.ASK, NOW, "TOKEN"))
        answers = portal.Answers(self.cfg)
        rec, _ = answers.answer("5" * 24, marked, "B", "", NOW, OWNER, MAC)
        self.assertEqual((rec["approves"], rec["choice"], rec["text"]), ("B", "B", None))
        self.assertEqual(json.loads((self.cfg.state / "answers.jsonl").read_text().splitlines()[-1])["approves"], "B")

        rec, _ = answers.answer("6" * 24, dict(self.ASK, approves="Z"), "A", "", NOW, OWNER, MAC)
        self.assertNotIn("approves", rec)
        self.assertNotIn("approves the browser change",
                         portal.render_item_body(dict(self.ASK, approves="Z"), NOW, "TOKEN"))

    def test_concurrent_taps_answer_once(self):
        answers = portal.Answers(self.cfg)
        results = []
        threads = [threading.Thread(target=lambda n=n: results.append(
            answers.answer(f"{n:024x}", self.ASK, "A", "", NOW, OWNER, MAC))) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(created for _, created in results), 1)
        self.assertEqual(len((self.cfg.state / "answers.jsonl").read_text().splitlines()), 1)

    def test_undo_inside_the_window_only_then_answer_again(self):
        answers = portal.Answers(self.cfg)
        rec, _ = answers.answer("3" * 24, self.ASK, "A", "", NOW, OWNER, MAC)
        answers.undo(rec["id"], NOW + 3)
        answers.undo(rec["id"], NOW + 4)
        self.assertEqual(answers.live_ask_ids(), set())
        self.assertEqual(answers.recent(), [])
        again, created = answers.answer("4" * 24, self.ASK, "B", "", NOW + 5, OWNER, MAC)
        self.assertTrue(created)
        with self.assertRaises(portal.Invalid):
            answers.undo(again["id"], NOW + 5 + portal.UNDO_SECONDS)
        with self.assertRaises(portal.Invalid):
            answers.undo("f" * 24, NOW)
        reloaded = portal.Answers(self.cfg)
        self.assertEqual(reloaded.live_ask_ids(), {self.ASK["id"]})
        self.assertTrue(reloaded.is_undone(rec["id"]))

        log = desk.read_portal_answers(self.cfg.state / "answers.jsonl")
        self.assertEqual(list(log), [again["id"]])
        self.assertFalse(desk.answer_due(log[again["id"]], (NOW + 5 + portal.UNDO_SECONDS) * 1000))
        self.assertTrue(desk.answer_due(log[again["id"]], (NOW + 5) * 1000 + desk.DELIVER_AFTER_MS))
        self.assertEqual(desk.UNDO_SECONDS, portal.UNDO_SECONDS)

    def test_the_undo_window_is_one_setting_read_by_both(self):
        self.addCleanup(setattr, portal, "UNDO_SECONDS", portal.UNDO_SECONDS)
        self.addCleanup(setattr, portal, "_undo_setting", None)
        self.assertEqual((portal.read_undo_seconds(self.hq), desk.undo_seconds(self.hq)), (10, 10))
        for text in ('{"undo_seconds": 15}', '{"undo_seconds": 4}', '{"undo_seconds": 15.5}', "nonsense"):
            (self.hq / portal.SETTINGS).write_text(text)
            self.assertEqual(portal.read_undo_seconds(self.hq), desk.undo_seconds(self.hq), text)
        self.assertEqual(portal.SETTINGS, desk.HQ_SETTINGS)
        self.assertEqual(portal.UNDO_RANGE, desk.UNDO_RANGE)
        (self.hq / portal.SETTINGS).write_text('{"undo_seconds": 15}')
        portal.refresh_undo_seconds(self.hq)
        self.assertEqual(portal.UNDO_SECONDS, 15)
        answers = portal.Answers(self.cfg)
        rec, _ = answers.answer("5" * 24, self.ASK, "A", "", NOW, OWNER, MAC)
        with self.assertRaises(portal.Invalid):
            answers.undo(rec["id"], NOW + 15)
        log = desk.read_portal_answers(self.cfg.state / "answers.jsonl")
        self.assertFalse(desk.answer_due(log[rec["id"]], (NOW + 15) * 1000, desk.undo_seconds(self.hq)))
        self.assertTrue(desk.answer_due(log[rec["id"]], (NOW + 20) * 1000, desk.undo_seconds(self.hq)))
        (self.hq / portal.SETTINGS).unlink()
        portal.refresh_undo_seconds(self.hq)
        self.assertEqual(portal.UNDO_SECONDS, 10)

    def test_option_labels_match_desk(self):
        for o in ["A: Abort it", "Done", "OK", "Object", "B2: x", "no label: here", "A:no space"]:
            self.assertEqual(portal.option_label(o), desk.option_label(o), o)


if __name__ == "__main__":
    unittest.main()




PNG = portal.icon_png(4)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 40
HEIC = struct.pack(">I", 24) + b"ftypheic" + b"\x00\x00\x00\x00" + b"mif1heic" + b"\x00" * 16
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 20
GIF = b"GIF89a" + b"\x01\x00\x01\x00" + b"\x00" * 10


def multipart(fields, files=(), boundary="----WebKitFormBoundaryAbC123xyz"):

    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode() + v.encode())
    for field, name, ctype, data in files:
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n'
                   f'Content-Type: {ctype}\r\n\r\n'.encode() + data)
    return b"\r\n".join(out) + f"\r\n--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


class ImageTypeTests(unittest.TestCase):
    def test_accepted_by_first_bytes(self):
        for data, ext in [(PNG, "png"), (JPEG, "jpg"), (HEIC, "heic"), (WEBP, "webp"), (GIF, "gif"),
                          (struct.pack(">I", 20) + b"ftypmif1\x00\x00\x00\x00heix", "heic")]:
            self.assertEqual(portal.image_type(data), ext)

    def test_refused(self):
        for data in [b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html><script>x</script>",
                     b"#!/bin/sh\nrm -rf /\n", b"%PDF-1.7", b"\x89PN", b"RIFF\x00\x00\x00\x00AVI ",
                     struct.pack(">I", 20) + b"ftypavif\x00\x00\x00\x00mif1",
                     struct.pack(">I", 20) + b"ftypmif1\x00\x00\x00\x00avif",
                     struct.pack(">I", 999) + b"ftypheic"]:
            self.assertIsNone(portal.image_type(data), data[:12])

    def test_check_images_limits(self):
        self.assertEqual(portal.check_images([PNG, JPEG]), [("png", PNG), ("jpg", JPEG)])
        with self.assertRaises(portal.Invalid) as cm:
            portal.check_images([PNG] * (portal.MAX_IMAGES + 1))
        self.assertEqual(cm.exception.status, 413)
        with self.assertRaises(portal.Invalid) as cm:
            portal.check_images([JPEG + b"\x00" * portal.MAX_IMAGE])
        self.assertEqual(cm.exception.status, 413)
        with self.assertRaises(portal.Invalid) as cm:
            portal.check_images([PNG, b"MZ\x90\x00"])
        self.assertEqual(cm.exception.status, 415)
        self.assertIn("Image 2", str(cm.exception))


class MultipartTests(unittest.TestCase):
    def test_browser_shaped_body(self):
        body, ctype = multipart({"token": "t", "text": "héllo\r\nline 2"}, [("images", "a.png", "image/png", PNG),
                                                                          ("images", "b.jpg", "image/jpeg", JPEG)])
        parts = portal.parse_multipart(body, portal.boundary_of(ctype))
        self.assertEqual(parts, [("token", None, b"t"), ("text", None, "héllo\r\nline 2".encode()),
                                 ("images", "a.png", PNG), ("images", "b.jpg", JPEG)])
        form, files, audio = portal.form_from_parts(parts)
        self.assertEqual(form, {"token": "t", "text": "héllo\r\nline 2"})
        self.assertEqual(files, [PNG, JPEG])

    def test_binary_content_with_crlf_and_dashes_survives(self):
        data = PNG + b"\r\n--\r\n\r\n--WebKit" + bytes(range(256))
        body, ctype = multipart({"token": "t"}, [("images", "x.png", "image/png", data)])
        self.assertEqual(portal.form_from_parts(portal.parse_multipart(body, portal.boundary_of(ctype)))[1], [data])

    def test_quoted_boundary_and_params(self):
        self.assertEqual(portal.boundary_of('multipart/form-data; boundary="a b:c"'), "a b:c")
        self.assertEqual(portal.header_params('form-data; name="x"; filename="a\\"b;c.png"'),
                         ("form-data", {"name": "x", "filename": 'a"b;c.png'}))

    def test_no_file_chosen_is_skipped(self):
        body, ctype = multipart({"token": "t"}, [("images", "", "application/octet-stream", b"")])
        self.assertEqual(portal.form_from_parts(portal.parse_multipart(body, portal.boundary_of(ctype))),
                         ({"token": "t"}, [], None))

    def test_malformed_is_refused(self):
        good, ctype = multipart({"token": "t"})
        b = portal.boundary_of(ctype)
        for bad in [b"", b"junk" + good, good.replace(b"\r\n\r\n", b"\r\n", 1), good.rsplit(b"--", 2)[0],
                    good.replace(b"form-data", b"attachment"), good.replace(b'name="token"', b'filename="x"'),
                    good.replace(b"Content-Disposition", b"Content Disposition"),
                    good.replace(b"Content-Disposition:", b"Content-Disposition"),
                    good[:len(b) + 2] + b"x" + good[len(b) + 2:]]:
            with self.assertRaises(ValueError, msg=bad[:80]):
                portal.parse_multipart(bad, b)
        many, ctype = multipart({f"f{i}": "x" for i in range(40)})
        with self.assertRaises(ValueError):
            portal.parse_multipart(many, portal.boundary_of(ctype))
        for header in ["multipart/form-data", "multipart/form-data; boundary=", "multipart/form-data; boundary=" + "x" * 71,
                       "multipart/form-data; boundary=a\x00b", 'multipart/form-data; boundary="ab "']:
            with self.assertRaises(ValueError, msg=header):
                portal.boundary_of(header)

    def test_fields_known_once_and_files_only_as_images(self):
        for parts in [[("token", None, b"a"), ("token", None, b"b")], [("evil", None, b"x")],
                      [("text", "x.png", PNG)], [("text", None, b"\xff\xfe")],
                      [("text", None, b"x" * (portal.MAX_BODY + 1))]]:
            with self.assertRaises(ValueError, msg=parts):
                portal.form_from_parts(parts)


class ImageHttpTests(Fixture):

    req, token = HttpTests.req, HttpTests.token

    def setUp(self):
        Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        Fixture.tearDown(self)
    page_text, item_text, answer_token = HttpTests.page_text, HttpTests.item_text, HttpTests.answer_token

    def send(self, path, fields, files=(), headers=None, boundary="----WebKitFormBoundaryAbC123xyz"):
        body, ctype = multipart(fields, files, boundary)
        h = owner(Origin=ORIGIN, **{"Content-Type": ctype, "Sec-Fetch-Site": "same-origin"})
        h.update(headers or {})
        return self.req("POST", path, h, body)

    @property
    def att(self):
        return self.hq / "INBOX" / "attachments"

    def stored(self):
        return sorted(p.name for p in self.att.iterdir()) if self.att.exists() else []

    def everything(self):
        return sorted(str(p.relative_to(self.tmp.name)) for p in Path(self.tmp.name).rglob("*")
                      if p.is_file() and "state" not in p.parts and p.suffix != ".sock")

    def test_page_offers_images_on_both_forms(self):
        self.write_data("asks", [ask("pick", NOW, "Pick one")])

        for text in (self.page_text(), self.item_text(portal.read_asks(self.hq)[0][0]["id"])):
            self.assertEqual(text.count('enctype="multipart/form-data"'), 1)
            self.assertEqual(text.count('type="file" name="images" accept="image/*" multiple'), 1)
            self.assertIn("Up to 8 images, 10 MB each, 25 MB in all.", text)

    def test_note_with_images_is_stored_linked_and_shown(self):
        token = self.token()
        files = [("images", "IMG_0001.HEIC", "image/heic", HEIC), ("images", "shot.png", "image/png", PNG)]
        s1, h1, _ = self.send("/note", {"token": token, "kind": "note", "text": "Look at <this>"}, files)
        s2, h2, _ = self.send("/note", {"token": token, "kind": "note", "text": "Look at <this>"}, files)
        self.assertEqual((s1, s2, h1["Location"]), (303, 303, h2["Location"]))
        names = self.stored()
        nonce = h1["Location"].split("=")[1]
        self.assertEqual(names, [f"{nonce}-1.heic", f"{nonce}-2.png"])
        self.assertEqual((self.att / names[0]).read_bytes(), HEIC)
        self.assertEqual(os.stat(self.att / names[0]).st_mode & 0o777, 0o600)
        note = next((self.hq / "INBOX").glob("*.md"))
        fields, body = desk.parse_front_matter(note.read_text())
        self.assertEqual(fields["images"], "2")
        self.assertTrue(body.startswith("Look at <this>\n\n## Images (2)\n"))
        for n in names:
            self.assertIn(f"![image {names.index(n) + 1}](attachments/{n}) `{self.att.resolve() / n}`", body)
            self.assertTrue((note.parent / "attachments" / n).is_file())
        page = self.page_text(h1["Location"])
        self.assertIn("(note · 2 image(s))", page)
        for n in names:
            self.assertIn(f'<img src="/attachments/{n}"', page)
        status, headers, data = self.req("GET", f"/attachments/{names[1]}", owner(IPHONE))
        self.assertEqual((status, headers["Content-Type"], data), (200, "image/png", PNG))
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.req("GET", f"/attachments/{names[0]}", owner())[1]["Content-Type"], "image/heic")

        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 1)

    def test_image_only_note_and_no_file_chosen(self):
        s, h, _ = self.send("/note", {"token": self.token(), "kind": "idea", "text": ""},
                            [("images", "a.jpg", "image/jpeg", JPEG)])
        self.assertEqual(s, 303)
        self.assertIn("title: 1 image, no text.", next((self.hq / "INBOX").glob("*.md")).read_text())
        s, h, _ = self.send("/note", {"token": self.token(), "kind": "note", "text": "words only"},
                            [("images", "", "application/octet-stream", b"")])
        self.assertEqual(s, 303)
        self.assertEqual(len(self.stored()), 1)
        s, _, _ = self.send("/note", {"token": self.token(), "kind": "note", "text": "  "},
                            [("images", "", "application/octet-stream", b"")])
        self.assertEqual(s, 400)

    def test_path_traversal_names_are_ignored(self):
        evil = ["../../../evil.png", "/etc/passwd", "..\\..\\x.png", "a/../../b.png", "%2e%2e%2fc.png",
                "x.png\x00.sh", ".htaccess"]
        files = [("images", n, "image/png", PNG) for n in evil[:portal.MAX_IMAGES]]
        before = set(self.everything())
        s, h, _ = self.send("/note", {"token": self.token(), "kind": "note", "text": "names"}, files)
        self.assertEqual(s, 303)
        nonce = h["Location"].split("=")[1]
        self.assertEqual(self.stored(), [f"{nonce}-{i}.png" for i in range(1, len(files) + 1)])
        new = set(self.everything()) - before
        self.assertTrue(all(p.startswith("hq/INBOX/attachments/") or p.startswith("hq/INBOX/2") for p in new), new)
        text = next((self.hq / "INBOX").glob("*.md")).read_text()
        for n in evil:
            self.assertNotIn(n, text)

    def test_wrong_type_refused_writes_nothing(self):
        for name, ctype, data in [("x.png", "image/png", b"<svg onload=alert(1)>"), ("x.html", "text/html", b"<html>"),
                                  ("x.jpg", "image/jpeg", b"MZ\x90\x00"), ("x.png", "image/png", b"")]:
            s, _, page = self.send("/note", {"token": self.token(), "kind": "note", "text": "keep me"},
                                   [("images", "ok.png", "image/png", PNG), ("images", name, ctype, data)])
            self.assertEqual(s, 415, name)
            self.assertIn("Image 2 is not a JPEG, PNG, HEIC, WebP or GIF image.", page.decode())
            self.assertIn(">keep me</textarea>", page.decode())
        self.assertEqual(self.stored(), [])
        self.assertEqual(list((self.hq / "INBOX").glob("*.md")), [])

    def test_too_large_refused_writes_nothing(self):
        old = portal.MAX_IMAGE
        portal.MAX_IMAGE = 1000
        try:
            s, _, page = self.send("/note", {"token": self.token(), "kind": "note", "text": "big"},
                                   [("images", "big.jpg", "image/jpeg", JPEG + b"\x00" * 1000)])
        finally:
            portal.MAX_IMAGE = old
        self.assertEqual(s, 413)
        self.assertIn("the limit is 0 MB per image", page.decode())
        s, _, page = self.send("/note", {"token": self.token(), "kind": "note", "text": "many"},
                               [("images", "a.png", "image/png", PNG)] * (portal.MAX_IMAGES + 1))
        self.assertEqual(s, 413)
        self.assertIn("the limit is 8 at a time", page.decode())

        body, ctype = multipart({"token": self.token()})
        h = owner(Origin=ORIGIN, **{"Content-Type": ctype, "Content-Length": str(portal.MAX_UPLOAD + 1)})
        status, _, msg = self.req("POST", "/answer", h, body, early_refusal=True)
        self.assertEqual((status, msg), (413, b"Too large: at most 25 MB per post.\n"))

        h = owner(Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                    "Content-Length": str(portal.MAX_BODY + 1)})
        self.assertEqual(self.req("POST", "/note", h, b"x", early_refusal=True)[0], 413)
        self.assertEqual(self.stored(), [])
        self.assertEqual(list((self.hq / "INBOX").glob("*.md")), [])

    def test_every_existing_check_still_holds_for_multipart(self):
        files = [("images", "a.png", "image/png", PNG)]
        good = {"token": self.token(), "kind": "note", "text": "x"}
        for change, headers, want in [({}, {"X-Forwarded-For": BOT}, 403), ({}, {"Tailscale-User-Login": ""}, 403),
                                      ({}, {"Origin": "https://evil.example"}, 403),
                                      ({}, {"Sec-Fetch-Site": "cross-site"}, 403),
                                      ({"token": "1.2.3"}, {}, 403)]:
            status, _, _ = self.send("/note", dict(good, **change), files, headers)
            self.assertEqual(status, want, (change, headers))

        self.assertEqual(self.send("/undo", {"token": self.token(), "answer": "a" * 24})[0], 415)
        body, ctype = multipart(good)
        body = body.replace(b"--\r\n", b"\r\nContent-Disposition: form-data; name=\"kind\"\r\n\r\nidea"
                            b"\r\n------WebKitFormBoundaryAbC123xyz--\r\n")
        h = owner(Origin=ORIGIN, **{"Content-Type": ctype})
        self.assertEqual(self.req("POST", "/note", h, body)[0], 400)
        self.assertEqual(self.stored(), [])

    def test_refused_multipart_is_drained_for_the_owner(self):


        status, _, msg = self.send("/note", {"token": "x"}, [("images", "a.jpg", "image/jpeg", JPEG + b"\x00" * 200_000)],
                                   {"Origin": "https://evil.example"})
        self.assertEqual((status, msg), (403, b"Forbidden\n"))

    def test_answer_with_images_names_their_paths(self):
        a = ask("pick", NOW, "Pick one")
        self.write_data("asks", [a])
        token = self.answer_token(a["id"])
        s, h, _ = self.send("/answer", {"token": token, "ask": a["id"], "asked_at": a["asked_at"], "choice": "A",
                                        "text": "see the screenshot"},
                            [("images", "../../x.webp", "image/webp", WEBP), ("images", "y.gif", "image/gif", GIF)])
        self.assertEqual(s, 303)
        rec = json.loads((self.cfg.state / "answers.jsonl").read_text())
        nonce = token.split(".")[1]
        self.assertEqual(rec["images"], [f"{nonce}-1.webp", f"{nonce}-2.gif"])
        paths = [str(self.att.resolve() / n) for n in rec["images"]]
        self.assertEqual(rec["answer"], f"A: yes\n[2 images attached, on hub-node (open with your file tools): "
                                        f"{paths[0]}, {paths[1]}]\nsee the screenshot")
        self.assertEqual((rec["choice"], rec["text"]), ("A", "see the screenshot"))
        for p in paths:
            self.assertTrue(Path(p).is_file())

        got = desk.read_portal_answers(self.cfg.state / "answers.jsonl")[rec["id"]]
        line = desk.answer_line(a, dict(got, answer=got["answer"] + "\n" + "words " * 1000))
        self.assertIn("2 images attached, on hub-node", line)
        for p in paths:
            self.assertIn(p, line)
        self.assertIsNone(desk.check_answer(dict(desk.delivery_payload(got))))
        page = self.page_text()
        for n in rec["images"]:
            self.assertIn(f'<img src="/attachments/{n}"', page)
        self.assertEqual(self.req("GET", f"/attachments/{rec['images'][0]}", owner())[2], WEBP)

    def test_answer_with_only_an_image_and_refusals(self):
        a = ask("free", NOW, "Anything?", options=())
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"], "text": ""}
        bad = self.send("/answer", fields, [("images", "a.png", "image/png", b"GIF8")])
        self.assertEqual(bad[0], 415)
        self.assertFalse((self.cfg.state / "answers.jsonl").exists())
        self.assertEqual(self.stored(), [])
        gone = self.send("/answer", dict(fields, ask="model-node:/d/s:gone"), [("images", "a.png", "image/png", PNG)])
        self.assertEqual(gone[0], 409)
        self.assertEqual(self.stored(), [])
        s, _, _ = self.send("/answer", fields, [("images", "a.png", "image/png", PNG)])
        self.assertEqual(s, 303)
        rec = json.loads((self.cfg.state / "answers.jsonl").read_text())
        self.assertTrue(rec["answer"].startswith("[1 image attached, on hub-node"))
        self.assertIsNone(rec["text"])

    def test_answer_with_images_stays_under_desks_limit(self):
        a = ask("long", NOW, "Long?", options=())
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"]), "ask": a["id"],
                  "asked_at": a["asked_at"], "text": "x" * portal.MAX_TEXT}
        s, _, page = self.send("/answer", fields, [("images", "a.png", "image/png", PNG)])
        self.assertEqual(s, 400)
        self.assertIn("the limit is 8000", page.decode())
        self.assertEqual(self.stored(), [])
        self.assertFalse((self.cfg.state / "answers.jsonl").exists())

    def test_thumbnail_route_serves_only_its_own_folder(self):
        s, h, _ = self.send("/note", {"token": self.token(), "kind": "note", "text": "one"},
                            [("images", "a.png", "image/png", PNG)])
        name = self.stored()[0]
        nonce = name.split("-")[0]
        (self.hq / "INBOX" / f"{nonce}-9.png").write_bytes(PNG)
        (self.hq / "secret.png").write_bytes(PNG)
        os.symlink(self.hq / "secret.png", self.att / f"{nonce}-7.png")
        os.mkdir(self.att / f"{nonce}-8.png")
        (self.att / f"{nonce}-6.svg").write_bytes(b"<svg/>")
        (self.att / "notes.png").write_bytes(PNG)
        for path in [f"/attachments/../INBOX/{nonce}-9.png", f"/attachments/%2e%2e/secret.png",
                     f"/attachments/..%2f{nonce}-9.png", "/attachments/../../portal.py", "/attachments/",
                     "/attachments", f"/attachments/{nonce}-7.png", f"/attachments/{nonce}-8.png",
                     f"/attachments/{nonce}-6.svg", "/attachments/notes.png", f"/attachments/{nonce}-1.PNG",
                     f"/attachments/{nonce}-01.png", f"/attachments/{nonce}-1.png/", f"/attachments//{name}",
                     f"/attachments/{nonce}-2.png", f"/attachments/{name}%00", f"/attachments/./{name}",
                     f"/attachments/{name}/x"]:
            status, _, body = self.req("GET", path, owner())
            self.assertEqual((status, body), (404, b"Not found\n"), path)
        self.assertEqual(self.req("GET", f"/attachments/{name}?x=1", owner())[0], 200)
        for headers in [{}, owner(BOT), {"Tailscale-User-Login": OWNER}]:
            self.assertEqual(self.req("GET", f"/attachments/{name}", headers)[0], 403)


    def test_ask_images_show_under_the_context_and_are_served(self):

        self.att.mkdir(parents=True)
        names = ["0123456789abcdef01234567-1.png", "89abcdef0123456789abcdef-1.webp"]
        (self.att / names[0]).write_bytes(PNG)
        (self.att / names[1]).write_bytes(WEBP)
        shot = ask("shots", NOW, "Mockups: which layout?\nThree renders, <attached>.")
        shot.update(images=names + ["../secret.png"], images_missing=0)
        far = ask("far", NOW, "Far: which?\nOn the Mac.", desk="Product / t")
        far.update(images=[], images_missing=2)
        self.write_data("asks", [shot, far])
        page = self.page_text()
        self.assertIn('id="' + portal.anchor(shot["id"]) + '"', page)
        detail = self.item_text(shot["id"])
        context, form = detail.split('<form class="answer"')
        self.assertIn("Three renders, &lt;attached&gt;.", context)
        self.assertIn('<span class="thumbs"><a href="/attachments/' + names[0] + '"', context)
        for i, n in enumerate(names, 1):
            self.assertIn(f'<img src="/attachments/{n}" alt="Image {i}"', context)
            self.assertNotIn(n, form)
        self.assertNotIn("secret", page + detail)
        self.assertIn("2 more images on model-node, not at HQ yet.", self.item_text(far["id"]))
        self.assertEqual(detail.count('class="thumbs"'), 1)
        status, headers, data = self.req("GET", f"/attachments/{names[1]}", owner(IPHONE))
        self.assertEqual((status, headers["Content-Type"], data), (200, "image/webp", WEBP))

    def test_one_viewer_for_ask_answer_and_note_images(self):
        js = self.req("GET", "/app.js", owner())[2].decode()
        css = self.req("GET", "/style.css", owner())[2].decode()
        self.assertEqual(js.count("closest('.thumbs a')"), 1)
        self.assertIn("function openImages(urls,i)", js)
        for rule in [".viewer{position:fixed;inset:0", "touch-action:pinch-zoom",
                     ".viewer .vx{top:max(10px,env(safe-area-inset-top));right:max(10px,env(safe-area-inset-right))}",
                     ".viewer .vp{left:max(10px,env(safe-area-inset-left))}",
                     ".viewer .vn{right:max(10px,env(safe-area-inset-right))}",
                     "bottom:max(12px,env(safe-area-inset-bottom))"]:
            self.assertIn(rule, css)
        self.assertIn('viewport-fit=cover', self.page_text())

class RoutedNoteTests(Fixture):

    TO = "Tooling / tooling (hub-node/t1b)"

    def page(self):
        answers = portal.Answers(self.cfg)
        return portal.render_page(self.cfg, itertools.repeat("TOKEN"), view_of(self.hq, self.notes, answers), NOW)

    def section(self, page, sec_id):
        m = re.search(rf'<details class="sec" id="{sec_id}".*?</details>', page, re.S)
        return m.group(0) if m else ""

    def test_routed_note_moves_to_sent_with_its_session_as_text(self):
        kept, _ = self.notes.save("1" * 24, "Still open", None, None, NOW)
        sent, _ = self.notes.save("2" * 24, "Attach images", None, None, NOW, images=[("png", PNG)])
        self.assertIn("routed:", desk.note_routed(self.hq / "INBOX" / sent["file"], self.TO))
        recent = {n["title"]: (n["state"], n["routed_to"]) for n in self.notes.recent()}
        self.assertEqual(recent, {"Still open": ("new", None), "Attach images": ("sent", self.TO)})
        page = self.page()
        notes, sent_sec = self.section(page, "notes"), self.section(page, "sent")
        self.assertIn("Still open", notes)
        self.assertNotIn("Attach images", notes)
        self.assertIn("Attach images", sent_sec)
        self.assertIn('<span class="sent">Sent to <span class="to">Tooling / tooling (hub-node/t1b)</span></span>',
                      sent_sec)
        self.assertNotIn("<a ", sent_sec.split('<span class="thumbs">')[0])
        self.assertIn(f'<img src="/attachments/{"2" * 24}-1.png"', sent_sec)
        body = (self.hq / "INBOX" / "triaged" / sent["file"]).read_text()
        self.assertIn(str(self.cfg.hq.resolve() / "INBOX" / "attachments" / f"{'2' * 24}-1.png"), body)

    def test_hand_moved_note_stays_triaged_and_session_is_escaped(self):
        a, _ = self.notes.save("3" * 24, "By hand", None, None, NOW)
        (self.hq / "INBOX" / "triaged").mkdir()
        os.replace(self.hq / "INBOX" / a["file"], self.hq / "INBOX" / "triaged" / a["file"])
        self.assertEqual(self.notes.recent()[0]["state"], "triaged")
        self.assertIn("By hand", self.section(self.page(), "notes"))
        path = self.hq / "INBOX" / "triaged" / a["file"]
        path.write_text(path.read_text().replace("---\n", "---\nrouted_to: <b>x</b> / y (hub-node/t9)\n", 1))
        page = self.page()
        self.assertIn("Sent to <span class=\"to\">&lt;b&gt;x&lt;/b&gt; / y (hub-node/t9)</span>", page)
        self.assertNotIn('id="notes"', page)
        self.assertNotIn("No notes yet.", page)

    def test_front_field(self):
        p = self.hq / "x.md"
        p.write_text("---\ntitle: a\nrouted_to:  S / n (m/t1) \n---\nrouted_to: body\n")
        self.assertEqual(portal.front_field(p, "routed_to"), "S / n (m/t1)")
        p.write_text("no front matter\nrouted_to: x\n")
        self.assertIsNone(portal.front_field(p, "routed_to"))
        self.assertIsNone(portal.front_field(self.hq / "missing.md", "routed_to"))


class LiveTests(Fixture):

    req, token = HttpTests.req, HttpTests.token

    def setUp(self):
        Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        self.watcher = portal.Handler.portal.watcher
        self.watcher.interval = 0.1
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.conns = []

    def tearDown(self):
        self.watcher.stop()
        for c in self.conns:
            c.close()
        self.server.shutdown()
        self.server.server_close()
        Fixture.tearDown(self)

    def page(self):
        return self.req("GET", "/", owner())[2].decode()

    def events_url(self, page=None):
        return re.search(r'data-events="([^"]+)"', page or self.page()).group(1).replace("&amp;", "&")

    def open(self, url=None, headers=None):
        conn = UnixConnection(self.sock)
        self.conns.append(conn)
        conn.request("GET", url or self.events_url(), headers=headers or owner(**{"Sec-Fetch-Site": "same-origin"}))
        resp = conn.getresponse()
        self.conns.append(resp)
        return conn, resp

    def event(self, resp):

        lines = []
        while True:
            line = resp.readline().decode()
            self.assertTrue(line, "stream ended")
            if line == "\n":
                if lines:
                    return lines
                continue
            lines.append(line.rstrip("\n"))

    def changed(self, resp):
        while True:
            ev = self.event(resp)
            if ev[0] == "event: changed":
                return ev[1][len("data: "):]

    def wait_streams(self, n):
        deadline = time.time() + 5
        while self.watcher.streams != n and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.watcher.streams, n)

    def test_refused_without_access(self):
        url = self.events_url()
        token = url.split("=")[1]
        tampered = token[:-1] + ("1" if token.endswith("0") else "0")
        for headers in [{}, owner(BOT), {"Tailscale-User-Login": OWNER}]:
            self.assertEqual(self.req("GET", url, headers)[:3:2], (403, b"Forbidden\n"), headers)
        for path in ["/events", "/events?token=", "/events?token=1.2.3", "/events?token=" + tampered]:
            self.assertEqual(self.req("GET", path, owner())[0], 403, path)
        for extra in [{"Origin": "https://node2.example.invalid"}, {"Origin": "null"},
                      {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}]:
            self.assertEqual(self.req("GET", url, owner(**extra))[0], 403, extra)
        self.assertEqual(self.watcher.streams, 0)
        self.assertIsNone(self.watcher.thread)

    def test_same_origin_with_or_without_origin_header(self):
        url = self.events_url()
        for extra in [{}, {"Origin": ORIGIN}, {"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"}]:
            _, resp = self.open(url, owner(**extra))
            self.assertEqual(resp.status, 200, extra)
            self.assertTrue(resp.getheader("Content-Type").startswith("text/event-stream"))
            self.assertEqual(resp.getheader("Cache-Control"), "no-store, no-cache, must-revalidate, max-age=0")
            self.assertEqual(self.event(resp), ["retry: 3000"])

    def test_event_after_a_change(self):
        page = self.page()
        version = re.search(r'data-version="([0-9a-f]+)"', page).group(1)
        _, resp = self.open(self.events_url(page))
        self.assertEqual(self.changed(resp), version)
        checks = [
            lambda: self.write_data("asks", [{"id": "hub-node:/d:k", "key": "k", "question": "Q?", "options": ["A"]}]),
            lambda: self.write_data("answers", [{"id": "x" * 24, "state": "delivered"}]),
            lambda: self.write_data("backlog", [{"desk": {"label": "D"}, "text": "t"}]),
            lambda: self.notes.save("a" * 24, "hello", None, None, NOW),
            lambda: ((self.hq / "INBOX" / "triaged").mkdir(),
                     os.rename(self.hq / "INBOX" / self.notes.entries[0]["file"],
                               self.hq / "INBOX" / "triaged" / self.notes.entries[0]["file"])),
        ]
        for change in checks:
            t0 = time.time()
            change()
            new = self.changed(resp)
            self.assertLess(time.time() - t0, 2)
            self.assertNotEqual(new, version)
            version = new
        self.assertEqual(re.search(r'data-version="([0-9a-f]+)"', self.page()).group(1), version)

    def test_heartbeat(self):
        old = portal.HEARTBEAT
        portal.HEARTBEAT = 0.2
        try:
            _, resp = self.open()
            self.changed(resp)
            self.assertEqual(self.event(resp), [": keep-alive"])
        finally:
            portal.HEARTBEAT = old

    def test_stream_cap_and_cleanup(self):
        self.watcher.cap = 2
        old = portal.HEARTBEAT
        portal.HEARTBEAT = 0.2
        try:
            url = self.events_url()
            first, r1 = self.open(url)
            _, r2 = self.open(url)
            self.changed(r1), self.changed(r2)
            status, headers, body = self.req("GET", url, owner())
            self.assertEqual((status, body), (503, b"Too many open pages\n"))
            self.assertEqual(headers["Retry-After"], "10")
            r1.close(), first.close()
            self.wait_streams(1)
            _, r3 = self.open(url)
            self.assertEqual(r3.status, 200)
        finally:
            portal.HEARTBEAT = old

    def test_stream_ends_and_page_can_come_back(self):
        old = portal.STREAM_SECONDS
        portal.STREAM_SECONDS = 0.3
        try:
            _, resp = self.open()
            self.changed(resp)
            self.assertEqual(resp.read(), b"")
            self.wait_streams(0)
        finally:
            portal.STREAM_SECONDS = old

    def test_page_exposes_an_authenticated_event_stream(self):
        page = self.page()
        self.assertRegex(page, r'<body[^>]* data-version="[0-9a-f]{16}" data-events="/events\?token=[^"]+">')
        self.assertIn("connect-src 'self'", portal.SECURITY_HEADERS["Content-Security-Policy"])

    def test_render_without_a_version_has_no_stream(self):
        view = view_of(self.hq, self.notes, portal.Answers(self.cfg))
        view.pop("version", None)
        page = portal.render_page(self.cfg, itertools.repeat("TOKEN"), view, NOW)
        self.assertNotIn("data-events", page)


class WatcherTests(Fixture):
    def test_version_follows_every_watched_file(self):
        paths = portal.watched_paths(self.cfg)
        names = {str(p.relative_to(self.hq)) if self.hq in p.parents else p.name for p in paths}
        self.assertEqual(names, {"data/asks.json", "data/lists.json", "data/flow.json", "data/answers.json", "data/backlog.json", "data/desks.json",
                                 "data/note-receipts.json",
                                 "data/reminders.json", "data/mac.json", "MAC/requests", "INBOX", "INBOX/triaged", "answers.jsonl", "notes.jsonl", "chat-notes.jsonl",
                                 "reminders.jsonl", "pokes.jsonl", "data/pokes.json", "push-subscriptions.jsonl", "push-log.jsonl", "new", "jobs", "speaker-confirmations"})
        v = portal.page_version(paths)
        self.assertEqual(portal.page_version(paths), v)
        (self.hq / "data/mac.json").write_text("{}\n")
        self.assertNotEqual(portal.page_version(paths), v)

    def test_one_thread_wakes_every_waiter_and_stops(self):
        w = portal.Watcher(portal.watched_paths(self.cfg), interval=0.05, cap=3)
        self.assertTrue(w.join() and w.join())
        v = w.version
        got = []
        ts = [threading.Thread(target=lambda: got.append(w.wait(v, 5))) for _ in range(2)]
        for t in ts:
            t.start()
        self.write_data("asks", [{"id": "a"}])
        for t in ts:
            t.join(5)
        self.assertEqual(len(got), 2)
        self.assertTrue(all(g and g != v for g in got))
        self.assertEqual([t.name for t in threading.enumerate()].count("portal-watch"), 1)
        w.leave(), w.leave()
        w.stop()
        w.thread.join(2)
        self.assertFalse(w.thread.is_alive())
        self.assertIsNone(w.wait(None, 1))
        self.assertFalse(w.join())


class OwnerUxTests(Fixture):

    req, token, post_to, page_text, item_text, answer_token = (
        HttpTests.req, HttpTests.token, HttpTests.post_to, HttpTests.page_text, HttpTests.item_text,
        HttpTests.answer_token)
    open, event, events_url = LiveTests.open, LiveTests.event, LiveTests.events_url
    JSON = {"Accept": "application/json"}

    def setUp(self):
        Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        self.portal = portal.Handler.portal
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.conns = []

    def tearDown(self):
        self.portal.watcher.stop()
        for c in self.conns:
            c.close()
        self.server.shutdown()
        self.server.server_close()
        Fixture.tearDown(self)

    def page(self):
        return self.page_text()

    def ledger(self):
        path = self.cfg.state / "answers.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def fresh_ask(self, key="pick", **kw):
        a = ask(key, NOW, "Pick <one>", **kw)
        a["asked_at"] = portal.iso(time.time() - 60)
        return a



    def test_fetch_answer_returns_json_with_undo_then_undo_and_answer_again(self):
        a = self.fresh_ask()
        self.write_data("asks", [a])
        token = self.answer_token(a["id"])
        fields = {"token": token, "ask": a["id"], "asked_at": a["asked_at"], "choice": "B", "text": ""}
        status, headers, body = self.post_to("/answer", fields, self.JSON)
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(headers["Cache-Control"], "no-store, no-cache, must-revalidate, max-age=0")
        j = json.loads(body)
        rec = self.ledger()[0]
        self.assertEqual((j["ok"], j["kind"], j["id"], j["ask"], j["again"]), (True, "answered", rec["id"], a["id"], False))
        self.assertTrue(5 <= j["undo_left"] <= 10, j["undo_left"])
        self.assertTrue(5_000 <= j["undo_left_ms"] <= 10_000, j["undo_left_ms"])
        self.assertNotIn("toast", j, "no banner: the question shrinks into its strip")
        strip = j["strip"]
        self.assertIn(f'<li class="strip" data-strip="{rec["id"]}" data-left-ms="{j["undo_left_ms"]}"', strip)
        self.assertIn('<span class="stitle">Pick &lt;one&gt;</span>', strip)
        self.assertIn('<form class="sundo" method="post" action="/undo">', strip)
        self.assertIn('<form class="swait" method="post" action="/retract" hidden>', strip)
        self.assertIn(f'name="answer" value="{rec["id"]}"', strip)
        undo_token = strip.split('action="/undo"')[1].split('name="token" value="')[1].split('"')[0]
        wait_token = strip.split('action="/retract"')[1].split('name="token" value="')[1].split('"')[0]
        self.assertNotEqual(undo_token, token)
        self.assertNotEqual(wait_token, undo_token)
        self.assertIsNotNone(portal.check_token(self.portal.key, undo_token, time.time()))

        status, _, body = self.post_to("/answer", fields, self.JSON)
        self.assertEqual((status, json.loads(body)["again"]), (200, True))
        self.assertEqual(len(self.ledger()), 1)

        status, _, body = self.post_to("/undo", {"token": undo_token, "answer": rec["id"]}, self.JSON)
        u = json.loads(body)
        self.assertEqual((status, u["ok"], u["kind"], u["id"], u["ask"]), (200, True, "undone", rec["id"], a["id"]))
        self.assertIn(f'data-toast="u{rec["id"]}"', u["toast"])
        self.assertIn("It is back in the list.", u["toast"])
        self.assertNotEqual(u["token"], token)
        status, _, body = self.post_to("/answer", dict(fields, token=u["token"], choice="A"), self.JSON)
        self.assertEqual((status, json.loads(body)["again"]), (200, False))
        self.assertEqual([r["answer"] for r in self.ledger() if r["type"] == "answer"], ["B: <no>", "A: yes"])

        self.assertEqual(len([r for r in self.ledger() if r["type"] == "answer"]), 2)

    def test_fetch_answer_errors_are_json_and_record_nothing(self):
        a = self.fresh_ask()
        self.write_data("asks", [a])
        good = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"],
                "choice": "A"}
        for change, want, words in [({"ask": "model-node:/d/s:gone"}, 409, "this page is out of date"),
                                    ({"asked_at": "2020-01-01T00:00:00Z"}, 409, "changed since"),
                                    ({"choice": "Z"}, 400, "not offered"),
                                    ({"choice": "", "text": " "}, 400, "Tap an option")]:
            status, headers, body = self.post_to("/answer", dict(good, **change), self.JSON)
            j = json.loads(body)
            self.assertEqual((status, j["ok"]), (want, False), change)
            self.assertIn(words, j["error"])
            self.assertIn('class="banner err" role="alert"', j["toast"])

        status, headers, body = self.post_to("/answer", dict(good, token="1.2.3"), self.JSON)
        self.assertEqual((status, body), (403, b"This form is stale: reload the page.\n"))
        self.assertEqual(self.ledger(), [])

    def test_fetch_note_returns_json_and_a_fresh_token(self):
        token = self.token()
        fields = {"text": "Call <the> plumber", "kind": "task", "due": "", "desk": "", "token": token}
        status, headers, body = self.post_to("/note", fields, self.JSON)
        j = json.loads(body)
        self.assertEqual((status, j["ok"], j["kind"], j["again"]), (200, True, "saved", False))
        self.assertNotIn("toast", j, "no banner: the page turns the Save button into Sent")
        self.assertEqual(j["status"], "Saved to HQ inbox: Call <the> plumber (note)")
        self.assertNotEqual(j["token"], token)
        self.assertEqual(json.loads(self.post_to("/note", fields, self.JSON)[2])["again"], True)
        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 1)
        self.assertEqual(self.post_to("/note", dict(fields, token=j["token"], text="second"), self.JSON)[0], 200)
        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 2)
        status, _, body = self.post_to("/note", dict(fields, token=self.token(), due="soon"), self.JSON)
        self.assertEqual((status, json.loads(body)["ok"]), (400, False))
        self.assertIn("Due date", json.loads(body)["error"])
        self.assertEqual(len(list((self.hq / "INBOX").glob("*.md"))), 2)

    def test_without_the_script_the_forms_behave_as_before(self):
        a = self.fresh_ask()
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"],
                  "choice": "A"}
        status, headers, _ = self.post_to("/answer", fields, {"Accept": "text/html,application/xhtml+xml"})
        rec = self.ledger()[0]
        self.assertEqual((status, headers["Location"]), (303, f"/?answered={rec['id']}"))
        shown = self.page_text(headers["Location"])
        self.assertIn(f'<div class="banner ok" role="status" data-toast="a{rec["id"]}">', shown)
        self.assertLess(shown.index('action="/undo"'), shown.index("<header>"))

        item = self.page_text(f"/item/{portal.item_id(a['id'])}")
        self.assertIn("You answered: <b>A: yes</b>", item)
        self.assertIn(f'name="answer" value="{rec["id"]}"', item.split('action="/undo"')[1])
        status, headers, _ = self.post_to("/note", {"text": "x", "kind": "note", "token": self.token()})
        self.assertEqual(status, 303)
        self.assertTrue(headers["Location"].startswith("/?saved="))
        status, _, page = self.post_to("/note", {"text": "keep", "kind": "note", "due": "x", "token": self.token()})
        self.assertEqual(status, 400)
        self.assertIn(">keep</textarea>", page.decode())
        undo_token = shown.split('action="/undo"')[1].split('name="token" value="')[1].split('"')[0]
        status, headers, _ = self.post_to("/undo", {"token": undo_token, "answer": rec["id"]})
        self.assertEqual((status, headers["Location"]), (303, f"/?undone={rec['id']}"))
        self.assertIn(f'data-toast="u{rec["id"]}"', self.page_text(headers["Location"]))

    def test_script_posts_with_fetch_and_animates_unless_reduced_motion(self):
        js = self.req("GET", "/app.js", owner())[2].decode()
        css = self.req("GET", "/style.css", owner())[2].decode()
        self.assertIn("headers:{'Accept':'application/json'}", js)
        self.assertIn("/^\\/(answer|note|undo|retract|ack|lower|reminder|poke|push\\/test|chat)$/", js)
        self.assertIn("ev.preventDefault();send(f,act,ev.submitter||f._by)", js)
        self.assertIn("var FETCH=!!(window.fetch&&window.FormData&&window.DOMParser)", js)
        self.assertIn("matchMedia('(prefers-reduced-motion: reduce)')", js)
        self.assertNotIn("scrollTo(0,0)", js)
        self.assertEqual(js.count("window.scrollTo("), 2, "the one scroll keeps a changed row in view, and his touch stops it (test_app_js)")
        self.assertEqual(js.count("scrollTo("), 3, "and one more: the item dialog's body, to his receipt (receiptScroll, test_app_js)")
        self.assertIn("box.scrollTo({top:y,behavior:CALM?'auto':'smooth'})", js)
        self.assertIn("stop(t=='wheel'?wheelPx(ev):0)", js)
        self.assertIn("if(ev.type=='touchmove'){moved++;stop(0)}", js)
        self.assertIn("function fingers(){return down>0&&Date.now()-downAt<10000}", js)
        self.assertIn("html{-webkit-text-size-adjust:100%;overflow-anchor:none}", css)
        for rule in ["#toasts{position:fixed;top:0", "env(safe-area-inset-top)", ".toast.drag{transition:none}",
                     "li.row.go{", "@media (prefers-reduced-motion:reduce)"]:
            self.assertIn(rule, css)
        self.assertIn("touchstart", js)
        self.assertIn("'aria-label','Close'", js)



    def test_each_ask_row_carries_its_priority_fyi_and_link(self):
        self.write_data("asks", [
            self.fresh_ask("a", desk="Tooling / tooling", priority=1),
            self.fresh_ask("b", desk="Product / planner"),
            self.fresh_ask("c", desk="Sample <x> / sample", priority=3),
            self.fresh_ask("d", desk="Life", options=("OK: fine", "Object: no")),
        ])
        page = self.page()
        rows = {m[0]: re.sub(r' data-kind="ask" data-sig="[0-9a-f]{10}" data-say="[^"]*"( data-urgent)?', "", m[1])
                for m in re.findall(r'<li class="row qrow" id="(a[0-9a-f]{10})"([^>]*)>', page)}
        want = {"a": ' data-prio="1"', "b": ' data-prio="3"', "c": ' data-prio="3"', "d": ' data-prio="3" data-fyi'}
        asks = portal.read_asks(self.hq)[0]
        self.assertEqual(rows, {portal.anchor(x["id"]): want[x["key"]] for x in asks})
        for x in asks:
            ref = portal.item_id(x["id"])
            self.assertIn(f'<li class="row qrow" id="{portal.anchor(x["id"])}"', page)
            self.assertIn(f'<a class="qlink" href="/item/{ref}" data-sheet="ask={ref}">', page)
        self.assertNotIn('id="tools"', page)
        self.assertEqual(portal.space_of({"desk": {"path": "/x"}}), "/x")
        self.assertEqual(portal.space_of({}), "Other")

    def test_script_sets_the_page_up_again_after_every_swap(self):
        js = self.req("GET", "/app.js", owner())[2].decode()
        self.assertIn("recount();pushSetup();voiceSetup();keepStrips();review();\n}", js)
        self.assertIn("notice(false);setup();reopen(was);if(n==moved&&!scrolling())held.forEach(inView);if(url!=here())", js)
        self.assertIn("x.hasAttribute('data-ui')", js)



    def test_build_id_follows_the_code_and_the_static_files(self):
        d = Path(self.tmp.name)
        (d / "a.py").write_text("x = 1\n")
        static = {"/app.js": ("text/javascript", b"var a"), "/style.css": ("text/css", b"a{}")}
        first = portal.build_id([d / "a.py"], static)
        self.assertRegex(first, r"^[0-9a-f]{12}$")
        self.assertEqual(portal.build_id([d / "a.py"], dict(static)), first)
        (d / "a.py").write_text("x = 2\n")
        second = portal.build_id([d / "a.py"], static)
        self.assertNotEqual(second, first)
        self.assertNotEqual(portal.build_id([d / "a.py"], dict(static, **{"/app.js": ("t", b"var b")})), second)
        self.assertIn("/sheet.js", self.portal.static)
        self.assertEqual(self.portal.build, portal.build_id(
            [portal.__file__, portal.FLOW_FILE, portal.TOPICS_FILE, portal.SEARCH_FILE, portal.GITHUB_APP_FILE], self.portal.static))

    def test_page_and_stream_carry_the_build(self):
        build = self.portal.build
        page = self.page()
        self.assertIn(f'data-build="{build}"', page)
        self.assertIn(f'<link rel="stylesheet" href="/style.css?v={build}">', page)
        self.assertIn(f'<script src="/app.js?v={build}"></script>', page)
        self.assertEqual(self.req("GET", f"/app.js?v={build}", owner())[0], 200)
        _, resp = self.open(self.events_url(page))
        self.assertEqual(self.event(resp), ["retry: 3000"])
        self.assertEqual(self.event(resp), ["event: build", f"data: {build}"])
        self.assertEqual(self.event(resp)[0], "event: changed")


def leveled(key, q, priority=None, desk="Product / s", **fields):

    a = ask(key, NOW, q, priority=priority, desk=desk)
    a["asked_at"] = portal.iso(time.time() - 600)
    a.update(fields)
    return a


class UrgentTests(Fixture):

    req, token, post_to, page_text, item_text = (HttpTests.req, HttpTests.token, HttpTests.post_to,
                                                 HttpTests.page_text, HttpTests.item_text)
    ledger = OwnerUxTests.ledger
    JSON = {"Accept": "application/json"}

    def setUp(self):
        Fixture.setUp(self)
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        self.portal = portal.Handler.portal
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.p1 = leveled("site-down", "Reservations site is down\nThree checks failed.", 1,
                          urgent={"reason": "down", "why": "check-site.sh: 5 failures in a row <b>"})
        self.p2 = leveled("pick-db", "Which database?", 2, desk="Tooling / t", blocks="dbmv")
        self.p3 = leveled("colour", "Which colour?", 3)
        self.fyi = leveled("fyi", "Going ahead with the rename", 3, kind="fyi",
                           options=["OK: go ahead as described", "Object: stop and wait for me"])
        self.old = leveled("old", "An ask from before levels", None, desk="DEMO / m")
        self.write_data("asks", [self.p1, self.p2, self.p3, self.fyi, self.old])
        self.write_lists([("dbmv", "Move the database to the new host. Then drop the old one (^oldb).")])

    def write_lists(self, now, truncated=False, path="/d/t"):

        part = {"total": len(now) + (30 if truncated else 0), "truncated": truncated,
                "items": [{"id": i, "text": t, "sublist": None} for i, t in now]}
        empty = {"total": 0, "truncated": False, "items": []}
        (self.hq / "data" / "lists.json").write_text(json.dumps({"generated_at": portal.iso(NOW - 60), "desks": [
            {"machine": "model-node", "path": path, "label": "Tooling / t", "reachable": True, "error": None,
             "now": part, "next": empty, "waiting_on_owner": empty}]}))

    def tearDown(self):
        self.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        Fixture.tearDown(self)

    def form_token(self, page, action, ask_id):
        form = next(f for f in (x.split("</form>")[0] for x in page.split(f'action="{action}"')[1:])
                    if f'name="ask" value="{ask_id}"' in f)
        return form.split('name="token" value="')[1].split('"')[0]

    def mark(self, action, a, headers=None, page=None, **change):
        page = page or self.item_text(a["id"])
        fields = dict({"token": self.form_token(page, action, a["id"]), "ask": a["id"],
                       "asked_at": a["asked_at"]}, **change)
        return self.post_to(action, fields, headers)

    def section(self, page, gid):
        return page.split(f'id="{gid}"')[1].split("</ul></details>")[0]

    def row(self, page, a):

        return page.split(f'<li class="row qrow" id="{portal.anchor(a["id"])}"')[1].split("</li>")[0]

    def test_ack_rejects_all_stale_ask_forms_without_another_ledger_record(self):
        page = self.item_text(self.p1["id"])
        status, _, _ = self.mark("/ack", self.p1, self.JSON, page=page)
        self.assertEqual(status, 200)
        for action in ("/answer", "/ack", "/lower"):
            with self.subTest(action=action):
                token = self.form_token(page, action, self.p1["id"]) if action != "/ack" else self.token()
                status, _, body = self.post_to(action, {"token": token, "ask": self.p1["id"],
                                                       "asked_at": self.p1["asked_at"], "text": "Stale reply"},
                                              self.JSON)
                self.assertEqual(status, 409)
                self.assertEqual(json.loads(body)["error"],
                                 "Already answered or acknowledged; this page is out of date.")
        self.assertEqual([r["type"] for r in self.ledger()], ["ack"])



    def test_rows_show_their_level_reason_and_what_they_block_and_fyi_is_apart(self):
        page = self.page_text()
        self.assertIn('id="topic-unsorted" data-keep open><summary><span class="gname">Unsorted</span>'
                      '<span class=gsub>1 urgent · 1 blocking</span><span class="count">4</span>', page)
        self.assertIn('id="fyi" data-keep><summary><span class="gname">FYI</span>'
                      '<span class=gsub>no action unless you object</span>', page)
        topic, fyi = self.section(page, "topic-unsorted"), self.section(page, "fyi")
        p1, p2, old, p3 = (self.row(page, a) for a in (self.p1, self.p2, self.old, self.p3))
        self.assertIn('<span class="lvl p1"><b>down</b>: check-site.sh: 5 failures in a row &lt;b&gt;</span>', p1)
        self.assertIn('<span class="lvl p2">Blocks: Move the database to the new host.</span>', p2)
        self.assertTrue(p1.startswith(' data-prio="1"') and p2.startswith(' data-prio="2"')
                        and p3.startswith(' data-prio="3"'))
        self.assertTrue(old.startswith(' data-prio="3"'))
        self.assertNotIn('class="lvl', old)
        order = [topic.index(x) for x in ("Reservations site is down", "Which database?", "Which colour?")]
        self.assertEqual(order, sorted(order))
        self.assertIn("Going ahead with the rename", fyi)
        self.assertNotIn("Going ahead", topic)
        self.assertIn('<h2>Waiting on you <span class="count">4</span></h2>', page)
        self.assertNotIn("<b>", page.replace("<b>down</b>", "").replace('<b class="stext">', ""))

    def test_urgent_asks_are_pinned_above_the_note_form_search_and_grouping(self):
        page = self.page_text()
        self.assertEqual(page.count('class="ulink"'), 1)
        urgent = page.split('<section id="urgent"')[1].split("</section>")[0]
        self.assertLess(page.index("<header>"), page.index('<section id="urgent"'))
        for later in ('id="waiting"', '<dialog id="note-sheet"'):
            self.assertLess(page.index('<section id="urgent"'), page.index(later))
        self.assertNotIn('class="banner', urgent)
        self.assertIn('<span class="ureason">down</span><span class="utitle">Reservations site is down</span>', urgent)
        ref = portal.item_id(self.p1["id"])
        self.assertIn(f'<a class="ulink" href="/item/{ref}" data-sheet="ask={ref}">', urgent)

        self.assertNotIn("uwhy", urgent)
        self.assertNotIn("<form", urgent)
        self.assertNotIn("Which database?", urgent)

        dialog = self.item_text(self.p1["id"])
        self.assertIn('<p class="uwhy">check-site.sh: 5 failures in a row &lt;b&gt;</p>', dialog)
        self.assertIn('<button type="submit" class="uack">Acknowledge</button>', dialog)
        self.assertIn('<button type="submit" class="secondary">Not urgent</button>', dialog)
        self.assertIn("Not urgent moves it to Can wait.", dialog)
        self.assertLess(dialog.index('action="/ack"'), dialog.index('action="/answer"'))

        self.assertNotIn('action="/ack"', self.item_text(self.p2["id"]))
        self.assertTrue(self.row(page, self.p1).startswith(' data-prio="1"'))
        self.assertIn("ulink", portal.STYLE)

    def test_a_bots_report_reads_as_a_bot_acted(self):

        acted = leveled("acted-x-pr7-a", "Re-ran the failed tests on demo-org/x pull request #7\nWhy: flaky", 1,
                        options=["OK: seen", "Object: stop and wait for me"],
                        urgent={"reason": "acted", "why": "flaky runner"})
        self.write_data("asks", [acted])
        page = self.page_text()
        urgent = page.split('<section id="urgent"')[1].split("</section>")[0]
        self.assertIn('<span class="ureason">a bot acted</span><span class="utitle">Re-ran the failed tests', urgent)
        self.assertIn('<span class="lvl p1"><b>a bot acted</b>: flaky runner</span>', self.row(page, acted))
        self.assertEqual(portal.urgent_of(acted), ("acted", "flaky runner"))
        self.assertFalse(portal.is_fyi(acted))
        dialog = self.item_text(acted["id"])
        self.assertIn('<p class="uwhy">flaky runner</p>', dialog)
        self.assertIn('value="Object"', dialog)

    def test_without_urgent_asks_there_is_no_banner(self):
        self.write_data("asks", [self.p2, self.p3])
        self.assertNotIn('id="urgent"', self.page_text())

    def test_old_and_odd_asks(self):
        old_p1 = leveled("old-p1", "Old urgent, no reason", 1)
        bad = leveled("bad", "Odd fields", 1, urgent={"reason": "boredom", "why": 7})
        ok_object = leveled("okobj", "Urgent OK/Object", 1, options=["OK", "Object"],
                            urgent={"reason": "security", "why": "key leaked"})
        weird = leveled("weird", "Weird priority", "high", blocks=["not", "a", "string"])
        self.write_data("asks", [old_p1, bad, ok_object, weird])
        page = self.page_text()
        urgent = page.split('<section id="urgent"')[1].split("</section>")[0]
        self.assertEqual(urgent.count('class="ulink"'), 3)
        self.assertIn('<span class="ureason">urgent</span><span class="utitle">Old urgent, no reason</span>', urgent)
        self.assertIn('<span class="ureason">urgent</span><span class="utitle">Odd fields</span>', urgent)
        self.assertIn('<p class="uwhy">7</p>', self.item_text(bad["id"]))
        self.assertTrue(self.row(page, weird).startswith(' data-prio="3"'))
        self.assertNotIn('id="fyi"', page)



    def test_acknowledge_with_fetch_records_once_shows_it_and_undoes(self):
        first = self.item_text(self.p1["id"])
        status, headers, body = self.mark("/ack", self.p1, self.JSON, page=first)
        self.assertEqual(status, 200)
        j = json.loads(body)
        rec = self.ledger()[0]
        self.assertEqual((j["ok"], j["kind"], j["id"], j["ask"], j["again"]), (True, "acked", rec["id"], self.p1["id"], False))
        self.assertEqual({k: rec[k] for k in ("type", "ask_id", "key", "asked_at", "priority", "reason", "by", "device")},
                         {"type": "ack", "ask_id": self.p1["id"], "key": "site-down", "asked_at": self.p1["asked_at"],
                          "priority": 1, "reason": "down", "by": OWNER, "device": MAC})
        self.assertEqual(rec["desk"], {"machine": "model-node", "path": "/d/s", "label": "Product / s"})
        self.assertTrue(portal.NONCE_RE.match(rec["id"]) and rec["at_ms"] and rec["at"].endswith("Z"))
        self.assertIn("<strong>Acknowledged:</strong> Reservations site is down. No more re-sends", j["toast"])
        self.assertIn(f'data-toast="k{rec["id"]}"', j["toast"])

        self.assertEqual(desk.read_portal_answers(self.cfg.state / "answers.jsonl"), {})
        page = self.page_text()
        self.assertNotIn(f'id="u-{portal.anchor(self.p1["id"])}"', page)
        self.assertNotIn(f'id="{portal.anchor(self.p1["id"])}"', page)
        dialog = self.item_text(self.p1["id"])
        self.assertIn("Acknowledged", dialog)
        self.assertNotIn('action="/ack"', dialog)
        self.assertNotIn('action="/answer"', dialog)
        self.assertIn('action="/undo"', dialog)

        status, _, body = self.mark("/ack", self.p1, self.JSON, page=first.replace(
            self.form_token(first, "/ack", self.p1["id"]), self.token()))
        self.assertEqual((status, json.loads(body)["ok"]), (409, False))
        self.assertEqual(len(self.ledger()), 1)
        undo_token = j["toast"].split('name="token" value="')[1].split('"')[0]
        status, _, body = self.post_to("/undo", {"token": undo_token, "answer": rec["id"]}, self.JSON)
        u = json.loads(body)
        self.assertEqual((status, u["kind"], u["id"]), (200, "undone", rec["id"]))
        self.assertIn("Not acknowledged: the phone re-sends go on.", u["toast"])
        self.assertIn('action="/ack"', self.item_text(self.p1["id"]))
        self.assertEqual([r["type"] for r in portal.Answers(self.cfg).marks], ["ack"])
        self.assertIn(rec["id"], portal.Answers(self.cfg).undone)



    def test_not_urgent_with_fetch_lowers_to_can_wait_at_once_and_undoes(self):
        status, _, body = self.mark("/lower", self.p1, self.JSON)
        j = json.loads(body)
        rec = self.ledger()[0]
        self.assertEqual((status, j["kind"], j["id"], j["to"]), (200, "lowered", rec["id"], 3))
        self.assertEqual({k: rec[k] for k in ("type", "ask_id", "key", "priority", "reason", "to", "blocks")},
                         {"type": "lower", "ask_id": self.p1["id"], "key": "site-down", "priority": 1,
                          "reason": "down", "to": 3, "blocks": None})
        self.assertIn("<strong>Not urgent:</strong> Reservations site is down → Can wait.<span class=\"bsub\">", j["toast"])
        self.assertIn(", then the desk is told.", j["toast"])
        self.assertIn(f'data-toast="l{rec["id"]}"', j["toast"])
        self.assertEqual(desk.read_portal_answers(self.cfg.state / "answers.jsonl"), {})
        page = self.page_text()
        self.assertNotIn('id="urgent"', page)
        row = self.row(page, self.p1)
        self.assertIn("Reservations site is down", row)
        self.assertIn('<span class="lvl low">Not urgent: you lowered it</span>', row)
        self.assertTrue(row.startswith(' data-prio="3"'))

        token = self.token()
        for action in ("/lower", "/ack"):
            status, _, body = self.post_to(action, {"token": token, "ask": self.p1["id"],
                                                     "asked_at": self.p1["asked_at"]}, self.JSON)
            self.assertEqual(status, 409, action)
            self.assertIn("not urgent any more", json.loads(body)["error"])
        undo_token = j["toast"].split('name="token" value="')[1].split('"')[0]
        status, _, body = self.post_to("/undo", {"token": undo_token, "answer": rec["id"]}, self.JSON)
        self.assertEqual(status, 200)
        self.assertIn("It is urgent again.", json.loads(body)["toast"])
        self.assertIn('id="urgent"', self.page_text())

    def test_ack_and_not_urgent_tapped_in_the_dialog_show_their_undo_there(self):

        for action, kind in (("/ack", "ack"), ("/lower", "lower")):
            status, _, body = self.mark(action, self.p1, self.JSON)
            self.assertEqual(status, 200, action)
            rec = self.ledger()[-1]
            dialog = self.item_text(self.p1["id"])
            box = dialog.split(f'<div class="umarked" data-mark="{kind}">')[1].split("</div>")[0]
            self.assertIn('action="/undo"', box)
            self.assertIn(f'name="answer" value="{rec["id"]}"', box)
            token = box.split('name="token" value="')[1].split('"')[0]
            status, _, body = self.post_to("/undo", {"token": token, "answer": rec["id"]}, self.JSON)
            self.assertEqual((status, json.loads(body)["kind"]), (200, "undone"), action)
            self.assertNotIn('class="umarked"', self.item_text(self.p1["id"]))
        self.assertNotIn('class="umarked"', self.item_text(self.p2["id"]))

        self.mark("/lower", self.p1, self.JSON)
        dialog = self.item_text(self.p1["id"])
        self.assertIn("Not urgent: you lowered it", dialog)
        self.assertNotIn('class="umarks"', dialog)

    def blocked(self, a):

        self.write_data("asks", [a])
        return self.row(self.page_text(), a), self.item_text(a["id"])

    def test_a_blocking_ask_names_the_open_line_in_words_never_by_its_id(self):
        row, dialog = self.blocked(self.p2)
        for html in (row, dialog):
            self.assertIn('<span class="lvl p2">Blocks: Move the database to the new host.</span>', html)
            self.assertNotIn("dbmv", html)
            self.assertNotIn("^oldb", html)
        self.assertIn("Needs you · Blocking", dialog)
        self.write_data("desks", [{"machine": "model-node", "path": "/d/t", "label": "Tooling / t", "reachable": True}])
        flow_desk = self.req("GET", "/flow?desk=model-node:/d/t&q=needs", owner())[2].decode()
        found = self.req("GET", "/search?q=database", owner())[2].decode()
        for page in (flow_desk, found):
            self.assertIn("Blocks: Move the database to the new host.", page)
            self.assertNotRegex(page, r"Blocks: \^?dbmv")
        long = "Rebuild the nightly report so that every desk gets its own page and the totals add up across all of them"
        self.write_lists([("dbmv", long)])
        row, _ = self.blocked(self.p2)
        said = re.search(r"Blocks: ([^<]+)<", row).group(1)
        self.assertEqual(said, "Rebuild the nightly report so that every desk gets its own page and the totals add up…")
        self.assertLessEqual(len(said), 91)
        branch = "tooling/" + "portal-blocks-words-" * 5
        self.assertEqual(portal.flow.plain_words(f"{branch} waits for review"), branch + "…")
        self.assertEqual(portal.flow.plain_words(branch), branch)
        self.assertEqual(portal.flow.plain_words("x" * 200), "")

    def test_an_ask_whose_line_is_closed_gone_or_standing_is_not_blocking_and_names_nothing(self):
        closed = {"desk": {"machine": "model-node", "path": "/d/t"}, "at": portal.iso(NOW - 600), "cmd": "done", "id": "dbmv",
                  "text": "Move the database to the new host."}
        for lists, cut, journal in (([], False, []),
                                    ([("dbmv", "Database moves (standing item for the weekly review asks).")], False, []),
                                    ([("other", "Another line")], True, [closed])):
            self.write_lists(lists, cut)
            self.write_data("flow", {"journal": journal})
            row, dialog = self.blocked(self.p2)
            self.assertTrue(row.startswith(' data-prio="3"'), row)
            for html in (row, dialog):
                self.assertNotIn("Blocks", html)
                self.assertNotIn("Blocking", html)
                self.assertNotIn("dbmv", html)
            self.assertIn("Needs you · Can wait", dialog)

    def test_a_line_hq_cannot_read_stays_blocking_and_names_the_desk_not_the_id(self):
        self.write_lists([("other", "Another line")], truncated=True)
        self.write_data("desks", [{"machine": "model-node", "path": "/d/t", "label": "Tooling / t", "reachable": True}])
        row, dialog = self.blocked(self.p2)
        self.assertTrue(row.startswith(' data-prio="2"'))
        self.assertIn("Needs you · Blocking", dialog)
        flow_desk = self.req("GET", "/flow?desk=model-node:/d/t&q=needs", owner())[2].decode()
        found = self.req("GET", "/search?q=database", owner())[2].decode()
        for html in (row, dialog, flow_desk, found):
            self.assertIn("Blocks other work at Tooling / t", html)
            self.assertNotIn("dbmv", html)
        added = {"desk": {"machine": "model-node", "path": "/d/t"}, "at": portal.iso(NOW - 600), "cmd": "add", "id": "dbmv",
                 "section": "Now/Databases", "text": "Move the database to the new host. then drop the old one."}
        self.write_data("flow", {"journal": [dict(added, text="")]})
        self.assertIn("Blocks other work at Tooling / t</span>", self.blocked(self.p2)[0])
        self.write_data("flow", {"journal": [added]})
        row, _ = self.blocked(self.p2)
        self.assertIn("Blocks: Move the database to the new host.</span>", row)
        self.assertTrue(row.startswith(' data-prio="2"'))

    def test_a_line_the_journal_or_the_whole_lists_say_is_closed_is_not_blocking(self):
        self.write_lists([("other", "Another line")], truncated=True)
        added = {"desk": {"machine": "model-node", "path": "/d/t"}, "at": portal.iso(NOW - 600), "cmd": "add", "id": "dbmv",
                 "section": "Now", "text": "Move the database to the new host."}
        late = dict(added, text="Database moves " + "x" * 150 + "…",
                    full_text="Database moves " + "x" * 150 + " (standing item for the weekly review asks).")
        for journal in ([added, dict(added, at=portal.iso(NOW - 300), cmd="move", section="Closed this week")],
                        [dict(added, section="Closed this week")],
                        [added, dict(added, at=portal.iso(NOW - 300), cmd="done")],
                        [late]):
            self.write_data("flow", {"journal": journal})
            row, dialog = self.blocked(self.p2)
            self.assertTrue(row.startswith(' data-prio="3"'), journal)
            for html in (row, dialog):
                self.assertNotIn("Block", html)
        self.write_data("flow", {"journal": [added]})
        self.write_lists([("other", "Another line")])
        row, _ = self.blocked(self.p2)
        self.assertTrue(row.startswith(' data-prio="3"'))
        self.assertNotIn("Block", row)

    def test_the_queue_is_built_again_when_the_lines_or_the_journal_change(self):
        paths = portal.watched_paths(self.cfg)
        for name in ("lists.json", "flow.json"):
            self.assertIn(self.hq / "data" / name, paths)
        a = dict(self.p3, desk=self.p2["desk"], options=["A: Start ^dbmv"])
        sig = lambda: re.search(r'data-sig="([0-9a-f]+)"', self.blocked(a)[0]).group(1)  # noqa: E731
        before = sig()
        self.write_lists([("dbmv", "Move it somewhere else.")])
        self.assertNotEqual(before, sig())

    def test_a_desks_own_words_are_shown_without_the_ids_in_them(self):
        row, dialog = self.blocked(dict(self.p2, blocks="app merges in all five repos (^ifcy, ^z7bm 0a) and ^dnp6 receipts"))
        for html in (row, dialog):
            self.assertIn("Blocks: app merges in all five repos and receipts</span>", html)
        self.assertTrue(row.startswith(' data-prio="2"'))

    def test_an_option_that_names_a_line_by_its_id_gets_the_lines_words(self):
        a = dict(self.p3, desk=self.p2["desk"], options=["A: Start ^dbmv (tooling)", "B: Start ^nope (tooling)", "C: Let it reset"])
        _, dialog = self.blocked(a)
        self.assertIn('<span class="t">Start ^dbmv (tooling)<span class="owords">Move the database to the new host.'
                      '</span></span>', dialog)
        self.assertIn('<span class="t">Start ^nope (tooling)<span class="owords">A STATUS line (its text is not at HQ)'
                      '</span></span>', dialog)
        self.assertEqual(dialog.count('class="owords"'), 2)
        self.assertIn('name="choice" value="A"', dialog)

    def test_not_urgent_names_blocking_when_the_ask_says_what_it_blocks(self):
        p1 = dict(self.p1, blocks="the DEMO release")
        self.write_data("asks", [p1])
        self.assertIn("Not urgent moves it to Blocking.", self.item_text(p1["id"]))
        self.mark("/lower", p1, self.JSON)
        self.assertEqual(self.ledger()[0]["to"], 2)
        row = self.row(self.page_text(), p1)
        self.assertIn('<span class="lvl low">', row)
        self.assertTrue(row.startswith(' data-prio="2"'))

    def test_not_urgent_on_an_ask_whose_line_is_closed_moves_it_to_can_wait(self):
        p1 = dict(self.p1, desk=self.p2["desk"], blocks="gone")
        self.write_data("asks", [p1])
        self.assertIn("Not urgent moves it to Can wait.", self.item_text(p1["id"]))
        self.mark("/lower", p1, self.JSON)
        self.assertEqual(self.ledger()[0]["to"], 2)
        self.assertTrue(self.row(self.page_text(), p1).startswith(' data-prio="3"'))

    def test_once_desk_watch_delivered_the_lowering_asks_json_decides_again(self):
        self.mark("/lower", self.p1, self.JSON)
        rec = self.ledger()[0]
        self.assertNotIn('id="urgent"', self.page_text())
        self.write_data("answers", [{"id": rec["id"], "state": "delivered"}])
        self.assertIn('id="urgent"', self.page_text())
        self.write_data("asks", [dict(self.p1, priority=3, urgent=None)])
        page = self.page_text()
        self.assertNotIn('id="urgent"', page)
        self.assertNotIn("you lowered it", page)



    def test_without_the_script_ack_and_not_urgent_redirect_with_undo(self):
        html_accept = {"Accept": "text/html,application/xhtml+xml"}
        status, headers, _ = self.mark("/ack", self.p1, html_accept)
        ack = self.ledger()[0]
        self.assertEqual((status, headers["Location"]), (303, f"/?acked={ack['id']}"))
        shown = self.page_text(headers["Location"])
        self.assertIn(f'<div class="banner ok" role="status" data-toast="k{ack["id"]}">', shown)
        self.assertIn("<strong>Acknowledged:</strong>", shown)
        self.assertLess(shown.index('action="/undo"'), shown.index("<header>"))
        undo_token = shown.split(f'data-toast="k{ack["id"]}"')[1].split('name="token" value="')[1].split('"')[0]
        self.assertEqual(self.post_to("/undo", {"token": undo_token, "answer": ack["id"]})[0], 303)
        status, headers, _ = self.mark("/lower", self.p1, html_accept,
                                       page=self.page_text(f"/item/{portal.item_id(self.p1['id'])}"))
        low = self.ledger()[-1]
        self.assertEqual((status, headers["Location"]), (303, f"/?lowered={low['id']}"))
        shown = self.page_text(headers["Location"])
        self.assertIn(f'data-toast="l{low["id"]}"', shown)
        self.assertEqual(shown.count('action="/undo"'), 1)
        undo_token = shown.split(f'data-toast="l{low["id"]}"')[1].split('name="token" value="')[1].split('"')[0]
        status, headers, _ = self.post_to("/undo", {"token": undo_token, "answer": low["id"]})
        self.assertEqual((status, headers["Location"]), (303, f"/?undone={low['id']}"))
        shown = self.page_text(headers["Location"])
        self.assertIn("<strong>Undone:</strong> Reservations site is down. It is urgent again.", shown)
        self.assertIn('id="urgent"', shown)
        ref = portal.item_id(self.p1["id"])
        self.assertIn(f'<a class="qlink" href="/item/{ref}"', shown)
        self.assertIn('action="/answer"', self.page_text(f"/item/{ref}"))

    def test_refusals_record_nothing(self):
        page = self.item_text(self.p1["id"])
        good = {"token": self.form_token(page, "/ack", self.p1["id"]), "ask": self.p1["id"],
                "asked_at": self.p1["asked_at"]}
        cases = [
            ("/ack", {}, {"X-Forwarded-For": BOT}, 403),
            ("/ack", {}, {"Origin": "https://evil.example"}, 403),
            ("/lower", {"token": "1.2.3"}, {}, 403),
            ("/ack", {"ask": self.p2["id"]}, {}, 409),
            ("/lower", {"ask": self.p3["id"]}, {}, 409),
            ("/ack", {"ask": "model-node:/d/s:gone"}, {}, 409),
            ("/lower", {"asked_at": "2020-01-01T00:00:00Z"}, {}, 409),
        ]
        for action, change, headers, want in cases:
            status, _, _ = self.post_to(action, dict(good, **change), headers)
            self.assertEqual(status, want, (action, change, headers))
        h = owner(Origin=ORIGIN, **{"Content-Type": "multipart/form-data; boundary=x"})
        self.assertEqual(self.req("POST", "/ack", h, b"--x--")[0], 415)
        self.assertEqual(self.ledger(), [])

        answer = {"token": good["token"], "ask": self.p1["id"], "asked_at": self.p1["asked_at"], "choice": "A"}
        self.assertEqual(self.post_to("/answer", answer)[0], 303)
        self.assertNotIn('id="urgent"', self.page_text())
        self.assertEqual(self.post_to("/ack", dict(good, token=self.token()))[0], 409)
        self.assertEqual(self.post_to("/ack", good)[0], 409)
        self.assertEqual([r["type"] for r in self.ledger()], ["answer"])


class DigestSectionTests(Fixture):


    def page(self):
        answers = portal.Answers(self.cfg)
        view = dict(view_of(self.hq, self.notes, answers), digest=portal.read_digest(self.hq))
        return portal.render_page(self.cfg, itertools.repeat("TOKEN"), view, NOW)

    def section(self):
        return re.search(r'<details class="sec" id="digest".*?</details></details>', self.page(), re.S).group(0)

    def test_next_digests_are_shown_escaped_and_read_only(self):
        self.assertNotIn('id="digest"', self.page())
        (self.hq / "data" / "digest.json").write_text(json.dumps({"generated_at": "2026-12-07T16:00:00Z", "due": [],
                                                                  "next": {
            "daily": {"at": "2026-12-07T17:00-08:00", "empty": False, "text": "x", "reports": [],
                      "asks": [{"id": "m:/d:old", "key": "old", "title": "Old <one>?", "desk": "Product / s",
                                "age_hours": 97.0, "aged": True},
                               {"id": "m:/d:new", "key": "new", "title": "New one?", "desk": "Product / s",
                                "age_hours": 2.0, "aged": False}]},
            "weekly": {"at": "2026-12-14T08:00-08:00", "empty": False, "text": "y", "asks": [],
                       "reports": [{"title": "Ask review", "summary": "12 asks", "link": "javascript:alert(1)",
                                    "desk": {"label": "Product / s"}},
                                   {"title": "Second", "summary": "", "link": "https://a.example/r",
                                    "desk": {"label": "Product / s"}}]}}}))
        sec = self.section()
        self.assertTrue(sec.startswith('<details class="sec" id="digest"><summary>'))
        self.assertIn("Next: Daily (blocking), 2026-12-07 17:00", sec)
        self.assertIn("<b>4d old</b> Old &lt;one&gt;?", sec)
        self.assertLess(sec.index("Old &lt;one"), sec.index("New one?"))
        self.assertIn("Report: Ask review", sec)
        self.assertNotIn("javascript:", sec)
        self.assertIn('<a href="https://a.example/r"', sec)
        self.assertNotIn("<form", sec)

    def test_a_released_digest_opens_the_section_the_push_taps_into(self):
        (self.hq / "data" / "digest.json").write_text(json.dumps({"next": {}, "due": [
            {"key": "digest-weekly-2026-12-07-0800", "period": "weekly", "slot": "2026-12-07T08:00-08:00",
             "until": "2026-12-07T18:00:00Z", "title": "HQ weekly digest", "body": "Reports: Ask review.",
             "asks": [], "reports": [{"title": "Ask review", "summary": "", "link": "https://a.example/r",
                                      "desk": {"label": "Product / s"}}]}]}))
        sec = self.section()
        self.assertTrue(sec.startswith('<details class="sec" id="digest" open>'))
        self.assertIn("Sent: Weekly (can wait), 2026-12-07 08:00", sec)
        self.assertIn('<a href="https://a.example/r"', sec)

    def test_a_digest_of_only_policy_lines_lists_and_counts_them(self):

        (self.hq / "data" / "digest.json").write_text(json.dumps({
            "next": {"daily": {"at": "2026-12-07T17:00-08:00", "empty": False, "text": "x", "asks": [],
                               "reports": [], "happened": [happened(), happened("P5", "Merged: #86", uid="m:/d:p5")]}},
            "due": [{"key": "digest-daily-2026-12-07-0800", "period": "daily", "slot": "2026-12-07T08:00-08:00",
                     "title": "HQ daily digest", "body": "What happened: P2 ×1.", "asks": [], "reports": [],
                     "happened": [happened(link="javascript:alert(1)")]}]}))
        sec = self.section()
        self.assertIn('Sent: Daily (blocking), 2026-12-07 08:00 <span class="count">1</span>', sec)
        self.assertIn('Next: Daily (blocking), 2026-12-07 17:00 <span class="count">1</span>', sec)
        self.assertNotIn("Nothing open", sec)
        self.assertIn("<b class=\"pol\">P2</b> Live: desk &lt;portal-flow&gt;, on hub-node", sec)
        self.assertIn('Product / planner', sec)
        self.assertNotIn("Merged: #86", sec)
        self.assertNotIn("javascript:", sec)
        self.assertIn('<a href="https://github.example/pr/85"', sec)



S4 = "/opt/demo/desks/product/planner"


def happened(policy="P2", line="Live: desk <portal-flow>, on hub-node; asked by 855ec8; checked by desk check ✓",
             uid=f"model-node:{S4}:20261207-150000-abc123", link="https://github.example/pr/85", sent=False):
    return {"uid": uid, "policy": policy, "kind": "live", "line": line, "link": link, "sent": sent,
            "added_at": "2026-12-07T15:00:00Z",
            "desk": {"machine": "model-node", "path": S4, "label": "Product / planner"}}


class WhatHappenedTests(Fixture):

    req, token = HttpTests.req, HttpTests.token
    setUp, tearDown = OwnerUxTests.setUp, OwnerUxTests.tearDown

    def post_to(self, path, fields, headers=None):

        body, ctype = multipart(fields)
        h = owner(Origin=ORIGIN, **{"Content-Type": ctype, "Sec-Fetch-Site": "same-origin"})
        h.update(headers or {})
        return self.req("POST", path, h, body)

    def write(self, *lines):
        (self.hq / "data" / "digest.json").write_text(json.dumps({"next": {}, "due": [], "happened": list(lines)}))

    def section(self, page):
        return re.search(r'<details class="sec" id="happened".*?</details></li></ul></details></details>', page,
                         re.S).group(0)

    def test_lines_show_per_desk_with_their_policy_escaped_above_the_asks(self):
        page = portal.render_page(self.cfg, itertools.repeat("TOKEN"),
                                  dict(view_of(self.hq, self.notes, portal.Answers(self.cfg)),
                                       digest=portal.read_digest(self.hq)), NOW)
        self.assertNotIn('id="happened"', page)
        self.write(happened(), happened("P4", "Tidied: closed 2 sessions (t1, t2); checked by idle",
                                        uid=f"model-node:{S4}:x2", sent=True),
                   happened("P5", "Merged: #86", uid="m:/d:p5"),
                   happened(link="javascript:alert(1)", uid=f"model-node:{S4}:x3"))
        page = portal.render_page(self.cfg, itertools.repeat("TOKEN"),
                                  dict(view_of(self.hq, self.notes, portal.Answers(self.cfg)),
                                       digest=portal.read_digest(self.hq)), NOW)
        sec = self.section(page)
        self.assertLess(page.index('id="happened"'), page.index('id="waiting"'))
        self.assertTrue(sec.startswith('<details class="sec" id="happened" open>'))
        self.assertIn('<span class="gsub">2 new</span><span class="count">3</span>', sec)
        self.assertEqual(sec.count("Product / planner <span"), 1)
        self.assertIn('<b class="pol">P2</b> Live: desk &lt;portal-flow&gt;, on hub-node', sec)
        self.assertIn('<b class="pol">P4</b> Tidied', sec)
        self.assertNotIn("P5", sec)
        self.assertNotIn("javascript:", sec)
        self.assertIn('<a href="https://github.example/pr/85"', sec)
        self.assertEqual(sec.count('action="/note"'), 3)
        self.assertIn(f'name="desk" value="model-node:{S4}"', sec)

    def test_a_reply_becomes_a_note_to_that_desk_quoting_the_line(self):
        self.write(happened())
        status, _, _ = self.post_to("/note", {"token": self.token(), "desk": f"model-node:{S4}",
                                              "re": f"model-node:{S4}:20261207-150000-abc123",
                                              "text": "Also on lab-node, please"})
        self.assertEqual(status, 303)
        text = next((self.hq / "INBOX").glob("*.md")).read_text()
        self.assertIn(f"for: Product / <b>planner</b> (model-node:{S4})\n", text)
        self.assertIn("Also on lab-node, please\n\n(Reply to the digest line P2 Live: desk <portal-flow>, on "
                      "hub-node; asked by 855ec8; checked by desk check ✓)", text)

    def test_the_reply_forms_maximum_length_fits_with_the_quote(self):
        self.write(happened(line="Live: " + "x" * 694))
        page = self.req("GET", "/", owner())[2].decode()
        limit = int(re.search(r'name="text" rows="2" maxlength="(\d+)" aria-label="Reply"',
                              self.section(page)).group(1))
        for char in ("y", "漢", "𠮷"):
            with self.subTest(char=char):
                before = set((self.hq / "INBOX").glob("*.md"))
                reply = char * limit
                status, _, _ = self.post_to("/note", {"token": self.token(), "desk": f"model-node:{S4}",
                                                      "re": f"model-node:{S4}:20261207-150000-abc123",
                                                      "text": reply})
                self.assertEqual(status, 303)
                note, = set((self.hq / "INBOX").glob("*.md")) - before
                self.assertIn(reply + "\n\n(Reply to the digest line P2 Live: " + "x" * 694 + ")", note.read_text())

    def test_a_reply_to_a_line_that_is_gone_or_another_desk_writes_nothing(self):
        self.write(happened())
        for fields in ({"re": "model-node:/x:gone", "desk": f"model-node:{S4}", "text": "x"},
                       {"re": f"model-node:{S4}:20261207-150000-abc123", "desk": "", "text": "x"},
                       {"re": f"model-node:{S4}:20261207-150000-abc123", "desk": f"model-node:{S4}", "text": "  "}):
            status, _, _ = self.post_to("/note", dict(fields, token=self.token()), {"Accept": "application/json"})
            self.assertEqual(status, 400, fields)
        self.assertEqual(list((self.hq / "INBOX").glob("*.md")), [])

    def test_the_page_script_turns_a_sent_reply_into_a_line_and_keeps_the_note_draft(self):
        js = self.req("GET", "/app.js", owner())[2].decode()
        self.assertIn("else if(act=='/note'&&!f.classList.contains('capture')){var sd=document.createElement('span')"
                      ";sd.className='poked';sd.textContent='Sent to the desk as a note'", js)
        self.assertIn("if(act=='/note'&&f.classList.contains('capture')){noteBack(f);", js)


class WaitNoTests(Fixture):

    req, token, post_to, page_text, item_text, answer_token = (
        HttpTests.req, HttpTests.token, HttpTests.post_to, HttpTests.page_text, HttpTests.item_text,
        HttpTests.answer_token)
    setUp, tearDown, ledger, fresh_ask = (OwnerUxTests.setUp, OwnerUxTests.tearDown, OwnerUxTests.ledger,
                                          OwnerUxTests.fresh_ask)
    JSON = {"Accept": "application/json"}

    def answered(self):
        a = self.fresh_ask()
        self.write_data("asks", [a])
        fields = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"],
                  "choice": "B", "text": ""}
        j = json.loads(self.post_to("/answer", fields, self.JSON)[2])
        wait = j["strip"].split('action="/retract"')[1].split('name="token" value="')[1].split('"')[0]
        return a, j, wait

    def age(self, aid, seconds):

        rec = self.portal.answers.by_id[aid]
        rec["at_ms"] = int((time.time() - seconds) * 1000)

    def test_undo_is_ten_seconds_and_fills_over_them(self):
        self.assertEqual(portal.read_undo_seconds(self.hq), 10)
        self.assertEqual(portal.read_undo_seconds(self.hq), desk.undo_seconds(self.hq))
        a, j, _ = self.answered()
        self.assertEqual(portal.UNDO_SECONDS, 10)
        self.assertTrue(9_000 <= j["undo_left_ms"] <= 10_000, j)
        self.assertIn('data-undo-ms="10000"', j["strip"])
        self.assertIn('<span class="sfill"></span>', j["strip"])
        self.assertNotIn("style=", j["strip"])
        self.assertIn('<span class="slabel">Undo</span>', j["strip"])
        self.assertIn('<button type="submit" class="secondary">Wait, no</button>', j["strip"])

        self.age(j["id"], 11)
        strip = portal.render_strip(self.portal.answers.by_id[j["id"]], None, "T", 0)
        self.assertIn('data-left-ms="0"', strip)
        self.assertNotIn("sundo", strip)
        self.assertIn('<form class="swait" method="post" action="/retract">', strip)

    def test_wait_no_inside_the_window_is_an_undo(self):
        a, j, wait = self.answered()
        status, _, body = self.post_to("/retract", {"token": wait, "answer": j["id"]}, self.JSON)
        r = json.loads(body)
        self.assertEqual((status, r["kind"], r["retract"]), (200, "undone", None))
        self.assertEqual([x["type"] for x in self.ledger()], ["answer", "undo"])

    def test_wait_no_records_a_retraction_that_desk_reads_and_the_ask_shows_restored(self):
        a, j, wait = self.answered()
        self.assertNotIn(qrow(a["id"]), self.page_text(), "answered: out of the list")
        self.age(j["id"], 20)
        status, _, body = self.post_to("/retract", {"token": wait, "answer": j["id"]}, self.JSON)
        r = json.loads(body)
        self.assertEqual((status, r["ok"], r["kind"], r["id"], r["ask"]), (200, True, "retracted", j["id"], a["id"]))
        rec = self.ledger()[-1]
        self.assertEqual((rec["type"], rec["id"], rec["answer"], rec["ask_id"], rec["by"]),
                         ("retract", r["retract"], j["id"], a["id"], OWNER))

        self.post_to("/retract", {"token": wait, "answer": j["id"]}, self.JSON)
        self.post_to("/retract", {"token": self.token(), "answer": j["id"]}, self.JSON)
        self.assertEqual([x["type"] for x in self.ledger()], ["answer", "retract"])

        log = self.cfg.state / "answers.jsonl"
        self.assertEqual(list(desk.read_portal_retractions(log)), [r["retract"]])
        self.assertEqual(desk.read_portal_retractions(log)[r["retract"]]["of"]["id"], j["id"])
        self.assertNotIn(j["id"], desk.read_portal_answers(log))
        self.assertEqual(desk.retract_payload(desk.read_portal_retractions(log)[r["retract"]])["kind"], "retract")

        page = self.page_text()
        self.assertNotIn(qrow(a["id"]), page)
        self.assertNotIn('class="rtag"', page)
        self.assertIn('data-state="retracting"', page)
        self.assertIn("Wait, no sent · restoring", page)

        self.write_data("answers", [{"id": r["retract"], "kind": "retract", "answer_id": j["id"], "state": "delivered",
                                     "restored": True, "detail": "restored; told"}])
        page = self.page_text()
        self.assertIn('data-state="restored"', page)
        self.assertIn(qrow(a["id"]), page)
        self.assertIn('<span class="rtag">Restored: you said Wait, no</span>', page)

        fields = {"token": self.answer_token(a["id"]), "ask": a["id"], "asked_at": a["asked_at"], "choice": "A"}
        j2 = json.loads(self.post_to("/answer", fields, self.JSON)[2])
        self.assertEqual((j2["ok"], j2["again"]), (True, False))
        self.assertEqual(desk.read_portal_answers(log)[j2["id"]]["answer"], "A: yes")

    def test_a_retraction_desk_could_not_apply_keeps_the_ask_out(self):
        a, j, wait = self.answered()
        self.age(j["id"], 20)
        r = json.loads(self.post_to("/retract", {"token": wait, "answer": j["id"]}, self.JSON)[2])
        self.write_data("answers", [{"id": r["retract"], "kind": "retract", "answer_id": j["id"], "state": "not_applied",
                                     "detail": "the ask was closed by hand"}])
        page = self.page_text()
        self.assertIn('data-state="not_restored"', page)
        self.assertIn("Wait, no sent · not restored", page)
        self.assertNotIn(qrow(a["id"]), page)

    def test_wait_no_without_script_and_refusals(self):
        a, j, wait = self.answered()
        self.age(j["id"], 20)
        status, headers, _ = self.post_to("/retract", {"token": wait, "answer": j["id"]})
        self.assertEqual((status, headers["Location"]), (303, f"/?retracted={j['id']}"))
        self.assertIn("<strong>Wait, no:</strong> Pick &lt;one&gt;: sent. The desk is told to stop and restore it.",
                      self.page_text(headers["Location"]))
        self.assertEqual(self.post_to("/retract", {"token": self.token(), "answer": "b" * 24}, self.JSON)[0], 409)
        self.assertEqual(self.post_to("/retract", {"answer": j["id"]}, self.JSON)[0], 403)
        h = owner(Origin="https://evil.example", **{"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(self.req("POST", "/retract", h, urlencode({"token": self.token(), "answer": j["id"]}).encode())[0],
                         403)
        self.assertEqual([x["type"] for x in self.ledger()], ["answer", "retract"])
