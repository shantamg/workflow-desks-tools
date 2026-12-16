'fake hc'
import json
import os
import subprocess
import sys
from pathlib import Path

world = Path(os.environ["FAKE_HC"])
args = sys.argv[1:]
with open(world / "calls.log", "a") as log:
    log.write(" ".join(args[:4]) + "\n")
labels_file = world / "labels.json"
labels = json.loads(labels_file.read_text()) if labels_file.exists() else {}


here = os.environ.get("DESK_MACHINE")
if here and len(args) > 1 and args[0] in ("get", "label", "read", "kill") and "/" not in args[1] and (
        f"{here}/{args[1]}" in labels or (world / "get" / f"{here}_{args[1]}.json").exists()):
    args[1] = f"{here}/{args[1]}"

if args[:1] == ["ls"]:
    refusal = world / "refuse_ls"
    if refusal.exists():
        sys.exit(refusal.read_text().strip())
    if (world / "ls_raw").exists():
        sys.stdout.write((world / "ls_raw").read_text())
        sys.exit(0)
    data = json.loads((world / "ls.json").read_text())
    wanted = [args[i + 1] for i, a in enumerate(args) if a == "--label"]
    for pair in wanted:
        k, _, v = pair.partition("=")
        data["terminals"] = [t for t in data["terminals"]
                             if labels.get(t["address"], {}).get(k) == v]
    if "--all" not in args:
        data["terminals"] = [t for t in data["terminals"] if t.get("state", "live") == "live"]
    if here:
        data["terminals"] = [dict(t, address=t["address"].removeprefix(f"{here}/")) for t in data["terminals"]]
    sys.stdout.write(json.dumps(data))
elif args[:1] == ["label"]:
    if (world / "refuse_label").exists() and args[1] in (world / "refuse_label").read_text().split():
        sys.exit(f"cannot label {args[1]}")
    entry = labels.setdefault(args[1], {})
    for pair in args[2:]:
        k, _, v = pair.partition("=")
        if v:
            entry[k] = v
        else:
            entry.pop(k, None)
    labels_file.write_text(json.dumps(labels))
elif args[:1] == ["send"]:
    if (world / "slow_send").exists():
        import time
        time.sleep(float((world / "slow_send").read_text()))
    if (world / "refuse_send").exists():
        sys.exit((world / "refuse_send").read_text().strip())
    rest, flags, positional = args[1:], {}, []
    while rest:
        arg = rest.pop(0)
        if arg == "--":
            positional += rest
            break
        if arg in ("--if", "--timeout"):
            flags[arg] = rest.pop(0)
        elif arg in ("--json", "--force", "--wait"):
            flags[arg] = True
        elif arg.startswith("-") and arg != "-":
            sys.exit(f"error: unexpected argument '{arg}' found")
        else:
            positional.append(arg)
    if len(positional) != 2:
        sys.exit(f"error: hc send takes <TERMINAL> <TEXT>, got {positional}")
    target, text = positional
    if here and "/" not in target and (world / "get" / f"{here}_{target}.json").exists():
        target = f"{here}/{target}"
    g = world / "get" / (target.replace("/", "_") + ".json")
    got = json.loads(g.read_text()) if g.exists() else {}
    status = (got.get("status") or {}).get("state")
    if "--if" in flags and status != flags["--if"]:
        print(json.dumps({"error": {"kind": "status_mismatch", "hint": "nothing was typed",
                                    "message": f"{target} is {status}, not {flags['--if']}"}}))
        sys.exit(10)
    with open(world / "sends.jsonl", "a") as f:
        f.write(json.dumps({"target": target, "text": text, **({"if": flags["--if"]} if "--if" in flags else {})})
                + "\n")
    if (world / "show_sent_brief").exists() and text.startswith("[desk-brief:worker]"):
        (world / "read" / f"{target}.txt").write_text(f"› {text.splitlines()[0]}\n\n› Ask Codex to do anything\n")
        g.write_text(json.dumps(dict(got, status={"state": "working"})))
    if "--json" in flags:
        print(json.dumps({"started": True, "status": status, "turn": got.get("turn", 0)}))
elif args[:1] == ["get"]:
    if (world / "slow_get").exists():
        import time
        time.sleep(float((world / "slow_get").read_text()))
    f = world / "get" / (args[1].replace("/", "_") + ".json")
    if not f.exists() and args[1] not in labels:
        print(json.dumps({"error": {"kind": "not_found", "message": f"no terminal {args[1]!r}"}}))
        sys.exit(3)
    data = json.loads(f.read_text()) if f.exists() else {}
    data["labels"] = labels.get(args[1], {})
    sys.stdout.write(json.dumps(data))
elif args[:1] == ["exec"]:
    machine = args[args.index("--on") + 1]
    down = (world / "unreachable").read_text().split() if (world / "unreachable").exists() else []
    if machine in down:
        sys.exit(f"{machine}: machine unreachable")
    cmd = args[args.index("--") + 1:]
    if cmd[0] == "python3":
        cmd[0] = sys.executable

    sys.exit(subprocess.run(cmd, env=dict(os.environ, DESK_MACHINE=machine)).returncode)
elif args[:1] == ["read"]:
    f = world / "read" / (args[1].replace("/", "_") + ".txt")
    if not f.exists():
        sys.exit("cannot read that screen")
    sys.stdout.write(json.dumps({"complete": True, "how": "screen", "text": f.read_text()}))
elif args[:1] == ["wait"]:
    f = world / "on_wait" / (args[1].replace("/", "_") + ".json")
    if f.exists():
        change = json.loads(f.read_text())
        f.unlink()
        for addr, fields in change.get("get", {}).items():
            g = world / "get" / (addr.replace("/", "_") + ".json")
            data = json.loads(g.read_text()) if g.exists() else {}
            data.update(fields)
            g.write_text(json.dumps(data))
        for addr, kv in change.get("labels", {}).items():
            labels.setdefault(addr, {}).update(kv)
        labels_file.write_text(json.dumps(labels))
    sys.stdout.write("{}")
elif args[:1] in (["kill"], ["rm"]):
    if args[0] == "kill" and (world / "refuse_kill").exists():
        sys.exit((world / "refuse_kill").read_text().strip())
    ls_file = world / "ls.json"
    data = json.loads(ls_file.read_text())
    if args[0] == "kill":
        for t in data["terminals"]:
            if t["address"] == args[1]:
                t["state"] = "exited"
        g = world / "get" / (args[1].replace("/", "_") + ".json")
        if g.exists():
            g.write_text(json.dumps(dict(json.loads(g.read_text()), state="exited")))
    else:
        data["terminals"] = [t for t in data["terminals"] if t["address"] != args[1]]
    ls_file.write_text(json.dumps(data))
else:
    sys.exit(f"fake hc: unsupported {args}")
