# Review source
'topics'
import json
import re

UNSORTED = "unsorted"
TOPIC_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")

DEFAULT_CATALOG = [
    {"id": "email-pilot", "label": "Email pilot", "aliases": ["email pilot", "gmail pilot", "inbox pilot"]},
    {"id": "merge-path", "label": "Merge path", "aliases": ["merge path", "ruleset", "rulesets", "owner-only",
                                                             "match-head-commit"]},
    {"id": "meeting-notes", "label": "Meeting notes release", "aliases": ["meeting notes", "meeting review",
                                                                          "transcript", "transcripts"]},
    {"id": "usage-accounts", "label": "Usage and accounts", "aliases": ["usage", "account", "accounts", "billing",
                                                                        "subscription", "rate limit"]},
]


def _valid(catalog):
    if not isinstance(catalog, list) or not catalog:
        return False
    seen = set()
    for t in catalog:
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not TOPIC_ID.fullmatch(t["id"]):
            return False
        if t["id"] in seen or t["id"] == UNSORTED or not isinstance(t.get("label"), str) or not t["label"].strip():
            return False
        aliases = t.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
            return False
        seen.add(t["id"])
    return True


def load_catalog(hq):

    if hq is None:
        return DEFAULT_CATALOG
    try:
        catalog = json.loads((hq / "data" / "topics.json").read_text()).get("topics")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_CATALOG
    if not _valid(catalog):
        return DEFAULT_CATALOG
    return [{"id": t["id"], "label": t["label"].strip(), "aliases": list(t.get("aliases", []))} for t in catalog]


def _pattern(topic):
    words = [topic["label"]] + topic.get("aliases", [])
    return re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(w.strip()) for w in words) + r")(?![\w-])", re.I)


def assign(ask, catalog):

    by_id = {t["id"]: t for t in catalog}
    explicit = ask.get("topic_id")
    if isinstance(explicit, str) and explicit in by_id:
        return {"id": explicit, "label": by_id[explicit]["label"], "source": "desk"}
    text = str(ask.get("question") or "")
    hits = [t for t in catalog if _pattern(t).search(text)]
    if len(hits) == 1:
        return {"id": hits[0]["id"], "label": hits[0]["label"], "source": "alias"}
    return {"id": UNSORTED, "label": "Unsorted", "source": "ambiguous" if hits else "none"}


def _sort_key(ask):
    order = ask.get("order")
    order = order if isinstance(order, int) and not isinstance(order, bool) else None
    prio = ask.get("priority") if ask.get("priority") in (1, 2, 3) else 2
    return (prio, order is None, order or 0, str(ask.get("asked_at") or ""), str(ask.get("key") or ""))


def group(asks, catalog):

    groups = {}
    for a in asks:
        t = assign(a, catalog)
        g = groups.setdefault(t["id"], {"id": t["id"], "label": t["label"], "asks": []})
        g["asks"].append(dict(a, topic=t))
    for g in groups.values():
        g["asks"].sort(key=_sort_key)
    def pressing(a):
        return (_sort_key(a)[0], str(a.get("asked_at") or ""), str(a.get("key") or ""))
    return sorted(groups.values(), key=lambda g: min(pressing(a) for a in g["asks"]))
