# Review source
'test flow'
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import portal  # noqa: E402
import flow_world  # noqa: E402
from test_portal import CFG, BOT, UnixConnection, owner  # noqa: E402

flow = portal.flow
NOW_MS = 1_796_500_000_000
TOOLING = "hub-node:/opt/demo/desks/tooling"
TOOLING_DESK = {"machine": "hub-node", "path": "/opt/demo/desks/tooling"}
ASK = {key: flow.ask_ref(f"{TOOLING}:{key}") for key in ("cache-size", "gate-merge", "gate-order")}
MINUTE, HOUR, DAY = 60_000, 3600_000, 24 * 3600_000


def text_of(page):

    return portal.html.unescape(re.sub(r"<[^>]+>", " ", page))


class World(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.world = flow_world.build(self.tmp.name, NOW_MS)
        self.cfg = portal.Config(CFG, self.world["hq"], self.world["state"])
        self.p = portal.Portal(self.cfg)
        self.addr = self.world["addresses"]

    def tearDown(self):
        self.p.watcher.stop()
        self.p.flow_watcher.stop()
        self.tmp.cleanup()

    def inputs(self):
        return self.p.flow_inputs(NOW_MS / 1000)

    def tree(self, inp=None):
        return flow.build_tree(inp or self.inputs())

    def events(self, inp=None, spawned=()):
        inp = inp or self.inputs()
        return flow.flow_events(inp, flow.build_tree(inp), spawned, NOW_MS, since_ms=NOW_MS - flow.HISTORY_MS)

    def desk(self, tree, label="Tooling / tooling"):
        return next(d for d in tree["desks"].values() if d["label"] == label)

    def overview(self, inp=None, **kw):
        inp = inp or self.inputs()
        return flow.render_tree_page(self.tree(inp), self.events(inp), NOW_MS, **kw)

    def desk_page(self, inp=None, label="Tooling / tooling", **kw):
        inp = inp or self.inputs()
        tree = self.tree(inp)
        return flow.render_desk_page(self.desk(tree, label), tree, self.events(inp), NOW_MS, **kw)

    def sheet(self, kind, value, inp=None):
        inp = inp or self.inputs()
        sh = flow.render_sheet(self.tree(inp), inp, self.events(inp), kind, value)
        return sh and sh["html"]

    def everything(self, inp, sheets=()):

        said = [[ev[k] for k in ("say", "label", "who", "whom", "text", "ref")] for ev in self.events(inp)]
        out = [self.overview(inp), self.desk_page(inp), json.dumps(said)]
        tree, events = self.tree(inp), self.events(inp)

        out += [flow.render_part(tree, events, d, q["key"], anchor=True) for d in tree["desks"].values() for q in d["queues"]]
        out += [flow.render_part(tree, events, d, hist=True) for d in [None, *tree["desks"].values()]]
        refs = [tuple(flow.ask_ref(a["id"]).split("=")) for a in inp["asks"]] + [("note", n["nonce"]) for n in inp["notes"]]
        refs += [("agent", s) for s in tree["sessions"]] + list(sheets)
        refs += [("item", f"{d['machine']}:{d['path']}^{i}") for (did, i) in list(tree["items"]) + list(tree["journal"])
                 for d in [tree["desks"].get(did)] if d]
        out += [self.sheet(kind, value, inp) or "" for kind, value in refs]
        return "\n".join(out)

    def message(self, age_ms, sender, to, desk=TOOLING_DESK, **more):
        return {"at": portal.iso((NOW_MS - age_ms) / 1000), "from": sender if isinstance(sender, list) else [sender],
                "to": to, "desk": desk, **more}

    def record(self, age_ms, by, cmd, item, section=None, text=None, **more):
        return {"desk": dict(TOOLING_DESK, label="Tooling / tooling"), "at": portal.iso((NOW_MS - age_ms) / 1000),
                "by": by, "cmd": cmd, "id": item, "section": section, "from": None, "text": text, **more}


class TreeShape(World):
    def test_hq_on_top_then_desks_grouped_by_machine_in_registry_order(self):
        tree = self.tree()
        self.assertEqual(tree["hq"]["label"], "HQ / Headquarters")
        self.assertEqual([m["name"] for m in tree["machines"]], ["hub-node", "green-bot", "blue-bot", "the Mac"])
        self.assertEqual([d["label"] for d in tree["machines"][0]["desks"]], ["Tooling / tooling", "Admin / admin"])
        self.assertEqual([d["label"] for d in tree["machines"][1]["desks"]],
                         ["Garden / planner", "Garden / shop", "Garden / visits"])
        self.assertEqual(sum(len(m["desks"]) for m in tree["machines"]), 11 - 2 + 1)

    def test_project_desks_hang_under_their_parent(self):
        planner = self.desk(self.tree(), "Garden / planner")
        self.assertEqual([p["short"] for p in planner["projects"]], ["compost", "water"])

    def test_lead_on_top_workers_under_whoever_started_them(self):
        tooling = self.desk(self.tree())
        self.assertEqual(tooling["lead"]["name"], "tooling-lead")
        self.assertEqual([s["name"] for s in tooling["lead"]["children"]],
                         ["gate-fix", "search-ui", "docs-pass", "lint-sweep", "flow-tab", "api-docs", "cache-warm"])
        gate = tooling["lead"]["children"][0]
        self.assertEqual([s["name"] for s in gate["children"]], ["verify-gate"])

    def test_a_desk_with_no_lead_lists_its_workers_and_a_shell_goes_under_more(self):
        tree = self.tree()
        compost = self.desk(tree, "Garden / compost")
        self.assertIsNone(compost["lead"])
        self.assertEqual([s["name"] for s in compost["workers"]], ["compost-log", "compost-review"])
        library = self.desk(tree, "Books / library")
        self.assertEqual([s["agent"] for s in library["others"]], ["bash"])

    def test_every_live_session_is_placed_once(self):
        tree = self.tree()
        placed = [s["address"] for d in tree["desks"].values() for s in flow.walk_sessions(d)]
        self.assertEqual(len(placed), 50)
        self.assertEqual(len(set(placed)), 50)

    def test_a_session_is_a_link_to_its_pop_up(self):
        page = self.overview()
        a = self.addr["gate-fix"]
        card = re.search(r'<a class="card s-working" id="(n[0-9a-f]{12})"[^>]*href="([^"]+)" data-sheet="([^"]+)">(.*?)</a>',
                         page[page.index(">gate-fix<") - 400:], re.S)
        self.assertEqual((card.group(1), card.group(2), card.group(3)),
                         (flow.dom_id(f"s:{a}"), f"/flow?agent={a}", f"agent={a}"))
        self.assertIn('<span class="sitem">Gate fix: queue order, toolbox#12</span>', card.group(4))
        self.assertNotIn("^gate", card.group(4))

    def test_owner_notes_only_as_the_asks_tab_shows_them(self):
        tree = self.tree()
        self.assertEqual([n["title"] for n in tree["hq"]["files"]["notes"]], ["Remember the herb bed"])
        self.assertEqual([n["title"] for n in self.desk(tree, "Books / library")["files"]["notes"]],
                         ["Read the club's January list"])
        self.assertEqual([n["title"] for n in self.desk(tree)["files"]["notes"]], ["Make the gate queue fair"])

        inp = self.inputs()
        inp["notes"] = []
        tree = self.tree(inp)
        self.assertFalse(any(d["files"]["notes"] for d in tree["desks"].values()))
        self.assertFalse([ev for ev in self.events(inp) if ev["kind"] in ("note", "routed")])

        self.assertEqual([i["file"] for i in inp["inbox"] if i.get("from") == "owner"], [])

    def test_multi_route_uses_first_session_for_singular_display(self):
        for separator in (" and ", ", "):
            inp = self.inputs()
            note = next(n for n in inp["notes"] if n["nonce"] == flow_world.GATE_NOTE)
            note["routed_to"] = f"Tooling / research and design ({self.addr['tooling-lead']})" + separator + \
                f"Books / library-lead ({self.addr['library-lead']})"
            tree = self.tree(inp)
            self.assertIn(note, self.desk(tree)["files"]["notes"])
            self.assertNotIn(note, self.desk(tree, "Books / library")["files"]["notes"])
            event = next(ev for ev in self.events(inp) if ev["kind"] == "routed" and ev["ref"] == f"note={note['nonce']}")
            self.assertEqual(event["dst"], flow.session_id(self.addr["tooling-lead"]))
            html = self.sheet("note", note["nonce"], inp)
            self.assertIn(f'data-sheet="agent={self.addr["tooling-lead"]}"', html)
            self.assertNotIn(f'data-sheet="agent={self.addr["library-lead"]}"', html)


class NeedsYou(World):


    def test_the_decisions_are_counted_and_you_is_only_the_count_and_the_way_to_queue(self):
        you = self.tree()["you"]
        self.assertEqual(you, {"id": "you", "asks": 5})
        self.assertRegex(ASK["cache-size"], r"^ask=[0-9a-f]{16}$")
        self.assertEqual(flow.sheet_href(ASK["cache-size"]), "/item/" + ASK["cache-size"][4:])

    def test_answer_leaves_both_open_lists_but_stays_in_flow_until_closed(self):
        path = self.world["hq"] / "data" / "asks.json"
        data = json.loads(path.read_text())
        ask = next(a for a in data["asks"] if a["key"] == "gate-merge")
        now = NOW_MS / 1000
        self.p.answers.answer("closing-answer", ask, "", "Go ahead.", now, "owner", "test")
        ref = portal.item_id(ask["id"])
        self.assertNotIn(f'id="{portal.anchor(ask["id"])}"', self.p.page(now))
        self.assertEqual(self.inputs()["waiting"], 4)
        self.assertNotIn(ask["id"], {a["id"] for a in self.inputs()["asks"]})
        page = self.p.flow_page(now)
        self.assertIn('class="closing"', page)
        closing = page.split('class="closing"')[1].split("</ul>")[0]
        self.assertIn(flow.ask_title(ask), closing)
        self.assertIn("Answered, closing", closing)
        self.assertNotIn("<a ", closing)
        self.assertIn("already answered", self.p.item(ref, now, frag=True))
        data["asks"].remove(ask)
        path.write_text(json.dumps(data))
        self.assertNotIn("Answered, closing", self.p.flow_page(now))

    def test_ack_removes_the_matching_ask_from_waiting_until_undo(self):
        now = NOW_MS / 1000
        ask = next(a for a in self.inputs()["asks"] if a["key"] == "cache-size")
        row = f'id="{portal.anchor(ask["id"])}"'
        self.assertIn(row, self.p.page(now))
        self.p.answers.mark("ack", "test-ack", ask, now, "owner", "test")
        self.assertNotIn(row, self.p.page(now))
        self.assertEqual(self.inputs()["waiting"], 4)
        self.assertNotIn(ask["id"], {a["id"] for a in self.inputs()["asks"]})
        self.p.answers.undo("test-ack", now + 1)
        self.assertIn(row, self.p.page(now + 1))
        self.assertEqual(self.p.flow_inputs(now + 1)["waiting"], 5)

    def test_ack_of_a_restored_ask_replaces_the_retracted_answer_receipt(self):
        now = NOW_MS / 1000
        ask = next(a for a in self.inputs()["asks"] if a["key"] == "cache-size")
        ref = portal.item_id(ask["id"])
        self.p.answers.answer("old-answer", ask, "", "Go ahead.", now, "owner", "test")
        now += portal.UNDO_SECONDS + 1
        retract, _ = self.p.answers.retract("test-retract", "old-answer", now, "owner", "test")
        delivery = self.world["hq"] / "data" / "answers.json"
        delivery.write_text(json.dumps({"answers": [{"id": retract["id"], "state": "delivered", "restored": True}]}))
        self.assertIn('action="/ack"', self.p.item(ref, now, frag=True))
        self.p.answers.mark("ack", "new-ack", ask, now + 1, "owner", "test")
        for frag in (True, False):
            with self.subTest(frag=frag):
                page = self.p.item(ref, now + 2, frag=frag)
                self.assertIn("data-ack-receipt", page)
                self.assertIn('name="answer" value="new-ack"', page)
                self.assertNotIn('action="/answer"', page)
        self.p.answers.undo("new-ack", now + 2)
        self.assertIn('action="/answer"', self.p.item(ref, now + 3, frag=True))

    def test_an_fyi_and_a_reply_are_not_decisions(self):
        inp = self.inputs()
        cats = {a["key"]: a["cat"] for a in inp["asks"]}
        self.assertEqual(cats["gate-order"], "fyi")
        self.assertEqual(sorted(k for k, c in cats.items() if c == "needs"),
                         ["bed-map-ok", "cache-size", "chapter-voice", "gate-merge", "trip"])
        self.assertEqual(inp["waiting"], 5)

        self.assertEqual(flow.ask_cat({"cat": "reply", "priority": 1}), "reply")
        self.assertEqual(flow.ask_cat({"kind": "fyi"}), "fyi")
        self.assertEqual(flow.ask_cat({"kind": "fyi", "priority": 1}), "needs")
        self.assertEqual(flow.ask_cat({"kind": "decision"}), "needs")

        del inp["waiting"]
        inp["asks"].append(dict(inp["asks"][0], id="x:/y:r", key="r", cat="reply", question="Answer to your note: done"))
        self.assertEqual(self.tree(inp)["you"]["asks"], 5)

    def test_the_page_says_the_count_first_and_lists_no_decision_of_its_own(self):
        page = self.overview()
        box = page[page.index('<section class="you card has-needs"'):page.index("</section>")]
        self.assertIn("<b>5</b> need you", box)
        self.assertIn('<a href="/">Open Queue</a>', box)
        self.assertIn('<a href="#history">History</a>', box)
        self.assertNotIn('<a class="row"', box)
        for name in ("Cache: cap it", "Chapter 3", "Gate: run verifiers", "Make the gate queue fair", "Lint sweep"):
            self.assertNotIn(name, box)
        self.assertIsNone(flow.render_part(self.tree(), self.events(), None, "needs"))

    def test_the_count_is_the_portals_however_many_there_are(self):
        inp = self.inputs()
        first = inp["asks"][0]
        inp["asks"] += [dict(first, id=f"{TOOLING}:extra{i}", key=f"extra{i}", question=f"Extra {i}?", priority=3)
                        for i in range(6)]
        inp["waiting"] = 11
        page = self.overview(inp)
        box = page[page.index('<section class="you card has-needs"'):page.index("</section>")]
        self.assertIn("<b>11</b> need you", box)
        self.assertNotIn("Extra", box)

    def test_nothing_needs_you(self):
        inp = self.inputs()
        inp["asks"], inp["waiting"] = [a for a in inp["asks"] if a["cat"] != "needs"], 0
        page = self.overview(inp)
        self.assertIn('<section class="you card clear"', page)
        self.assertIn("Nothing needs you", page)
        for mark in ("dchip c-needs", 'class="desk needs"', '<ul class="qlist c-needs"'):
            self.assertNotIn(mark, page)
        self.assertIn('<a href="/">Open Queue</a>', page)

    def test_a_folded_desk_says_what_needs_you_apart_from_fyis_and_notes(self):
        tree = self.tree()
        chips = flow.desk_chips(self.desk(tree))
        self.assertEqual(re.findall(r'<span class="dchip c-(\w+)">([^<]+)</span>', chips),
                         [("needs", "needs you 2"), ("fyi", "FYI 1"), ("yours", "your notes 1")])
        self.assertEqual(flow.desk_chips(self.desk(tree, "Admin / admin")), "")
        self.assertIn('class="desk needs"', flow.render_desk(self.desk(tree), flow.Ctx()))
        self.assertNotIn("needs", flow.busy_class(self.desk(tree, "Books / library")))

    def test_an_fyi_arrow_is_not_drawn_as_a_decision(self):
        inp = self.inputs()
        for a in inp["asks"]:
            a["asked_at"] = portal.iso(NOW_MS / 1000 - 30)
        page = self.overview(inp)
        data = json.loads(re.search(r'id="flow-data">(.*?)</script>', page, re.S).group(1))
        kinds = sorted(e["kind"] for e in data["events"] if e["kind"] in ("ask", "fyi"))
        self.assertEqual(kinds, ["ask"] * 5 + ["fyi"])


class Lists(World):


    def test_each_list_has_its_count(self):
        queues = self.desk(self.tree())["queues"]
        self.assertEqual([(q["key"], q["name"], q["cat"], q["total"]) for q in queues],
                         [("needs", "Needs you", "needs", 2), ("fyi", "FYI", "fyi", 1), ("notes", "Your notes", "yours", 1),
                          ("now", "Now", "work", 3), ("ready", "Ready to publish", "wait", 2),
                          ("waiting", "Waiting on owner", "wait", 1), ("next", "Next", "work", 4),
                          ("wrong", "Went wrong", "work", 2)])
        self.assertEqual(flow.counts_line(self.desk(self.tree())),
                         "9 live · Now 3 · Ready 2 · Waiting 1 · Next 4 · Went wrong 2")
        hq = self.tree()["hq"]
        self.assertEqual([(q["key"], q["total"]) for q in hq["queues"] if q["key"] in ("notes", "inbox")],
                         [("notes", 1), ("inbox", 1)])

    def test_an_empty_list_is_left_out_and_a_cut_one_says_how_many_more(self):
        inp = self.inputs()
        lst = next(d for d in inp["lists"] if d["path"] == TOOLING_DESK["path"])
        lst["next"] = {"total": 31, "truncated": True, "items": lst["next"]["items"]}
        lst["waiting_on_owner"] = {"total": 0, "truncated": False, "items": []}
        d = self.desk(self.tree(inp))
        nxt = next(q for q in d["queues"] if q["key"] == "next")
        self.assertEqual((nxt["total"], nxt["more"]), (31, 27))
        self.assertNotIn("waiting", [q["key"] for q in d["queues"]])
        self.assertIn("27 more in STATUS.md", flow.render_queues(d))

    def test_on_the_overview_every_list_is_closed(self):
        page = self.overview()
        lists = re.findall(r"<details class=\"q [^>]*>", page)
        self.assertGreater(len(lists), 30)
        self.assertFalse([x for x in lists if " open" in x])
        tooling = flow.render_desk(self.desk(self.tree()), flow.Ctx())
        self.assertNotIn("<details open", tooling)
        self.assertRegex(tooling, r'<summary><span class="qname">Now</span><span class="qn">3</span></summary>')

    def test_a_line_opens_its_pop_up_and_a_went_wrong_entry_is_plain(self):
        tooling = flow.render_queues(self.desk(self.tree()))
        self.assertIn(f'<a class="row" href="/flow?item={TOOLING}%5Egate" data-sheet="item={TOOLING}^gate">', tooling)
        self.assertIn(f'data-sheet="{ASK["cache-size"]}"', tooling)
        self.assertIn(f'data-sheet="note={flow_world.GATE_NOTE}"', tooling)
        wrong = tooling[tooling.index("Went wrong"):]
        self.assertIn('<div class="row plain">', wrong)
        self.assertNotIn("<a ", wrong)

    def test_the_desk_view_opens_the_list_a_link_names_and_marks_each_line(self):
        page = self.p.flow_page(NOW_MS / 1000, TOOLING, opened="now")
        opened = re.findall(r'<details class="q [^"]*" id="q-n[0-9a-f]+-(\w+)" open data-pin>', page)
        self.assertEqual(opened, ["now"])
        self.assertIn('<a class="row" id="i-gate"', page)
        self.assertEqual(len(re.findall(r"<details class=\"q [^>]*>", page)), 8)
        closed = self.p.flow_page(NOW_MS / 1000, TOOLING)
        self.assertNotIn("data-pin", closed)

    def test_a_closed_lists_lines_come_when_it_is_opened(self):
        page = self.p.flow_page(NOW_MS / 1000)
        self.assertNotIn('<a class="row" href="/flow?item=', page)
        self.assertIn(f'data-rows="/flow?desk={TOOLING}&amp;rows=now"', page)

        self.assertRegex(page, rf'<a href="/flow\?desk={TOOLING}&amp;q=now#q-n[0-9a-f]+-now">Show all 3</a>')
        part = self.p.flow_page(NOW_MS / 1000, TOOLING, rows="now")
        self.assertIn(f'data-sheet="item={TOOLING}^gate"', part)
        self.assertNotIn('id="i-gate"', part)

        desk = self.p.flow_page(NOW_MS / 1000, TOOLING)
        self.assertIn(f'data-rows="/flow?desk={TOOLING}&amp;rows=now&amp;a=1"', desk)
        self.assertIn('<a class="row" id="i-gate"', self.p.flow_page(NOW_MS / 1000, TOOLING, rows="now", anchored=True))

        self.assertNotIn('data-rows="/flow?rows=', page)
        self.assertIsNone(self.p.flow_page(NOW_MS / 1000, rows="notes"))
        self.assertIsNone(self.p.flow_page(NOW_MS / 1000, TOOLING, rows="nope"))
        self.assertIsNone(self.p.flow_page(NOW_MS / 1000, "green-bot:/nope", rows="now"))


class ItemLinks(World):


    def view(self, item, inp=None):
        inp = inp or self.inputs()
        tree = self.tree(inp)
        return flow.item_view(tree, inp, self.desk(tree), item)

    def without_envelope(self):

        inp = self.inputs()
        recs = []
        for r in inp["flow"]["journal"]:
            if r.get("cmd") in ("milestone", "ask", "answered", "withdrawn"):
                continue
            recs.append({k: v for k, v in r.items() if k not in ("v", "source", "parent", "result", "name", "ask")})
        inp["flow"]["journal"] = recs
        return inp

    def test_with_the_envelope_an_item_names_where_it_came_from_and_what_it_led_to(self):
        v = self.view("gate")
        self.assertEqual((v["text"], v["where"], v["state"]), ("Gate fix: queue order, toolbox#12", "Now", "open"))
        self.assertEqual(v["sources"], ["note:c1b2c3", "pr:example-org/toolbox#12"])
        self.assertEqual(v["prs"], [{"label": "example-org/toolbox#12", "href": "https://github.com/example-org/toolbox/pull/12"}])
        self.assertEqual([(m["name"], m["result"]) for m in v["milestones"]], [("draft-finished", "ok"), ("reviewed", "partial")])
        self.assertEqual([c["id"] for c in v["children"]], ["gatecheck"])
        self.assertEqual([s["name"] for s in v["workers"]], ["gate-fix"])
        self.assertEqual([a["key"] for a in v["asks"]], ["gate-merge"])
        self.assertEqual([r["cmd"] for r in v["chain"]], ["milestone", "milestone", "start", "move", "add"])
        child = self.view("gatecheck")
        self.assertEqual((child["parent"]["id"], child["parent"]["text"]), ("gate", "Gate fix: queue order, toolbox#12"))
        done = self.view("docs")
        self.assertEqual((done["state"], done["result"], done["note"]), ("done", "ok", "merged as toolbox#9"))

    def test_local_item_source_links_to_its_desk_item(self):
        inp = self.inputs()
        inp["flow"]["journal"].append(self.record(HOUR, None, "add", "followup", "Next", "Follow up",
                                                 source=["item:^gate"]))
        html = self.sheet("item", f"{TOOLING}^followup", inp)
        self.assertIn("Gate fix: queue order, toolbox#12", html)
        self.assertIn(f'data-sheet="item={TOOLING}^gate"', html)

    def test_a_link_naming_a_user_or_password_is_never_shown(self):
        inp = self.inputs()
        inp["flow"]["journal"].append(self.record(HOUR, None, "add", "lk", "Next", "Links", v=1, source=[
            "https://user:user9@example.invalid/a", "https://user10@example.invalid/b", "https:TOKEN3", "https://example.org/ok"]))
        html = self.sheet("item", f"{TOOLING}^lk", inp)
        self.assertNotIn("TOKEN", html)
        self.assertIn('href="https://example.org/ok"', html)

    def test_stale_sources_and_notes_respect_the_https_allowlist(self):
        data = self.world["hq"] / "data" / "flow.json"
        stale = json.loads(data.read_text())
        stale["flow"]["journal"].append(self.record(
            HOUR, None, "done", "links", "Next", "Links",
            note="From http://old.example.invalid/path", source=[
                "file:ftp://archive.example.invalid/doc",
                "https://example_test.invalid/doc",
                "https://docs.example:443/café?q=two+words",
            ]))
        data.write_text(json.dumps(stale))
        out = self.p.flow_page(NOW_MS / 1000, sheet=("item", f"{TOOLING}^links"), frag=True)
        for host in ("old.example.invalid", "archive.example.invalid", "example_test.invalid"):
            self.assertFalse(host in out)
        self.assertIn('href="https://docs.example:443/caf%C3%A9?q=two+words"', out)

    def test_the_flow_ask_and_asks_tab_use_the_same_link_policy(self):
        path = self.world["hq"] / "data" / "asks.json"
        data = json.loads(path.read_text())
        ask = next(a for a in data["asks"] if a["key"] == "gate-merge")
        ask["question"] = ("Review links\nhttps://example_test.invalid/doc\n"
                           "https://docs.example:443/café?q=two+words")
        path.write_text(json.dumps(data))
        ref = flow.ask_ref(ask["id"]).partition("=")[2]
        for page in (self.p.flow_page(NOW_MS / 1000, sheet=("ask", ref), frag=True),
                     self.p.item(ref, NOW_MS / 1000, frag=True), self.p.item(ref, NOW_MS / 1000, frag=False)):
            self.assertFalse("example_test.invalid" in page)
            self.assertIn("[redacted URL]", page)
            self.assertIn('href="https://docs.example:443/caf%C3%A9?q=two+words"', page)

    def test_without_the_envelope_the_pop_up_still_has_the_line_its_worker_its_ask_and_its_pr(self):
        inp = self.without_envelope()
        v = self.view("gate", inp)
        self.assertEqual((v["sources"], v["milestones"], v["children"], v["parent"]), ([], [], [], None))
        self.assertEqual([s["name"] for s in v["workers"]], ["gate-fix"])
        self.assertEqual([a["key"] for a in v["asks"]], ["gate-merge"])

        self.assertEqual(v["prs"], [{"label": "example-org/toolbox#12", "href": "https://github.com/example-org/toolbox/pull/12"}])
        self.assertEqual([r["cmd"] for r in v["chain"]], ["start", "move", "add"])
        self.assertIsNone(self.view("gatecheck", inp)["parent"])
        done = self.view("docs", inp)
        self.assertEqual((done["state"], done["result"], done["note"]), ("done", None, "merged as toolbox#9"))
        html = self.sheet("item", f"{TOOLING}^gate", inp)
        self.assertIn('href="https://github.com/example-org/toolbox/pull/12"', html)
        self.assertNotIn("Milestones", html)
        self.assertNotIn("Your note", html)

    def test_a_pr_is_a_link_only_when_the_line_or_another_names_its_repository(self):
        repos = {"toolbox": "example-org/toolbox", "wd": "example-org/demo-workspace-tools",
                 "demo-workspace-tools": "example-org/demo-workspace-tools"}
        prs = lambda text, **kw: [(p["label"], p["href"]) for p in flow.find_prs(text, **kw)]  # noqa: E731
        url = "https://github.com/example-org/toolbox/pull/14"
        self.assertEqual(prs(f"Cache {url}"), [("example-org/toolbox#14", url)])
        self.assertEqual(prs("x", sources=["pr:example-org/toolbox#12@abc123"]),
                         [("example-org/toolbox#12", "https://github.com/example-org/toolbox/pull/12")])
        self.assertEqual(prs("Lint toolbox#11", repos=repos),
                         [("example-org/toolbox#11", "https://github.com/example-org/toolbox/pull/11")])
        self.assertEqual(prs("Fix wd#7", repos=repos),
                         [("example-org/demo-workspace-tools#7", "https://github.com/example-org/demo-workspace-tools/pull/7")])
        self.assertEqual(prs("Lint toolbox#11"), [("toolbox#11", None)])
        self.assertEqual(prs("See #7 and PR#8", repos=repos), [("#7", None), ("#8", None)])
        self.assertEqual(prs(f"Cache {url}, draft #14"), [("example-org/toolbox#14", url)])
        self.assertEqual(prs("ready", labels=["toolbox#11"], repos=repos),
                         [("example-org/toolbox#11", "https://github.com/example-org/toolbox/pull/11")])
        self.assertEqual(prs("Entry #1 of 3 at example.org/a#b"), [("#1", None)])

    def test_the_repositories_known_come_only_from_full_names(self):
        tree = self.tree()
        self.assertEqual(tree["repos"], {"toolbox": "example-org/toolbox"})
        inp = self.without_envelope()
        for d in inp["lists"]:
            for i in d["now"]["items"]:
                i["text"] = i["text"].replace(flow_world.REPO + "/pull/14", "toolbox#14")
        for r in inp["flow"]["journal"] + inp["ready"]:
            for k in ("text", "line"):
                if r.get(k):
                    r[k] = r[k].replace(flow_world.REPO + "/pull/14", "toolbox#14")
        self.assertEqual(self.tree(inp)["repos"], {})
        self.assertEqual(self.view("gate", inp)["prs"], [{"label": "toolbox#12", "href": None}])
        self.assertIn("no link: the line does not name the repository", self.sheet("item", f"{TOOLING}^gate", inp))

        inp["flow"]["journal"].append(self.record(HOUR, None, "add", "z1", "Next", "https://github.com/one/toolbox/pull/1"))
        inp["flow"]["journal"].append(self.record(HOUR, None, "add", "z2", "Next", "https://github.com/two/toolbox/pull/2"))
        self.assertEqual(flow.known_repos(inp), {})

    def test_the_pop_up_links_the_pr_the_ask_the_status_line_the_note_and_the_worker(self):
        html = self.sheet("item", f"{TOOLING}^gate")
        self.assertIn("<h2 id=\"sheet-h\">Gate fix: queue order, toolbox#12</h2>", html)
        self.assertIn('href="https://github.com/example-org/toolbox/pull/12" target="_blank" rel="noopener noreferrer"', html)
        self.assertIn(f'data-sheet="{ASK["gate-merge"]}"', html)
        self.assertIn(f'href="/item/{ASK["gate-merge"][4:]}"', html)
        self.assertIn(f'href="/flow?desk={TOOLING}&amp;q=now#i-gate"', html)
        self.assertIn(f'data-sheet="note={flow_world.GATE_NOTE}"', html)
        self.assertIn(f'data-sheet="agent={self.addr["gate-fix"]}"', html)
        self.assertIn(f'data-sheet="item={TOOLING}^gatecheck"', html)
        text = text_of(html)
        self.assertIn("draft-finished (ok), reviewed (partial)", text)
        self.assertRegex(text, r"milestone\s+reviewed: partial · one test is flaky\s+by verify-gate")
        self.assertIn("open: answer it here", text)

        served = self.p.flow_page(NOW_MS / 1000, sheet=("item", f"{TOOLING}^gate"), frag=True)
        self.assertIn(f'href="/item/{portal.item_id(TOOLING + ":gate-merge")}" data-sheet="{ASK["gate-merge"]}"', served)

    def test_ready_work_shows_its_prs_its_ask_and_the_document_attached_to_it(self):
        v = self.view("cache")
        self.assertEqual(v["prs"], [{"label": "example-org/toolbox#14", "href": "https://github.com/example-org/toolbox/pull/14"}])
        self.assertEqual([a["key"] for a in v["asks"]], ["cache-size"])
        self.assertEqual([(d["name"], d["href"]) for d in v["attached"]], [("cache-plan.md", "/doc/" + flow_world.DOC)])
        html = self.sheet("item", f"{TOOLING}^cache")
        self.assertIn(f'href="/doc/{flow_world.DOC}"', html)
        self.assertRegex(text_of(html), r"Ready to publish\s+since .* · asked")
        lint = self.view("lint")
        self.assertEqual((lint["chain"], lint["prs"][0]["href"]), ([], "https://github.com/example-org/toolbox/pull/11"))
        self.assertIn("not asked yet", text_of(self.sheet("item", f"{TOOLING}^lint")))

    def test_a_project_document_is_shown_as_its_path_and_never_as_a_link(self):
        v = self.view("flow2")
        self.assertEqual(v["docs"], [{"path": "/opt/demo/desks/tooling/projects/flow-v2/DESIGN.md", "note": "at a1b2c3d"},
                                     {"path": "/opt/demo/desks/tooling/projects/flow-v2/BRIEF.md", "note": ""},
                                     {"path": "/opt/demo/desks/tooling/projects/flow-v2/STATUS.md", "note": ""}])
        html = self.sheet("item", f"{TOOLING}^flow2")
        self.assertIn("The portal serves no files of a desk", html)
        for href in re.findall(r'href="([^"]+)"', html):
            self.assertNotIn("projects/", href)
        self.assertIn('<div class="row plain"><span class="pri p0">Path</span>'
                      '<span class="rtitle">/opt/demo/desks/tooling/projects/flow-v2/BRIEF.md</span>', html)
        self.assertIn('href="https://example.org/flow-notes" target="_blank" rel="noopener noreferrer"', html)

        tree = self.tree()
        water = self.desk(tree, "Garden / water")
        self.assertEqual([d["path"].rsplit("/", 1)[-1] for d in flow.project_docs(water, "Fix the drip timer")],
                         ["BRIEF.md", "STATUS.md", "DESIGN.md"])
        self.assertEqual(flow.project_docs(self.desk(tree), "No project here, only a/projects.md"), [])

    def test_a_line_cut_by_the_lists_says_so(self):
        inp = self.inputs()
        lst = next(d for d in inp["lists"] if d["path"] == TOOLING_DESK["path"])
        lst["now"]["items"][1]["text"] = "Search box " + "x" * 140 + "…"
        self.assertIn("first 160 characters", self.sheet("item", f"{TOOLING}^search", inp))

    def test_a_line_neither_the_lists_nor_the_journal_have_opens_nothing(self):
        self.assertIsNone(self.sheet("item", f"{TOOLING}^nope"))
        self.assertIsNone(self.sheet("item", "hub-node:/opt/demo/desks/none^gate"))
        self.assertIsNone(self.sheet("item", f"{TOOLING}^../../etc"))
        self.assertIsNone(self.sheet("item", "gate"))
        self.assertIsNone(self.sheet("ask", "nope"))
        self.assertIsNone(self.sheet("ask", f"{TOOLING}:cache-size"))
        self.assertIsNone(self.sheet("note", "0" * 24))
        self.assertIsNone(self.sheet("handup", "../../etc/passwd"))
        self.assertIsNone(self.sheet("agent", "hub-node/t9z"))

    def test_an_asks_pop_up_has_its_text_its_level_and_the_line_it_blocks(self):
        html = self.sheet(*ASK["cache-size"].split("="))
        text = text_of(html)
        self.assertIn("Needs you · Urgent · Tooling / tooling", text)
        self.assertIn("Urgent: money, the disk bill doubles on Monday", text)
        self.assertIn("The warm-up fills the disk", text)
        self.assertIn(">Open it</a>", html)
        self.assertNotIn("<form", html)
        self.assertIn(f'data-sheet="item={TOOLING}^cache"', html)
        self.assertIn(f'data-sheet="agent={self.addr["cache-warm"]}"', html)
        self.assertIn(f'href="/doc/{flow_world.DOC}"', html)
        fyi = text_of(self.sheet(*ASK["gate-order"].split("=")))
        self.assertIn("FYI · nothing to decide", fyi)
        self.assertIn("Open it", fyi)

        served = self.p.flow_page(NOW_MS / 1000, sheet=tuple(ASK["cache-size"].split("=")), frag=True)
        self.assertIn('<form class="answer" method="post" action="/answer"', served)
        self.assertIn(f'name="ask" value="{TOOLING}:cache-size"', served)
        self.assertRegex(served, r'name="token" value="[^"]+"')
        self.assertNotIn(">Open it</a>", served)

    def test_a_notes_pop_up_has_its_title_where_it_went_and_what_it_became(self):
        html = self.sheet("note", flow_world.GATE_NOTE)
        text = text_of(html)
        self.assertIn("Make the gate queue fair", text)
        self.assertIn("Passed to Tooling / tooling-lead", text)
        self.assertIn(f'data-sheet="item={TOOLING}^gate"', html)
        self.assertIn(f'data-sheet="agent={self.addr["tooling-lead"]}"', html)
        self.assertIn(f'href="/#n-{flow_world.GATE_NOTE}"', html)
        self.assertRegex(text, r"note passed on\s+HQ → tooling-lead")

    def test_a_hand_up_opens_its_body_only_in_its_pop_up(self):
        page = self.everything(self.inputs())
        self.assertIn("Price list needs a currency rule", page)
        self.assertNotIn("visitors from abroad", page)
        file = "2026-12-05-green-bot-shop-price-list-needs-a-currency.md"
        self.assertIn(f'data-sheet="handup={file}"', page)
        html = self.sheet("handup", file)
        self.assertIn("visitors from abroad", html)
        self.assertIn(f'data-sheet="agent={self.addr["shop-lead"]}"', html)


class Agents(World):


    def item(self, name, inp=None):
        inp = inp or self.inputs()
        tree = self.tree(inp)
        return flow.agent_item(tree, self.addr[name], self.events(inp))

    def test_the_line_a_session_works_on(self):
        self.assertEqual(self.item("gate-fix"), ("gate", "desk spawn --item"))
        self.assertEqual(self.item("flow-tab"), ("flow2", "its start record"))
        self.assertEqual(self.item("schedule"), ("jan", "the line it last picked up"))
        self.assertEqual(self.item("verify-gate"), (None, None))

        self.assertEqual(self.item("tooling-lead"), (None, None))

    def test_the_label_wins_over_the_journal_and_a_label_that_is_no_id_is_dropped(self):
        inp = self.inputs()
        inp["flow"]["journal"].append(self.record(MINUTE, self.addr["tooling-lead"], "start", "perf",
                                                  worker=self.addr["gate-fix"]))
        self.assertEqual(self.item("gate-fix", inp)[0], "gate")
        for s in inp["sessions"]:
            if s["address"] == self.addr["gate-fix"]:
                s["item"] = "<b>not an id</b>"
        self.assertEqual(self.item("gate-fix", inp), ("perf", "its start record"))
        self.assertNotIn("not an id", self.overview(inp))

    def test_its_activity_is_what_it_sent_got_and_did_newest_first(self):
        inp = self.inputs()
        tree = self.tree(inp)
        v = flow.agent_view(tree, inp, self.events(inp), self.addr["gate-fix"])
        self.assertEqual([(ev["kind"], ev["who"], ev["whom"]) for ev in v["activity"]],
                         [("message", "verify-gate", "gate-fix"), ("message", "gate-fix", "verify-gate"),
                          ("ask", "gate-fix", "you"), ("message", "tooling-lead", "gate-fix"),
                          ("milestone", "gate-fix", "tooling"), ("pickup", "tooling", "gate-fix")])
        ages = [NOW_MS - ev["at_ms"] for ev in v["activity"]]
        self.assertEqual(ages, sorted(ages))
        self.assertEqual((v["parent"]["name"], [a["key"] for a in v["asks"]], v["item_text"]),
                         ("tooling-lead", ["gate-merge"], "Gate fix: queue order, toolbox#12"))
        lead = flow.agent_view(tree, inp, self.events(inp), self.addr["tooling-lead"])
        self.assertIn(("routed", "HQ", "tooling-lead"), [(ev["kind"], ev["who"], ev["whom"]) for ev in lead["activity"]])
        self.assertLessEqual(len(lead["activity"]), flow.ACTIVITY_SHOWN)

    def test_the_pop_up_says_role_parent_status_desk_item_and_activity_with_times(self):
        html = self.p.flow_page(NOW_MS / 1000, sheet=("agent", self.addr["gate-fix"]), frag=True)
        text = text_of(html)
        for said in ("Session · Tooling / tooling", "Role worker", "Status working", "Desk Tooling / tooling",
                     "Started by tooling-lead", "Works on ^gate: Gate fix: queue order, toolbox#12 (from desk spawn --item)",
                     "Recent activity", "their text is not kept"):
            self.assertIn(said, re.sub(r"\s+", " ", text))
        self.assertIn(f'data-sheet="item={TOOLING}^gate"', html)
        self.assertIn(f'data-sheet="agent={self.addr["tooling-lead"]}"', html)
        self.assertIn(f'data-sheet="agent={self.addr["verify-gate"]}"', html)
        self.assertIn(f'data-sheet="{ASK["gate-merge"]}"', html)
        self.assertIn('href="https://herdr.example/hub-node/', html)
        rows = re.findall(r'<li class="hrow ev c-(\w+) k-(\w+)".*?<time datetime="([^"]+)">([^<]+)</time> · ([^<]+)</span>',
                          html, re.S)
        self.assertEqual([r[1] for r in rows], ["message", "message", "ask", "message", "milestone", "pickup"])
        self.assertEqual(rows[0][2:], (portal.iso((NOW_MS - 12 * MINUTE) / 1000), "Dec 5, 11:34 PST",
                                       "12 min ago · Tooling / tooling"))
        self.assertEqual([r[2] for r in rows], sorted((r[2] for r in rows), reverse=True))

    def test_a_session_with_nothing_recorded_says_so(self):
        text = text_of(self.sheet("agent", self.addr["lint-sweep"]))
        self.assertIn("Not recorded: it was not started for a STATUS line", text)
        self.assertIn("Nothing recorded for it in the last 7 days", text)


class History(World):


    def test_every_line_has_a_kind_who_to_whom_a_time_and_a_filter(self):
        ev = self.events()
        self.assertEqual(flow.history(ev)[1], {"needs": 5, "fyi": 1, "yours": 6, "bots": 8, "work": 17})
        for x in ev:
            self.assertIn(x["cat"], dict(flow.CATS))
            self.assertTrue(x["label"] and x["whom"] and x["at_ms"], x)
        lines, _ = flow.history(ev)
        self.assertEqual([x["at_ms"] for x in lines], sorted((x["at_ms"] for x in lines), reverse=True))
        self.assertEqual({(x["label"], x["cat"]) for x in ev if x["kind"] == "ask"},
                         {("asks you", "needs"), ("FYI", "fyi")})
        self.assertEqual({x["cat"] for x in ev if x["kind"] in ("note", "routed", "answer")}, {"yours"})
        self.assertEqual({x["cat"] for x in ev if x["kind"] in ("message", "handup")}, {"bots"})
        self.assertEqual({x["cat"] for x in ev if x["kind"] in ("pickup", "done", "ready", "milestone", "status", "asklog")},
                         {"work"})

    def test_it_reaches_back_a_week_past_the_arrows(self):
        page = self.p.flow_page(NOW_MS / 1000, hfilter="all")
        hist = page[page.index('<section class="hist"'):]
        rows = re.findall(r'<li class="hrow ev c-(\w+) k-(\w+)" data-ev="[^"]*">(.*?)</li>', hist, re.S)
        self.assertEqual(len(rows), 37)
        oldest = text_of(rows[-1][2])
        self.assertRegex(oldest, r"note\s+You → HQ\s+Make the gate queue fair\s+Dec 2, 12:46 PST\s+· 3.0 d ago · HQ / Headquarters")
        two_days = next(text_of(r[2]) for r in rows if "hq → tooling-lead" in text_of(r[2]))
        self.assertRegex(two_days, r"message\s+hq → tooling-lead\s+Dec 3, 09:46 PST\s+· 2.1 d ago · Tooling / tooling")
        self.assertEqual(len(set(re.findall(r'data-ev="(e[0-9a-f]{12})"', hist))), 37)
        data = json.loads(re.search(r'id="flow-data">(.*?)</script>', page, re.S).group(1))
        self.assertLess(len(data["events"]), 6)

    def test_older_than_a_week_is_dropped_but_an_open_ask_is_kept(self):
        inp = self.inputs()
        inp["flow"]["messages"].append(self.message(8 * DAY, self.addr["tooling-lead"], self.addr["gate-fix"]))
        inp["flow"]["journal"].append(self.record(9 * DAY, self.addr["tooling-lead"], "add", "old", "Next", "An old line"))
        for a in inp["asks"]:
            if a["key"] == "trip":
                a["asked_at"] = portal.iso((NOW_MS - 30 * DAY) / 1000)
        ev = self.events(inp)
        self.assertFalse([x for x in ev if NOW_MS - x["at_ms"] > flow.HISTORY_MS and x["kind"] != "ask"])
        self.assertEqual([x["text"] for x in ev if NOW_MS - x["at_ms"] > flow.HISTORY_MS], ["Book the cabin for March?"])

    def test_each_filter_keeps_its_newest_lines_and_says_when_it_cut(self):
        inp = self.inputs()
        a, b = self.addr["gate-fix"], self.addr["verify-gate"]
        inp["flow"]["messages"] = [self.message(i * MINUTE, a, b) for i in range(1, 91)]
        ev = self.events(inp)
        lines, counts = flow.history(ev)
        self.assertEqual(counts["bots"], 91)
        self.assertEqual(len([x for x in lines if x["cat"] == "bots"]), flow.HISTORY_PER_CAT)
        self.assertEqual(len([x for x in lines if x["cat"] == "work"]), counts["work"])
        page = self.overview(inp, hfilter="all")
        self.assertIn("The newest 60 lines of each filter are listed", page)
        self.assertIn('Bot to bot <span class="qn">91</span>', page)

    def test_the_filters_are_links_and_the_server_applies_the_one_asked_for(self):
        page = self.overview()
        chips = re.findall(r'<a class="hf[^"]*" href="([^"]+)" data-f="(\w*)"( aria-current="true")?>\s*([^<]+?) <span class="qn">(\d+)',
                           page)
        self.assertEqual([(c[1], c[3], c[4], bool(c[2])) for c in chips],
                         [("", "All", "37", True), ("needs", "Needs you", "5", False), ("fyi", "FYI", "1", False),
                          ("yours", "Your notes", "6", False), ("bots", "Bot to bot", "8", False),
                          ("work", "Desk work", "17", False)])
        self.assertEqual(chips[4][0], "/flow?h=bots#history")
        self.assertNotIn("data-f=", re.search(r'<section class="hist"[^>]*>', page).group(0))
        chosen = self.overview(hfilter="bots")
        self.assertIn('<section class="hist" id="history" aria-label="History" data-f="bots">', chosen)
        self.assertRegex(chosen, r'data-f="bots" aria-current="true"')
        self.assertNotIn("data-f=", re.search(r'<section class="hist"[^>]*>', self.overview(hfilter="<x>")).group(0))

        self.assertIn(".hist[data-f=bots] .hrow:not(.c-bots)", flow.STYLE)
        desk = self.desk_page(hfilter="needs")
        self.assertIn(f'href="/flow?desk={TOOLING}&amp;h=yours#history"', desk)

    def test_the_lines_come_only_when_asked_for_and_the_counts_are_always_there(self):
        page = self.p.flow_page(NOW_MS / 1000)
        hist = page[page.index('<section class="hist"'):]
        self.assertNotIn('class="hrow', hist)
        self.assertIn('Bot to bot <span class="qn">8</span>', hist)
        self.assertIn('<div class="hbody" data-hist="/flow?hist=1">', hist)
        self.assertIn('<a href="/flow?h=all#history">Show the 37 lines</a>', hist)
        part = self.p.flow_page(NOW_MS / 1000, hist=True)
        full = self.p.flow_page(NOW_MS / 1000, hfilter="all")
        self.assertEqual(part, re.search(r'<ol class="hlist">.*?</ol>', full, re.S).group(0))
        desk = self.p.flow_page(NOW_MS / 1000, TOOLING)
        self.assertIn(f'data-hist="/flow?desk={TOOLING}&amp;hist=1"', desk)
        self.assertNotIn("Gate fix", self.p.flow_page(NOW_MS / 1000, "green-bot:/opt/demo/desks/garden/visits", hist=True))

    def test_an_empty_filter_says_so(self):
        inp = self.inputs()
        inp["asks"] = [a for a in inp["asks"] if a["cat"] == "needs"]
        self.assertIn("Nothing under FYI in the last 7 days.", self.overview(inp, hfilter="fyi"))

    def test_a_line_opens_the_pop_up_of_what_it_is_about(self):
        page = self.overview(hfilter="all")
        hist = page[page.index('<section class="hist"'):]
        row = lambda needle: next(r for r in re.findall(r"<li class=\"hrow ev.*?</li>", hist, re.S) if needle in r)  # noqa: E731
        self.assertIn(f'data-sheet="{ASK["cache-size"]}"', row("Cache: cap it"))
        self.assertIn(f'data-sheet="item={TOOLING}^gate"', row("draft-finished"))
        self.assertIn(f'data-sheet="note={flow_world.GATE_NOTE}"', row("HQ → tooling-lead"))
        self.assertIn(f'data-sheet="agent={self.addr["verify-gate"]}"', row("gate-fix → verify-gate"))
        self.assertIn(f'data-sheet="agent={self.addr["tooling-lead"]}"', row("ended session"))
        self.assertRegex(row("ask answered"), r'<div class="hlink">')

    def test_a_desks_view_has_only_its_own_history(self):
        page = self.p.flow_page(NOW_MS / 1000, "green-bot:/opt/demo/desks/garden/visits", hfilter="all")
        hist = text_of(page[page.index('<section class="hist"'):])
        self.assertRegex(hist, r"done\s+booking-fix → visits\s+Booking form fix")
        self.assertNotIn("Gate fix", hist)
        self.assertIn("at this desk", hist)
        tooling = text_of(self.p.flow_page(NOW_MS / 1000, TOOLING, hfilter="all"))
        self.assertIn("Verifiers run before builds", tooling)
        self.assertRegex(tooling, r"note passed on\s+HQ → tooling-lead\s+Make the gate queue fair")
        self.assertIsNone(self.p.flow_page(NOW_MS / 1000, "green-bot:/nope"))

    def test_the_journal_of_asks_names_a_closed_ask_and_skips_an_open_one(self):
        inp = self.inputs()
        lead = self.addr["tooling-lead"]
        inp["flow"]["journal"] += [self.record(2 * HOUR, lead, "ask", None, v=1, ask="cache-size"),
                                   self.record(3 * HOUR, lead, "ask", None, v=1, ask="old-key"),
                                   self.record(HOUR, lead, "withdrawn", None, v=1, ask="old-key")]
        logs = [(x["label"], x["text"]) for x in self.events(inp) if x["kind"] == "asklog"]
        self.assertEqual(logs, [("ask answered", "Gate: call the queue a line?"),
                                ("ask opened (closed since)", "ask old-key"), ("ask withdrawn", "ask old-key")])


class EventMapping(World):
    def by_kind(self, events):
        out = {}
        for ev in events:
            out.setdefault(ev["kind"], []).append(ev)
        return out

    def test_each_source_maps_to_one_kind_and_direction(self):
        tree = self.tree()
        ev = self.by_kind(self.events())
        hq, a, tooling = tree["hq"]["id"], self.addr, "d:" + TOOLING
        self.assertEqual([(e["src"], e["dst"]) for e in ev["handup"]], [(f"s:{a['shop-lead']}", hq)])
        self.assertEqual({(e["src"], e["dst"]) for e in ev["ask"]},
                         {(f"s:{a['bed-map']}", "you"), (f"s:{a['chapters']}", "you"), (f"s:{a['cache-warm']}", "you"),
                          (f"s:{a['gate-fix']}", "you"), (f"s:{a['tooling-lead']}", "you"),
                          ("d:mac:/opt/demo/desks/life", "you")})
        self.assertEqual([(e["src"], e["dst"]) for e in ev["note"]], [("you", hq)] * 3)
        self.assertEqual([(e["src"], e["dst"]) for e in ev["routed"]],
                         [(hq, f"s:{a['tooling-lead']}"), (hq, f"s:{a['library-lead']}")])
        self.assertEqual([(e["src"], e["dst"]) for e in ev["message"]][-3:],
                         [(f"s:{a['gate-fix']}", f"s:{a['verify-gate']}"), (f"s:{a['verify-gate']}", f"s:{a['gate-fix']}"),
                          (f"s:{a['tooling-lead']}", f"s:{a['flow-tab']}")])
        self.assertEqual([(e["src"], e["dst"]) for e in ev["pickup"]][-2:],
                         [("d:blue-bot:/opt/demo/desks/books/club", f"s:{a['schedule']}"), (tooling, f"s:{a['flow-tab']}")])
        self.assertEqual([(e["src"], e["dst"]) for e in ev["done"]],
                         [(f"s:{a['api-docs']}", tooling), (f"s:{a['booking-fix']}", "d:green-bot:/opt/demo/desks/garden/visits"),
                          (f"s:{a['docs-pass']}", tooling)])
        self.assertEqual([(e["src"], e["dst"]) for e in ev["ready"]], [(tooling, "you")])
        self.assertEqual([(e["src"], e["dst"]) for e in ev["answer"]], [("you", tooling)])
        self.assertEqual({(e["src"], e["dst"]) for e in ev["milestone"] + ev["status"] + ev["asklog"]}, {(None, tooling)})

    def test_an_answer_goes_from_you_to_the_desk_that_asked(self):
        inp = self.inputs()
        inp["answers"] = [{"id": "x" * 24, "ask_id": "green-bot:/opt/demo/desks/garden/planner:bed-map-ok",
                           "at_ms": NOW_MS - 1000, "question": "Bed map: keep the north bed?"}]
        ev = self.by_kind(self.events(inp))["answer"]
        self.assertEqual([(e["src"], e["dst"]) for e in ev], [("you", "d:green-bot:/opt/demo/desks/garden/planner")])
        self.assertEqual(ev[0]["ref"], flow.ask_ref("green-bot:/opt/demo/desks/garden/planner:bed-map-ok"))

    def test_a_new_session_arrives_from_whoever_started_it(self):
        a = self.addr
        ev = self.by_kind(self.events(spawned=[(a["bed-map-check"], NOW_MS - 2000), (a["seed-order"], NOW_MS - 1000)]))
        self.assertEqual([(e["src"], e["dst"]) for e in ev["spawn"]],
                         [(f"s:{a['bed-map']}", f"s:{a['bed-map-check']}"),
                          (f"s:{a['planner-lead']}", f"s:{a['seed-order']}")])

    def test_status_changes_flash_without_an_arrow(self):
        inp = self.inputs()
        inp["flow"]["journal"].append({"desk": {"machine": "blue-bot", "path": "/opt/demo/desks/books/notes"},
                                       "at": portal.iso(NOW_MS / 1000 - 5), "by": None, "cmd": "edit",
                                       "id": "q", "section": "Next", "from": None, "text": "x"})
        ev = [e for e in self.by_kind(self.events(inp))["status"] if e["item"] == "q"]
        self.assertEqual([(e["src"], e["dst"], e["flash"], e["label"], e["text"]) for e in ev],
                         [(None, "d:blue-bot:/opt/demo/desks/books/notes", "d:blue-bot:/opt/demo/desks/books/notes",
                           "reworded", "Next: x")])

    def test_journal_kinds(self):
        k = flow.journal_kind
        self.assertEqual(k({"cmd": "add", "section": "Now"}), "pickup")
        self.assertEqual(k({"cmd": "move", "section": "Now", "from": "Next"}), "pickup")
        self.assertEqual(k({"cmd": "add", "section": "Now/Ready to publish"}), "ready")
        self.assertEqual(k({"cmd": "done", "section": "Now"}), "done")
        self.assertEqual(k({"cmd": "done", "section": "Live sessions"}), "status")
        self.assertEqual(k({"cmd": "add", "section": "Next"}), "status")
        self.assertEqual(k({"cmd": "start", "worker": "hub-node/t2"}), "pickup")
        self.assertEqual(k({"cmd": "start"}), "status")
        self.assertEqual(k({"cmd": "milestone", "name": "reviewed"}), "milestone")
        self.assertEqual(k({"cmd": "answered", "ask": "k"}), "asklog")
        self.assertEqual(k({"cmd": "answered"}), "status")

    def test_one_arrow_per_path_and_never_the_history(self):
        ev = [{"id": "1", "kind": "message", "at_ms": NOW_MS - 140_000, "src": "s:a", "dst": "s:b"},
              {"id": "2", "kind": "message", "at_ms": NOW_MS - 10_000, "src": "s:a", "dst": "s:b"},
              {"id": "3", "kind": "message", "at_ms": NOW_MS - 400_000, "src": "s:c", "dst": "s:b"},
              {"id": "4", "kind": "message", "at_ms": NOW_MS - 20_000, "src": "s:b", "dst": "s:a"},
              {"id": "5", "kind": "status", "at_ms": NOW_MS - 1_000, "src": None, "dst": "s:a"}]
        self.assertEqual([e["id"] for e in flow.arrows(ev, NOW_MS)], ["4", "2"])
        self.assertEqual([e["id"] for e in flow.flashes(ev, NOW_MS)], ["1", "2", "4", "5"])

    def test_the_page_animates_only_the_arrow_window(self):
        page = self.p.flow_page(NOW_MS / 1000)
        data = json.loads(re.search(r'id="flow-data">(.*?)</script>', page, re.S).group(1))
        self.assertEqual(data["arrow_ms"], flow.ARROW_MS)
        self.assertTrue(all(NOW_MS - e["at"] < flow.ARROW_MS for e in data["events"]))
        self.assertEqual(sorted((e["kind"], e["say"]) for e in data["events"]),
                         [("message", "Message from tooling-lead to flow-tab"),
                          ("pickup", "flow-tab started on: Flow tab: pop-ups and history (projects/flow-v2/BRIEF.md)"),
                          ("pickup", "schedule picked up: Club invite for January")])
        self.assertEqual(set(data["events"][0]), {"id", "kind", "label", "at", "src", "dst", "say"})
        for e in data["events"]:
            self.assertIn(f'id="{e["dst"]}"', page)
            if e["src"]:
                self.assertIn(f'id="{e["src"]}"', page)
        desk = self.p.flow_page(NOW_MS / 1000, TOOLING)
        data = json.loads(re.search(r'id="flow-data">(.*?)</script>', desk, re.S).group(1))
        self.assertEqual(len(data["events"]), 2)
        for e in data["events"]:
            self.assertIn(f'id="{e["dst"]}"', desk)
            self.assertIn(f'id="{e["src"]}"', desk)


class Privacy(World):


    def test_retained_meeting_wording_and_links_in_portal_views(self):
        now = NOW_MS / 1000
        title = "Meeting review: 2026-12-03 Earlier folder title"
        body = "Read meetings/2026-12-03/earlier-folder-title/review.json."
        key = "review-2026-12-03-earlier-folder-title"
        ask_id = f"{TOOLING}:{key}"
        ask = dict(self.inputs()["asks"][0], id=ask_id, key=key, kind="review",
                   question=f"{title}\n\n{body}", review={"meeting": "2026-12-03/earlier-folder-title"})
        nonce = "a" * 24
        saved = dict(ask, id=nonce, ask_id=ask_id, answer="Owner's answer", at_ms=NOW_MS - HOUR,
                     at=portal.iso(now - 3600))
        detail = "Delivered with meetings/2026-12-03/earlier-folder-title/review.json."
        prior = {"id": nonce, "state": "delivered", "detail": detail}
        data = self.cfg.hq / "data"

        def views():
            [current], _ = portal.read_asks(self.cfg.hq)
            delivery = portal.read_delivery(self.cfg.hq)
            _, result = portal.answer_state(saved, delivery, now)
            return (portal.render_queue_row(current, now), portal.render_item_body(current, now, "token"),
                    portal.render_answer(saved, delivery, now, None),
                    portal.render_answered_item(saved, now, None, None, result))

        for stamp in (now - 1, now):
            (data / "asks.json").write_text(json.dumps({"asks": [ask], "generated_at": portal.iso(stamp)}))
            (data / "answers.json").write_text(json.dumps({"answers": [prior], "generated_at": portal.iso(stamp)}))
            queue, sheet, recent, answered = views()
            self.assertIn(title, text_of(queue))
            self.assertIn(f"/item/{portal.item_id(ask_id)}", queue)
            self.assertIn(body, text_of(sheet))
            for receipt in (recent, answered):
                self.assertIn(title, text_of(receipt))
                self.assertIn(detail, text_of(receipt))
        self.assertEqual(flow.ask_title(ask), "Meeting review of 2026-12-03")

    def test_a_message_between_sessions_has_no_text_even_if_the_data_carried_one(self):
        inp = self.inputs()
        for i, m in enumerate(inp["flow"]["messages"]):
            m.update(text=f"SECRET-TEXT-{i}", body="SECRET-BODY", message="SECRET-MSG", subject="SECRET-SUBJECT")
        everything = self.everything(inp)
        self.assertNotIn("SECRET", everything)
        messages = [ev for ev in self.events(inp) if ev["kind"] == "message"]
        self.assertEqual(len(messages), 7)
        self.assertEqual({ev["text"] for ev in messages}, {None})
        self.assertTrue(all(re.fullmatch(r"Message from [\w-]+( session)? to [\w-]+", ev["say"]) for ev in messages),
                        [ev["say"] for ev in messages])
        rows = re.findall(r'<li class="hrow ev c-bots k-message".*?</li>', self.overview(inp, hfilter="all"), re.S)
        self.assertEqual(len(rows), 7)
        for r in rows:
            self.assertIn('<span class="htext"></span>', r)

    def test_a_sender_that_is_no_session_of_the_page_is_never_shown_by_its_string(self):
        inp = self.inputs()
        to = self.addr["flow-tab"]
        forged = ["password=hunter2;NOTE", "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "sk-live-51Habc/t1",
                  "x" * 40 + "/t1", "<script>alert(1)</script>", "hub-node/t1 and more"]
        inp["flow"]["messages"] += [self.message(3000 + i, f, to) for i, f in enumerate(forged)]
        inp["flow"]["messages"].append(self.message(2000, self.addr["tooling-lead"], "password=hunter2"))
        inp["flow"]["journal"].append(self.record(1000, "token=abc123secret", "add", "tok", "Next", "A line"))
        inp["flow"]["journal"].append(self.record(900, self.addr["tooling-lead"], "start", "tok",
                                                  worker="token=abc123secret"))
        everything = self.everything(inp, [("agent", f) for f in forged] + [("item", f"{TOOLING}^tok")])
        for bad in ("hunter2", "ghp_", "sk-live", "x" * 40, "alert(1)", "and more", "abc123secret"):
            self.assertNotIn(bad, everything)
        said = [ev["who"] for ev in self.events(inp) if ev["kind"] == "message" and ev["whom"] == "flow-tab"]
        self.assertEqual(said.count("a session"), len(forged))
        self.assertEqual([ev["whom"] for ev in self.events(inp) if ev["kind"] == "message"][-1], "a session")
        self.assertIn("Message from a session to flow-tab", self.overview(inp))
        for f in forged:
            self.assertIsNone(self.sheet("agent", f, inp))

    def test_a_session_that_ended_is_named_by_its_address_only_on_a_machine_hq_knows(self):
        inp = self.inputs()
        to = self.addr["flow-tab"]
        inp["flow"]["messages"] += [self.message(3000, "hub-node/t9y", to), self.message(2000, "evil-box/t1", to)]
        who = [ev["who"] for ev in self.events(inp) if ev["kind"] == "message" and ev["whom"] == "flow-tab"][-2:]
        self.assertEqual(who, ["ended session hub-node/t9y", "a session"])
        self.assertNotIn("evil-box", self.everything(inp))

    def test_a_desk_or_machine_hq_does_not_know_is_dropped(self):
        inp = self.inputs()
        before = len(self.events(inp))
        far = {"machine": "evil-box", "path": "/srv/x"}
        inp["flow"]["messages"].append(self.message(1000, "evil-box/t1", "evil-box/t2", far))
        inp["flow"]["journal"].append(dict(self.record(1000, "evil-box/t1", "add", "a1", "Now", "Their line"), desk=far))
        self.assertEqual(len(self.events(inp)), before)
        everything = self.everything(inp)
        for bad in ("Their line", "/srv/x", "evil-box"):
            self.assertNotIn(bad, everything)
        self.assertIsNone(self.sheet("item", "evil-box:/srv/x^a1", inp))

    def test_a_meeting_review_is_named_by_its_date_and_nothing_else(self):
        inp = self.inputs()
        key = "review-2026-12-03-pantry-crew"
        review = dict(inp["asks"][0], id=f"{TOOLING}:{key}", key=key, kind="review", cat="needs",
                      question="Meeting review: 2026-12-03 pantry crew\nSECRET-AGENDA: who gets the keys",
                      options=["A: SECRET-OPTION"], blocks="SECRET-BLOCKS ^gate", recommend="SECRET-REC",
                      urgent={"reason": "money", "why": "SECRET-WHY"},
                      docs=[{"name": "SECRET-DOC.md", "href": "/doc/x.md"}],
                      review={"meeting": "2026-12-03/pantry-crew", "items": [{"id": "i1", "text": "SECRET-ITEM"}]})
        inp["asks"].append(review)
        inp["answers"].append({"id": "y" * 24, "ask_id": review["id"], "item": "i1", "at_ms": NOW_MS - 5000,
                               "question": "SECRET-ANSWERED-ITEM"})
        lead, closed = self.addr["tooling-lead"], "review-2026-11-30-budget-talk"
        inp["answers"].append({"id": "z" * 24, "ask_id": f"{TOOLING}:{closed}", "at_ms": NOW_MS - 9000,
                               "question": "SECRET-CLOSED-QUESTION"})
        inp["flow"]["journal"] += [
            self.record(HOUR, lead, "add", "mt", "Next", "Follow up", v=1,
                        source=["meeting:2026-12-03/pantry-crew", f"ask:{key}", f"ask:{closed}"]),
            self.record(2 * HOUR, lead, "answered", None, v=1, ask=closed, source=[f"ask:{closed}"])]
        everything = self.everything(inp, [("item", f"{TOOLING}^mt"), ("item", f"{TOOLING}^gate")])
        for bad in ("SECRET", "pantry", "budget", "who gets the keys"):
            self.assertNotIn(bad, everything)
        self.assertIn("Meeting review of 2026-12-03", everything)
        self.assertIn("a meeting review item", everything)
        self.assertIn("meeting review of 2026-11-30", everything)
        sheet = text_of(self.sheet("item", f"{TOOLING}^mt", inp))
        self.assertIn("A meeting on 2026-12-03", sheet)
        self.assertIn("Meeting review of 2026-11-30", sheet)
        self.assertIn("A meeting review: its card shows the items.", self.sheet(*flow.ask_ref(review["id"]).split("="), inp))
        review["review"]["meeting"] = "m-123456789abc"
        inp["flow"]["journal"][-2]["source"][0] = "meeting:2026-12-03/m-123456789abc"
        sheet = text_of(self.sheet("item", f"{TOOLING}^mt", inp))
        self.assertIn("A meeting on 2026-12-03", sheet)
        self.assertIn("its review opens from Queue", sheet)

        plain = dict(review, kind="decision", review=None, id=f"{TOOLING}:r2", key="r2")
        self.assertEqual(flow.ask_title(plain), "Meeting review of 2026-12-03")

        self.assertEqual(flow.ask_title({"key": key, "question": "SECRET"}), "Meeting review of 2026-12-03")

    def test_a_meeting_recording_among_his_notes_has_no_title(self):
        inp = self.inputs()
        inp["notes"].append({"nonce": "d" * 24, "file": "2026-12-05-owner-voice-memo-dddddd.md",
                             "created": portal.iso(NOW_MS / 1000 - 600), "kind": "note", "title": "SECRET-TITLE budget talk",
                             "text": "SECRET-TEXT", "state": "new", "routed_to": None,
                             "voice": {"audio": "x.m4a", "meeting": True}})
        everything = self.everything(inp)
        self.assertNotIn("SECRET", everything)
        self.assertIn("Meeting recording", everything)

    def test_a_note_is_shown_by_its_title_never_its_text(self):
        inp = self.inputs()
        for n in inp["notes"]:
            n["text"] = n["title"] + "\nSECOND-LINE of the note"
        self.assertNotIn("SECOND-LINE", self.everything(inp))

    def test_the_gathers_message_records_are_names_and_times_only(self):
        flow_json = json.loads((self.cfg.hq / "data" / "flow.json").read_text())["flow"]
        for m in flow_json["messages"]:
            self.assertEqual(set(m), {"at", "from", "to", "desk"})


class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.world = flow_world.build(self.tmp.name)
        self.cfg = portal.Config(CFG, self.world["hq"], self.world["state"])
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        portal.Handler.portal.flow_watcher.interval = 0.1
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.conns = []
        self.item = f"/flow?item={TOOLING}%5Egate"
        self.agent = f"/flow?agent={self.world['addresses']['gate-fix']}"

    def tearDown(self):
        portal.Handler.portal.watcher.stop()
        portal.Handler.portal.flow_watcher.stop()
        for c in self.conns:
            c.close()
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def req(self, path, headers):
        conn = UnixConnection(self.sock)
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def pages(self):
        return ["/flow", f"/flow?desk={TOOLING}", f"/flow?desk={TOOLING}&q=now", "/flow?h=bots", self.item, self.agent,
                "/flow?" + ASK["cache-size"], f"/flow?note={flow_world.GATE_NOTE}",
                "/flow?handup=2026-12-05-green-bot-shop-price-list-needs-a-currency.md"]

    def test_owner_only_like_every_route(self):
        for path in self.pages() + [self.item + "&frag=1", self.agent + "&frag=1", "/flow.js", "/flow.css"]:
            self.assertEqual(self.req(path, owner())[0], 200, path)
            self.assertEqual(self.req(path, owner(BOT))[0], 403, path)
            self.assertEqual(self.req(path, {})[0], 403, path)

    def test_malformed_gzip_quality_is_not_accepted(self):
        for quality in ("", "bogus", "-1", "1oops", "1.01", "0.5.2"):
            with self.subTest(quality=quality):
                status, headers, _ = self.req("/flow", dict(owner(), **{"Accept-Encoding": f"gzip;q={quality}"}))
                self.assertEqual((status, headers.get("Content-Encoding")), (200, None))
        for value, expected in (("gzip;q=0.5", "gzip"), ("br, *;q=0.5", "gzip"), ("*, gzip;q=bogus", None)):
            with self.subTest(encoding=value):
                _, headers, _ = self.req("/flow", dict(owner(), **{"Accept-Encoding": value}))
                self.assertEqual(headers.get("Content-Encoding"), expected)

    def test_not_modified_flow_varies_by_accept_encoding(self):
        _, headers, _ = self.req("/flow", owner())
        status, headers, body = self.req("/flow", dict(owner(), **{"If-None-Match": headers["ETag"]}))
        self.assertEqual((status, headers.get("Vary"), body), (304, "Accept-Encoding", b""))

    def test_a_page_is_gzipped_when_the_browser_takes_it_and_not_sent_again_unchanged(self):
        import gzip
        status, headers, body = self.req("/flow", owner())
        self.assertEqual((status, headers.get("Content-Encoding"), headers["Vary"]), (200, None, "Accept-Encoding"))
        tag = headers["ETag"]
        self.assertIn(f'data-tag="{tag.replace(chr(34), "&quot;")}"', body.decode())
        status, zh, zipped = self.req("/flow", dict(owner(), **{"Accept-Encoding": "gzip, deflate, br"}))
        self.assertEqual((status, zh["Content-Encoding"], zh["ETag"]), (200, "gzip", tag))
        self.assertLess(len(zipped), len(body) / 3)
        self.assertEqual(portal.FLOW_DRAWN.sub(b"", gzip.decompress(zipped)), portal.FLOW_DRAWN.sub(b"", body))
        self.assertIsNone(self.req("/flow", dict(owner(), **{"Accept-Encoding": "gzip;q=0"}))[1].get("Content-Encoding"))

        status, h304, empty = self.req("/flow", dict(owner(), **{"If-None-Match": tag}))
        self.assertEqual((status, h304["ETag"], empty), (304, tag, b""))
        self.assertIn("default-src 'none'", h304["Content-Security-Policy"])
        self.assertEqual(self.req("/flow", dict(owner(), **{"If-None-Match": 'W/"other"'}))[0], 200)

        status, ph, part = self.req(f"/flow?desk={TOOLING}&rows=now", owner())
        self.assertEqual(status, 200)
        self.assertIn("Gate fix", part.decode())
        self.assertEqual(self.req(f"/flow?desk={TOOLING}&rows=now", dict(owner(), **{"If-None-Match": ph["ETag"]}))[0], 304)
        self.assertIn('class="hrow', self.req("/flow?hist=1", owner())[2].decode())
        self.assertEqual(self.req(f"/flow?desk={TOOLING}&rows=nope", owner())[0], 404)

    def test_every_page_has_tabs_csp_and_no_inline_script_or_style(self):
        for path in self.pages():
            with self.subTest(path=path):
                status, headers, body = self.req(path, owner())
                page = body.decode()
                self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
                self.assertIn('<a href="/flow" aria-current="page">Flow</a>', page)
                self.assertIn('<script src="/flow.js', page)
                scripts = re.findall(r"<script([^>]*)>", page)
                self.assertTrue(all("src=" in s or 'type="application/json"' in s for s in scripts), scripts)
                self.assertNotIn("style=", page)
                self.assertNotRegex(page, r"<[^>]+\son\w+=")
                self.assertIn('<a href="/">Queue</a><a href="/flow" aria-current="page">Flow</a>', page)
                self.assertIn('<nav id="actions"', page)

                self.assertLess(page.index('<script src="/sheet.js'), page.index('<script src="/app.js'))
                self.assertLess(page.index('<script src="/app.js'), page.index('<script src="/flow.js'))
        queue = self.req("/", owner())[2].decode()
        self.assertIn('<a href="/" aria-current="page">Queue</a><a href="/flow">Flow</a>', queue)

    def test_no_class_of_the_flow_pages_is_one_the_asks_tabs_stylesheet_styles_by_itself(self):

        bare = {sel.strip()[1:] for block in re.findall(r"([^{}]+)\{", portal.STYLE) for sel in block.split(",")
                if re.fullmatch(r"\.[\w-]+", sel.strip())}
        shared = {"card", "hint", "empty", "count", "sr", "gname", "sec", "tabs"}
        self.assertTrue(shared <= bare)


        hp = portal.Handler.portal
        now = time.time()
        shell = portal.ACTIONS + portal.render_dialogs(portal.read_desks(self.cfg.hq), hp.tokens(now), True)
        shell += "".join(hp.item_body(a, now, hp.tokens(now)) for a in portal.read_asks(self.cfg.hq)[0])
        shared |= {c for cls in re.findall(r'class="([^"]+)"', shell) for c in cls.split()}
        used = set()
        for path in self.pages() + [self.item + "&frag=1", "/flow?" + ASK["cache-size"] + "&frag=1"]:
            page = self.req(path, owner())[2].decode()
            used |= {c for cls in re.findall(r'class="([^"]+)"', page) for c in cls.split()}
        self.assertGreater(len(used), 80)
        self.assertEqual(used & bare - shared, set())

    def test_the_overview_has_the_dialog_outside_main(self):
        page = self.req("/flow", owner())[2].decode()
        self.assertLess(page.index("</main>"), page.index('<dialog id="fsheet"'))
        self.assertIn('aria-labelledby="sheet-h"', page)
        self.assertIn('<button type="button" class="secondary fs-close">Close</button>', page)

    def test_a_pop_up_is_a_page_without_the_script_and_a_fragment_for_the_dialog(self):
        status, headers, body = self.req(self.item, owner())
        page = body.decode()
        self.assertEqual(status, 200)
        self.assertIn("<title>Gate fix: queue order, toolbox#12 · HQ</title>", page)
        self.assertIn(f'<p class="fback"><a href="/flow?desk={TOOLING}" data-back>Tooling / tooling</a></p>', page)
        self.assertIn('<div class="sheetpage card"><article class="sheet c-work"', page)
        status, headers, body = self.req(self.item + "&frag=1", owner())
        frag = body.decode()
        self.assertTrue(frag.startswith('<article class="sheet c-work"'), frag[:80])
        self.assertTrue(frag.rstrip().endswith("</article>"))
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("<script", frag)
        agent = self.req(self.agent + "&frag=1", owner())[2].decode()
        self.assertIn('<h2 id="sheet-h">gate-fix</h2>', agent)

    def test_what_is_not_there_any_more_is_a_404(self):
        for path in (f"/flow?item={TOOLING}%5Enope", "/flow?agent=hub-node/t9z&frag=1", "/flow?ask=nope",
                     "/flow?note=" + "0" * 24, "/flow?handup=..%2F..%2Fetc%2Fpasswd", "/flow?item=x&frag=1",
                     f"/flow?ask={TOOLING}:cache-size"):
            status, _, body = self.req(path, owner())
            self.assertEqual((status, body), (404, b"Not here any more\n"), path)
        self.assertEqual(self.req("/flow?desk=hub-node:/nope", owner())[:3:2], (404, b"No such desk\n"))

    def test_the_history_filter_and_the_open_list_work_without_the_script(self):
        page = self.req("/flow?h=needs", owner())[2].decode()
        self.assertIn('id="history" aria-label="History" data-f="needs"', page)
        page = self.req(f"/flow?desk={quote(TOOLING, safe=':/')}&q=ready", owner())[2].decode()
        self.assertEqual(re.findall(r'id="q-n[0-9a-f]+-(\w+)" open data-pin', page), ["ready"])
        self.assertIn('<a class="row" id="i-cache"', page)

    def test_flow_channel_sends_flow_events_on_a_change_the_asks_tab_does_not_see(self):
        page = self.req("/flow", owner())[2].decode()
        url = re.search(r'data-events="([^"]+)"', page).group(1).replace("&amp;", "&") + "&flow=1"
        conn = UnixConnection(self.sock)
        self.conns.append(conn)
        conn.request("GET", url, headers=owner(**{"Sec-Fetch-Site": "same-origin"}))
        resp = conn.getresponse()
        self.conns.append(resp)
        first = self.next_event(resp, "flow")
        self.assertEqual(first, re.search(r'data-version="([0-9a-f]+)"', page).group(1))
        sessions = self.cfg.hq / "data" / "sessions.json"
        data = json.loads(sessions.read_text())
        data["sessions"] = data["sessions"][:-1]
        time.sleep(0.05)
        sessions.write_text(json.dumps(data))
        self.assertNotEqual(self.next_event(resp, "flow"), first)

        self.assertNotIn(sessions, portal.watched_paths(self.cfg))

    def test_the_page_refreshes_when_ready_json_changes(self):
        self.assertIn(self.cfg.hq / "data" / "ready.json", portal.flow_paths(self.cfg))

    def next_event(self, resp, name):
        deadline = time.time() + 5
        while time.time() < deadline:
            line = resp.readline().decode()
            if line.startswith("event: "):
                ev = line.strip()[len("event: "):]
                data = resp.readline().decode().strip()[len("data: "):]
                if ev == name:
                    return data
        self.fail("no event")


SHEET_JS = HERE.parent / "static" / "sheet.js"


def run_node(script, *args):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(SHEET_JS.read_text() + "\n" + flow.SCRIPT)
    try:
        return subprocess.run(["node", *([script] if script else ["--check"]), f.name, *args],
                              capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(f.name)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ScriptParses(unittest.TestCase):
    def test_flow_js_is_valid_javascript(self):
        p = run_node(None)
        self.assertEqual(p.returncode, 0, p.stderr)


class Harness(unittest.TestCase):
    def run_js(self, scenario, motion="no-preference"):
        p = run_node(str(HERE / "flow_harness.js"), scenario, motion)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)


def ends(d):

    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d)]
    return (nums[0], nums[1]), (nums[-2], nums[-1])


def along(d, steps=12):

    out, at = [], None
    for cmd, rest in re.findall(r"([MLQC])([^MLQC]*)", d):
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", rest)]
        pts = [at] + list(zip(nums[::2], nums[1::2])) if cmd != "M" else [(nums[0], nums[1])]
        for i in range(steps + 1):
            t, line = i / steps, pts
            while len(line) > 1:
                line = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]) for a, b in zip(line, line[1:])]
            out.append(line[0])
        at = pts[-1]
    return out


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Arrows(Harness):


    def assertInside(self, point, box, msg=None):
        left, top, width, height = box
        self.assertTrue(left - 0.5 <= point[0] <= left + width + 0.5 and top - 0.5 <= point[1] <= top + height + 0.5,
                        f"{point} is outside {box}: {msg}")

    def assertOnBoxes(self, got):
        self.assertEqual(len(got["after"]), 1)
        start, end = ends(got["after"][0]["d"])
        self.assertInside(start, got["expect"]["src"], "the start")
        self.assertInside(end, got["expect"]["dst"], "the end")

    def test_a_faded_arrow_stays_faded_across_a_refresh(self):
        expect = 1 - 0.88 * (60_000 - 4000) / (150_000 - 4000)
        for motion in ("no-preference", "reduce"):
            with self.subTest(motion=motion):
                got = self.run_js("refresh", motion)
                self.assertEqual(len(got["appends"]), 2)
                for drawn in got["appends"]:
                    self.assertAlmostEqual(drawn["opacity"], expect, delta=0.01)
                    self.assertFalse(drawn["fresh"])
                self.assertAlmostEqual(got["after"][0]["opacity"], expect, delta=0.01)
                self.assertOnBoxes(got)
                self.assertEqual(got["observed"][-1], ["flow"])

    def test_both_ends_in_one_closed_desk_draw_a_short_arrow_on_its_header(self):
        got = self.run_js("collapsed")
        self.assertEqual(got["after"][0]["label"], "")
        d = got["after"][0]["d"]
        ys = [float(n) for n in re.findall(r"-?[0-9.]+", d)][1::2]

        self.assertGreaterEqual(min(ys), 100, d)
        self.assertLessEqual(max(ys), 100 + 16, d)
        self.assertOnBoxes(got)

    def assertKeepsOff(self, d, box, msg=None):
        left, top, width, height = box
        inside = [p for p in along(d) if left < p[0] < left + width and top < p[1] < top + height]
        self.assertEqual(inside, [], f"{d} crosses {box}: {msg}")

    def test_inside_an_open_desk_an_arrow_goes_round_the_rows_between_its_ends(self):

        for scenario, between in (("pickup", "lead"), ("done", "lead"), ("view", "lead"), ("past", "worker")):
            with self.subTest(scenario=scenario):
                got = self.run_js(scenario)
                self.assertOnBoxes(got)
                self.assertKeepsOff(got["after"][0]["d"], got["boxes"][between], between)

    def test_inside_an_open_desk_an_arrow_enters_a_session_from_its_side(self):
        for scenario, side in (("pickup", "left"), ("view", "left"), ("past", "right"), ("desk", "right")):
            with self.subTest(scenario=scenario):
                got = self.run_js(scenario)
                left, top, width, height = got["expect"]["dst"]
                (x, y), edge = ends(got["after"][0]["d"])[1], left if side == "left" else left + width
                self.assertLessEqual(abs(x - edge), 6)
                self.assertAlmostEqual(y, top + height / 2, delta=1)

    def test_the_label_of_an_arrow_inside_an_open_desk_sits_on_the_top_edge_of_its_session(self):
        for scenario, label, row in (("pickup", "picked up", "worker"), ("done", "done", "worker"),
                                     ("view", "picked up", "worker"), ("others", "message", "stand")):
            with self.subTest(scenario=scenario):
                got = self.run_js(scenario)
                arrow = got["after"][0]
                self.assertEqual(arrow["label"], label)
                left, top, width, height = got["boxes"][row]
                x, y, anchor = arrow["at"]

                self.assertAlmostEqual(y, top + 3, delta=1)
                if anchor == "start":
                    self.assertTrue(left < x < left + 20, arrow)
                else:
                    self.assertEqual(anchor, "end")
                    self.assertTrue(left + width - 20 < x < left + width, arrow)

    def test_an_arrow_out_of_a_desk_carries_its_label_at_its_middle(self):
        got = self.run_js("ask")
        self.assertEqual(got["after"][0]["at"][2], "middle")

    def test_a_label_never_covers_text_and_is_dropped_when_there_is_no_room(self):
        plain = self.run_js("ask")["after"][0]
        got = self.run_js("crowded")
        arrow, (left, top, width, height) = got["after"][0], got["text"]
        self.assertEqual(arrow["label"], "ask")
        self.assertNotEqual(arrow["at"], plain["at"])
        x, y, anchor = arrow["at"]
        w = len("ask") * 6.5
        x0 = {"middle": x - w / 2, "end": x - w, "start": x}[anchor]
        self.assertFalse(x0 < left + width and x0 + w > left and y - 10 < top + height and y + 3 > top, (arrow["at"], got["text"]))
        self.assertEqual(self.run_js("nowhere")["after"][0]["label"], "")

    def test_arrows_between_sessions_of_one_desk_carry_no_label(self):
        got = self.run_js("desk")
        self.assertEqual([a["label"] for a in got["after"]], [""])
        self.assertOnBoxes(got)

    def test_an_arrow_names_its_ends_for_whoever_checks_it(self):
        got = self.run_js("desk")
        self.assertEqual((got["after"][0]["src"], got["after"][0]["dst"]), ("s-lead", "s-worker"))

    def test_an_ask_goes_up_to_the_you_box(self):
        got = self.run_js("ask")
        self.assertEqual(got["after"][0]["label"], "ask")
        self.assertOnBoxes(got)

    def test_opening_and_closing_a_desk_moves_the_arrow_to_the_right_boxes(self):
        for scenario in ("unfold", "fold"):
            with self.subTest(scenario=scenario):
                got = self.run_js(scenario)
                self.assertNotEqual(got["before"][0]["d"], got["after"][0]["d"])
                self.assertOnBoxes(got)
                self.assertEqual(len(got["appends"]), 1)

    def test_a_resize_a_scroll_and_a_layout_change_redraw_the_arrow_where_the_boxes_now_are(self):
        for scenario in ("resize", "scroll", "observe"):
            with self.subTest(scenario=scenario):
                got = self.run_js(scenario)
                self.assertNotEqual(got["before"][0]["d"], got["after"][0]["d"])
                self.assertOnBoxes(got)
                self.assertEqual(got["after"][0]["opacity"], got["before"][0]["opacity"])

    def test_a_scroll_that_moves_nothing_writes_nothing(self):
        got = self.run_js("still")
        self.assertEqual(got["writes"], 0)
        self.assertOnBoxes(got)

    def test_a_folded_part_of_an_open_desk_stands_in_for_what_is_inside(self):
        for scenario in ("others", "project"):
            with self.subTest(scenario=scenario):
                self.assertOnBoxes(self.run_js(scenario))

    def test_reduced_motion_draws_no_dashes_and_no_moving_dot(self):
        self.assertEqual(self.run_js("desk")["dots"], 1)
        got = self.run_js("desk", "reduce")
        self.assertEqual(got["dots"], 0)
        self.assertOnBoxes(got)
        block = flow.STYLE[flow.STYLE.index("@media (prefers-reduced-motion:reduce)"):]
        block = block[:block.index("@media (min-width")]
        for rule in (".s-working .dot{animation:none}", ".arrow.fresh .line{animation:none;stroke-dasharray:none}",
                     ".flash{animation:none", ".arrow{transition:none}"):
            self.assertIn(rule, block)
        self.assertNotRegex(flow.STYLE, r"\.fsheet[^{]*\{[^}]*(animation|transition)")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Sheets(Harness):


    def steps(self, scenario):
        got = self.run_js(scenario)
        return {s["step"]: s for s in got["steps"]}, got

    def test_a_tap_opens_the_pop_up_and_back_escape_and_close_return(self):
        s, got = self.steps("sheet")
        item, agent = "item=hub-node:/d^gate", "agent=hub-node/t2"
        self.assertEqual((s["open"]["open"], s["open"]["prevented"], s["open"]["hash"], s["open"]["back"]),
                         (True, True, "#item=hub-node%3A%2Fd%5Egate", False))
        self.assertEqual(s["open"]["text"], "SHEET /flow?item=hub-node:/d^gate&frag=1")
        self.assertEqual(s["open"]["focus"], "fs-close")

        self.assertEqual((s["inside"]["text"], s["inside"]["back"], s["inside"]["at"]),
                         ("SHEET /flow?agent=hub-node/t2&frag=1", True, 2))
        self.assertEqual((s["back"]["text"], s["back"]["back"], s["back"]["at"], s["back"]["open"]),
                         ("SHEET /flow?item=hub-node:/d^gate&frag=1", False, 1, True))

        self.assertEqual((s["close"]["open"], s["close"]["hash"], s["close"]["at"], s["close"]["focus"]),
                         (False, "", 0, item))
        self.assertEqual((s["escape"]["open"], s["escape"]["prevented"], s["escape"]["hash"], s["escape"]["focus"]),
                         (False, True, "", item))
        closed = s["closed by the browser"]
        self.assertEqual((closed["open"], closed["hash"]), (False, ""))
        self.assertEqual(got["fetched"][:2], ["/flow?item=hub-node%3A%2Fd%5Egate&frag=1", "/flow?agent=hub-node%2Ft2&frag=1"])
        self.assertEqual(agent, "agent=hub-node/t2")

    def test_a_link_with_a_hash_opens_its_pop_up_and_close_cleans_the_address(self):
        s, got = self.steps("deeplink")
        self.assertEqual((s["start"]["open"], s["start"]["text"]), (True, "SHEET /flow?item=hub-node:/d^gate&frag=1"))
        self.assertEqual((s["close"]["open"], s["close"]["hash"], s["close"]["entries"]), (False, "", 1))

    def test_a_live_change_refills_the_open_pop_up_and_a_tap_redraws_the_page_under_it(self):
        s, got = self.steps("sheetlive")

        self.assertEqual((s["changed"]["swapped"], s["changed"]["lit"], s["changed"]["refilled"]), (False, 1, 1))
        self.assertTrue(s["refreshed"]["swapped"])
        self.assertEqual((s["refreshed"]["open"], s["refreshed"]["hash"]), (True, "#item=hub-node%3A%2Fd%5Egate"))

        self.assertEqual(got["fetched"], ["/flow?item=hub-node%3A%2Fd%5Egate&frag=1",
                                          "/flow?item=hub-node%3A%2Fd%5Egate&frag=1", "/flow",
                                          "/flow", "/flow?item=hub-node%3A%2Fd%5Egate&frag=1"])
        self.assertTrue(s["close"]["focusInNewPage"])

    def test_a_pop_up_of_something_gone_says_so(self):
        s, _ = self.steps("gone")
        self.assertTrue(s["open"]["open"])
        self.assertIn("Not here any more", s["open"]["text"])
        self.assertIn("Already answered or closed. This page is up to date.", s["ask"]["text"])

    def test_the_history_filter_is_applied_in_place_and_kept_across_a_refresh(self):
        s, got = self.steps("filter")
        self.assertEqual((s["tapped"]["prevented"], s["tapped"]["filter"]), (True, "needs"))
        self.assertEqual(s["tapped"]["chips"], [["", None], ["needs", "true"], ["bots", None]])
        self.assertEqual((s["refreshed"]["filter"], s["refreshed"]["chips"]), ("needs", s["tapped"]["chips"]))
        self.assertEqual((s["all"]["filter"], s["all"]["chips"][0]), (None, ["", "true"]))


        self.assertEqual(got["fetched"], ["/flow?hist=1", "/flow", "/flow", "/flow?hist=1"])
        self.assertEqual(got["conditional"][3], 'W/"/flow?hist=1"')
        self.assertEqual(s["lines"]["text"], "HIST /flow?hist=1")

    def test_a_closed_list_fetches_its_lines_when_opened_and_again_only_if_they_changed(self):
        s, got = self.steps("lazy")
        self.assertEqual((s["opened"]["text"], s["opened"]["loading"]), ("ROWS /flow?rows=fyi", False))
        self.assertEqual((s["refreshed"]["open"], s["refreshed"]["text"]), (True, "ROWS /flow?rows=fyi"))
        self.assertEqual(got["fetched"], ["/flow?rows=fyi", "/flow", "/flow", "/flow?rows=fyi"])
        self.assertEqual(got["conditional"], [None, None, None, 'W/"/flow?rows=fyi"'])

    def test_redraws_never_overlap_so_their_answers_cannot_come_back_out_of_order(self):
        s, _ = self.steps("order")
        self.assertEqual((s["two changes"]["inFlight"], s["two changes"]["guard"]), (1, "function"))
        self.assertEqual(s["first answered"]["inFlight"], 1)

    def test_a_change_only_lights_the_refresh_icon_and_his_tap_redraws_keeping_his_reply(self):
        s, _ = self.steps("calm")
        self.assertEqual((s["changed"]["swapped"], s["changed"]["lit"]), (False, 1))
        self.assertEqual((s["dialog"]["swapped"], s["dialog"]["lit"]), (False, 2))
        self.assertGreaterEqual(s["dialog"]["refilled"], 1)

        self.assertEqual((s["tapped"]["swapped"], s["tapped"]["text"], s["tapped"]["lit"]), (True, "typed", 2))

    def test_a_live_redraw_keeps_a_reply_typed_and_a_picture_picked_on_the_page(self):
        r = self.steps("pagedraft")[0]["redrawn"]
        self.assertEqual((r["swapped"], r["text"], r["picked"], r["files"]), (True, "typed", True, 1))

    def test_cross_tab_ack_draws_the_item_receipt_without_reloading_the_draft(self):
        for scenario in ("itemlive", "itemliveAlias"):
            with self.subTest(scenario=scenario):
                steps, got = self.steps(scenario)
                self.assertEqual(steps["closed"], {"step": "closed", "reloads": 0, "text": "typed",
                                                   "picked": True, "stillOpen": False})
                self.assertEqual(got["fetched"], ["/item/0123456789abcdef?frag=1"])

    def test_new_code_on_flow_waits_for_unsaved_work_through_app_js(self):
        r = self.steps("build")[0]["new build"]
        self.assertEqual((r["handed"], r["reloaded"]), (["b2"], False))

    def test_a_refresh_to_the_same_page_replaces_nothing(self):
        s, got = self.steps("same")
        self.assertEqual((s["refreshed"]["swapped"], s["refreshed"]["lit"]), (False, 0))
        self.assertEqual(got["conditional"], ['W/"p1"', 'W/"p1"'])


if __name__ == "__main__":
    unittest.main()
