# Review source
'search'
import html
import re

MAX_QUERY = 200
LIMIT = 30
KIND_ORDER = ("ask", "item", "session", "desk", "note", "answer")
KIND_LABEL = {"ask": "Question", "item": "Item", "session": "Session", "desk": "Desk", "note": "Your note",
              "answer": "Your answer"}
NOT_SEARCHED = "history, message and hand-up bodies, digests, documents, closed asks"


def e(value):
    return html.escape("" if value is None else str(value), quote=True)


def doc(kind, title, text, meta="", ref=None, href=None, keys=(), tags=()):

    body = " ".join(str(text or "").split())
    return {"kind": kind, "title": str(title or ""), "meta": str(meta or ""), "ref": ref, "href": href,
            "body": body, "text": " ".join(str(x or "") for x in (title, body, meta, *tags)).lower(),
            "keys": {str(k).lower() for k in keys if k}}


SNIPPET = 140


def snippet(d, ws):

    body, low = d["body"], d["body"].lower()
    if not body or all(w in d["title"].lower() for w in ws):
        return ""
    at = min((low.find(w) for w in ws if low.find(w) >= 0), default=-1)
    if at < 0:
        return ""
    start = max(0, at - SNIPPET // 3)
    piece = body[start:start + SNIPPET]
    return ("…" if start else "") + piece + ("…" if start + SNIPPET < len(body) else "")


def words(query):
    return [w for w in re.split(r"\s+", query.strip().lower()) if w]


def run(query, docs, limit=LIMIT):

    ws = words(query)
    if not ws:
        return {"results": [], "total": 0}
    q = query.strip().lower().lstrip("^")
    scored = []
    for i, d in enumerate(docs):
        if q in d["keys"]:
            rank = 0
        elif all(w in d["text"] for w in ws):
            rank = 1 if all(w in d["title"].lower() for w in ws) else 2
        else:
            continue
        scored.append((rank, KIND_ORDER.index(d["kind"]), i, d))
    scored.sort(key=lambda x: x[:3])
    return {"results": [d for *_, d in scored[:limit]], "total": len(scored)}


def render(query, page, coverage):

    cov = ("Searched " + ", ".join(f"{n} {name}" for name, n in coverage["counts"])
           + (". " + "; ".join(coverage["fresh"]) if coverage.get("fresh") else "")
           + (". Unreachable: " + ", ".join(coverage["missing"]) if coverage.get("missing") else "")
           + f". Not searched: {NOT_SEARCHED}.")
    if not words(query):
        return f'<div class="sresults"><p class="coverage">{e(cov)}</p></div>'
    if not page["results"]:
        partial = " in what could be searched" if coverage.get("missing") else ""
        return (f'<div class="sresults"><p class="sempty">No match for “{e(query.strip())}”{partial}.</p>'
                f'<p class="coverage">{e(cov)}</p></div>')
    rows = []
    ws = words(query)
    for d in page["results"]:
        snip = snippet(d, ws)
        inner = (f'<span class="skind k-{d["kind"]}">{e(KIND_LABEL[d["kind"]])}</span>'
                 f'<span class="rtitle">{e(d["title"])}</span>'
                 + (f'<span class="rmeta">{e(d["meta"])}</span>' if d["meta"] else "")
                 + (f'<span class="rsnip">{e(snip)}</span>' if snip else ""))
        if d["ref"]:
            href = d["href"] or "#"
            rows.append(f'<li><a class="row" href="{e(href)}" data-kind="{d["kind"]}" data-sheet="{e(d["ref"])}">'
                        f'{inner}</a></li>')
        else:
            rows.append(f'<li><a class="row" href="{e(d["href"])}" data-kind="{d["kind"]}">{inner}</a></li>')
    more = (f'<p class="hint">{page["total"] - len(page["results"])} more: add a word to narrow it.</p>'
            if page["total"] > len(page["results"]) else "")
    return (f'<div class="sresults"><ul class="qlist">{"".join(rows)}</ul>{more}'
            f'<p class="coverage">{e(cov)}</p></div>')
