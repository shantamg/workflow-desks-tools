#!/usr/bin/env python3
'tooling sync'
import argparse
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from collections import Counter
from pathlib import Path

CONFIG = Path(os.environ.get("TOOLING_SYNC_CONFIG") or Path.home() / ".config/tooling-sync/config.json")
PUSH_OPTION = "tooling-sync"


class SyncError(Exception):
    pass




def load_config(text):
    cfg = json.loads(text)
    for key in ("host", "mirrors", "clones", "hq_prefix", "protected", "repos"):
        if key not in cfg:
            raise SyncError(f"config lacks {key!r}")
    if not cfg["hq_prefix"].endswith("/"):
        raise SyncError("hq_prefix must end with '/'")
    for name in cfg["repos"]:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise SyncError(f"bad repository name {name!r}")
    return cfg


def github_slug(url):

    m = re.match(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/(.+?)(?:\.git)?/?$", url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def origin_branches(refnames):

    out = []
    for ref in refnames:
        if ref.startswith("refs/remotes/origin/"):
            name = ref[len("refs/remotes/origin/"):]
            if name != "HEAD":
                out.append(name)
    return sorted(out)


def mirror_refspecs(origin_names, mirror_heads, hq_prefix):

    github = [n for n in origin_names if not n.startswith(hq_prefix)]
    specs = [f"+refs/remotes/origin/{n}:refs/heads/{n}" for n in github]
    keep = set(github)
    for ref in sorted(mirror_heads):
        name = ref[len("refs/heads/"):]
        if name not in keep and not name.startswith(hq_prefix):
            specs.append(f":refs/heads/{name}")
    return specs


def ref_changes(before, after):

    out = []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        kind = "new" if old is None else "gone" if new is None else "moved"
        out.append((kind, name, old, new))
    return out


def publish_refusal(branch, default, protected, hq_prefix):

    if not branch or branch.startswith(("-", "/")) or ".." in branch or branch.endswith("/"):
        return f"{branch!r} is not a branch name"
    if branch == default:
        return f"{branch} is the default branch"
    for pattern in protected:
        if fnmatch.fnmatchcase(branch, pattern):
            return f"{branch} matches the protected name {pattern!r}"
    if not branch.startswith(hq_prefix):
        return f"only {hq_prefix}* branches come from hub-node; {branch} does not"
    return None


SECRET_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?!ant-)(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("telegram-bot-token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("assigned-secret", re.compile(
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)"
        r"\b[\"']?\s*[:=]\s*[\"'][^\"'\s]{12,}[\"']")),
]
SECRET_FILES = (".env", ".env.*", "*.pem", "*.p12", "*.pfx", "*.key", "id_rsa*", "id_ed25519*", "id_ecdsa*",
                "*credentials*.json", ".netrc", ".npmrc", ".pypirc")
NOT_SECRET_FILES = ("*.example", "*.sample", "*.template", "*.pub")


def scan_patch(patch):

    found = Counter()
    path = None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            path = None if target == "/dev/null" else target[2:] if target.startswith("b/") else target
            if path:
                base = path.rsplit("/", 1)[-1]
                if (any(fnmatch.fnmatchcase(base, p) for p in SECRET_FILES)
                        and not any(fnmatch.fnmatchcase(base, p) for p in NOT_SECRET_FILES)):
                    found[("secret-file-name", path)] += 1
            continue
        if path and line.startswith("+"):
            for name, rx in SECRET_PATTERNS:
                n = len(rx.findall(line))
                if n:
                    found[(name, path)] += n
    return found


HOOK = f"""#!/bin/sh
# Installed by tooling-sync. hub-node may write only refs/heads/{{prefix}}*;
# everything else is GitHub's, written by the Mac's `tooling-sync push`
# (push option {PUSH_OPTION}). A guard against mistakes: anyone on hub-node can
# pass the option.
mac=0
i=0
while [ "$i" -lt "${{GIT_PUSH_OPTION_COUNT:-0}}" ]; do
  eval "o=\\$GIT_PUSH_OPTION_$i"
  [ "$o" = {PUSH_OPTION} ] && mac=1
  i=$((i + 1))
done
while read -r old new ref; do
  case "$ref" in
    refs/heads/{{prefix}}*)
      [ "$mac" = 1 ] && {{ echo "tooling-sync: $ref belongs to hub-node; the Mac does not write it" >&2; exit 1; }} ;;
    *)
      [ "$mac" = 1 ] || {{ echo "refused: from hub-node push only refs/heads/{{prefix}}* (git push origin {{prefix}}<topic>); $ref is GitHub's, synced from the Mac" >&2; exit 1; }} ;;
  esac
done
exit 0
"""


def hook_text(prefix):
    return HOOK.replace("{prefix}", prefix)


def prepare_script(cfg, names):

    hook = hook_text(cfg["hq_prefix"])
    lines = ["set -e", f"mkdir -p \"$HOME\"/{shlex.quote(cfg['mirrors'])}"]
    for n in names:
        m = f"\"$HOME\"/{shlex.quote(cfg['mirrors'])}/{shlex.quote(n)}.git"
        lines += [
            f"m={m}",
            '[ -d "$m" ] || git init -q --bare "$m"',
            'git -C "$m" config receive.advertisePushOptions true',
            f"printf %s {shlex.quote(hook)} > \"$m/hooks/pre-receive.new\"",
            'chmod 755 "$m/hooks/pre-receive.new" && mv "$m/hooks/pre-receive.new" "$m/hooks/pre-receive"',
            f"git -C \"$m\" for-each-ref --format={shlex.quote(n + ' %(objectname) %(refname)')} refs/heads",
        ]
    return "\n".join(lines) + "\n"


def finish_script(cfg, defaults):

    prefix = cfg["hq_prefix"]
    lines = ["set -e", f"mkdir -p \"$HOME\"/{shlex.quote(cfg['clones'])}"]
    for n, default in defaults.items():
        lines += [
            f"n={shlex.quote(n)}; d={shlex.quote(default)}",
            f"m=\"$HOME\"/{shlex.quote(cfg['mirrors'])}/$n.git; c=\"$HOME\"/{shlex.quote(cfg['clones'])}/$n",
            'git -C "$m" symbolic-ref HEAD "refs/heads/$d"',
            'if [ ! -e "$c" ]; then git clone -q "$m" "$c"; echo "$n: cloned to $c"; fi',
            'if [ "$(git -C "$c" remote get-url origin 2>/dev/null)" != "$m" ]; then',
            '  echo "$n: WARNING $c is not a clone of $m; left alone"',
            'else',
            f"  git -C \"$c\" config remote.origin.push {shlex.quote(f'refs/heads/{prefix}*:refs/heads/{prefix}*')}",
            '  git -C "$c" fetch -q --prune origin',
            '  git -C "$c" remote set-head origin "$d" >/dev/null',
            '  cur=$(git -C "$c" symbolic-ref --short -q HEAD || true)',
            '  behind=$(git -C "$c" rev-list --count "HEAD..origin/$d" 2>/dev/null || echo 0)',
            '  if [ "$behind" != 0 ]; then',
            '    if [ "$cur" = "$d" ] && [ -z "$(git -C "$c" status --porcelain)" ]; then',
            '      git -C "$c" merge -q --ff-only "origin/$d" && echo "$n: clone $d fast-forwarded $behind commits"',
            '    else echo "$n: clone is on ${cur:-a detached HEAD} or dirty; $d not fast-forwarded ($behind behind origin/$d)"; fi',
            '  fi',
            'fi',
        ]
    return "\n".join(lines) + "\n"


def collect_script(cfg, names):

    prefix = cfg["hq_prefix"]
    spec = shlex.quote(f"+refs/heads/{prefix}*:refs/heads/{prefix}*")
    lines = []
    for n in names:
        c = f"\"$HOME\"/{shlex.quote(cfg['clones'])}/{shlex.quote(n)}"
        lines.append(f"if [ -d {c}/.git ]; then git -C {c} push -q --prune origin {spec} || echo "
                     f"{shlex.quote(n + ': WARNING collecting hq branches failed')}; fi")
    return "\n".join(lines) + "\n"


def porcelain_counts(text):

    c = Counter()
    for line in text.splitlines():
        if "\t" in line and line[:1] in " +-*!=":
            c[line[:1]] += 1
    return c




def run(argv, cwd=None, input=None, check=True, timeout=300):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    proc = subprocess.run(argv, cwd=cwd, input=input, capture_output=True, text=True, timeout=timeout, env=env)
    if check and proc.returncode != 0:
        raise SyncError(f"{' '.join(argv[:4])}... failed: {(proc.stderr or proc.stdout).strip()[:400]}")
    return proc


def git(clone, *argv, check=True, timeout=300):
    return run(["git", "-C", str(clone), *argv], check=check, timeout=timeout)


def ssh(cfg, script):
    return run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", cfg["host"], "sh", "-s"],
               input=script, timeout=600)


def clone_path(cfg, name):
    return Path(os.path.expanduser(cfg["repos"][name]))


def mirror_url(cfg, name):
    return f"{cfg['host']}:{cfg['mirrors']}/{name}.git"


def default_branch(clone):
    proc = git(clone, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD", check=False)
    if proc.returncode == 0 and proc.stdout.strip().startswith("origin/"):
        return proc.stdout.strip()[len("origin/"):]
    proc = git(clone, "ls-remote", "--symref", "origin", "HEAD", timeout=60)
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD", proc.stdout, re.M)
    if not m:
        raise SyncError(f"{clone}: cannot tell GitHub's default branch")
    return m.group(1)


def refs_under(clone, prefix):
    out = git(clone, "for-each-ref", "--format=%(objectname) %(refname)", prefix).stdout
    return {ref[len(prefix):]: sha for sha, ref in (l.split(" ", 1) for l in out.splitlines() if l)}


def selected(cfg, names):
    unknown = [n for n in names if n not in cfg["repos"]]
    if unknown:
        raise SyncError(f"not in {CONFIG}: {', '.join(unknown)}")
    return names or list(cfg["repos"])


def cmd_push(cfg, names):
    names = selected(cfg, names)
    defaults, origins = {}, {}
    for n in names:
        clone = clone_path(cfg, n)
        git(clone, "fetch", "-q", "--prune", "origin", timeout=300)
        defaults[n] = default_branch(clone)
        refs = git(clone, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/").stdout.split()
        origins[n] = origin_branches(refs)
    heads = {n: [] for n in names}
    for line in ssh(cfg, prepare_script(cfg, names)).stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] in heads:
            heads[parts[0]].append(parts[2])
    for n in names:
        specs = mirror_refspecs(origins[n], heads[n], cfg["hq_prefix"])
        proc = git(clone_path(cfg, n), "push", "--porcelain", "-o", PUSH_OPTION, mirror_url(cfg, n), *specs,
                   check=False, timeout=600)
        c = porcelain_counts(proc.stdout)
        if proc.returncode != 0:
            raise SyncError(f"{n}: push to the mirror failed: {(proc.stderr or proc.stdout).strip()[:400]}")
        changed = c[" "] + c["+"] + c["*"]
        print(f"{n}: mirror has GitHub's {len([s for s in specs if s.startswith('+')])} branches "
              f"({changed} updated, {c['-']} deleted, default {defaults[n]})")
    for line in ssh(cfg, finish_script(cfg, defaults)).stdout.splitlines():
        print(line)
    return 0


def cmd_pull(cfg, names):
    names = selected(cfg, names)
    for line in ssh(cfg, collect_script(cfg, names)).stdout.splitlines():
        print(line)
    prefix = cfg["hq_prefix"]
    total = 0
    for n in names:
        clone = clone_path(cfg, n)
        before = refs_under(clone, "refs/remotes/hq/")
        git(clone, "fetch", "-q", "--prune", "--no-tags", mirror_url(cfg, n),
            f"+refs/heads/{prefix}*:refs/remotes/hq/{prefix}*", timeout=300)
        after = refs_under(clone, "refs/remotes/hq/")
        changes = ref_changes(before, after)
        default = None
        for kind, name, old, new in changes:
            total += 1
            if kind == "gone":
                print(f"{n}: gone   hq/{name} (was {old[:9]})")
                continue
            default = default or default_branch(clone)
            ahead = git(clone, "rev-list", "--count", f"origin/{default}..{new}", check=False).stdout.strip() or "?"
            subject = git(clone, "log", "-1", "--format=%s", new).stdout.strip()
            moved = f" from {old[:9]}" if old else ""
            print(f"{n}: {kind:6} hq/{name} at {new[:9]}{moved}, {ahead} commits ahead of origin/{default}: {subject}")
    if not total:
        print("no new or moved hq branches")
    return 0


def cmd_publish(cfg, name, branch):
    selected(cfg, [name])
    clone = clone_path(cfg, name)
    git(clone, "fetch", "-q", "--prune", "origin", timeout=300)
    default = default_branch(clone)
    why = publish_refusal(branch, default, cfg["protected"], cfg["hq_prefix"])
    if why:
        raise SyncError(f"refused: {why}")
    hq_ref = f"refs/remotes/hq/{branch}"
    if git(clone, "rev-parse", "--verify", "-q", hq_ref, check=False).returncode != 0:
        raise SyncError(f"{name}: hq/{branch} is not fetched; run `tooling-sync pull {name}` first")
    sha = git(clone, "rev-parse", hq_ref).stdout.strip()
    slug = github_slug(git(clone, "remote", "get-url", "origin").stdout)
    if not slug:
        raise SyncError(f"{name}: origin is not a GitHub URL")
    gh_ref = f"refs/remotes/origin/{branch}"
    on_github = git(clone, "rev-parse", "--verify", "-q", gh_ref, check=False)
    if on_github.returncode == 0:
        gh_sha = on_github.stdout.strip()
        prot = run(["gh", "api", f"repos/{slug}/branches/{branch}", "--jq", ".protected"], check=False, timeout=60)
        if prot.stdout.strip() == "true":
            raise SyncError(f"refused: {branch} is protected on GitHub")
        if gh_sha != sha and git(clone, "merge-base", "--is-ancestor", gh_sha, sha, check=False).returncode != 0:
            raise SyncError(f"refused: hq/{branch} ({sha[:9]}) is not a fast-forward of GitHub's {branch} ({gh_sha[:9]})")
    else:
        gh_sha = None
    commits = git(clone, "rev-list", "--count", sha, "--not", "--remotes=origin").stdout.strip()
    patch = git(clone, "log", "-p", "--no-color", "--no-ext-diff", "--format=commit %H", sha,
                "--not", "--remotes=origin").stdout
    found = scan_patch(patch)
    if found:
        print(f"secret scan: {sum(found.values())} matches in {len({p for _, p in found})} files "
              f"over {commits} commits (pattern, count, path):")
        for (pattern, path), count in sorted(found.items()):
            print(f"  {pattern}\t{count}\t{path}")
        raise SyncError("refused: the secret scan matched. Inspect with "
                        f"`git -C {clone} log -p {hq_ref} --not --remotes=origin`; publish by hand if it is a false positive.")
    print(f"secret scan: 0 matches over {commits} new commits")
    if gh_sha == sha:
        print(f"{name}: GitHub's {branch} is already at {sha[:9]}; nothing pushed")
    else:
        proc = git(clone, "push", "--porcelain", "origin", f"{sha}:refs/heads/{branch}", check=False, timeout=300)
        if proc.returncode != 0:
            raise SyncError(f"push to GitHub failed: {(proc.stderr or proc.stdout).strip()[:400]}")
        print(f"{name}: pushed {sha[:9]} to GitHub {slug} {branch}")
    print("Open the draft pull request (title and body are yours to write):")
    print(f"  gh pr create --draft --repo {slug} --base {default} --head {branch} --title '<type(scope): subject>' --body-file <body.md>")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="tooling-sync", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="verb", required=True)
    for verb in ("push", "pull"):
        s = sub.add_parser(verb)
        s.add_argument("repos", nargs="*")
    s = sub.add_parser("publish")
    s.add_argument("repo")
    s.add_argument("branch")
    args = p.parse_args(argv)
    try:
        cfg = load_config(CONFIG.read_text())
        if args.verb == "push":
            return cmd_push(cfg, args.repos)
        if args.verb == "pull":
            return cmd_pull(cfg, args.repos)
        return cmd_publish(cfg, args.repo, args.branch)
    except (SyncError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"tooling-sync: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
