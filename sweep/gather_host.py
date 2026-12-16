#!/usr/bin/env python3
'gather host'
import glob
import json
import os
import subprocess

ENV = {
    **os.environ,
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=8",
    "LC_ALL": "C",
    "GIT_NO_LAZY_FETCH": "1",
}
PRUNE_DIRS = {"node_modules", ".venv", "venv", ".cache", ".npm", ".cargo", ".rustup", ".local", "vendor"}
SKIP_PARTS = ("/.codex/", "/node_modules/")
TAIL_BYTES = 6_000_000
MESSAGE_LIMIT = 20_000
EXPAND_LIMIT = 3000


def git(path, *args, timeout=30, input_text=None):
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=timeout, env=ENV,
                           input=input_text, stdin=None if input_text is not None else subprocess.DEVNULL)
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        return 99, "", str(exc)
    return r.returncode, r.stdout if "-z" in args else r.stdout.rstrip("\n"), r.stderr.strip()


def find_git_entries(root, maxdepth):
    root = os.path.expanduser(root)
    found = []
    base = root.rstrip("/").count("/")
    for here, dirs, files in os.walk(root):
        if ".git" in dirs or ".git" in files:
            found.append(here)
        depth = here.rstrip("/").count("/") - base
        dirs[:] = [d for d in dirs if d != ".git" and d not in PRUNE_DIRS and depth < maxdepth]
    return [p for p in found if not any(s in p + "/" for s in SKIP_PARTS)]


def common_dir(path):
    rc, out, _ = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return os.path.realpath(out) if rc == 0 and out else None


def parse_worktrees(text):
    entries, cur = [], {}
    for line in text.splitlines() + [""]:
        if not line:
            if cur:
                entries.append(cur)
            cur = {}
            continue
        key, _, value = line.partition(" ")
        cur[key] = value if value else True
    return entries


def ls_remote_refs(path):

    rc, out, err = git(path, "ls-remote", "origin", timeout=60)
    if rc != 0:
        return None, err[:200]
    refs = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == "HEAD":
            continue
        if ref.endswith("^{}"):
            refs[ref[:-3]] = sha
        else:
            refs.setdefault(ref, sha)
    return refs, None


def present_commits(path, shas):

    if not shas:
        return set()
    rc, out, _ = git(path, "cat-file", "--batch-check=%(objectname) %(objecttype)", timeout=120,
                     input_text="".join(s + "\n" for s in shas))
    return {line.split()[0] for line in out.splitlines() if line.endswith(" commit")} if rc == 0 else set()


def commits_outside(path, head, shas):

    rc, out, _ = git(path, "rev-list", "--count", "--stdin", timeout=180,
                     input_text=head + "\n" + "".join("^" + s + "\n" for s in shas))
    return int(out) if rc == 0 and out.isdigit() else None


def containing_sha(path, head, shas):

    while len(shas) > 1:
        half = shas[:len(shas) // 2]
        shas = half if commits_outside(path, head, half) == 0 else shas[len(shas) // 2:]
    return shas[0] if shas else None


def ref_priority(ref, branch, upstream_branch, default_branch_name):
    named = [f"refs/heads/{b}" for b in (branch, upstream_branch, default_branch_name) if b]
    if ref in named:
        return (0, named.index(ref), ref)
    kind = 1 if ref.startswith("refs/heads/") else 2 if ref.startswith("refs/tags/") else 3
    return (kind, 0, ref)


def remote_reach(path, head, remote, present, branch, upstream_branch, default_branch_name):

    if remote is None:
        return {"unpushed_count": None, "remote_ref_containing": None, "remote_tips_absent": []}
    ordered = sorted(remote, key=lambda r: ref_priority(r, branch, upstream_branch, default_branch_name))
    known = []
    for ref in ordered:
        if remote[ref] in present and remote[ref] not in known:
            known.append(remote[ref])
    count = commits_outside(path, head, known)
    via = None
    if count == 0:
        sha = containing_sha(path, head, known)
        via = next(r for r in ordered if remote[r] == sha)
    absent = []
    if count != 0:
        for b in dict.fromkeys(x for x in (branch, upstream_branch) if x):
            sha = remote.get(f"refs/heads/{b}")
            if sha and sha != head and sha not in present:
                absent.append({"ref": f"refs/heads/{b}", "sha": sha})
    return {"unpushed_count": count, "remote_ref_containing": via, "remote_tips_absent": absent}


INVENTORY_LIMIT = 2000


def valid_ignored_path(path):
    return (isinstance(path, str) and path and path.strip()
            and not any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in path)
            and not {"", ".", ".."}.intersection(path.removesuffix("/").split("/")))


def complete_inventory(report):
    if not isinstance(report, dict):
        return False
    paths = report.get("ignored_all")
    count = report.get("ignored_count")
    return (report.get("ignored_ok") is True and report.get("ignored_truncated") is False
            and isinstance(paths, list) and type(count) is int and count == len(paths) <= INVENTORY_LIMIT
            and report.get("ignored_sample") == paths[:8] and all(map(valid_ignored_path, paths))
            and len(set(paths)) == count)


def inspected_files(root, directory):

    with os.scandir(directory) as entries:
        for item in entries:
            if item.is_symlink():
                raise ValueError("symlink in inspected folder")
            if item.is_dir(follow_symlinks=False):
                yield from inspected_files(root, item.path)
            else:
                yield os.path.relpath(item.path, root)


def expand_ignored(root, ignored, names, limit=EXPAND_LIMIT):

    out = []
    for entry in ignored:
        if not (entry.endswith("/") and os.path.basename(entry.rstrip("/")) in names):
            out.append(entry)
            continue
        directory = os.path.join(root, entry)
        if os.path.islink(directory):
            raise ValueError("symlink instead of inspected folder")
        files = []
        for path in inspected_files(root, directory):
            files.append(path)
            if len(files) > limit:
                break
        out += [entry] if not files or len(files) > limit else files
    return out


def ignored_inventory(path, expand):

    unknown = {"ignored_ok": False}
    rc, data, err = git(path, "status", "--porcelain=v1", "-z", "--ignored=traditional",
                        "--untracked-files=normal", "--ignore-submodules=none")


    if type(rc) is not int or rc != 0 or err != "" or not isinstance(data, str) or (data and not data.endswith("\0")):
        return unknown
    ignored = []
    for record in data.split("\0")[:-1]:
        if not record.startswith("!! ") or not valid_ignored_path(record[3:]):
            return unknown
        ignored.append(record[3:])
    try:
        listed = expand_ignored(path, ignored, expand)
    except (OSError, ValueError, RecursionError):
        return unknown
    if (not isinstance(listed, list) or len(listed) < len(ignored)
            or any(not valid_ignored_path(p) or (p.endswith("/") and os.path.basename(p[:-1]) in expand)
                   for p in listed)):
        return unknown

    report = dict(ignored_ok=True, ignored_count=len(listed), ignored_sample=listed[:8],
                  ignored_all=listed[:INVENTORY_LIMIT], ignored_truncated=len(listed) > INVENTORY_LIMIT)
    if not complete_inventory(report):
        report["ignored_ok"] = False
    return report


def default_branch(path):
    rc, out, _ = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if rc == 0 and out:
        return out
    for cand in ("origin/main", "origin/master", "origin/develop"):
        if git(path, "rev-parse", "--verify", "--quiet", cand)[0] == 0:
            return cand
    return None


def repo_facts(cdir, in_scope, expand=()):

    rc, out, err = git(cdir, "worktree", "list", "--porcelain")
    if rc != 0:
        return {"common_dir": cdir, "error": err[:300], "worktrees": []}
    entries = parse_worktrees(out)
    if not entries or entries[0].get("bare"):
        return {"common_dir": cdir, "bare": True, "worktrees": []}
    main = entries[0]["worktree"]
    _, origin, _ = git(main, "remote", "get-url", "origin")
    default = default_branch(main)
    remote, remote_err = ls_remote_refs(main) if origin else (None, "no origin remote")
    present = present_commits(main, sorted(set(remote.values()))) if remote else set()
    default_name = default.split("/", 1)[1] if default and default.startswith("origin/") else None
    worktrees = []
    for i, e in enumerate(entries):
        path = e["worktree"]
        branch = e.get("branch", "")
        branch = branch[len("refs/heads/"):] if isinstance(branch, str) and branch.startswith("refs/heads/") else None
        head = e.get("HEAD") if isinstance(e.get("HEAD"), str) else None
        exists = os.path.isdir(path)
        w = {
            "path": path,
            "is_main": i == 0,
            "branch": branch,
            "head": head,
            "detached": bool(e.get("detached")),
            "locked": e.get("locked") is not None,
            "lock_reason": e.get("locked") if isinstance(e.get("locked"), str) else None,
            "prunable": e.get("prunable") is not None,
            "exists": exists,
        }
        if exists:
            rc, st, err = git(path, "status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none")
            w["status_ok"] = rc == 0
            lines = [l for l in st.splitlines() if l.strip()] if rc == 0 else []
            w["dirty_count"] = len(lines) if rc == 0 else None
            w["dirty_sample"] = lines[:8] if rc == 0 else [err[:200]]
            w.update(ignored_inventory(path, expand))
        elif w["prunable"]:


            try:
                os.lstat(path)
            except FileNotFoundError:
                w.update(ignored_ok=True, ignored_count=0, ignored_sample=[], ignored_all=[], ignored_truncated=False)
            except OSError:
                pass
        if head:
            _, date, _ = git(main, "log", "-1", "--format=%cI", head)
            w["last_commit"] = date or None
            if default:
                rc, _, _ = git(main, "merge-base", "--is-ancestor", head, default)
                w["ancestor_of_default"] = {0: True, 1: False}.get(rc)
                rc, ahead, _ = git(main, "rev-list", "--count", f"{default}..{head}")
                w["ahead_of_default"] = int(ahead) if rc == 0 and ahead.isdigit() else None
        upstream_branch = None
        if branch:
            _, up, _ = git(main, "for-each-ref", "--format=%(upstream)|%(upstream:remotename)", f"refs/heads/{branch}")
            upstream, _, remote_name = up.partition("|")
            w["upstream"] = upstream or None
            w["upstream_ahead"] = w["upstream_behind"] = None
            if upstream and head:
                rc, lr, _ = git(main, "rev-list", "--left-right", "--count", f"{upstream}...{head}")
                parts = lr.split() if rc == 0 else []
                if len(parts) == 2 and all(x.isdigit() for x in parts):
                    w["upstream_behind"], w["upstream_ahead"] = int(parts[0]), int(parts[1])
            w["upstream_remote_sha"] = None
            w["upstream_checked"] = "none"
            if upstream:
                remote_branch = upstream.split("/", 3)[3] if upstream.startswith("refs/remotes/") and upstream.count("/") >= 3 else None
                if remote_name == "origin" and remote is not None and remote_branch:
                    upstream_branch = remote_branch
                    w["upstream_remote_sha"] = remote.get(f"refs/heads/{remote_branch}")
                    w["upstream_checked"] = "ls-remote"
                else:
                    rc, sha, _ = git(main, "rev-parse", "--verify", "--quiet", upstream)
                    w["upstream_remote_sha"] = sha if rc == 0 else None
                    w["upstream_checked"] = "local-ref"
        if head:
            w.update(remote_reach(main, head, remote, present, branch, upstream_branch, default_name))
        worktrees.append(w)
    return {
        "common_dir": cdir,
        "main": main,
        "origin": origin or None,
        "default": default,
        "ls_remote_error": remote_err,
        "remote_refs": None if remote is None else len(remote),
        "remote_refs_present": len(present),
        "in_scope": in_scope,
        "worktrees": worktrees,
    }


def last_message_claude(path):
    final = None
    for line in tail_lines(path):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") != "assistant" or d.get("isSidechain"):
            continue
        content = (d.get("message") or {}).get("content")
        texts = [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
        if texts and any(t.strip() for t in texts):
            final = "\n".join(texts)
    return final


def last_message_codex(path):
    final = None
    for line in tail_lines(path):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        p = d.get("payload") or {}
        if d.get("type") == "response_item" and p.get("type") == "message" and p.get("role") == "assistant":
            texts = [c.get("text", "") for c in p.get("content") or [] if c.get("type") == "output_text"]
            if any(t.strip() for t in texts):
                final = "\n".join(texts)
        elif d.get("type") == "event_msg" and p.get("type") == "task_complete" and p.get("last_agent_message"):
            final = p["last_agent_message"]
    return final


def tail_lines(path):
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if size > TAIL_BYTES:
            fh.seek(size - TAIL_BYTES)
            fh.readline()
        data = fh.read()
    return data.decode("utf-8", "replace").splitlines()


def provider_homes(kind, config_dir):
    if config_dir:
        return [config_dir]
    home = os.path.expanduser("~")
    sub = "claude" if kind == "claude" else "codex"
    homes = [os.path.join(home, ".claude" if kind == "claude" else ".codex")]
    homes += sorted(glob.glob(os.path.join(home, ".config/ai-accounts/accounts/*", sub)))
    return homes


def transcript(req):
    kind, session = req["kind"], req["session"]
    if not session:
        return {"key": req["key"], "path": None, "final": None, "error": "no agent.session label"}
    paths = []
    for home in provider_homes(kind, req.get("config_dir")):
        if kind == "claude":
            paths += glob.glob(os.path.join(home, "projects", "*", f"{session}.jsonl"))
        else:
            paths += glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"rollout-*-{session}.jsonl"))
            paths += glob.glob(os.path.join(home, "archived_sessions", f"rollout-*-{session}.jsonl"))
    if not paths:
        return {"key": req["key"], "path": None, "final": None, "error": "transcript not found"}
    path = max(paths, key=os.path.getmtime)
    try:
        final = last_message_claude(path) if kind == "claude" else last_message_codex(path)
    except OSError as exc:
        return {"key": req["key"], "path": path, "final": None, "error": str(exc)}
    return {"key": req["key"], "path": path, "final": final[:MESSAGE_LIMIT] if final else None,
            "final_len": len(final or ""), "final_tail": (final or "")[-3000:], "error": None}


def process_cwds():

    me, out = os.getpid(), []
    if os.path.isdir("/proc/self"):
        uid = os.getuid()
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == me:
                continue
            try:
                if os.stat(f"/proc/{pid}").st_uid != uid:
                    continue
                cwd = os.readlink(f"/proc/{pid}/cwd")
                with open(f"/proc/{pid}/comm") as fh:
                    comm = fh.read().strip()
            except OSError:
                continue
            out.append((int(pid), comm, cwd))
        return out
    try:
        r = subprocess.run(["lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpcn"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    pid = comm = None
    for line in r.stdout.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            pid, comm = int(value), None
        elif tag == "c":
            comm = value
        elif tag == "n" and pid and pid != me:
            out.append((pid, comm, value))
    return out


ASK_PRUNE = {"worktrees", "repo", "node_modules"}


def open_asks(roots, maxdepth=6):

    found = []
    for root in roots:
        root = os.path.expanduser(root)
        base = root.rstrip("/").count("/")
        for here, dirs, _files in os.walk(root):
            depth = here.rstrip("/").count("/") - base
            if "ASKS" in dirs:
                for path in sorted(glob.glob(os.path.join(here, "ASKS", "*.json"))):
                    try:
                        with open(path, encoding="utf-8") as f:
                            ask = json.load(f)
                    except (OSError, ValueError) as exc:
                        ask = {"state": "unreadable", "error": str(exc)}
                    if isinstance(ask, dict):
                        ask["desk_path"] = here
                        found.append(ask)
            dirs[:] = [d for d in dirs if d not in ASK_PRUNE and d != "ASKS" and not d.startswith(".")
                       and depth < maxdepth]
    return found


OPEN_SECTIONS = ("Now", "Waiting on owner", "Open questions", "Next")


def open_sections(desk):

    try:
        with open(os.path.join(desk, "STATUS.md"), encoding="utf-8") as f:
            lines, keep = [], False
            for line in f:
                if line.startswith("## "):
                    keep = line[3:].strip() in OPEN_SECTIONS
                elif keep:
                    lines.append(line)
        return "".join(lines)
    except (OSError, UnicodeDecodeError):
        return None


def open_status(roots, paths=(), maxdepth=6):

    found = {}
    for root in roots:
        root = os.path.expanduser(root)
        base = root.rstrip("/").count("/")
        for here, dirs, files in os.walk(root):
            depth = here.rstrip("/").count("/") - base
            if "DESK.md" in files:
                found[here] = open_sections(here)
            dirs[:] = [d for d in dirs if d not in ASK_PRUNE and d != "ASKS" and not d.startswith(".")
                       and depth < maxdepth]
    for path in paths:
        here = os.path.abspath(os.path.expanduser(path))
        while True:
            if os.path.isfile(os.path.join(here, "DESK.md")):
                if here not in found:
                    found[here] = open_sections(here)
                break
            up = os.path.dirname(here)
            if up == here:
                break
            here = up
    return found


def desk_services(roots, maxdepth=6):

    found = {}
    for root in roots:
        root = os.path.expanduser(root)
        base = root.rstrip("/").count("/")
        for here, dirs, files in os.walk(root):
            depth = here.rstrip("/").count("/") - base
            if "DESK.md" in files and "STATUS.md" in files:
                try:
                    with open(os.path.join(here, "DESK.md"), encoding="utf-8") as f:
                        lines, keep = [], False
                        for line in f:
                            if line.startswith("## "):
                                keep = line[3:].strip().lower() == "services"
                            elif keep:
                                lines.append(line)
                    found[here] = "".join(lines)
                except OSError:
                    pass
            dirs[:] = [d for d in dirs if d not in ASK_PRUNE and d != "ASKS" and not d.startswith(".")
                       and depth < maxdepth]
    return found


def main(request):
    if "inventory_path" in request:
        print(json.dumps(ignored_inventory(request["inventory_path"], request["expand_ignored"])))
        return
    roots = request.get("roots", [])
    seen, repos = {}, []
    for root in roots:
        for entry in find_git_entries(root["path"], root.get("maxdepth", 3)):
            cdir = common_dir(entry)
            if cdir and cdir not in seen:
                seen[cdir] = True
    extra = {}
    for path in request.get("extra_paths", []):
        if os.path.isdir(path):
            cdir = common_dir(path)
            if cdir and cdir not in seen:
                extra[cdir] = True
    expand = request.get("expand_ignored", [])
    for cdir in seen:
        repos.append(repo_facts(cdir, True, expand))
    for cdir in extra:
        repos.append(repo_facts(cdir, False, expand))
    existing = {p: os.path.isdir(p) for p in request.get("extra_paths", [])}
    out = {
        "repos": repos,
        "paths_exist": existing,
        "processes": process_cwds() if request.get("processes") else [],
        "transcripts": [transcript(t) for t in request.get("transcripts", [])],
    }
    if "desk_roots" in request:
        out["asks"] = open_asks(request["desk_roots"])
        out["desks"] = open_status(request["desk_roots"], request.get("desk_paths") or request.get("extra_paths") or [])
        out["services"] = desk_services(request["desk_roots"])
    print(json.dumps(out))


if __name__ == "__main__":
    import sys
    main(json.loads(sys.argv[1]) if len(sys.argv) > 1 else {})
