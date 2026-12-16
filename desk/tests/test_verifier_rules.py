'test verifier rules'
import json
import os
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_ready_leads import World, set_workers
from test_roles_decisions import SpawnBase

GIT_ID = ("-c", "user.email=t@t", "-c", "user.name=t")


class VerifierRulesBase(SpawnBase, World):
    def setUp(self):
        super().setUp()
        set_workers(self.d, 6)
        self.term("t30", name="builder", role="worker", desk=str(self.d))
        self.get("t30", created_ms=NOW - 60_000)
        self.worker_row("t30", "builder")
        code, _, err = call("status", "add", "--section", "Now", "--desk", str(self.d), "--id", "build", "Build PR #7")
        self.assertEqual(code, 0, err)
        self.main = self.commit("README", "main\n", "init readme")
        self.git("checkout", "-q", "-b", "topic")
        self.head = self.commit("feature.txt", "feature\n", "the change")
        self.git("checkout", "-q", "main")
        os.environ["HC_TERMINAL_ID"] = "t30"

    def git(self, *argv, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), *GIT_ID, *argv], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, path, text, message, cwd=None):
        (Path(cwd or self.repo) / path).write_text(text)
        self.git("add", path, cwd=cwd)
        self.git("commit", "-q", "-m", message, cwd=cwd)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def journal(self, cmd):
        path = self.d / desk.STATUS_JOURNAL
        rows = map(json.loads, path.read_text().splitlines()) if path.exists() else []
        return [r for r in rows if r.get("cmd") == cmd]

    def verifier(self, *args, name="verify-build", agent="codex", head=None):
        os.environ["HC_TERMINAL_ID"] = "t30"
        return self.spawn("--role", "worker", "--agent", agent, "--name", name, "--item", "build",
                          "--head", head or self.head, *args, "Check PR #7")

    def started(self, *args, **kw):
        code, out, err = self.verifier(*args, **kw)
        self.assertEqual(code, 0, err)
        tid = re.search(rf"\({re.escape(desk.machine_name())}/(t\w+)\)", out)[1]
        self.get(tid, pid=4242, parent="t30", status={"state": "idle"}, status_ms=NOW, draft=False)
        return tid, out

    def checkout(self, sha):

        folder = self.tmp / f"checkout-{sha[:7]}"
        if folder.exists():
            return folder
        subprocess.run(["git", "clone", "-q", str(self.repo), str(folder)], check=True, capture_output=True)
        self.git("checkout", "-q", sha, cwd=folder)
        return folder

    def verdict(self, tid, verdict, *args, cwd=None):
        self.cd(cwd or self.checkout(self.head))
        os.environ["HC_TERMINAL_ID"] = tid
        with patch.object(desk, "process_ancestors", return_value=[4242]):
            return call("verdict", "^build", "--verdict", verdict, "--note", "#7 42 tests", *args)


class ResumeVerifier(VerifierRulesBase):
    def resume(self, old, new, name="verify-build"):
        self.term(new, name=name, agent__resumed_from=old)
        self.get(new, pid=4242)
        desk.carry_resumed(self.d, new)

    def finished_verifier(self):
        old, _ = self.started()
        self.term(old, state="finished", name="verify-build", **self.labels_of(old))
        return old

    def test_resumed_verifier_can_file_a_verdict_on_the_same_pin(self):
        old = self.finished_verifier()
        self.resume(old, "t51")
        code, _, err = self.verdict("t51", "CHANGES", cwd=self.checkout(self.main))
        self.assertEqual(code, 2)
        self.assertIn(f"pinned head is {self.head}", err)
        code, _, err = self.verdict("t51", "CHANGES")
        self.assertEqual(code, 0, err)
        start, = self.journal("verifier-start")
        verdict, = self.journal("verifier-verdict")
        for key in ("attempt", "item", "head"):
            self.assertEqual(verdict[key], start[key])
        self.assertEqual(verdict["terminal"], f"{desk.machine_name()}/t51")

    def test_second_resume_of_the_same_terminal_gets_no_pin(self):
        old = self.finished_verifier()
        self.resume(old, "t51")
        self.get("t51", state="finished")
        self.resume(old, "t52")
        self.assertNotIn("item", self.labels_of("t52"))
        self.assertNotIn(desk.VERIFY_ATTEMPT, self.labels_of("t52"))
        code, _, err = self.verdict("t52", "CHANGES")
        self.assertEqual(code, 2)
        self.assertIn("needs the item pinned by desk spawn", err)

    def test_non_verifier_resume_keeps_the_existing_labels(self):
        self.term("t30", state="finished", name="builder", role="worker",
                  desk=str(self.d), space="Scratch", item="build")
        self.resume("t30", "t51", name="builder")
        self.assertEqual(self.labels_of("t51"), {"agent.resumed_from": "t30", "role": "worker",
                                               "desk": str(self.d), "space": "Scratch"})

    def fail_first_label(self, old):
        real_run = desk.run

        def fail_label(argv, **kwargs):
            if argv[:3] == ["hc", "label", "t51"]:
                return subprocess.CompletedProcess(argv, 1, "", "label failed")
            return real_run(argv, **kwargs)

        with patch.object(desk, "run", side_effect=fail_label):
            self.resume(old, "t51")
        self.assertNotIn(desk.VERIFY_ATTEMPT, self.labels_of("t51"))

    def test_retry_can_restore_labels_to_the_terminal_that_claimed_the_pin(self):
        old = self.finished_verifier()
        self.fail_first_label(old)
        desk.carry_resumed(self.d, "t51")
        code, _, err = self.verdict("t51", "CHANGES")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.journal("verifier-resume")), 1)

    def test_can_resume_again_if_first_successor_finishes_without_labels(self):
        old = self.finished_verifier()
        self.fail_first_label(old)
        self.resume(old, "t52")
        self.assertNotIn(desk.VERIFY_ATTEMPT, self.labels_of("t52"))
        self.get("t51", state="finished")
        desk.carry_resumed(self.d, "t52")
        code, _, err = self.verdict("t52", "CHANGES")
        self.assertEqual(code, 0, err)
        self.get("t52", state="finished")
        self.resume(old, "t53")
        self.assertNotIn(desk.VERIFY_ATTEMPT, self.labels_of("t53"))

    def test_receipt_accepts_the_original_message_after_resume(self):
        old, _ = self.started()
        self.assertEqual(self.verdict(old, "CHANGES")[0], 0)
        start, = self.journal("verifier-start")
        verdict, = self.journal("verifier-verdict")
        message = desk.verifier_message(start, verdict)
        self.term(old, state="finished", name="verify-build", **self.labels_of(old))
        self.resume(old, "t51")
        self.assertEqual(desk.verifier_receipt(self.d, "t30", message, NOW), f"{desk.machine_name()}/t51")
        self.assertEqual(len(self.journal("verifier-receipt")), 1)


class SpawnChecks(VerifierRulesBase):
    def test_spawn_prints_head_base_mergeability_and_no_prior_review(self):
        _, out = self.started()
        self.assertIn(f"verify head {self.head}", out)
        self.assertIn("prior reviewed head of ^build: none recorded at this desk", out)
        self.assertIn(f"base main at {self.main} (local branch: this checkout has no remote)", out)
        self.assertIn("the head is 1 ahead, 0 behind", out)
        self.assertIn("mergeable: merges into main without conflicts", out)

    def test_spawn_refuses_a_head_that_conflicts_with_main(self):
        self.git("checkout", "-q", "topic")
        head = self.commit("README", "topic edit\n", "topic edits the readme")
        self.git("checkout", "-q", "main")
        self.commit("README", "main edit\n", "main edits the readme")
        code, _, err = self.verifier(head=head)
        self.assertEqual(code, 2)
        self.assertIn(f"refused: head {head[:12]} conflicts with main", err)
        self.assertIn("README", err)
        self.assertFalse(self.spawns())
        self.assertFalse(self.journal("verifier-start"))

    def test_spawn_fetches_the_remote_main_and_counts_behind(self):
        bare = self.tmp / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.repo), str(bare)], check=True, capture_output=True)
        self.git("remote", "add", "origin", str(bare))
        other = self.tmp / "other"
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, capture_output=True)
        moved = self.commit("other.txt", "x\n", "main moves on", cwd=other)
        self.git("push", "-q", "origin", "main", cwd=other)
        _, out = self.started()
        self.assertIn(f"base origin/main at {moved} (fetched now)", out)
        self.assertIn("the head is 1 ahead, 1 behind", out)

    def test_unreadable_head_is_reported_not_refused(self):
        _, out = self.started(head="a" * 40)
        self.assertIn(f"mergeability against main not checked: no local checkout has {'a' * 12}", out)

    def test_prior_reviewed_head_and_the_delta_since(self):
        tid, _ = self.started()
        self.assertEqual(self.verdict(tid, "CHANGES")[0], 0)
        self.git("checkout", "-q", "topic")
        second = self.commit("feature.txt", "fixed\n", "fix")
        self.git("checkout", "-q", "main")
        self.cd(self.tmp)
        _, out = self.started(head=second, name="verify-build-2")
        self.assertIn(f"prior reviewed head of ^build: {self.head} (CHANGES by {desk.machine_name()}/{tid}); "
                      "1 commits since", out)


class ToolingBriefFooter(VerifierRulesBase):
    DESK = "tooling"

    def test_a_tooling_desk_runs_suites_on_demo_bot_then_hq_bot(self):
        self.started()
        brief = self.spawns()[-1][-1]
        for phrase in ("`gate run --remote model-node '<cmd>'`", "After 2 refusals with exit 75 from model-node",
                       "on hub-node with `gate run '<cmd>'`", "Never run on lab-node and never use `--remote auto`",
                       "If a remote gate refuses the repo (exit 1, 'remote gate refused this repo'), run the suites "
                       "here with local `gate run '<cmd>'`"):
            self.assertIn(phrase, brief)


class BriefFooter(VerifierRulesBase):
    def test_every_verifier_brief_carries_the_rules_in_plain_words(self):
        self.started()
        brief = self.spawns()[-1][-1]
        for phrase in ("Verifier rules (desk adds these to every verifier brief).", "What must hold:",
                       "Allowed:", "Refused:", "needs a remote with the repo's GitHub URL", "'Ran 0 tests'", "ZERO-TESTS verdict, not a pass",
                       "--verdict PASS --pr <N>", f"--sha {self.head}", "never --findings-in-verdict with a pass",
                       "`report --outcome fail --findings-in-verdict`", "`--outcome declined`",
                       "`--outcome gate-75`", "`--outcome zero-tests`"):
            self.assertIn(phrase, brief)
        for word in desk.VERIFY_UNSAID:
            self.assertNotIn(word, brief.casefold())

    def test_a_desk_other_than_tooling_runs_suites_on_local_gate(self):
        self.started()
        brief = self.spawns()[-1][-1]
        self.assertIn("Hosts: run suites on this machine with local `gate run '<cmd>'`; never use `--remote auto`.",
                      brief)
        self.assertIn("If a remote gate refuses the repo (exit 1, 'remote gate refused this repo'), run the suites "
                      "here with local `gate run '<cmd>'`", brief)
        for phrase in ("--remote model-node", "hub-node", "Never run on lab-node"):
            self.assertNotIn(phrase, brief)

    def test_a_desk_that_declares_its_hosts_gets_its_own_rule(self):
        rule = "run suites with `gate run --remote lab-node '<cmd>'`; never on model-node."
        (self.d / "VERIFY.json").write_text(json.dumps({"hosts": rule, "runners": {}}))
        self.started()
        brief = self.spawns()[-1][-1]
        self.assertIn(f"Hosts (this desk's rule, VERIFY.json): {rule}", brief)
        self.assertNotIn("--remote model-node", brief)
        self.assertNotIn("run suites on this machine", brief)

    def test_a_bad_hosts_rule_is_refused(self):
        for text in ('{"hosts": ""}', '{"hosts": ["model-node"]}', "{not json"):
            with self.subTest(text=text):
                (self.d / "VERIFY.json").write_text(text)
                with self.assertRaises(desk.DeskError):
                    desk.verifier_hosts(self.d, None)
        (self.d / "VERIFY.json").write_text('{"runners": {}}')
        self.assertTrue(desk.verifier_hosts(self.d, None).startswith("Hosts: run suites on this machine"))

    def test_a_remote_gate_repo_gets_toolings_rule_at_any_desk(self):
        for repo in ("demo-workspace-tools", "demo-relay", "demo-quota", "demo-interface", "demo-meter"):
            self.assertIn("`gate run --remote model-node '<cmd>'`", desk.verifier_footer(self.d, "build", self.head, repo))
        for repo in ("sample", None):
            self.assertNotIn("--remote model-node", desk.verifier_footer(self.d, "build", self.head, repo))

    def test_after_the_final_round_the_brief_states_the_round_final_bar(self):
        bar = ("PASS if the earlier fixes hold and the focused tests pass; report any new finding as a Known-limit "
               "candidate, not CHANGES, unless it grants authority not given or loses data.")
        heads = []
        for n, verdict in enumerate(("CHANGES", "CHANGES", "DECLINED", "PASS")):
            self.git("checkout", "-q", "topic")
            heads.append(self.commit("feature.txt", f"round {n}\n", f"round {n}"))
            self.git("checkout", "-q", "main")
            self.cd(self.tmp)
            tid, out = self.started(head=heads[-1], name=f"verify-build-{n}")
            self.assertNotIn(bar, self.spawns()[-1][-1])
            self.assertNotIn("round-final bar", out)
            self.assertEqual(self.verdict(tid, verdict, *(("--repo", "sample") if verdict == "PASS" else ()),
                                          cwd=self.checkout(heads[-1]))[0], 0)
        self.assertEqual(desk.verifier_rounds(self.d, "build"), 3)
        self.cd(self.tmp)
        _, out = self.started(name="verify-build-final")
        self.assertIn(f"Round-final bar: ^build has had 3 verifier rounds, its final round. {bar}",
                      self.spawns()[-1][-1])
        self.assertIn("^build has had 3 verifier rounds: the brief states the round-final bar", out)

    def test_merge_path_repo_lists_suites_with_nonzero_minimums(self):
        footer = desk.verifier_footer(self.d, "build", self.head, "demo-workspace-tools")
        suites = desk.VERIFY_SUITES["demo-workspace-tools"]
        self.assertEqual([name for name, _, _ in suites[:5]], [f"desk shard {i}/5" for i in range(1, 6)])
        for name, cmd, least in suites:
            self.assertGreater(least, 0, name)
            self.assertIn(f"{name} at least {least}", footer)
        for text in (footer, desk.verifier_footer(self.d, "build", self.head, None)):
            self.assertIn("run only the test modules the brief names, with the tests folder on PYTHONPATH", text)
            self.assertIn("Hosted CI on an ordinary PR is the smoke check only; the full suite runs once per "
                          "release train. Do not ask for a full suite, and do not read a skipped "
                          "verify/full-suite job as missing.", text)
            self.assertIn("Do not run the full suite or all shards through Gate", text)
        self.assertNotIn("--full-suite", desk.verifier_footer(self.d, "build", self.head, None))

    def test_checkout_repo_names_merge_path_repos_from_their_remotes(self):
        for url, name in (("/opt/demo/mirrors/demo-workspace.git", "demo-workspace-tools"),
                          ("https://github.com/demo-org/demo-relay.git", "demo-relay"),
                          ("git@github.com:demo-org/demo-interface.git", "demo-interface"),
                          ("https://github.com/someone/sample.git", "sample"),
                          ("/opt/demo/desks/tooling/worktrees/x/tooling-topic", None)):
            with self.subTest(url=url):
                folder = self.tmp / f"remotes-{url.rpartition('/')[2]}"
                subprocess.run(["git", "init", "-q", str(folder)], check=True)
                self.git("remote", "add", "origin", url, cwd=folder)
                self.assertEqual(desk.checkout_repo(folder), name)
        self.assertIsNone(desk.checkout_repo(self.repo))
        self.assertEqual(desk.checkout_repo(self.repo, "demo-org/demo-quota"), "demo-quota")


class ClaudeFirst(VerifierRulesBase):
    def test_off_by_default(self):
        code, _, err = self.verifier("--change-class", "guards", agent="claude")
        self.assertEqual(code, 2)
        self.assertIn("guards changes are not in", err)
        self.assertIn(desk.VERIFIER_CONFIG, err)
        self.assertFalse(self.spawns())

    def test_lead_turns_on_named_classes_only(self):
        (self.d / desk.VERIFIER_CONFIG).write_text(json.dumps({"claude_first": ["guards"]}))
        tid, _ = self.started("--change-class", "guards", agent="claude")
        argv = self.spawns()[-1]
        self.assertEqual(argv[argv.index("--agent") + 1], "claude")
        self.assertEqual(self.labels(tid)["verify.class"], "guards")
        self.assertEqual(self.journal("verifier-start")[-1]["change_class"], "guards")
        self.assertFalse(self.journal("verifier-fallback"))
        code, _, err = self.verifier("--change-class", "credentials", agent="claude", name="verify-build-2")
        self.assertEqual(code, 2)
        self.assertIn("credentials changes are not in", err)
        code, _, err = self.verifier("--change-class", "guards", name="verify-build-3")
        self.assertEqual(code, 2)
        self.assertIn("--change-class is for a verify-* worker with --agent claude", err)
        self.assertEqual(len(self.spawns()), 1)

    def test_a_bad_config_refuses(self):
        for text in ("{", json.dumps({"claude_first": ["everything"]}), json.dumps({"claude_first": "guards"})):
            with self.subTest(text=text):
                (self.d / desk.VERIFIER_CONFIG).write_text(text)
                code, _, err = self.verifier("--change-class", "guards", agent="claude")
                self.assertEqual(code, 2)
                self.assertIn(desk.VERIFIER_CONFIG, err)
        self.assertFalse(self.spawns())


class PassPosts(VerifierRulesBase):
    def github(self, head):
        posts = []

        def http(method, path, token, body):
            posts.append((method, path, body))
            return 201, {}

        return posts, patch.multiple(desk, open_pr=lambda repo, number: {"head": {"sha": head}},
                                     verifier_token=lambda repo, perms: "token", github_http=http)

    def test_pass_posts_verify_review_on_the_exact_head_from_an_independent_checkout(self):
        tid, _ = self.started()
        posts, net = self.github(self.head)
        with net:
            code, out, err = self.verdict(tid, "PASS", "--repo", "demo-workspace-tools", "--pr", "7")
        self.assertEqual(code, 0, err)
        self.assertIsNone(desk.find_desk())
        ((method, path, body),) = posts
        self.assertEqual((method, path), ("POST", f"/repos/demo-org/demo-workspace-tools/statuses/{self.head}"))
        self.assertEqual((body["state"], body["context"]), ("success", desk.VERIFY_REVIEW))
        (posted,) = self.journal("verify-post")
        self.assertEqual((posted["repo"], posted["pr"], posted["sha"]), ("demo-workspace-tools", 7, self.head))
        (row,) = self.journal("verifier-verdict")
        self.assertEqual(row["verdict"], "PASS")
        self.assertIn("posted verify/review=success", out)
        self.assertIn("close with `desk report --outcome pass ...`", out)
        self.assertIn(": PASS ^build at", self.sends()[-1]["text"])

    def test_pass_carries_the_full_suite_attestation_to_verify_review(self):
        tid, _ = self.started()
        counts = ",".join(str(least) for _, _, least in desk.VERIFY_SUITES["demo-workspace-tools"])
        posts, net = self.github(self.head)
        with net:
            code, out, err = self.verdict(tid, "PASS", "--repo", "demo-workspace-tools", "--pr", "7", "--full-suite", counts)
        self.assertEqual(code, 0, err)
        ((_, _, body),) = posts
        self.assertTrue(body["description"].startswith(f"full-suite {counts}; PASS by "))
        self.assertIn("attesting the full suite", out)
        with net:
            code, _, err = self.verdict(tid, "PASS", "--repo", "demo-workspace-tools", "--pr", "7", "--full-suite", counts)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(self.journal("verifier-verdict")), 1)
        code, _, err = self.verdict(tid, "CHANGES")
        self.assertEqual(code, 2)
        self.assertIn("already has a different verdict", err)

    def test_pass_is_not_recorded_when_the_post_fails_or_the_head_moved(self):
        tid, _ = self.started()
        for head, refused in ((self.head, None), ("b" * 40, "its head is now")):
            with self.subTest(head=head):
                posts, net = self.github(head)
                failing = patch.object(desk, "github_http", return_value=(403, {"message": "denied"}))
                with net, failing:
                    code, _, err = self.verdict(tid, "PASS", "--repo", "demo-workspace-tools", "--pr", "7")
                self.assertEqual(code, 2)
                self.assertIn("PASS not recorded", err)
                self.assertIn(refused or "HTTP 403", err)
        self.assertFalse(self.journal("verifier-verdict"))
        self.assertFalse(self.journal("verify-post"))
        self.assertFalse(self.sends())

    def test_pass_needs_the_pr_on_a_merge_path_repo_and_a_named_repo(self):
        tid, _ = self.started()
        code, _, err = self.verdict(tid, "PASS")
        self.assertEqual(code, 2)
        self.assertIn("remotes name no repo; add --repo", err)
        code, _, err = self.verdict(tid, "PASS", "--repo", "demo-workspace-tools")
        self.assertEqual(code, 2)
        self.assertIn(f"add --pr <N>, the PR whose head is {self.head}", err)
        code, _, err = self.verdict(tid, "CHANGES", "--pr", "7")
        self.assertEqual(code, 2)
        self.assertIn("--pr and --full-suite are for a PASS", err)
        self.assertFalse(self.journal("verifier-verdict"))

    def test_pass_on_a_repo_off_the_merge_path_records_without_a_post(self):
        tid, _ = self.started()
        code, out, err = self.verdict(tid, "PASS", "--repo", "sample")
        self.assertEqual(code, 0, err)
        self.assertIn("verify/review not posted: sample is not on the merge path", out)
        self.assertEqual(self.journal("verifier-verdict")[0]["verdict"], "PASS")

    def test_a_repo_off_the_path_cannot_stand_in_for_the_checkouts_merge_path_repo(self):
        tid, _ = self.started()
        folder = self.checkout(self.head)
        self.git("remote", "set-url", "origin", "https://github.com/demo-org/demo-workspace-tools.git", cwd=folder)
        code, _, err = self.verdict(tid, "PASS", "--repo", "sample", cwd=folder)
        self.assertEqual(code, 2)
        self.assertIn("--repo sample, but this checkout's remotes name demo-workspace-tools", err)
        self.assertFalse(self.journal("verifier-verdict"))

    def test_verify_post_alone_resolves_the_desk_from_the_verifier_terminal(self):
        tid, _ = self.started()
        self.cd(self.checkout(self.head))
        os.environ["HC_TERMINAL_ID"] = tid
        posts, net = self.github(self.head)
        with net:
            code, out, err = call("verify-post", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", self.head)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(posts), 1)
        self.assertEqual(self.journal("verify-post")[0]["sha"], self.head)


class DistinctOutcomes(VerifierRulesBase):
    def report(self, outcome, *extra):
        return call("report", "--outcome", outcome, "--summary", "Checked PR #7", "--worth-sharing", "none", *extra)

    def test_each_non_pass_verdict_is_its_own_outcome_and_the_report_must_match(self):
        for n, (verdict, outcome) in enumerate((("DECLINED", "declined"), ("GATE-75", "gate-75"),
                                                ("ZERO-TESTS", "zero-tests"), ("CHANGES", "fail"))):
            with self.subTest(verdict=verdict):
                tid, _ = self.started(name=f"verify-build-{n}")
                code, out, err = self.verdict(tid, verdict)
                self.assertEqual(code, 0, err)
                self.assertIn(f"close with `desk report --outcome {outcome} ...`", out)
                self.assertIn(f": {verdict} ^build at {self.head}", self.sends()[-1]["text"])
                wrong = "fail" if outcome != "fail" else "declined"
                code, _, err = self.report(wrong, "--went-wrong", "none")
                self.assertEqual(code, 2)
                self.assertIn(f"this verifier's verdict is {verdict}: report it with --outcome {outcome}", err)
                code, out, err = self.report(outcome, "--went-wrong", "Gate refused twice on model-node")
                self.assertEqual(code, 0, err)
                self.assertTrue(self.sends()[-1]["text"].startswith(f"{outcome.upper()} — Checked PR #7"))
        verdicts = [row["verdict"] for row in self.journal("verifier-verdict")]
        self.assertEqual(verdicts, ["DECLINED", "GATE-75", "ZERO-TESTS", "CHANGES"])
        self.assertEqual({desk.verifier_record(json.dumps(dict(r, at_ms=1)))["verdict"]
                          for r in self.journal("verifier-verdict")}, set(verdicts))

    def test_claude_follows_a_declined_verdict_but_not_a_gate_refusal(self):
        declined, _ = self.started(name="verify-build-1")
        self.assertEqual(self.verdict(declined, "DECLINED")[0], 0)
        refused, _ = self.started(name="verify-build-2")
        self.assertEqual(self.verdict(refused, "GATE-75")[0], 0)
        self.cd(self.tmp)
        address = f"{desk.machine_name()}/{refused}"
        code, _, err = self.verifier("--after-decline", address, agent="claude", name="verify-build-3")
        self.assertEqual(code, 2)
        self.assertIn("gave a verdict (GATE-75)", err)
        code, _, err = self.verifier("--after-decline", f"{desk.machine_name()}/{declined}", agent="claude",
                                     name="verify-build-4")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.journal("verifier-fallback")), 1)

    def test_worker_usage_names_every_outcome(self):
        self.assertIn("--outcome pass|fail|blocked|done|declined|gate-75|zero-tests", desk.REPORT_USAGE)
        self.assertEqual(set(desk.VERDICT_OUTCOMES.values()) - set(desk.REPORT_OUTCOMES), set())



class VerifierCheckout(VerifierRulesBase):


    def setUp(self):
        super().setUp()
        root = self.tmp / "scratch-root"
        root.mkdir()
        patcher = patch.object(desk, "VERIFY_SCRATCH_ROOT", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.term("t31", name="lead", role="lead", desk=str(self.d))
        self.get("t31", status={"state": "idle"}, status_ms=NOW)

    def scratch(self):
        return desk.verifier_scratch(self.journal("verifier-start")[-1]["attempt"])

    def worktree(self):
        checkout = self.scratch() / "checkout"
        self.git("worktree", "add", "-q", "--detach", str(checkout), self.head)
        return checkout

    def worktrees(self):
        return self.git("worktree", "list", "--porcelain")

    def report(self, outcome, *extra):
        return call("report", "--outcome", outcome, "--summary", "Checked PR #7", "--went-wrong", "none",
                    "--worth-sharing", "none", *extra)

    def told(self):
        return [s for s in self.sends() if s["target"] == "t31" and str(self.scratch()) in s["text"]]

    def kept(self, out, why="it holds"):
        scratch = self.scratch()
        self.assertIn(f"kept the verifier scratch folder {scratch} of ", out)
        self.assertIn(why, out)
        self.assertIn("told the desk's lead", out)
        self.assertNotIn("removed", out)
        (sent,) = self.told()
        self.assertTrue(sent["text"].startswith(desk.WATCH_MARK + " kept the verifier scratch folder "))
        self.assertRegex(sent["text"], r"\(\d+ (KB|MB|GB)\)")
        self.assertNotIn("\n", sent["text"])
        self.assertTrue(scratch.is_dir())

    def test_spawn_makes_and_records_the_scratch_and_the_footer_names_it(self):
        self.started()
        brief = self.spawns()[-1][-1]
        scratch = self.scratch()
        self.assertEqual(scratch.parent, self.tmp / "scratch-root")
        self.assertTrue(scratch.is_dir())
        self.assertEqual(scratch.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.journal("verifier-start")[-1]["scratch"], str(scratch))
        source = Path(self.repo).resolve()
        self.assertIn(f"`git -C {source} worktree add --detach {scratch}/checkout {self.head}`", brief)
        for phrase in ("not a fresh clone", "shared caches", "pnpm's own store (no --store-dir)",
                       "npm's own cache", "PlatformIO's ~/.platformio", "per-tree libdeps",
                       f"build trees, test databases, a scratch HOME) goes under {scratch}, never directly in /tmp",
                       "Desk never removes anything with content",
                       f"`git -C {source} worktree remove {scratch}/checkout` (never --force",
                       f"desk removes {scratch} only when nothing but empty folders is left in it",
                       "kept and reported to the desk's lead with its size"):
            self.assertIn(phrase, brief)

    def test_a_scratch_left_with_only_empty_folders_goes_after_the_report_run_inside_it(self):
        for verdict, outcome in (("PASS", "pass"), ("CHANGES", "fail")):
            with self.subTest(verdict=verdict):
                tid, _ = self.started(name=f"verify-{outcome}")
                checkout = self.worktree()
                args = ("--repo", "sample") if verdict == "PASS" else ()
                code, out, err = self.verdict(tid, verdict, *args, cwd=checkout)
                self.assertEqual(code, 0, err)
                self.assertTrue(checkout.is_dir())
                self.git("worktree", "remove", str(checkout))
                (self.scratch() / "home" / ".cache").mkdir(parents=True)
                self.cd(self.scratch() / "home" / ".cache")
                extra = ("--pr", "7", "--sha", self.head, "--counts", "42") if outcome == "pass" else ()
                code, out, err = self.report(outcome, *extra)
                self.assertEqual(code, 0, err)
                self.assertIn(f"removed the empty verifier scratch folder {self.scratch()} and the 2 empty "
                              "folder(s) in it (rmdir)", out)
                self.assertFalse(self.scratch().exists())
                self.assertEqual(self.told(), [])

    def test_a_deleted_cwd_is_no_desk_not_a_crash(self):
        gone = self.tmp / "gone"
        gone.mkdir()
        self.cd(gone)
        gone.rmdir()
        self.assertIsNone(desk.find_desk())

    def test_a_clean_checkout_left_in_place_is_kept_and_the_lead_told(self):
        tid, _ = self.started()
        checkout = self.worktree()
        self.assertEqual(self.verdict(tid, "CHANGES", cwd=checkout)[0], 0)
        code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.assertTrue((checkout / "feature.txt").is_file())
        self.assertIn(str(checkout), self.worktrees())
        self.kept(out, f"it holds {checkout}/")
        self.assertTrue(any(s["text"].startswith("FAIL") for s in self.sends()))



    def test_round3_a_detached_checkout_with_an_unpushed_commit_is_kept(self):
        tid, _ = self.started()
        checkout = self.worktree()
        self.assertEqual(self.verdict(tid, "CHANGES", cwd=checkout)[0], 0)
        local = self.commit("probe.py", "x = 1\n", "the verifier's only copy", cwd=checkout)
        self.cd(self.tmp)
        code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=checkout), local)
        self.assertIn(str(checkout), self.worktrees())
        self.kept(out)

    def test_round3_an_ignored_nested_clone_with_its_only_untracked_file_is_kept(self):
        self.git("config", "core.excludesFile", str(self.tmp / "ignore"))
        (self.tmp / "ignore").write_text("node_modules\n")
        tid, _ = self.started()
        checkout = self.worktree()
        clone = checkout / "node_modules" / "dep"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(clone)], check=True, capture_output=True)
        (clone / "only_copy.py").write_text("print('nowhere else')\n")
        self.assertEqual(self.verdict(tid, "CHANGES", cwd=checkout)[0], 0)
        code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.assertEqual((clone / "only_copy.py").read_text(), "print('nowhere else')\n")
        self.kept(out)

    def test_a_cleanup_failure_after_the_report_is_reported_not_raised(self):
        tid, _ = self.started()
        (self.scratch() / "tmp").mkdir()
        self.assertEqual(self.verdict(tid, "CHANGES")[0], 0)
        with patch.object(desk, "scratch_content", side_effect=OSError("disk gone")):
            code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.assertIn("verifier scratch cleanup failed (disk gone); the scratch folder is kept", out)
        self.assertTrue((self.scratch() / "tmp").is_dir())
        self.assertTrue(self.sends()[-1]["text"].startswith("FAIL"))

    def test_a_report_from_a_pin_with_no_attempt_saves_and_skips_only_the_cleanup(self):
        tid, _ = self.started()
        self.assertEqual(self.verdict(tid, "CHANGES")[0], 0)
        real = desk.verifier_attempts

        def older_pins(d):
            return {key: {k: v for k, v in pin.items() if k != "attempt"} for key, pin in real(d).items()}

        with patch.object(desk, "verifier_attempts", side_effect=older_pins):
            code, out, err = self.report("fail")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("no verifier attempt id is recorded for this terminal; scratch cleanup skipped", out)
        self.assertTrue(self.scratch().is_dir())
        self.assertTrue(self.sends()[-1]["text"].startswith("FAIL"))

    def test_a_report_without_a_verdict_or_from_another_worker_removes_nothing(self):
        tid, _ = self.started()
        self.cd(self.scratch())
        os.environ["HC_TERMINAL_ID"] = tid
        code, out, err = self.report("done")
        self.assertEqual(code, 0, err)
        self.assertNotIn("removed", out)
        self.assertTrue(self.scratch().is_dir())
        os.environ["HC_TERMINAL_ID"] = "t30"
        code, out, err = self.report("done")
        self.assertEqual(code, 0, err)
        self.assertNotIn("scratch", out)
        self.assertTrue(self.scratch().is_dir())

    def test_the_attempt_id_must_be_desks_own(self):
        for attempt in (None, "", "../x", "a" * 31, "A" * 32):
            self.assertIsNone(desk.verifier_scratch(attempt))
            self.assertEqual(desk.dispose_verifier_scratch(self.d, attempt, "hub-node/t1", "stopped"), ([], None))

    def test_watch_tells_the_lead_once_when_the_scratch_passes_the_limit(self):
        self.started()
        scratch = self.scratch()

        def notes():
            os.environ.pop("HC_TERMINAL_ID", None)
            with patch.object(desk, "VERIFY_SCRATCH_NOTE", 64 * 1024):
                desk.verifier_pass(self.d, now=NOW, processes=desk.VerifierSubprocesses())
            return [s for s in self.sends() if "scratch" in s["text"]]

        (scratch / "small").write_bytes(b"x" * 1024)
        self.assertEqual(notes(), [])
        (scratch / "big").write_bytes(os.urandom(256 * 1024))
        (sent,) = notes()
        self.assertEqual(sent["target"], "t31")
        self.assertTrue(sent["text"].startswith(desk.WATCH_MARK + " verifier "))
        self.assertIn(f"its scratch {scratch} holds over", sent["text"])
        self.assertEqual(len(notes()), 1)
        (row,) = self.journal("verifier-scratch")
        self.assertGreater(row["bytes"], 64 * 1024)

    def test_a_scratch_folder_swapped_for_a_link_removes_nothing_through_it(self):


        tid, _ = self.started()
        scratch = self.scratch()
        sibling = self.tmp / "sibling"
        sibling.mkdir()
        scratch.rmdir()
        scratch.symlink_to(sibling)
        self.git("worktree", "add", "-q", "--detach", str(sibling / "checkout"), self.head)
        self.assertEqual(self.verdict(tid, "CHANGES", cwd=sibling / "checkout")[0], 0)
        code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.assertIn("(not counted): its scratch folder is not a real folder (a link or a file)", out)
        self.assertTrue((sibling / "checkout" / "feature.txt").is_file())
        self.assertIn(str(sibling / "checkout"), self.worktrees())

    def test_a_link_inside_the_scratch_leads_nowhere(self):
        tid, _ = self.started()
        scratch = self.scratch()
        sibling = self.tmp / "sibling"
        self.git("worktree", "add", "-q", "--detach", str(sibling / "checkout"), self.head)
        (scratch / "via").symlink_to(sibling)
        self.assertIn("a link on the way", desk.scratch_path_refusal(
            self.journal("verifier-start")[-1]["attempt"], scratch / "via" / "checkout"))
        self.assertEqual(self.verdict(tid, "CHANGES")[0], 0)
        code, out, err = self.report("fail")
        self.assertEqual(code, 0, err)
        self.kept(out, f"it holds {scratch / 'via'}")
        self.assertTrue((sibling / "checkout" / "feature.txt").is_file())
        self.assertIn(str(sibling / "checkout"), self.worktrees())

    def test_no_scratch_removal_judges_content_or_runs_git(self):
        import ast
        source = Path(desk.__file__).read_text()
        lines = source.splitlines()


        functions = {fn.name: "\n".join(lines[fn.lineno - 1:fn.end_lineno]) for fn in ast.walk(ast.parse(source))
                     if isinstance(fn, ast.FunctionDef)}

        self.assertEqual({name for name, text in functions.items()
                          if "rmtree(" in text or '"worktree", "remove"' in text or '"worktree", "prune"' in text},
                         {"meeting_in", "remove_snapshot"})
        for gone in ("remove_verifier_checkout", "scratch_contents_refusal", "repo_keep_reason", "dispose_scratch"):
            self.assertNotIn(gone, functions)
        self.assertEqual({name for name, text in functions.items() if "os.rmdir(" in text}, {"remove_empty_scratch"})
        for name in ("remove_empty_scratch", "clear_verifier_scratch", "scratch_content"):
            self.assertNotIn('"git"', functions[name], name)
        self.assertIn("scratch_record_refusal(", functions["verifier_report_cleanup"])
        self.assertIn("scratch_disposal_refusal(", functions["dispose_verifier_scratch"])
