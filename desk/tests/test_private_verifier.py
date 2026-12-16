'test private verifier'
import json
import os
import random
import shutil
import socket
import sys
from pathlib import Path
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_verifier_rules import VerifierRulesBase


NETWORK_ATTEMPTS = None


def deny_network(event, args):
    if NETWORK_ATTEMPTS is None:
        return
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        target = args[0] if event == "socket.getaddrinfo" else args[1]
    elif event == "subprocess.Popen" and Path(args[0]).name == "git" and any(
            verb in args[1] for verb in ("fetch", "push", "ls-remote")):
        target = args[1]
    else:
        return
    NETWORK_ATTEMPTS.append(target)
    raise AssertionError(f"unexpected network attempt: {target}")


sys.addaudithook(deny_network)


class PrivateReview(VerifierRulesBase):
    def setUp(self):
        super().setUp()
        self.private_patches = patch.multiple(desk, VERIFY_SCRATCH_ROOT=self.tmp,
                                             open_pr=self.unexpected_external, github_http=self.unexpected_external,
                                             verifier_token=self.unexpected_external)
        self.private_patches.start()
        self.addCleanup(self.private_patches.stop)

    def unexpected_external(self, *args):
        self.fail(f"unexpected external operation: {args}")

    def private_start(self, *args, **kwargs):
        return self.started("--repo", self.repo.name, "--private-base", self.main, *args, **kwargs)

    def worktree(self, folder="checkout", sha=None):
        start = self.journal("verifier-start")[-1]
        path = Path(start["scratch"]) / folder
        self.git("worktree", "add", "-q", "--detach", str(path), sha or start["head"])
        return path

    def report(self, *args):
        with patch.object(desk, "process_ancestors", return_value=[4242]):
            return call("report", "--outcome", "pass", "--summary", "Local checks passed",
                        "--worth-sharing", "none", "--went-wrong", "none", *args)

    def conflicting_head(self):
        path = "website/example.test.mjs"
        (self.repo / "website").mkdir()
        self.git("checkout", "-q", self.main)
        self.main = self.commit(path, "base edit\n", "pinned app base")
        self.git("checkout", "-q", "-b", "private-topic")
        head = self.commit(path, "private edit\n", "private review head")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", self.main)
        self.commit(path, "main edit\n", "unrelated main change")
        self.cd(self.repo)
        return head

    def test_ordinary_preflight_still_refuses_the_main_conflict(self):
        head = self.conflicting_head()
        code, _, err = self.verifier(head=head)
        self.assertEqual(code, 2)
        self.assertIn("conflicts with main", err)
        self.assertIn("website/example.test.mjs", err)
        self.assertFalse(self.journal("verifier-start"))
        self.assertFalse(self.spawns())

    def test_disconnected_ordinary_attempt_cannot_record_a_pass(self):
        tid, _ = self.started()
        self.cd(self.repo)
        self.git("checkout", "-q", "--detach", self.head)
        code, _, err = self.verdict(tid, "PASS", cwd=self.repo)
        self.assertEqual(code, 2)
        self.assertIn("remotes name no repo", err)
        self.assertFalse(self.journal("verifier-verdict"))

    def test_private_base_allows_registered_review_with_unrelated_main_conflict(self):
        head = self.conflicting_head()
        tid, out = self.private_start(head=head)
        self.assertIn(f"private base {self.main}", out)
        self.assertEqual(self.journal("verifier-start")[0]["head"], head)
        self.assertNotIn("report-pr", self.labels(tid))
        self.assertNotIn("--pr <N>", self.spawns()[0][-1])

    def test_pair_pass_checks_both_detached_worktrees_and_closes_against_its_own_verdict(self):
        head = self.conflicting_head()
        pair = self.git("rev-parse", "main")
        tid, out = self.private_start("--paired-head", pair, head=head)
        self.assertIn(f"private paired head {pair}", out)
        start, = self.journal("verifier-start")
        self.assertEqual(start["private_review"]["paired_head"], pair)
        checkout = self.worktree()
        with self.subTest("builder checkout"):
            self.git("checkout", "-q", "--detach", head)
            self.assertIn("attempt's checkout", self.verdict(tid, "PASS", cwd=self.repo)[2])
        with self.subTest("companion missing"):
            self.assertIn(str(Path(start["scratch"]) / "paired"), self.verdict(tid, "PASS", cwd=checkout)[2])
        paired = self.worktree("paired", self.main)
        with self.subTest("wrong companion SHA"):
            self.assertIn(pair, self.verdict(tid, "PASS", cwd=checkout)[2])
        self.git("checkout", "-q", "--detach", pair, cwd=paired)
        self.assertIn("requires this terminal's recorded verdict", self.report("--sha", head, "--counts", "4")[2])
        code, out, err = self.verdict(tid, "PASS", cwd=checkout)
        self.assertEqual(code, 0, err)
        self.assertIn("private verdict", out)
        message = self.sends()[-1]["text"]
        self.assertIn(f"private base {self.main}, paired {pair}", message)
        self.assertEqual(desk.verifier_receipt(self.d, "t30", message, NOW), f"{desk.machine_name()}/{tid}")
        self.assertIn("requires --sha and --counts", self.report()[2])
        self.assertIn("must match the pinned head", self.report("--sha", pair, "--counts", "4")[2])
        self.assertIn("does not accept --pr", self.report("--sha", head, "--counts", "4", "--pr", "7")[2])
        code, out, err = self.report("--sha", head, "--counts", "4")
        self.assertEqual(code, 0, err)
        self.assertIn(f"PRIVATE PASS {head} 4", out)
        reports = list((self.d / "reports").glob("*.json"))
        record = json.loads(reports[0].read_text())
        row, = self.journal("verifier-verdict")
        self.assertEqual(record["private_verdict"], row["event"])
        st = desk.parse_status((self.d / "STATUS.md").read_text())
        self.assertTrue(desk.recorded_worker_report(self.d, st, st.find(record["worker"])[4], record["address"]))
        self.assertFalse(desk.valid_worker_report(record, record["worker"], record["address"], True))

    def test_private_attempt_cannot_post_review_or_supply_pr_evidence(self):
        tid, _ = self.private_start()
        checkout = self.worktree()
        for argv in (("--pr", "7"), ("--repo", "demo-workspace-tools"), ("--full-suite", "42")):
            with self.subTest(argv=argv):
                self.assertIn("private verdicts do not accept", self.verdict(tid, "PASS", *argv, cwd=checkout)[2])
        code, _, err = call("verify-post", "--repo", "demo-workspace-tools", "--pr", "7", "--sha", self.head)
        self.assertEqual(code, 2)
        self.assertIn("a private verifier cannot post verify/review", err)
        self.assertFalse(self.journal("verifier-verdict"))
        self.assertEqual(self.verdict(tid, "PASS", cwd=checkout)[0], 0)
        self.assertEqual(desk.overlap_reviews(self.d), ({}, {}, {}))
        self.cd(self.repo)
        _, out = self.started(name="verify-public")
        self.assertIn("none recorded at this desk", out)

    def test_private_attempt_fails_closed_for_invalid_commit_inputs(self):
        sibling = self.commit("unrelated.txt", "sibling\n", "unrelated sibling")
        self.git("tag", "-a", "annotated", "-m", "tag", self.main)
        tag = self.git("rev-parse", "annotated")
        self.git("replace", "--graft", self.head, sibling)
        for base, head, pair, message in (
            ("main", self.head, None, "full lowercase"), ("a" * 40, self.head, None, "not a local commit"),
            (self.main, "b" * 40, None, "not a local commit"), (tag, self.head, None, "not a local commit"),
            (sibling, self.head, None, "not a proven ancestor"),
            (self.main, self.head, "c" * 40, "not a local commit"),
        ):
            with self.subTest(base=base, head=head, pair=pair):
                args = ("--paired-head", pair) if pair else ()
                code, _, err = self.verifier("--repo", self.repo.name, "--private-base", base, *args, head=head)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
        self.assertFalse(self.journal("verifier-start"))
        self.assertFalse(self.spawns())

    def test_only_the_attempt_worktree_can_issue_the_verdict(self):
        tid, _ = self.private_start()
        checkout = self.worktree()
        self.git("checkout", "-q", "-b", "wrong-checkout", cwd=checkout)
        self.assertIn("requires a detached linked worktree", self.verdict(tid, "PASS", cwd=checkout)[2])
        self.assertFalse(self.journal("verifier-verdict"))
        self.git("checkout", "-q", "--detach", self.head, cwd=checkout)
        self.assertEqual(self.verdict(tid, "PASS", cwd=checkout)[0], 0)
        self.assertEqual(self.verdict(tid, "PASS", cwd=checkout)[0], 0)
        self.assertEqual(len(self.journal("verifier-verdict")), 1)

    def test_copied_checkout_is_not_the_attempts_registered_worktree(self):
        for folder in ("checkout", "paired"):
            with self.subTest(folder=folder):
                tid, _ = self.private_start("--paired-head", self.main, name=f"verify-copy-{folder}")
                scratch = Path(self.journal("verifier-start")[-1]["scratch"])
                good_folder = "paired" if folder == "checkout" else "checkout"
                self.worktree(good_folder, self.main if good_folder == "paired" else self.head)
                existing = self.worktree("other", self.main if folder == "paired" else self.head)
                shutil.copytree(existing, scratch / folder)
                code, _, err = self.verdict(tid, "PASS", cwd=scratch / "checkout")
                self.assertEqual(code, 2)
                self.assertIn(f"requires a detached linked worktree at {scratch / folder}", err)
        self.assertFalse(self.journal("verifier-verdict"))

    def test_malformed_private_pins_cannot_be_read_as_public_pins(self):
        self.private_start()
        row, = self.journal("verifier-start")
        rng = random.Random(20261212)
        for _ in range(120):
            bad = rng.choice([None, [], {}, [rng.randrange(10)], rng.randrange(10), True, "\0", "main"])
            extra = rng.choice(["private_review", "base", "source", "common_dir", "paired_head"])
            if extra == "private_review":
                candidate = dict(row, private_review=bad)
            elif extra == "paired_head" and bad is None:
                continue
            else:
                candidate = dict(row, private_review=row["private_review"] | {extra: bad})
            self.assertIsNone(desk.verifier_record(json.dumps(candidate)))

    def test_private_fallback_reuses_exact_identity_but_gets_fresh_scratch(self):
        tid, _ = self.private_start("--paired-head", self.main)
        for args, head in (((), self.head), (("--paired-head", self.main), self.main)):
            with self.subTest(args=args, head=head):
                code, _, err = self.verifier("--repo", self.repo.name, "--private-base", self.main, *args,
                                             "--after-decline", tid, agent="claude", name="verify-fallback", head=head)
                self.assertEqual(code, 2)
                self.assertIn("requires the same repository, base, head and paired head", err)
        self.private_start("--paired-head", self.main, "--after-decline", tid, agent="claude", name="verify-fallback")
        original, fallback = self.journal("verifier-start")
        self.assertEqual(fallback["private_review"], original["private_review"])
        self.assertNotEqual(fallback["scratch"], original["scratch"])

    def test_retry_without_private_flags_is_refused_before_ordinary_preflight(self):
        tid, _ = self.private_start()
        self.git("remote", "add", "origin", "https://network-guard.invalid/private.git")
        attempts = []
        with patch(f"{__name__}.NETWORK_ATTEMPTS", attempts):
            with self.subTest("same live name"):
                code, _, err = self.verifier("--repo", self.repo.name)
                self.assertEqual(code, 2)
                self.assertIn("different verifier attempt", err)
            with self.subTest("fallback with a fresh name"):
                code, _, err = self.verifier("--repo", self.repo.name, "--after-decline", tid,
                                             agent="claude", name="verify-fallback")
                self.assertEqual(code, 2)
                self.assertIn("private fallback requires the same repository, base, head and paired head", err)
        self.assertEqual(attempts, [])
        self.assertEqual(len(self.spawns()), 1)

    def test_runner_has_a_separate_pin_four_mock_receipts_and_zero_external_attempts(self):

        receipts = [{"id": f"mock-{n}", "delivery": "dry-run"} for n in range(1, 5)]
        self.git("checkout", "-q", "topic")
        runner = self.commit("mock-receipts.json", json.dumps(receipts), "synthetic reminder runner output")
        self.git("branch", "-m", "main", "default")
        self.git("remote", "add", "origin", "https://network-guard.invalid/private.git")
        code, _, err = call("status", "add", "--section", "Now", "--desk", str(self.d),
                            "--id", "runner-review", "Review the local runner")
        self.assertEqual(code, 0, err)
        attempts = []
        with patch(f"{__name__}.NETWORK_ATTEMPTS", attempts):
            with self.assertRaisesRegex(AssertionError, "unexpected network attempt"):
                socket.getaddrinfo("mock.invalid", 443)
            self.assertEqual(attempts, ["mock.invalid"])
            attempts.clear()
            code, _, err = self.spawn("--role", "worker", "--agent", "codex", "--name", "verify-runner",
                                      "--item", "runner-review", "--repo", self.repo.name,
                                      "--private-base", self.main, "--head", runner,
                                      "Check four mock receipts and zero external attempts with the network guard.")
            self.assertEqual(code, 0, err)
            (start,) = self.journal("verifier-start")
            tid = start["terminal"].split("/", 1)[1]
            self.get(tid, pid=4242, parent="t30")
            self.cd(self.worktree())
            seen = json.loads(Path("mock-receipts.json").read_text())
            self.assertEqual(seen, receipts)
            count = len({r["id"] for r in seen if r["delivery"] == "dry-run"})
            self.assertEqual(count, 4)
            os.environ["HC_TERMINAL_ID"] = tid
            with patch.object(desk, "process_ancestors", return_value=[4242]):
                code, _, err = call("verdict", "runner-review", "--verdict", "PASS", "--note",
                                    f"{count} mock receipts, {len(attempts)} external attempts with network guard")
            self.assertEqual(code, 0, err)
        self.assertEqual(attempts, [])
        (row,) = self.journal("verifier-verdict")
        self.assertEqual((row["item"], row["head"]), ("runner-review", runner))
        self.assertEqual(row["note"], "4 mock receipts, 0 external attempts with network guard")
        self.assertIsNone(start["private_review"]["paired_head"])
