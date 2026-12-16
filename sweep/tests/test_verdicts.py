'test verdicts'
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from world import sweep  # noqa: E402

NOW = 1_800_000_000_000
HOUR = 3_600_000


def term(qid, **kw):
    base = {
        "id": qid, "machine": qid.split("/")[0], "name": qid.split("/")[1] + "-name", "space": "Product",
        "tab": "tab", "app": "claude-code", "state": "done", "msg": None, "status_ms": NOW - 24 * HOUR,
        "created_ms": NOW - 48 * HOUR, "parent_id": None, "cwd": "/opt/demo/repo", "cwd_now": None,
        "final": "Finished. Tests pass and the PR is merged.", "telegram_asks": [], "telegram_link": None,
    }
    base.update(kw)
    return base


def wt(path, **kw):
    paths = kw.get("ignored_all", [])
    base = {
        "ignored_ok": True, "ignored_count": len(paths), "ignored_all": paths,
        "ignored_sample": paths[:8], "ignored_truncated": False,
        "machine": "mac", "path": path, "repo": "/r/main", "is_main": False, "branch": "feat/x", "head": "abc",
        "exists": True, "status_ok": True, "dirty_count": 0, "locked": False, "prunable": False,
        "ancestor_of_default": True, "ahead_of_default": 0, "upstream": "refs/remotes/origin/feat/x",
        "upstream_remote_sha": "abc", "prs_by_branch": [], "prs_by_sha": [], "in_scope": True,
        "unpushed_count": 0, "remote_ref_containing": "refs/heads/feat/x", "remote_tips_absent": [],
    }
    base.update(kw)
    return base


def ctx(worktrees=(), live_cwds=None, protected=None, telegram_ok=True):
    rows = list(worktrees)
    return {
        "now_ms": NOW, "quiet_hours": 12, "protected": protected or {}, "telegram_ok": telegram_ok,
        "worktree_at": sweep.worktree_lookup(rows), "live_cwds": live_cwds or {},
    }


def verdicts(terminals, c):
    return {v["id"]: v for v in sweep.judge_terminals(terminals, c)}


def ids(v):
    return [r["id"] for r in v["reasons"]]


class TerminalVerdicts(unittest.TestCase):
    def test_quiet_finished_agent_closes(self):
        v = verdicts([term("mac/t1")], ctx())["mac/t1"]
        self.assertEqual(v["kind"], "close")
        self.assertEqual(v["reasons"], [])
        self.assertEqual(v["target"], "Product / t1-name (mac t1)")

    def test_pinned_verifier_is_left_to_desk_even_after_days_of_idle(self):
        t = term("mac/t1", status_ms=NOW - 10 * 24 * HOUR, labels={"verify.attempt": "fixture"})
        for checks in (sweep.TERMINAL_CHECKS, sweep.CLEAR_CHECKS):
            (v,) = sweep.judge_terminals([t], dict(ctx(), clear_days=3), checks=checks)
            self.assertEqual(v["kind"], "keep")
            self.assertIn("T4", ids(v))

    def test_plain_shell_is_never_closed(self):
        v = verdicts([term("mac/t1", app="zsh", state=None)], ctx())["mac/t1"]
        self.assertEqual(v["kind"], "keep")
        self.assertIn("T1", ids(v))

    def test_working_blocked_error_missing_keep(self):
        for state in ("working", "blocked", "error", None):
            v = verdicts([term("mac/t1", state=state)], ctx())["mac/t1"]
            self.assertEqual(ids(v), ["T2"], state)

    def test_recently_quiet_keeps_and_threshold_is_configurable(self):
        t = term("mac/t1", status_ms=NOW - 3 * HOUR)
        self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T3"])
        c = ctx()
        c["quiet_hours"] = 2
        self.assertEqual(verdicts([t], c)["mac/t1"]["kind"], "close")

    def test_own_session_ancestors_and_gate_holders_keep(self):
        terms = [term("mac/t1"), term("mac/t2", parent_id="mac/t1"), term("mac/t9")]
        prot = sweep.protected_ids(terms, "mac/t2", {"mac/t9": "heavy-1 build"})
        v = verdicts(terms, ctx(protected=prot))
        self.assertIn("T4", ids(v["mac/t2"]))
        self.assertIn("T4", ids(v["mac/t1"]))
        self.assertIn("T4", ids(v["mac/t9"]))

    def test_question_in_status_or_final_message_keeps_with_phrase(self):
        v = verdicts([term("mac/t1", msg="hold tests unpushed, awaiting your midnight call")], ctx())["mac/t1"]
        self.assertEqual(ids(v), ["T5"])
        self.assertIn("awaiting", v["reasons"][0]["why"])
        v = verdicts([term("mac/t1", final="Done.\n\nShall we ship it to production today?")], ctx())["mac/t1"]
        self.assertEqual(ids(v), ["T5"])
        self.assertIn("production today?", v["reasons"][0]["why"])

    def test_agent_parked_on_an_event_or_offering_an_action_keeps(self):
        for final in ("Noted. I'm still waiting for the 19:30 bounce report.",
                      "Close the tab, or tell me to and I'll end it."):
            self.assertEqual(ids(verdicts([term("mac/t1", final=final)], ctx())["mac/t1"]), ["T5"], final)

    def test_pending_owner_merge_or_unpushed_work_keeps(self):
        for final in ("PASS for #91. It stays unmerged until Exampleuser says so.",
                      "The fix is committed but unpushed.", "Committed locally, not yet pushed."):
            self.assertEqual(ids(verdicts([term("mac/t1", final=final)], ctx())["mac/t1"]), ["T5"], final)

    def test_question_mark_only_counts_in_last_paragraph_and_not_in_urls_or_code(self):
        final = "Why did it fail? A stale cache.\n\nFixed in https://x.test/pr?id=4 and `a?b`. All done."
        self.assertEqual(verdicts([term("mac/t1", final=final)], ctx())["mac/t1"]["kind"], "close")

    def test_child_that_stays_keeps_parent(self):
        terms = [term("mac/t1"), term("mac/t2", parent_id="mac/t1", state="working")]
        v = verdicts(terms, ctx())
        self.assertEqual(ids(v["mac/t1"]), ["T6"])
        self.assertIn("t2-name", v["mac/t1"]["reasons"][0]["why"])

    def test_running_non_agent_child_keeps_parent(self):
        terms = [term("mac/t1"), term("mac/t2", parent_id="mac/t1", app="python3", state=None)]
        self.assertEqual(ids(verdicts(terms, ctx())["mac/t1"]), ["T6"])

    def test_closable_descendants_let_the_tree_close(self):
        terms = [term("mac/t1"), term("mac/t2", parent_id="mac/t1"), term("mac/t3", parent_id="mac/t2")]
        v = verdicts(terms, ctx())
        self.assertTrue(all(x["kind"] == "close" for x in v.values()))
        self.assertEqual(sweep.closing_order(list(v), terms), ["mac/t3", "mac/t2", "mac/t1"])

    def test_same_short_id_on_two_machines_is_not_confused(self):
        terms = [term("mac/t5"), term("model-node/t5", state="working"), term("model-node/t6", parent_id="model-node/t5")]
        v = verdicts(terms, ctx())
        self.assertEqual(v["mac/t5"]["kind"], "close")
        self.assertEqual(ids(v["model-node/t5"]), ["T2"])

    def test_cwd_in_dirty_or_unpushed_worktree_keeps(self):
        w = wt("/opt/demo/repo-wt", machine="mac", dirty_count=2, dirty_sample=[" M a"])
        v = verdicts([term("mac/t1", cwd="/opt/demo/repo-wt/sub")], ctx([w]))["mac/t1"]
        self.assertEqual(ids(v), ["T7"])
        w = wt("/opt/demo/repo-wt", ancestor_of_default=False, ahead_of_default=2, upstream_remote_sha="old",
               unpushed_count=2, remote_ref_containing=None)
        self.assertEqual(ids(verdicts([term("mac/t1", cwd="/opt/demo/repo-wt")], ctx([w]))["mac/t1"]), ["T7"])

    def test_cwd_in_worktree_with_open_pr_keeps(self):
        w = wt("/opt/demo/repo-wt", prs_by_branch=[{"number": 7, "state": "OPEN", "url": "u"}])
        self.assertEqual(ids(verdicts([term("mac/t1", cwd="/opt/demo/repo-wt")], ctx([w]))["mac/t1"]), ["T7"])

    def test_cwd_in_main_checkout_or_no_repo_passes(self):
        main = wt("/opt/demo/repo", is_main=True, dirty_count=9)
        self.assertEqual(verdicts([term("mac/t1", cwd="/opt/demo/repo")], ctx([main]))["mac/t1"]["kind"], "close")
        self.assertEqual(verdicts([term("mac/t1", cwd="/tmp/none")], ctx([main]))["mac/t1"]["kind"], "close")

    def test_worktree_on_another_machine_does_not_apply(self):
        w = wt("/opt/demo/repo-wt", machine="model-node", dirty_count=3)
        self.assertEqual(verdicts([term("mac/t1", cwd="/opt/demo/repo-wt")], ctx([w]))["mac/t1"]["kind"], "close")

    def test_unanswered_telegram_button_keeps_unless_unknown(self):
        t = term("mac/t1", telegram_asks=["standalone-design-pick"])
        self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T8"])
        v = verdicts([t], ctx(telegram_ok=False))["mac/t1"]
        self.assertEqual(v["kind"], "close")
        self.assertEqual(v["evidence"]["telegram"], "unknown")

    def test_waiting_for_a_merged_or_closed_pr_of_its_repo_is_not_a_reason_to_keep(self):
        done = {"o/r#91": "MERGED", "o/r#92": "CLOSED", "o/r#93": "OPEN", "x/y#5": "MERGED"}
        for final in ("Pushed bdd0635. Still waiting for #91 to merge.",
                      "PR #91 green and reviewed, awaiting Exampleuser's merge OK",
                      "#92 needs your approval.",
                      "Waiting on x/y#5 before the deploy.",
                      "Waiting for https://github.com/o/r/pull/91 to land."):
            t = term("mac/t1", final=final, repo="o/r", pr_states=done)
            v = verdicts([t], ctx())["mac/t1"]
            self.assertEqual(v["kind"], "close", final)
            self.assertTrue(v["evidence"]["t5_ignored"], final)

    def test_waiting_match_still_keeps_when_its_pr_is_open_unknown_or_another_repo(self):
        done = {"o/r#91": "MERGED", "o/r#93": "OPEN"}
        cases = [
            ("Waiting for #93 to merge.", "o/r"),
            ("Waiting for #94 to merge.", "o/r"),
            ("Waiting for #91 to merge.", None),
            ("Waiting for #91 and #93 to merge.", "o/r"),
            ("Waiting for p/q#91 to merge.", "o/r"),
            ("#91 merged. Still waiting for the 19:30 bounce report.", "o/r"),
            ("Orchestrator done; #91 live; 4 PRs await you", "o/r"),


            ("Awaiting the merge OK for #91.\n\nhttps://github.com/p/q/pull/91", "o/r"),
        ]
        for final, repo in cases:
            t = term("mac/t1", final=final, repo=repo, pr_states=done)
            self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T5"], final)

    def test_non_waiting_matches_about_a_merged_pr_still_keep(self):
        done = {"o/r#91": "MERGED"}
        for final in ("Done.\n\nMay I merge #91?", "Should I open a follow-up to #91 next.", "Want me to revert #91."):
            t = term("mac/t1", final=final, repo="o/r", pr_states=done)
            self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T5"], final)

    def test_unpushed_about_a_merged_pr_is_not_a_reason_to_keep(self):

        done = {"o/r#29": "MERGED", "o/r#30": "OPEN"}
        t = term("mac/t4j", msg="account binding fix (#29) unpushed", repo="o/r", pr_states=done)
        v = verdicts([t], ctx())["mac/t4j"]
        self.assertEqual(v["kind"], "close")
        self.assertTrue(v["evidence"]["t5_ignored"])
        for msg in ("account binding fix (#30) unpushed", "follow-up fix unpushed"):
            t = term("mac/t4j", msg=msg, repo="o/r", pr_states=done)
            self.assertEqual(ids(verdicts([t], ctx())["mac/t4j"]), ["T5"], msg)

    def test_it_after_a_sentence_naming_a_merged_pr_is_settled_by_that_pr(self):


        for final in ("**Job 9: PASS for #91 at `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`.** "
                      "It stays unmerged until Exampleuser says so.\n\nNothing is running on my side.",
                      "Job 9: PASS for #91 at 1c9ff74. It stays unmerged until Exampleuser says so."):
            t = term("model-node/t55", final=final, repo="o/r", pr_states={"o/r#91": "MERGED"})
            self.assertEqual(sweep.settled_pr_refs_wanted(final, "o/r"), {"o/r#91"}, final)
            v = verdicts([t], ctx())["model-node/t55"]
            self.assertEqual(v["kind"], "close", final)
            self.assertTrue(v["evidence"]["t5_ignored"], final)
            for states in ({"o/r#91": "OPEN"}, {}):
                t = term("model-node/t55", final=final, repo="o/r", pr_states=states)
                self.assertEqual(ids(verdicts([t], ctx())["model-node/t55"]), ["T5"], (final, states))

        for final in ("#91 merged. Still waiting for the 19:30 bounce report.",
                      "#91 merged. The docs fix is separate. It stays unmerged until Exampleuser says so."):
            t = term("mac/t1", final=final, repo="o/r", pr_states={"o/r#91": "MERGED"})
            self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T5"], final)

    def test_until_another_terminal_says_is_not_the_owner(self):

        for final in ("My other PRs are on hold. I won't update any of them until t5c says so.",
                      "Parked until t12b confirms the build."):
            self.assertEqual(verdicts([term("mac/t1", final=final)], ctx())["mac/t1"]["kind"], "close", final)
        for final in ("It stays unmerged until Exampleuser says so.", "Parked until Exampleuser decides."):
            self.assertEqual(ids(verdicts([term("mac/t1", final=final)], ctx())["mac/t1"]), ["T5"], final)

    def test_status_wait_for_merged_pr_is_ignored_too(self):
        t = term("mac/t1", msg="pushed bdd0635 to #91, awaiting merge", repo="o/r", pr_states={"o/r#91": "MERGED"})
        self.assertEqual(verdicts([t], ctx())["mac/t1"]["kind"], "close")

    def test_screen_suggestion_line_is_never_read(self):


        t = term("mac/t1", final="All done; PR merged.", title="claude",
                 screen="● All done; PR merged.\n\n> Should I also deploy it to production?  (suggestion)\n")
        self.assertEqual(verdicts([t], ctx())["mac/t1"]["kind"], "close")

    def test_every_failed_check_is_listed(self):
        t = term("mac/t1", state="working", status_ms=NOW - HOUR, msg="should I merge?")
        self.assertEqual(ids(verdicts([t], ctx())["mac/t1"]), ["T2", "T3", "T5"])


class WorktreeVerdicts(unittest.TestCase):
    def judge(self, w, **c):
        return sweep.judge_worktree(w, ctx(**c))

    def test_clean_merged_worktree_removes(self):
        v = self.judge(wt("/w"))
        self.assertEqual((v["kind"], v["reasons"]), ("close", []))

    def test_main_checkout_stays(self):
        self.assertEqual(ids(self.judge(wt("/w", is_main=True))), ["W1"])

    def test_dirty_or_unknown_status_stays(self):
        self.assertEqual(ids(self.judge(wt("/w", dirty_count=1))), ["W2"])
        self.assertEqual(ids(self.judge(wt("/w", status_ok=False, dirty_count=None))), ["W2"])

    def test_missing_folder_is_not_dirty(self):
        self.assertEqual(self.judge(wt("/w", exists=False, prunable=True, dirty_count=None))["kind"], "close")

    def test_pushed_but_unmerged_tip_is_safe(self):
        self.assertEqual(self.judge(wt("/w", ancestor_of_default=False))["kind"], "close")

    def test_unpushed_commits_stay(self):
        v = self.judge(wt("/w", ancestor_of_default=False, upstream_remote_sha="other",
                          unpushed_count=1, remote_ref_containing=None))
        self.assertEqual(ids(v), ["W3"])

    def test_upstream_deleted_from_remote_stays_unless_pr_with_same_sha_merged(self):
        w = wt("/w", ancestor_of_default=False, upstream_remote_sha=None, unpushed_count=1, remote_ref_containing=None)
        self.assertEqual(ids(self.judge(w)), ["W3"])
        w["prs_by_sha"] = [{"number": 3, "state": "MERGED"}]
        self.assertEqual(self.judge(w)["kind"], "close")
        w["prs_by_sha"] = [{"number": 3, "state": "CLOSED"}]
        self.assertEqual(ids(self.judge(w)), ["W3"])

    def test_no_upstream_and_not_merged_stays(self):
        w = wt("/w", upstream=None, ancestor_of_default=False, unpushed_count=1, remote_ref_containing=None)
        self.assertEqual(ids(self.judge(w)), ["W3"])

    def test_tip_behind_its_upstream_is_safe(self):

        w = wt("/w", ancestor_of_default=False, upstream_remote_sha="newer", unpushed_count=0,
               remote_ref_containing="refs/heads/feat/x")
        self.assertEqual(self.judge(w)["kind"], "close")

    def test_tip_only_behind_its_tracking_ref_is_safe_after_the_remote_branch_is_gone(self):


        w = wt("/w", ancestor_of_default=False, upstream_remote_sha=None, unpushed_count=3,
               remote_ref_containing=None, upstream_ahead=0, upstream_behind=16)
        v = self.judge(w)
        self.assertEqual(v["kind"], "close")
        self.assertIn("16 behind", sweep.tip_is_safe(w)[1])
        for ahead, behind in ((1, 16), (0, 0), (None, None)):
            w.update(upstream_ahead=ahead, upstream_behind=behind)
            self.assertEqual(ids(self.judge(w)), ["W3"], (ahead, behind))

    def test_detached_tip_inside_another_remote_branch_or_tag_is_safe(self):
        for ref in ("refs/heads/feat/other", "refs/tags/archive/x", "refs/pull/7/head"):
            w = wt("/w", branch=None, upstream=None, upstream_remote_sha=None, ancestor_of_default=False,
                   unpushed_count=0, remote_ref_containing=ref)
            v = self.judge(w)
            self.assertEqual(v["kind"], "close", ref)
            self.assertIn(ref, sweep.tip_is_safe(w)[1])

    def test_remote_tip_missing_locally_is_decided_by_github_compare(self):
        w = wt("/w", ancestor_of_default=False, upstream_remote_sha="9d71", unpushed_count=2,
               remote_ref_containing=None, remote_tips_absent=[{"ref": "refs/heads/feat/x", "sha": "9d71"}])
        self.assertEqual(ids(self.judge(w)), ["W3"])
        self.assertIn("not in the local object store", self.judge(w)["reasons"][0]["why"])
        w["github_contains"] = {"ref": "refs/heads/feat/x", "sha": "9d71", "status": "ahead"}
        self.assertEqual(self.judge(w)["kind"], "close")

    def test_unreadable_remote_refs_stay_even_if_stale_tracking_ref_matches(self):
        w = wt("/w", ancestor_of_default=False, upstream_remote_sha="abc", unpushed_count=None,
               remote_ref_containing=None)
        v = self.judge(w)
        self.assertEqual(ids(v), ["W3"])
        self.assertIn("could not be read", v["reasons"][0]["why"])

    def test_open_pr_stays_closed_pr_does_not(self):
        w = wt("/w", prs_by_branch=[{"number": 9, "state": "OPEN", "url": "u"}])
        self.assertEqual(ids(self.judge(w)), ["W4"])
        w["prs_by_branch"] = [{"number": 9, "state": "CLOSED"}]
        self.assertEqual(self.judge(w)["kind"], "close")

    def test_unreadable_pr_state_stays(self):
        self.assertEqual(ids(self.judge(wt("/w", prs_unknown=True))), ["W4"])

    def test_live_terminal_inside_stays_only_on_same_machine(self):
        self.assertEqual(ids(self.judge(wt("/w"), live_cwds={"mac": [("terminal mac/t1", "/w/src")]})), ["W5"])
        self.assertEqual(self.judge(wt("/w"), live_cwds={"model-node": [("model-node/t1", "/w")]})["kind"], "close")
        self.assertEqual(self.judge(wt("/w"), live_cwds={"mac": [("mac/t1", "/w-other")]})["kind"], "close")

    def test_live_process_inside_or_unreadable_processes_stay(self):
        v = self.judge(wt("/w"), live_cwds={"mac": [("process 42 node", "/w")]})
        self.assertEqual(ids(v), ["W5"])
        self.assertIn("process 42 node", v["reasons"][0]["why"])
        c = ctx()
        c["processes_unknown"] = {"mac"}
        self.assertEqual(ids(sweep.judge_worktree(wt("/w"), c)), ["W5"])

    def test_ignored_env_file_stays_but_build_output_goes(self):
        v = self.judge(wt("/w", ignored_all=["node_modules/", "apps/x/dist/", ".env"]))
        self.assertEqual(ids(v), ["W7"])
        self.assertIn(".env", v["reasons"][0]["why"])
        self.assertEqual(ids(self.judge(wt("/w", ignored_all=["node_modules/", "a/__pycache__/", "x.log"]))), [])

    def test_generated_output_from_builds_and_clis_goes(self):
        ignored = ["backend/generated/", "demo-catalog/packages/prisma/generated/", "frontend/src/plateCounter/generated/",
                   "demo-catalog/apps/mobile/expo-env.d.ts", ".vercel/project.json", ".vercel/README.txt",
                   ".vercel/output/static/index.html", "infra/.terraform/providers/registry.terraform.io/x/aws/5/bin",
                   "infra/.terraform/modules/vpc/main.tf", "infra/.terraform/notifier.zip",
                   "demo-catalog/apps/workbench/.clerk/.tmp/keyless.json", "demo-catalog/apps/workbench/.clerk/.tmp/README.md"]
        self.assertEqual(self.judge(wt("/w", ignored_all=ignored))["kind"], "close")

    def test_secrets_state_and_local_data_stay_even_inside_allowed_folders(self):
        for path in (".env", "backend/.env", "mobile/.env.local", ".vercel/.env.production.local",
                     "infra/terraform.tfstate", "infra/terraform.tfstate.backup", "infra/.terraform/terraform.tfstate",
                     "infra/aws/backend.hcl", ".claude/settings.local.json", "demo-catalog/eval-data/",
                     "demo-catalog/local-artifacts/run1/out.json", "x/local-artifacts/dist/", "eval-data/node_modules/",
                     ".vercel/", ".terraform/", ".clerk/", ".clerk/other.json", "infra/.terraform/environment",
                     "public/system/images/qr/1.png", ".impeccable/questions/roll.json", "notes.md"):
            v = self.judge(wt("/w", ignored_all=["node_modules/", path]))
            self.assertEqual(ids(v), ["W7"], path)

    def test_locked_stays(self):
        self.assertEqual(ids(self.judge(wt("/w", locked=True, lock_reason="agent"))), ["W6"])


class ParentResolution(unittest.TestCase):
    def test_parent_from_hc_ls_is_mac_view(self):
        self.assertEqual(sweep.resolve_parent({"machine": "lab-node", "parent_raw": "t53"}, {}), "mac/t53")
        self.assertEqual(sweep.resolve_parent({"machine": "mac", "parent_raw": "model-node/t4"}, {}), "model-node/t4")

    def test_spawned_by_label_is_local_to_child_machine(self):
        t = {"machine": "model-node", "parent_raw": None, "labels": {"spawned-by": "t4j"}}
        self.assertEqual(sweep.resolve_parent(t, {}), "model-node/t4j")

    def test_spawned_by_created_ms_picks_the_matching_terminal(self):
        live = {"t53": [{"id": "model-node/t53", "created_ms": 1}, {"id": "mac/t53", "created_ms": 2}]}
        t = {"machine": "lab-node", "parent_raw": None, "labels": {"spawned-by": "t53", "spawned-by-created-ms": "2"}}
        self.assertEqual(sweep.resolve_parent(t, live), "mac/t53")
        t["labels"]["spawned-by-created-ms"] = "3"
        self.assertIsNone(sweep.resolve_parent(t, live))


class OpenAsks(unittest.TestCase):


    def ask(self, key, state, machine="model-node", terminal="t59"):
        return {"key": key, "state": state, "question": "Go ahead?", "asked_at": "2026-12-03T06:14:00Z",
                "desk": "/opt/demo/desks/product/planner", "desk_path": "/opt/demo/desks/product/planner",
                "asked_by": {"label": f"Product / plate-synth ({machine}/{terminal})", "machine": machine,
                             "terminal": terminal}}

    def judged(self, t, c=None):
        return verdicts([t], c or ctx())[t["id"]]

    def test_needs_owner_label_keeps(self):
        v = self.judged(term("model-node/t59", labels={"needs-owner": "r17-go-ahead"}))
        self.assertEqual(v["kind"], "keep")
        self.assertEqual(ids(v), ["T9"])
        self.assertIn("needs-owner=r17-go-ahead", v["reasons"][0]["why"])

    def test_empty_needs_owner_label_does_not_keep(self):
        self.assertEqual(self.judged(term("model-node/t59", labels={"needs-owner": ""}))["kind"], "close")

    def test_open_ask_keeps_even_without_the_label(self):
        found = {"model-node": [self.ask("r17-go-ahead", "open")]}
        t = term("model-node/t59", open_asks=sweep.asks_by_terminal(found).get("model-node/t59", []))
        v = self.judged(t)
        self.assertEqual(ids(v), ["T9"])
        self.assertIn("`r17-go-ahead`", v["reasons"][0]["why"])

    def test_closed_or_withdrawn_ask_does_not_keep(self):
        found = {"model-node": [self.ask("old-q", "closed"), self.ask("dropped-q", "withdrawn")]}
        self.assertEqual(sweep.asks_by_terminal(found), {})
        t = term("model-node/t59", open_asks=sweep.asks_by_terminal(found).get("model-node/t59", []))
        self.assertEqual(self.judged(t)["kind"], "close")

    def test_ask_counts_only_for_a_terminal_on_the_desks_machine(self):


        found = {"model-node": [self.ask("water-q", "open", machine="mac", terminal="t56"),
                             self.ask("r17", "open", machine="model-node", terminal="t59")],
                 "mac": [self.ask("mac-q", "open", machine="mac", terminal="t57")]}
        by = sweep.asks_by_terminal(found)
        self.assertEqual(sorted(by), ["mac/t57", "model-node/t59"])
        self.assertEqual(by["mac/t57"][0]["machine"], "mac")
        self.assertEqual(self.judged(term("model-node/t56", open_asks=by.get("model-node/t56", [])))["kind"], "close")

    def test_explicit_cross_desk_ask_keeps_only_the_origin_terminal(self):
        ask = dict(self.ask("water-q", "open", machine="hub-node", terminal="t56"), cross_desk=True)
        by = sweep.asks_by_terminal({"model-node": [ask]})
        self.assertEqual(list(by), ["hub-node/t56"])
        self.assertEqual(by["hub-node/t56"][0]["machine"], "model-node")
        self.assertEqual(ids(self.judged(term("hub-node/t56", open_asks=by["hub-node/t56"]))), ["T9"])
        self.assertEqual(self.judged(term("model-node/t56"))["kind"], "close")
        self.assertEqual(sweep.asks_by_terminal({"model-node": [dict(ask, state="closed")]}), {})

    def test_unreadable_asks_keep_that_machines_terminals_only(self):
        c = ctx()
        c["asks_unknown"] = {"hub-node"}
        v = self.judged(term("hub-node/t1"), c)
        self.assertEqual(ids(v), ["T9"])
        self.assertIn("hub-node", v["reasons"][0]["why"])
        self.assertEqual(self.judged(term("model-node/t1"), c)["kind"], "close")

    def test_gather_host_reads_asks_files_and_skips_worktrees(self):
        import gather_host
        with tempfile.TemporaryDirectory() as root:
            desk = Path(root) / "product" / "planner"
            (desk / "ASKS").mkdir(parents=True)
            (desk / "ASKS" / "r17.json").write_text('{"key": "r17", "state": "open", '
                                                     '"asked_by": {"machine": "model-node", "terminal": "t59"}}')
            (desk / "ASKS" / "bad.json").write_text("{not json")
            hidden = desk / "worktrees" / "x" / "ASKS"
            hidden.mkdir(parents=True)
            (hidden / "w.json").write_text('{"key": "w", "state": "open"}')
            found = gather_host.open_asks([root])
        self.assertEqual(sorted(a.get("key", a["state"]) for a in found), ["r17", "unreadable"])
        self.assertEqual(found[1]["desk_path"], str(desk))
        self.assertEqual(list(sweep.asks_by_terminal({"model-node": found})), ["model-node/t59"])


class WaitingOnAnotherSession(unittest.TestCase):


    def waiter(self, on="hub-node/t1b", **labels):
        base = {"waiting-on": on, "waiting-for": "the go-ahead to synthesize plates",
                "waiting-since": "2027-01-15T06:00:00Z"}
        base.update(labels)

        return term("model-node/t59", final="Plates drafted. Holding.", labels=base)

    def judge(self, terms, unreachable=()):
        c = ctx()
        c["unreachable"] = set(unreachable)
        return verdicts(terms, c)

    def test_wait_on_a_working_session_keeps_without_a_flag(self):
        lead = term("hub-node/t1b", state="working", name="tooling-lead", space="Tooling")
        v = self.judge([self.waiter(), lead])["model-node/t59"]
        self.assertEqual(ids(v), ["T5"])
        why = v["reasons"][0]["why"]
        self.assertIn('Waiting on hub-node/t1b for "the go-ahead to synthesize plates" since 2027-01-15T06:00:00Z', why)
        self.assertIn("awaited session: working: Tooling / tooling-lead (hub-node t1b)", why)
        self.assertNotIn("FLAG", why)
        w = v["reasons"][0]["evidence"]["waiting_on"]
        self.assertEqual((w["on"], w["flagged"]), ("hub-node/t1b", False))
        self.assertAlmostEqual(w["hours"], (NOW - sweep.iso_ms("2027-01-15T06:00:00Z")) / HOUR)

    def test_wait_on_a_gone_session_is_flagged(self):
        v = self.judge([self.waiter()])["model-node/t59"]
        self.assertIn("gone (no live terminal)", v["reasons"][0]["why"])
        self.assertIn("FLAG", v["reasons"][0]["why"])
        self.assertTrue(v["reasons"][0]["evidence"]["waiting_on"]["flagged"])

    def test_wait_on_an_idle_session_is_flagged_with_its_quiet_time(self):
        lead = term("hub-node/t1b", state="idle", status_ms=NOW - 5 * HOUR)
        v = self.judge([self.waiter(), lead])
        why = v["model-node/t59"]["reasons"][0]["why"]
        self.assertIn("idle for 5.0 h", why)
        self.assertIn("FLAG: nobody will answer, the awaited session is idle for 5.0 h", why)

    def test_reused_terminal_id_counts_as_gone(self):
        lead = term("hub-node/t1b", state="working", created_ms=NOW - HOUR)
        v = self.judge([self.waiter(**{"waiting-on-created-ms": str(NOW - 48 * HOUR)}), lead])
        self.assertIn("its id now belongs to a newer terminal", v["model-node/t59"]["reasons"][0]["why"])
        same = self.judge([self.waiter(**{"waiting-on-created-ms": str(NOW - HOUR)}), lead])
        self.assertNotIn("FLAG", same["model-node/t59"]["reasons"][0]["why"])

    def test_unreachable_machine_is_unknown_not_flagged(self):
        v = self.judge([self.waiter(on="archive-node/t3")], unreachable=["archive-node"])["model-node/t59"]
        self.assertIn("unknown (archive-node unreachable)", v["reasons"][0]["why"])
        self.assertFalse(v["reasons"][0]["evidence"]["waiting_on"]["flagged"])

    def test_bare_waiting_on_is_on_the_waiters_machine(self):
        peer = term("model-node/t60", state="working")
        v = self.judge([self.waiter(on="t60"), peer])["model-node/t59"]
        self.assertEqual(v["reasons"][0]["evidence"]["waiting_on"]["on"], "model-node/t60")
        self.assertNotIn("FLAG", v["reasons"][0]["why"])

    def test_cleared_label_closes(self):
        t = term("model-node/t59", final="Plates drafted. Holding.", labels={"waiting-on": ""})
        self.assertEqual(self.judge([t])["model-node/t59"]["kind"], "close")

    def test_report_lists_waits_flagged_first(self):
        lead = term("hub-node/t1b", state="working")
        other = term("mac/t7", labels={"waiting-on": "mac/t99", "waiting-for": "review",
                                       "waiting-since": "2027-01-15T07:00:00Z"})
        terms = [self.waiter(), lead, other]
        c = ctx()
        c["unreachable"] = set()
        g = {"terminals": terms, "ctx": c, "notes": [], "self_id": None, "leases": {}, "local": "mac",
             "unreachable": []}
        out = sweep.render_terminals(g, sweep.judge_terminals(terms, c))
        section = out.split("## Waiting on another session (2)")[1].split("## Keep")[0]
        lines = [l for l in section.splitlines() if l.startswith("- ")]
        self.assertTrue(lines[0].startswith("- **FLAG** Product / t7-name (mac t7) waits on mac/t99 for \"review\""))
        self.assertIn("awaited: gone (no live terminal)", lines[0])
        self.assertIn("t59-name (model-node t59) waits on hub-node/t1b", lines[1])


class TelegramMapping(unittest.TestCase):
    def test_bindings_map_to_current_occupant_and_asks_follow(self):
        terms = [term("mac/t1", created_ms=1_000_000), term("lab-node/t2", created_ms=1_000_000),
                 term("model-node/t3", created_ms=5_000_000_000)]
        tg = {"now": 100, "bindings": [
            {"binding_id": 1, "display_name": "A", "target_id": "mac/t1:ff", "created_at": 2_000},
            {"binding_id": 2, "display_name": "B", "target_id": "t2:ff", "created_at": 2_000},
            {"binding_id": 3, "display_name": "old", "target_id": "model-node/t3:ff", "created_at": 2_000},
        ], "asks": [
            {"payload_json": '{"binding_id": 1, "key": "pick"}', "expires_at": 200},
            {"payload_json": '{"binding_id": 2, "key": "gone"}', "expires_at": 50},
            {"payload_json": '{"binding_id": 3, "key": "stale"}', "expires_at": 200},
        ]}
        out = sweep.telegram_by_terminal(tg, terms)
        self.assertEqual(out["mac/t1"], {"link": "A", "asks": ["pick"]})
        self.assertEqual(out["lab-node/t2"], {"link": "B", "asks": []})
        self.assertNotIn("model-node/t3", out)


class OnlyList(unittest.TestCase):


    def test_only_listed_targets_still_judged_close_are_acted_on(self):
        terms = [term("mac/t1"), term("model-node/t1"), term("mac/t2", state="working"), term("mac/t3")]
        vs = sweep.judge_terminals(terms, ctx())
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "only.txt"
            f.write_text("# reviewed 2026-12-03\nmodel-node/t1\n\nmac/t2  # now working\nmac/t9\n")
            only = sweep.read_only_list(f)
        self.assertEqual(only, {"model-node/t1", "mac/t2", "mac/t9"})
        chosen, notes = sweep.restrict(vs, only)
        self.assertEqual([v["id"] for v in chosen if v["kind"] == "close"], ["model-node/t1"])
        self.assertTrue(any(n.startswith("SKIP mac/t2") and "T2" in n for n in notes))
        self.assertIn("NOT FOUND mac/t9: listed, but no such target now.", notes)
        self.assertIn("LEFT 2 target(s) judged close but not listed.", notes)

    def test_worktrees_are_named_machine_colon_path(self):
        vs = [sweep.judge_worktree(wt("/w/a"), ctx()), sweep.judge_worktree(wt("/w/b"), ctx()),
              sweep.judge_worktree(dict(wt("/w/a"), machine="model-node"), ctx())]
        chosen, _ = sweep.restrict(vs, {"mac:/w/a"})
        self.assertEqual([(v["machine"], v["target"]) for v in chosen], [("mac", "/w/a")])

    def test_no_list_keeps_every_verdict(self):
        vs = sweep.judge_terminals([term("mac/t1")], ctx())
        self.assertEqual(sweep.restrict(vs, None), (vs, []))

    @patch.object(sweep, "python_on", return_value=wt("/w/a"))
    def test_keep_branches_never_runs_branch_delete(self, recheck):
        calls = []
        real = sweep.on_machine
        sweep.on_machine = lambda m, argv, **kw: calls.append(argv) or (0, "", "")
        try:
            w = wt("/w/a")
            g = {"worktrees": [w]}
            sweep.apply_worktrees(g, [sweep.judge_worktree(w, ctx())], keep_branches=True)
            self.assertFalse(any("branch" in argv for argv in calls), calls)
            self.assertTrue(any(argv[3:5] == ["worktree", "remove"] and "--force" not in argv for argv in calls))
            calls.clear()
            sweep.apply_worktrees(g, [sweep.judge_worktree(w, ctx())])
            self.assertTrue(any("branch" in argv for argv in calls))
        finally:
            sweep.on_machine = real


if __name__ == "__main__":
    unittest.main()
