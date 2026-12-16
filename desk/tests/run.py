#!/usr/bin/env python3
'run'
import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEP1, SEP2 = "=" * 70, "-" * 70



SHARD_JOBS = 2


SLICE_SECONDS = 200




SHARD_TIMES = json.loads((HERE / "shard_times.json").read_text())
MODULE_SECONDS = SHARD_TIMES["modules"]
DEFAULT_SECONDS = SHARD_TIMES["default_seconds"]


def seconds(module):
    return MODULE_SECONDS.get(module, DEFAULT_SECONDS)


def units(module):

    count = math.ceil(seconds(module) / SLICE_SECONDS)
    return [module] if count < 2 else [f"{module}@{index}/{count}" for index in range(1, count + 1)]


def unit_seconds(unit):
    module, _, piece = unit.partition("@")
    return seconds(module) / int(piece.partition("/")[2] or 1)


def shards(modules, count):

    ordered = sorted((unit for module in modules for unit in units(module)), key=lambda u: (-unit_seconds(u), u))
    groups = [[] for _ in range(count)]
    weights = [0] * count
    for unit in ordered:
        lightest = min(range(count), key=weights.__getitem__)
        groups[lightest].append(unit)
        weights[lightest] += unit_seconds(unit)
    return groups


def child(unit, verbosity, report):

    module, _, piece = unit.partition("@")
    sys.path.insert(0, str(HERE))
    os.chdir(HERE)
    from isolation import guard, temporary_home

    def cases(suite):
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from cases(test)
            else:
                yield test

    stream = unittest.runner._WritelnDecorator(sys.stderr)
    try:
        result = unittest.TextTestResult(stream, True, verbosity, durations=0)
    except TypeError:
        result = unittest.TextTestResult(stream, True, verbosity)
    result.startTestRun()
    with guard() as violations, temporary_home():
        suite = unittest.defaultTestLoader.loadTestsFromName(module)
        from test_desk import IsolatedCase
        try:
            for test in cases(suite):
                if not isinstance(test, IsolatedCase) and not isinstance(test, unittest.loader._FailedTest):
                    raise AssertionError(f"{test.id()} must inherit IsolatedCase")
            if piece:
                index, count = map(int, piece.split("/"))
                suite = unittest.TestSuite(list(cases(suite))[index - 1::count])
            suite(result)
        except AssertionError:
            result.addError(unittest.FunctionTestCase(lambda: None, description=module), sys.exc_info())
    result.stopTestRun()
    if verbosity > 1:
        stream.flush()

    def blocks(kind, pairs):
        return [{"kind": kind, "test": result.getDescription(t), "text": text} for t, text in pairs]

    Path(report).write_text(json.dumps({
        "run": result.testsRun,
        "failures": blocks("FAIL", result.failures),
        "errors": blocks("ERROR", result.errors) + [
            {"kind": "ERROR", "test": module, "text": message} for message in violations
        ],
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": [result.getDescription(t) for t in result.unexpectedSuccesses],
        "durations": [[str(t), d] for t, d in getattr(result, "collectedDurations", [])],
    }))


def run_module(module, verbosity, tmp, timed=False):
    report = Path(tmp) / f"{module.replace('/', '-')}.json"
    start = time.perf_counter()
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--child", module, "--report", str(report),
                           "-v" if verbosity > 1 else "-q"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        tally = json.loads(report.read_text())
    except (OSError, ValueError):
        tally = {"run": 0, "failures": [], "skipped": 0, "expected_failures": 0, "unexpected_successes": [],
                 "durations": [], "errors": [{"kind": "ERROR", "test": module,
                                              "text": f"{module} exited {proc.returncode} without a report\n"}]}
    if timed:
        sys.stderr.write(f"module seconds: {time.perf_counter() - start:.1f} {module}\n")
        sys.stderr.flush()
    return module, proc.stdout, tally


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("modules", nargs="*")
    ap.add_argument("-q", "--quiet", dest="verbosity", action="store_const", const=0, default=1)
    ap.add_argument("-v", "--verbose", dest="verbosity", action="store_const", const=2)
    ap.add_argument("-j", "--jobs", type=int)
    ap.add_argument("--durations", type=int, metavar="N", help="show the N slowest tests (0 for all)")
    ap.add_argument("--shard", metavar="I/N", help="run shard I of N across all test modules")
    ap.add_argument("--child", help=argparse.SUPPRESS)
    ap.add_argument("--report", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.child:
        child(args.child, args.verbosity, args.report)
        return 0

    jobs = args.jobs
    if jobs is None:
        jobs = os.cpu_count() or 1 if args.shard is None else min(os.cpu_count() or 1, SHARD_JOBS)
    modules = [m.removesuffix(".py") for m in args.modules] or [p.stem for p in HERE.glob("test_*.py")]
    sizes = {}
    for module in modules:
        path = HERE / f"{module}.py"
        sizes[module] = path.stat().st_size if path.exists() else 0

    modules.sort(key=lambda module: (-sizes[module], module))
    if args.shard is not None:
        if args.modules:
            ap.error("--shard cannot be combined with explicit modules")
        try:
            index, count = map(int, args.shard.split("/"))
        except ValueError:
            ap.error("--shard must be I/N, such as 1/3")
        if not 1 <= index <= count <= sum(len(units(module)) for module in modules):
            ap.error("--shard requires 1 <= I <= N <= number of test units (modules and their slices)")
        modules = shards(modules, count)[index - 1]
    else:
        modules = [unit for module in modules for unit in units(module)]
    start = time.perf_counter()
    tallies = []
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max(1, jobs)) as pool:
        for module, output, tally in pool.map(lambda m: run_module(m, args.verbosity, tmp, args.shard is not None), modules):
            if output:
                sys.stderr.write(output)
                sys.stderr.flush()
            tallies.append(tally)
    took = time.perf_counter() - start

    run = sum(t["run"] for t in tallies)
    problems = [b for t in tallies for b in t["errors"]] + [b for t in tallies for b in t["failures"]]
    if args.verbosity > 0 and problems:
        sys.stderr.write("\n")
    for b in problems:
        sys.stderr.write(f"{SEP1}\n{b['kind']}: {b['test']}\n{SEP2}\n{b['text']}\n")
    unexpected = [d for t in tallies for d in t["unexpected_successes"]]
    if unexpected:
        sys.stderr.write(SEP1 + "\nUNEXPECTED SUCCESS: " + "\nUNEXPECTED SUCCESS: ".join(unexpected) + "\n")
    if args.durations is not None:
        slowest = sorted((d for t in tallies for d in t["durations"]), key=lambda d: -d[1])
        sys.stderr.write("\nSlowest test durations\n" + SEP2 + "\n")
        for name, secs in slowest[:args.durations or None]:
            sys.stderr.write(f"{secs:.3f}s".ljust(11) + f"{name}\n")
        sys.stderr.write("\n")
    sys.stderr.write(f"{SEP2}\nRan {run} test{'' if run == 1 else 's'} in {took:.3f}s\n\n")

    failures = sum(len(t["failures"]) for t in tallies)
    errors = sum(len(t["errors"]) for t in tallies)
    skipped = sum(t["skipped"] for t in tallies)
    expected = sum(t["expected_failures"] for t in tallies)
    infos = [f"{k}={v}" for k, v in (("failures", failures), ("errors", errors), ("skipped", skipped),
                                       ("expected failures", expected), ("unexpected successes", len(unexpected)))
             if v]
    ok = not failures and not errors and not unexpected
    if run == 0 and not errors:
        sys.stderr.write("NO TESTS RAN\n")
        return 5
    sys.stderr.write(("OK" if ok else "FAILED") + (f" ({', '.join(infos)})" if infos else "") + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
