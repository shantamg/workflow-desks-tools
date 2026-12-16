# Review source
'test child watch'
import json
import os
from unittest.mock import patch

from test_desk import NOW, call, desk
from test_ready_leads import World
from test_roles_decisions import SpawnBase

OLD, NEW, NEWER, MERGE = "a" * 40, "b" * 40, "c" * 40, "d" * 40


class ChildWatch(SpawnBase, World):
    def setUp(self):
        super().setUp()
        self.term("t31", name="lead", role="lead", desk=str(self.d))
        self.term("t32", name="child", role="worker", desk=str(self.d), item="kv4c", child_of=f"7@{OLD}")
        self.registry = self.tmp / "registry.json"
        self.registry.write_text(json.dumps({"desks": [{"path": str(self.d), "machine": "hub-node"}]}))
        self.journal(cmd="verify-post", repo="project", pr=7, sha=OLD)
        self.journal(cmd="child-of", item="kv4c", branch="tooling/child", repo="project", pr=7, sha=OLD,
                     parent_branch="tooling/parent", terminal="t32")

    def journal(self, **record):
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"at": "2026-12-10T10:00:00Z", **record}) + "\n")

    def told(self):
        rows = [json.loads(line) for line in (self.d / desk.STATUS_JOURNAL).read_text().splitlines()]
        return [(r["kind"], r["sha"], r["target"]) for r in rows if r.get("cmd") == "child-told"]

    def watch(self):
        os.environ.pop("HC_TERMINAL_ID", None)
        logged, real = [], desk.watch_log
        with patch.object(desk, "now_ms", return_value=NOW), \
                patch.object(desk, "watch_log", side_effect=lambda line: (logged.append(line), real(line))[1]):
            code, _, err = call("watch", "--registry", str(self.registry), "--out", str(self.tmp / "hq"))
        self.assertEqual(code, 0, err)
        self.out = "\n".join(logged)
        return [s for s in self.sends() if "parent PR #7" in s["text"]]

    def test_nothing_is_said_while_the_parent_stays_at_the_frozen_head(self):
        self.assertEqual(self.watch(), [])
        self.assertEqual(self.told(), [])

    def test_a_new_reviewed_head_tells_the_childs_worker_once(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t32")
        self.assertEqual(sent["text"],
                         f"[desk watch] parent PR #7 of the child branch tooling/child (^kv4c) was reviewed at a new "
                         f"head {NEW}; the branch started from {OLD}. Rebase it (`git fetch origin pull/7/head && git "
                         f"rebase --onto {NEW} {OLD}`), rerun its checks and have the new head verified.")
        self.assertEqual(self.told(), [("moved", NEW, "t32")])
        self.assertEqual(len(self.watch()), 1)

    def test_a_second_move_does_not_assume_the_first_rebase_was_done(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        self.watch()
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEWER)
        sent = self.watch()
        self.assertEqual(len(sent), 2)
        self.assertIn(f"the branch started from {OLD} and was told to rebase onto {NEW[:12]}. Rebase it "
                      f"(`git fetch origin pull/7/head && for base in {NEW} {OLD}; do git merge-base --is-ancestor "
                      f"$base HEAD && break; done && git rebase --onto {NEWER} $base`)", sent[-1]["text"])
        self.assertEqual(self.told(), [("moved", NEW, "t32"), ("moved", NEWER, "t32")])
        self.assertEqual(len(self.watch()), 2)

    def test_the_second_command_takes_the_base_the_branch_really_holds(self):


        import re
        import subprocess
        repo = self.tmp / "stack"

        def git(*argv):
            return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *argv],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def commit(name):
            (repo / name).write_text(name)
            git("add", name)
            git("commit", "-q", "-m", name)
            return git("rev-parse", "HEAD")

        repo.mkdir()
        git("init", "-q", "-b", "parent")
        old = commit("p1")
        git("checkout", "-q", "-b", "lazy")
        commit("lazy-work")
        git("checkout", "-q", "parent")
        new = commit("p2")
        git("checkout", "-q", "-b", "diligent", "lazy")
        git("rebase", "-q", "--onto", new, old)
        git("checkout", "-q", "parent")
        newer = commit("p3")
        (self.d / desk.STATUS_JOURNAL).write_text("")
        self.journal(cmd="child-of", item="kv4c", branch="tooling/child", repo="project", pr=7, sha=old,
                     parent_branch="tooling/parent", terminal="t32")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=new)
        self.watch()
        self.journal(cmd="verify-post", repo="project", pr=7, sha=newer)
        command = re.search(r"Rebase it \(`git fetch origin pull/7/head && (.*?)`\)", self.watch()[-1]["text"]).group(1)
        for branch, work in (("lazy", "lazy-work"), ("diligent", "lazy-work")):
            git("checkout", "-q", branch)
            subprocess.run(["bash", "-c", command], cwd=repo, check=True, capture_output=True,
                           env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
            self.assertEqual(git("log", "--format=%s", "parent..HEAD"), work)
            self.assertEqual(git("merge-base", "HEAD", "parent"), newer)

    def test_without_a_live_worker_the_lead_is_told(self):
        self.term("t32", state="finished", name="child", role="worker", desk=str(self.d), item="kv4c",
                  child_of=f"7@{OLD}")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t31")
        self.assertEqual(self.told(), [("moved", NEW, "t31")])

    def test_a_landed_parent_says_what_is_still_owed(self):
        self.journal(cmd="merge", repo="project", pr=7, head=OLD, merge=MERGE, on_base=True)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t32")
        self.assertIn("parent PR #7 of the child branch tooling/child (^kv4c) has landed. Still owed: retarget its PR "
                      "to the default branch, merge the default branch into it, and have the final head verified.",
                      sent["text"])
        self.assertEqual(self.told(), [("landed", MERGE, "t32")])
        self.assertEqual(len(self.watch()), 1)

    def test_reviews_of_other_prs_and_odd_records_change_nothing(self):
        self.journal(cmd="verify-post", repo="project", pr=8, sha=NEW)
        self.journal(cmd="verify-post", repo="other", pr=7, sha=NEW)
        self.journal(cmd="verify-post", repo=["project"], pr="7", sha=NEW)
        self.journal(cmd="child-of", repo="project", pr=7, branch=["x"], sha=NEW)
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write('"child-of" {not json\n')
        self.assertEqual(self.watch(), [])

    def test_a_row_nested_too_deeply_for_the_parser_is_passed_over(self):
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write('{"cmd": "child-told", "branch": ' + "[" * 100000 + "]" * 100000 + "}\n")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t32")
        self.assertEqual(self.out.count("journal line 3 skipped (not JSON)"), 1, self.out)

    def test_a_command_name_written_with_escapes_still_counts(self):
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write(json.dumps({"cmd": "child-of", "item": "mn78", "branch": "tooling/sibling", "repo": "project",
                                "pr": 7, "sha": OLD, "terminal": "t33"}).replace("child-of", "child\\u002dof") + "\n")
            f.write(json.dumps({"cmd": "verify-post", "repo": "project", "pr": 7, "sha": NEW})
                    .replace("verify-post", "verify\\u002dpost") + "\n")
        self.assertEqual(sorted(s["target"] for s in self.watch()), ["t32", "t33"])

    def test_unicode_line_separators_inside_a_string_do_not_end_a_line(self):

        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        with open(self.d / desk.STATUS_JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps({"cmd": "status", "text": "a\u2028b\u2029c\x85d"}, ensure_ascii=False) + "\n")
            f.write(json.dumps({"cmd": "child-of", "item": "mn78", "branch": "tooling/sibling", "repo": "project",
                                "pr": 7, "sha": OLD, "terminal": "t33", "parent_branch": "p\u2028q\x85r"},
                               ensure_ascii=False) + "\n")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        self.assertEqual(sorted(s["target"] for s in self.watch()), ["t32", "t33"])
        self.assertNotIn("skipped", self.out)

    def test_a_raw_carriage_return_does_not_end_a_line(self):
        with open(self.d / desk.STATUS_JOURNAL, "a", newline="") as f:
            f.write("{not\rjson\r\n" + "{bad\rline\n")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t32")
        self.assertEqual(self.out.count("skipped (not JSON)"), 2, self.out)
        self.assertIn("journal line 3 skipped", self.out)
        self.assertIn("journal line 4 skipped", self.out)

    def test_a_blank_line_is_one_logged_skip_and_the_rows_after_it_count(self):
        with open(self.d / desk.STATUS_JOURNAL, "a") as f:
            f.write("   \n")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t32")
        self.assertEqual(self.out.count("journal line 3 skipped (not JSON)"), 1, self.out)

    def test_one_childs_failure_is_said_once_and_the_next_child_is_still_told(self):
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        self.journal(cmd="child-of", item="mn78", branch="tooling/sibling", repo="project", pr=7, sha=OLD,
                     terminal="t33")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        real = desk.verifier_send

        def send(target, message, processes):
            if target == "t32":
                raise ValueError("embedded null byte")
            return real(target, message, processes)

        with patch.object(desk, "verifier_send", side_effect=send):
            sent = self.watch()
        self.assertEqual([s["target"] for s in sent], ["t33"])
        self.assertEqual(self.out.count("child tooling/child of #7: not told (ValueError)"), 1, self.out)
        self.assertEqual(self.told(), [("moved", NEW, "t33")])
        self.assertEqual([s["target"] for s in self.watch()], ["t33", "t32"])

    def test_any_failure_reading_one_desks_children_is_reported_and_the_watch_goes_on(self):
        with patch.object(desk, "child_moves", side_effect=RuntimeError("boom")):
            self.assertEqual(self.watch(), [])
        self.assertIn("child branches not checked (RuntimeError)", self.out)

    def test_a_send_that_fails_is_tried_again_on_the_next_pass(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        with patch.object(desk, "verifier_send", return_value=False):
            self.watch()
        self.assertEqual(self.told(), [])
        self.assertEqual(len(self.watch()), 1)
        self.assertEqual(self.told(), [("moved", NEW, "t32")])

    def test_two_children_of_one_parent_are_each_told_through_their_own_worker(self):
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        self.journal(cmd="child-of", item="mn78", branch="tooling/sibling", repo="project", pr=7, sha=OLD,
                     parent_branch="tooling/parent", terminal="t33")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        sent = {s["target"]: s["text"] for s in self.watch()}
        self.assertEqual(sorted(sent), ["t32", "t33"])
        self.assertIn("the child branch tooling/child (^kv4c)", sent["t32"])
        self.assertIn("the child branch tooling/sibling (^mn78)", sent["t33"])

    def test_a_child_whose_worker_is_gone_is_not_sent_to_a_siblings_worker(self):
        self.term("t32", state="finished", name="child", role="worker", desk=str(self.d), item="kv4c",
                  child_of=f"7@{OLD}")
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        (sent,) = self.watch()
        self.assertEqual(sent["target"], "t31")
        self.assertIn("tooling/child (^kv4c)", sent["text"])

    def test_two_children_on_one_item_are_never_crossed(self):

        self.term("t33", name="second", role="worker", desk=str(self.d), item="kv4c", child_of=f"7@{OLD}")
        self.journal(cmd="child-of", item="kv4c", branch="tooling/second", repo="project", pr=7, sha=OLD,
                     parent_branch="tooling/parent", terminal="t33")
        self.term("t32", state="finished", name="child", role="worker", desk=str(self.d), item="kv4c",
                  child_of=f"7@{OLD}")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        sent = {s["text"].split(" was reviewed")[0].split("branch ")[1]: s["target"] for s in self.watch()}
        self.assertEqual(sent, {"tooling/child (^kv4c)": "t31", "tooling/second (^kv4c)": "t33"})

    def test_a_record_without_a_terminal_or_a_terminal_without_the_label_goes_to_the_lead(self):
        self.journal(cmd="child-of", branch="tooling/loose", repo="project", pr=7, sha=OLD,
                     parent_branch="tooling/parent")
        self.term("t33", name="reused", role="worker", desk=str(self.d), item="mn78")
        self.journal(cmd="child-of", item="mn78", branch="tooling/sibling", repo="project", pr=7, sha=OLD,
                     parent_branch="tooling/parent", terminal="t33")
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        sent = {s["text"].split(" was reviewed")[0].split("branch ")[1]: s["target"] for s in self.watch()}
        self.assertEqual(sent, {"tooling/loose": "t31", "tooling/sibling (^mn78)": "t31",
                                "tooling/child (^kv4c)": "t32"})

    def test_a_journal_that_cannot_be_read_is_reported_and_nothing_is_sent(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        with patch.object(desk, "child_moves", side_effect=PermissionError(13, "Permission denied: /secret")):
            self.assertEqual(self.watch(), [])
        self.assertIn("child branches not checked (PermissionError)", self.out)
        self.assertNotIn("/secret", self.out)

    def test_a_telling_that_cannot_be_recorded_says_so(self):
        self.journal(cmd="verify-post", repo="project", pr=7, sha=NEW)
        real = desk.journal_append

        def no_write(folder, record, *a, **kw):
            if record.get("cmd") == "child-told":
                raise PermissionError(13, "Permission denied: /secret")
            return real(folder, record, *a, **kw)

        with patch.object(desk, "journal_append", side_effect=no_write):
            self.assertEqual(len(self.watch()), 1)
        self.assertIn("told t32, but that could not be recorded (PermissionError); it is told again on the next pass",
                      self.out)
        self.assertNotIn("/secret", self.out)




GOOD = {"child-of": dict(cmd="child-of", item="mn78", branch="tooling/sibling", repo="project", pr=7, sha=OLD,
                         terminal="t33"),
        "child-told": dict(cmd="child-told", repo="project", branch="tooling/child", pr=7, kind="moved", sha=NEW,
                           target="t32"),
        "verify-post": dict(cmd="verify-post", repo="project", pr=7, sha=NEW),
        "merge": dict(cmd="merge", repo="project", pr=7, merge=MERGE)}

TOLD = {"child-of": ["t32", "t33"], "child-told": [], "verify-post": ["t32"], "merge": ["t32"]}
SHAPES = {"list": ["x"], "dict": {"x": 1}, "number": 5, "missing": None}


def bad_row_case(cmd, field, shape):
    def test(self):
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        row = GOOD[cmd]
        broken = {k: v for k, v in row.items() if k != field} | ({} if shape == "missing" else {field: SHAPES[shape]})
        self.journal(**broken)
        self.journal(**row)
        if cmd != "verify-post":
            self.journal(**GOOD["verify-post"])
        sent = self.watch()
        self.assertEqual(self.out.count("journal line 3 skipped"), 1, self.out)
        self.assertEqual(sorted(s["target"] for s in sent), TOLD[cmd])
        if cmd == "merge":
            self.assertIn("has landed", sent[0]["text"])
    return test


for _cmd, _row in GOOD.items():
    for _field in set(_row) - {"cmd", "target"}:
        for _shape in SHAPES:
            if (_field, _shape) == ("pr", "number") or (_field in ("terminal", "item") and _shape == "missing"):
                continue
            setattr(ChildWatch, f"test_bad_{_cmd}_{_field}_as_{_shape}".replace("-", "_"),
                    bad_row_case(_cmd, _field, _shape))




BAD_TEXT = {"nul": "tooling/a\x00b", "control": "tooling/a\x1bb", "newline": "tooling/a\nb", "space": "tooling/a b",
            "overlong": "t" * 300}
NAMED = {"child-of": ("branch", "item", "terminal", "repo"), "child-told": ("branch", "repo"),
         "verify-post": ("repo",), "merge": ("repo",)}


def bad_text_case(cmd, field, shape):
    def test(self):
        self.term("t33", name="sibling", role="worker", desk=str(self.d), item="mn78", child_of=f"7@{OLD}")
        row = GOOD[cmd]
        self.journal(**(row | {field: BAD_TEXT[shape]}))
        self.journal(**row)
        if cmd != "verify-post":
            self.journal(**GOOD["verify-post"])
        sent = self.watch()
        self.assertEqual(self.out.count("journal line 3 skipped"), 1, self.out)
        self.assertEqual(sorted(s["target"] for s in sent), TOLD[cmd])
        self.assertNotIn("\x00", self.out)
    return test


for _cmd, _fields in NAMED.items():
    for _field in _fields:
        for _shape in BAD_TEXT:
            setattr(ChildWatch, f"test_bad_text_{_cmd}_{_field}_as_{_shape}".replace("-", "_"),
                    bad_text_case(_cmd, _field, _shape))
