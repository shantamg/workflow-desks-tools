# Review source
'flow'
import hashlib
import html
import json
import re
from urllib.parse import quote, urlsplit, urlunsplit

ARROW_MS = 150_000
HISTORY_MS = 7 * 24 * 3600_000
HISTORY_PER_CAT = 60
HISTORY_DESK = 120
ACTIVITY_SHOWN = 40
NOTE_BODY_MAX = 4000

YOU = "you"


KINDS = {
    "note":      {"label": "note",      "arrow": True},
    "routed":    {"label": "note",      "arrow": True},
    "handup":    {"label": "hand-up",   "arrow": True},
    "ask":       {"label": "ask",       "arrow": True},
    "answer":    {"label": "answer",    "arrow": True},
    "message":   {"label": "message",   "arrow": True},
    "spawn":     {"label": "new",       "arrow": True},
    "pickup":    {"label": "picked up", "arrow": True},
    "done":      {"label": "done",      "arrow": True},
    "ready":     {"label": "ready",     "arrow": True},
    "milestone": {"label": "milestone", "arrow": False},
    "asklog":    {"label": "ask",       "arrow": False},
    "status":    {"label": "status",    "arrow": False},
}



CATS = (("needs", "Needs you"), ("fyi", "FYI"), ("yours", "Your notes"), ("bots", "Bot to bot"), ("work", "Desk work"))
KIND_CAT = {"note": "yours", "routed": "yours", "answer": "yours", "handup": "bots", "message": "bots",
            "spawn": "bots", "ready": "work", "pickup": "work", "done": "work", "milestone": "work",
            "asklog": "work", "status": "work"}
PRIORITY = {1: "Urgent", 2: "Blocking", 3: "Can wait"}
SHEETS = ("item", "ask", "note", "handup", "agent")

ADDRESS = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,23}/t[0-9a-z]{1,6}")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
PR_URL = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")
PR_SOURCE = re.compile(r"pr:([\w.-]+)/([\w.-]+)#(\d+)(?:@[0-9A-Za-z._-]{1,64})?")
PR_REF = re.compile(r"(?<![\w#/])([A-Za-z][\w.-]*)?#(\d+)(?!\d)")
PR_WORDS = ("pr", "prs", "draft", "drafts")
PROJECT_PATH = re.compile(r"(?<![\w/.-])projects/([A-Za-z0-9][\w.-]*?)(?:/([\w./-]*\.md))?(?![\w/-])")
PROJECT_DOCS = ("BRIEF.md", "STATUS.md", "DESIGN.md")
REV = re.compile(r"@[0-9A-Za-z._-]{1,64}$")


def e(value):
    return html.escape("" if value is None else str(value), quote=True)


def iso_ms(text):

    import datetime as dt
    if not isinstance(text, str):
        return None
    try:
        return int(dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def utc_stamp(ms):

    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def iso_of(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def desk_id(machine, path):
    return f"d:{machine}:{path}"


def session_id(address):
    return f"s:{address}"


def short_label(label):

    return str(label or "").rsplit(" / ", 1)[-1] or str(label or "?")


def dom_id(node):

    return "n" + hashlib.sha256(node.encode()).hexdigest()[:12]


def item_ref(desk, item):
    return f"item={desk['machine']}:{desk['path']}^{item}"


def sheet_href(ref):

    kind, _, value = ref.partition("=")
    if kind == "ask":
        return f"/item/{quote(value, safe='')}"
    return f"/flow?{kind}={quote(value, safe=':/')}"


def first_line(text, limit=90):
    line = str(text or "").strip().split("\n", 1)[0]
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def word_in(word, text):

    return re.search(rf"(?<![A-Za-z0-9-]){re.escape(word)}(?![A-Za-z0-9-])", text, re.I) is not None


ITEM_REF = r"\^[a-z0-9][a-z0-9-]*"
ITEM_ID = re.compile(r"\^?([a-z0-9][a-z0-9-]{0,39})")
UNREAD = "other work at "
OPEN_SECTIONS = ("Now", "Next", "Waiting on owner")
STANDING = re.compile(r"\bstanding item\b", re.I)
NO_TEXT = "A STATUS line (its text is not at HQ)"


def plain_words(text, limit=90, sentence=True):

    text = re.sub(rf"\([^()]*{ITEM_REF}[^()]*\)|{ITEM_REF}", " ", redact_urls(str(text or "")))
    text = re.sub(r"\s+([,.;:])", r"\1", " ".join(text.split())).strip(" ,;:")
    if sentence:
        text = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if len(text) > limit:
        cut = text.rfind(" ", 0, limit + 1)
        if cut < 0:
            cut = text.find(" ")
            if cut < 0:
                return text if len(text) <= 160 else ""
        text = text[:cut].rstrip(" ,;:(") + "…"
    return text


def desk_lines(lists, journal):

    lines, complete = {}, set()
    for d in lists or []:
        if not isinstance(d, dict):
            continue
        parts = [d.get(k) for k in ("now", "waiting_on_owner", "next")]
        if all(isinstance(p, dict) and not p.get("truncated") for p in parts):
            complete.add((d.get("machine"), d.get("path")))
        for part in parts:
            for i in (part.get("items") or []) if isinstance(part, dict) else []:
                if isinstance(i, dict) and i.get("id"):
                    lines[(d.get("machine"), d.get("path"), i["id"])] = str(i.get("full_text") or i.get("text") or "")
    seen = {}
    for r in sorted((r for r in journal or [] if isinstance(r, dict) and isinstance(r.get("desk"), dict)),
                    key=lambda r: str(r.get("at") or "")):
        key = (r["desk"].get("machine"), r["desk"].get("path"), r.get("id"))
        if r.get("cmd") in ("add", "move", "done", "drop"):
            placed = r["cmd"] in ("add", "move") and str(r.get("section") or "").split("/")[0] in OPEN_SECTIONS
            seen[key] = str(r.get("full_text") or r.get("text") or seen.get(key) or "") if placed else None
        elif (r.get("full_text") or r.get("text")) and seen.get(key) is not None:
            seen[key] = str(r.get("full_text") or r["text"])
    for key, text in seen.items():
        if key[:2] not in complete:
            lines.setdefault(key, text)
    return lines, complete


def blocked_line(ask, lines, complete):

    raw = " ".join(str(ask.get("blocks") or "").split()) if isinstance(ask.get("blocks"), str) else ""
    if not raw:
        return "", False
    m = ITEM_ID.fullmatch(raw)
    if not m:
        words = plain_words(raw, 160, sentence=False)
        return words, bool(words)
    dk = ask.get("desk") or {}
    key = (dk.get("machine"), dk.get("path"), m[1])
    text = lines.get(key, None if key[:2] in complete else "")
    if text is None or STANDING.search(text):
        return "", False
    return plain_words(text) or UNREAD + str(dk.get("label") or dk.get("path") or "its desk"), True


def owner_view(asks, lists, journal=()):

    lines, complete = desk_lines(lists, journal)
    out = []
    for a in asks:
        words, blocking = blocked_line(a, lines, complete)
        a = dict(a, blocks_words=words, blocking=blocking,
                 blocks_line=("Blocks " if words.startswith(UNREAD) else "Blocks: ") + words if words else "")
        p = a.get("priority") if a.get("priority") in PRIORITY and not isinstance(a.get("priority"), bool) else 2
        if p == 2 and not blocking and a.get("kind") != "fyi":
            a["priority"] = 3
        dk = a.get("desk") or {}
        named = {}
        for o in a.get("options") or []:
            texts = [lines.get((dk.get("machine"), dk.get("path"), ref[1:])) for ref in re.findall(ITEM_REF, str(o))]
            if texts:
                named[str(o)] = "; ".join(dict.fromkeys(plain_words(t) or NO_TEXT for t in texts))
        if named:
            a["option_words"] = named
        out.append(a)
    return out




REVIEW_KEY = "review-"


def is_review(ask):

    return (ask.get("kind") == "review" or isinstance(ask.get("review"), dict)
            or str(ask.get("key") or "").startswith(REVIEW_KEY)
            or str(ask.get("question") or "").startswith("Meeting review:"))


def ask_ref(ask_id):

    return "ask=" + hashlib.sha256(str(ask_id).encode()).hexdigest()[:16]


def ask_named(key):

    key = str(key or "")
    if key.startswith(REVIEW_KEY):
        m = DATE.search(key)
        return "meeting review" + (f" of {m.group(0)}" if m else "")
    return f"ask {key}"


def event_ref(ev):

    return "e" + hashlib.sha256(str(ev["id"]).encode()).hexdigest()[:12]


def ask_cat(ask):

    cat = ask.get("cat")
    if cat in ("needs", "fyi", "reply"):
        return cat
    return "fyi" if ask.get("kind") == "fyi" and ask.get("priority") != 1 else "needs"


def ask_title(ask):
    if is_review(ask):
        mid = str((ask.get("review") or {}).get("meeting") or "")
        m = DATE.match(mid) or DATE.search(first_line(ask.get("question"))) or DATE.search(str(ask.get("key") or ""))
        return "Meeting review" + (f" of {m.group(0)}" if m else "")
    return first_line(ask.get("question"), 140) or str(ask.get("key") or "An ask")


def note_title(note):

    if (note.get("voice") or {}).get("meeting"):
        return "Meeting recording"
    return note.get("title") or "Your note"


def ask_address(ask):
    by = ask.get("asked_by") or {}
    return f"{by['machine']}/{by['terminal']}" if by.get("machine") and by.get("terminal") else None




def build_tree(inp):

    hq_key = (inp["hq"]["machine"], inp["hq"]["path"])
    lists = {(d.get("machine"), d.get("path")): d for d in inp.get("lists") or [] if isinstance(d, dict)}
    desks, order = {}, []

    def new_desk(machine, path, label, lst, reachable=True, error=None, pushed=False):
        ident = desk_id(machine, path)
        desks[ident] = {"id": ident, "machine": machine, "path": path, "label": label, "short": short_label(label),
                        "reachable": reachable, "error": error, "lead": None, "workers": [], "others": [],
                        "projects": [], "pushed": pushed, "lists": lst,
                        "files": {"now": [], "asks": [], "notes": [], "inbox": []}, "queues": [],
                        "counts": {"now": 0, "asks": 0, "needs": 0}}
        order.append(ident)
        return desks[ident]

    for d in inp.get("desks") or []:
        if not (isinstance(d, dict) and d.get("machine") and d.get("path")):
            continue
        lst = lists.get((d["machine"], d["path"])) or {}
        desk = new_desk(d["machine"], d["path"], d.get("label") or lst.get("label") or d["path"], lst,
                        bool(d.get("reachable")), d.get("error"))
        desk["counts"]["now"] = d.get("now") or 0

    for a in inp.get("asks") or []:
        dk = a.get("desk") or {}
        if dk.get("pushed_at") and dk.get("machine") and dk.get("path") \
                and desk_id(dk["machine"], dk["path"]) not in desks:
            new_desk(dk["machine"], dk["path"], dk.get("label") or dk["path"], {}, pushed=True)

    sessions = {}
    by_desk = {}
    asks_by_address = {}
    for a in inp.get("asks") or []:
        addr = ask_address(a)
        asks_by_address[addr] = asks_by_address.get(addr, 0) + 1
    for s in inp.get("sessions") or []:
        if not (isinstance(s, dict) and s.get("address")):
            continue
        item = s.get("item")
        node = {"id": session_id(s["address"]), "address": s["address"], "name": s.get("name") or s.get("id"),
                "where": s.get("where"), "status": s.get("status"), "role": s.get("role"), "agent": s.get("agent"),
                "parent": s.get("parent"), "desk": None, "asks": asks_by_address.get(s["address"], 0), "children": [],
                "item": item if isinstance(item, str) and SLUG.fullmatch(item) else None,
                "link": s.get("link") if str(s.get("link") or "").startswith("https://") else None}
        sessions[s["address"]] = node
        if s.get("desk"):
            ident = desk_id(s["machine"], s["desk"])
            if ident in desks:
                node["desk"] = ident
                by_desk.setdefault(ident, []).append(node)
    for ident, members in by_desk.items():
        place_sessions(desks[ident], members)

    for a in inp.get("asks") or []:
        dk = a.get("desk") or {}
        ident = desk_id(dk.get("machine"), dk.get("path"))
        if ident in desks:
            desks[ident]["files"]["asks"].append(a)


    hq_id = desk_id(*hq_key)
    for n in inp.get("notes") or []:
        target = note_target(n, sessions, desks, hq_id)
        if target and target in desks:
            desks[target]["files"]["notes"].append(n)
    if hq_id in desks:
        desks[hq_id]["files"]["inbox"] = list(inp.get("inbox") or [])

    ready = {}
    for r in inp.get("ready") or []:
        dk = r.get("desk") if isinstance(r, dict) else None
        if isinstance(dk, dict) and r.get("id"):
            ready[(desk_id(dk.get("machine"), dk.get("path")), r["id"])] = r
    items = {}
    for d in desks.values():
        d["queues"] = desk_queues(d, ready)
        d["counts"]["asks"] = len(d["files"]["asks"])
        d["counts"]["needs"] = sum(1 for a in d["files"]["asks"] if ask_cat(a) == "needs")
        now = (d["lists"].get("now") or {}) if d["lists"] else {}
        d["files"]["now"] = [i for i in now.get("items") or [] if isinstance(i, dict)]
        if d["lists"]:
            d["counts"]["now"] = now.get("total", len(d["files"]["now"]))
        for key, where in (("now", "Now"), ("waiting_on_owner", "Waiting on owner"), ("next", "Next")):
            for i in ((d["lists"].get(key) or {}).get("items") or []) if d["lists"] else []:
                if isinstance(i, dict) and i.get("id"):
                    items[(d["id"], i["id"])] = dict(i, where=where + (f" / {i['sublist']}" if i.get("sublist") else ""))

    for s in sessions.values():
        s["item_text"] = plain_words((items.get((s["desk"], s["item"])) or {}).get("text"), 60) if s["item"] else ""

    journal = {}
    for r in (inp.get("flow") or {}).get("journal") or []:
        dk = r.get("desk") if isinstance(r, dict) else None
        if isinstance(dk, dict) and isinstance(r.get("id"), str) and iso_ms(r.get("at")) is not None:
            journal.setdefault((desk_id(dk.get("machine"), dk.get("path")), r["id"]), []).append(r)
    for recs in journal.values():
        recs.sort(key=lambda r: r["at"])


    roots = []
    for ident in order:
        d = desks[ident]
        parent = next((p for p in order if p != ident and desks[p]["machine"] == d["machine"]
                       and d["path"].startswith(desks[p]["path"].rstrip("/") + "/projects/")), None)
        (desks[parent]["projects"] if parent else roots).append(d)
    hq = desks.get(hq_id)
    machines = []
    for d in roots:
        if d is hq:
            continue
        name = "the Mac" if d["pushed"] and d["machine"] == "mac" else d["machine"]
        group = next((m for m in machines if m["name"] == name), None)
        if group is None:
            group = {"name": name, "desks": [], "pushed": d["pushed"]}
            machines.append(group)
        group["desks"].append(d)
    tree = {"hq": hq, "machines": machines, "desks": desks, "sessions": sessions, "items": items,
            "journal": journal, "ready": ready, "repos": known_repos(inp)}
    tree["you"] = you_rows(inp, tree)
    return tree


def is_ready_item(item):
    return str(item.get("sublist") or "").strip().lower() == "ready to publish"


def desk_queues(d, ready):

    lst = d["lists"] or {}
    asks = d["files"]["asks"]

    def block(key):
        b = lst.get(key) or {}
        rows = [i for i in b.get("items") or [] if isinstance(i, dict)]
        return rows, (b.get("total", len(rows)) if b.get("truncated") else len(rows))

    def line(i, meta=""):
        ident = i.get("id")
        return {"title": i.get("text") or (NO_TEXT if ident else "A line"),
                "meta": " · ".join(x for x in (f"^{ident}" if ident else "", meta) if x),
                "ref": item_ref(d, ident) if ident else None, "item": ident}

    now, now_total = block("now")
    ready_rows = [i for i in now if is_ready_item(i)]
    work_rows = [i for i in now if not is_ready_item(i)]
    waiting, waiting_total = block("waiting_on_owner")
    nxt, next_total = block("next")
    wrong, wrong_total = block("went_wrong")
    out = [
        ("needs", "Needs you", "needs", [ask_row(a) for a in asks if ask_cat(a) == "needs"], None),
        ("fyi", "FYI", "fyi", [ask_row(a) for a in asks if ask_cat(a) != "needs"], None),
        ("notes", "Your notes", "yours", [note_row(n) for n in d["files"]["notes"]], None),
        ("inbox", "Hand-ups", "bots", [{"title": i.get("title") or i.get("file"), "meta": f"from {i.get('from') or '?'}",
                                        "ref": f"handup={i.get('file')}"} for i in d["files"]["inbox"]], None),
        ("now", "Now", "work", [line(i, i.get("sublist") or "") for i in work_rows],
         now_total - len(ready_rows)),
        ("ready", "Ready to publish", "wait", [line(i, ready_meta(ready.get((d["id"], i.get("id"))))) for i in ready_rows],
         None),
        ("waiting", "Waiting on owner", "wait", [line(i, i.get("sublist") or "") for i in waiting], waiting_total),
        ("next", "Next", "work", [line(i, i.get("sublist") or "") for i in nxt], next_total),
        ("wrong", "Went wrong", "work", [{"title": i.get("text") or "", "meta": " · ".join(
            x for x in (str(i.get("date") or ""), f"entry {i['n']}" if i.get("n") else "") if x), "ref": None}
            for i in wrong], wrong_total),
    ]
    return [{"key": key, "name": name, "cat": cat, "rows": rows, "total": max(total or 0, len(rows)),
             "more": max(0, (total or 0) - len(rows))} for key, name, cat, rows, total in out if rows]


def ready_meta(r):
    if not r:
        return "ready"
    bits = ["PR " + ", ".join(str(p) for p in r["prs"])] if r.get("prs") else []
    bits.append("asked" if r.get("asked") else "not asked yet")
    return " · ".join(bits)


def ask_row(a):
    cat = ask_cat(a)
    p = a.get("priority") if a.get("priority") in PRIORITY else 2
    blocks = a.get("blocks_line") or "" if cat == "needs" and p == 2 else ""
    return {"title": ask_title(a), "meta": blocks, "ref": ask_ref(a.get("id")),
            "pri": (p, PRIORITY[p]) if cat == "needs" else (0, "Reply" if cat == "reply" else "FYI")}


def note_row(n):
    where = f"sent to {n['routed_to']}" if n.get("routed_to") else {"new": "in HQ's inbox"}.get(n.get("state"), "")
    return {"title": note_title(n), "meta": where, "ref": f"note={n.get('nonce')}"}


def you_rows(inp, tree):

    waiting = inp.get("waiting")
    needs = [a for a in inp.get("asks") or [] if isinstance(a, dict) and a.get("id") and ask_cat(a) == "needs"]
    return {"id": YOU, "asks": len(needs) if waiting is None else waiting}


def place_sessions(desk, members):

    leads = [s for s in members if s["role"] == "lead"]
    if not leads and not any(s["role"] for s in members):

        leads = [s for s in members if "lead" in str(s["name"] or "").lower()
                 or str(s["name"] or "").lower() == desk["short"].lower()]
    lead = next((s for s in leads if s["status"] is not None), leads[0] if leads else None)
    desk["lead"] = lead
    here = {s["address"]: s for s in members}
    for s in members:
        if s is lead:
            continue
        parent = here.get(s["parent"]) if s["parent"] else None
        if parent is not None and parent is not s and not is_descendant(parent, s, here):
            parent["children"].append(s)
        elif s["role"] in ("worker", "lead") or (s["agent"] and s["agent"] not in ("bash", "zsh", "sh")):
            (lead["children"] if lead else desk["workers"]).append(s)
        else:
            desk["others"].append(s)
    if lead is None:
        return
    desk["workers"] = lead["children"]


def is_descendant(node, ancestor, here, depth=0):

    while node is not None and depth < 50:
        if node is ancestor:
            return True
        node = here.get(node["parent"]) if node["parent"] else None
        depth += 1
    return False


SESSION_REF = re.compile(r"\((?P<addr>[A-Za-z0-9._-]+/t[0-9a-z]+)\)\s*$")


ROUTED_SESSION_REF = re.compile(r"^(?P<space>[^/]+?) / (?P<name>.+) \((?P<addr>[A-Za-z0-9._-]+/t[0-9a-z]+)\)$")


def first_routed_session(ref):

    parts = re.split(r"(\([A-Za-z0-9._-]+/t[0-9a-z]+\))(?: and |, *)", str(ref or "").strip())
    parts = [a + b for a, b in zip(parts[::2], parts[1::2])] + [parts[-1]]
    matches = [ROUTED_SESSION_REF.fullmatch(part) for part in parts]
    return matches[0] if all(matches) else None


def note_target(note, sessions, desks, hq_id):

    routed = note.get("routed_to")
    if not routed:
        return hq_id if note.get("state") == "new" else None
    m = first_routed_session(routed)
    if m and m["addr"] in sessions and sessions[m["addr"]]["desk"]:
        return sessions[m["addr"]]["desk"]
    space = m["space"] if m else str(routed).split(" (", 1)[0].strip().split(" / ", 1)[0]
    return next((d["id"] for d in desks.values() if d["label"].split(" / ", 1)[0] == space), None)




def repo_names(repo):

    r = repo.lower()
    parts = [p for p in re.split(r"[-_.]", r) if p]
    return {r} | ({"".join(p[0] for p in parts)} if len(parts) > 1 else set())


def known_repos(inp):

    texts = []
    for d in inp.get("lists") or []:
        for key in ("now", "next", "waiting_on_owner"):
            texts += [str(i.get("text") or "") for i in ((d.get(key) or {}).get("items") or []) if isinstance(i, dict)]
    texts += [str(a.get("question") or "") for a in inp.get("asks") or [] if not is_review(a)]
    texts += [str(r.get("line") or "") for r in inp.get("ready") or [] if isinstance(r, dict)]
    found = set()
    for r in (inp.get("flow") or {}).get("journal") or []:
        texts.append(str(r.get("text") or ""))
        found |= {m.group(1, 2) for s in r.get("source") or [] for m in [PR_SOURCE.fullmatch(str(s))] if m}
    for t in texts:
        found |= {(o, r) for o, r, _ in PR_URL.findall(t)}
    out, clash = {}, set()
    for owner, repo in sorted(found):
        for name in repo_names(repo):
            if name in out and out[name] != f"{owner}/{repo}":
                clash.add(name)
            out[name] = f"{owner}/{repo}"
    return {k: v for k, v in out.items() if k not in clash}


def find_prs(text, sources=(), labels=(), repos=None):

    repos = repos or {}
    full, loose = {}, []
    for owner, repo, n in PR_URL.findall(str(text or "")):
        full.setdefault((repo.lower(), int(n)), f"{owner}/{repo}")
    for s in sources or ():
        m = PR_SOURCE.fullmatch(str(s))
        if m:
            full.setdefault((m.group(2).lower(), int(m.group(3))), f"{m.group(1)}/{m.group(2)}")
    refs = PR_REF.findall(PR_URL.sub(" ", str(text or "")))
    for label in labels or ():
        refs += PR_REF.findall(str(label))
    for prefix, n in refs:
        n = int(n)
        name = prefix.lower() if prefix and prefix.lower() not in PR_WORDS else None
        slug = repos.get(name) if name else None
        if slug:
            full.setdefault((slug.split("/")[1].lower(), n), slug)
        elif name:
            if (name, n) not in loose and not any(name in repo_names(r) and num == n for r, num in full):
                loose.append((name, n))
        elif (None, n) not in loose:
            loose.append((None, n))
    numbers = {n for _, n in full}
    out = [{"label": f"{slug}#{n}", "href": f"https://github.com/{slug}/pull/{n}"} for (_, n), slug in full.items()]
    out += [{"label": f"{name}#{n}" if name else f"#{n}", "href": None} for name, n in loose
            if name or n not in numbers]
    return out


def project_docs(desk, text, sources=()):

    out, seen = [], set()

    def add(path, note=""):
        if path not in seen:
            seen.add(path)
            out.append({"path": path, "note": note})

    root = desk["path"].rstrip("/")
    names = []
    for s in sources or ():
        if str(s).startswith("file:"):
            path = redact_urls(str(s)[5:])
            if REDACTED_URL in path:
                continue
            rev = REV.search(path)
            path = REV.sub("", path)
            add(path if path.startswith("/") else f"{root}/{path}", f"at {rev.group(0)[1:]}" if rev else "")
            names += [m.group(1) for m in PROJECT_PATH.finditer(path)]
    for m in PROJECT_PATH.finditer(str(text or "")):
        if m.group(2):
            add(f"{root}/projects/{m.group(1)}/{m.group(2)}")
        names.append(m.group(1))
    for name in dict.fromkeys(names):
        for doc in PROJECT_DOCS:
            add(f"{root}/projects/{name}/{doc}")
    if re.search(r"/projects/[^/]+$", root):
        for doc in PROJECT_DOCS:
            add(f"{root}/{doc}")
    return out




STATUS_SAID = {"add": "added", "move": "moved", "edit": "reworded", "drop": "dropped", "done": "done",
               "start": "started", "ready": "marked ready", "unready": "not ready"}


def journal_kind(rec):

    cmd, section = rec.get("cmd"), str(rec.get("section") or "")
    top = section.split("/", 1)[0]
    leaf = section.rsplit("/", 1)[-1]
    if cmd == "milestone":
        return "milestone"
    if cmd in ("ask", "answered", "withdrawn") and rec.get("ask"):
        return "asklog"
    if cmd == "start" and rec.get("worker"):
        return "pickup"
    if leaf == "Ready to publish" and cmd in ("add", "move"):
        return "ready"
    if top == "Now" and cmd in ("add", "move"):
        return "pickup"
    if cmd == "done" and top in ("Now", "Next"):
        return "done"
    return "status"


def node_of(address, index):

    return session_id(address) if address in index["sessions"] else None


def flow_events(inp, tree, spawned=(), now_ms=None, since_ms=None):

    desks, sessions = tree["desks"], tree["sessions"]
    hq_id = tree["hq"]["id"] if tree["hq"] else None
    machines = {d["machine"] for d in desks.values()}
    out = []

    def session_name(address):

        if address in sessions:
            return sessions[address]["name"]
        if isinstance(address, str) and ADDRESS.fullmatch(address) and address.split("/")[0] in machines:
            return f"ended session {address}"
        return "a session"

    def name(node):
        if node == YOU:
            return "you"
        if node and node.startswith("s:"):
            return session_name(node[2:])
        if node in desks:
            return desks[node]["short"]
        return "?"

    def desk_of(node):
        if node in desks:
            return node
        if node and node.startswith("s:") and node[2:] in sessions:
            return sessions[node[2:]]["desk"]
        return None

    def add(ident, kind, at_ms, src, dst, say, always=False, **more):
        if at_ms is None or dst is None or (since_ms is not None and at_ms < since_ms and not always):
            return
        who = more.pop("who", None) or (name(src) if src else None)
        whom = more.pop("whom", None) or name(dst)
        desk = more.pop("desk", None) or desk_of(src if src not in (None, YOU) else dst)
        if src == dst or not KINDS[kind]["arrow"]:
            src = None
        out.append({"id": ident, "kind": kind, "at_ms": at_ms, "src": src, "dst": dst, "flash": dst, "say": say,
                    "cat": more.pop("cat", None) or KIND_CAT[kind], "label": more.pop("label", None) or KINDS[kind]["label"],
                    "who": who, "whom": whom, "desk": desk, "text": more.pop("text", None), "ref": more.pop("ref", None),
                    "by": more.pop("by", None), "item": more.pop("item", None)})

    def desk_or_session(machine, path, address=None):
        if address and address in sessions:
            return session_id(address)
        ident = desk_id(machine, path)
        return ident if ident in desks else None


    for n in inp.get("notes") or []:
        at = iso_ms(n.get("created"))
        title = note_title(n)
        ref = f"note={n.get('nonce')}"
        if hq_id:
            add(f"note:{n.get('nonce')}", "note", at, YOU, hq_id, f"Your note reached HQ: {title}",
                text=title, ref=ref, who="You", whom="HQ")
        if n.get("routed_to") and n.get("routed_at_ms"):
            target = note_target(n, sessions, desks, hq_id)
            m = first_routed_session(n["routed_to"])
            dst = session_id(m["addr"]) if m and m["addr"] in sessions else target
            add(f"routed:{n.get('nonce')}", "routed", n["routed_at_ms"], hq_id, dst,
                f"HQ passed your note to {name(dst)}: {title}", text=title, ref=ref, who="HQ", label="note passed on",
                desk=desk_of(dst))


    inbox = {i.get("file"): i for i in (inp.get("inbox_meta") or []) + (inp.get("inbox") or [])}
    for ev in inp.get("events") or []:
        if ev.get("kind") != "inbox_new" or not hq_id:
            continue
        file = str(ev.get("id") or "").split(":", 1)[-1]
        item = inbox.get(file) or {}
        if item.get("from") == "owner":
            continue
        src = None
        if item.get("desk") and item.get("machine"):
            src = desk_or_session(item["machine"], item["desk"], session_address(item.get("session")))
        if src is None:
            label = from_label(ev.get("text"))
            src = next((d["id"] for d in desks.values() if d["label"] == label), None)
        title = item.get("title") or title_of_event(ev)
        add(ev.get("id"), "handup", iso_ms(ev.get("at")), src, hq_id,
            f"Hand-up to HQ from {name(src) if src else 'a desk'}: {title}", text=title, whom="HQ",
            who=name(src) if src else "a desk", ref=f"handup={file}" if file in inbox else None)


    open_asks = {}
    for a in inp.get("asks") or []:
        dk = a.get("desk") or {}
        open_asks[(desk_id(dk.get("machine"), dk.get("path")), a.get("key"))] = a
        src = desk_or_session(dk.get("machine"), dk.get("path"), ask_address(a))
        cat, title = ask_cat(a), ask_title(a)
        add(f"ask:{a.get('id')}:{a.get('asked_at')}", "ask", iso_ms(a.get("asked_at")), src, YOU,
            f"{name(src)} asked you: {first_line(title)}", always=True, cat="needs" if cat == "needs" else "fyi",
            label={"needs": "asks you", "fyi": "FYI", "reply": "reply to your note"}[cat], text=title,
            ref=ask_ref(a.get("id")), whom="you", by=src if src and src.startswith("s:") else None)


    questions = {}
    for r in inp.get("answers") or []:
        machine, _, rest = str(r.get("ask_id") or "").partition(":")
        path, _, key = rest.rpartition(":")
        dst = desk_or_session(machine, path)
        review = r.get("item") is not None or is_review(r) or key.startswith(REVIEW_KEY)
        text = "a meeting review item" if review else first_line(r.get("question"))
        if not review:
            questions[(desk_id(machine, path), key)] = text
        ask = open_asks.get((desk_id(machine, path), key))
        add(f"answer:{r.get('id')}", "answer", r.get("at_ms"), YOU, dst, f"You answered {name(dst)}: {text}",
            text=text, who="You", label="your answer", ref=ask_ref(ask.get("id")) if ask else None)

    flow = inp.get("flow") or {}

    for i, m in enumerate(flow.get("messages") or []):
        dk = m.get("desk") or {}
        desk_node = desk_or_session(dk.get("machine"), dk.get("path"))
        to = node_of(m.get("to"), tree)
        dst = to or desk_node
        for j, sender in enumerate(m.get("from") or []):
            src = node_of(sender, tree)
            who, whom = session_name(sender), session_name(m.get("to"))
            add(f"message:{m.get('at')}:{src or j}:{dst}", "message", iso_ms(m.get("at")), src, dst,
                f"Message from {name(src) if src else 'a session'} to {name(dst)}", who=who, whom=whom,
                desk=desk_node, ref=f"agent={m['to']}" if to else f"agent={sender}" if src else None, by=src)


    texts = {key: i.get("text") for key, i in tree["items"].items()}
    for key, recs in tree["journal"].items():
        texts.setdefault(key, next((r["text"] for r in reversed(recs) if r.get("text")), None))
    for r in flow.get("journal") or []:
        dk = r.get("desk") or {}
        desk_node = desk_or_session(dk.get("machine"), dk.get("path"))
        if desk_node is None:
            continue
        by = node_of(r.get("by"), tree)
        kind, cmd = journal_kind(r), r.get("cmd")
        item = r.get("id") if isinstance(r.get("id"), str) else None
        text = r.get("text") or texts.get((desk_node, item)) or "an item"
        at, ident = iso_ms(r.get("at")), f"j:{r.get('at')}:{r.get('id') or r.get('ask')}:{cmd}"
        common = {"item": item, "desk": desk_node, "ref": item_ref(desks[desk_node], item) if item else None}
        result = " · ".join(str(x) for x in (r.get("result"), r.get("note")) if x)
        if kind == "pickup" and cmd == "start":
            worker = node_of(r.get("worker"), tree)
            add(ident, kind, at, desk_node, worker or desk_node, f"{session_name(r.get('worker'))} started on: {text}",
                text=text, by=worker, who=name(desk_node), whom=session_name(r.get("worker")), label="started",
                **common)
        elif kind == "pickup":
            add(ident, kind, at, desk_node, by or desk_node, f"{name(by) if by else name(desk_node)} picked up: {text}",
                text=text, by=by, who=name(desk_node), whom=name(by) if by else name(desk_node), **common)
        elif kind == "done":
            add(ident, kind, at, by, desk_node, f"Done at {name(desk_node)}: {text}",
                text=text + (f" ({result})" if result else ""), by=by, who=name(by) if by else name(desk_node),
                whom=name(desk_node), **common)
        elif kind == "ready":
            add(ident, kind, at, desk_node, YOU, f"Ready for you at {name(desk_node)}: {text}", text=text, by=by,
                who=name(desk_node), whom="you", label="ready for you", **common)
        elif kind == "milestone":
            step = f"{r.get('name') or 'a step'}" + (f" ({result})" if result else "")
            add(ident, kind, at, None, desk_node, f"{name(desk_node)}: milestone {step} on {text}",
                text=f"{step}: {text}", by=by, who=name(by) if by else name(desk_node), whom=name(desk_node), **common)
        elif kind == "asklog":
            key = (desk_node, r.get("ask"))
            if cmd == "ask" and key in open_asks:
                continue
            said = {"ask": "ask opened (closed since)", "answered": "ask answered", "withdrawn": "ask withdrawn"}[cmd]
            text = questions.get(key) or ask_named(r.get("ask"))
            add(ident, kind, at, None, desk_node, f"{name(desk_node)}: {said}: {text}", text=text, by=by, label=said,
                who=name(by) if by else name(desk_node), whom=name(desk_node), desk=desk_node,
                ref=ask_ref(open_asks[key].get("id")) if key in open_asks else None)
        else:
            add(ident, "status", at, None, desk_node,
                f"{name(desk_node)}: {cmd} in {r.get('section') or 'STATUS.md'}: {text}",
                text=f"{r.get('section') or 'STATUS.md'}: {text}" + (f" ({result})" if result else ""),
                by=by, who=name(by) if by else name(desk_node), whom=name(desk_node),
                label=STATUS_SAID.get(cmd, str(cmd or "status")), **common)


    for address, at in spawned:
        s = sessions.get(address)
        if s is None:
            continue
        src = session_id(s["parent"]) if s["parent"] in sessions else None
        if src is None and s["desk"]:
            lead = desks[s["desk"]]["lead"]
            src = lead["id"] if lead and lead is not s else s["desk"]
        add(f"spawn:{address}:{at}", "spawn", at, src, s["id"],
            f"New session {s['name']}" + (f" started by {name(src)}" if src else ""), ref=f"agent={address}",
            label="new session", desk=s["desk"])

    out.sort(key=lambda ev: (ev["at_ms"], ev["id"]))
    return out


def arrows(events, now_ms, window_ms=ARROW_MS):

    latest = {}
    for ev in events:
        if ev["src"] and now_ms - ev["at_ms"] < window_ms:
            latest[(ev["src"], ev["dst"])] = ev
    return sorted(latest.values(), key=lambda ev: ev["at_ms"])


def flashes(events, now_ms, window_ms=ARROW_MS):

    return [ev for ev in events if now_ms - ev["at_ms"] < window_ms]


def touches(ev, desk, tree):

    ids = {desk["id"]} | {s["id"] for s in tree["sessions"].values() if s["desk"] == desk["id"]}
    return ev["src"] in ids or ev["dst"] in ids or ev.get("desk") == desk["id"]


def history(events, per_cat=HISTORY_PER_CAT):

    counts = {cat: 0 for cat, _ in CATS}
    kept = []
    for ev in sorted(events, key=lambda ev: (-ev["at_ms"], ev["id"])):
        counts[ev["cat"]] += 1
        if counts[ev["cat"]] <= per_cat:
            kept.append(ev)
    return kept, counts


def agent_activity(events, address):

    sid = session_id(address)
    mine = [ev for ev in events if sid in (ev["src"], ev["dst"], ev.get("by"))]
    return sorted(mine, key=lambda ev: (-ev["at_ms"], ev["id"]))


def session_address(ref):
    m = SESSION_REF.search(str(ref or ""))
    return m["addr"] if m else None


def from_label(text):
    m = re.search(r"\bfrom (.+?)\s*$", str(text or ""))
    return m.group(1) if m else None


def title_of_event(ev):
    m = re.search(r'"(.+?)"', str(ev.get("text") or ""))
    return m.group(1) if m else "an item"




def resolve_item(ref, desk, tree):

    key, _, item = str(ref or "").rpartition("^")
    if not key:
        return desk, item
    key = key.strip("/")
    other = next((d for d in tree["desks"].values() if d["path"].rstrip("/").endswith("/" + key)), None)
    return other, item


def item_text(tree, desk, item):
    if desk is None:
        return None
    key = (desk["id"], item)
    listed = tree["items"].get(key) or {}
    return listed.get("text") or next((r["text"] for r in reversed(tree["journal"].get(key, [])) if r.get("text")), None)


def item_asks(desk, item, sources=(), ready=None, owner_asks=()):

    keys = set((ready or {}).get("asks") or []) | {s[4:] for s in sources if str(s).startswith("ask:")}
    keys.update(owner_asks)
    found = []
    for a in desk["files"]["asks"]:
        hay = "" if is_review(a) else " ".join(str(x) for x in [a.get("question"), *(a.get("options") or [])])
        blocks = str(a.get("blocks") or "")
        if a.get("key") in keys or re.search(rf"\^{re.escape(item)}(?![a-z0-9-])", hay + " " + blocks) \
                or (blocks and word_in(item, blocks)):
            found.append(a)
    return found, sorted(keys - {a.get("key") for a in found})


def item_view(tree, inp, desk, item):

    key = (desk["id"], item)
    recs = tree["journal"].get(key, [])
    listed = tree["items"].get(key)
    if not recs and not listed:
        return None
    text = item_text(tree, desk, item) or NO_TEXT
    last = next((r for r in reversed(recs) if r.get("cmd") in ("add", "move", "done", "drop")), None)
    if listed:
        where, state = listed["where"], "open"
    elif last and last["cmd"] in ("done", "drop"):
        where, state = None, "done" if last["cmd"] == "done" else "dropped"
    else:
        where, state = (last or {}).get("section"), "unlisted"
    sources = list(dict.fromkeys(s for r in recs for s in r.get("source") or [] if isinstance(s, str)))
    parent = None
    ref = next((r["parent"] for r in reversed(recs) if r.get("parent")), None)
    if ref:
        pd, pid = resolve_item(ref, desk, tree)
        parent = {"desk": pd, "id": pid, "text": item_text(tree, pd, pid), "ref": ref}
    children = []
    for (did, iid), rs in tree["journal"].items():
        d2 = tree["desks"].get(did)
        if d2 is None or (did, iid) == key:
            continue
        for r in rs:
            if r.get("parent"):
                pd, pid = resolve_item(r["parent"], d2, tree)
                if pd is desk and pid == item:
                    children.append({"desk": d2, "id": iid, "text": item_text(tree, d2, iid)})
                    break
    ready = tree["ready"].get(key)
    sessions = tree["sessions"]
    workers = [s for s in sessions.values() if s["desk"] == desk["id"] and s["item"] == item]
    workers += [sessions[r["worker"]] for r in recs if r.get("cmd") == "start" and r.get("worker") in sessions
                and sessions[r["worker"]] not in workers]
    done = next((r for r in reversed(recs) if r.get("cmd") == "done"), None)
    owner_keys = (listed or {}).get("owner_asks")
    named = [k for k in owner_keys if isinstance(k, str)] if isinstance(owner_keys, list) else []
    asks, closed = item_asks(desk, item, sources, ready, named)
    text_record = listed or next((r for r in reversed(recs) if r.get("text")), {})
    return {"desk": desk, "id": item, "text": text, "where": where, "state": state, "cut": text.endswith(("…", "...")) and not text_record.get("full_text"),
            "full_text": text_record.get("full_text"),
            "owner_wait": "owner_asks" in (listed or {}) or (where or "").split(" / ")[0] == "Waiting on owner",
            "ready": ready, "workers": workers, "sources": sources, "parent": parent, "children": children,
            "result": (done or {}).get("result"), "note": (done or {}).get("note"),
            "milestones": [r for r in recs if r.get("cmd") == "milestone"], "asks": asks, "asks_closed": closed,
            "prs": find_prs(text, sources, (ready or {}).get("prs") or [], tree["repos"]),
            "docs": project_docs(desk, text, sources),
            "attached": [dict(doc, ask=a) for a in asks if not is_review(a) for doc in a.get("docs") or []], "chain": list(reversed(recs))}


def agent_item(tree, address, events=()):

    s = tree["sessions"].get(address)
    if s is None:
        return None, None
    if s["item"]:
        return s["item"], "desk spawn --item"
    starts = [(r["at"], iid) for (did, iid), rs in tree["journal"].items() if did == s["desk"]
              for r in rs if r.get("cmd") == "start" and r.get("worker") == address]
    if starts:
        return max(starts)[1], "its start record"
    picked = [ev for ev in events if ev["kind"] == "pickup" and ev.get("by") == s["id"] and ev.get("item")]
    if picked and s["role"] != "lead":
        return picked[-1]["item"], "the line it last picked up"
    return None, None


def agent_view(tree, inp, events, address):

    s = tree["sessions"].get(address)
    if s is None:
        return None
    desk = tree["desks"].get(s["desk"])
    item, how = agent_item(tree, address, events)
    asks = [a for a in inp.get("asks") or [] if ask_address(a) == address]
    return {"session": s, "desk": desk, "parent": tree["sessions"].get(s["parent"]), "item": item, "item_how": how,
            "item_text": item_text(tree, desk, item) if item else None, "asks": asks,
            "activity": agent_activity(events, address)[:ACTIVITY_SHOWN]}




STATUS_TEXT = {"working": "working", "blocked": "blocked", "done": "done", "idle": "idle", None: "shell"}


class Ctx:


    def __init__(self, text_html=None, ask_href=None, desk_href=None, when=None, ago=None, item_html=None,
                 actions="", shell=()):
        self.text_html = text_html or e
        self.actions = actions
        self.shell = list(shell)
        self.item_html = item_html
        self.ask_href = ask_href or (lambda a: "/")
        self.desk_href = desk_href or (lambda d: "/flow?desk=" + quote(d["id"][2:], safe=":/"))
        self.when = when or utc_stamp
        self.ago = ago or (lambda ms: "")

    def time(self, ms):

        if ms is None:
            return ""
        ago = self.ago(ms)
        return f'<time datetime="{e(iso_of(ms))}">{e(self.when(ms))}</time>' + (f" · {e(ago)}" if ago else "")


def status_class(status):
    return status if status in ("working", "blocked", "done", "idle") else "none"


def render_session(s, cls=""):

    st = status_class(s["status"])
    tag = '<span class="stag lead">lead</span>' if s["role"] == "lead" else ""
    asks = f'<span class="stag ask">asks {s["asks"]}</span>' if s["asks"] else ""
    item = f'<span class="sitem">{e(s["item_text"])}</span>' if s.get("item_text") else ""
    kids = ""
    if s["children"]:
        kids = '<ul class="kids">' + "".join(render_session(c) for c in s["children"]) + "</ul>"
    ref = f"agent={s['address']}"
    return (f'<li class="sess {cls}"><a class="card s-{st}" id="{dom_id(s["id"])}" data-node="{e(s["id"])}" '
            f'href="{e(sheet_href(ref))}" data-sheet="{e(ref)}">'
            f'<span class="dot" aria-hidden="true"></span><span class="sname">{e(s["name"])}</span>{tag}{asks}{item}'
            f'<span class="swhere">{e(STATUS_TEXT.get(s["status"], s["status"]))} · {e(s["address"])}</span>'
            f"</a>{kids}</li>")


def render_row(row, anchor=False):

    pri = row.get("pri")
    mark = f' id="i-{e(row["item"])}"' if anchor and row.get("item") else ""
    inner = ((f'<span class="pri p{pri[0]}">{e(pri[1])}</span>' if pri else "")
             + f'<span class="rtitle">{e(row["title"])}</span>'
             + (f'<span class="rmeta">{e(row["meta"])}</span>' if row.get("meta") else ""))
    if row.get("ref"):
        return f'<li><a class="row"{mark} href="{e(sheet_href(row["ref"]))}" data-sheet="{e(row["ref"])}">{inner}</a></li>'
    href = row.get("href")
    external = row.get("ext")
    if href and external:
        href = safe_link(href)
    if href:
        ext = ' target="_blank" rel="noopener noreferrer"' if external else ""
        return f'<li><a class="row" href="{e(href)}"{ext}>{inner}</a></li>'
    return f'<li><div class="row plain">{inner}</div></li>'


def rows_html(rows, anchor=False):
    return '<ul class="qlist">' + "".join(render_row(r, anchor) for r in rows) + "</ul>" if rows else ""


def queue_body(q, anchor=False):

    more = f'<p class="hint">{q["more"]} more in STATUS.md</p>' if q.get("more") else ""
    return rows_html(q["rows"], anchor) + more


def render_queue(owner, q, opened=False, anchor=False, page=None):

    lid = f"q-{owner}-{q['key']}"
    head = (f'<summary><span class="qname">{e(q["name"])}</span><span class="qn">{q["total"]}</span></summary>')
    if opened or page is None:
        return (f'<details class="q c-{q["cat"]}" id="{lid}"{" open data-pin" if opened else ""}>{head}'
                f'{queue_body(q, anchor)}</details>')
    join = "&" if "?" in page else "?"
    rows = f"{page}{join}rows={q['key']}" + ("&a=1" if anchor else "")
    n = q["total"]
    return (f'<details class="q c-{q["cat"]}" id="{lid}" data-rows="{e(rows)}">{head}'
            f'<p class="qload"><a href="{e(page + join)}q={q["key"]}#{lid}">Show {"the line" if n == 1 else f"all {n}"}'
            f'</a></p></details>')


def render_queues(d, opened=None, anchor=False, page=None):
    if not d["queues"]:
        return ""
    return ('<div class="queues" aria-label="Lists of this desk">'
            + "".join(render_queue(dom_id(d["id"]), q, q["key"] == opened, anchor, page) for q in d["queues"]) + "</div>")


def walk_sessions(d):
    stack = ([d["lead"]] if d["lead"] else []) + list(d["workers"] if not d["lead"] else []) + list(d["others"])
    while stack:
        s = stack.pop()
        yield s
        stack.extend(s["children"])


def counts_line(d):
    live = sum(1 for _ in walk_sessions(d))
    bits = [f"{live} live" if live else "no one live"]
    short = {"now": "Now", "ready": "Ready", "waiting": "Waiting", "next": "Next", "wrong": "Went wrong"}
    bits += [f"{short[q['key']]} {q['total']}" for q in d["queues"] if q["key"] in short]
    return " · ".join(bits)


def desk_chips(d):

    needs, asks, notes = d["counts"]["needs"], d["counts"]["asks"], len(d["files"]["notes"])
    chips = [f'<span class="dchip c-needs">needs you {needs}</span>' if needs else "",
             f'<span class="dchip c-fyi">FYI {asks - needs}</span>' if asks - needs else "",
             f'<span class="dchip c-yours">your notes {notes}</span>' if notes else ""]
    return f'<span class="dchips">{"".join(chips)}</span>' if any(chips) else ""


def busy_class(d):
    if d["counts"]["needs"]:
        return " needs"
    return " busy" if {s["status"] for s in walk_sessions(d)} & {"working", "blocked"} else ""


def render_sessions(d):
    if d["lead"]:
        out = '<ul class="tree">' + render_session(d["lead"], "root") + "</ul>"
    elif d["workers"]:
        out = ('<p class="nolead">No lead running</p><ul class="tree">'
               + "".join(render_session(s) for s in d["workers"]) + "</ul>")
    elif d["pushed"]:
        out = '<p class="nolead">On the Mac: HQ sees only the asks it pushes.</p>'
    elif not d["reachable"]:
        out = f'<p class="nolead">Not reachable{": " + e(d["error"]) if d["error"] else ""}</p>'
    else:
        out = '<p class="nolead">No one live here</p>'
    if d["others"]:
        out += (f'<details class="others" id="o-{dom_id(d["id"])}"><summary>{len(d["others"])} more here, no role</summary>'
                '<ul class="tree">' + "".join(render_session(s) for s in d["others"]) + "</ul></details>")
    return out


def render_desk(d, c, depth=0):

    inner = [render_sessions(d), render_queues(d, page=c.desk_href(d))]
    if d["projects"]:
        inner.append('<ul class="projects">' + "".join(f"<li>{render_desk(p, c, depth + 1)}</li>" for p in d["projects"])
                     + "</ul>")
    inner.append(f'<p class="dlink"><a href="{e(c.desk_href(d))}">Desk view</a></p>')
    return (f'<details class="desk{busy_class(d)}{" proj" if depth else ""}" id="{dom_id(d["id"])}" data-node="{e(d["id"])}">'
            f'<summary><span class="dname">{e(d["short"] if depth else d["label"])}</span>{desk_chips(d)}'
            f'<span class="dsub">{e(counts_line(d))}</span></summary>'
            f'<div class="dbody">{"".join(inner)}</div></details>')


def render_you(tree, closing=()):

    n = tree["you"]["asks"]
    head = (f'<p class="ybig"><b>{n}</b> {"needs" if n == 1 else "need"} you</p>' if n
            else '<p class="ybig">Nothing needs you</p>')
    pending = ('<ul class="closing">' + "".join(f'<li>{e(title)} · Answered, closing</li>' for title in closing)
               + "</ul>") if closing else ""
    return (f'<section class="you card{" has-needs" if n else " clear"}" id="{dom_id(YOU)}" data-node="{YOU}" aria-label="You">'
            f'<div class="yhead"><h2 class="dname">You</h2>{head}</div>{pending}'
            '<p class="ylinks"><a href="/">Open Queue</a><a href="#history">History</a></p></section>')


def history_row(ev, tree, c):

    desk = tree["desks"].get(ev.get("desk"))
    path = f"{ev['who']} → {ev['whom']}" if ev.get("who") and ev["who"] != ev["whom"] else ev["whom"]
    when = c.time(ev["at_ms"]) + (f" · {e(desk['label'])}" if desk else "")
    inner = (f'<span class="hkind">{e(ev["label"])}</span><span class="hpath">{e(path)}</span>'
             f'<span class="htext">{e(ev.get("text") or "")}</span><span class="hwhen">{when}</span>')
    ref = ev.get("ref")
    body = (f'<a class="hlink" href="{e(sheet_href(ref))}" data-sheet="{e(ref)}">{inner}</a>' if ref
            else f'<div class="hlink">{inner}</div>')
    return f'<li class="hrow ev c-{ev["cat"]} k-{ev["kind"]}" data-ev="{event_ref(ev)}">{body}</li>'


def history_body(events, tree, c, per_cat=HISTORY_PER_CAT):

    lines, counts = history(events, per_cat)
    rows = [history_row(ev, tree, c) for ev in lines]
    rows += [f'<li class="hrow hnone c-{cat}"><div class="hlink"><span class="htext">Nothing under {e(name)} in the last '
             f'7 days.</span></div></li>' for cat, name in CATS if not counts[cat]]
    cut = [name for cat, name in CATS if counts[cat] > per_cat]
    more = (f'<p class="hint">The newest {per_cat} lines of each filter are listed; older ones are in each desk\'s '
            f'STATUS.journal.jsonl.</p>' if cut else "")
    return (f'<ol class="hlist">{"".join(rows)}</ol>' if lines else '<p class="empty">Nothing in the last 7 days.</p>') + more


def render_history(events, tree, c, base, chosen=None, per_cat=HISTORY_PER_CAT, scope="every desk"):

    lines, counts = history(events, per_cat)
    lazy = chosen is None
    chosen = chosen if chosen in dict(CATS) else None
    join = "&" if "?" in base else "?"
    total = sum(counts.values())
    chips = [f'<a class="hf" href="{e(base + join)}h=all#history" data-f=""{"" if chosen else " aria-current=" + chr(34) + "true" + chr(34)}>'
             f'All <span class="qn">{total}</span></a>']
    for cat, name in CATS:
        cur = ' aria-current="true"' if cat == chosen else ""
        chips.append(f'<a class="hf c-{cat}" href="{e(base + join)}h={cat}#history" data-f="{cat}"{cur}>'
                     f'{e(name)} <span class="qn">{counts[cat]}</span></a>')
    if not total:
        body = '<p class="empty">Nothing in the last 7 days.</p>'
    elif lazy:
        body = (f'<div class="hbody" data-hist="{e(base + join)}hist=1"><p class="hload">'
                f'<a href="{e(base + join)}h=all#history">Show the '
                f'{f"{len(lines)} newest lines" if len(lines) < total else f"{total} lines" if total > 1 else "line"}</a></p></div>')
    else:
        body = history_body(events, tree, c, per_cat)
    return (f'<section class="hist" id="history" aria-label="History"{f" data-f={chr(34)}{chosen}{chr(34)}" if chosen else ""}>'
            f'<h2>History <span class="count">{total}</span></h2>'
            f'<p class="hint">What was sent and done at {e(scope)} in the last 7 days, newest first. A message between '
            f'sessions shows who wrote to whom and when: its text is not kept anywhere.</p>'
            f'<nav class="hfilters" aria-label="Filter the history">{"".join(chips)}</nav>' + body + "</section>")


def events_json(events, now_ms):

    data = []
    for ev in flashes(events, now_ms):
        fyi = ev["kind"] == "ask" and ev["cat"] != "needs"
        data.append({"id": event_ref(ev), "kind": "fyi" if fyi else ev["kind"], "label": "FYI" if fyi else KINDS[ev["kind"]]["label"],
                     "at": ev["at_ms"], "src": ev["src"] and dom_id(ev["src"]), "dst": dom_id(ev["dst"]), "say": ev["say"]})
    text = json.dumps({"now": now_ms, "arrow_ms": ARROW_MS, "events": data}, ensure_ascii=True)
    return '<script type="application/json" id="flow-data">' + text.replace("</", "<\\/") + "</script>"


def page_head(title, build, live_attrs):
    v = f"?v={e(build)}" if build else ""
    return "\n".join([
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
        '<meta name="color-scheme" content="light dark">',
        '<meta name="apple-mobile-web-app-capable" content="yes">',
        '<meta name="theme-color" content="#f4f3ee" media="(prefers-color-scheme: light)">',
        '<meta name="theme-color" content="#121316" media="(prefers-color-scheme: dark)">',
        '<link rel="apple-touch-icon" href="/icon-180.png">',
        '<link rel="icon" href="/icon-180.png">',
        '<link rel="manifest" href="/manifest.webmanifest">',
        f'<link rel="stylesheet" href="/style.css{v}">',
        f'<link rel="stylesheet" href="/flow.css{v}">',
        f"<title>{e(title)}</title></head>",
        f'<body class="flowpage"{live_attrs}>',
    ])


def tabs(current):
    return ('<nav class="tabs" aria-label="Portal">'
            + "".join(f'<a href="{href}"{" aria-current=" + chr(34) + "page" + chr(34) if name == current else ""}>{name}</a>'
                      for name, href in (("Queue", "/"), ("Flow", "/flow")))
            + "</nav>")


def legend():
    cats = (("needs", "needs you: a decision is waiting"), ("wait", "also waiting on you: ready to publish, waiting on owner"),
            ("fyi", "FYI: nothing to decide"), ("yours", "your own notes and answers"),
            ("bots", "between sessions and desks"), ("work", "work on a desk's lists"))
    return ('<details class="legend" id="legend"><summary>What the colours and arrows mean</summary><ul>'
            + "".join(f'<li><span class="lc c-{k}"></span>{e(v)}</li>' for k, v in cats) + "</ul><ul>"
            + "".join(f'<li><span class="lk k-{k}"></span>{e(v["label"])}</li>' for k, v in KINDS.items() if v["arrow"])
            + '<li><span class="lk k-fyi"></span>FYI</li>'
            + "</ul><p>An arrow shows the last thing sent along a path, bright for a few seconds, then fading over "
              "two minutes; the history below keeps it. Messages between sessions show who wrote to whom, never "
              "what.</p></details>")



DIALOG = ('<dialog id="fsheet" class="fsheet" aria-labelledby="sheet-h"><div class="fs-in">'
          '<div class="fs-bar"><button type="button" class="secondary fs-back" hidden>Back</button>'
          '<span class="fs-sp"></span><button type="button" class="secondary fs-close">Close</button></div>'
          '<div class="fs-body"></div></div></dialog>')


def page_tail(build, c=None):

    v = "?v=" + e(build) if build else ""
    shell = c.shell if c is not None and c.shell else [DIALOG]
    return ["</main>", *shell, f'<script src="/flow.js{v}"></script>', "</body></html>"]


def render_tree_page(tree, events, now_ms, *, build=None, live_attrs="", stamp="", hfilter=None, opened=None, closing=(), **ctx):
    c = Ctx(**ctx)
    out = [page_head("HQ Flow", build, live_attrs), "<main>",
           f'<header><h1>HQ Portal</h1>{tabs("Flow")}{c.actions}</header>',
           f'<p class="fstamp">{e(stamp)}</p>' if stamp else "",
           '<div id="flow" class="flow">',
           '<svg id="flow-arrows" class="arrows" aria-hidden="true"></svg>',
           f'<div class="flvl you-lvl">{render_you(tree, closing)}</div>']
    if tree["hq"]:
        out.append(f'<div class="flvl hq-lvl">{render_desk(tree["hq"], c)}</div>')
    out.append('<div class="flvl machines">')
    for m in tree["machines"]:
        desks = "".join(f"<li>{render_desk(d, c)}</li>" for d in m["desks"])
        out.append(f'<section class="machine"><h2 class="mname">{e(m["name"])}<span class="count">{len(m["desks"])}</span></h2>'
                   f'<ul class="desks">{desks}</ul></section>')
    out.append("</div></div>")
    out.append(legend())
    out.append(render_history(events, tree, c, "/flow", hfilter))
    out.append('<p class="sr" role="status" id="flow-say" aria-live="polite"></p>')
    out.append(events_json(events, now_ms))
    out += page_tail(build, c)
    return "\n".join(x for x in out if x) + "\n"


def render_desk_page(desk, tree, events, now_ms, *, decisions=(), build=None, live_attrs="", hfilter=None,
                     opened=None, **ctx):

    c = Ctx(**ctx)
    out = [page_head(f"{desk['label']} · Flow", build, live_attrs), "<main>",
           f'<header><h1>HQ Portal</h1>{tabs("Flow")}{c.actions}</header>',
           '<p class="fback"><a href="/flow" data-back>All desks</a></p>',
           '<div id="flow" class="flow deskview">',
           '<svg id="flow-arrows" class="arrows" aria-hidden="true"></svg>',
           f'<section class="dhead card{busy_class(desk)}" id="{dom_id(desk["id"])}" data-node="{e(desk["id"])}">'
           f'<h2>{e(desk["label"])}</h2>{desk_chips(desk)}'
           f'<p class="dsub">{e(desk["machine"])} · {e(desk["path"])}</p><p class="dsub">{e(counts_line(desk))}</p></section>',
           '<section class="dsec" aria-label="Live sessions"><h3>Live sessions</h3>' + render_sessions(desk) + "</section>"]
    if desk["queues"]:
        out.append('<section class="dsec" aria-label="Lists"><h3>Lists</h3>' + render_queues(desk, opened, True, c.desk_href(desk)) + "</section>")
    for p in desk["projects"]:
        out.append(f'<p class="dlink">Project desk: <a href="{e(c.desk_href(p))}">{e(p["label"])}</a></p>')
    mine = [d for d in decisions if (d.get("desk") or {}).get("machine") == desk["machine"]
            and (d.get("desk") or {}).get("path") == desk["path"]]
    if mine:
        rows = "".join(f'<li><span class="itext">{e(d.get("what"))}</span><span class="imeta">{e(d.get("session"))} · '
                       f'{c.time(iso_ms(d.get("time")))}</span></li>' for d in mine)
        out.append(f'<details class="sec" id="dec-{dom_id(desk["id"])}"><summary><span class="gname">Recent decisions</span>'
                   f'<span class="count">{len(mine)}</span></summary><ul class="items">{rows}</ul></details>')
    out.append("</div>")
    local = [ev for ev in events if touches(ev, desk, tree)]
    out.append(render_history(local, tree, c, c.desk_href(desk), hfilter, HISTORY_DESK, "this desk"))
    out.append('<p class="sr" role="status" id="flow-say" aria-live="polite"></p>')
    out.append(events_json(local, now_ms))
    out += page_tail(build, c)
    return "\n".join(x for x in out if x) + "\n"


def render_part(tree, events, desk, rows=None, hist=False, anchor=False, **ctx):

    c = Ctx(**ctx)
    if hist:
        if desk is None:
            return history_body(events, tree, c)
        return history_body([ev for ev in events if touches(ev, desk, tree)], tree, c, HISTORY_DESK)
    if desk is None:
        return None
    q = next((q for q in desk["queues"] if q["key"] == rows), None)
    return None if q is None else queue_body(q, anchor)




def facts(pairs):
    rows = "".join(f"<div><dt>{e(k)}</dt><dd>{v}</dd></div>" for k, v in pairs if v)
    return f'<dl class="facts">{rows}</dl>' if rows else ""


def block(title, body):
    return f"<h3>{e(title)}</h3>{body}" if body else ""


def sheet(ref, cat, kick, title, parts, back):

    html_ = (f'<article class="sheet c-{cat}" data-sheet="{e(ref)}"><p class="skick">{e(kick)}</p>'
             f'<h2 id="sheet-h">{e(title)}</h2>{"".join(p for p in parts if p)}</article>')
    return {"ref": ref, "title": title, "html": html_, "back": back}


def agent_row(s, meta=None):
    return {"title": s["name"], "meta": meta or f"{STATUS_TEXT.get(s['status'], s['status'])} · {s['address']}",
            "ref": f"agent={s['address']}", "pri": (0, "Lead" if s["role"] == "lead" else "Session")}


def desk_row(d, c, anchor=""):
    return {"title": d["label"], "meta": "desk view", "href": c.desk_href(d) + anchor, "pri": (0, "Desk")}


def ask_rows(asks, c):
    out = []
    for a in asks:
        row = ask_row(a)
        out.append(dict(row, meta=" · ".join(x for x in (row["meta"], "open: answer it here") if x)))
    return out


def chain_row(r, tree, c):

    cmd, section = r.get("cmd"), r.get("section")
    sessions = tree["sessions"]
    by = sessions[r["by"]]["name"] if r.get("by") in sessions else None
    result = " · ".join(str(x) for x in (r.get("result"), r.get("note")) if x)
    said = {"add": f"to {section}" if section else "to the list",
            "move": f"to {section}" + (f" from {r['from']}" if r.get("from") else ""),
            "done": result or "finished", "drop": "from the list", "edit": "the line",
            "ready": "for a worker", "unready": "for a worker",
            "start": f"work by {sessions[r['worker']]['name']}" if r.get("worker") in sessions else "work",
            "milestone": f"{r.get('name') or 'a step'}" + (f": {result}" if result else "")}.get(cmd, "")
    label = "milestone" if cmd == "milestone" else STATUS_SAID.get(cmd, str(cmd))
    return (f'<li class="hrow c-work"><div class="hlink"><span class="hkind">{e(label)}</span>'
            f'<span class="hpath">{e(said)}</span><span class="htext">{e("by " + by if by else "")}</span>'
            f'<span class="hwhen">{c.time(iso_ms(r.get("at")))}</span></div></li>')


HTTPS_AUTHORITY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")
URL_IN_TEXT = re.compile(
    r"""(?<![\w+.-])(?:https?:[/\\]*|[a-z][a-z0-9+.-]*:[/\\]{2,}|//)[^\s<>"`]*""", re.I
)
REDACTED_URL = "[redacted URL]"


def safe_link(url):

    if not re.match(r"(?i)https://", url):
        return None
    authority = re.split(r"[/#?]", url[8:], maxsplit=1)[0]
    if not HTTPS_AUTHORITY.fullmatch(authority) or re.search(r"[\x00-\x1f\x7f]", url):
        return None
    parts = urlsplit(url)

    def encode(value, safe):
        value = re.sub(r"%(?![0-9a-fA-F]{2})", "%25", value)
        return quote(value, safe=safe + "%", errors="replace")

    common = "/:@!$&'()*+,;="
    return urlunsplit((
        "https", authority, encode(parts.path, common), encode(parts.query, common + "?"),
        encode(parts.fragment, common + "?"),
    ))


def url_punctuation(url):

    closers = {")": "(", "]": "[", "}": "{"}
    end = len(url)
    balance = {right: url.count(right) - url.count(left) for right, left in closers.items()}
    while end:
        char = url[end - 1]
        if char not in ".,;:!?'" and balance.get(char, 0) <= 0:
            break
        if char in balance:
            balance[char] -= 1
        end -= 1
    return url[:end], url[end:]


def redact_urls(text):
    def replace(match):
        url, suffix = url_punctuation(match[0])
        return match[0] if safe_link(url) else REDACTED_URL + suffix
    return URL_IN_TEXT.sub(replace, text)


def scrub_flow(value):

    if isinstance(value, str):
        return redact_urls(value)
    if isinstance(value, list):
        return [scrub_flow(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub_flow(v) for k, v in value.items()}
    return value


def source_rows(view, tree, inp, c):

    desk, out = view["desk"], []
    for s in view["sources"]:
        scheme, _, rest = s.partition(":")
        if REDACTED_URL in s or redact_urls(s) != s:
            out.append({"title": REDACTED_URL, "pri": (0, "Link")})
        elif scheme == "note":
            n = next((n for n in inp.get("notes") or [] if str(n.get("nonce") or "").startswith(rest)), None)
            out.append(dict(note_row(n), pri=(0, "Your note")) if n else
                       {"title": f"Your note {rest}", "meta": "not among the notes the portal lists", "pri": (0, "Your note")})
        elif scheme == "ask":
            a = next((a for a in desk["files"]["asks"] if a.get("key") == rest), None)
            if a is None:
                out.append({"title": ask_named(rest).capitalize(), "meta": "closed", "pri": (0, "Ask")})
        elif scheme == "meeting":
            day = DATE.match(rest)
            ref = rest.rpartition("/")[2]
            a = next((a for a in inp.get("asks") or [] if (a.get("review") or {}).get("meeting") in (rest, ref)), None)
            out.append({"title": "A meeting" + (f" on {day.group(0)}" if day else ""),
                        "meta": "its review opens from Queue" if a else "",
                        "href": c.ask_href(a) if a else None, "pri": (0, "Meeting")})
        elif scheme == "decision":
            d = next((d for d in inp.get("decisions") or [] if d.get("time") == rest
                      and (d.get("desk") or {}).get("path") == desk["path"]), None)
            out.append({"title": d.get("what") if d else f"A decision at {rest}", "meta": "in DECISIONS.tsv",
                        "pri": (0, "Decision")})
        elif scheme == "item":
            d2, iid = resolve_item(rest, desk, tree)
            text = item_text(tree, d2, iid)
            out.append({"title": text or NO_TEXT, "meta": f"^{iid}" + (f" · {d2['label']}" if d2 else ""),
                        "ref": item_ref(d2, iid) if d2 and text else None, "pri": (0, "From item")})
        elif href := safe_link(s):
            out.append({"title": first_line(href, 80), "meta": "opens outside the portal", "href": href, "ext": True,
                        "pri": (0, "Link")})
        elif scheme.lower() in ("http", "https"):
            out.append({"title": REDACTED_URL, "pri": (0, "Link")})
    return out


def item_sheet(tree, inp, events, desk, item, c):
    v = item_view(tree, inp, desk, item)
    if v is None:
        return None
    ref = item_ref(desk, item)
    ready = v["ready"]
    state = {"open": "On the list", "done": "Done", "dropped": "Dropped",
             "unlisted": "Not on the lists HQ carries (each list is cut at 20 lines)"}[v["state"]]
    if v["state"] == "done" and (v["result"] or v["note"]):
        state += ": " + " · ".join(str(x) for x in (v["result"], v["note"]) if x)
    since = iso_ms((ready or {}).get("since"))
    pairs = [("Where", e(" · ".join(x for x in (v["where"], f"^{item}") if x))), ("State", e(state)),
             ("Ready to publish", (f"since {c.time(since)}" if since else "since before the journal")
              + (" · asked" if ready.get("asked") else " · not asked yet") if ready else ""),
             ("Milestones", e(", ".join(f"{m.get('name')} ({m.get('result')})" for m in v["milestones"])))]
    workers = [agent_row(s) for s in v["workers"]]
    related = []
    for pr in v["prs"]:
        related.append({"title": pr["label"], "meta": "on GitHub" if pr["href"] else "no link: the line does not name the repository",
                        "href": pr["href"], "ext": True, "pri": (0, "PR")})
    if not v["owner_wait"]:
        related += ask_rows(v["asks"], c)
    related += [{"title": ask_named(k).capitalize(), "meta": "closed", "pri": (0, "Ask")} for k in v["asks_closed"]]
    if v["parent"]:
        p = v["parent"]
        related.append({"title": p["text"] or NO_TEXT, "meta": f"^{p['id']}" + (f" · {p['desk']['label']}" if p["desk"] else ""),
                        "ref": item_ref(p["desk"], p["id"]) if p["desk"] and p["text"] else None, "pri": (0, "Part of")})
    related += [{"title": ch["text"] or NO_TEXT, "meta": f"^{ch['id']} · {ch['desk']['label']}",
                 "ref": item_ref(ch["desk"], ch["id"]), "pri": (0, "Has part")} for ch in v["children"]]
    related += source_rows(v, tree, inp, c)
    related.append(dict(desk_row(desk, c, f"&q={queue_of(desk, item)}#i-{item}" if queue_of(desk, item) else ""),
                        title="This line in STATUS.md", meta=f"{desk['label']} · desk view", pri=(0, "STATUS")))
    docs = [{"title": d["name"], "meta": "attached to the ask: opens here", "href": d["href"], "pri": (0, "Document")}
            for d in v["attached"]]
    docs += [{"title": d["path"], "meta": " · ".join(x for x in (f"on {desk['machine']}", d["note"]) if x),
              "pri": (0, "Path")} for d in v["docs"]]
    docs_note = ('<p class="snote">The portal serves no files of a desk, so a project document is shown as its path. '
                 'One attached to an ask (<code>desk ask --attach</code>) opens here.</p>' if v["docs"] else "")
    chain = "".join(chain_row(r, tree, c) for r in v["chain"])
    cut = '<p class="snote">This line is longer in STATUS.md: HQ carries its first 160 characters.</p>' if v["cut"] else ""
    detail = (f'<details><summary>Read more</summary><p class="prose">{e(v["full_text"])}</p></details>'
              if v["full_text"] else cut)
    questions = block("Waiting on you", rows_html(ask_rows([a for a in v["asks"] if ask_cat(a) == "needs"], c))
                      or '<p class="snote">No question filed yet</p>') if v["owner_wait"] else ""
    return sheet(ref, "wait" if ready else "work", f"STATUS line · {desk['label']}", v["text"],
                 [detail, questions, facts(pairs), block("Who works on it", rows_html(workers)),
                  block("Related", rows_html(related)), block("Project documents", rows_html(docs) + docs_note),
                  block("What happened to it", f'<ol class="hlist">{chain}</ol>' if chain else
                        '<p class="snote">Nothing in its journal from the last 7 days.</p>')],
                 (c.desk_href(desk), desk["label"]))


def queue_of(desk, item):

    return next((q["key"] for q in desk["queues"] for r in q["rows"] if r.get("item") == item), None)


def ask_sheet(tree, inp, events, ask, c):
    cat, review = ask_cat(ask), is_review(ask)
    ref = ask_ref(ask.get("id"))
    dk = ask.get("desk") or {}
    desk = tree["desks"].get(desk_id(dk.get("machine"), dk.get("path")))
    p = ask.get("priority") if ask.get("priority") in PRIORITY else 2
    kick = ({"needs": f"Needs you · {PRIORITY[p]}", "fyi": "FYI · nothing to decide", "reply": "Reply to your note"}[cat]
            + (f" · {desk['label']}" if desk else ""))
    question = redact_urls(str(ask.get("question") or ""))
    if c.item_html is not None:
        body, act = c.item_html(ask), ""
    else:
        body = ('<p class="snote">A meeting review: its card shows the items.</p>'
                if review else f'<div class="sbody">{c.text_html(question.partition(chr(10))[2].strip()[:NOTE_BODY_MAX])}</div>'
                + ("<ul class=\"sopts\">" + "".join(f"<li>{e(o)}</li>" for o in ask.get("options") or []) + "</ul>"
                   if ask.get("options") else ""))
        act = f'<p class="sact"><a class="btn" href="{e(c.ask_href(ask))}">Open it</a></p>'
    urgent = ask.get("urgent") if isinstance(ask.get("urgent"), dict) and not review else {}
    level = PRIORITY[p] + (f": {urgent.get('reason') or 'urgent'}" + (f", {first_line(urgent.get('why'), 160)}"
                                                                      if urgent.get("why") else "") if p == 1 and urgent else "")
    asker = tree["sessions"].get(ask_address(ask))
    pairs = [("Level", e(level) if cat == "needs" else ""),
             ("Blocks", e(ask.get("blocks_words") or "") if not review else ""),
             ("Recommended", e(ask.get("recommend")) if ask.get("recommend") and not review else ""),
             ("Asked", c.time(iso_ms(ask.get("asked_at")))),
             ("Asked by", e((ask.get("asked_by") or {}).get("label") or (desk or {}).get("label") or ""))]
    related = [agent_row(asker)] if asker else []
    if desk and not review:
        for q in desk["queues"]:
            for row in q["rows"]:
                if row.get("item") and ask in item_asks(desk, row["item"], (), tree["ready"].get((desk["id"], row["item"])))[0]:
                    related.append(dict(row, pri=(0, q["name"])))
        related += [{"title": pr["label"], "meta": "on GitHub" if pr["href"] else "no link: the ask does not name the repository",
                     "href": pr["href"], "ext": True, "pri": (0, "PR")} for pr in find_prs(question, repos=tree["repos"])]
    related += [{"title": d["name"], "meta": "attached: opens here", "href": d["href"], "pri": (0, "Document")}
                for d in (ask.get("docs") or [] if not review else [])]
    if desk:
        related.append(desk_row(desk, c))
    mine = [ev for ev in events if ev.get("ref") == ref]
    hist = "".join(history_row(ev, tree, c) for ev in reversed(mine))
    return sheet(ref, "needs" if cat == "needs" else "fyi", kick, ask_title(ask),
                 [body, act, facts(pairs), block("Related", rows_html(related)),
                  block("What happened", f'<ol class="hlist">{hist}</ol>' if hist else "")],
                 (c.desk_href(desk), desk["label"]) if desk else ("/flow", "All desks"))


def note_sheet(tree, inp, events, note, c):
    ref = f"note={note.get('nonce')}"
    nonce = str(note.get("nonce") or "")
    state = {"new": "In HQ's inbox, not passed on yet", "sent": f"Passed to {note.get('routed_to')}",
             "triaged": "Filed by HQ"}.get(note.get("state"), str(note.get("state") or ""))
    related = []
    m = first_routed_session(note.get("routed_to"))
    to = tree["sessions"].get(m["addr"]) if m else None
    if to:
        related.append(agent_row(to))
    for (did, iid), recs in tree["journal"].items():
        d = tree["desks"].get(did)
        if d and nonce and any(str(s) in (f"note:{nonce}", f"note:{nonce[:6]}") for r in recs for s in r.get("source") or []):
            related.append({"title": item_text(tree, d, iid) or NO_TEXT, "meta": f"^{iid} · {d['label']}",
                            "ref": item_ref(d, iid), "pri": (0, "Became")})
    for a in inp.get("asks") or []:
        if nonce and not is_review(a) and re.search(rf"(?<![0-9a-f])(?:{re.escape(nonce)}|{re.escape(nonce[:6])})(?![0-9a-f])",
                                                    str(a.get("question") or "")):
            related.append(dict(ask_row(a), meta="names this note"))
    related.append({"title": "This note on Queue", "meta": "", "href": f"/#n-{quote(nonce)}", "pri": (0, "Queue")})
    mine = [ev for ev in events if ev.get("ref") == ref]
    hist = "".join(history_row(ev, tree, c) for ev in reversed(mine))
    return sheet(ref, "yours", "Your note", note_title(note),
                 [facts([("Saved", c.time(iso_ms(note.get("created")))), ("Where", e(state))]),
                  block("Related", rows_html(related)), block("What happened", f'<ol class="hlist">{hist}</ol>' if hist else "")],
                 ("/flow", "All desks"))


def handup_sheet(tree, inp, events, item, c):
    ref = f"handup={item.get('file')}"
    waiting = any(i.get("file") == item.get("file") for i in inp.get("inbox") or [])
    desk = tree["desks"].get(desk_id(item.get("machine"), item.get("desk")))
    by = tree["sessions"].get(session_address(item.get("session")))
    related = ([agent_row(by)] if by else []) + ([desk_row(desk, c)] if desk else [])
    return sheet(ref, "bots", "P1 · Mailcheck" if item.get("urgent_mail") else "Hand-up to HQ",
                 item.get("title") or item.get("file"),
                 [f'<div class="sbody">{c.text_html(str(item.get("body") or "")[:NOTE_BODY_MAX])}</div>',
                  facts([("From", e(item.get("from") or "?")), ("Session", e(item.get("session") or "")),
                         ("Where", "Waiting in HQ's inbox" if waiting else "Filed by HQ")]),
                  block("Related", rows_html(related))],
                 ("/flow", "All desks"))


def agent_sheet(tree, inp, events, address, c):
    v = agent_view(tree, inp, events, address)
    if v is None:
        return None
    s, desk = v["session"], v["desk"]
    ref = f"agent={address}"
    works = ((f"^{e(v['item'])}: {e(v['item_text'])}" if v["item_text"] else NO_TEXT) + f" (from {e(v['item_how'])})"
             if v["item"] else "Not recorded: it was not started for a STATUS line (desk spawn --item)")
    pairs = [("Role", e(s["role"] or "none")), ("Status", e(STATUS_TEXT.get(s["status"], s["status"]))),
             ("Desk", e(desk["label"]) if desk else "none"),
             ("Started by", e(v["parent"]["name"]) if v["parent"] else e("not recorded" if not s["parent"] else "a session that ended")),
             ("Works on", works), ("Runs", e(s["agent"] or "")), ("Address", e(s["address"]))]
    related = []
    if v["item"] and desk and item_view(tree, inp, desk, v["item"]):
        related.append({"title": v["item_text"] or NO_TEXT, "meta": f"^{v['item']}", "ref": item_ref(desk, v["item"]),
                        "pri": (0, "Works on")})
    if v["parent"]:
        related.append(dict(agent_row(v["parent"]), pri=(0, "Started by")))
    related += [dict(agent_row(k), pri=(0, "Started")) for k in s["children"]]
    related += ask_rows(v["asks"], c)
    if desk:
        related.append(desk_row(desk, c))
    if s["link"]:
        related.append({"title": "Open this session in Herdr", "meta": "", "href": s["link"], "ext": True, "pri": (0, "Herdr")})
    hist = "".join(history_row(ev, tree, c) for ev in v["activity"])
    return sheet(ref, "bots", f"Session · {desk['label']}" if desk else "Session", s["name"],
                 [facts(pairs), block("Related", rows_html(related)),
                  block("Recent activity", f'<ol class="hlist">{hist}</ol>' if hist else
                        '<p class="snote">Nothing recorded for it in the last 7 days.</p>'),
                  '<p class="snote">Messages show who wrote to whom and when; their text is not kept.</p>'],
                 (c.desk_href(desk), desk["label"]) if desk else ("/flow", "All desks"))


def render_sheet(tree, inp, events, kind, value, **ctx):

    c = Ctx(**ctx)
    value = str(value or "")
    if kind == "item":
        where, sep, item = value.rpartition("^")
        desk = tree["desks"].get("d:" + where)
        return item_sheet(tree, inp, events, desk, item, c) if sep and desk and SLUG.fullmatch(item) else None
    if kind == "ask":
        ask = next((a for a in inp.get("asks") or [] if ask_ref(a.get("id")) == "ask=" + value), None)
        return ask_sheet(tree, inp, events, ask, c) if ask else None
    if kind == "note":
        note = next((n for n in inp.get("notes") or [] if n.get("nonce") == value), None)
        return note_sheet(tree, inp, events, note, c) if note else None
    if kind == "handup":
        item = next((i for i in (inp.get("inbox") or []) + (inp.get("inbox_meta") or []) if i.get("file") == value), None)
        return handup_sheet(tree, inp, events, item, c) if item else None
    if kind == "agent":
        return agent_sheet(tree, inp, events, value, c)
    return None


def render_sheet_page(sh, *, build=None, live_attrs="", **ctx):

    c = Ctx(**ctx)
    href, label = sh["back"]
    ref = sh["ref"]
    ask_item = f' data-ask-item="{e(ref[4:])}"' if ref.startswith("ask=") else ""
    out = [page_head(f"{sh['title']} · HQ", build, live_attrs), "<main>",
           f'<header><h1>HQ Portal</h1>{tabs("Flow")}{c.actions}</header>',
           f'<p class="fback"><a href="{e(href)}" data-back>{e(label)}</a></p>',
           f'<div class="sheetpage card"{ask_item}>{sh["html"]}</div>', *page_tail(build, c)]
    return "\n".join(out) + "\n"




STYLE = """\
body.flowpage{--yours:#7b4fd6;--bots:#2a55c9;--work:#8a6d00}
@media (prefers-color-scheme:dark){body.flowpage{--yours:#b79cff;--bots:#8aaeff;--work:#e6c84f}}
body.flowpage main{max-width:1440px}
/* one colour per kind of thing: what needs the owner, what else waits on him, FYIs, his own notes, bot traffic, desk work */
.c-needs{--c:var(--err)}.c-wait{--c:var(--warn)}.c-fyi{--c:var(--muted)}.c-yours{--c:var(--yours)}.c-bots{--c:var(--bots)}.c-work{--c:var(--work)}
.fstamp{margin:2px 2px 0;font-size:13px;color:var(--muted)}
.closing{margin:8px 0;padding-inline-start:20px;font-size:14px;color:var(--muted)}
.flow{position:relative;padding:4px 0 8px}
.arrows{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;overflow:visible;z-index:5}
.flvl{position:relative;display:flex;justify-content:center;padding-top:22px}
.flvl+.flvl::before{content:"";position:absolute;left:50%;top:0;height:22px;border-left:2px solid var(--line)}
/* You: what needs the owner */
.you{width:min(720px,100%);min-width:0;padding:10px 12px 2px;border-radius:16px}
.you.has-needs{border:2px solid var(--err)}
.you.clear{border-color:color-mix(in srgb,var(--ok) 55%,var(--line))}
.yhead{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 12px}
.yhead h2{margin:0;font-size:18px}
.ybig{margin:0;font-size:15px;font-weight:600;color:var(--err)}
.ybig b{font-size:24px;line-height:1.1;font-variant-numeric:tabular-nums}
.you.clear .ybig{color:var(--ok)}
.ylinks{display:flex;flex-wrap:wrap;gap:0 18px;margin:2px 0 0;font-size:14px}
.ylinks a,.dlink a,.fback a{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
/* a line of a list */
.qlist{list-style:none;margin:6px 0 0;padding:0;display:flex;flex-direction:column;gap:4px}
.qlist>li{min-width:0}
.row{display:flex;flex-wrap:wrap;align-items:center;gap:2px 8px;min-height:44px;padding:6px 10px;border:1px solid var(--line);border-left:4px solid var(--c,var(--line));border-radius:10px;background:var(--soft);color:var(--fg);text-decoration:none;font-size:14px;line-height:1.35}
a.row:hover .rtitle{text-decoration:underline}
.row.plain{background:transparent}
.rtitle{flex:1 1 180px;min-width:0}
.rmeta{font-size:12px;color:var(--muted)}
.pri{flex:none;font-size:11px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;padding:1px 6px;border-radius:6px;background:var(--card);color:var(--muted);border:1px solid var(--line)}
.pri.p1{background:var(--err);color:var(--card);border-color:var(--err)}
.pri.p2{background:var(--err-bg);color:var(--err);border-color:transparent}
/* a list, closed until tapped: its name and count */
.queues{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 2px}
.q{min-width:0}
.q[open]{flex:1 1 100%}
.q>summary{display:inline-flex;align-items:center;gap:6px;min-height:44px;min-width:44px;padding:0 10px;border:1px solid var(--line);border-radius:22px;background:var(--soft);color:var(--fg);font-size:14px;font-weight:600}
.q>summary::before{content:"";flex:none;width:9px;height:9px;border-radius:50%;background:var(--c,var(--muted))}
.q>summary::after{content:"";flex:none;width:7px;height:7px;margin:0 2px 3px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg)}
.q[open]>summary::after{transform:rotate(-135deg);margin:3px 2px 0}
.q[open]>summary{background:var(--card);border-color:var(--c,var(--line))}
.qn{font-variant-numeric:tabular-nums;font-weight:700;color:var(--muted)}
.q.c-needs>summary{background:var(--err-bg);border-color:var(--err);color:var(--err)}
.q.c-needs .qn{color:var(--err)}
.q>.hint{margin:4px 2px 0}
/* the tree */
.hq-lvl>.desk{width:min(620px,100%);margin:0}
.machines{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:12px 14px;align-items:start;justify-content:stretch}
.machine{position:relative;min-width:0;padding-top:14px}
.machine::before{content:"";position:absolute;left:50%;top:0;height:14px;border-left:2px solid var(--line)}
.machine::after{content:"";position:absolute;top:0;left:-8px;right:-8px;border-top:2px solid var(--line)}
.machine:first-child::after{left:50%}
.machine:last-child::after{right:50%}
.machine:only-child::after{display:none}
@media (max-width:759px){.machine::after{display:none}.machine{padding-top:10px}.machine::before{height:10px}}
.mname{display:flex;align-items:center;justify-content:center;gap:8px;width:max-content;max-width:100%;margin:0 auto 10px;padding:3px 12px;font-size:13px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);background:var(--soft);border:1px solid var(--line);border-radius:999px}
.mname .count{font-size:12px}
.desks,.projects{list-style:none;margin:0;padding:0 0 0 12px;border-left:2px solid var(--line);margin-left:10px}
.desks>li,.projects>li{position:relative}
.desks>li::before,.projects>li::before{content:"";position:absolute;left:-12px;top:24px;width:12px;border-top:2px solid var(--line)}
.projects{margin-top:8px}
.desk{background:var(--card);border:1px solid var(--line);border-radius:14px;margin:0 0 10px;min-width:0}
.desk.proj{border-radius:12px;background:var(--bg)}
.desk>summary{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;padding:9px 12px;min-height:48px;border-radius:14px}
.desk>summary::after{content:"";margin-left:auto;align-self:center;flex:none;width:8px;height:8px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg)}
.desk[open]>summary::after{transform:rotate(-135deg)}
.dname{font-weight:700;font-size:16px;line-height:1.3}
.dsub{font-size:13px;color:var(--muted)}
.desk>summary .dsub{flex-basis:100%;order:3}
.dchips{display:inline-flex;flex-wrap:wrap;gap:4px}
.dchip{font-size:11px;font-weight:700;letter-spacing:.03em;text-transform:uppercase;white-space:nowrap;padding:1px 7px;border-radius:999px;border:1px solid var(--c);color:var(--c)}
.dchip.c-needs{background:var(--err);color:var(--card)}
.desk.busy{border-color:color-mix(in srgb,var(--warn) 45%,var(--line))}
.desk.needs,.dhead.needs{border-color:var(--err)}
.dbody{padding:0 10px 10px}
.nolead{margin:4px 2px;font-size:14px;color:var(--muted)}
.dlink{margin:4px 2px 0;font-size:14px}
.tree,.kids{list-style:none;margin:0;padding:0}
.kids{margin-left:12px;padding-left:12px;border-left:2px solid var(--line)}
.kids>li{position:relative}
.kids>li::before{content:"";position:absolute;left:-12px;top:27px;width:10px;border-top:2px solid var(--line)}
.sess>.card{display:flex;flex-wrap:wrap;align-items:center;gap:2px 8px;min-height:44px;padding:5px 10px;margin:6px 0;border-radius:10px;font-size:14px;line-height:1.35;color:var(--fg);text-decoration:none}
a.card:hover .sname{text-decoration:underline}
.sess.root>.card{border-width:1.5px}
.sname{font-weight:600;min-width:0}
.swhere{flex-basis:100%;font-size:12px;color:var(--muted)}
.sitem{font-size:12px;color:var(--work);font-weight:600}
.dot{flex:none;width:10px;height:10px;border-radius:50%;background:var(--line);border:2px solid var(--muted)}
.s-working .dot{background:var(--warn);border-color:var(--warn);animation:fpulse 1.6s ease-in-out infinite}
.s-blocked{border-color:var(--warn)}
.s-blocked .dot{background:transparent;border-color:var(--warn)}
.s-done .dot{background:var(--ok);border-color:var(--ok)}
.s-idle .dot{background:transparent}
.s-none{opacity:.75}
@keyframes fpulse{50%{opacity:.35}}
.stag{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;padding:1px 6px;border-radius:6px;background:var(--soft);color:var(--muted)}
.stag.ask{background:var(--err-bg);color:var(--err)}
.others>summary{display:flex;align-items:center;min-height:44px;font-size:14px;color:var(--accent)}
.legend{margin:16px 2px 0;font-size:14px;color:var(--muted)}
.legend>summary{min-height:44px;display:flex;align-items:center;color:var(--accent)}
.legend ul{list-style:none;padding:0;margin:4px 0 8px;display:flex;flex-wrap:wrap;gap:6px 14px}
.legend li{display:flex;align-items:center;gap:6px}
.lk{display:inline-block;flex:none;width:20px;height:0;border-top:3px solid var(--k)}
.lc{display:inline-block;flex:none;width:10px;height:10px;border-radius:50%;background:var(--c)}
/* a desk's view */
.fback{margin:6px 2px}
.deskview .dhead{padding:12px 14px;margin:8px 0 12px}
.deskview .dhead h2{margin:0 0 4px}
.deskview .dhead .dsub{margin:2px 0 0}
.dsec{margin:0 0 12px}
.dsec>h3,.sheet h3{margin:14px 2px 6px;font-size:13px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
.items{list-style:none;margin:0;padding:0 14px 10px}
.items li{display:flex;flex-wrap:wrap;gap:2px 8px;padding:7px 0;border-top:1px solid var(--line);font-size:14px}
.items li:first-child{border-top:0}
.itext{flex:1 1 220px;min-width:0}
.imeta{font-size:12px;color:var(--muted)}
/* the history */
.hist{margin-top:18px}
.hist>h2{margin:0 0 2px}
.hist>.hint{margin:0 2px}
.hfilters{display:flex;gap:6px;overflow-x:auto;margin:8px -14px;padding:2px 14px;scrollbar-width:none}
.hfilters::-webkit-scrollbar{display:none}
.qload,.hload{margin:0;padding:2px 0 6px}
.qload a,.hload a{display:inline-flex;align-items:center;min-height:44px;padding:0 4px;color:var(--fg);font-size:14px;font-weight:600}
.hf{flex:none;display:inline-flex;align-items:center;gap:6px;min-height:44px;min-width:44px;padding:0 12px;border:1px solid var(--line);border-radius:22px;background:var(--card);color:var(--fg);text-decoration:none;font-size:14px;font-weight:600}
.hf[data-f]:not([data-f=""])::before{content:"";flex:none;width:9px;height:9px;border-radius:50%;background:var(--c)}
.hf[aria-current]{background:var(--fg);color:var(--bg);border-color:var(--fg)}
.hf[aria-current] .qn{color:var(--bg)}
.hlist{list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.hrow{border-bottom:1px solid var(--line)}
.hrow:last-child{border-bottom:0}
.hlink{display:flex;flex-wrap:wrap;align-items:baseline;align-content:center;gap:0 8px;min-height:44px;padding:6px 12px 6px 10px;border-left:4px solid var(--c,var(--line));color:var(--fg);text-decoration:none;font-size:14px;line-height:1.35}
a.hlink:hover .htext,a.hlink:hover .hpath{text-decoration:underline}
.hkind{font-size:12px;font-weight:700;letter-spacing:.03em;text-transform:uppercase;color:var(--c,var(--muted))}
.hpath{font-weight:600;min-width:0}
.htext{flex-basis:100%;min-width:0}
.htext:empty{display:none}
.hwhen{flex-basis:100%;font-size:12px;color:var(--muted)}
.hnone{display:none}
.hist[data-f] .hnone{display:block}
.hist[data-f=needs] .hrow:not(.c-needs),.hist[data-f=fyi] .hrow:not(.c-fyi),.hist[data-f=yours] .hrow:not(.c-yours),.hist[data-f=bots] .hrow:not(.c-bots),.hist[data-f=work] .hrow:not(.c-work){display:none}
/* a sheet: the pop-up of an item, an ask, a note, a hand-up or a session */
.fsheet{width:min(100vw,660px);max-width:100vw;max-height:min(100dvh,900px);margin:auto;padding:0;border:1px solid var(--line);border-radius:16px;background:var(--bg);color:var(--fg);overflow:hidden}
.fsheet::backdrop{background:rgba(0,0,0,.45)}
.fs-in{display:flex;flex-direction:column;max-height:min(100dvh,900px)}
.fs-bar{flex:none;display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--line);background:var(--card)}
.fs-sp{flex:1}
.fs-body{flex:1;min-height:120px;overflow:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;padding:14px 16px calc(24px + env(safe-area-inset-bottom))}
@media (max-width:759px){
.fsheet{width:100vw;height:100dvh;max-height:none;margin:0;border:0;border-radius:0}
.fs-in{height:100%;max-height:none}
.fs-bar{padding:calc(8px + env(safe-area-inset-top)) max(12px,env(safe-area-inset-right)) 8px max(12px,env(safe-area-inset-left))}
}
.sheetpage{padding:14px 16px;margin-top:6px;max-width:720px}
.sheet{font-size:15px;line-height:1.45;overflow-wrap:anywhere}
.skick{margin:0 0 2px;font-size:12px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:var(--c,var(--muted))}
.sheet h2{margin:0 0 10px;font-size:19px;line-height:1.3}
.sheet .hlist{background:var(--card)}
.sbody p{margin:0 0 8px}
.sbody a{display:inline-flex;align-items:center;min-height:44px;min-width:44px}
.sopts{margin:4px 0 8px;padding-left:20px}
.sact{margin:10px 0}
.btn{display:inline-flex;align-items:center;min-height:44px;padding:0 16px;border-radius:12px;background:var(--accent);color:var(--on-accent);font-weight:600;text-decoration:none}
.facts{margin:8px 0 0;display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 12px}
.facts>div{display:contents}
.facts dt{font-size:13px;color:var(--muted);padding-top:2px}
.facts dd{margin:0;min-width:0}
.snote{margin:8px 0 0;font-size:13px;color:var(--muted)}
/* kinds: one colour each, light and dark */
.k-note,.k-routed{--k:#7b4fd6}
.k-handup,.k-ready{--k:#c26a00}
.k-ask{--k:#c8372d}
.k-answer{--k:#17803f}
.k-message{--k:#2a55c9}
.k-spawn{--k:#0f8a8a}
.k-pickup,.k-done,.k-milestone{--k:#8a6d00}
.k-status,.k-fyi,.k-asklog{--k:#6b6b74}
@media (prefers-color-scheme:dark){.k-note,.k-routed{--k:#b79cff}.k-handup,.k-ready{--k:#ffb44d}.k-ask{--k:#ff8f85}.k-answer{--k:#62d092}.k-message{--k:#8aaeff}.k-spawn{--k:#4fd1d1}.k-pickup,.k-done,.k-milestone{--k:#e6c84f}.k-status,.k-fyi,.k-asklog{--k:#a4a4ae}}
.arrow{transition:opacity 1s linear}
.arrow .line{fill:none;stroke:var(--k);stroke-width:2.6;stroke-linecap:round}
.arrow .halo{fill:none;stroke:var(--bg);stroke-width:7;stroke-linecap:round;opacity:.85}
.arrow .head{fill:var(--k)}
.arrow .dotm{fill:var(--k)}
.arrow text{font:700 11px -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;fill:var(--k);paint-order:stroke;stroke:var(--bg);stroke-width:4px;stroke-linejoin:round}
.arrow.fresh .line{stroke-width:3.4;stroke-dasharray:9 6;animation:fmarch .5s linear infinite}
@keyframes fmarch{to{stroke-dashoffset:-15}}
.flash{animation:fflash 1.2s ease-out 2}
@keyframes fflash{0%{box-shadow:0 0 0 0 var(--k)}25%{box-shadow:0 0 0 5px var(--k)}100%{box-shadow:0 0 0 12px transparent}}
.ev.new>.hlink{animation:fnew 2.5s ease-out}
@keyframes fnew{0%{background:color-mix(in srgb,var(--k) 25%,transparent)}100%{background:transparent}}
@media (prefers-reduced-motion:reduce){
.s-working .dot{animation:none}
.arrow.fresh .line{animation:none;stroke-dasharray:none}
.flash{animation:none;outline:3px solid var(--k);outline-offset:1px}
.ev.new>.hlink{animation:none;outline:2px solid var(--k);outline-offset:-2px}
.arrow{transition:none}
}
@media (min-width:760px){
.swhere{flex-basis:auto;margin-left:auto}
.hfilters{margin:8px 0;padding:2px 0}
.hlink{display:grid;grid-template-columns:230px 150px minmax(0,1fr);align-items:baseline}
.hwhen{grid-column:1;grid-row:1}
.hkind{grid-column:2;grid-row:1}
.hpath{grid-column:3;grid-row:1}
.htext{grid-column:3;grid-row:2}
.sheet .hlink{display:flex}
}
"""

SCRIPT = r"""(function(){'use strict';
var D=document,B=D.body,W=window;
var RM=W.matchMedia?matchMedia('(prefers-reduced-motion: reduce)'):{matches:false};
var WIDE=W.matchMedia?matchMedia('(min-width: 760px)'):{matches:true};
var SVGNS='http://www.w3.org/2000/svg',BRIGHT=4000,TRIP=1200,KEY='flow-open:',FKEY='flow-hist';
var arrows={},seen={},first=true,skew=0,windowMs=150000,tick=null,raf=null,layoutRaf=null,ro=null;
function store(k,v){try{if(v===undefined)return sessionStorage.getItem(k);sessionStorage.setItem(k,v)}catch(_){return null}}
// what is open: a refresh keeps it (saved); a new page restores what was tapped this session; desks start open when wide
function setupOpen(saved){D.querySelectorAll('details[id]').forEach(function(d){
  var v=saved&&d.id in saved?saved[d.id]:null;
  if(v===null&&!(d.hasAttribute&&d.hasAttribute('data-pin'))){var s=store(KEY+d.id);v=s==='1'?true:s==='0'?false:(d.classList.contains('desk')&&WIDE.matches&&!d.classList.contains('proj'))?true:null}
  if(v!==null&&v!==undefined)d.open=v})}
D.addEventListener('toggle',function(ev){var d=ev.target;if(d&&d.id&&d.tagName==='DETAILS')store(KEY+d.id,d.open?'1':'0');
  if(d&&d.open&&d.dataset&&d.dataset.rows)loadRows(d);relayout()},true);
// ---- what is fetched. A closed list's lines and the history are not on the page: they come when opened (a list
// as its header is touched or focused, so they are there by the time it opens). A body the page already holds is
// not sent again: the server answers 304 to its ETag (the page's own is its body's data-tag).
var held={},loading={};
if(B.dataset.tag)held[location.href.split('#')[0]]={tag:B.dataset.tag};
function get(url){var h=held[url],o={credentials:'same-origin',cache:'no-store'};if(h)o.headers={'If-None-Match':h.tag};
  return fetch(url,o).then(function(r){if(r.status===304&&h)return{text:h.text,same:true};if(!r.ok)throw r.status;
    return r.text().then(function(t){var tag=r.headers.get('ETag');if(tag)held[url]={tag:tag,text:t};return{text:t,same:false}})})}
// every fill here goes through HQSwap (sheet.js): the ticket, drafts, layers; get() adds the ETag
function body(doc){return Array.prototype.slice.call(doc.body.childNodes)}
// a list's place is new each time (a page redraw draws it folded): what it held before, a 304, is drawn into it
function held304(url){return get(url).then(function(r){return{text:r.text}})}
function loadRows(d){var url=d.dataset.rows;if(!url||d.dataset.loaded||loading[url])return;loading[url]=1;
  W.HQSwap({view:'rows:'+url,url:url,get:held304,pick:body,at:function(){var p=d.querySelector('.qload');return p&&{over:p}},
    done:function(){d.dataset.loaded='1';relayout()},fail:function(){}}).then(function(){delete loading[url]})}
function loadOpen(){D.querySelectorAll('details[data-rows]').forEach(function(d){if(d.open)loadRows(d)})}
function warm(ev){var s=ev.target&&ev.target.closest&&ev.target.closest('summary'),d=s&&s.parentElement;
  if(d&&d.dataset&&d.dataset.rows)loadRows(d)}
D.addEventListener('pointerdown',warm,true);D.addEventListener('focusin',warm);
var histWanted=false;
function loadHist(then){var b=D.querySelector('.hbody[data-hist]');if(!b){if(then)then();return}histWanted=true;
  var url=b.getAttribute('data-hist');if(loading[url])return;loading[url]=1;
  W.HQSwap({view:'hist',url:url,get:held304,pick:body,at:{over:b},done:function(){if(then)then()},
    fail:function(){}}).then(function(){delete loading[url]})}
// ---- arrows. An end inside something folded is drawn at the fold's header: the box that stands in for it.
function shown(el){var t=el;for(var p=el.parentElement;p;p=p.parentElement){if(p.tagName==='DETAILS'&&!p.open){var s=p.firstElementChild;if(!(s&&s.tagName==='SUMMARY'&&s.contains(t)))t=p}}return t}
function box(el){var t=shown(el);if(t.tagName==='DETAILS'&&t.firstElementChild)t=t.firstElementChild;return t}
function rel(el,root){var r=el.getBoundingClientRect(),o=root.getBoundingClientRect();return{l:r.left-o.left,t:r.top-o.top,r:r.right-o.left,b:r.bottom-o.top,w:r.width,h:r.height}}
function route(a,b,W){
  var f=function(r){return r.l+(r.w>180?r.w*0.72:r.w/2)},ax=f(a),bx=f(b),p;  // right of the left-set text
  if(b.t>=a.b-2)p=[ax,a.b,bx,b.t,0,1];
  else if(a.t>=b.b-2)p=[ax,a.t,bx,b.b,0,-1];
  else if(b.l>=a.r)p=[a.r,a.t+a.h/2,b.l,b.t+b.h/2,1,0];
  else if(a.l>=b.r)p=[a.l,a.t+a.h/2,b.r,b.t+b.h/2,-1,0];
  else{var x1=Math.min(a.r,W-6)-6,x2=Math.min(b.r,W-6)-6,y1=a.t+Math.min(a.h/2,18),y2=b.t+Math.min(b.h/2,18),bend=Math.min(46,W-Math.max(x1,x2)-2);
    return{d:'M'+x1+' '+y1+' C'+(x1+bend)+' '+y1+' '+(x2+bend)+' '+y2+' '+x2+' '+y2,end:[x2,y2],c:[x2+bend,y2]}}
  var k=Math.max(24,Math.abs(p[4]?p[2]-p[0]:p[3]-p[1])/2),c1=[p[0]+p[4]*k,p[1]+p[5]*k],c2=[p[2]-p[4]*k,p[3]-p[5]*k];
  return{d:'M'+p[0]+' '+p[1]+' C'+c1[0]+' '+c1[1]+' '+c2[0]+' '+c2[1]+' '+p[2]+' '+p[3],end:[p[2],p[3]],c:c2}}
// inside the header's top padding: the arc peaks 3 px below its top edge, so it
// (and its 7 px halo) never reaches the card above, 10 px away
function hop(a){var x1=a.r-64,x2=a.r-36,y=a.t+12;
  return{d:'M'+x1+' '+y+' C'+x1+' '+(y-12)+' '+x2+' '+(y-12)+' '+x2+' '+y,end:[x2,y],c:[x2,y-12]}}
// inside one open desk an arrow keeps off the rows between its ends: out of the side of its first box into the
// desk's gutter (x; side -1 the left one, 1 the right), along the gutter, and into the side of its last box. A box
// that lies across the gutter (the desk's header) is met at its bottom or top edge instead. The label sits on the
// top edge of `on`, in the gap between two rows: above that row's text and below the text of the row before it.
function gutter(a,b,x,side,on){
  var n=function(v){return Math.round(v*10)/10},ay=a.t+a.h/2,by=b.t+b.h/2,down=by>ay,ae=side<0?a.l:a.r,be=side<0?b.l:b.r,p=[];
  if((ae-x)*side<0)p.push([ae,ay],[x,ay]);else p.push([x,down?a.b:a.t]);
  if((be-x)*side<0)p.push([x,by],[be-4*side,by]);else p.push([x,down?b.t+4:b.b-4]);  // the tip: 4 px inside the box
  var d='M'+n(p[0][0])+' '+n(p[0][1]);
  for(var i=1;i<p.length-1;i++){var v=p[i],q=p[i-1],s=p[i+1],  // a rounded corner
    r=Math.min(6,(Math.abs(q[0]-v[0])+Math.abs(q[1]-v[1]))/2,(Math.abs(s[0]-v[0])+Math.abs(s[1]-v[1]))/2);
    d+=' L'+n(v[0]+r*Math.sign(q[0]-v[0]))+' '+n(v[1]+r*Math.sign(q[1]-v[1]))+' Q'+n(v[0])+' '+n(v[1])+' '+
       n(v[0]+r*Math.sign(s[0]-v[0]))+' '+n(v[1]+r*Math.sign(s[1]-v[1]))}
  var e=p[p.length-1];
  return{d:d+' L'+n(e[0])+' '+n(e[1]),end:e,c:p[p.length-2],lab:[n(side<0?on.l+12:on.r-12),n(on.t+3),side<0?'start':'end']}}
function el(name,attrs){var x=D.createElementNS(SVGNS,name);for(var k in attrs)x.setAttribute(k,attrs[k]);return x}
// where an arrow goes now (reads the layout only), then drawing it (writes only): a relayout measures all, then draws all
function measure(a){var svg=D.getElementById('flow-arrows'),root=D.getElementById('flow');if(!svg||!root)return null;
  var s=D.getElementById(a.ev.src),t=D.getElementById(a.ev.dst);if(!s||!t)return{svg:svg,gone:true};
  var sb=box(s),tb=box(t),A=rel(sb,root),Bb=rel(tb,root);if(!A.w||!Bb.w)return{svg:svg,gone:true};
  if(sb===tb)return{svg:svg,r:hop(A),label:''};  // both ends inside one closed desk: a short arrow on its header
  // no label between two sessions: several arrows may end on one session, and their labels would sit on each other
  var label=sb.closest('.sess')&&tb.closest('.sess')?'':a.ev.label;
  // the open desk both ends are in (on a desk's own view: the page), and its header
  var c=sb.closest('details.desk');while(c&&!c.contains(tb))c=c.parentElement.closest('details.desk');
  if(!c&&root.classList.contains('deskview'))c=root;
  if(!c)return{svg:svg,r:route(A,Bb,root.clientWidth),label:label};
  // its gutters: the 10 px between its edge and its rows (on a desk's own view the rows reach the edge: the
  // page's margin). To or from the header: the left one; between two of its rows: the right one, so the two
  // kinds do not run over each other. The label goes on the row, not the header.
  var head=c===root?root.querySelector('.dhead'):c.firstElementChild,C=rel(c,root),o=c===root?-7:6,left=sb===head||tb===head;
  return{svg:svg,r:gutter(A,Bb,left?C.l+o:C.r-o,left?-1:1,tb===head?A:Bb),label:label}}
// the boxes of the text inside #flow that is shown now (a folded list's has none), relative to #flow: an arrow's
// label goes only where it covers none of them
function textBoxes(){var root=D.getElementById('flow'),out=[];if(!root||!D.createTreeWalker||!D.createRange)return out;
  var o=root.getBoundingClientRect(),tw=D.createTreeWalker(root,4),rg=D.createRange(),n;
  while((n=tw.nextNode())){var pe=n.parentElement;if(!/\S/.test(n.nodeValue)||!pe||pe.closest('svg'))continue;
    rg.selectNodeContents(n);var rs=rg.getClientRects();
    for(var i=0;i<rs.length;i++){var b=rs[i];if(b.width>1&&b.height>1)out.push([b.left-o.left,b.top-o.top,b.right-o.left,b.bottom-o.top])}}
  return out}
function hits(b,boxes){for(var i=0;i<boxes.length;i++){var t=boxes[i];
  if(Math.min(b[2],t[2])-Math.max(b[0],t[0])>0&&Math.min(b[3],t[3])-Math.max(b[1],t[1])>0)return true}return false}
// where an arrow's label goes: its own spot first (in a desk's gutter: the gap above a row), then points along the
// path from its middle outwards, above, left or right of it; the first whose box covers no text and stays on the
// page wins, and its box joins `boxes` so the next label keeps off it. Nowhere free: no label (the colour and the
// legend still say what it is; the history names it).
function labelAt(a,m,boxes){var tx=a.g.querySelector('text');if(!m.label){tx.textContent='';return}
  var r=m.r,line=a.g.querySelector('.line'),root=D.getElementById('flow'),W=root?root.clientWidth:1e9,tries=[];
  if(r.lab)tries.push(r.lab);
  var L=line.getTotalLength?line.getTotalLength():0,fr=[.5,.4,.6,.3,.7,.2,.8,.12,.88];
  for(var i=0;L&&i<fr.length;i++){var p=line.getPointAtLength(L*fr[i]);
    tries.push([p.x,p.y-6,'middle'],[p.x-8,p.y+4,'end'],[p.x+8,p.y+4,'start'],[p.x,p.y+16,'middle'])}
  if(!tries.length){tries.push([r.end[0],r.end[1]-6,'middle'])}
  tx.textContent=m.label;tx.setAttribute('x',tries[0][0]);tx.setAttribute('y',tries[0][1]);tx.setAttribute('text-anchor','start');
  var bb=null;try{bb=tx.getBBox&&tx.getBBox()}catch(_){}
  var w=bb&&bb.width?bb.width:m.label.length*6.5,up=bb&&bb.height?tries[0][1]-bb.y:10,h=bb&&bb.height?bb.height:13;
  for(var j=0;j<tries.length;j++){var t=tries[j],x0=t[2]==='middle'?t[0]-w/2:t[2]==='end'?t[0]-w:t[0],
      b=[x0-2,t[1]-up-1,x0+w+2,t[1]-up+h+1];
    if(b[0]<0||b[2]>W||b[1]<0||hits(b,boxes))continue;
    tx.setAttribute('x',t[0]);tx.setAttribute('y',t[1]);tx.setAttribute('text-anchor',t[2]);boxes.push(b);return}
  tx.textContent=''}
function draw(a,m,boxes){if(!m)return;var svg=m.svg;
  if(a.g&&a.g.parentNode!==svg)a.g=null;
  if(m.gone){if(a.g){a.g.remove();a.g=null}return}
  var r=m.r;
  if(!a.g){a.g=el('g',{'class':'arrow k-'+a.ev.kind,'data-src':a.ev.src,'data-dst':a.ev.dst});a.d=null;
    // its opacity is set before it joins the page, so a redrawn arrow never shows bright and fades back
    a.g.style.opacity=fade(a);if(age(a)<BRIGHT)a.g.classList.add('fresh');
    a.g.appendChild(el('path',{'class':'halo'}));a.g.appendChild(el('path',{'class':'line'}));
    a.g.appendChild(el('path',{'class':'head'}));a.g.appendChild(el('text',{}));svg.appendChild(a.g)}
  if(a.d!==r.d){a.d=r.d;  // else nothing moved: the path is not rewritten
    var ps=a.g.querySelectorAll('path');ps[0].setAttribute('d',r.d);ps[1].setAttribute('d',r.d);
    var dx=r.end[0]-r.c[0],dy=r.end[1]-r.c[1],L=Math.sqrt(dx*dx+dy*dy)||1;dx/=L;dy/=L;
    var x=r.end[0],y=r.end[1],h=9,w=5;
    ps[2].setAttribute('d','M'+x+' '+y+' L'+(x-dx*h-dy*w)+' '+(y-dy*h+dx*w)+' L'+(x-dx*h+dy*w)+' '+(y-dy*h-dx*w)+' Z')}
  labelAt(a,m,boxes)}  // the text under it may have moved even when the path did not
function age(a){return Date.now()-a.t0}
function fade(a){var t=age(a);if(t<BRIGHT)return 1;return Math.max(0,1-0.88*(t-BRIGHT)/(windowMs-BRIGHT))}
function frame(){raf=null;var any=false;
  for(var k in arrows){var a=arrows[k];if(!a.g||RM.matches)continue;var t=age(a);
    if(t<BRIGHT){any=true;var line=a.g.querySelector('.line'),len=line.getTotalLength?line.getTotalLength():0,dot=a.g.querySelector('.dotm');
      if(!dot){dot=el('circle',{'class':'dotm',r:4.5});a.g.appendChild(dot)}
      var p=len?line.getPointAtLength(len*((t%TRIP)/TRIP)):null;if(p){dot.setAttribute('cx',p.x);dot.setAttribute('cy',p.y)}}
    else{var d=a.g.querySelector('.dotm');if(d)d.remove();a.g.classList.remove('fresh')}}
  if(any)raf=requestAnimationFrame(frame)}
function step(){var live=false;
  for(var k in arrows){var a=arrows[k],t=age(a);
    if(t>=windowMs){if(a.g)a.g.remove();delete arrows[k];continue}
    live=true;if(a.g){a.g.style.opacity=fade(a);if(t>=BRIGHT)a.g.classList.remove('fresh')}}
  if(!live&&tick){clearInterval(tick);tick=null}}
function ensureTick(){if(!tick)tick=setInterval(step,1000);if(!raf&&!RM.matches)raf=requestAnimationFrame(frame)}
function flash(id,kind){var x=D.getElementById(id);if(!x)return;var t=shown(x);
  t.classList.remove('flash');void t.offsetWidth;t.classList.add('k-'+kind,'flash');
  setTimeout(function(){t.classList.remove('flash','k-'+kind)},RM.matches?3200:2600)}
// every arrow again, from where its ends are now: after a fold or unfold, a scroll, a resize, a change of size
function relayoutNow(){var k,m={},boxes=null;for(k in arrows)m[k]=measure(arrows[k]);
  for(k in arrows){if(m[k]&&m[k].label&&!boxes)boxes=textBoxes();draw(arrows[k],m[k],boxes||[])}}
function relayout(){if(layoutRaf)return;layoutRaf=requestAnimationFrame(function(){layoutRaf=null;relayoutNow()})}
function watch(){if(!W.ResizeObserver)return;if(!ro)ro=new ResizeObserver(relayout);ro.disconnect();
  var r=D.getElementById('flow');if(r)ro.observe(r)}
function ingest(){var x=D.getElementById('flow-data');if(!x)return;var data;try{data=JSON.parse(x.textContent)}catch(_){return}
  skew=data.now-Date.now();windowMs=data.arrow_ms||windowMs;var say=null;
  (data.events||[]).forEach(function(ev){
    if(seen[ev.id])return;seen[ev.id]=1;
    var at=ev.at-skew,fresh=!first||Date.now()-at<10000;
    var t0=first?at:Date.now();  // learned now (desk watch may carry it late): its arrow starts now
    if(fresh){flash(ev.dst,ev.kind);say=ev.say;var row=D.querySelector('[data-ev="'+(W.CSS&&CSS.escape?CSS.escape(ev.id):ev.id)+'"]');if(row&&!first)row.classList.add('new')}
    if(!ev.src)return;var key=ev.src+'>'+ev.dst,old=arrows[key];
    if(old&&old.t0>=t0)return;
    if(old&&old.g)old.g.remove();
    var a={ev:ev,t0:t0};arrows[key]=a});
  relayoutNow();
  if(say){var s=D.getElementById('flow-say');if(s)s.textContent=say}
  first=false;ensureTick()}
// ---- sheets: the portal's shared dialog (/sheet.js, window.HQSheet) opens items, asks, notes, hand-ups and sessions.
// ---- the history's filters
function filter(v){var hs=D.querySelectorAll('.hist');for(var i=0;i<hs.length;i++){var h=hs[i];
  if(v)h.setAttribute('data-f',v);else h.removeAttribute('data-f');
  var cs=h.querySelectorAll('.hf');for(var j=0;j<cs.length;j++){if((cs[j].getAttribute('data-f')||'')===v)cs[j].setAttribute('aria-current','true');else cs[j].removeAttribute('aria-current')}}}
function setupFilter(loaded){var m=loaded&&/[?&]h=([a-z]*)/.exec(location.search||'');
  if(m){store(FKEY,m[1]==='all'?'':m[1]);return}
  var v=store(FKEY);if(v!==null&&v!==undefined)filter(v)}
D.addEventListener('click',function(ev){
  if(ev.defaultPrevented||ev.button||ev.metaKey||ev.ctrlKey||ev.shiftKey||ev.altKey)return;
  var t=ev.target;if(!t||!t.closest)return;
  var f=t.closest('a.hf');
  if(f){ev.preventDefault();var v=f.getAttribute('data-f')||'';store(FKEY,v);filter(v);loadHist();return}
  if(t.closest('.hload a')){ev.preventDefault();loadHist();return}
  // a[data-back]: sheet.js, on every page
});
// ---- live: the portal's /events stream, flow channel
var es=null,wait=1000,busy=false,again=false,peek=false;
function saveOpen(){var m={};D.querySelectorAll('details[id]').forEach(function(d){m[d.id]=d.open});return m}
// one redraw at a time (busy, again): their answers never cross; HQSwap draws it, drafts on the page kept
// a live update never applies itself: it lights app.js's corner icon (HQUpdated), and a tap or his own answer
// redraws (apply). The open item dialog still refills from the stream (as Queue's): never answered from a stale one.
// While a redraw is on its way the check waits for it (peek), so his own answer's update lights nothing.
function refresh(apply){if(!apply&&W.HQUpdated){var u=location.href.split('#')[0],h0=held[u];
    if(W.HQSheet&&W.HQSheet.page(true)){W.HQUpdated();return}
    if(W.HQSheet)W.HQSheet.refill(false);
    if(busy){peek=true;return}
    W.HQSwap({view:'peek',url:u,get:get,at:{into:B},pick:function(){return null},fail:function(){},
      ok:function(t){held[u]=h0;var m=/<body[^>]*\sdata-version="([^"]*)"/.exec(t);if((m?m[1]:'')!==(B.dataset.version||''))W.HQUpdated();return false}});return}
  if(W.HQSheet&&W.HQSheet.page(true)){W.HQSheet.refill(false);return}
  if(busy){again=true;return}busy=true;var open,y;
  W.HQSwap({view:'main',url:location.href.split('#')[0],get:get,at:function(){var om=D.querySelector('main');return om&&{over:om}},
    pick:function(doc){return doc.body.dataset.version?doc.querySelector('main'):null},
    ok:function(){open=saveOpen();y=W.scrollY;return true},
    done:function(nm,doc){B.dataset.version=doc.body.dataset.version;
      setupOpen(open);loadOpen();setupFilter(false);W.scrollTo(0,y);for(var k in arrows)arrows[k].g=null;
      var svg=D.getElementById('flow-arrows');if(svg)svg.textContent='';watch();ingest();if(histWanted)loadHist();
      if(W.HQSheet)W.HQSheet.refill(false)},
    fail:function(e){if(e==='empty'&&W.HQReload)W.HQReload()}}).then(function(){busy=false;if(again){again=false;refresh(true)}else if(peek){peek=false;refresh()}})}
W.HQApply=function(){refresh(true)};
function connect(){if(es||!B.dataset.events||!W.EventSource)return;
  es=new EventSource(B.dataset.events+'&flow=1');
  es.addEventListener('open',function(){wait=1000});
  es.addEventListener('flow',function(m){if(m.data!==B.dataset.version)refresh()});
  // app.js defers a new build until the page has no unsent work.
  es.addEventListener('build',function(m){if(B.dataset.build&&m.data!==B.dataset.build&&W.HQBuild)W.HQBuild(m.data)});
  es.onerror=function(){if(es){es.close();es=null}setTimeout(connect,wait);wait=Math.min(wait*2,60000)}}
W.addEventListener('pagehide',function(){if(es){es.close();es=null}});
W.addEventListener('pageshow',function(ev){if(ev.persisted){connect();refresh()}});  // back from the browser's page cache
D.addEventListener('visibilitychange',function(){if(D.hidden){if(es){es.close();es=null}}else{connect();refresh()}});
W.addEventListener('resize',relayout);
W.addEventListener('scroll',relayout,true);
setupOpen(null);loadOpen();setupFilter(true);watch();ingest();connect();if(location.hash==='#history')loadHist();
})();
"""
