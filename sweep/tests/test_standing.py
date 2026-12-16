'test standing'
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gather_host  # noqa: E402
from world import sweep  # noqa: E402

NOW = 1_800_000_000_000
HOUR = 3_600_000
DESK = "/opt/demo/desks/tooling"
OPEN = "- Review PR 12 with Tooling / reviewer (hub-node/t9). ^ab12\n- Served by its label. ^cd34\n"


def term(qid, age_h=48, idle_h=20, state="done", cwd=DESK, kind="claude", **labels):
    return {"id": qid, "machine": qid.split("/")[0], "name": qid.split("/")[1] + "-name", "space": "Tooling",
            "app": "claude-code" if kind else "bash", "kind": kind, "state": state, "created_ms": NOW - age_h * HOUR,
            "status_ms": NOW - idle_h * HOUR, "cwd": cwd, "labels": labels}


def graph(terminals, desk_status=None, desk_services=None):
    ctx = {"now_ms": NOW, "unreachable": set(), "judged_elsewhere": set(),
           "desk_status": {"hub-node": {DESK: OPEN}} if desk_status is None else desk_status,
           "desk_services": {"hub-node": {DESK: ""}} if desk_services is None else desk_services}
    return {"terminals": terminals, "ctx": ctx}


class Standing(unittest.TestCase):
    def flagged(self, terminals, desk_status=None):
        return {t["id"]: f["reason"] for t, f in sweep.standing_sessions(graph(terminals, desk_status))}

    def test_the_rule(self):
        ts = [term("hub-node/t1", desk=DESK, role="lead"),
              term("hub-node/t2", desk=DESK, role="worker"),
              term("hub-node/t3", age_h=10, desk=DESK, role="worker"),
              term("hub-node/t4", idle_h=6, desk=DESK, role="worker"),
              term("hub-node/t5", desk=DESK, role="worker", item="cd34"),
              term("hub-node/t9", desk=DESK, role="worker"),
              term("hub-node/t6", state="working", desk=DESK, role="worker"),
              term("hub-node/t7", age_h=30, idle_h=0, state="working"),
              term("hub-node/t8", age_h=20, idle_h=20),
              term("model-node/t9", desk=DESK, role="worker")]
        both = {"hub-node": {DESK: OPEN}, "model-node": {DESK: OPEN}}
        self.assertEqual(self.flagged(ts, both), {"hub-node/t2": "standing", "hub-node/t7": "no-role",
                                            "model-node/t9": "standing"})

    def test_waiting_on_a_live_session_is_not_flagged_and_on_a_gone_one_is(self):
        ts = [term("hub-node/t1", desk=DESK, role="lead"),
              term("hub-node/t2", desk=DESK, role="worker", **{"waiting-on": "t1"}),
              term("hub-node/t3", **{"waiting-on": "hub-node/t1"}),
              term("hub-node/t4", desk=DESK, role="worker", **{"waiting-on": "hub-node/t99"})]
        self.assertEqual(self.flagged(ts), {"hub-node/t4": "standing"})

    def test_owner_sessions_and_non_agents_are_counted_not_flagged(self):
        ts = [term("hub-node/t61", role="owner", desk="/opt/demo/desks/hq"),
              term("hub-node/t15d", age_h=300, desk=DESK, role="owner"),
              term("lab-node/t2t", kind=None),
              term("hub-node/t2", desk=DESK, role="worker")]
        self.assertEqual(self.flagged(ts), {"hub-node/t2": "standing", "hub-node/t61": "owner",
                                            "hub-node/t15d": "owner", "lab-node/t2t": "not-agent"})
        text = "\n".join(sweep.render_standing(graph(ts)))
        self.assertIn("## Standing sessions (1: 0 with no role, 1 standing)", text)
        self.assertIn("Owner sessions: 2 (hub-node/t15d, hub-node/t61). Not an agent: 1 (lab-node/t2t).", text)
        self.assertNotIn("Not judged", text)
        self.assertNotIn("kill t61", text)
        self.assertNotIn("kill t2t", text)

    def test_no_role_is_flagged_even_when_an_open_line_names_it(self):
        ts = [term("hub-node/t9"), term("hub-node/t3"), term("hub-node/t8", age_h=24)]
        self.assertEqual(self.flagged(ts), {"hub-node/t9": "no-role", "hub-node/t3": "no-role"})
        text = "\n".join(sweep.render_standing(graph(ts)))
        self.assertIn("close it (run `desk close t9` on hub-node), or give its work a role", text)
        self.assertIn("Naming it in STATUS.md does not clear this", text)
        self.assertNotIn("hc kill", text)

    def test_a_self_labelled_owner_shows_by_id_when_nothing_else_is_found(self):
        text = "\n".join(sweep.render_standing(graph([term("model-node/t4x", desk=DESK, role="owner")], {})))
        self.assertIn("## Standing sessions (0)", text)
        self.assertIn("Owner sessions: 1 (model-node/t4x). Not an agent: 0.", text)

    def test_unread_desk_status_skips_standing_workers_and_still_flags_no_role(self):
        ts = [term("hub-node/t2", desk=DESK, role="worker"),
              term("hub-node/t9"),
              term("hub-node/t3", idle_h=1, state="working"),
              term("hub-node/t4", idle_h=6, desk=DESK, role="worker"),
              term("hub-node/t5", age_h=10)]
        self.assertEqual(self.flagged(ts, desk_status={}),
                         {"hub-node/t2": "unread", "hub-node/t9": "no-role", "hub-node/t3": "no-role"})
        text = "\n".join(sweep.render_standing(graph(ts, {})))
        self.assertIn("## Standing sessions (2: 2 with no role, 0 standing)", text)
        self.assertIn("Not judged, desk STATUS unread: 1 (hub-node/t2).", text)

    def test_one_desk_whose_status_was_not_read_is_unread_while_the_rest_are_judged(self):
        other = "/opt/demo/desks/product"
        ts = [term("hub-node/t2", desk=other, role="worker"), term("hub-node/t3", desk=other),
              term("hub-node/t6", desk=DESK, role="worker"),
              term("hub-node/t7", cwd="/srv/app", role="worker"),
              term("model-node/t8", desk=DESK, role="worker")]
        self.assertEqual(self.flagged(ts), {"hub-node/t2": "unread", "hub-node/t3": "no-role", "hub-node/t6": "standing",
                                            "hub-node/t7": "standing", "model-node/t8": "unread"})
        text = "\n".join(sweep.render_standing(graph(ts)))
        self.assertIn("## Standing sessions (3: 1 with no role, 2 standing)", text)
        self.assertIn("Desk STATUS unread on model-node: standing workers are not judged there.", text)
        self.assertIn("Not judged, desk STATUS unread: 2 (hub-node/t2, model-node/t8).", text)
        self.assertNotIn("kill t8", text)

    def test_no_role_is_flagged_in_a_desk_with_no_status_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            read, missing = Path(tmp) / "read", Path(tmp) / "missing"
            for d in (read, missing):
                d.mkdir()
                (d / "DESK.md").write_text("# Desk\n")
            (read / "STATUS.md").write_text("## Now\n\n- a ^aa11\n")
            status = {"hub-node": gather_host.open_status([tmp])}
            self.assertEqual(status["hub-node"], {str(read): "\n- a ^aa11\n", str(missing): None})
            ts = [term("hub-node/t3", cwd=str(missing), desk=str(missing)),
                  term("hub-node/t4", cwd=str(missing / "worktrees" / "x")),
                  term("hub-node/t5", cwd=str(read))]
            self.assertEqual(self.flagged(ts, status),
                             {"hub-node/t3": "no-role", "hub-node/t4": "no-role", "hub-node/t5": "no-role"})

    def test_a_desk_the_walk_skips_is_found_from_a_terminal_folder_inside_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, outside = Path(tmp) / "desks", Path(tmp) / "elsewhere" / "desk"
            hidden, bare = root / ".omitted", root / ".bare"
            for d in (hidden, bare, outside):
                d.mkdir(parents=True)
                (d / "DESK.md").write_text("# Desk\n")
            (hidden / "STATUS.md").write_text("## Now\n\n- Pair with hub-node/t12. ^aa11\n")
            (outside / "STATUS.md").write_bytes(b"## Now\n\n- \xff\xfe ^bb22\n")
            self.assertEqual(gather_host.open_status([str(root)]), {})
            paths = [str(hidden / "worktrees" / "x"), str(bare), str(outside), str(Path(tmp) / "gone")]
            found = gather_host.open_status([str(root)], paths)
            self.assertEqual(found, {str(hidden): "\n- Pair with hub-node/t12. ^aa11\n", str(bare): None,
                                     str(outside): None})
            ts = [term("hub-node/t12", cwd=paths[0]), term("hub-node/t13", cwd=paths[0]),
                  term("hub-node/t14", cwd=str(bare)), term("hub-node/t15", cwd=str(outside)),
                  term("hub-node/t16", cwd=paths[3])]
            self.assertEqual(self.flagged(ts, {"hub-node": found}),
                             {"hub-node/t12": "no-role", "hub-node/t13": "no-role",
                              "hub-node/t14": "no-role", "hub-node/t15": "no-role",
                              "hub-node/t16": "no-role"})

    def test_the_desk_is_the_one_the_session_is_in_now(self):
        with tempfile.TemporaryDirectory() as tmp:
            start = Path(tmp) / "fixture"
            named, bare = start / ".hidden", start / ".bare"
            for d in (named, bare):
                d.mkdir(parents=True)
                (d / "DESK.md").write_text("# Desk\n")
            (named / "STATUS.md").write_text("## Now\n\n- Pair with hub-node/t7. ^aa11\n")

            def now_in(qid, folder, **labels):
                return {**term(qid, cwd=str(start), **labels), "cwd_now": str(folder)}

            ts = [now_in("hub-node/t7", named / "session", role="worker"),
                  now_in("hub-node/t8", named / "session"),
                  now_in("hub-node/t9", bare / "session"),
                  now_in("hub-node/t10", bare, role="worker"),
                  now_in("hub-node/t11", start / "nowhere")]
            paths = sorted({c for t in ts for c in (t["cwd"], t["cwd_now"])})
            status = {"hub-node": gather_host.open_status([str(start)], paths)}
            self.assertEqual(self.flagged(ts, status), {"hub-node/t8": "no-role", "hub-node/t9": "no-role",
                                                        "hub-node/t10": "unread", "hub-node/t11": "no-role"})
            text = "\n".join(sweep.render_standing(graph(ts, status)))
            for short in ("t7", "t10"):
                self.assertNotIn(f"desk close {short}`", text)

    def test_a_longer_host_name_ending_in_this_one_does_not_name_the_session(self):
        status = {"hub-node": {DESK: "- Pairing with client-node-bot/t3 and old.hub-node/t4; see hub-node/t5. ^ab12\n"}}
        ts = [term("hub-node/t3"), term("hub-node/t4", desk=DESK, role="worker"), term("hub-node/t5", desk=DESK, role="worker")]
        self.assertEqual(self.flagged(ts, status), {"hub-node/t3": "no-role", "hub-node/t4": "standing"})

    def test_report_section_names_id_age_idle_and_the_fix(self):
        g = graph([term("hub-node/t2", desk=DESK, role="worker"), term("hub-node/t3", cwd=DESK + "/worktrees/x")])
        text = "\n".join(sweep.render_standing(g))
        self.assertIn("## Standing sessions (2: 1 with no role, 1 standing)", text)
        self.assertIn("- hub-node/t2 Tooling / t2-name (hub-node t2): role worker, item none, age 48 h, idle 20 h, "
                      f"desk {DESK}: close it (run `desk close t2` on hub-node), or name the open STATUS item "
                      "it serves (put hub-node/t2 in its line)", text)
        self.assertIn(f"- hub-node/t3 Tooling / t3-name (hub-node t3): no role, age 48 h, idle 20 h, desk {DESK} "
                      "(by its folder): ", text)
        self.assertEqual(sweep.render_standing(graph([term("hub-node/t1", desk=DESK, role="lead")])), [])


HQ = "/opt/demo/desks/hq"
SAMPLE, MLAB = "/opt/demo/desks/sample/sample", "/opt/demo/desks/sample/analysis"


def placed(qid, space, cwd="/home/x", **kw):
    return dict(term(qid, cwd=cwd, **kw), space=space)


class OwnerDesk(unittest.TestCase):


    def leads(self):
        return [placed("hub-node/t1", "HQ", desk=HQ, role="lead"),
                placed("lab-node/t4f", "Sample", desk=MLAB, role="lead"),
                placed("lab-node/t54", "Sample", desk=SAMPLE, role="lead"),
                placed("lab-node/t7", "Old", desk="/opt/demo/desks/old", role="lead", lead_proof="retired")]

    def owner(self, t, status=None):
        ts = self.leads() + [t]
        g = graph(ts, {"hub-node": {HQ: "", DESK: OPEN}, "lab-node": {SAMPLE: "", MLAB: ""}} if status is None else status)
        return sweep.owner_desk(t, {**g["ctx"], "terminals": {x["id"]: x for x in ts}})

    def test_by_label_then_folder_then_space_then_hq(self):
        cases = [
            (placed("lab-node/t9", "Sample", desk=MLAB, role="worker"), (MLAB, "lab-node/t4f", "label")),
            (placed("lab-node/t9", "Elsewhere", cwd=MLAB + "/worktrees/x"), (MLAB, "lab-node/t4f", "folder")),
            (placed("lab-node/t2d", "Sample", cwd="/opt/demo/sample"), (SAMPLE, "lab-node/t54", "space")),
            (placed("lab-node/t3y", "Old"), (HQ, "hub-node/t1", "hq")),
            (placed("lab-node/t3z", None), (HQ, "hub-node/t1", "hq")),
            (placed("hub-node/t1zt", "HQ", cwd="/tmp"), (HQ, "hub-node/t1", "space")),
            (placed("hub-node/t8", "Sample", cwd="/tmp"), (HQ, "hub-node/t1", "hq")),
        ]
        for t, want in cases:
            with self.subTest(t=t["id"]):
                got = self.owner(t)
                self.assertEqual((got["desk"], got["to"], got["how"]), want)

    def test_a_labelled_desk_with_no_live_lead_keeps_its_desk_and_no_hq_lead_means_none(self):
        t = placed("hub-node/t9", "Tooling", desk=DESK, role="worker")
        got = self.owner(t)
        self.assertEqual((got["desk"], got["to"]), (DESK, None))
        t = placed("model-node/t9", "Nowhere")
        g = graph([t])
        self.assertEqual(sweep.owner_desk(t, {**g["ctx"], "terminals": {t["id"]: t}})["desk"], None)

    def test_the_report_names_the_desk_and_each_lead_gets_its_lines(self):
        ts = self.leads() + [placed("lab-node/t2d", "Sample", age_h=216, idle_h=29, cwd="/opt/demo/sample"),
                             placed("lab-node/t3y", "Sample", age_h=137, kind=None),
                             placed("hub-node/t1zt", "Scratch", age_h=80, kind=None, cwd="/tmp"),
                             placed("lab-node/t3k", "Sample", age_h=182, kind=None, desk=SAMPLE),
                             placed("model-node/t5", "DEMO", age_h=90)]
        ts[-2]["name"] = "lab-node-activity"
        services = {"hub-node": {HQ: ""}, "lab-node": {SAMPLE: "- lab-node-activity: the activity feed\n", MLAB: ""}}
        g = graph(ts, {"hub-node": {HQ: ""}, "lab-node": {SAMPLE: "", MLAB: ""}, "model-node": {}}, services)
        text = "\n".join(sweep.render_standing(g))
        self.assertIn("## Standing sessions (4: 2 with no role, 0 standing, 2 with no agent over 72 h)", text)
        self.assertIn(f"- lab-node/t2d Sample / t2d-name (lab-node t2d): no role, age 216 h, idle 29 h, "
                      f"desk {SAMPLE} (by its Herdr space): close it (run `desk close t2d` on lab-node)", text)
        self.assertIn(f"- hub-node/t1zt Scratch / t1zt-name (hub-node t1zt): no agent, age 80 h, desk {HQ} "
                      "(HQ: no desk has its space): close it (run `desk close t1zt` on hub-node), or list it under "
                      "`## Services`", text)
        self.assertIn("Not an agent: 1 (lab-node/t3k).", text)
        notices = [{"machine": "lab-node", "desk": SAMPLE, "lead": ts[2], "members": [], "sent": None, "text": "Sweep."}]
        sweep.add_standing_notices(notices, g)
        by_lead = {n["lead"]["id"]: n["text"] for n in notices}
        self.assertEqual(sorted(by_lead), ["hub-node/t1", "lab-node/t54"])
        self.assertTrue(by_lead["lab-node/t54"].startswith("Sweep.\nStanding sessions your desk answers for (2)"))
        self.assertIn("- lab-node/t2d ", by_lead["lab-node/t54"])
        self.assertIn("- lab-node/t3y ", by_lead["lab-node/t54"])
        self.assertNotIn("t3k", by_lead["lab-node/t54"])
        self.assertIn("Standing sessions your desk answers for (2)", by_lead["hub-node/t1"])
        self.assertIn("- model-node/t5 ", by_lead["hub-node/t1"])
        self.assertNotIn("kill", "\n".join(by_lead.values()))


class Shells(unittest.TestCase):


    def flagged(self, ts, services=None):
        return {t["id"]: f["reason"] for t, f in sweep.standing_sessions(graph(ts, None, services))}

    def test_older_than_72_h_is_flagged_unless_listed_by_name_tab_or_id(self):
        viewer = dict(term("hub-node/t3k", age_h=182, kind=None, desk=DESK), tab="Bot Activity")
        ts = [term("hub-node/t2t", age_h=194, kind=None, desk=DESK),
              term("hub-node/t3", age_h=72, kind=None, desk=DESK),
              viewer,
              term("hub-node/t5", age_h=100, kind=None, desk=DESK),
              term("hub-node/t6", age_h=100, kind=None, desk=DESK),
              term("hub-node/t61", age_h=100, kind=None, desk=DESK),
              term("hub-node/t7", age_h=100, kind=None, desk=DESK, role="owner"),
              term("hub-node/t8", age_h=100, kind=None, desk=DESK, role="lead")]
        services = {"hub-node": {DESK: "- Bot Activity: the feed.\n- t5-name\n- hub-node/t6 serves the docs.\n"}}
        self.assertEqual(self.flagged(ts, services), {
            "hub-node/t2t": "shell", "hub-node/t3": "not-agent", "hub-node/t3k": "not-agent", "hub-node/t5": "not-agent",
            "hub-node/t6": "not-agent", "hub-node/t61": "shell", "hub-node/t7": "owner"})

    def test_a_desk_md_that_was_not_read_flags_nothing(self):
        ts = [term("hub-node/t2t", age_h=194, kind=None, desk=DESK), term("model-node/t3", age_h=194, kind=None, desk=DESK)]
        self.assertEqual(self.flagged(ts, {"hub-node": {}}), {"hub-node/t2t": "not-agent", "model-node/t3": "not-agent"})

    def test_services_are_read_from_desk_md_only_under_their_heading(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "desks" / "tooling"
            d.mkdir(parents=True)
            (d / "STATUS.md").write_text("# Status\n")
            (d / "DESK.md").write_text("# Desk\n\nmentions other-name\n\n## Services\n\n- viewer-name: kept\n\n"
                                       "## Rules\n\n- rule-name\n")
            found = gather_host.desk_services([str(Path(tmp) / "desks")])
        self.assertEqual(list(found), [str(d)])
        self.assertEqual([n for n in ("other-name", "viewer-name", "rule-name") if n in found[str(d)]], ["viewer-name"])


class OpenStatus(unittest.TestCase):
    def test_reads_only_the_open_sections_of_each_desk(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "desks" / "tooling"
            d.mkdir(parents=True)
            (d / "DESK.md").write_text("# Desk\n")
            (d / "STATUS.md").write_text("# Status\n\n## Now\n\n- a ^aa11\n\n## Waiting on owner\n\n- b ^bb22\n\n"
                                         "## Live sessions\n\n- c ^cc33\n\n## Next\n\n- d ^dd44\n\n"
                                         "## Closed this week\n\n- e ^ee55\n")
            (Path(tmp) / "desks" / "notadesk").mkdir()
            found = gather_host.open_status([str(Path(tmp) / "desks")])
        self.assertEqual(list(found), [str(d)])
        text = found[str(d)]
        self.assertEqual([x for x in ("aa11", "bb22", "cc33", "dd44", "ee55") if x in text], ["aa11", "bb22", "dd44"])


if __name__ == "__main__":
    unittest.main()
