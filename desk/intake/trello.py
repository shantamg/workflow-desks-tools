#!/usr/bin/env python3
'trello'

import argparse
import datetime as dt
import email.utils
import fcntl
import json
import os
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

CARD_FIELDS = ("name", "url", "due", "dueComplete", "dateLastActivity")
FIRST_LOOKBACK = dt.timedelta(hours=24)

OVERLAP = dt.timedelta(minutes=5)
RECONCILE_INTERVAL = dt.timedelta(hours=1)
RECONCILE_LOOKBACK = dt.timedelta(days=1)
ACTION_FILTER = "updateCard:idList,commentCard"
ACTION_PAGE = 1000

MAX_PAGES = 20
LINK = re.compile(r"^https://(github\.com/|([a-z0-9-]+\.)?sentry\.io/)")

TRACKED = ("title", "url", "list", "due", "due_complete", "assigned_to_owner",
           "members", "labels", "links", "github_issue", "last_seen", "last_moved_at", "last_comment_at", "closed")


class HistoryCapped(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):


    def redirect_request(self, request, file, code, msg, headers, new_url):
        return None


def credentials(path):
    metadata = path.lstat()
    if (not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_uid != os.getuid()):
        raise ValueError("Trello credentials must be a regular mode-600 file of this user")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if name in ("TRELLO_KEY", "TRELLO_TOKEN"):
            if not separator or not re.fullmatch(r"[A-Za-z0-9_-]+", value) or name in values:
                raise ValueError("Invalid Trello credential file")
            values[name] = value
    if len(values) != 2:
        raise ValueError("Trello credential file is missing the key or token")
    return values


def parse_time(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(args, since):

    auth = 'OAuth oauth_consumer_key="{TRELLO_KEY}", oauth_token="{TRELLO_TOKEN}"'.format(**credentials(args.env_file))
    opener = urllib.request.build_opener(NoRedirect())

    def get(resource, **query):
        url = f"https://api.trello.com/1/boards/{args.board_id}{resource}"
        request = urllib.request.Request(
            f"{url}?{urllib.parse.urlencode(query)}",
            headers={"Authorization": auth, "Accept": "application/json"},
            method="GET",
        )
        with opener.open(request, timeout=15) as response:
            return json.load(response)

    board = get("", fields="name,url,closed")
    check_board(board, args.board_id)
    lists = get("/lists", filter="all", fields="name,closed")
    cards = get("/cards", filter="open", attachments="true", attachment_fields="url",
                fields=",".join(CARD_FIELDS + ("idMembers", "idList", "labels")))
    actions, before = [], None
    for _ in range(MAX_PAGES):
        query = {"filter": ACTION_FILTER, "since": iso(since), "limit": str(ACTION_PAGE),
                 "fields": "type,date,data,idMemberCreator", "memberCreator": "false"}
        if before:
            query["before"] = before
        page = get("/actions", **query)
        actions += page
        if len(page) < ACTION_PAGE:
            break
        before = page[-1]["id"]
    else:
        raise HistoryCapped(f"over {MAX_PAGES * ACTION_PAGE} actions since {iso(since)}")
    return {"board": board, "lists": lists, "cards": cards, "actions": actions}


def check_board(board, board_id):
    if board["id"] != board_id or board["closed"]:
        raise ValueError("Trello did not return the pinned open board")


def created_at(card_id):

    try:
        return dt.datetime.fromtimestamp(int(str(card_id)[:8], 16), dt.timezone.utc)
    except ValueError:
        return None


def card_links(card, github_repo):
    urls = [str(a.get("url") or "") for a in card.get("attachments") or [] if isinstance(a, dict)]
    links = sorted({u for u in urls if LINK.match(u)})
    if not github_repo:
        return links, None
    issue = re.compile(rf"^https://github\.com/{re.escape(github_repo)}/issues/(\d+)\b")
    numbers = (int(match.group(1)) for url in links if (match := issue.match(url)))
    return links, min(numbers, default=None)


def activity(actions, owner_member_id):

    out = {}
    for action in actions:
        if owner_member_id and action.get("idMemberCreator") == owner_member_id:
            continue
        data = action["data"]
        card_id = data.get("card", {}).get("id")
        if not card_id:
            continue
        if action["type"] == "commentCard":
            field = "last_comment_at"
        elif action["type"] == "updateCard" and data.get("listAfter"):
            field = "last_moved_at"
        else:
            continue
        facts = out.setdefault(card_id, {})
        date = action["date"]
        if field not in facts or parse_time(date) > parse_time(facts[field]):
            facts[field] = date
    return out


def latest(first, second):
    return max(filter(None, (first, second)), key=parse_time, default=None)


def activity_fields(act, previous):

    return {field: latest(act.get(field), previous.get(field))
            for field in ("last_moved_at", "last_comment_at")}


def to_row(card, list_names, act, prev, now_s, args):
    links, gh = card_links(card, args.github_repo)
    created = created_at(card.get("id"))
    members = sorted(card.get("idMembers") or [])
    return {
        "source": "trello", "key": f"trello:{card['id']}",
        "title": " ".join(str(card.get("name") or "").split()), "url": str(card.get("url") or ""),
        "list": list_names.get(card.get("idList"), ""),
        "level": "", "count": None, "users": None,
        "first_seen": iso(created) if created else None,
        "last_seen": card.get("dateLastActivity"),
        "due": card.get("due"), "due_complete": bool(card.get("dueComplete")),
        "assigned_to_owner": args.owner_member_id in members,
        "members": members,
        "labels": sorted(str(l.get("name") or l.get("color") or "")
                         for l in card.get("labels") or [] if isinstance(l, dict)),
        "links": links, "github_issue": gh,
        **activity_fields(act, prev),
        "closed": False, "seen_at": now_s,
    }


def build_rows(cards, lists, acts, tracked, now, args):
    names = {entry["id"]: entry["name"] for entry in lists}
    rows = {}
    for card in cards:
        cid = card["id"]
        key = f"trello:{cid}"
        if key in rows or card["idList"] not in names or not re.fullmatch(r"[0-9a-f]{24}", cid):
            raise ValueError("Invalid pinned board card data")
        rows[key] = to_row(card, names, acts.get(cid, {}), tracked.get(key, {}), iso(now), args)
    for key, previous in tracked.items():
        if key in rows:
            continue
        facts = activity_fields(acts.get(key.removeprefix("trello:"), {}), previous)
        if not previous.get("closed") or any(previous.get(field) != value for field, value in facts.items()):
            rows[key] = {**previous, **facts, "closed": True, "seen_at": iso(now)}
    return rows




@contextmanager
def state_lock(inbox):

    with open(inbox / "state.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load_state(inbox):
    path = inbox / "state.json"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"items": {}, "cursors": {}}


def save_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", delete=False) as output:
        try:
            json.dump(data, output, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
            os.replace(output.name, path)
        finally:
            Path(output.name).unlink(missing_ok=True)


def logged(inbox):

    last = {}
    for path in sorted(inbox.glob("trello-*.jsonl")):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    if row.get("source") == "trello" and row["key"].startswith("trello:"):
                        last[row["key"]] = row
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    return last


def tracked_values(row):
    return [row.get(k) for k in TRACKED] if row else None


def append_rows(inbox, rows, now_s, last):

    new = [r for r in rows if tracked_values(last.get(r["key"])) != tracked_values(r)]
    if new:
        path = inbox / f"trello-{now_s[:10]}.jsonl"
        with open(path, "ab") as f:
            torn = f.tell() > 0 and _last_byte(path) != b"\n"
            if torn:
                f.write(b"\n")
            for row in new:
                f.write((json.dumps(row, sort_keys=True) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
    return new


def _last_byte(path):
    with open(path, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1)


def ingest(raw, inbox, checkpoint, since, reconcile, now, args):
    board = raw["board"]
    check_board(board, args.board_id)
    cards, lists, actions = (raw[key] for key in ("cards", "lists", "actions"))
    if not all(isinstance(rows, list) for rows in (cards, lists, actions)):
        raise ValueError("Invalid pinned board response")
    snapshot = {
        "name": board["name"],
        "url": board["url"],
        "cards": [{field: card[field] for field in CARD_FIELDS} for card in cards],
    }
    with state_lock(inbox):
        state = load_state(inbox)
        items = state.setdefault("items", {})
        last = logged(inbox)
        tracked = {key: row for key, row in items.items() if row.get("source") == "trello"}
        tracked.update(last)

        acts = activity(actions, args.owner_member_id)
        rows = build_rows(cards, lists, acts, tracked, now, args)
        found = 0
        if reconcile and checkpoint.get("last_success_at"):
            recent = [action for action in actions if parse_time(action["date"]) >= since]
            incremental = activity(recent, args.owner_member_id)
            normal = build_rows(cards, lists, incremental, tracked, now, args)
            found = sum(tracked_values(row) != tracked_values(normal.get(key, tracked.get(key)))
                        for key, row in rows.items())

        now_s = iso(now)
        for key, row in rows.items():
            previous = tracked.get(key, {})
            row["first_collected_at"] = previous.get("first_collected_at") or previous.get("seen_at") or now_s
            if tracked_values(row) == tracked_values(previous):
                row["seen_at"] = previous.get("seen_at", now_s)
        changed = append_rows(inbox, rows.values(), now_s, last)

        items.update(last)
        items.update(rows)
        state.setdefault("cursors", {})["trello"] = {
            "last_success_at": now_s, "api_error": None, "board_id": args.board_id,
        }
        state["trello_snapshot"] = snapshot
        save_json(inbox / "state.json", state)
    return len(changed), found


def retry_after(header, now, failures):
    if header:
        try:
            if header.isascii() and header.isdecimal() and len(header) <= 9:
                return dt.timedelta(seconds=max(60, int(header)))
            when = email.utils.parsedate_to_datetime(header)
            return max(dt.timedelta(minutes=1), when - now)
        except (ValueError, TypeError, OverflowError):
            pass
    return dt.timedelta(minutes=min(60, 2 ** min(failures - 1, 6)))


def collect(args, path, checkpoint, now):
    if now < (parse_time(checkpoint.get("retry_at")) or now):
        print(f"Trello intake backed off until {checkpoint['retry_at']}")
        return 0
    since = parse_time(checkpoint["since"]) - OVERLAP
    last_reconcile = parse_time(checkpoint.get("last_reconcile_at"))
    reconcile = args.reconcile or last_reconcile is None or now - last_reconcile >= RECONCILE_INTERVAL
    lower_bound = min(since, now - RECONCILE_LOOKBACK) if reconcile else since
    checkpoint["last_attempt_at"] = iso(now)
    try:
        raw = fetch(args, lower_bound)
        changed, found = ingest(raw, args.inbox, checkpoint, since, reconcile, now, args)
    except (HistoryCapped, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        failures = checkpoint.get("consecutive_failures", 0) + 1
        checkpoint["consecutive_failures"] = failures
        checkpoint["retry_at"] = None
        if isinstance(error, urllib.error.HTTPError):
            message = f"Trello API returned HTTP {error.code}"
            if error.code == 429:
                checkpoint["retry_at"] = iso(now + retry_after(error.headers.get("Retry-After"), now, failures))
        else:
            message = f"Trello collection failed ({type(error).__name__})"
        checkpoint["last_error"] = message
        save_json(path, checkpoint)
        print(message, file=sys.stderr)
        return 1

    checkpoint.update(since=iso(now), last_success_at=iso(now), consecutive_failures=0,
                      retry_at=None, last_error=None, last_changes=changed)
    if reconcile:
        checkpoint.update(last_reconcile_at=iso(now), last_reconcile_recovered=found)
    save_json(path, checkpoint)
    print(f"Trello intake collected {changed} new or changed card(s)"
          + (f", including {found} recovered by reconciliation" if reconcile else ""))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, required=True)
    parser.add_argument("--board-id", required=True, help="Full ID of the pinned board")
    parser.add_argument("--env-file", type=Path, help="Mode-600 file with TRELLO_KEY and TRELLO_TOKEN")
    parser.add_argument("--owner-member-id", help="Member used for digest assignment and comment filtering")
    parser.add_argument("--github-repo", help="Owner/repo for matching GitHub issue attachments")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--collect-only", action="store_true")
    mode.add_argument("--reconcile", action="store_true", help="Collect with a wider action scan")
    mode.add_argument("--check", action="store_true", help="Report local health without contacting Trello")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9a-f]{24}", args.board_id):
        parser.error("--board-id requires a full Trello board ID")
    if not args.check and args.env_file is None:
        parser.error("--env-file is required to collect")
    try:
        return run(args, dt.datetime.now(dt.timezone.utc).replace(microsecond=0))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Trello collector could not access local state ({type(error).__name__})", file=sys.stderr)
        return 1


def run(args, now):
    directory = args.inbox / ".trello-collector"
    path = directory / "checkpoint.json"
    if args.check:
        checkpoint = json.loads(path.read_text(encoding="utf-8"))
        if checkpoint["board_id"] != args.board_id:
            raise ValueError("Checkpoint belongs to another board")
        print(json.dumps(checkpoint, sort_keys=True))
        last_ok = parse_time(checkpoint.get("last_success_at"))
        last_reconcile = parse_time(checkpoint.get("last_reconcile_at"))
        return int(not last_ok or now - last_ok > dt.timedelta(minutes=3)
                   or checkpoint.get("consecutive_failures", 0) > 0
                   or not last_reconcile or now - last_reconcile > RECONCILE_INTERVAL + OVERLAP)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        if path.exists():
            checkpoint = json.loads(path.read_text(encoding="utf-8"))
            if checkpoint["board_id"] != args.board_id:
                raise ValueError("Checkpoint belongs to another board")
        else:
            checkpoint = {"board_id": args.board_id, "since": iso(now - FIRST_LOOKBACK)}
            save_json(path, checkpoint)
        return collect(args, path, checkpoint, now)


if __name__ == "__main__":
    sys.exit(main())
