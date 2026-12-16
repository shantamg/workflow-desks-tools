# Review source
'test dialog actions'
import json
import os
import re
import threading
import time
import unittest
from urllib.parse import urlencode

import test_review_card as rc
from test_portal import IPHONE, ORIGIN, Fixture, UnixConnection, leveled, owner, portal

PLAIN = leveled("pick-db", "Which database?", 2, desk="Tooling / t")
URGENT = leveled("site-down", "Reservations site is down\nThree checks failed.", 1,
                 urgent={"reason": "down", "why": "check-site.sh: 5 failures"})
CHOICE = {"answer": "A", "review tap": "confirm", "review reply": "reply"}
ROWS = {a["name"]: a for a in portal.DIALOG_ACTIONS}
FORM_RE = re.compile(r'<form class="([^"]*)" method="post" action="([^"]+)"[^>]*>(.*?)</form>', re.S)


class Dialog(Fixture):
    def setUp(self):
        super().setUp()
        self.sock = os.path.join(self.tmp.name, "p.sock")
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.review = rc.review_ask()
        self.asks = {"plain": dict(PLAIN, asked_at=portal.iso(time.time() - 600)),
                     "urgent": dict(URGENT, asked_at=portal.iso(time.time() - 600)), "review": self.review}
        self.write_data("asks", list(self.asks.values()))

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
        return resp.status, dict(resp.getheaders()), data.decode()

    def url(self, row):
        return f"/item/{portal.item_id(self.asks[row['ask']]['id'])}"

    def view(self, row, frag=True):

        status, _, body = self.req("GET", self.url(row) + ("?frag=1" if frag else ""),
                                   owner(IPHONE, **{"Sec-Fetch-Site": "same-origin"}))
        self.assertEqual(status, 200, body[:200])
        return body

    def form(self, row, html):

        hits = [(cls, body) for cls, action, body in FORM_RE.findall(html)
                if action == row["post"] and row["form"] in cls.split()
                and (row["post"] != "/ack" or "Acknowledge" in body) and (row["post"] != "/lower" or "Not urgent" in body)
                and (row["form"] != "ranswer" or ('>Send reply</button>' in body) == (row.get("choice") == "reply"))]
        self.assertTrue(hits, f"{row['name']}: no {row['form']} form posting {row['post']} in the dialog")
        fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', hits[0][1]))
        if row["name"] in CHOICE:
            fields["choice"] = CHOICE[row["name"]]
        if row.get("choice") == "reply":
            fields["text"] = "Invented reply: check the date first"
        return fields

    def post(self, row, fields, script=True):
        h = owner(IPHONE, Origin=ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded",
                                            "Sec-Fetch-Site": "same-origin"})
        if script:
            h["Accept"] = "application/json"
        return self.req("POST", row["post"], h, urlencode(fields).encode())

    def ready(self, row):

        if row["after"]:
            first = ROWS[row["after"]]
            status, _, body = self.post(first, self.form(first, self.ready(first)))
            self.assertEqual(status, 200, body[:200])
        return self.view(row)


def protections(row):
    def undo(self):

        if row["undo"] is None:
            return
        status, _, body = self.post(row, self.form(row, self.ready(row)))
        self.assertEqual((status, json.loads(body)["ok"]), (200, True), body[:200])
        after = self.view(row)

        self.assertIn("function timers(root){if(!root)return;expire(root);each('li.strip',stripSetup,root)}", portal.SCRIPT)
        self.assertIn("timers(document.getElementById('fsheet'));timers(document.querySelector('.sheetpage'))", portal.SCRIPT)
        if row["undo"] == "reply":
            rid = json.loads(body)["id"]
            form = re.search(r'<form class="undo" method="post" action="/undo" data-left="(\d+)">((?:(?!</form>).)*)</form>', after, re.S)
            self.assertTrue(form and int(form.group(1)) > 0 and f'name="answer" value="{rid}"' in form.group(2), after[:800])
        elif row["undo"] == "mark":
            box = after.split('<div class="umarked"')[1].split("</div>")[0]
            left = re.search(r'<form class="undo" method="post" action="/undo" data-left="(\d+)">', box)
            self.assertTrue(left and int(left.group(1)) > 0, box)
        else:
            li = re.search(r'<li class="strip[^"]*"[^>]*data-left-ms="(\d+)"[^>]*>.*?</li>', after, re.S)
            self.assertTrue(li and int(li.group(1)) > 0 and 'action="/undo"' in li.group(0), after[:500])

    def draft(self):

        self.assertRegex(row["post"], re.compile(portal.SCRIPT.split("var DIALOG_POSTS=/")[1].split("/;")[0]))
        before = self.ready(row)
        mine = self.form(row, before)
        drafts = {i for cls, action, body in FORM_RE.findall(before)
                  if not (action == row["post"] and row["form"] in cls.split() and
                          all(f'value="{v}"' in body for k, v in mine.items() if k == "token"))
                  for i in re.findall(r'<(?:textarea|input) id="([^"]+)"(?=[^>]*(?:type="file"|name="text"|rows=))', body)}
        status, _, body = self.post(row, mine)
        self.assertEqual(status, 200, body[:200])
        after = self.view(row)

        self.assertIn("t=document.getElementById(k);if(!t||t.value)continue;", portal.SCRIPT)
        if row["post"] == "/ack":


            self.assertNotIn('action="/answer"', after)
            return
        for i in drafts:
            if i.startswith("r-"):
                continue
            self.assertIn(f'id="{i}"', after, f"{row['name']}: the picked file input {i} is not drawn again")

    def no_script(self):

        self.ready(row)
        page = self.view(row, frag=False)
        fields = self.form(row, page)
        self.assertEqual(fields.get("back"), "item", f"{row['name']}: its form does not say it was drawn in the item")
        status, headers, body = self.post(row, fields, script=False)
        self.assertEqual((status, headers.get("Location")), (303, self.url(row)), body[:200])
        self.view(row, frag=False)

    def stale(self):

        before = self.ready(row)
        fields = self.form(row, before)
        if row["stale"] == "asked_at":
            a = self.asks[row["ask"]]
            self.asks[row["ask"]] = dict(a, asked_at=portal.iso(time.time() - 5))
            self.write_data("asks", list(self.asks.values()))
        elif row["stale"] == "rev":
            self.write_data("asks", [self.asks["plain"], self.asks["urgent"], rc.review_ask(rev=2)])
        else:
            status, _, body = self.post(row, self.form(row, self.view(row)))
            self.assertEqual(status, 200, body[:200])
            first = ROWS[row["after"]]
            status, _, body = self.post(first, self.form(first, self.view(row)))
            self.assertEqual(status, 200, body[:200])
            newer = json.loads(body)["id"]
            status, _, body = self.post(row, fields)
            self.assertIn(status, (200, 409), body[:200])
            answers = portal.Answers(self.cfg)
            self.assertNotIn(newer, answers.undone, f"{row['name']}: the stale form undid the newer one")
            self.assertNotIn(newer, answers.retracted, f"{row['name']}: the stale form took the newer one back")
            return
        lines = (self.cfg.state / "answers.jsonl").read_text() if (self.cfg.state / "answers.jsonl").exists() else ""
        status, _, body = self.post(row, fields)
        self.assertEqual(status, 409, f"{row['name']}: {body[:200]}")
        now = (self.cfg.state / "answers.jsonl").read_text() if (self.cfg.state / "answers.jsonl").exists() else ""
        self.assertEqual(now, lines, f"{row['name']}: a refused post wrote to the ledger")

    return {"undo": undo, "draft": draft, "no_script": no_script, "stale": stale}


class DialogActionTests(Dialog):
    def test_every_form_a_dialog_draws_is_in_the_table(self):
        known = {(a["post"], a["form"], a.get("choice") == "reply") for a in portal.DIALOG_ACTIONS}
        seen = set()
        for row in portal.DIALOG_ACTIONS:
            self.setUp_fresh()
            for html in (self.ready(row), self.view(row, frag=False)):
                for cls, action, body in FORM_RE.findall(html.split('<article class="sheet"')[1] if '<article class="sheet"' in html else html):
                    seen.add((action, cls.split()[0], cls.split()[0] == 'ranswer' and '>Send reply</button>' in body))
        stray = {s for s in seen if s not in known and s[0] in portal.DIALOG_POSTS + ["/ack", "/lower", "/answer"]}
        self.assertEqual(stray, set(), "a dialog form with no DIALOG_ACTIONS row")

    def setUp_fresh(self):
        self.tearDown()
        self.setUp()


for _row in portal.DIALOG_ACTIONS:
    for _name, _test in protections(_row).items():
        _test.__name__ = f"test_{_row['name'].replace(' ', '_').replace('-', '_')}__{_name}"
        _test.__doc__ = f"{_row['name']}: {_test.__doc__}"
        setattr(DialogActionTests, _test.__name__, _test)


if __name__ == "__main__":
    unittest.main()
