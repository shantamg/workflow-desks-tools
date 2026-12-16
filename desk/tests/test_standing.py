# Review source
'test standing'
import json
import time


from test_desk import call, desk
from test_timers import TimerCase

HOUR = 3_600_000
NOW = 1_800_000_000_000


class StandingCase(TimerCase):
    def setUp(self):
        super().setUp()
        self.world = self.tmp / "hc-world"
        self.labels, self.terminals = {}, []
        for section, id_, text in (("Now", "ab12", "Review PR 12 with Product / reviewer (hub-node/t9)."),
                                   ("Now", "cd34", "Item served by label."),
                                   ("Live sessions", "ef56", "hub-node/t8 is here."),
                                   ("Closed this week", "gh78", "Old work.")):
            code, _, err = call("status", "add", "--desk", str(self.d), "--section", section, "--id", id_, text)
            assert code == 0, err

    def term(self, addr, age_h, idle_h, state="done", cwd=None, created=None, now=NOW, kind="claude", **labels):
        if kind:
            labels = {"agent.kind": kind, **labels}
        if labels.get("desk"):
            labels = {"space": "Product", **labels}
        self.terminals.append({"address": addr, "state": "live", "cwd": cwd or str(self.d)})
        self.labels[addr] = labels
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": self.terminals}))
        (self.world / "labels.json").write_text(json.dumps(self.labels))
        (self.world / "get" / f"{addr.replace('/', '_')}.json").write_text(json.dumps(
            {"address": addr, "name": f"{addr}-name", "state": "live", "status": {"state": state},
             "cwd": cwd or str(self.d), "created_ms": created or now - age_h * HOUR,
             "status_ms": now - idle_h * HOUR}))

    def warnings(self):
        return desk.standing_warnings(self.d, now=NOW)


class Standing(StandingCase):
    def test_flags_old_quiet_unitemed_worker_with_what_to_do(self):
        d = str(self.d)
        self.term("t1", 48, 20, desk=d, role="lead")
        self.term("t2", 48, 20, desk=d, role="worker")
        self.term("t3", 10, 9, desk=d, role="worker")
        self.term("t4", 48, 6, desk=d, role="worker")
        self.term("t5", 48, 20, desk=d, role="worker", item="cd34")
        self.term("t9", 48, 20, desk=d, role="worker")
        self.term("t8", 48, 20, desk=d, role="worker", item="gh78")
        self.term("t6", 48, 20, state="working", desk=d, role="worker")
        self.term("t7", 48, 20, desk="/elsewhere", role="worker")
        lines = self.warnings()
        self.assertEqual(len(lines), 2, lines)
        t2 = next(l for l in lines if "(hub-node/t2)" in l)
        self.assertTrue(t2.startswith("standing session: Product / t2-name (hub-node/t2), role worker, item none, "
                                      f"age 48 h, idle 20 h: close it (`{desk.desk_cmd()} close t2`), "
                                      "or name the open STATUS item it serves"), t2)
        self.assertNotIn("hc kill", "\n".join(lines))
        self.assertTrue(any("(hub-node/t8), role worker, item gh78" in l for l in lines), lines)

    def test_no_role_older_than_a_day_is_flagged_whatever_its_item(self):
        self.term("t2", 30, 1, state="working", cwd=str(self.d / "worktrees" / "x"))
        self.term("t3", 30, 30, desk=str(self.d), item="cd34")
        self.term("t4", 20, 20)
        self.term("t5", 30, 30, cwd="/somewhere/else")
        lines = self.warnings()
        self.assertEqual(sorted(l.split(": ")[1].split(",")[0] for l in lines),
                         ["? / t2-name (hub-node/t2)", "Product / t3-name (hub-node/t3)"])
        self.assertTrue(all(l.startswith("session with no role: ") for l in lines), lines)
        self.assertIn("age 30 h, idle 1 h: close it", lines[0] if "t2" in lines[0] else lines[1])

    def test_a_session_waiting_on_a_live_session_is_not_flagged(self):
        d = str(self.d)
        self.term("t1", 48, 20, desk=d, role="lead", created=NOW - 48 * HOUR)
        self.term("t2", 48, 20, desk=d, role="worker", **{"waiting-on": "hub-node/t1"})
        self.term("t3", 48, 20, **{"waiting-on": "t1", "waiting-on-created-ms": str(NOW - 48 * HOUR)}, desk=d)
        self.term("t4", 48, 20, desk=d, role="worker", **{"waiting-on": "hub-node/t99"})
        self.term("t5", 48, 20, desk=d, role="worker",
                  **{"waiting-on": "hub-node/t1", "waiting-on-created-ms": "123"})
        lines = self.warnings()
        self.assertEqual(sorted(l.split("(hub-node/")[1][:2] for l in lines), ["t4", "t5"])

    def test_desk_check_prints_them_as_warnings_and_still_exits_0(self):
        self.term("t2", 48, 20, now=int(time.time() * 1000), desk=str(self.d), role="worker")
        code, out, err = call("check", str(self.d))
        self.assertEqual(code, 0, out + err)
        self.assertIn("warning: standing session: Product / t2-name (hub-node/t2), role worker", out + err)


class OwnerAndNonAgents(StandingCase):
    def test_owner_sessions_are_counted_once_and_never_told_to_close(self):
        d = str(self.d)
        self.term("t61", 48, 20, desk=d, role="owner")
        self.term("t15d", 300, 200, desk=d, role="owner", item="gh78")
        self.term("t2", 48, 20, desk=d, role="worker")
        lines = self.warnings()
        self.assertIn("owner sessions: 2 (hub-node/t15d, hub-node/t61)", lines)
        self.assertFalse(any("t61" in l or "t15d" in l for l in lines[:-1]), lines)
        self.assertNotIn("kill t61", "\n".join(lines))
        self.assertEqual(len(lines), 2, lines)

    def test_a_terminal_with_no_agent_kind_is_listed_by_id_with_no_fix(self):
        d = str(self.d)
        self.term("t3", 48, 20, kind=None, desk=d)
        self.term("t4", 72, 20, kind=None, desk=d, role="worker")
        lines = self.warnings()
        self.assertEqual(lines, ["not an agent: 2 (hub-node/t3, hub-node/t4)"])

    def test_a_terminal_with_no_agent_older_than_72_h_is_flagged_unless_desk_md_lists_it_as_a_service(self):
        d = str(self.d)
        self.term("t3", 194, 194, kind=None, desk=d)
        self.term("t4", 182, 1, kind=None, desk=d)
        self.term("t5", 100, 1, kind=None, desk=d)
        self.term("t6", 100, 1, kind=None, desk=d)
        self.term("t7", 40, 40, kind=None, desk=d)
        with open(self.d / "DESK.md", "a") as f:
            f.write("\nt6-name is mentioned here, not as a service.\n\n## Services\n\n"
                    "- t4-name: the activity viewer, recreated by a timer.\n- hub-node/t5: the docs server.\n\n"
                    "## After\n\nt3-name\n")
        lines = self.warnings()
        flagged = sorted(l.split("(hub-node/")[1][:2] for l in lines if l.startswith("terminal with no agent: "))
        self.assertEqual(flagged, ["t3", "t6"], lines)
        t3 = next(l for l in lines if "(hub-node/t3)" in l)
        self.assertEqual(t3, f"terminal with no agent: Product / t3-name (hub-node/t3), age 194 h: close it "
                             f"(`{desk.desk_cmd()} close t3`), or list it under `## Services` in DESK.md by its "
                             f"name if the desk means to keep it")
        self.assertIn("not an agent: 3 (hub-node/t4, hub-node/t5, hub-node/t7)", lines)

    def test_a_no_role_session_is_flagged_even_when_an_open_line_names_it(self):
        self.term("t9", 48, 20, desk=str(self.d))
        self.term("t2", 48, 20, desk=str(self.d))
        self.term("t8", 48, 20, desk=str(self.d), role="worker")
        code, _, err = call("status", "add", "--desk", str(self.d), "--section", "Now", "--id", "zz99",
                            "Work with hub-node/t8.")
        assert code == 0, err
        lines = self.warnings()
        self.assertEqual(sorted(l.split("(hub-node/")[1][:2] for l in lines), ["t2", "t9"])
        self.assertTrue(all(l.startswith("session with no role: ") for l in lines), lines)
        self.assertIn(f"close it (`{desk.desk_cmd()} close t9`), or give its work a role", lines[0] + lines[1])
        self.assertIn("Naming it in STATUS.md does not clear this", lines[0])


class TelegramTopics(StandingCase):


    def setUp(self):
        super().setUp()
        import sqlite3
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "hq")
        self.db = desk.Path.home() / desk.TELEGRAM_DB
        self.db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db)
        con.execute("create table surface_bindings (binding_id integer, display_name text, target_type text, "
                    "target_id text, state text, created_at real)")
        con.executemany("insert into surface_bindings values (?, ?, ?, ?, ?, 1.0)", [
            (1, "HQ", "controller", "control", "active"),
            (8, "hq (lead)", "herdr", "t1:aaaa", "active"),
            (21, "HQ chat", "herdr", "t61:bbbb", "active"),
            (14, "Brainstorm", "herdr", "t15d:cccc", "closed"),
            (9, "product-lead", "herdr", "model-node/t162:dddd", "active"),
            (12, "old-lead", "herdr", "model-node/t17:eeee", "active"),
            (10, "sample-lead", "herdr", "lab-node/t54:ffff", "active"),
        ])
        con.commit()
        con.close()
        self.term("t1", 48, 1, desk=str(self.hq), role="lead")
        self.terminals.append({"address": "model-node/t162", "state": "live"})
        (self.world / "ls.json").write_text(json.dumps({
            "machines": [{"name": "model-node", "state": "connected"}, {"name": "lab-node", "state": "offline"}],
            "terminals": self.terminals}))

    def test_flags_only_active_topics_whose_terminal_is_gone_on_a_connected_machine(self):
        lines = desk.telegram_binding_warnings(self.hq)
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual(lines[0], 'Telegram topic "old-lead" (binding 12) is bound to model-node/t17, which is not a '
                                   "live terminal: a message there reaches no session; close such topics with "
                                   "`herdr-telegram prune --address model-node/t17` (`--dry-run` first shows what "
                                   "would close)")
        self.assertIn('Telegram topic "HQ chat" (binding 21) is bound to hub-node/t61', lines[1])

    def test_only_at_hq_and_only_where_the_hub_is_and_it_stays_a_warning(self):
        self.assertEqual(desk.telegram_binding_warnings(self.d), [])
        code, out, err = call("check", str(self.hq))
        self.assertIn('warning: Telegram topic "HQ chat" (binding 21)', out + err)
        self.assertNotIn("Telegram topic", call("check", str(self.d))[1])
        self.db.rename(self.db.with_suffix(".away"))
        self.assertEqual(desk.telegram_binding_warnings(self.hq), [])

    def test_an_unreadable_store_or_a_silent_hc_flags_no_topic(self):
        (self.world / "refuse_ls").write_text("hc is down")
        self.assertEqual(desk.telegram_binding_warnings(self.hq), [])
        (self.world / "refuse_ls").unlink()
        self.db.write_text("not a database")
        lines = desk.telegram_binding_warnings(self.hq)
        self.assertEqual(len(lines), 1)
        self.assertIn("could not be read", lines[0])

    def test_a_self_labelled_owner_alone_shows_by_id(self):
        self.term("t4x", 48, 20, desk=str(self.d), role="owner")
        self.assertEqual(self.warnings(), ["owner sessions: 1 (hub-node/t4x)"])

    def test_a_longer_host_name_ending_in_this_one_does_not_name_the_session(self):
        for text, named in (("with client-node-bot/t7 today", False), ("old.hub-node/t7", False), ("x/hub-node/t7", False),
                            ("hub-node/t71", False), ("see hub-node/t7.", True), ("(hub-node/t7)", True),
                            ("hub-node/t7", True), ("lead: hub-node/t7, then", True)):
            self.assertEqual(desk.names_session(text, "hub-node/t7"), named, text)
        code, _, err = call("status", "add", "--desk", str(self.d), "--section", "Now", "--id", "ij90",
                            "Pair with client-node-bot/t3.")
        self.assertEqual(code, 0, err)
        self.term("t3", 48, 20, desk=str(self.d))
        self.assertEqual([l.split("(hub-node/")[1][:2] for l in self.warnings()], ["t3"])


class FixedSends(StandingCase):
    def script(self, rel, text):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(0o755)
        return p

    def test_literal_targets_are_found_and_run_time_ones_are_not(self):
        text = "\n".join([
            "hc send t1m 'poll'",
            "hc send --if idle -- fable-pr-reviewer \"$BRIEF\"",
            "hc exec --on lab-node -- hc keys lab-node/t4 Enter",
            'lead=$(desk lead --desk "$D"); hc send "$lead" go',
            "# hc send t5 a comment",
            "TARGET=reviewer",
            'hc send "$TARGET" go',
            "desk nudge send --name x --to t7 -- hi",
            "desk nudge send --name x --to role=lead -- hi",
            'subprocess.run(["hc", "send", "t2x", msg])',
            'HC = os.path.expanduser("~/.local/bin/hc")',
            'REVIEWER = "fable-pr-reviewer"',
            'args = [HC, "send", "--json"] + (["--if", "idle"] if s == "idle" else []) + [REVIEWER, MESSAGE]',
            'args = [HC, "send", "--timeout", "30", lead, MESSAGE]',
            'x = [other, "send", "t9"]',
        ])
        self.assertEqual(desk.fixed_send_targets(text), [
            (1, "hc send", "t1m"), (2, "hc send", "fable-pr-reviewer"), (3, "hc keys", "lab-node/t4"),
            (7, "hc send", "reviewer"), (8, "desk nudge", "t7"), (10, "hc send", "t2x"),
            (13, "hc send", "fable-pr-reviewer")])

    def test_check_names_the_unit_timer_cron_line_and_bin_script(self):
        home_bin = self.tmp / "home-bin"
        home_bin.mkdir()
        poll = home_bin / "fable-pr-review-poll"
        poll.write_text("#!/bin/sh\nset -e\nhc send fable-pr-reviewer \"$(cat brief)\"\n")
        self.units.mkdir(parents=True, exist_ok=True)
        (self.units / "fable-pr-review-poll.service").write_text(
            f"[Service]\nType=oneshot\nExecStart={poll}\n")
        (self.units / "ok.service").write_text("[Service]\nExecStart=/usr/bin/true\n")
        (self.world / "crontab").write_text("# m h dom mon dow\n*/5 * * * * hc send t3q ping\n"
                                            "0 * * * * desk nudge send --name a --to role=lead -- x\n")
        self.script("bin/poke", "#!/bin/sh\nhc send hub-node/t9 \"look\"\n")
        self.script("bin/fresh", "#!/bin/sh\ndesk spawn --role worker --item ab12 --brief-file b.md\n")
        (self.d / "TIMERS.json").write_text(json.dumps({"timers": [
            {"name": "nudge-rev", "unit": "desk-product-planner--nudge-rev", "machine": "hub-node", "every": "15m",
             "on_calendar": None, "quiet_hours": False, "added_at": "2026-12-01T00:00:00Z",
             "command": ["desk", "nudge", "send", "--name", "rev", "--to", "t1m", "--", "poll"]}]}))
        lines = [l for l in desk.fixed_send_warnings(self.d)]
        where = sorted(l.split(" does ")[0] for l in lines)
        self.assertEqual(where, sorted([
            f"fixed send: unit fable-pr-review-poll.service runs {poll}:3",
            "fixed send: crontab line 2",
            f"fixed send: {self.d}/bin/poke:2",
            "fixed send: desk timer nudge-rev",
            "fixed sends: system units in /etc/systemd are not scanned"]), lines)
        self.assertIn("does `hc send` to fable-pr-reviewer, a fixed session: send to the lead "
                      "(`desk nudge --to role=lead`), or make the recurring work a desk timer that spawns a fresh "
                      "worker per run (`desk timer add` + `desk spawn --role worker`)", "\n".join(lines))

    def test_sh_c_strings_are_read(self):
        text = "\n".join([
            "bash -c 'hc send t1m poll'",
            "*/5 * * * * /bin/sh -ec \"cd /x && hc keys reviewer Enter\"",
            "ExecStart=/usr/bin/bash -lc 'lead=$(desk lead); hc send \"$lead\" go'",
        ])
        self.assertEqual(desk.fixed_send_targets(text), [(1, "hc send", "t1m"), (2, "hc keys", "reviewer")])

    def test_a_timer_running_an_absolute_or_scripts_path_is_followed(self):
        outside = self.tmp / "elsewhere" / "poll"
        outside.parent.mkdir()
        outside.write_text("#!/bin/sh\nhc send t3q ping\n")
        self.script("scripts/poke", "#!/bin/sh\nhc send hub-node/t9 look\n")
        (self.d / "TIMERS.json").write_text(json.dumps({"timers": [
            {"name": "poll", "unit": "desk-x--poll", "machine": "hub-node", "every": "15m", "on_calendar": None,
             "quiet_hours": False, "added_at": "2026-12-01T00:00:00Z", "command": ["/bin/sh", str(outside)]}]}))
        where = sorted(l.split(" does ")[0] for l in desk.fixed_send_warnings(self.d))
        self.assertEqual(where, sorted([f"fixed send: desk timer poll runs {outside}:2",
                                        f"fixed send: {self.d}/scripts/poke:2",
                                        "fixed sends: system units in /etc/systemd are not scanned"]))

    def test_a_script_run_through_python3_or_env_is_followed(self):
        script = self.tmp / "poll.py"
        script.write_text('subprocess.run(["hc", "send", "t2x", "go"])\n')
        for argv in (["python3", str(script)], ["env", "python3", str(script)]):
            self.assertEqual(desk.ran_script(argv, self.tmp), script, argv)

    def test_nothing_to_flag_is_quiet(self):
        self.script("bin/fresh", "#!/bin/sh\nlead=$(desk lead)\nhc send \"$lead\" done\n")
        self.assertEqual(desk.fixed_send_warnings(self.d), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
