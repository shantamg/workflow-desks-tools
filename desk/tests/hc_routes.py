# Review source
'hc routes'
import ast
import re

HC_SHELL_SEND = re.compile(r"(?:^|[\s;&|(`'\"])(?:\S*/)?hc\s+(?:-\S+\s+)*send(?:\s|$)")
HC_NAME = re.compile(r"(?i)hc(?:_?(?:bin|path|exe|cmd|tool))?")
SINKS = {"run", "Popen", "call", "check_call", "check_output", "system", "popen", "getoutput", "getstatusoutput",
         "create_subprocess_exec", "create_subprocess_shell", "execv", "execve", "execvp", "execvpe", "execl",
         "execlp", "spawnv", "spawnvp", "spawnl", "spawnlp", "posix_spawn", "posix_spawnp"}
SINK_KEYWORDS = ("args", "cmd", "argv", "command")
HOLE = "X"
STAR = object()
FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
MAX_ALTS, MAX_DEPTH = 4, 3


def _text(node):

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else HOLE for v in node.values)
    return None


def _is_hc(value):
    return isinstance(value, str) and (value == "hc" or value.endswith("/hc"))


def _argv_sends(argv):

    for i, e in enumerate(argv):
        if not _is_hc(e):
            continue
        for f in argv[i + 1:]:
            if f is STAR:
                continue
            if f == "send":
                return True
            if not isinstance(f, str) or not f.startswith("-"):
                break
    return False


def _shell_sends(value):
    if isinstance(value, str):
        return HC_SHELL_SEND.search(value) is not None
    return isinstance(value, tuple) and any(isinstance(e, str) and HC_SHELL_SEND.search(e) for e in value)


def _join(a, b):

    if isinstance(a, str) or isinstance(b, str):
        return (a if isinstance(a, str) else HOLE) + (b if isinstance(b, str) else HOLE)
    if isinstance(a, tuple) or isinstance(b, tuple):
        return (a if isinstance(a, tuple) else (STAR,)) + (b if isinstance(b, tuple) else (STAR,))
    return None


def _filled(text, hole, parts):

    parts = iter(parts)
    return re.sub(hole, lambda m: next((p if isinstance(p, str) else HOLE for p in parts), HOLE), text)


def _pick(alts):

    strings = [a for a in alts if isinstance(a, str)]
    return next((s for s in strings if _is_hc(s) or s == "send"), strings[0] if strings else None)


def _telling(value):

    if isinstance(value, tuple):
        return any(_telling(e) for e in value)
    return isinstance(value, str) and ("hc" in value or "send" in value)


def _call_name(node):
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None


class Scope:


    def __init__(self, events, parent=None, bound=None, cls=None):
        self.events, self.parent, self.bound, self.cls = events, parent, bound or {}, cls


class Routes:
    def __init__(self, source):
        self.tree = ast.parse(source)
        self.funcs, self.attrs, self.scopes, self.folded, self.plain, self.busy = {}, {}, {}, {}, {}, set()
        self.methods, self.bases, self.owner = {}, {}, {}
        classes = [n for n in ast.walk(self.tree) if isinstance(n, ast.ClassDef)]
        for c in classes:
            self.bases[c.name] = [b.id for b in c.bases if isinstance(b, ast.Name)]
            for n in ast.walk(c):
                if isinstance(n, FUNCS):
                    self.owner[id(n)] = c.name
            for n in c.body:
                if isinstance(n, FUNCS):
                    self.methods[(c.name, n.name)] = n
        direct = {id(m) for m in self.methods.values()}
        for node in ast.walk(self.tree):
            if isinstance(node, FUNCS) and id(node) not in direct:
                self.funcs.setdefault(node.name, []).append(node)
        loose = [s for s in self.tree.body if not isinstance(s, (*FUNCS, ast.ClassDef))]
        self.module = Scope(self._events(loose))
        for c in classes:
            self._events([s for s in c.body if not isinstance(s, (*FUNCS, ast.ClassDef))], cls=c.name, own=True)
        for node in ast.walk(self.tree):
            if isinstance(node, FUNCS):
                self.scope(node)

    def chain(self, cls):

        out, todo = [], [cls]
        while todo:
            c = todo.pop(0)
            if c in self.bases and c not in out:
                out.append(c)
                todo += self.bases[c]
        return out

    def receiver(self, node, cls):

        if not isinstance(node, ast.Name):
            return None
        return cls if node.id in ("self", "cls") else node.id if node.id in self.bases else None

    def attr(self, node, sc, depth):
        cls = self.receiver(node.value, sc.cls)
        for c in self.chain(cls) if cls else ():
            if (c, node.attr) in self.attrs:
                return self.fold(self.attrs[(c, node.attr)], self.module, depth)
        return []

    def callees(self, call, sc):

        f = call.func
        if isinstance(f, ast.Name):
            return self.funcs.get(f.id, [])[:2]
        cls = self.receiver(f.value, sc.cls) if isinstance(f, ast.Attribute) else None
        return [self.methods[(c, f.attr)] for c in (self.chain(cls) if cls else ()) if (c, f.attr) in self.methods][:1]

    def _events(self, roots, fn=None, cls=None, own=False):

        events = {}

        def put(target, kind, value):
            if isinstance(target, ast.Name) and own:
                self.attrs.setdefault((cls, target.id), []).append((kind, value))
            elif isinstance(target, ast.Name):
                events.setdefault(target.id, []).append((kind, value))
            elif isinstance(target, ast.Attribute):
                of = self.receiver(target.value, cls)
                if of:
                    self.attrs.setdefault((of, target.attr), []).append((kind, value))
            elif (kind == "set" and isinstance(target, (ast.Tuple, ast.List))
                  and isinstance(value, (ast.Tuple, ast.List)) and len(target.elts) == len(value.elts)):
                for t, v in zip(target.elts, value.elts):
                    put(t, "set", v)

        if fn is not None:
            args = fn.args
            named = args.posonlyargs + args.args
            for a, d in zip(named[len(named) - len(args.defaults):], args.defaults):
                events.setdefault(a.arg, []).append(("set", d))
            for a, d in zip(args.kwonlyargs, args.kw_defaults):
                if d is not None:
                    events.setdefault(a.arg, []).append(("set", d))
        nodes = [n for r in roots for n in ast.walk(r) if hasattr(n, "lineno")]
        for n in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    put(t, "set", n.value)
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                put(n.target, "set", n.value)
            elif isinstance(n, ast.AugAssign) and isinstance(n.op, ast.Add):
                put(n.target, "add", n.value)
            elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args
                  and n.func.attr in ("append", "extend")):
                put(n.func.value, "add" if n.func.attr == "extend" else "push", n.args[-1])
            elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and len(n.args) == 2
                  and n.func.attr == "insert"):
                put(n.func.value, "insert", n)
        return events

    def scope(self, fn, bound=None):
        if id(fn) not in self.scopes:
            cls = self.owner.get(id(fn))
            self.scopes[id(fn)] = Scope(self._events(fn.body, fn, cls), self.module, cls=cls)
        plain = self.scopes[id(fn)]
        return Scope(plain.events, self.module, bound, plain.cls) if bound else plain

    def bind(self, fn, call, sc, depth):

        args, bound = fn.args, {}
        named = [a.arg for a in args.posonlyargs + args.args]
        f = call.func
        if (named and named[0] in ("self", "cls") and isinstance(f, ast.Attribute)
                and not (isinstance(f.value, ast.Name) and f.value.id in self.bases and named[0] == "self")):
            named = named[1:]
        given = [None if isinstance(a, ast.Starred) else self.value(a, sc, depth) for a in call.args]
        for name, alts in zip(named, given):
            if alts:
                bound[name] = alts
        rest = given[len(named):]
        if args.vararg and rest:
            bound[args.vararg.arg] = [tuple(STAR if alts is None else _pick(alts) for alts in rest)]
        for kw in call.keywords:
            alts = self.value(kw.value, sc, depth) if kw.arg else []
            if alts:
                bound[kw.arg] = alts
        return bound

    def fold(self, events, sc, depth):

        key = (id(events), id(sc))
        if key in self.folded:
            return self.folded[key]
        if key in self.busy or depth > 8:
            return []
        self.busy.add(key)
        try:
            bases = [v for kind, node in events if kind == "set" for v in self.value(node, sc, depth + 1)]
            bases = bases[:MAX_ALTS] or [None]
            for kind, node in events:
                if kind == "add":
                    more = self.value(node, sc, depth + 1)
                    bases = [_join(b, more[0] if more else None) for b in bases]
                elif kind == "push":
                    item = _pick(self.value(node, sc, depth + 1))
                    bases = [b if isinstance(b, str) else (b if isinstance(b, tuple) else (STAR,)) + (item,)
                             for b in bases]
                elif kind == "insert":
                    at, item = node.args[0], _pick(self.value(node.args[1], sc, depth + 1))
                    try:
                        spots = [int(ast.literal_eval(at))]
                    except (ValueError, TypeError, SyntaxError):
                        spots = [0, None]
                    grown = []
                    for b in bases:
                        if isinstance(b, str):
                            grown.append(b)
                            continue
                        for spot in spots:
                            argv = list(b) if isinstance(b, tuple) else [STAR]
                            argv.insert(len(argv) if spot is None else spot, item)
                            grown.append(tuple(argv))
                    bases = grown[:MAX_ALTS]
            out = [b for b in bases if b is not None]
        finally:
            self.busy.discard(key)
        if not sc.bound:
            self.folded[key] = out
        return out

    def name(self, name, sc, depth):
        alts = list(sc.bound.get(name) or [])
        events = sc.events.get(name)
        if events:
            alts += self.fold(events, sc, depth)
        elif not alts and sc.parent is not None:
            return self.name(name, sc.parent, depth)
        return alts or (["hc"] if HC_NAME.fullmatch(name) else [])

    def value(self, node, sc, depth=0):

        if node is None or depth > 12:
            return []
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else []
        if isinstance(node, ast.JoinedStr):
            parts = [v.value if isinstance(v, ast.Constant) else _pick(self.value(v.value, sc, depth + 1)) or HOLE
                     for v in node.values]
            return ["".join(p if isinstance(p, str) else HOLE for p in parts)]
        if isinstance(node, (ast.List, ast.Tuple)):
            argv = ()
            for e in node.elts:
                if isinstance(e, ast.Starred):
                    inner = [a for a in self.value(e.value, sc, depth + 1) if isinstance(a, tuple)]
                    argv += inner[0] if inner else (STAR,)
                else:
                    argv += (_pick(self.value(e, sc, depth + 1)),)
            return [argv]
        if isinstance(node, ast.Name):
            return self.name(node.id, sc, depth)
        if isinstance(node, ast.Attribute):
            return self.attr(node, sc, depth) or (["hc"] if HC_NAME.fullmatch(node.attr) else [])
        if isinstance(node, ast.BinOp):
            left, right = self.value(node.left, sc, depth + 1), self.value(node.right, sc, depth + 1)
            if isinstance(node.op, ast.Add):
                both = [_join(a, b) for a in (left or [None])[:2] for b in (right or [None])[:2]]
                return [v for v in both if v is not None]
            if isinstance(node.op, ast.Mod):
                parts = [p for argv in right[:1] for p in (argv if isinstance(argv, tuple) else (argv,))]
                return [_filled(a, r"%[-#0 +]*\d*(?:\.\d+)?[sdr]", parts) for a in left if isinstance(a, str)]
            if isinstance(node.op, ast.Div):
                return [HOLE + "/" + b for b in right if isinstance(b, str)]
            return []
        if isinstance(node, ast.BoolOp):
            return [v for e in node.values for v in self.value(e, sc, depth + 1)][:MAX_ALTS]
        if isinstance(node, ast.IfExp):
            return (self.value(node.body, sc, depth + 1) + self.value(node.orelse, sc, depth + 1))[:MAX_ALTS]
        if isinstance(node, (ast.Await, ast.Starred, ast.NamedExpr)):
            return self.value(node.value, sc, depth + 1)
        if isinstance(node, ast.Call):
            return self.returned(node, sc, depth)
        return []

    def returned(self, node, sc, depth):
        f, name = node.func, _call_name(node)
        if isinstance(f, ast.Attribute):
            base = [s for s in self.value(f.value, sc, depth + 1) if isinstance(s, str)]
            if f.attr == "split" and isinstance(f.value, ast.Name) and f.value.id == "shlex" and node.args:
                return [tuple(s.split()) for s in self.value(node.args[0], sc, depth + 1) if isinstance(s, str)]
            if f.attr == "split" and base and not node.args:
                return [tuple(s.split()) for s in base]
            if f.attr == "join" and base and node.args:
                return [base[0].join(e if isinstance(e, str) else HOLE for e in argv)
                        for argv in self.value(node.args[0], sc, depth + 1) if isinstance(argv, tuple)]
            if f.attr == "format" and base:
                parts = [STAR if isinstance(a, ast.Starred) else _pick(self.value(a, sc, depth + 1)) for a in node.args]
                return [_filled(s, r"\{[^{}]*\}", parts) for s in base]
            if f.attr in ("format_map", "strip", "lstrip", "rstrip") and base:
                return base
        if name in ("list", "tuple") and node.args:
            return [v for v in self.value(node.args[0], sc, depth + 1) if isinstance(v, tuple)]
        out = []
        if depth < MAX_DEPTH:
            for fn in self.callees(node, sc):
                inner = self.scope(fn, self.bind(fn, node, sc, depth + 1))
                for r in ast.walk(fn):
                    if isinstance(r, ast.Return) and r.value is not None:
                        out += self.value(r.value, inner, depth + 4)
        if out:
            return out[:MAX_ALTS]
        for a in node.args:
            for v in self.value(a, sc, depth + 1):
                if _is_hc(v):
                    return [v]
        return []

    def sends(self, roots, sc, depth=0):

        docs = {id(n.body[0].value) for r in roots for n in ast.walk(r)
                if isinstance(n, (*FUNCS, ast.ClassDef, ast.Module)) and n.body
                and isinstance(n.body[0], ast.Expr) and _text(n.body[0].value) is not None}
        for events in sc.events.values():
            if any(isinstance(v, tuple) and _argv_sends(v) for v in self.fold(events, sc, 0)):
                return True
        for node in (n for r in roots for n in ast.walk(r)):
            if isinstance(node, (ast.List, ast.Tuple, ast.BinOp, ast.Call)):
                if any(isinstance(v, tuple) and _argv_sends(v) for v in self.value(node, sc)):
                    return True
            if isinstance(node, (ast.List, ast.Tuple)):
                if any(id(e) not in docs and HC_SHELL_SEND.search(_text(e) or "") for e in node.elts):
                    return True
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            regex = (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                     and node.func.value.id == "re")
            if not regex and any(id(a) not in docs and HC_SHELL_SEND.search(_text(a) or "") for a in node.args):
                return True
            if name in SINKS:
                run = node.args[:1] + [k.value for k in node.keywords if k.arg in SINK_KEYWORDS]
                for v in (v for a in run for v in self.value(a, sc)):
                    if _shell_sends(v) or (isinstance(v, tuple) and _argv_sends(v)):
                        return True
            callees = self.callees(node, sc)
            if not callees:
                callee = (self.value(node.func, sc) if isinstance(node.func, (ast.Name, ast.Attribute, ast.Call))
                          else [])
                if any(_is_hc(c) for c in callee):
                    rest = tuple(STAR if isinstance(a, ast.Starred) else _pick(self.value(a, sc)) for a in node.args)
                    if _argv_sends(("hc", *rest)):
                        return True
            elif depth < MAX_DEPTH:
                for fn in callees:
                    bound = self.bind(fn, node, sc, 0)
                    if not any(_telling(v) for alts in bound.values() for v in alts):
                        continue
                    if id(fn) not in self.plain:
                        self.plain[id(fn)] = None
                        self.plain[id(fn)] = self.sends([fn], self.scope(fn), MAX_DEPTH)
                    if not self.plain[id(fn)] and self.sends([fn], self.scope(fn, bound), depth + 1):
                        return True
        return False


def hc_senders(source, module):

    routes = Routes(source)
    found = set()

    def visit(body, prefix):
        for node in body:
            if isinstance(node, FUNCS):
                if routes.sends([node], routes.scope(node)):
                    found.add(f"{module}:{prefix}{node.name}")
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif routes.sends([node], Scope({}, routes.module)):
                found.add(f"{module}:{prefix or '<module>'}".rstrip("."))
    visit(routes.tree.body, "")
    return found
