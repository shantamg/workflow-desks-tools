#!/usr/bin/env python3
'sweep'
import argparse
import concurrent.futures as futures
import datetime as dt
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent



_host_spec = importlib.util.spec_from_file_location("sweep_gather_host", HERE / "gather_host.py")
_host = importlib.util.module_from_spec(_host_spec)
_host_spec.loader.exec_module(_host)

MACHINES = []
HQ = ""
LOCAL = ""
DEFAULT_GIT_ROOTS = [{"path": "~", "maxdepth": 4}]
AGENT_APPS = {"claude-code", "codex"}
QUIET_STATES = {"done", "idle"}
TELEGRAM_HUB = ""
HUB_PEERS = {}
GIT_ROOTS = {}
FINAL_MESSAGE_CHARS = 1500

DESK_ROOTS = ["~/desks"]


HOME_JUDGED = {"mac": "the Mac"}

CONFIG_PATH = "~/.config/sweep/config.json"
CONFIG_DEFAULTS = {"apply_enabled": False, "clear_idle_days": 3, "digest_dir": "~/desks/hq/data/digest"}








WAITING_PATTERNS = [
    ("await", r"\bawait(?:s|ing)?\b", True),
    ("approve", r"\bapprov(?:e|al)\b", True),
    ("waiting on you", r"\bwaiting (?:on|for) (?:you|your|the owner|owner)\b", True),
    ("waiting for", r"\b(?:still )?waiting (?:on|for)\b", True),
    ("tell me", r"\btell me (?:to|if|whether|which|when)\b", False),
    ("your call", r"\byour (?:call|decision|go-ahead|go ahead|sign-off|signoff|ok|okay|answer|input|choice|review)\b", True),
    ("need you", r"\bneeds? (?:you|your)\b", True),
    ("want me to", r"\b(?:want|like) me to\b", False),
    ("should I", r"\bshould I\b", False),
    ("shall I", r"\bshall I\b", False),
    ("let me know", r"\blet me know\b", False),
    ("confirm", r"\bconfirm\b", False),
    ("blocked on you", r"\bblocked on (?:you|your|the owner|owner)\b", True),
    ("pending your", r"\bpending (?:your|owner)\b", True),
    ("which do you", r"\b(?:which|what) (?:do|would) you\b", False),
    ("up to you", r"\bup to you\b", False),

    ("until owner says", r"\buntil (?!t\d+[a-z]*\b)\w+ (?:says|approves|decides|confirms|answers)\b", True),
    ("unmerged", r"\b(?:stays?|left|remains?|is) unmerged\b", True),

    ("unpushed", r"\b(?:unpushed|not (?:yet )?pushed)\b", True),
]
_COMPILED = [(name, re.compile(rx, re.IGNORECASE), settles) for name, rx, settles in WAITING_PATTERNS]
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_PR_URL = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)\S*")
_URL = re.compile(r"https?://\S+")
_CLAUSE = re.compile(r"\n|;|(?<=[.!?])\s+")
_PR_FULL = re.compile(r"(?<![\w/.-])([A-Za-z0-9][\w.-]*/[\w.-]+)#(\d+)\b")
_PR_BARE = re.compile(r"(?<![\w/#])#(\d+)\b")
_PRONOUN = re.compile(r"^\W*(?:it|its|it's|this|that|they)\b", re.IGNORECASE)
PR_DONE = {"MERGED", "CLOSED"}


def _clean(text):
    return _URL.sub(" ", _PR_URL.sub(r" \1#\2 ", _CODE.sub(" ", text)))


def ambiguous_numbers(clean, repo):

    return {m.group(2) for m in _PR_FULL.finditer(clean) if m.group(1) != repo}


def pr_refs(clause, repo, ambiguous=frozenset()):

    refs = {f"{m.group(1)}#{m.group(2)}" for m in _PR_FULL.finditer(clause)}
    rest = _PR_FULL.sub(" ", clause)
    refs |= {f"{'?' if not repo or m.group(1) in ambiguous else repo}#{m.group(1)}" for m in _PR_BARE.finditer(rest)}
    return refs


def clause_refs(clauses, repo, ambiguous=frozenset()):

    out, prev = [], set()
    for clause in clauses:
        refs = pr_refs(clause, repo, ambiguous)
        if not refs and _PRONOUN.match(clause):
            refs = prev
        out.append(refs)
        prev = refs
    return out


def pr_settled(refs, pr_states):
    return bool(refs) and all((pr_states or {}).get(r) in PR_DONE for r in refs), sorted(refs)


def waiting_scan(text, repo=None, pr_states=None):

    if not text:
        return [], []
    clean = _clean(text)
    clauses = [c for c in _CLAUSE.split(clean) if c.strip()]
    refs_of = clause_refs(clauses, repo, ambiguous_numbers(clean, repo))
    hits, settled = [], []
    for name, rx, settles in _COMPILED:
        for clause, crefs in zip(clauses, refs_of):
            m = rx.search(clause)
            if not m:
                continue
            done, refs = pr_settled(crefs, pr_states) if settles else (False, [])
            if done:
                settled.append((name, m.group(0), refs))
                continue
            hits.append((name, m.group(0)))
            break
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    if paragraphs and "?" in paragraphs[-1]:
        last = paragraphs[-1]
        i = last.index("?")
        hits.append(("question mark in last paragraph", last[max(0, i - 60): i + 1].strip()))
    return hits, settled


def settled_pr_refs_wanted(text, repo):

    if not text:
        return set()
    wanted, clean = set(), _clean(text)
    clauses = [c for c in _CLAUSE.split(clean) if c.strip()]
    for clause, refs in zip(clauses, clause_refs(clauses, repo, ambiguous_numbers(clean, repo))):
        if any(settles and rx.search(clause) for _, rx, settles in _COMPILED):
            wanted |= {r for r in refs if not r.startswith("?#")}
    return wanted





def local_machine_name(env=None, config_home=None):

    env = os.environ if env is None else env
    base = Path(config_home or env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        configured = (base / "desk" / "machine").read_text().strip()
    except OSError:
        configured = ""
    return env.get("DESK_MACHINE") or configured or socket.gethostname().split(".")[0]


def split_fleet(local, peers):

    fleet = MACHINES + ([local] if local not in MACHINES else [])
    if peers is None:
        return fleet, []
    connected = {p.get("name") for p in peers if p.get("state") == "connected"}
    reachable = [m for m in fleet if m == local or m in connected]
    return reachable, [m for m in fleet if m not in reachable]





def qualify(address, default_machine=None):

    if not address:
        return None
    return address if "/" in address else f"{default_machine or LOCAL}/{address}"


def short(qid):
    return qid.split("/", 1)[1]


def machine_of(qid):
    return qid.split("/", 1)[0]


def hc_address(qid):

    m, a = qid.split("/", 1)
    return a if m == LOCAL else qid


def inside(path, root):
    if not path or not root:
        return False
    root = root.rstrip("/")
    return path == root or path.startswith(root + "/")


def fail(check_id, why, **evidence):
    return {"id": check_id, "why": why, **({"evidence": evidence} if evidence else {})}


def label_name(t):

    space = t.get("space") or "?"
    name = t.get("name") or t.get("tab") or "(unnamed)"
    return f"{space} / {name} ({machine_of(t['id'])} {short(t['id'])})"






def check_w1_not_main(w, ctx):
    if w["is_main"]:
        return fail("W1", "It is the repository's main checkout.")


def check_w2_clean(w, ctx):
    if not w.get("exists"):
        return None
    if not w.get("status_ok", True) or w.get("dirty_count") is None:
        return fail("W2", "git status failed, so cleanliness is unknown.", sample=w.get("dirty_sample"))
    if w["dirty_count"]:
        return fail("W2", f"{w['dirty_count']} modified, staged or untracked file(s).", sample=w.get("dirty_sample"))


def tip_is_safe(w):

    head = w.get("head")
    if not head:
        return False, "no HEAD commit"
    if w.get("ancestor_of_default"):
        return True, "tip is an ancestor of the default remote branch"
    if w.get("remote_ref_containing"):
        return True, f"tip is reachable from remote ref {w['remote_ref_containing']}"
    gh = w.get("github_contains")
    if gh:
        return True, f"GitHub shows remote {gh['ref']} ({gh['sha'][:8]}) contains the tip"
    for pr in w.get("prs_by_sha", []):
        if pr.get("state") == "MERGED":
            return True, f"PR #{pr['number']} with this head sha is merged"
    ahead, behind = w.get("upstream_ahead"), w.get("upstream_behind")
    if ahead == 0 and behind:


        return True, f"tip is 0 ahead, {behind} behind its upstream {w.get('upstream')} (nothing unpushed)"
    return False, None


def check_w3_no_unique_commits(w, ctx):
    safe, _ = tip_is_safe(w)
    if safe:
        return None
    n = w.get("unpushed_count")
    if n is None:
        why = ("Remote refs could not be read (no origin, or ls-remote failed), so the tip cannot be shown "
               "to exist on the remote.")
    else:
        why = f"{n} commit(s) on the tip are on no remote ref."
        absent = w.get("remote_tips_absent") or []
        if absent:
            why += (" Remote " + ", ".join(a["ref"] for a in absent) + " points to a commit not in the local "
                    "object store, and GitHub did not show it contains the tip.")
    return fail("W3", why, head=w.get("head"), upstream=w.get("upstream"), unpushed_count=n,
                remote_tips_absent=w.get("remote_tips_absent"), ahead_of_default=w.get("ahead_of_default"))


def check_w4_no_open_pr(w, ctx):
    open_prs = [p for p in w.get("prs_by_branch", []) if p.get("state") == "OPEN"]
    if open_prs:
        return fail("W4", "Open PR on this branch: " + ", ".join(f"#{p['number']}" for p in open_prs) + ".",
                    prs=[p.get("url") for p in open_prs])
    if w.get("prs_unknown"):
        return fail("W4", "PR state could not be read from GitHub, so an open PR cannot be ruled out.")


def check_w5_no_live_terminal(w, ctx):
    users = []
    for who, cwd in ctx.get("live_cwds", {}).get(w["machine"], []):
        if inside(cwd, w["path"]) and who not in users:
            users.append(who)
    if users:
        shown = ", ".join(users[:4]) + (f" and {len(users) - 4} more" if len(users) > 4 else "")
        return fail("W5", f"Something live works inside it: {shown}.", users=users)
    if w["machine"] in ctx.get("processes_unknown", ()):
        return fail("W5", "Process working folders on this machine could not be read.")


def check_w6_not_locked(w, ctx):
    if w.get("locked"):
        return fail("W6", "The worktree is locked" + (f" ({w['lock_reason']})." if w.get("lock_reason") else "."))






def _named(name):
    return rf"(?:^|/){name}/?$"


REBUILDABLE_IGNORED = [

    (_named("node_modules"), "npm / pnpm / yarn install"),
    (_named("dist"), "the package's build script"),
    (_named("build"), "the package's build script"),
    (_named("out"), "next build / tsc outDir builds"),
    (_named("coverage"), "test runs with coverage"),
    (_named("target"), "cargo / maven builds"),
    (_named("tmp"), "dev servers and test runs write scratch files here (kept from the first version; not inspected)"),
    (_named(r"\.turbo"), "turbo's task cache"),
    (_named(r"\.next"), "next build / next dev"),
    (_named(r"\.expo"), "expo start"),
    (_named(r"\.cache"), "tool caches"),
    (_named(r"\.parcel-cache"), "parcel builds"),
    (_named("__pycache__"), "python imports"),
    (_named(r"\.pytest_cache"), "pytest"),
    (_named(r"\.mypy_cache"), "mypy"),
    (_named(r"\.ruff_cache"), "ruff"),
    (_named(r"\.venv"), "python -m venv + pip install"),
    (_named("venv"), "python -m venv + pip install"),
    (_named("playwright-report"), "playwright test runs"),
    (_named("test-results"), "playwright test runs"),
    (_named(r"\.gradle"), "gradle builds"),
    (_named("Pods"), "pod install"),
    (_named(r"\.DS_Store"), "macOS Finder"),
    (_named(r"\.eslintcache"), "eslint --cache"),
    (r"\.pyc$", "python imports"),
    (r"\.log$", "the next run of the app or test that logs there"),
    (r"\.tsbuildinfo$", "tsc --incremental"),
    (r"(?:^|/)backend/generated/$", "prisma generate (planner: schema output ../generated/prisma; backend prebuild runs it)"),
    (r"(?:^|/)packages/prisma/generated/$", "prisma generate (Sample demo-catalog/packages/prisma, output ../generated/prisma; db:generate)"),
    (r"(?:^|/)src/plateCounter/generated/$", "planner frontend predev/prebuild: scripts/prepare-plate-runtime.mjs gzips onnxruntime-web's wasm"),
    (r"(?:^|/)expo-env\.d\.ts$", "expo start writes this one-line type reference"),
    (r"(?:^|/)\.vercel/(?:project\.json|README\.txt)$", "vercel link (project and team ids only)"),
    (r"(?:^|/)\.vercel/output/", "vercel build"),
    (r"(?:^|/)\.terraform/(?:providers|modules)/", "terraform init (provider binaries and module sources)"),
    (r"(?:^|/)\.terraform/[^/]+\.zip$", "archive_file data sources, rebuilt on the next terraform plan"),
    (r"(?:^|/)\.clerk/\.tmp/(?:keyless\.json|README\.md)$",
     "@clerk/nextjs keyless mode on next dev (keys of a throwaway unclaimed dev instance; a new one is made)"),
]
INSPECT_IGNORED_DIRS = [".vercel", ".terraform", ".clerk"]

NEVER_REBUILDABLE = [

    (r"(?:^|/)\.env[^/]*/?$", ".env files hold secrets and local settings"),
    (r"\.tfstate", "Terraform state"),
    (r"(?:^|/)backend\.hcl$", "Terraform backend settings"),
    (r"(?:^|/)\.claude/settings\.local\.json$", "local Claude Code permissions"),
    (r"(?:^|/)(?:local-artifacts|eval-data)(?:/|$)", "eval and local artifact data"),
]
_REBUILDABLE = [re.compile(rx) for rx, _ in REBUILDABLE_IGNORED]
_NEVER = [re.compile(rx) for rx, _ in NEVER_REBUILDABLE]


def rebuildable(path):
    return not any(rx.search(path) for rx in _NEVER) and any(rx.search(path) for rx in _REBUILDABLE)


def check_w7_only_rebuildable_ignored(w, ctx):
    if not _host.complete_inventory(w):
        return fail("W7", "Ignored inventory failed, was incomplete or could not be verified. Keep for retry.")
    other = [p for p in w["ignored_all"] if not rebuildable(p)]
    if other:
        return fail("W7", f"Ignored files that are not rebuildable output would be deleted: {', '.join(other[:5])}"
                          + (f" (+{len(other) - 5} more)." if len(other) > 5 else "."))
    return None


WORKTREE_CHECKS = [check_w7_only_rebuildable_ignored, check_w1_not_main, check_w2_clean, check_w3_no_unique_commits,
                   check_w4_no_open_pr, check_w5_no_live_terminal, check_w6_not_locked]


def judge_worktree(w, ctx):
    reasons = [r for r in (c(w, ctx) for c in WORKTREE_CHECKS) if r]
    return {
        "target": w["path"],
        "machine": w["machine"],
        "kind": "keep" if reasons else "close",
        "reasons": reasons,
        "evidence": {k: w.get(k) for k in ("repo", "branch", "head", "last_commit", "prunable", "exists",
                                           "ignored_ok", "ignored_truncated", "ignored_count", "ignored_sample",
                                           "ignored_all", "upstream", "ancestor_of_default",
                                           "unpushed_count", "remote_ref_containing", "github_contains")},
    }







def check_t0_judged_here(t, ctx):
    if t["machine"] in ctx.get("judged_elsewhere", ()):
        return fail("T0", f"Judged on {HOME_JUDGED.get(t['machine'], t['machine'])} by its own scheduled report, "
                          f"not from {LOCAL}.")


def check_t1_agent(t, ctx):
    if t.get("app") not in AGENT_APPS:
        return fail("T1", f"Not an agent terminal (runs {t.get('app') or 'unknown'}); never auto-closed.")


def check_t2_quiet_state(t, ctx):
    if t.get("state") not in QUIET_STATES:
        return fail("T2", f"Status is {t.get('state') or 'missing'}, not done or idle.")


def check_t3_quiet_long(t, ctx):
    ms = t.get("status_ms")
    if not ms:
        return fail("T3", "No status time recorded.")
    hours = (ctx["now_ms"] - ms) / 3_600_000
    if hours < ctx["quiet_hours"]:
        return fail("T3", f"Last status change {hours:.1f} h ago, under {ctx['quiet_hours']} h.")


def check_t4_not_protected(t, ctx):
    if (t.get("labels") or {}).get("verify.attempt"):
        return fail("T4", "Pinned verifier attempt; desk handles verdict receipt and closure.")
    why = ctx.get("protected", {}).get(t["id"])
    if why:
        return fail("T4", why)


def t5_scan(t):

    out = {}
    for src, key in (("status", "msg"), ("final message", "final")):
        out[src] = waiting_scan(t.get(key), t.get("repo"), t.get("pr_states"))
    return out


def t5_ignored(t):

    states = t.get("pr_states") or {}
    return [f"{src}: {name}: \"{phrase}\" (" + ", ".join(f"{r} {states.get(r)}" for r in refs) + ")"
            for src, (_, settled) in t5_scan(t).items() for name, phrase, refs in settled]


def iso_ms(text):
    try:
        return int(dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def awaited_state(on, created, ctx):

    a = (ctx.get("terminals") or {}).get(on)
    if a is None:
        if machine_of(on) in ctx.get("unreachable", ()):
            return f"unknown ({machine_of(on)} unreachable)", False
        return "gone (no live terminal)", True
    if created and a.get("created_ms") and str(a["created_ms"]) != str(created):
        return "gone (its id now belongs to a newer terminal)", True
    state = a.get("state") or "unknown"
    name = label_name(a)
    if state in QUIET_STATES:
        quiet = f" for {(ctx['now_ms'] - a['status_ms']) / 3_600_000:.1f} h" if a.get("status_ms") else ""
        return f"{state}{quiet}: {name}", True
    return f"{state}: {name}", False


def waiting_on(t, ctx):

    labels = t.get("labels") or {}
    on = (labels.get("waiting-on") or "").strip()
    if not on:
        return None
    on = qualify(on, t["machine"])
    since = labels.get("waiting-since") or "?"
    since_ms = iso_ms(since)
    state, flagged = awaited_state(on, labels.get("waiting-on-created-ms"), ctx)
    return {"on": on, "for": labels.get("waiting-for") or "?", "since": since,
            "hours": (ctx["now_ms"] - since_ms) / 3_600_000 if since_ms else None,
            "awaited": state, "flagged": flagged}


def check_t5_no_question(t, ctx):
    w = waiting_on(t, ctx)
    if w:
        age = f" ({w['hours']:.1f} h)" if w["hours"] is not None else ""
        flag = "; **FLAG: nobody will answer, the awaited session is " + w["awaited"].split(":")[0] + "**" \
            if w["flagged"] else ""
        return fail("T5", f"Waiting on {w['on']} for \"{w['for']}\" since {w['since']}{age}; "
                          f"awaited session: {w['awaited']}{flag}.", waiting_on=w)
    scan = t5_scan(t)
    hits = [(src, n, p) for src, (h, _) in scan.items() for n, p in h]
    if hits:
        src, name, phrase = hits[0]
        more = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
        return fail("T5", f"Possible question for the owner in its {src}: \"{phrase}\" [{name}]{more}.",
                    matches=[f"{s}: {n}: {p}" for s, n, p in hits])


def check_t6_descendants(t, ctx):
    blocking = []
    for child in ctx.get("children", {}).get(t["id"], []):
        c = ctx["terminals"].get(child)
        if c is None:
            continue
        if c.get("app") not in AGENT_APPS:
            blocking.append(f"{label_name(c)} is a running {c.get('app') or 'process'}")
            continue
        v = ctx["verdict_of"](child)
        if v["kind"] != "close":
            blocking.append(f"{label_name(c)} stays ({', '.join(r['id'] for r in v['reasons'])})")
    if blocking:
        return fail("T6", "Child still running: " + "; ".join(blocking) + ".", children=blocking)


def check_t7_work_safe(t, ctx):
    if t["machine"] in ctx.get("unreachable", ()):
        return fail("T7", f"{t['machine']} is unreachable from {LOCAL}, so its worktrees could not be read.")
    cwd = t.get("cwd_now") or t.get("cwd")
    w = ctx["worktree_at"](t["machine"], cwd)
    if w is None or w["is_main"]:
        return None
    problems = [r for r in (check_w2_clean(w, ctx), check_w3_no_unique_commits(w, ctx), check_w4_no_open_pr(w, ctx)) if r]
    if problems:
        return fail("T7", f"Its worktree {w['path']} is not safe: " + " ".join(f"{p['id']}: {p['why']}" for p in problems),
                    worktree=w["path"], branch=w.get("branch"))


def check_t8_no_pending_button(t, ctx):
    if not ctx.get("telegram_ok"):
        return None
    asks = t.get("telegram_asks") or []
    if asks:
        return fail("T8", f"Telegram button question still unanswered: {asks[0]}.", asks=asks)


def needs_owner_keys(t):

    value = (t.get("labels") or {}).get("needs-owner") or ""
    return [k.strip() for k in value.split(",") if k.strip()]


def check_t9_no_open_ask(t, ctx):

    if (t.get("labels") or {}).get("needs-owner-hosts"):
        why = ctx.get("routed_ask_holds", {}).get(t["id"], "record check unavailable")
        if why is not None:
            return fail("T9", f"Cross-desk ask holds this session: {why}.")
    keys = needs_owner_keys(t)
    asks = t.get("open_asks") or []
    if keys or asks:
        parts = []
        if keys:
            parts.append(f"labelled needs-owner={','.join(keys)}")
        if asks:
            parts.append("open ask " + ", ".join(f"`{a['key']}` in {a['desk']}" for a in asks))
        return fail("T9", "Waiting on the owner: " + "; ".join(parts) + ".",
                    needs_owner=keys, asks=[f"{a['machine']}:{a['desk']}/ASKS/{a['key']}.json" for a in asks])
    if t["machine"] in (ctx.get("asks_unknown") or ()):
        return fail("T9", f"Open asks unknown: the desks' ASKS on {t['machine']} were unreadable.")


def asks_by_terminal(found):

    out = {}
    for machine, asks in found.items():
        for a in asks or []:
            if not isinstance(a, dict) or a.get("state") != "open":
                continue
            by = a.get("asked_by") or {}
            if not isinstance(by, dict) or not by.get("machine") or not by.get("terminal"):
                continue
            if by["machine"] != machine and a.get("cross_desk") is not True:
                continue
            out.setdefault(f"{by['machine']}/{by['terminal']}", []).append(
                {"key": a.get("key") or "?", "desk": a.get("desk_path") or a.get("desk") or "?", "machine": machine})
    return out


TERMINAL_CHECKS = [check_t0_judged_here, check_t1_agent, check_t2_quiet_state, check_t3_quiet_long, check_t4_not_protected,
                   check_t5_no_question, check_t6_descendants, check_t7_work_safe, check_t8_no_pending_button,
                   check_t9_no_open_ask]








def check_c2_quiet_days(t, ctx):
    days = ctx["clear_days"]
    if t.get("state") not in QUIET_STATES:
        return fail("C2", f"Status is {t.get('state') or 'missing'}, not done or idle.")
    ms = t.get("status_ms")
    if not ms:
        return fail("C2", "No status time recorded.")
    quiet = (ctx["now_ms"] - ms) / 86_400_000
    if quiet < days:
        return fail("C2", f"Quiet {quiet:.1f} d, under {days:g} d.")


def check_c3_not_lead(t, ctx):
    if (t.get("labels") or {}).get("role") == "lead":
        return fail("C3", "A desk lead (label role=lead).")






STANDING_AGE_H, STANDING_IDLE_H = 24, 12
SHELL_AGE_H = 72
HQ_DESK = "hq"
FLAGGED = ("no-role", "standing", "shell")


def live_leads(ctx):
    return sorted((x for x in (ctx.get("terminals") or {}).values()
                   if (x.get("labels") or {}).get("role") == "lead" and (x.get("labels") or {}).get("desk")
                   and (x.get("labels") or {}).get("lead_proof") != "retired"
                   and x["machine"] not in ctx.get("judged_elsewhere", ())), key=lambda x: x["id"])


def owner_desk(t, ctx):

    def desk(x):
        return ((x.get("labels") or {}).get("desk") or "").rstrip("/")

    leads = live_leads(ctx)
    own, _text = desk_of(t, ctx)
    if own:
        own = own.rstrip("/")
        mine = [x for x in leads if x["machine"] == t["machine"] and inside(own, desk(x))]
        lead = max(mine, key=lambda x: len(desk(x))) if mine else None
        return {"desk": own, "desk_machine": t["machine"], "to": lead["id"] if lead else None,
                "how": "label" if desk(t) else "folder"}
    space = (t.get("space") or "").strip()
    near = [x for x in leads if x["machine"] == t["machine"] and space and (x.get("space") or "").strip() == space]
    if near:
        lead = min(near, key=lambda x: (os.path.basename(desk(x)).lower() != space.lower(), len(desk(x)), x["id"]))
        return {"desk": desk(lead), "desk_machine": lead["machine"], "to": lead["id"], "how": "space"}
    hq = [x for x in leads if os.path.basename(desk(x)) == HQ_DESK]
    if hq:
        lead = min(hq, key=lambda x: (x["machine"] != t["machine"], x["id"]))
        return {"desk": desk(lead), "desk_machine": lead["machine"], "to": lead["id"], "how": "hq"}
    return {"desk": None, "desk_machine": None, "to": None, "how": "none"}


def listed_service(text, names):

    return any(re.search(rf"(?<![\w/.-]){re.escape(n)}(?![\w-])", text or "") for n in names if n and len(n) > 1)


def old_shell(t, ctx):

    if not t.get("created_ms"):
        return None
    age = (ctx["now_ms"] - t["created_ms"]) / 3_600_000
    if age <= SHELL_AGE_H:
        return None
    owner = owner_desk(t, ctx)
    text = ""
    if owner["desk"]:
        text = ((ctx.get("desk_services") or {}).get(owner["desk_machine"]) or {}).get(owner["desk"])
        if text is None:
            return None
    if listed_service(text, [t.get("name"), t.get("tab"), t["id"]]):
        return None
    return {"reason": "shell", "age_h": age, "idle_h": age, "role": None, "item": None, **owner,
            "fix": f"close it (run `desk close {short(t['id'])}` on {t['machine']}), or list it under "
                   "`## Services` in that desk's DESK.md by its name if it is meant to stay"}


def desk_of(t, ctx):

    status = (ctx.get("desk_status") or {}).get(t["machine"])
    desk = (t.get("labels") or {}).get("desk")
    for folder in (t.get("cwd_now"), t.get("cwd")):
        if not desk and status and folder:
            desk = max((d for d in status if inside(folder, d)), key=len, default=None)
    if status is None:
        return desk, None
    return desk, status.get(desk) if desk else ""


def standing(t, ctx):

    labels = t.get("labels") or {}
    role = labels.get("role")
    now = ctx["now_ms"]
    if role == "lead":
        return None
    if role == "owner":
        return {"reason": "owner"}
    if not t.get("kind"):
        return old_shell(t, ctx) or {"reason": "not-agent"}
    if not t.get("created_ms"):
        return None
    w = waiting_on(t, ctx)
    if w and not w["awaited"].startswith(("gone", "unknown")):
        return None
    age = (now - t["created_ms"]) / 3_600_000
    idle = (now - t["status_ms"]) / 3_600_000 if t.get("status_ms") else age
    if age <= STANDING_AGE_H:
        return None
    desk, text = desk_of(t, ctx)
    item = labels.get("item")
    close = f"run `desk close {short(t['id'])}` on {t['machine']}"
    found = {"age_h": age, "idle_h": idle, "desk": desk, "role": role, "item": item}
    if role and text is None and idle > STANDING_IDLE_H and t.get("state") != "working":
        return {"reason": "unread", "desk": desk}
    named = re.search(rf"(?<![\w/.-]){re.escape(t['id'])}(?!\w)", text or "")
    if not role:
        return {**found, "reason": "no-role",
                "fix": f"close it ({close}), or give its work a role: spawn it as a worker (`desk spawn --role "
                       "worker`); the owner's own session is labelled role=owner. Naming it in STATUS.md does "
                       "not clear this"}
    if idle <= STANDING_IDLE_H or t.get("state") == "working":
        return None
    if named or (item and re.search(rf"\^{re.escape(item)}\b", text)):
        return None
    return {**found, "reason": "standing",
            "fix": f"close it ({close}), or name the open STATUS item it serves (put {t['id']} in its line)"}


def standing_sessions(g):

    ctx = {**g["ctx"], "terminals": {t["id"]: t for t in g["terminals"]}}
    out = []
    for t in g["terminals"]:
        if t["machine"] in ctx.get("judged_elsewhere", ()):
            continue
        f = standing(t, ctx)
        if f:
            if f["reason"] in FLAGGED:
                f = {**f, **owner_desk(t, ctx)}
            out.append((t, f))
    return out


HOW = {"space": " (by its Herdr space)", "hq": " (HQ: no desk has its space)", "folder": " (by its folder)"}


def standing_line(t, f):
    what = {"no-role": "no role", "shell": "no agent"}.get(f["reason"]) or f"role {f['role']}, item {f['item'] or 'none'}"
    shape = f"age {f['age_h']:.0f} h" + ("" if f["reason"] == "shell" else f", idle {f['idle_h']:.0f} h")
    return (f"{t['id']} {label_name(t)}: {what}, {shape}, desk {f['desk'] or 'none'}{HOW.get(f.get('how'), '')}: "
            f"{f['fix']}")


def add_standing_notices(notices, g):

    by_id = {t["id"]: t for t in g["terminals"]}
    mine = {}
    for t, f in standing_sessions(g):
        if f["reason"] in FLAGGED and f.get("to") in by_id:
            mine.setdefault(f["to"], []).append((t, f))
    for lead_id, found in sorted(mine.items()):
        lead = by_id[lead_id]
        n = next((n for n in notices if n["lead"] and n["lead"]["id"] == lead_id), None)
        if n is None:
            n = {"machine": lead["machine"], "desk": (lead.get("labels") or {}).get("desk", "").rstrip("/"),
                 "lead": lead, "members": [], "sent": None,
                 "text": f"Sweep on {LOCAL}: sessions your desk answers for. No reply needed."}
            notices.append(n)
        n["text"] += (f"\nStanding sessions your desk answers for ({len(found)}), a warning, nothing was closed:\n"
                      + "\n".join("- " + standing_line(t, f) for t, f in sorted(found, key=lambda x: x[0]["id"])))
    return notices


def render_standing(g):
    every = standing_sessions(g)
    def ids(reason):
        got = sorted(t["id"] for t, f in every if f["reason"] == reason)
        return f"{len(got)} ({', '.join(got)})." if got else "0."

    found = [(t, f) for t, f in every if f["reason"] in FLAGGED]
    old = sum(f["reason"] == "shell" for _t, f in found)
    unread = any(f["reason"] == "unread" for _t, f in every)
    counted = (f"Owner sessions: {ids('owner')} Not an agent: {ids('not-agent')}"
               + (f" Not judged, desk STATUS unread: {ids('unread')}" if unread else ""))
    if not found:
        return [] if not every else ["## Standing sessions (0)", "", counted, ""]
    unknown = sorted(m for m in {t["machine"] for t in g["terminals"]} if m not in (g["ctx"].get("desk_status") or {}))
    out = [f"## Standing sessions ({len(found)}: {sum(f['reason'] == 'no-role' for _t, f in found)} with no role, "
           f"{sum(f['reason'] == 'standing' for _t, f in found)} standing"
           + (f", {old} with no agent over {SHELL_AGE_H} h" if old else "") + ")", "",
           f"A warning, nothing is closed: no role and older than {STANDING_AGE_H} h, or not a lead, older than "
           f"{STANDING_AGE_H} h, quiet over {STANDING_IDLE_H} h and named by no open STATUS line. Recurring work is a "
           "desk timer that spawns a fresh worker per run, not a standing session."
           f" A terminal with no agent older than {SHELL_AGE_H} h is listed unless its desk's DESK.md names it "
           "under `## Services`. A session with no desk label goes to the desk of its Herdr space, else to HQ; "
           "with --notify-leads each line goes to that desk's lead."
           + (f" Desk STATUS unread on {', '.join(unknown)}: standing workers are not judged there." if unknown else ""),
           "", counted, ""]
    for t, f in sorted(found, key=lambda x: (x[1]["reason"], x[0]["id"])):
        out.append("- " + standing_line(t, f))
    return out + [""]


def check_c5_no_waiting_label(t, ctx):
    w = waiting_on(t, ctx)
    if w:
        return fail("C5", f"Labelled waiting-on {w['on']} for \"{w['for']}\" since {w['since']}.")


def check_c6_work_saved(t, ctx):

    if t["machine"] in ctx.get("unreachable", ()):
        return fail("C6", f"{t['machine']} is unreachable from {LOCAL}, so its worktrees could not be read.")
    w = ctx["worktree_at"](t["machine"], t.get("cwd_now") or t.get("cwd"))
    if w is None or w["is_main"]:
        return None
    problems = [r for r in (check_w2_clean(w, ctx), check_w3_no_unique_commits(w, ctx)) if r]
    if problems:
        return fail("C6", f"Unsaved work in {w['path']}: " + " ".join(f"{p['id']}: {p['why']}" for p in problems),
                    worktree=w["path"], branch=w.get("branch"))


def check_c7_no_telegram(t, ctx):
    if not ctx.get("telegram_ok"):
        return fail("C7", "Telegram hub unreadable, so a linked topic cannot be ruled out.")
    if t.get("telegram_link"):
        return fail("C7", f"Linked to the Telegram topic {t['telegram_link']}.")
    if t.get("telegram_asks"):
        return fail("C7", f"Telegram button question still unanswered: {t['telegram_asks'][0]}.")


CLEAR_CHECKS = [check_t0_judged_here, check_t1_agent, check_c2_quiet_days, check_t4_not_protected,
                check_c3_not_lead, check_t9_no_open_ask, check_c5_no_waiting_label, check_t6_descendants,
                check_c6_work_saved, check_c7_no_telegram]
CHECK_TITLES_C = {
    "T1": "agent terminal", "C2": "done or idle for N days", "T4": "not this session, an ancestor or a gate holder",
    "C3": "not a lead", "T9": "no open desk ask or needs-owner label", "C5": "no waiting-on label",
    "T6": "every child closes too", "C6": "no uncommitted or unpushed work in its worktree",
    "C7": "no Telegram topic or button",
}
CLEAR_SHORT = {"T0": "judged elsewhere", "T1": "not an agent", "C2": "not quiet long enough", "T4": "protected",
               "C3": "lead", "T9": "open ask", "C5": "waiting on a session", "T6": "child stays",
               "C6": "unsaved work", "C7": "Telegram"}


def load_config(path=None):

    path = Path(os.path.expanduser(path or CONFIG_PATH))
    cfg = dict(CONFIG_DEFAULTS)
    if path.is_file():
        try:
            data = json.loads(path.read_text())
        except ValueError as exc:
            raise SystemExit(f"sweep: {path} is not JSON: {exc}")
        if not isinstance(data, dict):
            raise SystemExit(f"sweep: {path} must hold a JSON object")
        cfg.update(data)
    if cfg["apply_enabled"] is not True and cfg["apply_enabled"] is not False:
        raise SystemExit(f"sweep: apply_enabled in {path} must be true or false")
    if not isinstance(cfg["clear_idle_days"], (int, float)) or cfg["clear_idle_days"] <= 0:
        raise SystemExit(f"sweep: clear_idle_days in {path} must be a positive number")
    cfg["path"] = str(path)
    return cfg





def desk_groups(terminals, skip=()):

    def desk(t):
        return ((t.get("labels") or {}).get("desk") or "").rstrip("/")

    def proof(t):
        return (t.get("labels") or {}).get("lead_proof")
    leads = sorted((t for t in terminals if (t.get("labels") or {}).get("role") == "lead" and desk(t)
                    and proof(t) != "retired" and t["machine"] not in skip), key=lambda t: t["id"])
    groups = {}
    for t in terminals:
        d = desk(t)
        if not d or t["machine"] in skip or t.get("app") not in AGENT_APPS:
            continue
        mine = [lead for lead in leads if lead["machine"] == t["machine"] and inside(d, desk(lead))]
        lead = max(mine, key=lambda lead: (len(desk(lead)), proof(lead) != "pending")) if mine else None
        key = (t["machine"], desk(lead) if lead else d)
        groups.setdefault(key, {"machine": key[0], "desk": key[1], "lead": lead, "members": []})["members"].append(t)
    return [groups[k] for k in sorted(groups)]


NOTICE_LIMIT = 15



NOTICE_MARK = "[desk sweep]"


def lead_notice(group, verdicts, meta, report):

    by_id = {v["id"]: v for v in verdicts}
    members = sorted(group["members"], key=lambda t: t["id"])
    close = [t for t in members if by_id[t["id"]]["kind"] == "close"]
    keep = [t for t in members if by_id[t["id"]]["kind"] != "close"]
    outcomes = meta.get("outcomes") or {}
    done = "closed" if meta["applied"] else "would close"

    def name(t):
        return f"{t.get('space') or '?'} / {t.get('name') or t.get('tab') or '?'} ({short(t['id'])})"

    def closed(t):
        return f"{name(t)}" + (f" [{outcomes[t['id']]}]" if t["id"] in outcomes and outcomes[t["id"]] != "closed" else "")
    lines = [f"{NOTICE_MARK} Sweep {meta['date']} on {LOCAL} ({meta['mode']}): desk {group['desk']} ({group['machine']}), "
             f"{len(members)} live terminal(s). Clear case = done or idle {meta['days']:g}+ days with nothing open."]
    lines.append(f"{done.capitalize()} ({len(close)}): " + (", ".join(closed(t) for t in close[:NOTICE_LIMIT])
                                                           + (f" +{len(close) - NOTICE_LIMIT} more" if len(close) > NOTICE_LIMIT else "")
                                                           if close else "none") + ".")
    if keep:
        shown = [f"{name(t)}: " + ", ".join(dict.fromkeys(CLEAR_SHORT.get(r["id"], r["id"])
                                                         for r in by_id[t["id"]]["reasons"])) for t in keep[:NOTICE_LIMIT]]
        lines.append(f"Kept ({len(keep)}): " + "; ".join(shown)
                     + (f"; +{len(keep) - NOTICE_LIMIT} more" if len(keep) > NOTICE_LIMIT else "") + ".")
    lines.append(f"Report: {report}. Closing keeps transcripts; a closed session can be resumed. No reply needed.")
    return "\n".join(lines)


def lead_notices(g, verdicts, meta, report):
    return [dict(group, text=lead_notice(group, verdicts, meta, report), sent=None)
            for group in desk_groups(g["terminals"], g.get("judged_elsewhere") or ())]


def send_notices(notices, self_id=None):

    for n in notices:
        lead = n["lead"]
        if not lead:
            continue
        if lead["id"] == self_id:
            n["sent"] = "skipped: the sweeping session itself"
            continue
        try:
            rc, _, err = run(["hc", "send", hc_address(lead["id"]), n["text"], "--json"], timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            rc, err = 1, str(exc)
        n["sent"] = "sent" if rc == 0 else f"failed: {err.strip()[:160]}"


def render_notices(notices, sending):
    told = [n for n in notices if n["lead"]]
    alone = [n for n in notices if not n["lead"]]
    out = [f"## Lead notices ({len(told)})", "",
           ("Each desk lead below was sent its own section with `hc send`." if sending else
            "Not sent (run without --notify-leads); each desk lead below would get this text."), ""]
    for n in told:
        state = f" [{n['sent']}]" if n["sent"] else ""
        out += [f"### {n['desk']} ({n['machine']}) -> {label_name(n['lead'])}{state}", "", "```", n["text"], "```", ""]
    out += [f"## No lead to tell ({len(alone)})", ""]
    out += [f"- {n['desk']} ({n['machine']}): " + ", ".join(label_name(t) for t in sorted(n["members"], key=lambda t: t["id"]))
            for n in alone] or ["- none"]
    return out + [""]


def digest_line(g, verdicts, meta, notices, report):

    agents = {t["id"] for t in g["terminals"] if t.get("app") in AGENT_APPS}
    per = {}
    for v in verdicts:
        if judged_elsewhere_verdict(v) or v["id"] not in agents:
            continue
        per.setdefault(v["machine"], [0, 0])[0 if v["kind"] == "close" else 1] += 1
    close = sum(c for c, _ in per.values())
    keep = sum(k for _, k in per.values())
    done = "closed" if meta["applied"] else "to close"
    parts = [f"Sweep {meta['date']} on {LOCAL} ({meta['mode']}): {close} {done}, {keep} kept "
             f"(idle {meta['days']:g}+ days, nothing open)"
             + (" [" + ", ".join(f"{m} {c}/{c + k}" for m, (c, k) in sorted(per.items())) + "]" if per else "")]
    told = [n for n in notices if n["lead"]]
    if told:
        parts.append(f"{len(told)} desk lead(s) " + ("told" if any(n["sent"] for n in told) else "would be told")
                     + (f", {sum(1 for n in told if (n['sent'] or '').startswith('failed'))} send(s) failed"
                        if any((n["sent"] or "").startswith("failed") for n in told) else ""))
    alone = [n for n in notices if not n["lead"]]
    if alone:
        parts.append(f"{len(alone)} desk(s) with no lead to tell")
    for m in g.get("judged_elsewhere") or []:
        parts.append(f"{m} judged on {HOME_JUDGED.get(m, m)}")
    if g.get("unreachable"):
        parts.append("unreachable: " + ", ".join(g["unreachable"]))
    return "; ".join(parts) + f". Report: {report}"


def digest_date(now=None):

    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc).date().isoformat()


def write_digest(line, digest_dir, date):

    folder = Path(os.path.expanduser(digest_dir))
    if not folder.parent.is_dir():
        return None, f"no digest written: {folder.parent} does not exist on {LOCAL}"
    folder.mkdir(exist_ok=True)
    path = folder / f"sweep-{date}.txt"
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(line + "\n")
    os.replace(tmp, path)
    return path, None


def judge_terminals(terminals, ctx, checks=None):

    checks = TERMINAL_CHECKS if checks is None else checks
    by_id = {t["id"]: t for t in terminals}
    children = {}
    for t in terminals:
        if t.get("parent_id") in by_id:
            children.setdefault(t["parent_id"], []).append(t["id"])
    memo, active = {}, set()

    def verdict_of(qid):
        if qid in memo:
            return memo[qid]
        if qid in active:
            return {"kind": "keep", "reasons": [fail("T6", "Parent links form a cycle.")]}
        active.add(qid)
        t = by_id[qid]
        reasons = [r for r in (c(t, local) for c in checks) if r]
        active.discard(qid)
        memo[qid] = {
            "target": label_name(t),
            "id": qid,
            "machine": t["machine"],
            "kind": "keep" if reasons else "close",
            "reasons": reasons,
            "evidence": {
                "state": t.get("state"), "seen": t.get("seen"), "status_ms": t.get("status_ms"),
                "telegram": t.get("telegram_link") or ("unknown" if not ctx.get("telegram_ok") else None),
                "cwd": t.get("cwd_now") or t.get("cwd"),
                "t5_ignored": t5_ignored(t),
            },
        }
        return memo[qid]

    local = {**ctx, "children": children, "terminals": by_id, "verdict_of": verdict_of}
    return [verdict_of(t["id"]) for t in terminals]


def protected_ids(terminals, self_id, lease_holders):

    by_id = {t["id"]: t for t in terminals}
    out, cur, hops = {}, self_id, 0
    while cur and hops < 50:
        out[cur] = "This is the sweeping session's own terminal." if cur == self_id else \
            "An ancestor of the sweeping session."
        cur = (by_id.get(cur) or {}).get("parent_id")
        hops += 1
    for qid, lease in lease_holders.items():
        out.setdefault(qid, f"Holds a gate lease ({lease}).")
    return out


def resolve_parent(t, live_by_short):

    if t.get("parent_raw"):
        return qualify(t["parent_raw"])
    labels = t.get("labels") or {}
    sid = labels.get("spawned-by") or labels.get("agent.parent")
    if not sid:
        return None
    if "/" in sid:
        return qualify(sid)
    created = labels.get("spawned-by-created-ms")
    candidates = live_by_short.get(sid, [])
    if created:
        for c in candidates:
            if str(c.get("created_ms")) == str(created):
                return c["id"]
        return None
    return f"{t['machine']}/{sid}"





def run(cmd, timeout=120, input_text=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text,
                       stdin=None if input_text is not None else subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def hc_json(*args, timeout=60):
    rc, out, err = run(["hc", *args, "--json"], timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"hc {' '.join(args)} failed: {err.strip()[:300]}")
    return json.loads(out)


def on_machine(machine, argv, timeout=300, stdin_text=None, grace=30):

    if machine == LOCAL:
        return run(argv, timeout=timeout, input_text=stdin_text)
    cmd = ["hc", "exec", "--on", machine, "--timeout", str(min(600, timeout))]
    if stdin_text is not None:
        cmd.append("-i")
    return run(cmd + ["--", *argv], timeout=timeout + grace, input_text=stdin_text)


def python_on(machine, script_path, request, timeout=600):
    body = Path(script_path).read_text()
    program = body.replace('if __name__ == "__main__":', "if False:") + \
        f"\nmain(json.loads({json.dumps(json.dumps(request))}))\n"
    rc, out, err = on_machine(machine, ["python3", "-"], timeout=timeout, stdin_text=program)
    if rc != 0:
        raise RuntimeError(f"{machine}: {Path(script_path).name} failed: {err.strip()[:400]}")
    return json.loads(out)


def gather_terminal_records():

    listing = hc_json("ls", "--all")
    live = [r for r in listing["terminals"] if r.get("state") == "live"]

    def get(r):
        return r, hc_json("get", r["address"])

    with futures.ThreadPoolExecutor(8) as pool:
        details = list(pool.map(get, live))
    terminals = []
    for row, d in details:
        labels = d.get("labels") or {}
        status = d.get("status") or {}
        qid = qualify(row["address"])
        where = labels.get("where") or row.get("where") or ""
        space, _, tab = where.partition(" / ")
        terminals.append({
            "id": qid,
            "machine": machine_of(qid),
            "name": d.get("name") or row.get("name"),
            "space": labels.get("agent.space_name") or space or None,
            "tab": labels.get("agent.tab_name") or tab or None,
            "app": status.get("app") or row.get("agent"),
            "state": status.get("state"),
            "msg": status.get("msg"),
            "status_ms": d.get("status_ms"),
            "created_ms": d.get("created_ms"),
            "parent_raw": d.get("parent") or row.get("parent"),
            "labels": labels,
            "cwd": d.get("cwd"),
            "cwd_now": (d.get("foreground") or {}).get("cwd"),
            "turn": d.get("turn"),
            "seen": labels.get("herdr.seen"),
            "session": labels.get("agent.session"),
            "kind": labels.get("agent.kind") or {"claude-code": "claude", "codex": "codex"}.get(status.get("app")),
            "config_dir": labels.get("agent.config_dir"),
            "title": d.get("title"),
        })
    live_by_short = {}
    for t in terminals:
        live_by_short.setdefault(short(t["id"]), []).append(t)
    for t in terminals:
        t["parent_id"] = resolve_parent(t, live_by_short)
    return terminals, listing.get("machines")


def gather_hosts(terminals, with_transcripts, machines=None):

    results, errors = {}, {}

    def one(machine):
        mine = [t for t in terminals if t["machine"] == machine]
        cwds = sorted({c for t in mine for c in (t.get("cwd"), t.get("cwd_now")) if c})
        req = {"roots": GIT_ROOTS.get(machine, DEFAULT_GIT_ROOTS), "extra_paths": cwds, "transcripts": [], "processes": True,
               "expand_ignored": INSPECT_IGNORED_DIRS, "desk_roots": DESK_ROOTS}
        if with_transcripts:
            req["transcripts"] = [{"key": t["id"], "kind": t["kind"], "session": t["session"],
                                   "config_dir": t.get("config_dir")}
                                  for t in mine if t.get("app") in AGENT_APPS and t.get("kind")]
        return python_on(machine, HERE / "gather_host.py", req)

    with futures.ThreadPoolExecutor(4) as pool:
        jobs = {m: pool.submit(one, m) for m in (MACHINES if machines is None else machines)}
        for m, j in jobs.items():
            try:
                results[m] = j.result()
            except Exception as exc:  # noqa: BLE001 - report the machine as unreadable
                errors[m] = str(exc)
    return results, errors


def gather_asks(hosts, machines, cwds=None):

    found, errors, desks, services = {}, {}, {}, {}
    todo = []
    for m in machines:
        if isinstance(hosts.get(m, {}).get("asks"), list):
            found[m] = hosts[m]["asks"]
            if isinstance(hosts[m].get("desks"), dict):
                desks[m] = hosts[m]["desks"]
            if isinstance(hosts[m].get("services"), dict):
                services[m] = hosts[m]["services"]
        else:
            todo.append(m)
    with futures.ThreadPoolExecutor(4) as pool:
        jobs = {m: pool.submit(python_on, m, HERE / "gather_host.py",
                               {"desk_roots": DESK_ROOTS, "desk_paths": (cwds or {}).get(m, [])}, 120) for m in todo}
        for m, j in jobs.items():
            try:
                got = j.result()
                found[m] = got["asks"]
                if isinstance(got.get("desks"), dict):
                    desks[m] = got["desks"]
                if isinstance(got.get("services"), dict):
                    services[m] = got["services"]
            except Exception as exc:  # noqa: BLE001 - unknown asks keep every terminal (T9)
                errors[m] = str(exc)
    return found, errors, desks, services


def github_slug(url):
    if not url:
        return None
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def gather_prs(slugs):
    out, errors = {}, {}

    def one(slug):
        rc, so, se = run(["gh", "pr", "list", "-R", slug, "--state", "all", "--limit", "1000", "--json",
                          "number,state,headRefName,headRefOid,mergedAt,url,isCrossRepository"], timeout=120)
        if rc != 0:
            raise RuntimeError(se.strip()[:200])
        return json.loads(so)

    with futures.ThreadPoolExecutor(6) as pool:
        jobs = {s: pool.submit(one, s) for s in slugs}
        for s, j in jobs.items():
            try:
                out[s] = j.result()
            except Exception as exc:  # noqa: BLE001
                errors[s] = str(exc)
    return out, errors


def gh_compare_contains(slug, head, sha):

    rc, out, _ = run(["gh", "api", f"repos/{slug}/compare/{head}...{sha}", "--jq", ".status"], timeout=60)
    return out.strip() if rc == 0 else None


def add_github_containment(rows, notes):

    asks = [(w, a) for w in rows if w.get("github") and not tip_is_safe(w)[0]
            for a in w.get("remote_tips_absent") or []]
    with futures.ThreadPoolExecutor(6) as pool:
        status = list(pool.map(lambda wa: gh_compare_contains(wa[0]["github"], wa[0]["head"], wa[1]["sha"]), asks))
    for (w, a), st in zip(asks, status):
        if st in ("ahead", "identical") and not w.get("github_contains"):
            w["github_contains"] = {**a, "status": st}
    if asks:
        shown = sum(1 for w in {id(w): w for w, _ in asks}.values() if w.get("github_contains"))
        notes.append(f"W3: {len({id(w) for w, _ in asks})} worktree tip(s) needed a GitHub compare because their "
                     f"remote branch tip is not in the local object store ({len(asks)} call(s)); "
                     f"{shown} shown contained.")


def add_pr_states(terminals, rows, prs, notes):

    at = worktree_lookup(rows)
    known = {f"{slug}#{p['number']}": p["state"] for slug, lst in prs.items() for p in lst}
    wanted = set()
    for t in terminals:
        w = at(t["machine"], t.get("cwd_now") or t.get("cwd"))
        t["repo"] = (w or {}).get("github")
        refs = settled_pr_refs_wanted(t.get("msg"), t["repo"]) | settled_pr_refs_wanted(t.get("final"), t["repo"])
        t["pr_refs"] = sorted(refs)
        wanted |= refs
    missing = sorted(r for r in wanted if r not in known)

    def view(ref):
        slug, _, n = ref.rpartition("#")
        rc, out, _ = run(["gh", "pr", "view", n, "-R", slug, "--json", "state", "--jq", ".state"], timeout=60)
        return out.strip() if rc == 0 and out.strip() else None
    with futures.ThreadPoolExecutor(6) as pool:
        for ref, st in zip(missing, pool.map(view, missing)):
            if st:
                known[ref] = st
    unknown = [r for r in missing if r not in known]
    if unknown:
        notes.append(f"T5: state unknown (not a PR, or unreadable) for {len(unknown)} ref(s): {', '.join(sorted(unknown)[:8])}.")
    for t in terminals:
        t["pr_states"] = {r: known[r] for r in t["pr_refs"] if r in known}


TELEGRAM_QUERY = r'''
import sqlite3, json, os, time
p = os.path.expanduser("~/.config/telegram-bridge/controller.sqlite3")
c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
c.row_factory = sqlite3.Row
b = [dict(r) for r in c.execute("select binding_id, display_name, target_id, state, created_at from surface_bindings where target_type='herdr' and state='active'")]
a = [dict(r) for r in c.execute("select operation_id, payload_json, expires_at from callback_actions where action_type='herdr_choice' and state='active'")]
print(json.dumps({"now": time.time(), "bindings": b, "asks": a}))
'''


def gather_telegram():
    rc, out, err = on_machine(TELEGRAM_HUB, ["python3", "-"], timeout=60, stdin_text=TELEGRAM_QUERY)
    if rc != 0:
        raise RuntimeError(err.strip()[:300])
    return json.loads(out)


def telegram_by_terminal(tg, terminals):

    by_id = {t["id"]: t for t in terminals}
    bindings = {}
    for b in tg["bindings"]:
        prefix, _, rest = b["target_id"].partition("/")
        if rest and prefix in HUB_PEERS:
            machine, addr = HUB_PEERS[prefix], rest.split(":", 1)[0]
        else:
            machine, addr = TELEGRAM_HUB, b["target_id"].split(":", 1)[0]
        qid = f"{machine}/{addr}"
        t = by_id.get(qid)

        if t and t.get("created_ms") and b["created_at"] * 1000 >= t["created_ms"] - 5000:
            bindings[b["binding_id"]] = qid
    out = {}
    for bid, qid in bindings.items():
        name = next(b["display_name"] for b in tg["bindings"] if b["binding_id"] == bid)
        out.setdefault(qid, {"link": name, "asks": []})
    for a in tg["asks"]:
        if a["expires_at"] <= tg["now"]:
            continue
        payload = json.loads(a["payload_json"])
        qid = bindings.get(payload.get("binding_id"))
        if qid and payload.get("key") not in out[qid]["asks"]:
            out[qid]["asks"].append(payload.get("key"))
    return out


def gather_leases(machines=None):
    holders, errors = {}, {}
    for m in (MACHINES if machines is None else machines):
        try:
            rc, out, err = on_machine(m, ["sh", "-c", 'PATH="$HOME/.local/bin:$PATH"; command -v gate >/dev/null || { echo "{\\"leases\\": [], \\"missing\\": true}"; exit 0; }; gate status --json'], timeout=60)
            if rc != 0:
                raise RuntimeError(err.strip()[:200])
            data = json.loads(out)
            if data.get("missing"):
                errors[m] = "gate not installed"
            for lease in data.get("leases", []):
                if lease.get("terminal"):
                    holders[f"{m}/{lease['terminal']}"] = f"{lease.get('pool')}-{lease.get('slot')} {lease.get('name')}"
        except Exception as exc:  # noqa: BLE001
            errors[m] = str(exc)
    return holders, errors


def flatten_worktrees(hosts, prs, pr_errors):
    rows = []
    for machine, data in hosts.items():
        for repo in data.get("repos", []):
            slug = github_slug(repo.get("origin"))
            repo_prs = prs.get(slug, []) if slug else []
            for w in repo.get("worktrees", []):
                w = dict(w)
                w.update(machine=machine, repo=repo.get("main"), in_scope=repo.get("in_scope", True),
                         default=repo.get("default"), github=slug)
                w["prs_by_branch"] = [p for p in repo_prs if w.get("branch") and p["headRefName"] == w["branch"]
                                      and not p.get("isCrossRepository")]
                w["prs_by_sha"] = [p for p in repo_prs if w.get("head") and p["headRefOid"] == w["head"]]
                w["prs_unknown"] = bool(slug and slug in pr_errors)
                rows.append(w)
    return rows


def worktree_lookup(rows):
    by_machine = {}
    for w in rows:
        by_machine.setdefault(w["machine"], []).append(w)

    def at(machine, cwd):
        best = None
        for w in by_machine.get(machine, []):
            if inside(cwd, w["path"]) and (best is None or len(w["path"]) > len(best["path"])):
                best = w
        return best
    return at


def gather_routed_ask_holds(terminals):
    markers = {t["id"]: t["labels"]["needs-owner-hosts"] for t in terminals
               if (t.get("labels") or {}).get("needs-owner-hosts")}
    if not markers:
        return {}
    try:
        rc, out, _ = run(["desk", "_routed-ask-holds", LOCAL], input_text=json.dumps(markers), timeout=120)
        if rc == 0 and isinstance(holds := json.loads(out), dict):
            return {qid: holds[qid] for qid in markers if qid in holds
                    and (holds[qid] is None or isinstance(holds[qid], str) and holds[qid])}
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        pass
    return {}


def gather_all(quiet_hours, with_transcripts=True):
    notes = []
    terminals, peers = gather_terminal_records()
    reachable, unreachable = split_fleet(LOCAL, peers)
    elsewhere = [m for m in HOME_JUDGED if m != LOCAL]
    reachable = [m for m in reachable if m not in elsewhere]
    unreachable = [m for m in unreachable if m not in elsewhere]
    for m in elsewhere:
        notes.append(f"{m}: judged on {HOME_JUDGED[m]} by its own scheduled report; not gathered from {LOCAL}, "
                     f"its terminals are listed as judged there.")
    for m in unreachable:
        notes.append(f"{m}: unreachable from {LOCAL} (hc lists no connected machine of that name); not gathered. "
                     f"Its terminals and worktrees are kept, never judged.")
    hosts, host_errors = gather_hosts(terminals, with_transcripts, reachable)
    for m, e in host_errors.items():
        notes.append(f"{m}: could not gather git/transcripts: {e}")
    for m, data in hosts.items():
        for tr in data.get("transcripts", []):
            t = next((x for x in terminals if x["id"] == tr["key"]), None)
            if t:
                t["final"], t["transcript"], t["transcript_error"] = tr.get("final"), tr.get("path"), tr.get("error")
                t["final_tail"] = tr.get("final_tail")
    slugs = sorted({github_slug(r.get("origin")) for d in hosts.values() for r in d.get("repos", [])} - {None})
    prs, pr_errors = gather_prs(slugs)
    for s, e in pr_errors.items():
        notes.append(f"GitHub {s}: PR list failed: {e}")
    rows = flatten_worktrees(hosts, prs, pr_errors)
    add_github_containment(rows, notes)
    add_pr_states(terminals, rows, prs, notes)
    try:
        tg = telegram_by_terminal(gather_telegram(), terminals)
        telegram_ok = True
    except Exception as exc:  # noqa: BLE001
        tg, telegram_ok = {}, False
        notes.append(f"Telegram hub unreadable, T8 unknown for every terminal: {exc}")
    for t in terminals:
        info = tg.get(t["id"]) or {}
        t["telegram_link"], t["telegram_asks"] = info.get("link"), info.get("asks", [])
    connected = ({HQ} if peers is None else
                 {p["name"] for p in peers if p.get("name") and p.get("state") == "connected"})
    ask_hosts = sorted(set(reachable) | ({HQ} & connected))
    cwds = {}
    for t in terminals:
        cwds.setdefault(t["machine"], set()).update(c for c in (t.get("cwd"), t.get("cwd_now")) if c)
    found_asks, ask_errors, desk_status, desk_services = gather_asks(hosts, ask_hosts, {m: sorted(c) for m, c in cwds.items()})
    for m, e in ask_errors.items():
        notes.append(f"{m}: desk ASKS unreadable, T9 keeps every terminal ({e[:200]})")
    for m, asks in found_asks.items():
        for a in asks or []:
            if isinstance(a, dict) and a.get("state") == "unreadable":
                notes.append(f"{m}: {a.get('desk_path')}/ASKS has an unreadable ask file ({a.get('error', '')[:120]})")
    open_asks = asks_by_terminal(found_asks)
    for t in terminals:
        t["open_asks"] = open_asks.get(t["id"], [])
    leases, lease_errors = gather_leases(reachable)
    for m, e in lease_errors.items():
        notes.append(f"{m}: gate leases unknown ({e})")
    self_id = qualify(os.environ.get("HC_TERMINAL_ID")) if os.environ.get("HC_TERMINAL_ID") else None
    if not self_id:
        notes.append("HC_TERMINAL_ID is not set: T4 cannot protect the calling session.")
    live_cwds, processes_unknown = {}, set()
    for t in terminals:
        for c in {t.get("cwd"), t.get("cwd_now")} - {None}:
            live_cwds.setdefault(t["machine"], []).append((f"terminal {t['id']}", c))
    for m in reachable:
        procs = hosts.get(m, {}).get("processes")
        if procs is None:
            processes_unknown.add(m)
            notes.append(f"{m}: process working folders unreadable; W5 fails for its worktrees.")
            continue
        for pid, comm, cwd in procs:
            live_cwds.setdefault(m, []).append((f"process {pid} {comm}", cwd))
    ctx = {
        "now_ms": int(time.time() * 1000),
        "quiet_hours": quiet_hours,
        "protected": protected_ids(terminals, self_id, leases),
        "telegram_ok": telegram_ok,
        "asks_unknown": set(ask_errors),
        "routed_ask_holds": gather_routed_ask_holds(terminals),
        "worktree_at": worktree_lookup(rows),
        "live_cwds": live_cwds,
        "processes_unknown": processes_unknown,
        "unreachable": set(unreachable),
        "judged_elsewhere": set(elsewhere),
        "desk_status": desk_status,
        "desk_services": desk_services,
    }
    return {"terminals": terminals, "worktrees": rows, "ctx": ctx, "notes": notes,
            "self_id": self_id, "leases": leases, "local": LOCAL, "unreachable": unreachable,
            "judged_elsewhere": elsewhere}





def resume_command(t):
    s, kind, cfg, cwd = t.get("session"), t.get("kind"), t.get("config_dir"), t.get("cwd")
    if not s:
        return "unavailable (no agent.session label)"
    if kind == "claude":
        env = f"CLAUDE_CONFIG_DIR={cfg} " if cfg else ""
        native = f"cd {cwd} && {env}claude --resume {s}"
    else:
        env = f"CODEX_HOME={cfg} " if cfg else ""
        native = f"cd {cwd} && {env}codex resume {s}"
    if t["machine"] != LOCAL:
        native = f"(on {t['machine']}) {native}"
    return native


def record_for(t):
    final = (t.get("final") or "(no final message found" + (f": {t.get('transcript_error')}" if t.get("transcript_error") else "") + ")")
    final = final[:FINAL_MESSAGE_CHARS]
    return "\n".join([
        f"### {label_name(t)}",
        f"<!-- sweep-record {t['id']} created_ms={t.get('created_ms')} -->",
        f"- Where: space `{t.get('space')}`, tab `{t.get('tab')}`, machine `{t['machine']}`, id `{t['id']}`",
        f"- Provider: {t.get('kind')}, session `{t.get('session')}`, transcript `{t.get('transcript')}`",
        f"- Resume: `{resume_command(t)}`",
        f"- cwd: `{t.get('cwd_now') or t.get('cwd')}`",
        f"- Status: {t.get('state')} at {fmt_ms(t.get('status_ms'))}" + (f", msg: {t.get('msg')}" if t.get("msg") else ""),
        "- Final message (first 1,500 chars):",
        "",
        "\n".join("> " + line for line in final.splitlines()) or "> (empty)",
        "",
    ])


def fmt_ms(ms):
    if not ms:
        return "?"
    return dt.datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")


def counts_table(verdicts, check_ids):
    close = sum(v["kind"] == "close" for v in verdicts)
    keep = len(verdicts) - close
    lines = ["| Verdict | Count |", "| --- | --- |", f"| close | {close} |", f"| keep | {keep} |",
             f"| total | {len(verdicts)} |", "", "| Failed check | Targets failing it |", "| --- | --- |"]
    for cid in check_ids:
        n = sum(any(r["id"] == cid for r in v["reasons"]) for v in verdicts)
        lines.append(f"| {cid} | {n} |")
    only = {}
    for v in verdicts:
        if len(v["reasons"]) == 1:
            only[v["reasons"][0]["id"]] = only.get(v["reasons"][0]["id"], 0) + 1
    if only:
        lines += ["", "Kept by exactly one check: " + ", ".join(f"{k} {n}" for k, n in sorted(only.items())) + "."]
    return lines


CHECK_TITLES_T = {
    "T1": "agent terminal", "T2": "done or idle", "T3": "quiet long enough", "T4": "not this session, an ancestor or a gate holder",
    "T5": "no question pending or wait on another session", "T6": "descendants closable", "T7": "work in its worktree is safe", "T8": "no unanswered Telegram button",
    "T9": "no open desk ask or needs-owner label",
}


def judged_elsewhere_verdict(v):
    return any(r["id"] == "T0" for r in v["reasons"])


def render_terminals(g, verdicts, clear=None):
    ts = {t["id"]: t for t in g["terminals"]}
    home = [v for v in verdicts if judged_elsewhere_verdict(v)]
    verdicts = [v for v in verdicts if not judged_elsewhere_verdict(v)]
    agents = [v for v in verdicts if ts[v["id"]].get("app") in AGENT_APPS]
    procs = [ts[v["id"]] for v in verdicts if ts[v["id"]].get("app") not in AGENT_APPS]
    ctx = g["ctx"]
    out = [f"# Terminal sweep, dry run, {dt.datetime.now():%Y-%m-%d %H:%M}", "", where_line(g), "",
           f"Live terminals: {len(verdicts)} ({len(agents)} agents, {len(procs)} other processes). "
           f"Quiet threshold {ctx['quiet_hours']} h. Sweeping session: {g['self_id']}. "
           f"Gate lease holders: {', '.join(sorted(g['leases'])) or 'none'}.", "",
           "`done` = the owner has not seen its last output; `idle` = seen. "
           "Nothing has been closed; `sweep.py terminals --apply` would close the close list, children first.", ""]
    out += ["## Summary (agent terminals)", ""] + counts_table(agents, list(CHECK_TITLES_T)) + [""]
    out += ["Checks: " + "; ".join(f"{k} {v}" for k, v in CHECK_TITLES_T.items()) + ".", ""]
    if g["notes"]:
        out += ["## Gathering notes", ""] + [f"- {n}" for n in g["notes"]] + [""]
    if not ctx["telegram_ok"]:
        out += ["T8 is **unknown** for every terminal (hub unreadable) and was treated as pass.", ""]
    close = [v for v in agents if v["kind"] == "close"]
    out += [f"## Close ({len(close)})", ""]
    linked = [v for v in close if ts[v["id"]].get("telegram_link")]
    if linked:
        out += ["Telegram-linked terminals below are marked **[linked]**. `--apply` closes them like the rest, "
                f"then asks the Telegram hub ({TELEGRAM_HUB}) to `herdr-telegram prune` that terminal's link "
                "(the topic is closed, its history kept). If the hub cannot, the record says the link was left "
                "for the next prune.", ""]
    for space in sorted({ts[v["id"]].get("space") or "?" for v in close}):
        out += [f"### {space}", ""]
        for v in sorted((v for v in close if (ts[v["id"]].get("space") or "?") == space), key=lambda v: v["target"]):
            t = ts[v["id"]]
            flag = " **[linked]**" if t.get("telegram_link") else ""
            first = (t.get("final") or t.get("msg") or "").strip().splitlines()
            gist = (first[0][:110] + ("..." if len(first[0]) > 110 else "")) if first else "(no final message)"
            out.append(f"- {v['target']}: `{t.get('state')}`, quiet {age_h(ctx, t)} h{flag}. {gist}")
        out.append("")
    waits = [(v, r) for v in verdicts for r in v["reasons"]
             if r["id"] == "T5" and (r.get("evidence") or {}).get("waiting_on")]
    if waits:
        out += [f"## Waiting on another session ({len(waits)})", "",
                "Set by `desk wait`; a flagged wait's awaited session is gone or quiet, so the go-ahead may never come.", ""]
        for v, r in sorted(waits, key=lambda x: (not x[1]["evidence"]["waiting_on"]["flagged"], x[0]["target"])):
            w = r["evidence"]["waiting_on"]
            mark = "**FLAG** " if w["flagged"] else ""
            age = f" ({w['hours']:.1f} h)" if w["hours"] is not None else ""
            out.append(f"- {mark}{v['target']} waits on {w['on']} for \"{w['for']}\" since {w['since']}{age}; "
                       f"awaited: {w['awaited']}")
        out.append("")
    out += render_standing(g)
    keep = [v for v in agents if v["kind"] == "keep"]
    out += [f"## Keep ({len(keep)})", ""]
    for v in sorted(keep, key=lambda v: v["target"]):
        t = ts[v["id"]]
        reasons = " ".join(f"{r['id']}: {r['why']}" for r in v["reasons"])
        out.append(f"- {v['target']} `{t.get('state') or '-'}`: {reasons}")
    out += ["", f"## Processes, never auto-closed ({len(procs)})", ""]
    for t in sorted(procs, key=label_name):
        parent = ts.get(t.get("parent_id"))
        pdesc = label_name(parent) if parent else (f"{t['parent_id']} (not live)" if t.get("parent_id") else "none")
        out.append(f"- {label_name(t)}: `{t.get('app')}` in `{t.get('cwd_now') or t.get('cwd')}`, parent {pdesc}")
    if home:
        out += ["", f"## Judged on its own machine ({len(home)})", "",
                "Their own scheduled report judges these; this run keeps them and closes none.", ""]
        out += [f"- {v['target']}: {v['reasons'][0]['why']}" for v in sorted(home, key=lambda v: v["target"])]
    if clear is not None:
        out += [""] + render_clear(g, clear)
    out += ["", "## What closing would lose (one record per close verdict)", "",
            "`--apply` appends exactly these records to `CLOSED-<date>.md` before closing anything.", ""]
    for v in sorted(close, key=lambda v: v["target"]):
        out.append(record_for(ts[v["id"]]))
    return "\n".join(out) + "\n"


def render_clear(g, clear):

    meta = g.get("clear_meta") or {}
    ts = {t["id"]: t for t in g["terminals"]}
    judged = [v for v in clear if not judged_elsewhere_verdict(v) and ts[v["id"]].get("app") in AGENT_APPS]
    days = meta.get("days", CONFIG_DEFAULTS["clear_idle_days"])
    gate = ("apply_enabled is on in " if meta.get("apply_enabled") else "apply_enabled is off in ") + \
        f"{meta.get('config', CONFIG_PATH)}" + ("" if meta.get("apply_enabled") else
                                              ": `--apply --clear-only` refuses to run, the schedule reports only")
    out = [f"## Clear case ({'applied' if meta.get('applied') else 'report only'}): done or idle {days:g}+ days, "
           f"nothing open", "", gate + ".", "",
           "Checks: " + "; ".join(f"{k} {v}" for k, v in CHECK_TITLES_C.items()) + ".", ""]
    per = {}
    for v in judged:
        per.setdefault(v["machine"], [0, 0])[0 if v["kind"] == "close" else 1] += 1
    out += ["| Machine | to close | kept |", "| --- | --- | --- |"] + \
        [f"| {m} | {c} | {k} |" for m, (c, k) in sorted(per.items())] + [""]
    outcomes = meta.get("outcomes") or {}
    close = sorted((v for v in judged if v["kind"] == "close"), key=lambda v: v["target"])
    out += [f"### {'Closed' if meta.get('applied') else 'Would close'} ({len(close)})", ""]
    for v in close:
        t = ts[v["id"]]
        res = f" [{outcomes[v['id']]}]" if v["id"] in outcomes else ""
        out.append(f"- {v['target']}: `{t.get('state')}`, quiet {float(age_h(g['ctx'], t)) / 24:.1f} d{res}")
    keep = sorted((v for v in judged if v["kind"] != "close"), key=lambda v: v["target"])
    out += ["", f"### Kept ({len(keep)})", ""]
    out += [f"- {v['target']}: " + " ".join(f"{r['id']}: {r['why']}" for r in v["reasons"]) for v in keep]
    return out


def where_line(g):
    local = g.get("local", LOCAL)
    gone = g.get("unreachable") or []
    home = "".join(f" {m}: judged on {HOME_JUDGED.get(m, m)} (its own report)." for m in g.get("judged_elsewhere") or [])
    return (f"Run on {local}. " + (f"Unreachable from {local}: {', '.join(gone)} (not gathered; their terminals "
                                   f"and worktrees are kept)." if gone else "Every other machine was reachable.") + home)


def age_h(ctx, t):
    return f"{(ctx['now_ms'] - (t.get('status_ms') or ctx['now_ms'])) / 3_600_000:.0f}"


CHECK_TITLES_W = {"W1": "not the main checkout", "W2": "clean", "W3": "no commits that exist nowhere else",
                  "W4": "no open PR", "W5": "nothing live inside (terminal or process)", "W6": "not locked", "W7": "ignored files are rebuildable output only"}


def render_worktrees(g, verdicts):
    rows = {(w["machine"], w["path"]): w for w in g["worktrees"]}
    scoped = [v for v in verdicts if rows[(v["machine"], v["target"])]["in_scope"]]
    mains = [v for v in scoped if rows[(v["machine"], v["target"])]["is_main"]]
    linked = [v for v in scoped if not rows[(v["machine"], v["target"])]["is_main"]]
    out = [f"# Worktree sweep, dry run, {dt.datetime.now():%Y-%m-%d %H:%M}", "", where_line(g), "",
           f"Repositories: {len(mains)} (Mac repos under ~/Software plus every repo found on the bots). "
           f"Non-main worktrees: {len(linked)}. Main checkouts are never removed and are not listed below.", "",
           "Nothing has been removed; `sweep.py worktrees --apply` would run `git worktree remove` (no --force), "
           "`git branch -d` (not -D) and `git worktree prune` for the close list.", ""]
    per_machine = {}
    for v in linked:
        per_machine.setdefault(v["machine"], [0, 0])[0 if v["kind"] == "close" else 1] += 1
    out += ["## Summary (non-main worktrees)", ""] + counts_table(linked, list(CHECK_TITLES_W)[1:]) + [""]
    out += ["| Machine | close | keep |", "| --- | --- | --- |"] + \
        [f"| {m} | {c} | {k} |" for m, (c, k) in sorted(per_machine.items())] + [""]
    out += ["Checks: " + "; ".join(f"{k} {v}" for k, v in CHECK_TITLES_W.items()) + ".", ""]
    if g["notes"]:
        out += ["## Gathering notes", ""] + [f"- {n}" for n in g["notes"]] + [""]
    close = [v for v in linked if v["kind"] == "close"]
    out += [f"## Remove ({len(close)})", ""]
    for repo in sorted({(v["machine"], rows[(v["machine"], v["target"])]["repo"]) for v in close}):
        out += [f"### {repo[0]}: {repo[1]}", ""]
        for v in sorted((v for v in close if (v["machine"], rows[(v["machine"], v["target"])]["repo"]) == repo),
                        key=lambda v: v["target"]):
            w = rows[(v["machine"], v["target"])]
            _, how = tip_is_safe(w)
            ig = f", {w['ignored_count']} ignored path(s) would also go: {', '.join(w['ignored_sample'][:4])}" if w.get("ignored_count") else ""
            pr = "prunable (folder missing), " if w.get("prunable") or not w.get("exists") else ""
            out.append(f"- `{w['path']}` [{w.get('branch') or 'detached'}]: {pr}{how}{ig}")
        out.append("")
    keep = [v for v in linked if v["kind"] == "keep"]
    out += [f"## Keep ({len(keep)})", ""]
    for v in sorted(keep, key=lambda v: (v["machine"], v["target"])):
        w = rows[(v["machine"], v["target"])]
        reasons = " ".join(f"{r['id']}: {r['why']}" for r in v["reasons"])
        out.append(f"- {v['machine']} `{w['path']}` [{w.get('branch') or 'detached'}]: {reasons}")
    return "\n".join(out) + "\n"





def closing_order(close_ids, terminals):

    by_id = {t["id"]: t for t in terminals}

    def depth(qid):
        d, cur = 0, by_id.get(qid, {}).get("parent_id")
        while cur in by_id and d < 50:
            d, cur = d + 1, by_id[cur].get("parent_id")
        return d
    return sorted(close_ids, key=lambda q: (-depth(q), q))


def append_record(path, t):
    marker = f"<!-- sweep-record {t['id']} created_ms={t.get('created_ms')} -->"
    existing = path.read_text() if path.exists() else f"# Closed by sweep.py on {path.stem[7:]}\n\n"
    if marker in existing:
        return False
    with path.open("w") as fh:
        fh.write(existing + record_for(t) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return True


def verdict_key(v):

    return v["id"] if "id" in v else f"{v['machine']}:{v['target']}"


def read_only_list(path):

    lines = (line.split("#", 1)[0].strip() for line in Path(path).read_text().splitlines())
    return {line for line in lines if line}


def restrict(verdicts, only):

    if only is None:
        return verdicts, []
    by_key = {verdict_key(v): v for v in verdicts}
    notes = [f"NOT FOUND {k}: listed, but no such target now." for k in sorted(only - by_key.keys())]
    notes += [f"SKIP {k}: listed, but judged keep now: " + " ".join(f"{r['id']}: {r['why']}" for r in by_key[k]["reasons"])
              for k in sorted(only & by_key.keys()) if by_key[k]["kind"] != "close"]
    unlisted = sum(1 for k, v in by_key.items() if v["kind"] == "close" and k not in only)
    if unlisted:
        notes.append(f"LEFT {unlisted} target(s) judged close but not listed.")
    return [v for v in verdicts if verdict_key(v) in only], notes


def apply_terminals(g, verdicts, record=None, outcomes=None):

    outcomes = {} if outcomes is None else outcomes
    ts = {t["id"]: t for t in g["terminals"]}
    log_path = Path(record) if record else HERE / f"CLOSED-{dt.date.today().isoformat()}.md"
    order = closing_order([v["id"] for v in verdicts if v["kind"] == "close"], g["terminals"])
    failures = 0
    for qid in order:
        t = ts[qid]
        addr = hc_address(qid)
        try:
            now = hc_json("get", addr)
        except RuntimeError:
            print(f"GONE {label_name(t)}")
            outcomes[qid] = "gone"
            continue
        if now.get("created_ms") != t.get("created_ms"):
            print(f"SKIP {label_name(t)}: address now holds a different terminal.")
            outcomes[qid] = "skipped: address reused"
            continue
        if now.get("state") == "live" and (now.get("status_ms") != t.get("status_ms")
                                           or (now.get("status") or {}).get("state") not in QUIET_STATES):
            print(f"SKIP {label_name(t)}: it changed since it was judged; rerun the sweep.")
            outcomes[qid] = "skipped: changed since judged"
            continue
        current = dict(t, labels=now.get("labels") or {})
        if current["labels"].get("needs-owner-hosts"):
            why = check_t9_no_open_ask(current, {"routed_ask_holds": gather_routed_ask_holds([current])})
            if why:
                print(f"SKIP {label_name(t)}: {why['why']}")
                outcomes[qid] = "skipped: cross-desk ask not confirmed closed"
                continue
        elif (t.get("labels") or {}).get("needs-owner-hosts"):
            print(f"SKIP {label_name(t)}: cross-desk ask marker changed since judgment.")
            outcomes[qid] = "skipped: cross-desk ask marker changed"
            continue
        append_record(log_path, t)
        if now.get("state") == "live":
            rc, _, err = run(["hc", "kill", addr, "--json"], timeout=60)
            if rc not in (0, 11):
                print(f"FAIL kill {label_name(t)}: {err.strip()[:200]}")
                outcomes[qid] = "failed: kill"
                failures += 1
                continue
        rc, _, err = run(["hc", "rm", addr, "--json"], timeout=60)
        if rc not in (0, 3):
            print(f"FAIL rm {label_name(t)}: {err.strip()[:200]}")
            outcomes[qid] = "failed: rm"
            failures += 1
            continue
        print(f"CLOSED {label_name(t)}")
        outcomes[qid] = "closed"
        if t.get("telegram_link"):
            why = hub_prune(["--address", qid], PRUNE_ONE_TIMEOUT)
            if why:
                print(f"LINK LEFT {label_name(t)}: {LINK_LEFT} ({why})")
                append_note(log_path, f"- {qid} ({t['telegram_link']}): {LINK_LEFT} ({why})")
            else:
                print(f"UNLINKED {label_name(t)}: {t['telegram_link']}")
    why = hub_prune([], PRUNE_ALL_TIMEOUT)
    print(f"Telegram prune on {TELEGRAM_HUB}: " + (f"not done ({why})" if why else "done"))
    print(f"Records: {log_path}")
    return 1 if failures else 0


LINK_LEFT = "Telegram link left; next prune removes it"
PRUNE_ONE_TIMEOUT, PRUNE_ALL_TIMEOUT = 5, 60


def hub_prune(args, timeout):

    try:
        rc, out, err = on_machine(TELEGRAM_HUB, ["herdr-telegram", "prune", *args], timeout=timeout, grace=5)
    except Exception as exc:
        return f"{type(exc).__name__}: {str(exc)[:150]}"
    if rc == 0:
        return None
    text = (err.strip() or out.strip()).splitlines()
    if any("invalid choice" in line for line in text):
        return f"{TELEGRAM_HUB}'s herdr-telegram has no prune"
    return f"rc {rc}: " + (text[-1][:150] if text else "no output")


def append_note(path, line):
    existing = path.read_text() if path.exists() else f"# Closed by sweep.py on {path.stem[7:]}\n\n"
    with path.open("w") as fh:
        fh.write(existing + line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def inventory_before_removal(w, verdict):

    evidence = verdict.get("evidence")
    if (check_w7_only_rebuildable_ignored(evidence, {}) or check_w7_only_rebuildable_ignored(w, {})
            or evidence["ignored_all"] != w["ignored_all"]):
        return False
    if w.get("exists") is False:
        return w.get("prunable") is True and w["ignored_count"] == 0
    if w.get("exists") is not True:
        return False
    try:
        fresh = python_on(w["machine"], HERE / "gather_host.py",
                          {"inventory_path": w["path"], "expand_ignored": INSPECT_IGNORED_DIRS}, timeout=60)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return False
    return check_w7_only_rebuildable_ignored(fresh, {}) is None


def apply_worktrees(g, verdicts, keep_branches=False):
    rows = {(w["machine"], w["path"]): w for w in g["worktrees"]}
    failures, repos = 0, set()
    for v in verdicts:
        w = rows[(v["machine"], v["target"])]
        if v["kind"] != "close" or not w["in_scope"]:
            continue
        m, main = w["machine"], w["repo"]
        if not inventory_before_removal(w, v):
            print(f"KEEP {m}:{w['path']}: W7 ignored inventory not verified safe. Retry later.")
            failures += 1
            continue
        repos.add((m, main))
        if w.get("exists"):
            rc, _, err = on_machine(m, ["git", "-C", main, "worktree", "remove", w["path"]], timeout=120)
            if rc != 0:
                print(f"FAIL remove {m}:{w['path']}: {err.strip()[:200]}")
                failures += 1
                continue
        else:
            on_machine(m, ["git", "-C", main, "worktree", "prune"], timeout=60)
        if w.get("branch") and not keep_branches:
            rc, _, err = on_machine(m, ["git", "-C", main, "branch", "-d", w["branch"]], timeout=60)
            if rc != 0 and "not found" not in err:
                print(f"KEPT BRANCH {m}:{w['branch']}: {err.strip()[:200]}")
        print(f"REMOVED {m}:{w['path']}")
    for m, main in sorted(repos):
        on_machine(m, ["git", "-C", main, "worktree", "prune"], timeout=60)
    return 1 if failures else 0



def main(argv=None):
    if not MACHINES or not HQ:
        raise SystemExit("Private fleet configuration required")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["terminals", "worktrees"])
    p.add_argument("--quiet-hours", type=float, default=12.0)
    p.add_argument("--out", help="write the markdown report here (absolute path)")
    p.add_argument("--json-out", help="also dump gathered facts and verdicts as JSON")
    p.add_argument("--apply", action="store_true", help="act on close verdicts (re-gathers first)")
    p.add_argument("--only", metavar="FILE", help="with --apply: act only on targets listed in FILE (one terminal "
                   "id like model-node/t5d, or machine:/worktree/path, per line) that are still judged close")
    p.add_argument("--record", metavar="FILE", help="terminals --apply: append closed records here "
                   "(default CLOSED-<today>.md beside this script)")
    p.add_argument("--keep-branches", action="store_true", help="worktrees --apply: skip `git branch -d`")
    p.add_argument("--local-machine", metavar="NAME", help="the machine this runs on (default: desk's machine "
                   "name: DESK_MACHINE, ~/.config/desk/machine, else the hostname)")
    p.add_argument("--clear-only", action="store_true", help="terminals: also judge the clear case (done or idle "
                   "for clear_idle_days, nothing open); with --apply, close only those. --apply needs apply_enabled")
    p.add_argument("--apply-when-enabled", action="store_true", help="with --clear-only: --apply if the config's "
                   "apply_enabled is true, else report only (what the schedule runs)")
    p.add_argument("--config", metavar="FILE", help=f"settings (default {CONFIG_PATH}): apply_enabled, "
                   "clear_idle_days, digest_dir")
    p.add_argument("--notify-leads", action="store_true", help="terminals: hc send each desk lead its desk's section")
    p.add_argument("--digest", action="store_true", help="terminals: write one summary line to "
                   "<digest_dir>/sweep-<date>.txt for the owner's digest")
    a = p.parse_args(argv)
    if a.what != "terminals" and (a.clear_only or a.notify_leads or a.digest or a.apply_when_enabled):
        p.error("--clear-only, --apply-when-enabled, --notify-leads and --digest are for terminals")
    if a.apply_when_enabled and not a.clear_only:
        p.error("--apply-when-enabled needs --clear-only")
    global LOCAL
    LOCAL = a.local_machine or local_machine_name()
    cfg = load_config(a.config)
    if a.apply_when_enabled:
        a.apply = a.apply or cfg["apply_enabled"]
    if a.apply and a.clear_only and not cfg["apply_enabled"]:
        print(f"sweep: --apply --clear-only refuses to run: apply_enabled is not true in {cfg['path']} "
              f"(the owner turns it on after one clean week of reports). Nothing gathered or closed.", file=sys.stderr)
        return 2
    only = read_only_list(a.only) if a.only else None
    g = gather_all(a.quiet_hours, with_transcripts=a.what == "terminals")
    clear = None
    if a.what == "terminals":
        verdicts = judge_terminals(g["terminals"], g["ctx"])
        if a.clear_only:
            clear = judge_terminals(g["terminals"], {**g["ctx"], "clear_days": cfg["clear_idle_days"]}, CLEAR_CHECKS)
            g["clear_meta"] = {"days": cfg["clear_idle_days"], "apply_enabled": cfg["apply_enabled"],
                               "config": cfg["path"], "applied": bool(a.apply), "outcomes": {}}
        report = render_terminals(g, verdicts, clear)
    else:
        verdicts = [judge_worktree(w, g["ctx"]) for w in g["worktrees"]]
        report = render_worktrees(g, verdicts)
    if a.out:
        Path(a.out).write_text(report)
    else:
        sys.stdout.write(report)
    if a.json_out:
        dump = {k: v for k, v in g.items() if k != "ctx"}
        dump["verdicts"] = verdicts
        Path(a.json_out).write_text(json.dumps(dump, indent=1, default=str))
    rc = 0
    if a.apply:
        acted, notes = restrict(clear if a.clear_only else verdicts, only)
        for n in notes:
            print(n)
        if a.what == "terminals":
            rc = apply_terminals(g, acted, a.record, (g.get("clear_meta") or {}).get("outcomes"))
        else:
            rc = apply_worktrees(g, acted, a.keep_branches)
    if a.what == "terminals" and (a.clear_only or a.notify_leads or a.digest):
        tail = after_report(g, clear if a.clear_only else verdicts, cfg, a, a.out or "(stdout)")
        if a.out:
            with open(a.out, "a") as fh:
                fh.write(tail)
        else:
            sys.stdout.write(tail)
    return rc


def after_report(g, verdicts, cfg, a, report):

    meta = g.get("clear_meta") or {"days": cfg["clear_idle_days"], "applied": False, "outcomes": {}}
    meta = {**meta, "date": digest_date(),
            "mode": "clear-only applied" if meta.get("applied") else "report only"}
    notices = add_standing_notices(lead_notices(g, verdicts, meta, report), g)
    if a.notify_leads:
        send_notices(notices, g.get("self_id"))
    out = [""] + render_notices(notices, a.notify_leads)
    line = digest_line(g, verdicts, meta, notices, report)
    out += ["## Digest line", "", line, ""]
    if a.digest:
        path, note = write_digest(line, cfg["digest_dir"], meta["date"])
        out += [f"Written to `{path}`." if path else note.capitalize() + ".", ""]
    else:
        out += ["Not written (run without --digest).", ""]
    return "\n".join(out)


if __name__ == "__main__":
    raise SystemExit(main())
