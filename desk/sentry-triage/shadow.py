#!/usr/bin/env python3
'shadow'

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile


class Invalid(ValueError):
    pass


def require(condition, code):
    if not condition:
        raise Invalid(code)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value),
            "invalid_identifier")
    return value


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def timestamp(value):
    try:
        require(isinstance(value, str) and
                re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value),
                "invalid_timestamp")
        return dt.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise Invalid("invalid_timestamp") from None


def config(data):
    require(isinstance(data, dict) and data.get("mode") == "offline-shadow", "invalid_config")
    for key in ("desk", "org", "project"):
        identifier(data.get(key))
    for key in ("min_users", "min_events", "lookback_seconds"):
        require(integer(data.get(key), 1), "invalid_config")
    return {key: data[key] for key in
            ("desk", "org", "project", "min_users", "min_events", "lookback_seconds")}


def snapshot(data, policy):
    require(isinstance(data, dict) and data.get("complete") is True, "incomplete_read")
    require(all(data.get(k) == policy[k] for k in ("org", "project")) and
            data.get("environment") == "production", "wrong_scope")
    now = timestamp(data.get("observed_at"))
    start = timestamp(data.get("window_start"))
    require(now - start == dt.timedelta(seconds=policy["lookback_seconds"]), "wrong_window")
    active, ended = {}, set()
    for field in ("active", "ended"):
        require(isinstance(data.get(field), list), "invalid_read")
        for row in data[field]:
            require(isinstance(row, dict) and row.get("project") == policy["project"] and
                    row.get("environment") == "production", "wrong_scope")
            issue, episode = identifier(row.get("id")), identifier(row.get("episode_id"))
            if field == "ended":
                require(row.get("status") == "resolved" and (issue, episode) not in ended,
                        "invalid_end_evidence")
                ended.add((issue, episode))
                continue
            require(row.get("status") == "unresolved" and issue not in active, "invalid_active")
            kind = row.get("episode_kind")
            require(kind is None or kind in ("new", "regressed"), "invalid_classification")
            users, events = row.get("window_users"), row.get("window_events")
            require(all(value is None or integer(value) for value in (users, events)),
                    "invalid_counts")
            active[issue] = episode, kind, users, events
    require(not any((issue, row[0]) in ended for issue, row in active.items()),
            "conflicting_episode_evidence")
    return now, active, ended


def ask_key(policy, issue, episode):
    identity = [policy["desk"], policy["org"], policy["project"], issue, episode]
    return "sentry-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def new_state(policy):
    return {"version": 1, "policy": policy, "last_success": None, "issues": {}, "history": []}


def load_state(path, policy):
    if not path.exists():
        return new_state(policy)
    state = read(path, "invalid_state")
    try:
        require(state["version"] == 1 and state["policy"] == policy and
                isinstance(state["issues"], dict) and isinstance(state["history"], list),
                "invalid_state")
        timestamp(state["last_success"])
        for issue, episodes in state["issues"].items():
            identifier(issue)
            require(isinstance(episodes, dict) and episodes, "invalid_state")
            for episode, phase in episodes.items():
                identifier(episode)
                require(phase in ("baseline", "candidate", "paged", "ended"), "invalid_state")
            require(sum(phase != "ended" for phase in episodes.values()) <= 1, "invalid_state")

        open_pages = set()
        seen = set()
        for entry in state["history"]:
            issue, episode = entry["issue"], entry["episode"]
            key = ask_key(policy, issue, episode)
            require(entry["ask_key"] == key and entry["reason"] == "errors" and
                    episode in state["issues"][issue], "invalid_state")
            if entry["action"] == "would-page":
                require(key not in seen, "invalid_state")
                seen.add(key)
                open_pages.add(key)
            else:
                require(entry["action"] == "would-withdraw" and key in open_pages, "invalid_state")
                open_pages.remove(key)
        require(open_pages == {ask_key(policy, issue, episode)
                               for issue, episodes in state["issues"].items()
                               for episode, phase in episodes.items() if phase == "paged"},
                "invalid_state")
    except (KeyError, TypeError, ValueError):
        raise Invalid("invalid_state") from None
    return state


def apply(state, observed, active, ended):
    policy = state["policy"]
    baseline = state["last_success"] is None
    if not baseline:
        last = timestamp(state["last_success"])
        require(observed >= last, "stale_read")
        if observed == last:
            return 0, False
    when = observed.isoformat().replace("+00:00", "Z")
    issues, history = state["issues"], state["history"]

    def record(action, issue, episode, counts=None):
        entry = {"action": action, "issue": issue, "episode": episode,
                 "ask_key": ask_key(policy, issue, episode), "reason": "errors", "at": when}
        if counts is not None:
            entry.update(window_users=counts[0], window_events=counts[1])
        history.append(entry)

    for issue, episode in sorted(ended):
        episodes = issues.setdefault(issue, {})
        if episodes.get(episode) == "paged":
            record("would-withdraw", issue, episode)
        episodes[episode] = "ended"

    routine = 0
    for issue, (episode, kind, users, events) in sorted(active.items()):
        episodes = issues.setdefault(issue, {})
        phase = episodes.get(episode)
        require(phase != "ended", "reopened_episode_identity")
        if phase is None:
            if any(other != "ended" for other in episodes.values()):
                routine += 1
                continue
            if baseline or (not episodes and kind != "new" and kind != "regressed"):
                phase = "baseline" if baseline else None
            elif kind in ("new", "regressed"):
                phase = "candidate" if not episodes or kind == "regressed" else None
            if phase is not None:
                episodes[episode] = phase
        if (phase == "candidate" and kind in ("new", "regressed") and
                users is not None and events is not None and
                users >= policy["min_users"] and events >= policy["min_events"]):
            record("would-page", issue, episode, (users, events))
            episodes[episode] = "paged"
        elif phase != "paged":
            routine += 1
        if not episodes:
            del issues[issue]
    state["last_success"] = when
    state["routine_issues"] = routine
    return routine, True


def read(path, error):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        raise Invalid(error) from None


def write_state(directory, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as output:
        json.dump(state, output, sort_keys=True, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, directory / "shadow-state.json")
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def run(policy, fixture, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "shadow-state.json"
    with (directory / "shadow.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lock.seek(0)
        initialized = bool(lock.read(1))
        require(not initialized or path.is_file(), "missing_state")
        state = load_state(path, policy)
        observed, active, ended = snapshot(read(fixture, "invalid_read"), policy)
        count = len(state["history"])
        routine, changed = apply(state, observed, active, ended)
        if changed:
            if not initialized:
                lock.write("1")
                lock.flush()
                os.fsync(lock.fileno())
            write_state(directory, state)
            return {"status": "success", "project": policy["project"],
                    "last_success": state["last_success"], "routine_issues": routine,
                    "decisions_recorded": len(state["history"]) - count}
        return {"status": "duplicate", "decisions_recorded": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("config", "fixture", "state-dir"):
        parser.add_argument("--" + flag, required=True, type=Path)
    args = parser.parse_args()
    try:
        result = run(config(read(args.config, "invalid_config")), args.fixture, args.state_dir)
    except (Invalid, OSError, OverflowError) as error:
        code = str(error) if isinstance(error, Invalid) else "watcher_error"
        print(json.dumps({"status": "failed", "code": code}), file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
