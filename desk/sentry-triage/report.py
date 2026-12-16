#!/usr/bin/env python3
'report'

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request



COUNT_BANDS = ((1000, "1000+ events"), (100, "100-999 events"), (10, "10-99 events"), (0, "under 10 events"))
AGE_BANDS = ((30, "30+ days"), (7, "7-29 days"), (1, "1-6 days"), (0, "under 1 day"))
TRUSTED_HOSTS = ("sentry.io", "us.sentry.io", "de.sentry.io")
PAGE_SIZE = 100
MAX_PAGES = 100
TIMEOUT_SECONDS = 30
MAX_TOKEN_BYTES = 4096


class Invalid(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Invalid(code)


def identifier(value, code="invalid_identifier"):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value), code)
    return value


def timestamp(value):
    try:
        require(isinstance(value, str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value),
            "invalid_timestamp")
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("invalid_timestamp") from None


def show(when):
    return when.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def origin(value):
    parts = urllib.parse.urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        port = 0
    require(parts.scheme == "https" and port is None and parts.username is None and
            parts.password is None and parts.hostname in TRUSTED_HOSTS and
            parts.path in ("", "/") and not parts.query and not parts.fragment, "untrusted_origin")
    return "https://" + parts.hostname


def issue(row, project):

    require(isinstance(row, dict), "invalid_read")
    scope = row.get("project")
    require(isinstance(scope, dict) and scope.get("slug") == project and
            row.get("status") == "unresolved", "wrong_scope")
    count = row.get("count")
    if isinstance(count, str) and re.fullmatch(r"[0-9]{1,18}", count):
        count = int(count)
    users = row.get("userCount")
    require(type(count) is int and count >= 0 and
            (users is None or (type(users) is int and users >= 0)), "invalid_counts")
    short = row.get("shortId")
    return {"id": identifier(row.get("id"), "invalid_read"),
            "short_id": None if short is None else identifier(short, "invalid_read"),
            "events": count, "users": users,
            "first_seen": timestamp(row.get("firstSeen")), "last_seen": timestamp(row.get("lastSeen"))}


def band(bands, value):
    return next(index for index, (floor, _) in enumerate(bands) if value >= floor)


def build(policy, as_of, rows):

    groups, seen = {}, set()
    for row in rows:
        item = issue(row, policy["project"])
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        item["age_days"] = max((as_of - item["first_seen"]).days, 0)
        key = band(COUNT_BANDS, item["events"]), band(AGE_BANDS, item["age_days"])
        groups.setdefault(key, []).append(item)
    listed = []
    for (count_band, age_band), items in sorted(groups.items()):
        items.sort(key=lambda item: (len(item["id"]), item["id"]))
        for item in items:
            item["first_seen"], item["last_seen"] = show(item["first_seen"]), show(item["last_seen"])
        listed.append({"count_band": COUNT_BANDS[count_band][1], "age_band": AGE_BANDS[age_band][1],
                       "issues": items})
    return {**policy, "as_of": show(as_of), "total_issues": len(seen),
            "total_events": sum(item["events"] for group in listed for item in group["issues"]),
            "groups": listed}


def render(report):
    sizes = {(group["count_band"], group["age_band"]): len(group["issues"]) for group in report["groups"]}
    ages = [name for _, name in reversed(AGE_BANDS)]
    lines = [f"# Open Sentry issues: {report['org']}/{report['project']} ({report['environment']})", "",
             f"As of {report['as_of']}: {report['total_issues']} open issues, "
             f"{report['total_events']} events. Read-only: nothing in Sentry was changed.",
             "Events is Sentry's count for the issue. Age is the time since it was first seen. "
             "Groups are in band order and issues in id order; neither is a recommendation.", "",
             "| Events | " + " | ".join(ages) + " | All |",
             "| --- |" + " ---: |" * (len(ages) + 1)]
    for _, count_name in COUNT_BANDS:
        cells = [sizes.get((count_name, age), 0) for age in ages]
        lines.append(f"| {count_name} | " + " | ".join(map(str, cells)) + f" | {sum(cells)} |")
    totals = [sum(size for (_, age_name), size in sizes.items() if age_name == age) for age in ages]
    lines.append("| All | " + " | ".join(map(str, totals)) + f" | {sum(totals)} |")
    for group in report["groups"]:
        lines += ["", f"## {group['count_band']}, {group['age_band']} old ({len(group['issues'])})", "",
                  "| Issue | Events | Users | Age (days) | First seen | Last seen |",
                  "| --- | ---: | ---: | ---: | --- | --- |"]
        for item in group["issues"]:
            users = "unknown" if item["users"] is None else item["users"]
            lines.append(f"| {item['short_id'] or item['id']} | {item['events']} | {users} | "
                         f"{item['age_days']} | {item['first_seen']} | {item['last_seen']} |")
    return "\n".join(lines) + "\n"


def read_snapshot(path, policy):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        raise Invalid("invalid_read") from None
    require(isinstance(data, dict) and data.get("complete") is True, "incomplete_read")
    require(all(data.get(key) == policy[key] for key in ("org", "project", "environment")), "wrong_scope")
    require(isinstance(data.get("issues"), list), "invalid_read")
    return timestamp(data.get("observed_at")), data["issues"]


def shared_account(home):

    desks = 0
    try:
        with os.scandir(home / "desks") as entries:
            for entry in entries:
                try:
                    os.stat(os.path.join(entry.path, "DESK.md"))
                    desks += 1
                except (FileNotFoundError, NotADirectoryError):
                    pass
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return desks > 1


def safe_token_file(info, user):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == user and not info.st_mode & 0o077 and
            info.st_nlink == 1 and info.st_size <= MAX_TOKEN_BYTES)


def read_token(path, home):


    require(not shared_account(home), "shared_account")
    user = os.geteuid()
    try:
        parent = os.stat(path.parent)
        require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == user and not parent.st_mode & 0o077 and
                safe_token_file(os.lstat(path), user), "unsafe_token_file")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise Invalid("unsafe_token_file") from None
    try:

        require(safe_token_file(os.fstat(fd), user), "unsafe_token_file")
        text = os.read(fd, MAX_TOKEN_BYTES + 1)
    finally:
        os.close(fd)
    require(re.fullmatch(rb"[\x21-\x7e]{1,%d}\n?" % MAX_TOKEN_BYTES, text), "invalid_token_file")
    return text.strip().decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Invalid("redirect_refused")


def open_url(request, timeout):
    return urllib.request.build_opener(NoRedirect).open(request, timeout=timeout)


def next_cursor(link):

    require(isinstance(link, str), "invalid_read")
    for part in link.split(","):
        if re.search(r';\s*rel="next"', part):
            cursor = re.search(r';\s*cursor="([0-9]+:[0-9]+:[0-9]+)"', part)
            more = re.search(r';\s*results="(true|false)"', part)
            require(cursor and more, "invalid_read")
            return cursor.group(1) if more.group(1) == "true" else None
    raise Invalid("invalid_read")


def fetch(policy, base, token, opener):

    path = "/api/0/projects/{}/{}/issues/".format(*(urllib.parse.quote(policy[key], safe="")
                                                    for key in ("org", "project")))
    rows, cursor = [], None
    for _ in range(MAX_PAGES):
        query = {"query": "is:unresolved", "environment": policy["environment"], "statsPeriod": "",
                 "sort": "new", "limit": PAGE_SIZE}
        if cursor:
            query["cursor"] = cursor
        request = urllib.request.Request(base + path + "?" + urllib.parse.urlencode(query), method="GET")
        request.add_unredirected_header("Authorization", "Bearer " + token)
        request.add_header("Accept", "application/json")
        try:
            with opener(request, TIMEOUT_SECONDS) as response:
                link = response.headers.get("Link")
                page = json.loads(response.read())
        except Invalid:
            raise
        except urllib.error.HTTPError as error:
            code = {401: "auth_failed", 403: "auth_failed", 429: "rate_limited"}.get(error.code, "http_error")
            raise Invalid("redirect_refused" if 300 <= error.code < 400 else code) from None
        except (OSError, ValueError, RecursionError):
            raise Invalid("network_error") from None
        require(isinstance(page, list), "invalid_read")
        rows += page
        cursor = next_cursor(link)
        if cursor is None:
            return rows
    raise Invalid("too_many_pages")


def main(argv=None, opener=open_url, home=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--org", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--environment", default="production")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="a saved issue listing; no network, no credential")
    source.add_argument("--token-file", type=Path, help="private file holding a read-only Sentry token")
    parser.add_argument("--origin", default="https://sentry.io", help="https://sentry.io, https://us.sentry.io or https://de.sentry.io")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        policy = {key: identifier(getattr(args, key)) for key in ("org", "project", "environment")}
        if args.snapshot:
            as_of, rows = read_snapshot(args.snapshot, policy)
        else:
            base = origin(args.origin)
            token = read_token(args.token_file, home or Path(pwd.getpwuid(os.geteuid()).pw_dir))
            as_of = now or dt.datetime.now(dt.timezone.utc)
            rows = fetch(policy, base, token, opener)
        report = build(policy, as_of, rows)
    except Invalid as error:
        print(json.dumps({"status": "failed", "code": str(error)}), file=sys.stderr)
        return 1
    except Exception:
        print(json.dumps({"status": "failed", "code": "report_error"}), file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
