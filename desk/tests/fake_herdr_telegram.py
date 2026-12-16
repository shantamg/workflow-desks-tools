














import json
import os
import sys
from pathlib import Path

world = Path(os.environ["FAKE_HC"])
args = sys.argv[1:]
if args[:1] == ["link"]:
    machine = os.environ.get("DESK_MACHINE") or "hub-node"
    with open(world / "links.jsonl", "a") as f:
        f.write(json.dumps({"argv": args, "machine": machine}) + "\n")
    if (world / "link_fail").exists():
        sys.exit((world / "link_fail").read_text().strip())
    if (world / "link_reply").exists():
        print((world / "link_reply").read_text().strip())
        sys.exit(0)
    tid = args[args.index("--terminal") + 1]
    topics_file = world / "topics.json"
    topics = json.loads(topics_file.read_text()) if topics_file.exists() else {}
    key = f"{machine}/{tid}"
    if key not in topics:
        topics[key] = {"topic": f"lead {tid}", "url": f"https://t.me/c/1234567/{100 + len(topics)}"}
        topics_file.write_text(json.dumps(topics))
    print(json.dumps(dict(topics[key], lead=True)))
    sys.exit(0)
if (world / "no-alert-owner").exists() or not args or args[0] != "alert-owner":
    sys.stderr.write(f"herdr-telegram: error: argument command: invalid choice: {args[0] if args else ''!r}\n")
    sys.exit(2)
opts = dict(zip(args[1::2], args[2::2]))
states = world / "alert-states.json"
known = json.loads(states.read_text()) if states.exists() else {}
key, state = opts["--key"], opts["--state"]
failing = (world / "alert-fail").exists()
sent = not failing and known.get(key, "up" if state == "up" else None) != state
if not failing:
    known[key] = state
    states.write_text(json.dumps(known))
with open(world / "alerts.jsonl", "a") as f:
    f.write(json.dumps({"key": key, "state": state, "text": opts.get("--text"), "sent": sent,
                        "remind": opts.get("--remind-minutes")}) + "\n")
said = ("not sent, retrying on a later run. Telegram is down" if failing
        else f"{state if state == 'down' else 'up'} sent" if sent else "nothing to send")
sys.stderr.write(f"alert-owner: {key} {state}: {said}\n")
