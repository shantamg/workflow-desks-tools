# Review source
import json
import re
import time

from test_portal import IPHONE, NOW, ask, owner
from test_reminders_push import Server, desk, portal


class MacIntakeTests(Server):
    def snapshot(self, *records, release_hints=None):
        requests = desk.mac_attention(self.hq, records, portal_now=NOW * 1000, release_hints=release_hints)
        (self.hq / "data/mac.json").write_text(json.dumps({"requests": requests}))
        self.records(*records)

    def records(self, *records):

        folder = self.hq / "MAC/requests"
        folder.mkdir(parents=True, exist_ok=True)
        for r in records:
            desk.write_json(folder / f'{r["id"]}.json', r)

    def request(self, n, title, status="held", hold=None):
        return {"id": f"m-{n:012x}", "rev": 1, "title": title, "status": status, "hold": hold,
                "created_ms": NOW * 1000, "from": {"machine": "model-node", "desk": "/d/s",
                                                   "label": "Invented desk"}}

    def test_open_ask_shows_its_run_on_the_card_and_in_the_answer_sheet(self):
        matching = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        other = ask("release", NOW, "Approve the other fixture?", desk="Invented / t")
        self.write_data("asks", [matching, other])
        self.snapshot(self.request(1, "Copy <fixture>", hold={"detail": "ask:release=A (open)"}),
                      self.request(2, "Orphan", hold={"detail": "ask:missing=A (open)"}),
                      self.request(3, "Already answered", hold={
                          "detail": "ask:release=B (answered in the portal; the undo window is still open)"}),
                      release_hints={"m-000000000001": {matching["id"]: ["Tap A"]},
                                     "m-000000000002": {"model-node:/d/s:missing": ["Tap A"]}})
        page = self.page()
        line = "Tap A to release: Copy &lt;fixture&gt;"
        self.assertEqual(page.count(line), 1)
        card = re.search(rf'<li class="row qrow" id="{portal.anchor(matching["id"])}".*?</li>', page)
        self.assertIn(line, card[0])
        status, _, body = self.req("GET", f'/item/{portal.item_id(matching["id"])}', owner(IPHONE))
        self.assertEqual(status, 200)
        self.assertIn(line, body.decode())
        for text in ("Mac requests not queued", "Orphan", "Already answered"):
            self.assertNotIn(text, page)
        self.write_data("asks", [other])
        self.assertNotIn(line, self.page())

    def withdrawn(self, n, title):

        return dict(self.request(n, title, status="withdrawn"), rev=3, withdrawn={
            "by": "hq", "at_ms": (NOW - 30 * 3600) * 1000, "reason": "no longer needed", "was": "pulled"})

    def test_queue_has_no_card_for_requests_that_were_not_queued(self):
        question = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        self.write_data("asks", [question])
        self.snapshot(self.request(1, "Capped fixture", hold={"cap": "desk at 5-open cap (m-000000000004)"}),
                      self.request(2, "Refiled", hold={"duplicate_of": "m-000000000001"}),
                      dict(self.request(3, "Invalid", status="refused"), refused="wrong kind"),
                      self.request(4, "Overdue fixture", status="stale"),
                      self.withdrawn(5, "Withdrawn fixture"))
        snapshot = json.loads((self.hq / "data/mac.json").read_text())["requests"]
        self.assertEqual({r["title"] for r in snapshot},
                         {"Capped fixture", "Refiled", "Invalid", "Overdue fixture"}, "a withdrawn request is not in the data")
        status, _, item = self.req("GET", f'/item/{portal.item_id(question["id"])}', owner(IPHONE))
        self.assertEqual(status, 200)
        for body in (self.page(), item.decode()):
            for text in ('id="mac-intake"', "Mac requests", "Capped fixture", "Refiled", "Invalid",
                         "Overdue fixture", "Withdrawn fixture", "free a slot", "to release", "m-00000000000"):
                self.assertNotIn(text, body)

    def test_withdrawn_request_never_renders(self):
        question = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        reply = ask("reply", NOW, "Answer to your note: Fixture ready.", desk="Invented / s")
        self.write_data("asks", [question, reply])
        hints = {question["id"]: ["Tap A"], reply["id"]: ["Tap A"]}
        self.snapshot(self.withdrawn(5, "Withdrawn fixture"), self.request(6, "Held fixture", hold={
            "detail": "ask:release=A (open)"}), release_hints={"m-000000000005": hints, "m-000000000006": hints})
        snapshot = json.loads((self.hq / "data/mac.json").read_text())["requests"]
        self.assertEqual([(r["title"], r["reason"], r["release_hints"]) for r in snapshot],
                         [("Held fixture", "waiting on ask:release=A (open)", hints)])
        bodies = [self.page()]
        for a in (question, reply):
            status, _, body = self.req("GET", f'/item/{portal.item_id(a["id"])}', owner(IPHONE))
            self.assertEqual(status, 200)
            bodies.append(body.decode())
        for body in bodies:
            self.assertIn("to release: Held fixture", body)
            for text in ("Withdrawn fixture", "m-000000000005", 'id="mac-intake"'):
                self.assertNotIn(text, body)

    def test_request_withdrawn_since_the_snapshot_loses_its_line_at_once(self):
        question = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        reply = ask("reply", NOW, "Answer to your note: Fixture ready.", desk="Invented / s")
        self.write_data("asks", [question, reply])
        hints = {question["id"]: ["Tap A"], reply["id"]: ["Tap A"]}
        held = self.request(7, "Held then withdrawn", hold={"detail": "ask:release=A (open)"})
        self.snapshot(held, release_hints={"m-000000000007": hints})

        def bodies():
            out = [self.page()]
            for a in (question, reply):
                status, _, body = self.req("GET", f'/item/{portal.item_id(a["id"])}', owner(IPHONE))
                self.assertEqual(status, 200)
                out.append(body.decode())
            return out
        for body in bodies():
            self.assertIn("to release: Held then withdrawn", body)
        version = portal.page_version(portal.watched_paths(self.cfg))

        self.records(dict(held, status="withdrawn", rev=2, withdrawn={
            "by": "HQ", "at_ms": NOW * 1000, "reason": "no longer needed", "was": "held"}))
        self.assertNotEqual(portal.page_version(portal.watched_paths(self.cfg)), version)
        for body in bodies():
            for text in ("Held then withdrawn", "to release", "m-000000000007"):
                self.assertNotIn(text, body)

    def test_request_now_held_at_the_cap_or_as_a_duplicate_loses_its_line(self):
        question = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        self.write_data("asks", [question])
        hints = {question["id"]: ["Tap A"]}
        waiting = {"detail": "ask:release=A (open)"}
        capped = self.request(11, "Now capped", hold=waiting)
        copy = self.request(12, "Now a duplicate", hold=waiting)
        self.snapshot(capped, copy, release_hints={capped["id"]: hints, copy["id"]: hints})
        self.assertIn("to release: Now capped", self.page())
        self.assertIn("to release: Now a duplicate", self.page())

        self.records(dict(capped, hold=dict(waiting, cap="desk at 5-open cap (m-000000000001)")),
                     dict(copy, hold=dict(waiting, duplicate_of="m-000000000001")))
        status, _, item = self.req("GET", f'/item/{portal.item_id(question["id"])}', owner(IPHONE))
        self.assertEqual(status, 200)
        for body in (self.page(), item.decode()):
            for text in ("Now capped", "Now a duplicate", "to release"):
                self.assertNotIn(text, body)

    def test_withdrawn_request_leaves_the_desk_lines_flow_and_search_show(self):

        def line(rec):
            return {"id": f'mac-{rec["id"]}', "text": f'{rec["id"]} {rec["title"]} (waiting on ask:release=A (open))',
                    "sublist": "Mac intake (synced from HQ)"}
        held, gone, lost = (self.request(21, "Heldzebra fixture"), self.request(22, "Gonezebra fixture"),
                            self.request(23, "Lostzebra fixture"))
        self.records(held, gone)
        d = self.desks[1]
        plain = {"id": "kv4c", "text": "Plainzebra line"}
        (self.hq / "data/lists.json").write_text(json.dumps({"generated_at": portal.iso(NOW - 60), "desks": [
            {"machine": d["machine"], "path": d["path"], "label": "Invented / s", "reachable": True,
             "now": {"total": 4, "truncated": False, "items": [plain, line(held), line(gone), line(lost)]}}]}))


        (self.hq / "data/flow.json").write_text(json.dumps({"generated_at": portal.iso(NOW - 60), "flow": {"journal": [
            {"at": portal.iso(time.time() - 300), "desk": {"machine": d["machine"], "path": d["path"]}, "cmd": "done",
             "id": line(rec)["id"], "text": f'{rec["title"]} journal'} for rec in (held, gone)]}}))
        history = self.req("GET", "/flow?hist=1", owner(IPHONE))[2].decode()
        self.assertIn("Heldzebra fixture journal", history)
        self.assertIn("Gonezebra fixture journal", history)

        def shown():
            out = []
            for path in ("/search?q=zebra", "/flow?hist=1", "/flow?rows=now&desk=" + portal.quote(f'{d["machine"]}:{d["path"]}', safe=":/")):
                status, _, body = self.req("GET", path, owner(IPHONE))
                self.assertEqual(status, 200)
                out.append(body.decode())
            return out
        for body in shown():
            for text in ("Heldzebra", "Gonezebra"):
                self.assertIn(text, body)
            self.assertNotIn("Lostzebra", body)
        self.records(dict(gone, status="withdrawn", rev=2, withdrawn={
            "by": "HQ", "at_ms": NOW * 1000, "reason": "no longer needed", "was": "held"}))
        for body in shown():
            self.assertIn("Heldzebra", body)
            for text in ("Gonezebra", "Lostzebra", "m-000000000022", "m-000000000023"):
                self.assertNotIn(text, body)
        lists = portal.live_mac_lines(self.hq, portal.read_json(self.hq / "data/lists.json", "desks")[0])
        self.assertEqual((lists[0]["now"]["total"], len(lists[0]["now"]["items"])), (2, 2))

    def test_withdrawn_request_takes_its_overdue_notice_out_of_flow(self):

        self.write_data("desks", self.desks + [{"machine": self.cfg.machine, "path": str(self.hq), "label": "HQ / real"}])
        stale, other = self.request(31, "Overdue fixture", status="stale"), self.request(32, "Other fixture", status="stale")
        gone_id, kept_id = stale["id"], other["id"]
        self.records(stale, other)
        events = []
        for rec in (stale, other):
            file = f'mac-stale-{rec["id"]}-1.md'
            (self.hq / "INBOX" / file).write_text(
                f'---\ntitle: Mac result overdue for {rec["id"]}\nkind: mac-stale\ndate: 2026-11-30\n---\n'
                f'Mac request {rec["id"]} rev 1 is stale. Get its result from the Mac; do not redispatch.\n')
            events.append({"at": portal.iso(time.time() - 120), "id": f"inbox_new:{file}", "kind": "inbox_new",
                           "text": f'new inbox item "Mac result overdue for {rec["id"]}" from HQ'})
        (self.hq / "data/events.jsonl").write_text("".join(json.dumps(ev) + "\n" for ev in events))
        hq_desk = "desk=" + portal.quote(f"{self.cfg.machine}:{self.hq}", safe=":/")
        paths = ["/flow", "/flow?hist=1", "/flow?" + hq_desk, "/flow?hist=1&" + hq_desk, "/search?q=overdue"]
        sheet = f"/flow?handup=mac-stale-{gone_id}-1.md"

        def shown():
            return "".join(self.req("GET", path, owner(IPHONE))[2].decode() for path in paths)
        self.assertEqual(self.req("GET", sheet, owner(IPHONE))[0], 200)
        self.assertIn(gone_id, shown())
        self.records(dict(stale, status="withdrawn", rev=2, withdrawn={
            "by": "HQ", "at_ms": NOW * 1000, "reason": "no longer needed", "was": "stale"}))
        for path in (sheet, sheet + "&frag=1"):
            self.assertEqual(self.req("GET", path, owner(IPHONE))[0], 404)
        self.assertNotIn(gone_id, shown())
        self.assertIn(kept_id, shown())
        (self.hq / "INBOX" / f"mac-stale-{gone_id}-1.md").rename(self.hq / "mac-stale-moved.md")
        self.assertNotIn(gone_id, shown())

    def test_row_that_says_withdrawn_or_has_no_record_is_not_shown(self):
        question = ask("release", NOW, "Approve the fixture?", desk="Invented / s")
        self.write_data("asks", [question])
        row = {"title": "Odd fixture", "reason": "waiting on ask:release=A (open)", "label": "Invented desk",
               "release_hints": {question["id"]: ["Tap A"]}}
        self.records(self.request(8, "Odd fixture"), self.request(9, "Odd fixture"))
        (self.hq / "data/mac.json").write_text(json.dumps({"requests": [
            dict(row, id="m-000000000008", status="withdrawn"), dict(row, id="m-000000000009", withdrawn={"by": "HQ"}),
            dict(row, id="m-00000000000a"), dict(row, id="../../data/asks"), "junk", dict(row, id="m-000000000008", title=None)]}))
        status, _, item = self.req("GET", f'/item/{portal.item_id(question["id"])}', owner(IPHONE))
        self.assertEqual(status, 200)
        for body in (self.page(), item.decode()):
            for text in ("Odd fixture", "to release"):
                self.assertNotIn(text, body)

    def test_one_tap_is_shown_as_releasing_only_the_first_filed_run(self):
        question = ask("release", NOW, "Which run?", desk="Invented / s")
        self.write_data("asks", [question])
        tap_a = {"detail": "ask:release=A (open)"}
        self.snapshot(self.request(3, "Later run", hold=tap_a),
                      self.request(1, "First run", hold=tap_a),
                      self.request(2, "Alternative run", hold={"detail": "ask:release=B (open)"}),
                      self.request(0, "Blocked run", hold={"detail": "ask:release=A (open), item:test (open)"}),
                      release_hints={"m-000000000001": {question["id"]: ["Tap A"]},
                                     "m-000000000002": {question["id"]: ["Tap B"]}})
        page = self.page()
        self.assertEqual(page.count("Tap A to release:"), 1)
        self.assertIn("Tap A to release: First run", page)
        self.assertIn("Tap B to release: Alternative run", page)
        self.assertNotIn("Later run", page)
        self.assertNotIn("Blocked run", page)

    def test_reply_card_names_got_it_and_links_other_release_options(self):
        question = ask("reply", NOW, "Answer to your note: Fixture ready.", desk="Invented / s")
        self.write_data("asks", [question])
        self.snapshot(self.request(1, "First run", hold={"detail": "ask:reply=A (open)"}),
                      self.request(2, "Alternative run", hold={"detail": "ask:reply=B (open)"}),
                      release_hints={"m-000000000001": {question["id"]: ["Tap A"]},
                                     "m-000000000002": {question["id"]: ["Tap B"]}})
        page = self.page()
        card = re.search(r'<section id="answers".*?</section>', page)[0]
        self.assertIn("Tap Got it to release: First run", card)
        self.assertIn('name="choice" value="A"><button type="submit" class="secondary">Got it</button>', card)
        self.assertIn("Tap B to release: Alternative run", card)
        self.assertIn(f'href="/item/{portal.item_id(question["id"])}"', card)
