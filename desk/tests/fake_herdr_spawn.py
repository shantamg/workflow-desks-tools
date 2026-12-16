'fake herdr spawn'
import json
import os
import sys
from pathlib import Path

world = Path(os.environ["FAKE_HC"])
args = sys.argv[1:]
supports_allow_read = not (world / "legacy_spawn").exists()
if args == ["--help"]:
    with open(world / "spawn_help.log", "a") as f:
        f.write("help\n")
    if supports_allow_read:
        print("usage: herdr-spawn [--allow-read DESK] -- TASK")
        sys.exit(0)
    sys.exit("herdr-spawn: unknown option --help")
if not supports_allow_read and "--allow-read" in args[:args.index("--")]:
    sys.stderr.write("herdr-spawn: unknown option --allow-read\n")
    sys.exit(2)
with open(world / "spawns.jsonl", "a") as f:
    f.write(json.dumps({"argv": args}) + "\n")
if (world / "refuse_spawn").exists():
    sys.exit(75)
if args[:1] == ["--require-capacity"]:
    args = args[1:]
opt = {args[i]: args[i + 1] for i in range(0, args.index("--"), 2)}
ls_file = world / "ls.json"
data = json.loads(ls_file.read_text()) if ls_file.exists() else {"machines": [], "terminals": []}
taken = [t["address"] for t in data["terminals"] if t.get("name") == opt["--name"] and t.get("state", "live") == "live"]
if taken:
    sys.stderr.write(json.dumps({"kind": "name_taken", "error": f"a live terminal is already named "
                                 f"{opt['--name']!r} ({taken[0]})"}) + "\n")
    sys.exit(1)
n = 40 + len(data["terminals"])
tid = f"t{n}"
data["terminals"].append({"address": tid, "name": opt["--name"], "cwd": opt["--cwd"], "state": "live",
                          "agent": "claude-code" if opt.get("--agent") == "claude" else "codex", "status": "working"})
ls_file.write_text(json.dumps(data))
rule = "─" * 40
screen = world / "spawn_screen"
(world / "read").mkdir(exist_ok=True)
(world / "read" / f"{tid}.txt").write_text(
    screen.read_text().replace("{brief_first_line}", args[-1].splitlines()[0]) if screen.exists()
    else f"❯ {args[-1][:300]}\n\n✻ Reading DESK.md…\n\n{rule}\n❯\xa0\n{rule}\n  ⏵⏵ auto mode on\n")
get = {"address": tid, "name": opt["--name"], "state": "live", "status": {"app": "claude-code", "state": "working"},
       "turn": 0}
if (world / "spawn_get.json").exists():
    get.update(json.loads((world / "spawn_get.json").read_text()))
(world / "get").mkdir(exist_ok=True)
g = world / "get" / f"{tid}.json"
if not g.exists():
    g.write_text(json.dumps(get))
print(json.dumps({"terminal": tid, "task_sent": True, "shown_in_app": True}))
