# Review source
'flow world'
import json
import os
import sys
import time
from pathlib import Path

HQ_PATH = "/opt/demo/desks/hq"
TOOLING = ("hub-node", "/opt/demo/desks/tooling")
REPO = "https://github.com/example-org/toolbox"

TOOLING_NOW = [("gate", "Gate fix: queue order, toolbox#12", None),
               ("search", "Search box on the shop", None),
               ("flow2", "Flow tab: pop-ups and history (projects/flow-v2/BRIEF.md)", None),
               ("cache", f"Cache warm-up on boot {REPO}/pull/14", "Ready to publish"),
               ("lint", "Lint sweep toolbox#11", "Ready to publish")]
TOOLING_WAITING = [("keys", "Rotate the deploy key: it needs your phone", None)]
TOOLING_NEXT = [("gatecheck", "Gate fix: check the queue under load", None), ("apiv2", "API docs for version 2", None),
                ("perf", "Speed up the first page", None), ("tidy", "Tidy the README", None)]
TOOLING_WRONG = [(2, "A worker ran the build without the gate"), (1, "A draft was pushed to the wrong branch")]
TOOLING_ITEMS = {"gate-fix": "gate", "search-ui": "search", "cache-warm": "cache"}
DOC = "d0c5d0c5d0c5d0c5d0c5d0c5-1.md"
GATE_NOTE = "c1b2c3d4e5f6a1b2c3d4e5f6"
DESKS = [
    ("hub-node", "/opt/demo/desks/hq", "HQ / Headquarters", "hq", [("chat", "done", None)]),
    (TOOLING[0], TOOLING[1], "Tooling / tooling", "tooling-lead",
     [("gate-fix", "working", None), ("verify-gate", "working", "gate-fix"), ("search-ui", "working", None),
      ("docs-pass", "done", None), ("lint-sweep", "idle", None), ("flow-tab", "working", None),
      ("api-docs", "done", None), ("cache-warm", "blocked", None)]),
    ("hub-node", "/opt/demo/desks/admin", "Admin / admin", "admin-lead", [("receipts", "done", None)]),
    ("green-bot", "/opt/demo/desks/garden/planner", "Garden / planner", "planner-lead",
     [("seed-order", "working", None), ("bed-map", "blocked", None), ("bed-map-check", "working", "bed-map"),
      ("frost-alerts", "done", None), ("soil-test", "done", None)]),
    ("green-bot", "/opt/demo/desks/garden/planner/projects/compost", "Garden / compost", None,
     [("compost-log", "working", None), ("compost-review", "done", None)]),
    ("green-bot", "/opt/demo/desks/garden/planner/projects/water", "Garden / water", None,
     [("drip-timer", "idle", None)]),
    ("green-bot", "/opt/demo/desks/garden/shop", "Garden / shop", "shop-lead",
     [("prices", "working", None), ("stock-sync", "done", None), ("label-print", "done", None), ("photo-crop", "idle", None)]),
    ("green-bot", "/opt/demo/desks/garden/visits", "Garden / visits", "visits-lead",
     [("booking-fix", "working", None), ("booking-verify", "working", "booking-fix"), ("reminders", "done", None)]),
    ("blue-bot", "/opt/demo/desks/books/library", "Books / library", "library-lead",
     [("catalog-import", "working", None), ("isbn-check", "done", None), ("cover-art", "working", None),
      ("cover-art-review", "idle", "cover-art"), ("reading-list", "done", None), ("loans-report", "done", None)]),
    ("blue-bot", "/opt/demo/desks/books/club", "Books / club", "club-lead",
     [("invite-draft", "done", None), ("schedule", "working", None), ("venue", "done", None)]),
    ("blue-bot", "/opt/demo/desks/books/notes", "Books / notes", "notes-lead",
     [("highlights", "working", None), ("export-pdf", "done", None), ("tags", "idle", None)]),
    ("blue-bot", "/opt/demo/desks/books/audio", "Books / audio", "audio-lead",
     [("narration", "working", None), ("chapters", "blocked", None)]),
]
NOW_ITEMS = ["Ship the seed order page", "Bed map: second pass after the frost", "Price list for spring",
             "Catalog import: 400 titles left", "Club invite for January", "Export highlights as PDF",
             "Narration for chapter 3", "Gate fix: queue order", "Search box on the shop"]


def iso(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


def tid(n):
    return f"t{n:x}"


def build(root, now_ms=None):

    now_ms = now_ms or int(time.time() * 1000)
    root = Path(root)
    hq, state = root / "hq", root / "state"
    data = hq / "data"
    (hq / "INBOX" / "triaged").mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    stamp = iso(now_ms)
    desks, sessions, lists, addresses, n = [], [], [], {}, 0x20
    spec = [(m, str(hq) if p == HQ_PATH else p, *rest) for m, p, *rest in DESKS]
    for machine, path, label, lead, workers in spec:
        live = []
        if lead:
            n += 1
            addresses[lead] = f"{machine}/{tid(n)}"
            sessions.append(session(machine, tid(n), lead, label, "done", path, "lead", None))
            live.append(addresses[lead])
        for name, status, parent in workers:
            n += 1
            addresses[name] = f"{machine}/{tid(n)}"
            by = addresses.get(parent) if parent else addresses.get(lead)
            sessions.append(session(machine, tid(n), name, label, status, path, "worker", by,
                                    item=TOOLING_ITEMS.get(name) if (machine, path) == TOOLING else None))
            live.append(addresses[name])
        items = [{"id": f"i{k}{len(desks)}", "text": NOW_ITEMS[(k + len(desks)) % len(NOW_ITEMS)], "sublist": None}
                 for k in range(1 + len(desks) % 4)]
        desks.append({"machine": machine, "path": path, "reachable": True, "error": None, "label": label,
                      "now": len(items), "waiting_on_owner": 0, "open_asks": 0, "live_sessions": live, "check": []})
        nxt, waiting, wrong = [{"id": "nx", "text": "Tidy the README", "sublist": None}], [], []
        if (machine, path) == TOOLING:
            items, nxt, waiting = (lines(x) for x in (TOOLING_NOW, TOOLING_NEXT, TOOLING_WAITING))
            wrong = [{"n": k, "date": stamp[:10], "text": text} for k, text in TOOLING_WRONG]
            desks[-1]["now"] = len(items)
        lists.append({"machine": machine, "path": path, "label": label, "reachable": True, "error": None,
                      "now": capped(items), "next": capped(nxt), "waiting_on_owner": capped(waiting),
                      "asks": capped([]), "went_wrong": capped(wrong)})

    n += 1
    sessions.append(session("blue-bot", tid(n), None, "Books / library", None, "/opt/demo/desks/books/library", None,
                            None, agent="bash"))

    def ask(desk, key, question, by, age_min, **extra):
        d = next(x for x in DESKS if x[2] == desk)
        machine, terminal = addresses[by].split("/")
        return {"id": f"{d[0]}:{d[1]}:{key}", "key": key, "desk": {"machine": d[0], "path": d[1], "label": desk},
                "question": question, "options": ["A: Yes", "B: Not yet"], "recommend": "A", "priority": 2,
                "order": None, "asked_at": iso(now_ms - age_min * 60_000), "age_hours": age_min / 60,
                "asked_by": {"label": f"{desk.split(' / ')[0]} / {by} ({addresses[by]})", "machine": machine,
                             "terminal": terminal, "link": None}, **extra}
    asks = [ask("Tooling / tooling", "cache-size", "Cache: cap it at 2 GB?\nThe warm-up fills the disk (^cache).",
                "cache-warm", 25, priority=1, urgent={"reason": "money", "why": "the disk bill doubles on Monday"},
                files=[{"name": "cache-plan.md", "file": DOC, "type": "md"}]),
            ask("Garden / planner", "bed-map-ok", "Bed map: keep the north bed for herbs?\nThe frost hit it twice.",
                "bed-map", 40),
            ask("Tooling / tooling", "gate-merge", "Gate fix: merge toolbox#12 before the release?\nIt changes the queue order.",
                "gate-fix", 95, blocks="^gate"),
            ask("Books / audio", "chapter-voice", "Chapter 3: use the second narrator?\nShe reads faster.",
                "chapters", 300),
            ask("Tooling / tooling", "gate-order", "Gate: run verifiers before builds?", "tooling-lead", 900, kind="fyi"),
            {"id": "mac:/opt/demo/desks/life:trip", "key": "trip", "desk": {"machine": "mac", "path": "/opt/demo/desks/life",
             "label": "Life / life", "pushed_at": stamp}, "question": "Book the cabin for March?", "options": ["A: Yes"],
             "recommend": None, "priority": 3, "order": None, "asked_at": iso(now_ms - 3 * 3600_000), "age_hours": 3,
             "asked_by": {"label": "Life / life-lead (mac/t3)", "machine": "mac", "terminal": "t3", "link": None}}]
    for a in asks:
        open_asks = [x["key"] for x in asks if x["asked_by"]["terminal"] == a["asked_by"]["terminal"]]
        for s in sessions:
            if s["address"] == f"{a['asked_by']['machine']}/{a['asked_by']['terminal']}":
                s["open_asks"] = open_asks

    handup = "2026-12-05-green-bot-shop-price-list-needs-a-currency.md"
    (hq / "INBOX" / handup).write_text(
        "---\ntitle: Price list needs a currency rule\nfrom: Garden / shop\nmachine: green-bot\n"
        f"desk: /opt/demo/desks/garden/shop\ndate: {stamp[:10]}\nkind: question\n"
        f"session: Garden / shop-lead ({addresses['shop-lead']})\n---\nWhich currency do we show to visitors from abroad?\n")
    events = [{"at": iso(now_ms - 7 * 60_000), "id": f"inbox_new:{handup}", "kind": "inbox_new",
               "text": 'new inbox item "Price list needs a currency rule" from Garden / shop'}]
    (hq / "INBOX" / "attachments").mkdir(exist_ok=True)
    (hq / "INBOX" / "attachments" / DOC).write_text("# Cache plan\n\nCap the warm-up at 2 GB, then measure for a week.\n")
    tooling = {"machine": TOOLING[0], "path": TOOLING[1]}
    minute, hour = 60_000, 3600_000

    def message(age, sender, to, desk=tooling):
        return {"at": iso(now_ms - age), "from": [addresses.get(sender, sender)], "to": addresses[to], "desk": desk}

    def record(age, by, cmd, item, section=None, text=None, **more):

        return {"desk": dict(tooling, label="Tooling / tooling"), "at": iso(now_ms - age), "by": addresses[by],
                "cmd": cmd, "id": item, "section": section, "from": more.pop("frm", None), "text": text, **more}
    texts = {i: t for i, t, _ in TOOLING_NOW + TOOLING_NEXT}
    flow = {"messages": [
        message(20_000, "tooling-lead", "flow-tab"),
        message(12 * minute, "verify-gate", "gate-fix"),
        message(20 * minute, "gate-fix", "verify-gate"),
        message(3 * hour, "tooling-lead", "gate-fix"),
        message(5 * hour, "hub-node/t9z", "tooling-lead"),
        message(50 * hour, "hq", "tooling-lead"),
        message(30 * minute, "library-lead", "cover-art", {"machine": "blue-bot", "path": "/opt/demo/desks/books/library"})],
        "journal": [
        {"desk": {"machine": "blue-bot", "path": "/opt/demo/desks/books/club", "label": "Books / club"},
         "at": iso(now_ms - 40_000), "by": addresses["schedule"], "cmd": "add", "id": "jan",
         "section": "Now", "from": None, "text": "Club invite for January"},
        {"desk": {"machine": "green-bot", "path": "/opt/demo/desks/garden/visits", "label": "Garden / visits"},
         "at": iso(now_ms - 5 * hour), "by": addresses["booking-fix"], "cmd": "done", "id": "bk1",
         "section": "Now", "from": None, "text": "Booking form fix"},

        record(70 * hour, "tooling-lead", "add", "gate", "Next", texts["gate"], v=1, source=[f"note:{GATE_NOTE[:6]}"]),
        record(26 * hour, "tooling-lead", "move", "gate", "Now", texts["gate"], frm="Next", v=1),
        record(25 * hour, "tooling-lead", "start", "gate", v=1, worker=addresses["gate-fix"]),
        record(5 * hour, "gate-fix", "milestone", "gate", v=1, name="draft-finished", result="ok",
               source=["pr:example-org/toolbox#12"]),
        record(40 * minute, "verify-gate", "milestone", "gate", v=1, name="reviewed", result="partial",
               note="one test is flaky"),
        record(24 * hour, "tooling-lead", "add", "gatecheck", "Next", texts["gatecheck"], v=1, parent="gate"),

        record(20 * hour, "tooling-lead", "add", "search", "Now", texts["search"]),
        record(19 * hour, "tooling-lead", "start", "search", worker=addresses["search-ui"]),
        record(48 * hour, "tooling-lead", "add", "cache", "Now", texts["cache"]),
        record(3 * hour, "cache-warm", "move", "cache", "Now/Ready to publish", texts["cache"], frm="Now"),
        record(6 * hour, "tooling-lead", "add", "flow2", "Now", texts["flow2"], v=1,
               source=["file:projects/flow-v2/DESIGN.md@a1b2c3d", "https://example.org/flow-notes"]),
        record(30_000, "tooling-lead", "start", "flow2", v=1, worker=addresses["flow-tab"]),
        record(2 * hour, "docs-pass", "done", "docs", "Now", "Docs pass on the gate README", v=1, result="ok",
               note="merged as toolbox#9"),
        record(8 * hour, "api-docs", "done", "apidocs", "Now", "API docs: the first draft", note="sent for review"),
        record(4 * hour, "tooling-lead", "answered", None, v=1, ask="gate-name", source=["ask:gate-name"])]}
    ready = [{"desk": dict(tooling, label="Tooling / tooling"), "id": "cache", "line": texts["cache"],
              "prs": ["toolbox#14"], "since": iso(now_ms - 3 * hour), "age_hours": 3, "asks": ["cache-size"],
              "unasked": [], "asked": True},
             {"desk": dict(tooling, label="Tooling / tooling"), "id": "lint", "line": texts["lint"],
              "prs": ["toolbox#11"], "since": None, "age_hours": None, "asks": [], "unasked": ["toolbox#11"],
              "asked": False}]
    for name, key, value in (("desks", "desks", desks), ("sessions", "sessions", sessions),
                             ("asks", "asks", asks), ("ready", "ready", ready), ("decisions", "decisions", [
                                 {"desk": dict(tooling, label="Tooling / tooling"),
                                  "time": iso(now_ms - 2 * 3600_000), "session": "Tooling / tooling-lead",
                                  "what": "Verifiers run before builds", "why": "faster failures",
                                  "evidence": "-", "result": "-"}]),
                             ("answers", "answers", []), ("backlog", "backlog", []), ("reminders", "reminders", []),
                             ("flow", "flow", flow)):
        (data / f"{name}.json").write_text(json.dumps({"generated_at": stamp, key: value}))

    notes = [(GATE_NOTE, "Make the gate queue fair", f"Tooling / tooling-lead ({addresses['tooling-lead']})", 71 * 60),
             ("b1b2c3d4e5f6a1b2c3d4e5f6", "Read the club's January list", f"Books / library-lead ({addresses['library-lead']})", 60),
             ("a1b2c3d4e5f6a1b2c3d4e5f6", "Remember the herb bed", None, 20)]
    ledger = []
    for nonce, text, routed, age in notes:
        created = iso(now_ms - age * 60_000)
        file = f"{created[:10]}-owner-{text.lower().replace(' ', '-')[:30]}-{nonce[:6]}.md"
        folder = hq / "INBOX" / ("triaged" if routed else "")
        front = f"---\ntitle: {text}\nfrom: owner\nvia: portal\nmachine: hub-node\ndate: {created[:10]}\ncreated: {created}\nkind: note\n"
        (folder / file).write_text(front + (f"routed_to: {routed}\n" if routed else "") + f"---\n{text}\n")
        if routed:
            os.utime(folder / file, (now_ms / 1000 - age * 60 + 600,) * 2)
        ledger.append({"nonce": nonce, "file": file, "created": created, "kind": "note", "due": None, "for": None,
                       "title": text, "text": text})
    (state / "notes.jsonl").write_text("".join(json.dumps(x) + "\n" for x in ledger))

    answered = now_ms - 4 * hour - 5 * minute
    (state / "answers.jsonl").write_text(json.dumps({
        "type": "answer", "id": "e1e2e3e4e5e6e1e2e3e4e5e6", "ask_id": f"{TOOLING[0]}:{TOOLING[1]}:gate-name",
        "key": "gate-name", "desk": dict(tooling, label="Tooling / tooling"), "asked_at": iso(answered - hour),
        "question": "Gate: call the queue a line?\nThe word is on every page.", "asked_by": "Tooling / tooling-lead",
        "choice": "A", "text": "", "answer": "A: Yes", "at": iso(answered), "at_ms": answered, "by": "owner",
        "device": "192.0.2.2"}) + "\n")
    (data / "lists.json").write_text(json.dumps({"version": 1, "generated_at": stamp, "desks": lists}))
    (data / "events.jsonl").write_text("".join(json.dumps(x) + "\n" for x in events))
    return {"hq": hq, "state": state, "addresses": addresses, "now_ms": now_ms}


def session(machine, t, name, label, status, desk, role, parent, agent="claude-code", item=None):
    return {"address": f"{machine}/{t}", "machine": machine, "id": t, "name": name,
            "where": f"{label.split(' / ')[0]} / {name or 'tab'}", "agent": agent, "status": status,
            "status_ms": None, "cwd": desk, "desk": desk, "open_asks": [],
            "link": f"https://herdr.example/{machine}/{t}", "role": role, "parent": parent, "item": item}


def lines(rows):
    return [{"id": i, "text": text, "sublist": sub} for i, text, sub in rows]


def capped(items):
    return {"total": len(items), "truncated": False, "items": items}


if __name__ == "__main__":
    out = build(sys.argv[1])
    print(json.dumps({k: str(v) for k, v in out.items() if k != "addresses"}))
