'report'
import json
import sys
from pathlib import Path

reqs, tool, label, cwd = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]

FORMATS = [("Desk folder: ", "(STATUS.md at session start)"),
           ("# You are working at the desk ", "</desk-file>")]
DESK_FILE_TEXT = {"old desk CLAUDE.md/AGENTS.md": "Before anything else, read",
                  "new desk CLAUDE.md/AGENTS.md": "This folder is a desk. Run `desk where`"}


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from strings(v)


def desk_context(data):
    for s in strings(data):
        for start, end in FORMATS:
            if start in s and end in s:
                i = s.index(start)
                return s[i:s.rindex(end) + len(end)]
    return None


files = sorted(reqs.glob("*.json")) if reqs.is_dir() else []
model = [f for f in files if "messages" in f.name or "responses" in f.name]
found = [(f, desk_context(json.loads(f.read_text()))) for f in model]
hits = [(f, c) for f, c in found if c]
print(f"{tool} in {cwd} ({label}): {len(model)} model request(s); desk context in {len(hits)}"
      + (f", first in {hits[0][0].name}" if hits else ""))
if model:
    first = json.loads(model[0].read_text())
    print(f"  first model request {model[0].name}: desk context "
          f"{'present' if found[0][1] else 'absent'}")
    every = "\n".join(strings(first))
    for name, needle in DESK_FILE_TEXT.items():
        print(f"  {name} in first request: {needle in every}")
if hits:
    ctx = hits[0][1]
    print(f"  injected bytes: {len(ctx.encode())}")
    for needle in ("| For | Read |", "| The job | DESK.md |", "Waiting on owner:", "## Owns", "<desk-file path="):
        print(f"    contains {needle!r}: {needle in ctx}")
