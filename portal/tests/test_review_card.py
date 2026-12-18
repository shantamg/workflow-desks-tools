# Review source
'test review card'
import json
import os
import re
import threading
import time
import unittest
from unittest import mock
from urllib.parse import urlencode

from test_portal import CFG, IPHONE, MAC, ORIGIN, Fixture, UnixConnection, desk, owner, portal

def example_review():
    items = []
    for ident, kind, at in [
        ("D1", "decision", "0:02:05"), ("A2", "action", "0:03:00"),
        ("T3", "discussion", "0:04:00"), ("D4", "decision", "0:04:25"),
        ("P5", "plan", "0:05:00"), ("X6", "other_desk", "0:06:00"),
        ("R7", "publish_request", "0:07:00"), ("Q8", "question", "0:08:00"),
        ("I9", "idea", "0:08:20"),
    ]:
        speaker = "Ben Example" if ident in ("Q8", "I9") else "Ada Fictional"
        items.append(dict(id=ident, kind=kind, at=at, until=at, lines=[len(items)+1]*2, text="Example " + ident,
                          speaker=speaker, quote="Discuss " + ident, context=[], acts="Reviewer",
                          propose=desk.REVIEW_PROPOSE[kind][0], effects={}, why="Discussed today.",
                          origin="draft", check={"result": "confirmed"}))
    items[0].update(text="From January every Saturday shift has two people, never one.",
                    quote="Agreed, two per Saturday from January.",
                    context=["[0:02:05] Ada Fictional: Agreed, two per Saturday from January."],
                    why="Ben proposed it at 0:01:30 and Ada agreed.",
                    effects={"confirm": "Pantry's lead records it in DECISIONS.tsv.",
                             "wrong": "Nothing starts; it is recorded as wrong."})
    items[1].update(owner="Cal Sample", desk="person:Cal Sample", propose="someone-else",
                    text="Cal builds the January rota in the shared sheet by 15 December.",
                    check=dict(result="restated", text="Cal builds the January rota in the shared sheet by the 15th (the month was not said)."),
                    reconcile=dict(result="second"))
    items[5].update(agent=True, desk="scheduling", acts="Scheduling",
                    effects={"send": "Scheduling will book the repair firm's visit to the cold room."})
    items[-1].update(origin="check")
    sections = [dict(at="0:00:04", until="0:01:00", topic="Agenda", items=[], none="The agenda, and a phone call.")]
    for start, title, subset in [(1, "Volunteer rota", items[:2]), (4, "Cold room", items[2:6]), (7, "Website notice", items[6:])]:
        sections.append(dict(at=f"0:0{start}:00", until=subset[-1]["until"], topic=title,
                             items=[item["id"] for item in subset]))
    return dict(items=items, coverage=sections, checked_none={"contradiction": dict(at="0:00:04", until="0:08:20")})


REVIEW = example_review()
KEY = "review-m-54496e2f64a4"
ASK_ID = f"hub-node:/opt/demo/desks/pantry:{KEY}"


def review_ask(state=None, rev=1, **items_changed):

    items = [desk.review_ask_item(dict(it, **items_changed.get(it["id"], {}))) for it in REVIEW["items"]]
    st = {it["id"]: {"state": "open", "choice": None, "text": None, "by": None, "answer_id": None,
                     "answered_at": None, "rev": rev, "replies": [], "routed": []} for it in items}
    for iid, extra in (state or {}).items():
        st[iid].update(extra)
    return {"id": ASK_ID, "key": KEY, "kind": "review", "options": [], "priority": 3,
            "desk": {"machine": "hub-node", "path": "/opt/demo/desks/pantry", "label": "Pantry / pantry"},
            "question": "Meeting review: 2026-12-03 m-54496e2f64a4\n\n9 items to decide one by one.",
            "asked_at": portal.iso(time.time() - 7200), "asked_by": {"label": "Pantry / pantry (hub-node/t2)"},
            "review": {"meeting": "m-54496e2f64a4", "date": "2026-12-03", "rev": rev, "total": len(items),
                       "open": sum(s["state"] == "open" for s in st.values()),
                       "counts": {"items": 9, "quotes": 9, "quotes_found": 9, "lines": 16}, "items": items,
                       "state": st, "sections": [{k: s.get(k) for k in ("at", "until", "topic", "items", "none")}
                                                 for s in REVIEW["coverage"]],
                       "checked_none": REVIEW["checked_none"],
                       "participants": ["Ada Fictional", "Ben Example", "Cal Sample"]}}


def plain_ask(key, q):
    return {"id": f"hub-node:/opt/demo/desks/hq:{key}", "key": key, "question": q, "options": ["A: Yes", "B: No"],
            "priority": 2, "asked_at": portal.iso(time.time() - 60),
            "desk": {"machine": "hub-node", "path": "/opt/demo/desks/hq", "label": "HQ / Headquarters"}}


class Card(Fixture):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.ask = review_ask()
        self.write_data("asks", [self.ask, plain_ask("other", "Something else?")])
        self.url = f"/review/{portal.anchor(ASK_ID)}"

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def req(self, method, path, headers=None, body=None):
        conn = UnixConnection(self.sock)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def get(self, path=None):
        status, _, body = self.req("GET", path or self.url, owner(IPHONE))
        self.assertEqual(status, 200, body[:300])
        return body.decode()

    def item_html(self, page, iid):
        m = re.search(rf'<li class="[^"]*" id="i[0-9a-f]+" data-item="{iid}".*?</li>', page, re.S)
        self.assertIsNotNone(m, iid)
        return m.group(0)

    def tap(self, iid, choice, text="", rev=1, page=None, json_reply=True, back=None):
        page = page or self.get()
        form = self.item_html(page, iid)
        token = form.split('name="token" value="')[1].split('"')[0]
        h = owner(IPHONE, Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                            "Sec-Fetch-Site": "same-origin"})
        if json_reply:
            h["Accept"] = "application/json"
        body = urlencode({"token": token, "ask": ASK_ID, "asked_at": self.ask["asked_at"], "item": iid,
                          "review_rev": rev, "choice": choice, "text": text, **({"back": back} if back else {})}).encode()
        status, headers, data = self.req("POST", "/answer", h, body)
        return status, (json.loads(data) if json_reply else headers)

    def strip_form(self, page, iid, action):
        li = self.item_html(page, iid)
        form = li.split(f'action="{action}"')[1]
        return form.split('name="token" value="')[1].split('"')[0], form.split('name="answer" value="')[1].split('"')[0]

    def post(self, path, token, answer):
        h = owner(IPHONE, Origin=ORIGIN, Accept="application/json",
                  **{"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"})
        status, _, data = self.req("POST", path, h, urlencode({"token": token, "answer": answer}).encode())
        return status, json.loads(data)

    def lines(self):
        f = self.cfg.state / "answers.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []


class MeetingsGroup(Card):
    def test_filed_review_headings_in_the_queue_card_and_document(self):
        numbered_name = "m" * 60 + "-100"
        for style, title in (
            ("legacy", "Meeting Dec 3: pantry crew"),
            ("ref", "Meeting Dec 3 · m-54496e2f64a4"),
            ("new", "Meeting Dec 3: pantry crew"),
            ("numbered", f"Meeting Dec 3: {numbered_name.replace('-', ' ')}"),
        ):
            with self.subTest(style=style):
                ask = review_ask()
                review = ask["review"]
                mid = "2026-12-03/" + (numbered_name if style == "numbered" else "pantry-crew")
                if style != "ref":
                    ask["question"] = desk.folder_review_question(mid, review["items"], review["counts"])
                if style == "legacy":
                    review["meeting"] = mid
                    review.pop("date")
                    key = desk.legacy_meeting_key("review-", mid)
                    ask.update(id=f"hub-node:/opt/demo/desks/pantry:{key}", key=key)
                if style == "numbered":
                    review["meeting"] = desk.meeting_ref(mid)
                    key = desk.review_ask_key(mid)
                    ask.update(id=f"hub-node:/opt/demo/desks/pantry:{key}", key=key)
                self.write_data("asks", [ask])

                card_url = f"/review/{portal.anchor(ask['id'])}"
                group = self.get("/").split('id="gm"', 1)[1].split("</details>", 1)[0]
                self.assertIn(f'href="{card_url}"', group)
                self.assertIn(f'href="/item/{portal.item_id(ask["id"])}"', group)
                self.assertIn(f'<span class="title">{title}</span>', group)
                self.assertIn(f'<h1>{title}</h1>', self.get(card_url))
                self.assertIn(f'<h1>{title}: the whole review</h1>', self.get(card_url + "/doc"))
                self.assertEqual(portal.flow.ask_title(ask), "Meeting review of 2026-12-03")

    def test_upcoming_commitments_surface_on_queue_the_evening_before(self):
        now = portal.iso_ts("2026-12-09T02:00:00Z")
        mid = "2026-12-08/observatory-prep"
        commitments = [
            ("I’ll pack the spare lens by tomorrow at 8:30 AM Pacific.",
             {"due_date": "2026-12-09", "time": "08:30", "timezone": "America/Tijuana",
              "certainty": "firm", "owner_attention": True}),
            ("I’ll check the dome tomorrow, tentatively at 10 AM Pacific.",
             {"event_date": "2026-12-09", "time": "10:00", "timezone": "America/Tijuana",
              "certainty": "tentative", "owner_attention": True}),
            ("I’ll write up the maintenance notes.", {}),
            ("I’ll close the dome tomorrow morning.", {"event_date": "2026-12-09"}),
        ]
        people = ["Rina Example", "Rina Example", "Rina Example", "Rina Sample"]
        stamps = [f"0:00:{i:02d}" for i in range(len(commitments))]
        lines = [f"[{stamp}] {name}: {words}" for stamp, name, (words, _) in zip(stamps, people, commitments)]
        items = [dict(id=f"A{i}", kind="action", lines=[i, i], at=stamp, until=stamp, speaker=name, owner=name,
                      text=words, quote=words, context=lines, desk="this", due=schedule.get("due_date"),
                      propose="do", why="Agreed to do it.", origin="draft", check={"result": "ok"}, **schedule)
                 for i, (stamp, name, (words, schedule)) in enumerate(zip(stamps, people, commitments), 1)]
        span = {"at": stamps[0], "until": stamps[-1], "lines": [1, len(lines)]}
        review = {"meeting": mid, "transcript": "transcript.named.txt", "transcript_sha256": "fixture",
                  "items": items, "coverage": [dict(span, topic="Observatory prep", items=[it["id"] for it in items])],
                  "checked_none": {kind: span for kind in desk.REVIEW_KINDS.values() if kind != "action"}}
        transcript = desk.Transcript("\n".join(lines))
        problems, _ = desk.review_problems(review, mid, "transcript.named.txt", "fixture", transcript)
        self.assertEqual(problems, [])
        self.ask.update(asked_at=portal.iso(now - 60))
        self.ask["review"].update(review, items=[desk.review_ask_item(it) for it in items],
                                  state={it["id"]: {"state": "open", "rev": 1} for it in items})
        urgent = dict(plain_ask("urgent", "Unrelated urgent request"), priority=1, asked_at=portal.iso(now - 60))
        earlier = dict(plain_ask("earlier", "Earlier deadline"), needed_by="2026-12-09T15:00:00Z",
                       asked_at=portal.iso(now - 60))
        self.write_data("asks", [urgent, self.ask, earlier])
        with mock.patch.object(portal.time, "time", return_value=now):
            page = self.get("/")
            section = page.split('id="needed-by"', 1)[1].split("</section>", 1)[0]
            self.assertLess(section.index("Earlier deadline"), section.index("pack the spare lens"))
            self.assertLess(section.index("pack the spare lens"), section.index("check the dome"))
            self.assertIn('class="commitment-time">Due 2026-12-09 08:30 America/Tijuana</strong>', section)
            self.assertIn('class="commitment-time">Tentative · Event 2026-12-09 10:00 America/Tijuana</strong>', section)
            self.assertLess(section.index("Due 2026-12-09"), section.index('class="title">I’ll pack the spare lens'))
            self.assertLess(section.index("Tentative · Event 2026-12-09"), section.index('class="title">I’ll check the dome'))
            self.assertNotIn("maintenance notes", section)
            self.assertNotIn("close the dome", section)
            self.assertLess(page.index("pack the spare lens"), page.index('id="urgent"'))
            target = portal.review_anchor(self.ask, "A1")
            self.assertIn(f'href="{self.url}#{target}"', section)
            card = self.get()
            self.assertIn(f'id="{target}"', self.item_html(card, "A1"))
            self.assertIn("write up the maintenance notes", self.item_html(card, "A3"))
            status, _ = self.tap("A1", "done-already", page=card)
            self.assertEqual(status, 200)
            updated = self.get("/").split('id="needed-by"', 1)[1].split("</section>", 1)[0]
            self.assertNotIn("pack the spare lens", updated)
            self.assertIn("check the dome", updated)
        with mock.patch.object(portal.time, "time", return_value=portal.iso_ts("2026-12-09T18:00:00Z")):
            self.assertNotIn('id="needed-by"', self.get("/"))

    def test_kind_disagreement_is_shown_on_the_kept_item(self):
        item = REVIEW["items"][0]
        iid = item["id"]
        check = {"result": "ok", "kind_disputes": [
            {"kind": "idea", "lines": item["lines"], "text": "Try a rotating pantry schedule."}]}
        ask = review_ask(**{iid: {"check": check, "reconcile": {"result": "disputed"}}})
        self.write_data("asks", [ask])
        page = self.get()
        card = self.item_html(page, iid)
        self.assertIn("Kind disagreement (Decision / Idea)", card)
        self.assertIn("Try a rotating pantry schedule.", card)
        self.assertEqual(len(re.findall(r'<li class="ritem"[^>]* data-item=', page)), len(REVIEW["items"]))

    def test_a_folded_duplicate_is_shown_on_the_kept_item(self):
        item = REVIEW["items"][0]
        iid = item["id"]
        rec = {"result": "first", "fold": [{"id": "D9", "why": "the same choice, said again"}],
               "folded": [{"id": "D9", "kind": item["kind"], "lines": item["lines"],
                           "text": "North wall it is.", "why": "the same choice, said again"}]}
        self.write_data("asks", [review_ask(**{iid: {"reconcile": rec}})])
        card = self.item_html(self.get(), iid)
        self.assertIn("Folded in D9 (same work: the same choice, said again). North wall it is.", card)

    def test_a_review_is_one_row_in_meetings_and_stays_after_taps(self):
        page = self.get("/")
        group = page.split('id="gm"')[1].split("</details>")[0]
        self.assertIn("Meetings</span><span class=\"count\">1</span>", group)
        self.assertIn("9 items undecided", group)
        self.assertIn(f'class="mlink" href="{self.url}"', group)
        ref = portal.item_id(ASK_ID)
        self.assertIn(f'href="/item/{ref}" data-sheet="ask={ref}"', group)
        self.assertIn("Meeting Dec 3 · m-54496e2f64a4", group)
        self.assertIn("9 of 9 undecided · Pantry · 2 h ago", group)
        self.assertLess(page.index('id="gm"'), page.index('class="grp topic"'), "Meetings comes first")
        self.assertIn('<h2>Waiting on you <span class="count">2</span>', page, "a meeting is one decision")
        self.tap("D1", "confirm")
        page = self.get("/")
        self.assertIn("8 of 9 undecided", page, "a tap counts at once, before desk reports it")
        self.assertIn('id="gm"', page, "a tap on one item never hides the meeting")


class InTheDialog(Card):


    def dialog(self):
        status, _, body = self.req("GET", f"/item/{portal.item_id(ASK_ID)}?frag=1",
                                   owner(IPHONE, **{"Sec-Fetch-Site": "same-origin"}))
        self.assertEqual(status, 200, body[:300])
        return body.decode()

    def test_the_dialog_opens_the_next_undecided_item_with_its_own_buttons(self):
        d = self.dialog()
        self.assertEqual(d.count('class="ritem"'), 1, "one item, not the whole card")
        li = self.item_html(d, "D1")
        self.assertIn('action="/answer"', li)
        self.assertIn('name="item" value="D1"', li)
        self.assertIn('name="review_rev" value="1"', li)
        self.assertIn('value="confirm"', li)
        self.assertIn("<b>0 of 9 decided</b>", d)
        self.assertIn(f'href="{self.url}"', d)
        self.assertIn(f'href="{self.url}/doc"', d)
        self.assertNotIn("Open the meeting review", d)

    def test_a_tap_in_the_dialog_shows_its_receipt_with_undo_then_the_next_item(self):
        status, j = self.tap("D1", "confirm", page=self.dialog())
        self.assertEqual((status, j["ok"]), (200, True))
        d = self.dialog()
        strip = self.item_html(d, "D1")
        self.assertIn('data-state="decided"', strip)
        self.assertIn('action="/undo"', strip)
        self.assertIn('name="item" value="A2"', self.item_html(d, "A2"))
        self.assertLess(d.index('data-item="A2"'), d.index('data-item="D1"'))
        self.assertIn("<b>1 of 9 decided</b>", d)
        self.assertEqual([l["item"] for l in self.lines()], ["D1"])

    def test_an_item_decided_in_the_dialog_keeps_wait_no_there_after_its_undo_window(self):
        with mock.patch.object(portal, "UNDO_SECONDS", 0):
            status, j = self.tap("D1", "confirm", page=self.dialog())
            self.assertEqual((status, j["ok"]), (200, True))
            d = self.dialog()
        strip = self.item_html(d, "D1")
        self.assertIn('action="/retract"', strip)
        self.assertIn("Wait, no", strip)
        self.assertNotIn('action="/undo"', strip)
        self.assertIn('name="back" value="item"', strip)
        self.assertIn('name="item" value="A2"', self.item_html(d, "A2"))

    def test_without_the_script_a_tap_on_the_item_page_comes_back_to_it(self):
        page_url = f"/item/{portal.item_id(ASK_ID)}"
        page = self.get(page_url)
        self.assertIn('name="back" value="item"', self.item_html(page, "D1"))
        status, headers = self.tap("D1", "confirm", page=page, json_reply=False, back="item")
        self.assertEqual((status, headers["Location"]), (303, page_url))
        page = self.get(page_url)
        strip = self.item_html(page, "D1")
        self.assertIn('data-state="decided"', strip)
        self.assertIn('name="back" value="item"', strip)
        self.assertIn('name="item" value="A2"', self.item_html(page, "A2"))
        token, answer = self.strip_form(page, "D1", "/undo")
        h = owner(IPHONE, Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                            "Sec-Fetch-Site": "same-origin"})
        status, headers, _ = self.req("POST", "/undo", h, urlencode({"token": token, "answer": answer,
                                                                     "back": "item"}).encode())
        self.assertEqual((status, headers["Location"]), (303, page_url))

        status, headers = self.tap("D1", "confirm", json_reply=False)
        self.assertTrue(headers["Location"].startswith(self.url), headers["Location"])

    def test_the_form_carries_the_current_revision(self):
        self.write_data("asks", [review_ask(rev=2)])
        self.assertIn('name="review_rev" value="2"', self.item_html(self.dialog(), "D1"))

    def test_all_decided_says_so_and_links_the_card(self):
        done = {it["id"]: {"state": "decided", "choice": "confirm", "answer_id": "x" * 24} for it in REVIEW["items"]}
        self.write_data("asks", [review_ask(state=done)])
        d = self.dialog()
        self.assertNotIn('class="ritem"', d)
        self.assertIn("All 9 items are decided.", d)
        self.assertIn(f'href="{self.url}"', d)


class TheCard(Card):
    def test_the_card_shows_progress_the_check_and_every_item_with_its_buttons(self):
        page = self.get()
        self.assertIn('href="/#waiting">‹ Waiting on you</a>', page)
        self.assertIn("<h1>Meeting Dec 3 · m-54496e2f64a4</h1>", page)
        self.assertIn("Pantry desk · 8 min · Ada Fictional, Ben Example, Cal Sample · filed 2 h ago", page)
        self.assertIn("<b>0 of 9 decided</b><span>9 left</span>", page)
        self.assertIn('<span class="rb b-checked">7 checked</span><span class="rb b-added">1 added by check</span>'
                      '<span class="rb b-corrected">1 corrected</span>', page)
        self.assertIn("Quotes found in the transcript: 9 of 9.", page)
        self.assertIn(">Undecided 9</a>", page)
        self.assertIn(">All 9</a>", page)
        self.assertNotIn('data-f="yours"', page, "no Yours without the owner's names in the config")
        self.assertEqual(re.findall(r'<span class="gname">([^<]+)</span>', page),
                         ["0:01 Volunteer rota", "0:04 Cold room", "0:07 Website notice", "Nothing found"])
        self.assertNotIn("Agenda", page, "a stretch with no items has no section")
        for it in self.ask["review"]["items"]:
            li = self.item_html(page, it["id"])
            shown = re.findall(r'name="choice" value="([a-z-]+)" class="ropt', li)
            self.assertEqual(shown, [c for c in it["choices"] if c not in ("reply", "answer")]
                             + ["not-action-item"], it["id"])
            self.assertIn(f'“{portal.e(it["quote"])}”', li)
        d1 = self.item_html(page, "D1")
        self.assertIn('value="confirm" class="ropt rec" data-decides>Confirm <span aria-hidden="true">★</span>', d1)
        self.assertIn("<b>Ada Fictional, 0:02:05</b>", d1)
        self.assertIn('<span class="cl own"><span class="cw">0:02:05</span> <span class="cw">Ada</span>', d1)
        self.assertIn("Recommended: <b>Confirm</b> (Ben proposed it at 0:01:30 and Ada agreed.)", d1)
        a2 = self.item_html(page, "A2")
        self.assertIn("Cal builds the January rota in the shared sheet by the 15th (the month was not said).", a2)
        self.assertIn("<s>Was: Cal builds the January rota in the shared sheet by 15 December.</s>", a2)
        self.assertIn("A2 Action · Cal Sample", a2)
        self.assertIn('class="rpick" hidden', a2, "Someone else opens a picker")
        x6 = self.item_html(page, "X6")
        self.assertIn('value="send" class="ropt rec ragent" data-decides>Scheduling will book the repair firm&#x27;s visit '
                      'to the cold room. <span aria-hidden="true">★</span>', x6)
        self.assertIn("X6 For another desk · scheduling<", x6)
        q8 = self.item_html(page, "Q8")
        self.assertIn('<summary>Answer…</summary>', q8)
        self.assertIn('value="answer" class="rsend" data-decides>Send answer</button>', q8)
        self.assertIn("Contradiction</b>: none. Checked 0:00:04 to 0:08:20 by both passes.", page)
        self.assertIn('<span class="rleft">9 left</span>', page)
        self.assertIn('data-next>Next undecided', page)

    def test_a_disputed_item_shows_both_readings_and_first_second_neither(self):
        self.ask = review_ask(A2={"reconcile": {"result": "disputed"}})
        self.write_data("asks", [self.ask])
        page = self.get()
        a2 = self.item_html(page, "A2")
        self.assertIn('<span class="rb b-disputed">disputed</span>', a2)
        self.assertIn('<p class="lbl">First reading</p><p>Cal builds the January rota in the shared sheet by 15 December.</p>', a2)
        self.assertIn('<p class="lbl">Second reading</p><p>Cal builds the January rota in the shared sheet by the 15th', a2)
        self.assertEqual(re.findall(r'value="([a-z-]+)" class="ropt', a2), ["first", "second", "neither", "done-already", "not-action-item"])
        self.assertIn('value="reply" class="rsend alt">Send reply only', a2)
        self.assertNotIn("rec", re.findall(r'class="ropt( rec)?"', a2))
        self.assertIn(">Disputed 1</a>", page)

    def test_copy_buttons_and_md_chips_as_on_every_question(self):
        self.ask = dict(review_ask(A2={"reconcile": {"result": "disputed"}}),
                        files=[{"name": "Pantry floor plan.md", "file": "f" * 24 + "-1.md", "type": "md"}])
        self.write_data("asks", [self.ask])
        page = self.get()
        head = page.split('<section class="card rprogress">')[0]
        self.assertIn('aria-label="Copy question"', head)
        self.assertIn(f'href="/doc/{"f" * 24}-1.md"', head)
        self.assertIn("Pantry floor plan.md", head)
        d1 = self.item_html(page, "D1")
        copied = portal.html.unescape(d1.split('data-copy="')[1].split('"')[0])
        self.assertEqual(copied, "D1 Decision\n\nFrom January every Saturday shift has two people, never one.\n\n"
                                 "Ada Fictional, 0:02:05: “Agreed, two per Saturday from January.”\n\n"
                                 "Recommended: Confirm (Ben proposed it at 0:01:30 and Ada agreed.)")
        a2 = portal.html.unescape(self.item_html(page, "A2").split('data-copy="')[1].split('"')[0])
        self.assertIn("First reading: Cal builds the January rota in the shared sheet by 15 December.", a2)
        self.assertNotIn("Recommended", a2)

    def test_item_words_are_escaped(self):
        self.ask = review_ask(D1={"text": "Use <b>bold</b> & co", "quote": "Agreed, two per Saturday from January."})
        self.write_data("asks", [self.ask])
        page = self.get()
        self.assertIn("Use &lt;b&gt;bold&lt;/b&gt; &amp; co", page)
        self.assertNotIn("<b>bold</b>", page)

    def test_the_whole_document_and_a_review_that_is_not_open(self):
        doc = self.get(self.url + "/doc")
        self.assertIn("the whole review</h1>", doc)
        for it in REVIEW["items"]:
            self.assertIn(f'{it["id"]} ', doc)
        self.assertIn("No items: The agenda, and a phone call.", doc)
        status, _, body = self.req("GET", "/review/a0000000000", owner(IPHONE))
        self.assertEqual(status, 404)
        self.assertIn("That meeting review is not open", body.decode())
        self.assertEqual(self.req("GET", self.url + "/x", owner(IPHONE))[0], 404)
        self.assertEqual(self.req("GET", self.url, owner("192.0.2.4"))[0], 403)

    def test_yours_from_the_configured_names(self):
        self.cfg.owner_names = ["Ben"]
        portal.Handler.portal.cfg.owner_names = ["Ben"]
        page = self.get()
        self.assertIn('data-f="yours"', page)
        yours = re.findall(r'data-item="([A-Z]\d)"[^>]*data-yours', page)
        self.assertEqual(sorted(yours), ["I9", "Q8"], "Ben speaks Q8 and I9")


class AFailedRead(Card):
    def test_a_failed_read_of_hqs_data_never_blanks_or_reverts_the_card(self):

        decided = {"D1": {"state": "decided", "choice": "confirm", "answer_id": "e" * 24}}
        self.write_data("asks", [review_ask(decided), plain_ask("other", "Something else?")])
        self.write_data("answers", [{"id": "f" * 24, "state": "delivering"}])
        self.assertIn("<b>1 of 9 decided</b>", self.get())
        self.assertEqual(set(portal.read_delivery(self.hq)), {"f" * 24})
        asks, answers = self.hq / "data" / "asks.json", self.hq / "data" / "answers.json"
        for broken in ("{torn", "[]", None):
            with self.subTest(broken=broken):
                for f in (asks, answers):
                    if broken is None:
                        f.unlink()
                    else:
                        f.write_text(broken)
                self.assertIn("<b>1 of 9 decided</b>", self.get(), "the card as last read")
                self.assertEqual(set(portal.read_delivery(self.hq)), {"f" * 24})
                self.assertEqual([a["key"] for a in portal.read_asks(self.hq)[0]], [KEY, "other"])
        self.write_data("asks", [review_ask(), plain_ask("other", "Something else?")])
        self.assertIn("<b>0 of 9 decided</b>", self.get(), "the next good read is shown")


class Taps(Card):
    def test_a_reposted_item_accepts_a_fresh_tap_even_if_the_old_one_was_refused(self):
        self.assertEqual(self.tap("D1", "confirm")[0], 200)
        old = self.lines()[0]
        self.ask = review_ask(rev=2)
        self.ask["asked_at"] = "2026-12-04T12:00:00Z"
        self.write_data("asks", [self.ask])
        self.assertIn('data-state="open"', self.item_html(self.get(), "D1"))
        self.write_data("answers", [{"id": old["id"], "state": "not_applied", "detail": "old review"}])
        self.assertIn('data-state="open"', self.item_html(self.get(), "D1"))
        self.assertEqual(self.tap("D1", "wrong", rev=2)[0], 200)
        self.assertEqual([(r["review_rev"], r["choice"]) for r in self.lines()], [(1, "confirm"), (2, "wrong")])

    def test_an_unchanged_item_keeps_a_pending_tap_across_an_ordinary_revision(self):
        self.assertEqual(self.tap("D1", "confirm")[0], 200)
        self.ask = review_ask(state={"D1": {"rev": 1}}, rev=2)
        self.write_data("asks", [self.ask])
        self.assertIn("<b>1 of 9 decided</b>", self.get())
        self.assertIsNotNone(portal.Handler.portal.answers.live_for(ASK_ID, "D1", self.ask))

    def test_a_tap_is_one_answer_line_with_its_item_and_the_item_folds(self):
        status, j = self.tap("A2", "someone-else", "desk: Scheduling / scheduling")
        self.assertEqual((status, j["ok"], j["kind"], j["item"]), (200, True, "answered", "A2"))
        [rec] = self.lines()
        self.assertEqual({k: rec[k] for k in ("type", "ask_id", "key", "item", "choice", "text", "review_rev", "answer")},
                         {"type": "answer", "ask_id": ASK_ID, "key": KEY, "item": "A2", "choice": "someone-else",
                          "text": "desk: Scheduling / scheduling", "review_rev": 1,
                          "answer": "A2: someone-else: desk: Scheduling / scheduling"})
        self.assertEqual(rec["by"], CFG["viewers"][0])

        pay = desk.delivery_payload(dict(rec, ask_id=ASK_ID))
        self.assertEqual((pay["item"], pay["review_rev"], pay["choice"]), ("A2", 1, "someone-else"))
        page = self.get()
        li = self.item_html(page, "A2")
        self.assertIn('class="strip rstrip just"', li)
        self.assertIn('<span class="sstate">Someone else: Scheduling / scheduling</span>', li)
        self.assertIn('action="/undo"', li)
        self.assertIn('class="swait" method="post" action="/retract" hidden', li)
        self.assertIn("<b>1 of 9 decided</b><span>8 left</span>", page)

    def test_a_tap_on_an_item_id_that_is_not_one_is_refused_before_the_log(self):

        page = self.get()
        token = self.item_html(page, "A2").split('name="token" value="')[1].split('"')[0]
        bad = "QZV-BAD-ID"
        ask = review_ask()
        for it in ask["review"]["items"]:
            if it["id"] == "A2":
                it["id"] = bad
        ask["review"]["state"][bad] = ask["review"]["state"].pop("A2")
        self.write_data("asks", [ask, plain_ask("other", "Something else?")])
        h = owner(IPHONE, Origin=ORIGIN, Accept="application/json",
                  **{"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"})
        body = urlencode({"token": token, "ask": ASK_ID, "asked_at": ask["asked_at"], "item": bad, "review_rev": 1,
                          "choice": "not-action-item", "text": ""}).encode()
        status, _, data = self.req("POST", "/answer", h, body)
        self.assertNotEqual(status, 200, data[:300])
        self.assertEqual(self.lines(), [])
        self.assertNotIn("qzv", data.decode().casefold())

    def test_dismissal_needs_no_text_and_has_an_undo_receipt(self):
        status, result = self.tap("A2", "not-action-item")
        self.assertEqual((status, result["ok"], result["item"]), (200, True, "A2"))
        page = self.get()
        row = self.item_html(page, "A2")
        self.assertIn("Moved to meeting notes", row)
        self.assertIn('action="/undo"', row)
        self.assertIn("<span>8 left</span>", page)
        doc = self.get(self.url + "/doc")
        self.assertIn("<h2>Meeting notes</h2>", doc)
        self.assertNotIn('class="rkind">A2 ', doc)
        item = next(it for it in self.ask["review"]["items"] if it["id"] == "A2")
        self.assertIn(portal.e(portal.review_headline(item)[0]), doc)

    def test_a_second_deciding_tap_returns_the_first_and_other_items_take_their_own(self):
        page = self.get()
        self.tap("D1", "confirm", page=page)
        status, j = self.tap("D1", "wrong", page=page)
        self.assertEqual((status, j["again"]), (200, True))
        self.tap("D4", "wrong", page=page)
        self.assertEqual([(r["item"], r["choice"]) for r in self.lines()], [("D1", "confirm"), ("D4", "wrong")])

    def test_refusals_write_nothing(self):
        for iid, choice, text, rev, why in [("D1", "do", "", 1, "not offered"), ("Q8", "answer", "", 1, "Type your answer"),
                                            ("A2", "reply", " ", 1, "Type your reply"), ("D1", "confirm", "", 2, "changed"),
                                            ("Z9", "confirm", "", 1, "not in this review")]:
            page = self.get()
            if iid == "Z9":
                page = page.replace('data-item="D1"', 'data-item="Z9"')
            status, j = self.tap(iid, choice, text, rev, page=page)
            self.assertIn(status, (400, 409), iid)
            self.assertIn(why, j["error"], iid)
        self.assertEqual(self.lines(), [])

    def test_a_reply_alone_decides_only_a_question(self):
        self.tap("A2", "reply", "Ask Cal first")
        self.tap("Q8", "answer", "Ben does")
        page = self.get()
        a2 = self.item_html(page, "A2")
        self.assertIn('data-state="open"', a2)
        self.assertIn("Your reply: Ask Cal first", a2)
        self.assertIn('data-state="decided"', self.item_html(page, "Q8"))
        self.tap("A2", "do", page=page)
        self.assertIn('data-state="decided"', self.item_html(self.get(), "A2"), "a reply never blocks the decision")

    def test_mark_done_after_an_existing_reply_leaves_ask_and_can_be_undone(self):
        action = next(it for it in self.ask["review"]["items"] if it["id"] == "A2")
        action["choices"].remove("done-already")
        self.ask["review"]["items"] = [action]
        self.ask["review"]["state"]["A2"]["replies"] = [
            {"answer_id": "old-reply", "choice": "reply", "text": "The schedule changed. It has been done and filed."},
        ]
        self.write_data("asks", [self.ask])
        self.assertIn(">Mark done</button>", self.item_html(self.get(), "A2"))
        status, result = self.tap("A2", "done-already")
        self.assertEqual(status, 200)
        self.assertIn('data-state="decided"', result["review_row"])
        self.assertIn("Your reply: The schedule changed. It has been done and filed.", result["review_row"])
        self.assertNotIn(f'href="{self.url}"', self.get("/"))
        token, answer = self.strip_form(result["review_row"], "A2", "/undo")
        status, restored = self.post("/undo", token, answer)
        self.assertEqual(status, 200)
        self.assertIn(">Mark done</button>", restored["review_row"])

    def test_a_reply_sent_before_the_decision_stays_on_the_decided_item(self):
        self.tap("P5", "reply", "Check the fridge log first")
        self.tap("P5", "confirm")
        li = self.item_html(self.get(), "P5")
        self.assertIn('data-state="decided"', li)
        self.assertIn("Your reply: Check the fridge log first", li)
        self.ask = review_ask({"P5": {"state": "decided", "choice": "confirm",
                                      "answer_id": [r for r in self.lines() if r["choice"] == "confirm"][0]["id"]}})
        self.write_data("asks", [self.ask])
        self.assertIn("Your reply: Check the fridge log first", self.item_html(self.get(), "P5"),
                      "still there once desk reports the item decided")

    def test_an_answer_without_an_item_is_refused_on_a_review(self):
        page = self.get()
        token = self.item_html(page, "D1").split('name="token" value="')[1].split('"')[0]
        h = owner(IPHONE, Origin=ORIGIN, Accept="application/json",
                  **{"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"})
        body = urlencode({"token": token, "ask": ASK_ID, "asked_at": self.ask["asked_at"], "text": "Looks right"})
        status, _, data = self.req("POST", "/answer", h, body.encode())
        self.assertEqual(status, 409)
        self.assertIn("meeting review", json.loads(data)["error"])
        self.assertEqual(self.lines(), [])
        self.assertIn('id="gm"', self.get("/"))

    def test_a_stray_whole_ask_line_never_hides_the_meeting(self):

        aid = "a" * 24
        stray = {"type": "answer", "id": aid, "ask_id": ASK_ID, "key": KEY, "asked_at": self.ask["asked_at"],
                 "question": self.ask["question"], "choice": None, "text": "Looks right", "answer": "Looks right",
                 "at": portal.iso(time.time() - 3600), "at_ms": int((time.time() - 3600) * 1000),
                 "by": CFG["viewers"][0], "device": "192.0.2.2"}
        (self.cfg.state / "answers.jsonl").write_text(json.dumps(stray) + "\n")
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()
        os.unlink(self.sock)
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.assertIn(aid, portal.Handler.portal.answers.by_id)
        page = self.get("/")
        self.assertIn('id="gm"', page)
        self.assertIn('<h2>Waiting on you <span class="count">2</span>', page)
        self.write_data("answers", [{"id": aid, "state": "delivered", "detail": "a note on the whole review"}])
        page = self.get("/")
        self.assertIn('id="gm"', page, "nor after desk delivered it")
        self.assertIn("9 of 9 undecided", page)

    def strip_reply(self, page, iid, text):

        li = self.item_html(page, iid)
        self.assertIn('data-state="decided"', li)
        form = li.split('<form class="ranswer"')[1].split("</form>")[0]
        self.assertIn('name="choice" value="reply"', form)
        field = lambda n: form.split(f'name="{n}" value="')[1].split('"')[0]
        h = owner(IPHONE, Origin=ORIGIN, Accept="application/json",
                  **{"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Site": "same-origin"})
        body = urlencode({"token": field("token"), "ask": field("ask"), "asked_at": field("asked_at"),
                          "item": field("item"), "review_rev": field("review_rev"), "choice": "reply", "text": text})
        status, _, data = self.req("POST", "/answer", h, body.encode())
        return status, json.loads(data)

    def test_a_decided_item_offers_reply_and_the_reply_is_kept_without_deciding(self):
        self.tap("Q8", "answer", "Ben does")
        status, j = self.strip_reply(self.get(), "Q8", "Cal covers Thursday")
        self.assertEqual((status, j["ok"], j["again"]), (200, True, False))
        first, reply = self.lines()
        self.assertEqual((reply["item"], reply["choice"], reply["text"], reply["decides"]),
                         ("Q8", "reply", "Cal covers Thursday", False))
        self.assertNotIn("decides", first)
        li = self.item_html(self.get(), "Q8")
        self.assertIn('data-state="decided"', li)
        self.assertIn('<span class="sstate">Answered</span>', li)
        self.assertIn("Your words</p><p class=\"prose\">Ben does", li, "the answer stands")
        self.assertIn("Your reply: Cal covers Thursday", li)

    def test_a_reply_on_an_item_desk_has_decided_is_kept_from_a_stale_page(self):
        stale = self.get()
        self.ask = review_ask({"T3": {"state": "decided", "choice": "reply", "text": "Get the seal checked",
                                      "answer_id": "f" * 24},
                               "Q8": {"state": "routed", "choice": "answer", "text": "Ben does",
                                      "answer_id": "e" * 24, "routed": ["^k3fa"]}})
        self.write_data("asks", [self.ask])
        for iid, words in (("T3", "The landlord sends someone Tuesdays"), ("Q8", "Cal covers Thursday")):
            status, j = self.tap(iid, "reply" if iid == "T3" else "answer", words, page=stale)
            if iid == "Q8":
                self.assertEqual(status, 409, "a second answer is a second decision: Wait, no first")
                self.assertIn("already decided", j["error"])
                status, j = self.tap(iid, "reply", words, page=stale)
            self.assertEqual((status, j["again"]), (200, False), iid)
        self.assertEqual([(r["item"], r["choice"], r["text"], r.get("decides")) for r in self.lines()],
                         [("T3", "reply", "The landlord sends someone Tuesdays", False),
                          ("Q8", "reply", "Cal covers Thursday", False)])
        page = self.get()
        self.assertIn("Your reply: The landlord sends someone Tuesdays", self.item_html(page, "T3"))
        self.assertIn('<span class="sstate">Answered → ^k3fa</span>', self.item_html(page, "Q8"))

    def test_a_stale_page_never_gets_a_false_answered(self):
        stale = self.get()
        self.tap("T3", "reply", "Get the seal checked")
        self.tap("D1", "confirm")
        status, j = self.tap("T3", "reply", "The landlord sends someone Tuesdays", page=stale)
        self.assertEqual((status, j["again"]), (200, False), "his words are written, never swallowed")
        status, j = self.tap("D1", "wrong", "Ada did not agree", page=stale)
        self.assertEqual(status, 409, "not the other tap's Answered")
        self.assertIn("already decided. Tap Wait, no on it first", j["error"])
        self.assertEqual([(r["item"], r["choice"], r.get("decides")) for r in self.lines()],
                         [("T3", "reply", None), ("D1", "confirm", None), ("T3", "reply", False)])
        li = self.item_html(self.get(), "T3")
        self.assertIn("Your words</p><p class=\"prose\">Get the seal checked", li)
        self.assertIn("Your reply: The landlord sends someone Tuesdays", li)

    def test_a_reply_never_takes_the_place_of_a_decision_taken_back(self):
        with mock.patch.object(portal, "UNDO_SECONDS", 0):
            self.tap("T3", "reply", "Get the seal checked")
            self.strip_reply(self.get(), "T3", "The landlord sends someone Tuesdays")
            token, aid = self.strip_form(self.get(), "T3", "/retract")
            self.post("/retract", token, aid)
            li = self.item_html(self.get(), "T3")
            self.assertIn('data-state="open"', li)
            self.assertIn("Your reply: The landlord", li)

    def test_feedback_never_lands_on_a_review_through_a_stray_line(self):

        answers = portal.Handler.portal.answers
        stray = {"type": "answer", "id": "a" * 24, "ask_id": ASK_ID, "key": KEY, "choice": None, "text": "ok",
                 "answer": "ok", "at": portal.iso(time.time()), "at_ms": int(time.time() * 1000)}
        plain = dict(stray, id="b" * 24, ask_id="hub-node:/opt/demo/desks/hq:other", key="other")
        with answers.lock:
            answers._take(stray)
            answers._take(plain)
            self.assertIsNone(answers.live_for(ASK_ID))
            self.assertEqual(answers.live_for(plain["ask_id"])["id"], "b" * 24)
        self.assertEqual(portal.REVIEW_KEY_PREFIX, desk.REVIEW_KEY_PREFIX)

    def test_without_the_script_the_tap_comes_back_to_the_card(self):
        status, headers = self.tap("D1", "confirm", json_reply=False)
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], f"{self.url}#{portal.review_anchor({'id': ASK_ID}, 'D1')}")


class UndoAndWaitNo(Card):
    def test_undo_inside_the_window_opens_the_item_again(self):
        self.tap("D1", "confirm")
        token, aid = self.strip_form(self.get(), "D1", "/undo")
        status, j = self.post("/undo", token, aid)
        self.assertEqual((status, j["kind"]), (200, "undone"))
        page = self.get()
        self.assertIn('data-state="open"', self.item_html(page, "D1"))
        self.tap("D1", "wrong", page=page)
        self.assertEqual([r.get("choice") for r in self.lines() if r["type"] == "answer"], ["confirm", "wrong"])

    def test_wait_no_after_the_window_is_a_retract_line_and_the_item_opens(self):
        with mock.patch.object(portal, "UNDO_SECONDS", 0):
            self.tap("D1", "confirm")
            page = self.get()
            self.assertNotIn('action="/undo"', self.item_html(page, "D1"))
            token, aid = self.strip_form(page, "D1", "/retract")
            status, j = self.post("/retract", token, aid)
            self.assertEqual((status, j["kind"]), (200, "retracted"))
            [r] = [r for r in self.lines() if r["type"] == "retract"]
            self.assertEqual((r["answer"], r["ask_id"]), (aid, ASK_ID))

            log = {aid: dict(next(x for x in self.lines() if x["id"] == aid))}
            self.assertEqual(desk.retract_payload(dict(r, of=log[aid]))["item"], "D1")
            page = self.get()
            self.assertIn('data-state="open"', self.item_html(page, "D1"))
            self.assertIn('id="gm"', self.get("/"), "a Wait, no on one item never hides the meeting")

    def test_desk_state_decided_items_are_strips_and_refuse_a_second_decision(self):
        self.ask = review_ask({"A2": {"state": "routed", "choice": "do", "answer_id": "f" * 24, "routed": ["^k3fa"]},
                               "R7": {"state": "parked", "choice": "not-now", "answer_id": "e" * 24}})
        self.write_data("asks", [self.ask])
        page = self.get()
        self.assertIn('<span class="sstate">Do → ^k3fa</span>', self.item_html(page, "A2"))
        self.assertIn('<span class="sstate">Not now</span>', self.item_html(page, "R7"))
        self.assertIn("<b>2 of 9 decided</b>", page)
        ok = self.get()
        form = self.item_html(ok, "D1").replace('data-item="D1"', 'data-item="A2"')
        status, j = self.tap("A2", "wrong", page=form)
        self.assertEqual(status, 409)
        self.assertIn("already decided. Tap Wait, no on it first", j["error"])

    def test_an_answer_desk_did_not_apply_leaves_the_item_open_with_why(self):
        with mock.patch.object(portal, "UNDO_SECONDS", 0):
            self.tap("D1", "confirm")
            aid = self.lines()[0]["id"]
            self.write_data("answers", [{"id": aid, "state": "not_applied",
                                         "detail": "the item changed since he saw it"}])
            li = self.item_html(self.get(), "D1")
            self.assertIn('data-state="open"', li)
            self.assertIn("Your last answer was not applied: the item changed since he saw it", li)


class ActsAndEffects(Card):


    def agents_ask(self, **more):

        a2 = next(it for it in REVIEW["items"] if it["id"] == "A2")
        more["A2"] = dict(desk="this", owner="Pantry desk", propose="do", agent=True, acts="Pantry desk",
                          effects=dict(a2["effects"], do="Pantry will build the January rota by the 15th and tell Cal."),
                          **more.get("A2", {}))
        return review_ask(**more)

    def form_post(self, path, fields, json_reply=False):
        h = owner(IPHONE, Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                            "Sec-Fetch-Site": "same-origin"})
        if json_reply:
            h["Accept"] = "application/json"
        return self.req("POST", path, h, urlencode(fields).encode())

    def bulk_form(self, page, cls):
        form = re.search(rf'<form class="{cls}".*?</form>', page, re.S)
        self.assertIsNotNone(form, cls)
        return dict(re.findall(r'<input type="hidden" name="([a-z_]+)" value="([^"]*)">', form.group(0)))

    def effects(self, li):
        return re.findall(r"<p><b>([^<]+)</b>: ([^<]+)</p>", li)

    def test_every_item_says_who_acts_and_one_line_per_answer(self):
        page = self.get()
        for it in self.ask["review"]["items"]:
            li = self.item_html(page, it["id"])
            self.assertIn(f'<span class="lbl">Who acts</span> {portal.e(it["acts"])}', li, it["id"])
            lines = self.effects(li)
            buttons = [c for c in it["choices"] if c != "reply"] + ["not-action-item", "reply"]
            self.assertEqual(len(lines), len([c for c in buttons if c in it["choices"] or c == "not-action-item"]),
                             it["id"])
        d1 = self.effects(self.item_html(page, "D1"))
        self.assertEqual(d1, [("Confirm", "Pantry&#x27;s lead records it in DECISIONS.tsv."),
                              ("Wrong", "Nothing starts; it is recorded as wrong."),
                              ("Not an action item", "Moves to the meeting&#x27;s notes; nothing starts."),
                              ("Reply", "Your words go to the desk; it stays undecided.")])
        self.assertIn(("Reply", "Your words go to the desk; that answers it."),
                      self.effects(self.item_html(page, "Q8")))
        self.assertIn(("Done already", "Closed as done; nothing starts."), self.effects(self.item_html(page, "A2")))
        x6 = self.item_html(page, "X6")
        self.assertEqual(self.effects(x6)[0], (
            "Confirm", "Scheduling will book the repair firm&#x27;s visit to the cold room (a ready STATUS line at "
                       "Pantry hands it to scheduling through HQ)."))
        self.assertNotIn('class="rrec"', x6, "the button itself says what one tap starts")

    def test_an_item_filed_before_the_effects_gets_plain_lines(self):
        self.write_data("asks", [review_ask(**{it["id"]: {"effects": None, "acts": None, "agent": None}
                                               for it in REVIEW["items"]})])
        page = self.get()
        x6 = self.item_html(page, "X6")
        self.assertNotIn("Who acts", x6)
        self.assertNotIn("ragent", x6)
        self.assertIn(("Send to scheduling", "The desk&#x27;s lead hands it to scheduling."), self.effects(x6))
        self.assertNotIn("Confirm all agent items", page)

    def test_confirm_all_agent_items_then_undo_all(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        page = self.get()
        self.assertIn("Confirm all agent items (2)</button>", page)
        self.assertIn("are a desk's own work (A2, X6)", page)
        fields = self.bulk_form(page, "rconfirm-all")
        self.assertEqual(fields["items"], "A2,X6")
        status, headers, _ = self.form_post("/confirm-agents", fields)
        self.assertEqual((status, headers["Location"]), (303, self.url))
        got = self.lines()
        self.assertEqual([(r["item"], r["choice"], r["draft"], r["bulk"]) for r in got],
                         [("A2", "do", True, portal.check_token(portal.Handler.portal.key, fields["token"],
                                                                time.time())),
                          ("X6", "send", True, got[0]["bulk"])])
        again, _, _ = self.form_post("/confirm-agents", fields)
        self.assertEqual(again, 303)
        self.assertEqual(len(self.lines()), 2, "a double tap records once")

        page = self.get()
        self.assertNotIn("Confirm all agent items", page)
        self.assertIn("Confirmed 2 agent items: each starts as its line says.", page)
        self.assertIn('data-state="decided"', self.item_html(page, "X6"))
        status, headers, _ = self.form_post("/undo-agents", self.bulk_form(page, "rundo-all"))
        self.assertEqual((status, headers["Location"]), (303, self.url))
        self.assertEqual([r["type"] for r in self.lines()], ["answer", "answer", "undo", "undo"])
        page = self.get()
        self.assertIn("Confirm all agent items (2)</button>", page)
        self.assertNotIn("rundo-all", page)
        self.assertIn('data-state="open"', self.item_html(page, "A2"))

    def test_a_confirm_that_stops_part_way_says_so_and_the_same_tap_completes_it(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        ledger = portal.Handler.portal.answers
        real, calls = ledger._append, []

        def second_fails(rec):
            calls.append(rec["id"])
            if len(calls) == 2:
                raise OSError("disk full")
            return real(rec)

        with mock.patch.object(ledger, "_append", second_fails):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        self.assertIn("Recorded already: A2; not recorded: X6.", json.loads(body)["error"])
        self.assertEqual([r["item"] for r in self.lines()], ["A2"])

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        got = self.lines()
        self.assertEqual([(r["item"], r["bulk"]) for r in got], [("A2", got[0]["bulk"]), ("X6", got[0]["bulk"])],
                         "the missing item is recorded, the recorded one is not recorded again")
        self.assertEqual(self.form_post("/confirm-agents", fields)[0], 303)
        self.assertEqual(len(self.lines()), 2)

    def records(self):

        out = []
        for line in (self.cfg.state / "answers.jsonl").read_text().split("\n"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def test_a_torn_append_is_not_recorded_and_the_same_tap_records_the_item(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        ledger = portal.Handler.portal.answers
        real = ledger._append

        def torn(rec):
            if rec["item"] == "X6":
                with ledger.path.open("a") as fh:
                    fh.write('{"type": "answer", "id": "' + rec["id"])
                raise OSError("short write")
            return real(rec)

        with mock.patch.object(ledger, "_append", torn):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        self.assertIn("Recorded already: A2; not recorded: X6.", json.loads(body)["error"])

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["item"] for r in self.records()], ["A2", "X6"], "X6 is on a line of its own")
        self.assertEqual([r["item"] for r in desk.read_portal_answers(self.cfg.state / "answers.jsonl").values()],
                         ["A2", "X6"], "desk reads both, and skips the torn line")
        self.assertEqual(self.form_post("/confirm-agents", fields)[0], 303)
        self.assertEqual(len(self.records()), 2)

    def test_a_write_that_reaches_the_last_json_byte_but_not_the_newline_is_never_recorded_twice(self):

        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        ledger = portal.Handler.portal.answers
        real = ledger._append

        def no_newline(rec):
            if rec["item"] == "X6":
                with ledger.path.open("a") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False))
                raise OSError("short write")
            return real(rec)

        with mock.patch.object(ledger, "_append", no_newline):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        error = json.loads(body)["error"]

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["item"] for r in self.records()], ["A2", "X6"], "the revived line is the record")
        self.assertIn("Recorded already: A2; not known: X6", error, "the tail is ended, then read back")
        self.assertNotIn("not recorded", error)
        self.assertEqual([r["item"] for r in desk.read_portal_answers(self.cfg.state / "answers.jsonl").values()],
                         ["A2", "X6"])

    def test_a_write_that_loses_its_newline_and_cannot_end_it_is_read_back_by_the_next_tap(self):

        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        ledger = portal.Handler.portal.answers
        real_append, real_end = ledger._append, ledger._end_tail

        def no_newline(rec):
            if rec["item"] == "X6":
                with ledger.path.open("a") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False))
                raise OSError("short write")
            return real_append(rec)

        def cannot_end():
            if ledger.path.exists() and ledger.path.read_bytes()[-1:] not in (b"", b"\n"):
                raise OSError("disk full")
            return real_end()

        with mock.patch.object(ledger, "_append", no_newline), mock.patch.object(ledger, "_end_tail", cannot_end):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        self.assertIn("Recorded already: A2; not recorded: X6.", json.loads(body)["error"])

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["item"] for r in self.records()], ["A2", "X6"])

    def test_a_duplicate_confirm_line_acts_once(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        self.assertEqual(self.form_post("/confirm-agents", fields)[0], 303)
        log = self.cfg.state / "answers.jsonl"
        x6 = log.read_text().splitlines()[1]
        with log.open("a") as fh:
            fh.write(x6 + "\n")
        ledger = portal.Handler.portal.answers
        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        with ledger.locked():
            self.assertEqual([r["item"] for r in ledger.entries], ["A2", "X6"])
        page = self.get()
        self.assertIn("Confirmed 2 agent items", page)
        status, _, body = self.form_post("/undo-agents", self.bulk_form(page, "rundo-all"), json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["type"] for r in self.lines()].count("undo"), 2, "one undo per item")
        self.assertEqual([r["item"] for r in desk.read_portal_answers(log).values()], [])
        self.assertEqual(len([r for r in desk.read_portal_boundary(log).answers if r.id == json.loads(x6)["id"]]),
                         2, "desk's boundary reader keeps every line: it only dates, by the latest match")

    def test_an_fsync_failure_on_the_first_item_says_what_reads_back(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        log, real = self.cfg.state / "answers.jsonl", os.fsync

        def fsync(fd):
            if log.exists() and os.fstat(fd).st_ino == log.stat().st_ino and '"item": "A2"' in log.read_text():
                raise OSError("synthetic fsync failure")
            return real(fd)

        with mock.patch.object(portal.os, "fsync", fsync):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        error = json.loads(body)["error"]
        self.assertNotIn("Nothing was recorded", error, "A2's line reads back")
        self.assertIn("Not known: A2 (the same tap checks it); not recorded: X6.", error)

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["item"] for r in self.records()], ["A2", "X6"], "read back, never written twice")

    def test_an_fsync_failure_after_a_whole_line_is_not_known_and_the_same_tap_confirms_it(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        log, real = self.cfg.state / "answers.jsonl", os.fsync

        def fsync(fd):
            if log.exists() and os.fstat(fd).st_ino == log.stat().st_ino and '"item": "X6"' in log.read_text():
                raise OSError("synthetic fsync failure")
            return real(fd)

        with mock.patch.object(portal.os, "fsync", fsync):
            status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual(status, 503)
        error = json.loads(body)["error"]
        self.assertIn("Recorded already: A2; not known: X6", error)
        self.assertNotIn("not recorded", error)

        status, _, body = self.form_post("/confirm-agents", fields, json_reply=True)
        self.assertEqual((status, json.loads(body)["count"]), (200, 2))
        self.assertEqual([r["item"] for r in self.records()], ["A2", "X6"], "read back, never written twice")

    def test_a_confirm_reopened_after_one_that_stopped_joins_it_and_undo_all_takes_back_both(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        ledger = portal.Handler.portal.answers
        real = ledger._append
        with mock.patch.object(ledger, "_append", lambda rec: real(rec) if rec["item"] != "X6" else
                               (_ for _ in ()).throw(OSError("disk full"))):
            self.assertEqual(self.form_post("/confirm-agents", fields)[0], 503)
        page = self.get()
        again = self.bulk_form(page, "rconfirm-all")
        self.assertEqual((again["items"], again["bulk"]), ("X6", self.lines()[0]["bulk"]))
        self.assertEqual(self.form_post("/confirm-agents", again)[0], 303)
        page = self.get()
        self.assertIn("Confirmed 2 agent items", page)
        self.assertEqual(self.form_post("/undo-agents", self.bulk_form(page, "rundo-all"))[0], 303)
        live = [r["item"] for r in self.lines() if r["type"] == "answer"
                and r["id"] not in {u["id"] for u in self.lines() if u["type"] == "undo"}]
        self.assertEqual(live, [], "Undo all takes back A2 and X6")
        self.assertIn("Confirm all agent items (2)</button>", self.get())

    def test_never_an_item_that_needs_his_decision(self):
        self.ask = self.agents_ask(X6={"reconcile": {"result": "disputed"}})
        self.write_data("asks", [self.ask])
        page = self.get()
        self.assertIn("Confirm all agent items (1)</button>", page)
        self.assertNotIn("ragent", self.item_html(page, "X6"), "a disputed item takes First, Second or Neither")
        fields = self.bulk_form(page, "rconfirm-all")
        for items in ("A2,X6", "D1", "A2,A2", ""):
            with self.subTest(items):
                status, _, body = self.form_post("/confirm-agents", dict(fields, items=items), json_reply=True)
                self.assertIn(status, (400, 409))
                self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(self.lines(), [])
        self.ask = self.agents_ask(A2={"owner_attention": True})
        self.write_data("asks", [self.ask])
        self.assertIn("Confirm all agent items (1)</button>", self.get())

    def test_an_demo_desk_names_itself_never_a_fixed_desk(self):
        a2 = next(it for it in REVIEW["items"] if it["id"] == "A2")
        self.ask = review_ask(A2=dict(desk="this", owner="DEMO gate", propose="do", agent=True, acts="DEMO desk",
                                      effects=dict(a2["effects"], do="DEMO will check the gate's open bug cards.")))
        self.ask["desk"] = {"machine": "model-node", "path": "/opt/demo/desks/demo/gate", "label": "DEMO / gate"}
        self.write_data("asks", [self.ask])
        page = self.get()
        a2 = self.item_html(page, "A2")
        self.assertIn('class="ropt rec ragent" data-decides>DEMO will check the gate&#x27;s open bug cards. ', a2)
        self.assertEqual(self.effects(a2)[0], ("Confirm", "DEMO will check the gate&#x27;s open bug cards (a ready "
                                                          "STATUS line at DEMO starts it)."))
        self.assertIn("at DEMO hands it to scheduling through HQ", self.item_html(page, "X6"))
        self.assertNotIn("Sample desk", page)
        self.assertIn("DEMO desk · 8 min", page)
        self.assertNotIn("Pantry desk", page, "the desk is the ask's own")

    def test_undo_all_ends_with_its_window_and_a_stale_review_refuses(self):
        self.ask = self.agents_ask()
        self.write_data("asks", [self.ask])
        fields = self.bulk_form(self.get(), "rconfirm-all")
        status, _, body = self.form_post("/confirm-agents", dict(fields, review_rev="2"), json_reply=True)
        self.assertEqual(status, 409)
        self.assertIn("changed since the page was loaded", json.loads(body)["error"])
        self.assertEqual(self.form_post("/confirm-agents", fields)[0], 303)
        with mock.patch.object(portal, "UNDO_SECONDS", 0):
            page = self.get()
            self.assertNotIn("rundo-all", page)
            undo = {"token": fields["token"], "ask": ASK_ID, "asked_at": fields["asked_at"],
                    "bulk": self.lines()[0]["bulk"]}
            fresh = re.search(r'name="token" value="([^"]+)"', page).group(1)
            status, _, body = self.form_post("/undo-agents", dict(undo, token=fresh), json_reply=True)
        self.assertEqual(status, 409)
        self.assertIn("Too late to undo all", json.loads(body)["error"])
        self.assertEqual([r["type"] for r in self.lines()], ["answer", "answer"])


class ScriptHooks(unittest.TestCase):
    def test_the_page_script_keeps_the_card_path(self):
        js = portal.SCRIPT
        self.assertIn("history.replaceState(null,'',location.pathname+location.hash)", js)
        self.assertNotIn("refresh('/')", js, "a live refresh on the card fetches the card, not the main page")
        self.assertIn("reviewed(f,j,row)", js)


if __name__ == "__main__":
    unittest.main()
