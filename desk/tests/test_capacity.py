# Review source
'test capacity'
import json
import os
import stat
import sys
import unittest

from test_desk import NOW, IsolatedCase, TmpCase, call, desk
from test_roles_decisions import SpawnBase

HOUR = 3_600_000
FAKE_GATE = r"""
import json, os, sys
if sys.argv[1:2] != ["metrics"]:
    sys.exit(2)
f = os.path.join(os.environ["FAKE_GATE"], os.environ.get("DESK_MACHINE", "?") + ".json")
if not os.path.exists(f):  # an older gate: argparse refuses the command
    sys.stderr.write("gate: error: argument cmd: invalid choice: 'metrics'\n")
    sys.exit(2)
with open(os.path.join(os.environ["FAKE_GATE"], "calls.log"), "a") as log:
    log.write(json.dumps([os.environ.get("DESK_MACHINE")] + sys.argv[1:]) + "\n")
sys.stdout.write(open(f).read())
"""


def journal(d):
    f = d / desk.STATUS_JOURNAL
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []


def at(ms):
    return desk.iso(ms)


def metrics(**over):

    s = lambda p50, p90, mx, n=10: {"n": n, "p50": p50, "p90": p90, "max": mx}
    base = {"host": "x", "since": "7d", "events": 500,
            "admit": {"heavy": {"outcomes": {"admitted": 40, "refused": 2}, "wait_s": s(5, 120, 300)},
                      "spawn": {"outcomes": {"admitted": 9}, "wait_s": s(0, 30, 45)}},
            "refusal_reasons": {"slots_full": 2},
            "runs": {"placement": {"local": 30, "remote:model-node": 10}, "failed": 1, "oom": 0,
                     "run_s": s(60, 400, 900), "cpu_s": s(30, 200, 500)},
            "remote": {"target": {"model-node": 10}, "pick": {"first_free": 10}, "path_error": {"none": 10},
                       "upload_s": s(1, 3, 4), "remote_wait_s": s(0, 2, 5)},
            "spawn": {"outcomes": {"started": 9}, "retried": 0, "since_first_s_started": s(0, 0, 0)},
            "sample": {"n": 1440, "cpu_busy_pct": s(35, 70, 95), "steal_pct": s(0.1, 0.4, 2),
                       "psi_some_avg60_app": s(3, 12, 40), "psi_some_avg60_host": s(4, 15, 44),
                       "sessions_working": s(3, 6, 9), "heavy_used": s(1, 2, 2)}}
    base.update(over)
    return base


class ItemFlowRecords(SpawnBase):
    def setUp(self):
        super().setUp()
        self.cd(self.d)

    def test_kind_is_on_every_add_record_and_defaults_to_work(self):
        self.assertEqual(call("status", "add", "--section", "Next", "--id", "w1", "build it")[0], 0)
        self.assertEqual(call("status", "add", "--section", "Next", "--id", "f1", "--kind", "fyi",
                              "answered the owner")[0], 0)
        self.assertEqual([(j["id"], j["kind"]) for j in journal(self.d) if j["cmd"] == "add"],
                         [("w1", "work"), ("f1", "fyi")])
        with self.assertRaises(SystemExit):
            call("status", "add", "--section", "Next", "--kind", "chore", "x")
        with self.assertRaises(desk.DeskError):
            desk.status_add(self.d, "Next", "x", kind="chore")

    def owner_note(self, nonce, created="2026-12-05T20:54:59Z"):
        inbox = desk.DESK_ROOT / "hq" / "INBOX" / "triaged"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"2026-12-05-owner-measure-the-load-{nonce}.md").write_text(
            f"---\ntitle: Voice memo\nfrom: owner\ncreated: {created}\nkind: note\n---\nmeasure it\n")

    def test_from_note_keeps_the_note_and_its_created_time(self):
        self.owner_note("d4cb20")
        code, out, err = call("status", "add", "--section", "Now", "--id", "cap", "--from-note", "d4cb20",
                              "Capacity study")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("WARNING", out)
        (rec,) = [j for j in journal(self.d) if j["cmd"] == "add"]
        self.assertEqual((rec["from_note"], rec["note_created"], rec["kind"]),
                         ("d4cb20", "2026-12-05T20:54:59Z", "work"))

    def test_an_unknown_note_still_adds_the_line_and_says_so(self):
        (desk.DESK_ROOT / "hq" / "INBOX").mkdir(parents=True)
        code, out, _ = call("status", "add", "--section", "Now", "--id", "cap", "--from-note", "abcdef", "x")
        self.assertEqual(code, 0)
        self.assertIn("WARNING: --from-note abcdef: HQ has no owner note", out)
        (rec,) = [j for j in journal(self.d) if j["cmd"] == "add"]
        self.assertEqual(rec["from_note"], "abcdef")
        self.assertNotIn("note_created", rec)

    def test_a_malformed_note_id_is_refused_and_nothing_is_added(self):
        code, _, err = call("status", "add", "--section", "Now", "--from-note", "note-1", "x")
        self.assertEqual(code, 2)
        self.assertIn("--from-note takes the note's id", err)
        self.assertNotIn("x", call("status", "show", "--section", "Now")[1].replace("Now", ""))

    def test_spawn_with_item_writes_a_start_record_and_labels_the_terminal(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "build the cache")
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "kv4c", "build it")
        self.assertEqual((code, err), (0, ""))
        (start,) = [j for j in journal(self.d) if j["cmd"] == "start"]
        self.assertEqual({k: start[k] for k in ("id", "term", "role", "machine")},
                         {"id": "kv4c", "term": "t40", "role": "worker", "machine": "hub-node"})
        self.assertEqual(self.labels("t40")["item"], "kv4c")

    def test_spawn_item_takes_a_leading_caret(self):
        call("status", "add", "--section", "Next", "--id", "kv4c", "build the cache")
        code, out, err = self.spawn("--role", "worker", "--name", "w-1", "--item", "^kv4c", "build it")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([j["id"] for j in journal(self.d) if j["cmd"] == "start"], ["kv4c"])
        self.assertEqual(self.labels("t40")["item"], "kv4c")

    def test_spawn_without_item_writes_no_start_record(self):
        self.assertEqual(self.spawn("--role", "worker", "--name", "w-1", "look around")[0], 0)
        self.assertEqual([j for j in journal(self.d) if j["cmd"] == "start"], [])


class ItemFlow(IsolatedCase):
    def test_flow_times_counts_and_workers(self):
        t0 = NOW - 6 * 24 * HOUR
        rows = [
            {"at": at(t0), "cmd": "add", "id": "a", "kind": "work", "note_created": at(t0 - HOUR)},
            {"at": at(t0 + 2 * HOUR), "cmd": "start", "id": "a"},
            {"at": at(t0 + 3 * HOUR), "cmd": "start", "id": "a"},
            {"at": at(t0 + 6 * HOUR), "cmd": "done", "id": "a"},
            {"at": at(t0), "cmd": "add", "id": "b", "kind": "work"},
            {"at": at(t0 + 4 * HOUR), "cmd": "start", "id": "b"},
            {"at": at(t0 + 24 * HOUR), "cmd": "done", "id": "b"},
            {"at": at(t0), "cmd": "add", "id": "f", "kind": "fyi"},
            {"at": at(t0 + HOUR), "cmd": "done", "id": "f"},
            {"at": at(NOW - 30 * 24 * HOUR), "cmd": "add", "id": "old"},
            {"at": at(NOW - 29 * 24 * HOUR), "cmd": "done", "id": "old"},
            "not json",
        ]
        text = "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows)
        f = desk.item_flow(text, NOW - 7 * 24 * HOUR, NOW)
        self.assertEqual(f["note_to_item_s"], {"n": 1, "p50": 3600, "p90": 3600, "max": 3600})
        self.assertEqual(f["item_to_start_s"]["n"], 2)
        self.assertEqual((f["item_to_start_s"]["p50"], f["item_to_start_s"]["max"]), (3 * 3600, 4 * 3600))
        self.assertEqual((f["start_to_done_s"]["p50"], f["start_to_done_s"]["max"]), (12 * 3600, 20 * 3600))
        self.assertEqual((f["done"], f["done_within_8h"], f["fyi_done"]), (2, 1, 1))
        self.assertEqual(f["workers_per_item"], {"n": 2, "mean": 1.5, "max": 2})

    def test_only_closed_items_with_an_add_count_as_done(self):
        t0 = NOW - 2 * 24 * HOUR
        rows = [
            {"at": at(t0), "cmd": "add", "section": "Next", "id": "a", "kind": "work"},
            {"at": at(t0 + HOUR), "cmd": "done", "section": "Next", "id": "a"},

            {"at": at(t0 + HOUR), "cmd": "done", "section": "Live sessions", "id": "w-1-t40"},

            {"at": at(t0 + HOUR), "cmd": "done", "section": "Now", "id": "legacy"},
        ]
        f = desk.item_flow("\n".join(json.dumps(r) for r in rows), NOW - 7 * 24 * HOUR, NOW)
        self.assertEqual((f["done"], f["done_within_8h"], f["fyi_done"]), (1, 1, 0))

    def test_spread_median_of_an_even_count_averages_the_middle_two(self):
        self.assertEqual(desk.spread([1, 2, 3, 10]), {"n": 4, "p50": 2.5, "p90": 10, "max": 10})
        self.assertEqual(desk.spread([4, 1, 7])["p50"], 4)
        self.assertEqual(desk.spread([]), {"n": 0, "p50": None, "p90": None, "max": None})


class CapacityReport(TmpCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.gate_dir = self.tmp / "gate"
        self.gate_dir.mkdir()
        gate = self.tmp / "bin" / "fake-gate"
        gate.write_text(f"#!{sys.executable}\n" + FAKE_GATE)
        gate.chmod(gate.stat().st_mode | stat.S_IEXEC)
        os.environ["FAKE_GATE"] = str(self.gate_dir)
        self._gate = desk.REMOTE_GATE
        desk.REMOTE_GATE = str(gate)

        self.remote_root = self.tmp / "remote-desks"
        os.environ["DESK_ROOT"] = str(self.remote_root)
        self.d = desk.DESK_ROOT / "tooling"
        call("init", str(self.d), "--space", "Tooling", "--title", "tooling")
        self.machines([("model-node", "connected"), ("lab-node", "connected"), ("mac", "disconnected")])

    def tearDown(self):
        desk.REMOTE_GATE = self._gate
        super().tearDown()

    def machines(self, ms):
        (self.world / "ls.json").write_text(json.dumps(
            {"machines": [{"name": n, "state": s} for n, s in ms], "terminals": []}))

    def gate(self, machine, data):
        (self.gate_dir / f"{machine}.json").write_text(json.dumps(data))

    def report(self, *argv):
        return call("capacity", "report", "--desk", str(self.d), *argv)

    def week_file(self):
        return self.d / "projects" / "capacity" / "weekly" / f"{desk.iso_week(desk.now_ms())}.md"

    def test_rows_per_machine_and_desk_and_missing_metrics_degrade(self):
        self.gate("hub-node", metrics())
        self.gate("model-node", metrics(runs={"placement": {"local": 12}}))

        remote = self.remote_root / "sample" / "app"
        call("init", str(remote), "--space", "Sample", "--title", "app")
        t = desk.now_ms() - 2 * HOUR
        (remote / desk.STATUS_JOURNAL).write_text(
            json.dumps({"at": at(t), "cmd": "add", "id": "x", "kind": "work"}) + "\n"
            + json.dumps({"at": at(t + HOUR), "cmd": "start", "id": "x"}) + "\n")
        code, out, err = self.report()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 of 4 machines with metrics", out)
        text = self.week_file().read_text()
        self.assertIn("| hub-node | 7d to ", text)
        self.assertIn("local 30, remote:model-node 10", text)
        self.assertIn("heavy 0.1m / 2.0m; spawn 0.0m / 0.5m", text)
        self.assertIn("| model-node | 7d to ", text)
        self.assertIn("- lab-node: no metrics yet (its gate has no `metrics`)", text)
        self.assertIn("- mac: no metrics: not connected", text)
        self.assertIn("| Tooling / tooling | hub-node |", text)

        self.assertIn("| Sample / app | model-node | – (0) | 1.0 / 1.0 (1) |", text)
        self.assertIn("None tripped.", text)
        calls = [json.loads(l) for l in (self.gate_dir / "calls.log").read_text().splitlines()]
        self.assertEqual(sorted(c[0] for c in calls), ["hub-node", "model-node"])
        self.assertTrue(all(c[1:] == ["metrics", "--since", "7d", "--json"] for c in calls))

    def test_no_gate_at_all_says_no_metrics_yet(self):
        self.machines([])
        desk.REMOTE_GATE = str(self.tmp / "no-such-gate")
        code, out, _ = self.report("--since", "24h")
        self.assertEqual(code, 0)
        self.assertIn("0 of 1 machines with metrics", out)
        self.assertIn("- hub-node: no metrics yet", self.week_file().read_text())

    def test_tsv_row_is_replaced_for_the_same_week_and_out_moves_the_report(self):
        self.machines([])
        self.gate("hub-node", metrics())
        out_path = self.tmp / "elsewhere" / "r.md"
        self.assertEqual(self.report("--out", str(out_path))[0], 0)
        self.assertEqual(self.report("--out", str(out_path))[0], 0)
        self.assertTrue(out_path.is_file())
        rows = (self.d / "projects" / "capacity" / "weekly.tsv").read_text().splitlines()
        self.assertEqual(rows[0], desk.CAPACITY_TSV_HEAD)
        self.assertEqual(len(rows), 2)
        cells = dict(zip(rows[0].split("\t"), rows[1].split("\t")))
        self.assertEqual((cells["machines_with_metrics"], cells["runs"], cells["hq_wait_p90_s"], cells["signals"]),
                         ("1", "40", "120", "0"))

    def test_signals_trip_and_notify_opens_one_fyi_ask(self):
        self.machines([("model-node", "connected")])
        slow = metrics()
        slow["admit"]["heavy"]["wait_s"] = {"n": 5, "p50": 300, "p90": 900, "max": 1200}
        slow["by_day"] = {"2026-12-01": dict(metrics(), admit={"spawn": {
            "outcomes": {"refused": 30}, "wait_s": {"n": 0}, "refused_wait_s": {"sum": 4500}}})}
        self.gate("hub-node", slow)
        bad = metrics(remote={"path_error": {"none": 90, "lost_contact": 3}})
        bad["sample"]["heavy_busy_pct_hour_max"] = 92
        self.gate("model-node", bad)
        code, out, err = self.report("--notify")
        self.assertEqual((code, err), (0, ""), out)
        text = self.week_file().read_text()
        for signal in ("hub-node: heavy wait p90 15 min", "hub-node: spawn refusals cost 75 min on 2026-12-01",
                       "model-node: remote path errors 3 of 40 runs (8%)",
                       "model-node: heavy slots 92% busy in one hour: add slots or a machine"):
            self.assertIn(f"- {signal}", text)
        self.assertIn("| hub-node | 2026-12-01 |", text)
        key = f"capacity-{desk.iso_week(desk.now_ms()).lower()}"
        ask = json.loads((self.d / desk.ASKS_DIR / f"{key}.json").read_text())
        self.assertTrue(ask["question"].startswith("Capacity FYI, week "))
        self.assertIn("model-node: heavy slots 92% busy", ask["question"])
        self.assertTrue(desk.is_fyi_options(ask["options"]))

        (self.d / desk.ASKS_DIR / f"{key}.json").unlink()
        self.assertEqual(self.report()[0], 0)
        self.assertFalse((self.d / desk.ASKS_DIR / f"{key}.json").exists())

    def test_without_hc_the_report_names_it_and_covers_this_machine(self):
        self.gate("hub-node", metrics())
        real = desk.run

        def no_hc(argv, timeout=90):
            if argv[:1] == ["hc"]:
                raise FileNotFoundError(2, "No such file or directory", "hc")
            return real(argv, timeout)
        desk.run = no_hc
        try:
            code, out, err = self.report()
        finally:
            desk.run = real
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 of 1 machines with metrics", out)
        text = self.week_file().read_text()
        self.assertIn("| hub-node | 7d to ", text)
        self.assertIn("- other machines: not in this report: hc missing", text)

    def test_a_failing_hc_ls_is_named(self):
        (self.world / "ls.json").write_text("not json")
        self.gate("hub-node", metrics())
        self.assertEqual(self.report()[0], 0)
        self.assertIn("- other machines: not in this report: `hc ls --json` failed", self.week_file().read_text())

    def test_bad_since_is_refused(self):
        code, _, err = self.report("--since", "a week")
        self.assertEqual(code, 2)
        self.assertIn("--since is a span", err)


if __name__ == "__main__":
    unittest.main()
