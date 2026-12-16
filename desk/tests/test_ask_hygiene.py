# Review source
import json
import time
from unittest.mock import patch

from test_desk import NOW, TmpCase, call, desk
from test_ready_leads import World

DAY = 86_400_000


class AskHygiene(TmpCase, World):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        desk.CONFIG_DIR.mkdir()
        (desk.CONFIG_DIR / desk.ALERT_CONFIG).write_text('{"portal_url": "https://portal.example"}')
        self.a, self.b = [desk.DESK_ROOT / p for p in ("alpha", "beta")]
        for folder in (self.a, self.b):
            self.assertEqual(call("init", str(folder), "--space", "Scratch", "--title", folder.name)[0], 0)
        self.registry = self.tmp / "desks.json"
        self.registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.a)}]}))

    def ask(self, folder, key, question, days=0, **fields):
        folder = folder / "ASKS"
        folder.mkdir(exist_ok=True)
        path = folder / f"{key}.json"
        path.write_text(json.dumps(dict(key=key, question=question, asked_at=desk.iso(NOW - days * DAY),
                                        state="open") | fields))
        return path

    def test_local_cli_flags_clusters_across_and_within_desks_without_editing(self):
        a = self.ask(self.a, "backup-schedule", "Should we reschedule nightly database backups to Wednesday?")
        b = self.ask(self.b, "database-backups", "Reschedule the nightly database backups for Wednesday, please.")
        c = self.ask(self.b, "backup-nightly", "Wednesday: reschedule nightly database backups.")
        self.ask(self.a, "backup-retention", "Should we shorten nightly database backup retention?")
        self.ask(self.b, "finished", "Reschedule the nightly database backups for Wednesday.", state="closed")
        self.ask(self.b, "test-alert", "Reschedule the nightly database backups for Wednesday.", test=True)
        before = [p.read_bytes() for p in (a, b, c)]
        with patch.object(desk, "now_ms", return_value=NOW):
            code, out, err = call("asks", "audit", "--hygiene", "--registry", str(self.registry))
        self.assertEqual(code, 0, err)
        self.assertIn("3 near-duplicate pair(s), 0 stale ask(s)", out)
        self.assertEqual(out.count("](https://portal.example/#a"), 3)
        self.assertNotIn("backup-retention", out)
        self.assertEqual([p.read_bytes() for p in (a, b, c)], before)

    def report(self, *asks):
        snap = {"ok": True, "machine": "hub-node", "path": str(self.a),
                "asks": [dict(state="open", **ask) for ask in asks]}
        return desk.ask_hygiene([snap], NOW)

    def test_distinct_backup_asks_in_same_key_family_do_not_match(self):
        report = self.report(
            dict(key="nightly-backup-schedule", question="Move nightly dumps to Wednesday."),
            dict(key="nightly-backup-window", question="Extend database snapshot retention for compliance."),
        )
        self.assertIn("0 near-duplicate pair(s)", desk.hygiene_lines(report)[0])

    def test_unrelated_fyis_do_not_match_on_boilerplate(self):
        report = self.report(
            dict(key="billing-fyi", kind="fyi", question="FYI: quick status update from the team about billing."),
            dict(key="docs-fyi", kind="fyi", question="FYI: quick status update from the team about documentation."),
        )
        self.assertIn("0 near-duplicate pair(s)", desk.hygiene_lines(report)[0])

    def test_different_pr_numbers_override_shared_key_family_and_block(self):
        report = self.report(*(
            dict(key=f"portal-pr-{topic}", blocks="^review",
                 question=f"Ready to approve and merge reviewed portal fixes after passing regression checks in PR #{pr}?")
            for topic, pr in (("logging", 41), ("layout", 42))
        ))
        self.assertIn("0 near-duplicate pair(s)", desk.hygiene_lines(report)[0])

    def test_500_templated_merges_have_no_duplicate_pairs(self):
        asks = [dict(key=f"merge-{n}", question=f"Approved after passing regression checks. Please merge PR #{n}.")
                for n in range(1, 501)]
        start = time.perf_counter()
        lines = desk.hygiene_lines(self.report(*asks))
        elapsed = time.perf_counter() - start
        self.assertIn("0 near-duplicate pair(s)", lines[0])
        self.assertLess(elapsed, 0.5)

    def test_same_block_and_commit_do_not_make_distinct_decisions_duplicates(self):
        asks = [
            dict(key="upgrade-dependency", blocks="^upgrade", question="Pin aef92dc."),
            dict(key="release-go-ahead", blocks="upgrade", question="Publish aef92dc today?"),
            dict(key="upgrade-alternative", blocks="^upgrade", question="Pin 7384213."),
            dict(key="pin-upgrade", blocks="^upgrade", question="Pin aef92dc."),
        ]
        lines = desk.hygiene_lines(self.report(*asks))
        self.assertIn("1 near-duplicate pair(s)", lines[0])
        self.assertIn("pin-upgrade", lines[2])
        self.assertNotIn("release-go-ahead", lines[2])
        self.assertNotIn("upgrade-alternative", lines[2])

    def test_cli_json_only_shows_top_twenty_clusters_but_counts_all_pairs(self):
        for n in range(22):
            for variant in ("first", "second", "third") if n == 21 else ("first", "second"):
                self.ask(self.a, f"cluster-{n}-{variant}", f"Reconcile invoice #{n}.")
        code, out, err = call("asks", "audit", "--hygiene", "--json", "--registry", str(self.registry))
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["duplicate_pair_count"], 24)
        self.assertEqual(report["omitted_clusters"], 2)
        self.assertEqual(len(report["duplicate_clusters"]), 20)
        self.assertEqual(len(report["duplicate_clusters"][0]), 3)

    def test_master_reports_stale_reasons_and_counts_both_kinds_of_desk(self):
        a = {"ok": True, "machine": "hub-node", "path": str(self.a), "label": "Alpha",
             "status_md": "## Closed this week\n- Ask `decision` from lead: old\n- Rebuild ^item\n"
                          "- Validate [after ask:plan] (done 2026-12-06: not needed) ^validation\n",
             "asks": [
                 {"key": "fyi", "kind": "fyi", "asked_at": desk.iso(NOW - 4 * DAY), "state": "open"},
                 {"key": "decision", "kind": "decision", "asked_at": desk.iso(NOW), "state": "open"},
                 {"key": "plan", "kind": "plan", "asked_at": desk.iso(NOW), "state": "open"},
                 {"key": "hands", "kind": "hands", "asked_at": desk.iso(NOW - 14 * DAY), "state": "open",
                  "blocks": "^item", "question": "Rotate staging database credentials manually."},
                 {"key": "at-limit", "kind": "decision", "asked_at": desk.iso(NOW - 7 * DAY), "state": "open"},
             ]}
        b = {"ok": True, "machine": "remote", "path": str(self.b), "label": "Beta", "pushed": True,
             "asks": [{"key": "hands", "kind": "hands", "state": "open", "asked_at": desk.iso(NOW - 15 * DAY),
                       "question": "Manually rotate staging database credentials.",
                       "hygiene_closed": ["blocked STATUS item closed"]}]}
        out = desk.render_master([a], [], [], NOW, "fixture", pushed=[b]).split("## Ask hygiene")[1]
        self.assertIn("1 near-duplicate pair(s), 5 stale ask(s)", out)
        self.assertIn("STATUS ask line closed", out)
        self.assertIn("blocked STATUS item closed, open longer than 14 days", out)
        self.assertIn("open longer than 3 days", out)
        self.assertIn("`plan`", out)
        self.assertNotIn("`at-limit`", out)

    def test_watch_sends_one_line_per_affected_lead_per_owner_day(self):
        self.registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(p), "local": True}
                                                        for p in (self.a, self.b)]}))
        self.term("t1", role="lead", desk=str(self.a))
        self.term("t2", role="lead", desk=str(self.b))
        self.ask(self.a, "backups", "Reschedule nightly database backups for Wednesday.")
        self.ask(self.b, "database", "Wednesday: reschedule nightly database backups.")
        hq = self.tmp / "hq"
        answers = self.tmp / "portal" / "answers.jsonl"
        for time in (NOW, NOW + 60_000, NOW + DAY):
            desk.watch(self.registry, hq, "hub-node", now=time, answers=answers)
        messages = [json.dumps(row) for row in self.sends() if "ask hygiene" in json.dumps(row)]
        self.assertEqual(len(messages), 4)
        for lead in ("t1", "t2"):
            self.assertEqual(sum(f'"{lead}"' in msg for msg in messages), 2)
        self.assertTrue(all("1 near-duplicate pair(s), 0 stale ask(s)" in msg for msg in messages))
