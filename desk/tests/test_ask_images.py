# Review source
'test ask images'
import hashlib
import json
import os
import unittest

from pathlib import Path

from test_desk import NOW, IsolatedCase, TmpCase, call, desk

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"\x01" * 40
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x02" * 40
GIF = b"GIF89a" + b"\x03" * 40
MD = "# Plan\n\n- one\n- two ![shot](a.png)\n".encode()
QUESTION = "Mockups: which layout?\nThree renders of the Flow screen, attached.\n"


def served(data, ext):
    return f"{hashlib.sha256(data).hexdigest()[:24]}-1.{ext}"


class AttachTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.d = self.tmp / "desks" / "x" / "y"
        call("init", str(self.d), "--space", "X", "--title", "y")
        self.cd(self.d)

    def file(self, name, data):
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def ask(self, key, *files, stdin=QUESTION):
        return call("ask", "--kind", "decision", "--key", key, "--option", "A: You choose the tree", "--option", "B: You choose the list",
                    *[x for f in files for x in ("--attach", f)], stdin=stdin)

    def test_attach_copies_each_image_beside_the_ask_and_records_it(self):
        code, out, err = self.ask("look", self.file("a.png", PNG), self.file("b shot.jpeg", JPEG),
                                  self.file("c.webp", WEBP), self.file("d.gif", GIF))
        self.assertEqual(code, 0, err)
        self.assertIn("with 4 file(s) in ASKS/look.assets/", out)
        ask = json.loads((self.d / "ASKS" / "look.json").read_text())
        self.assertEqual([(i["type"], i["bytes"], i["name"]) for i in ask["images"]],
                         [("png", len(PNG), "a.png"), ("jpg", len(JPEG), "b shot.jpeg"),
                          ("webp", len(WEBP), "c.webp"), ("gif", len(GIF), "d.gif")])
        for img, data in zip(ask["images"], (PNG, JPEG, WEBP, GIF)):
            self.assertEqual(img["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual((self.d / "ASKS" / "look.assets" / desk.ask_image_file(img)).read_bytes(), data)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_asking_again_with_attach_replaces_the_images_and_without_keeps_them(self):
        self.ask("look", self.file("a.png", PNG), self.file("b.jpg", JPEG))
        code, out, err = self.ask("look", self.file("c.gif", GIF))
        self.assertEqual(code, 0, err)
        self.assertIn("attached 1 file(s)", out)
        ask = json.loads((self.d / "ASKS" / "look.json").read_text())
        self.assertEqual([i["type"] for i in ask["images"]], ["gif"])
        self.assertEqual([p.suffix for p in (self.d / "ASKS" / "look.assets").iterdir()], [".gif"])
        self.assertEqual(self.ask("look", stdin="")[0], 0)
        self.assertEqual(json.loads((self.d / "ASKS" / "look.json").read_text())["images"], ask["images"])

    def test_refusals_write_nothing(self):
        big = self.file("big.png", PNG + b"\x00" * desk.ASK_IMAGE_MAX)
        cases = [([self.file("x.txt", b"hello")], "not a PNG, JPEG, WebP or GIF image"),
                 ([self.file("x.heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20)], "not a PNG, JPEG"),
                 ([big], "the limit is 10 MB per image"),
                 ([self.file("a.png", PNG)] * 9, "9 files; the limit is 8 per ask"),
                 ([str(self.tmp / "gone.png")], "No such file")]
        for files, why in cases:
            code, _, err = self.ask("bad", *files)
            self.assertEqual(code, 2, why)
            self.assertIn(why, err)
        self.assertFalse((self.d / "ASKS" / "bad.json").exists())
        self.assertFalse((self.d / "ASKS" / "bad.assets").exists())
        five = self.file("five.png", PNG + b"\x00" * (5 * 1024 * 1024))
        six = self.file("six.png", PNG + b"\x01" * (6 * 1024 * 1024))
        code, _, err = self.ask("bad", five, five, five, five, six)
        self.assertEqual(code, 2)
        self.assertIn("the limit is 25 MB per ask", err)
        self.assertEqual(call("ask", "--close", "x", "--answer", "y", "--attach", self.file("a.png", PNG))[0], 2)

    def test_attach_takes_a_markdown_file_as_a_document(self):
        code, out, err = self.ask("doc", self.file("plan.md", MD), self.file("a.png", PNG))
        self.assertEqual(code, 0, err)
        ask = json.loads((self.d / "ASKS" / "doc.json").read_text())
        self.assertEqual([(i["type"], i["name"]) for i in ask["images"]], [("md", "plan.md"), ("png", "a.png")])
        self.assertEqual((self.d / "ASKS" / "doc.assets" / desk.ask_image_file(ask["images"][0])).read_bytes(), MD)
        self.assertEqual(call("check", str(self.d))[0], 0)

    def test_a_markdown_file_must_be_utf8_text_and_small(self):
        cases = [(self.file("bin.md", b"# a\x00b"), "nor a Markdown file"),
                 (self.file("latin.md", b"caf\xe9"), "nor a Markdown file"),
                 (self.file("notes.txt", MD), "nor a Markdown file"),
                 (self.file("big.md", b"x" * (desk.ASK_DOC_MAX + 1)), "the limit is 1 MB per Markdown file")]
        for path, why in cases:
            code, _, err = self.ask("bad", path)
            self.assertEqual(code, 2, why)
            self.assertIn(why, err)
        self.assertFalse((self.d / "ASKS" / "bad.json").exists())

        sha = hashlib.sha256(MD).hexdigest()
        self.assertEqual(desk.ask_images({"images": [{"sha256": sha, "type": "md", "bytes": desk.ASK_DOC_MAX + 1}]}), [])
        self.assertTrue(desk.ask_file_is(MD, "md"))
        self.assertFalse(desk.ask_file_is(PNG, "md"))
        self.assertFalse(desk.ask_file_is(MD, "png"))

    def test_images_from_another_machine_are_checked(self):
        sha = hashlib.sha256(PNG).hexdigest()
        good = {"sha256": sha, "type": "png", "bytes": 10, "name": "a\nb.png"}
        bad = [{"sha256": "../x", "type": "png", "bytes": 1}, {"sha256": sha, "type": "heic", "bytes": 1},
               {"sha256": sha, "type": "png", "bytes": True}, {"sha256": sha, "type": "png", "bytes": 0}, "x"]
        self.assertEqual(desk.ask_images({"images": bad + [good]}),
                         [{"sha256": sha, "type": "png", "bytes": 10, "name": "a b.png"}])
        pushed = desk.pushable_ask({"key": "k", "question": "q?", "state": "open", "images": bad + [good]})
        self.assertEqual(pushed["images"], desk.ask_images({"images": [good]}))
        self.assertNotIn("images", desk.pushable_ask({"key": "k", "question": "q?", "state": "open"}))


class MasterCarriesImages(TmpCase):


    def setUp(self):
        super().setUp()
        self.world = self.fake_hc()
        (self.world / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))
        self.hq = self.tmp / "desks" / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.s4 = self.tmp / "remote" / "desks" / "product" / "s4"
        call("init", str(self.s4), "--space", "Product", "--title", "s4")
        self.registry = self.hq / "desks.json"
        self.registry.write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)},
                                                       {"machine": "model-node", "path": str(self.s4)}]}))

    def attach(self, where, machine, key, data, name, question=QUESTION):
        p = self.tmp / name
        p.write_bytes(data)
        self.cd(where)
        os.environ["DESK_MACHINE"] = machine
        code, _, err = call("ask", "--kind", "decision", "--key", key, "--option", "A: You accept", "--option", "B: You decline",
                            "--attach", str(p), stdin=question)
        os.environ["DESK_MACHINE"] = "hub-node"
        self.assertEqual(code, 0, err)

    def asks(self):
        return {a["key"]: a for a in json.loads((self.hq / "data" / "asks.json").read_text())["asks"]}

    def test_local_and_remote_images_reach_the_portal_store(self):
        self.attach(self.hq, "hub-node", "here", PNG, "here.png")
        self.attach(self.s4, "model-node", "there", JPEG, "there.jpg")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        store = self.hq / "INBOX" / "attachments"
        self.assertEqual(sorted(p.name for p in store.iterdir()), sorted([served(PNG, "png"), served(JPEG, "jpg")]))
        self.assertEqual((store / served(PNG, "png")).read_bytes(), PNG)
        self.assertEqual((store / served(JPEG, "jpg")).read_bytes(), JPEG)
        self.assertEqual(os.stat(store / served(JPEG, "jpg")).st_mode & 0o777, 0o600)
        asks = self.asks()
        self.assertEqual((asks["here"]["images"], asks["here"]["images_missing"]), ([served(PNG, "png")], 0))
        self.assertEqual((asks["there"]["images"], asks["there"]["images_missing"]), ([served(JPEG, "jpg")], 0))

        (self.hq / "ASKS" / "here.assets" / f"{served(PNG, 'png')[:24]}.png").write_bytes(PNG + b"x")
        (store / served(PNG, "png")).unlink()
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        self.assertEqual([p.name for p in store.iterdir()], [served(JPEG, "jpg")])
        self.assertEqual((self.asks()["here"]["images"], self.asks()["here"]["images_missing"]), ([], 1))

    def test_a_remote_markdown_file_reaches_the_store_and_is_listed_by_name(self):
        self.attach(self.s4, "model-node", "doc", MD, "plan.md")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        self.assertEqual((self.hq / "INBOX" / "attachments" / served(MD, "md")).read_bytes(), MD)
        ask = self.asks()["doc"]
        self.assertEqual((ask["images"], ask["images_missing"]), ([], 0))
        self.assertEqual(ask["files"], [{"name": "plan.md", "file": served(MD, "md"), "type": "md"}])

    def test_a_tampered_remote_image_is_counted_missing_not_stored(self):
        self.attach(self.s4, "model-node", "there", JPEG, "there.jpg")
        f = self.s4 / "ASKS" / "there.assets" / f"{served(JPEG, 'jpg')[:24]}.jpg"
        f.write_bytes(JPEG[:-1] + b"Z")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        self.assertFalse((self.hq / "INBOX" / "attachments").exists())
        self.assertEqual((self.asks()["there"]["images"], self.asks()["there"]["images_missing"]), ([], 1))

    def test_an_image_bigger_than_one_call_comes_in_ranges(self):
        big = PNG + bytes(range(256)) * (7 * 4096)
        self.attach(self.s4, "model-node", "big", big, "big.png")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        self.assertEqual((self.hq / "INBOX" / "attachments" / served(big, "png")).read_bytes(), big)
        self.assertEqual(self.asks()["big"]["images_missing"], 0)

    def test_an_unreachable_machine_leaves_the_pass_whole(self):
        self.attach(self.s4, "model-node", "there", JPEG, "there.jpg")
        img = desk.ask_images(json.loads((self.s4 / "ASKS" / "there.json").read_text()))[0]
        snap = {"ok": True, "asks": [{"key": "there", "state": "open", "images": [img]}]}
        (self.world / "unreachable").write_text("model-node\n")
        store = self.tmp / "store"
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = desk.fetch_ask_images([{"machine": "model-node", "path": str(self.s4)}], [snap], "hub-node", store)
        self.assertEqual(got, (0, 1))
        self.assertIn("ask images from model-node", err.getvalue())
        (self.world / "unreachable").write_text("")
        self.assertEqual(desk.fetch_ask_images([{"machine": "model-node", "path": str(self.s4)}], [snap], "hub-node",
                                               store), (1, 0))
        self.assertEqual(desk.fetch_ask_images([{"machine": "model-node", "path": str(self.s4)}], [snap], "hub-node",
                                               store), (0, 0))

    def test_bad_images_back_off_and_leave_the_budget_to_good_ones(self):
        mb8 = bytes(range(256)) * (8 * 4096)
        bads = [PNG[:-1] + bytes([i]) + mb8 for i in range(3)]
        self.attach(self.s4, "model-node", "bad", bads[0], "a.png")
        p = [self.tmp / f"{i}.png" for i in range(3)]
        for f, data in zip(p, bads):
            f.write_bytes(data)
        self.cd(self.s4)
        os.environ["DESK_MACHINE"] = "model-node"
        self.assertEqual(call("ask", "--kind", "decision", "--key", "bad", "--option", "A: You accept", "--option", "B: You decline",
                              *[x for f in p for x in ("--attach", str(f))], stdin=QUESTION)[0], 0)
        os.environ["DESK_MACHINE"] = "hub-node"
        good = JPEG + b"\x00" * (2 * 1024 * 1024)
        self.attach(self.s4, "model-node", "good", good, "good.jpg",
                    question="JPEG crop: use it in the preview?\nThe crop is attached.\n")
        for data in bads:
            f = self.s4 / "ASKS" / "bad.assets" / f"{served(data, 'png')[:24]}.png"
            f.write_bytes(data[:-1] + b"Z")
        asks = [json.loads((self.s4 / "ASKS" / f"{k}.json").read_text()) for k in ("bad", "good")]
        snap = {"ok": True, "asks": asks}
        entries = [{"machine": "model-node", "path": str(self.s4)}]
        store, memory = self.tmp / "store", self.tmp / "failures.json"
        import contextlib, io
        fetch = lambda now, mem=memory: desk.fetch_ask_images(entries, [snap], "hub-node", store, memory=mem, now=now)
        with contextlib.redirect_stderr(io.StringIO()):

            self.assertEqual([fetch(NOW, None), fetch(NOW, None)], [(0, 3), (0, 3)])
            self.assertEqual(fetch(NOW), (0, 3))
            self.assertEqual(fetch(NOW + 1000), (1, 0))
            self.assertEqual((store / served(good, "jpg")).read_bytes(), good)
            self.assertEqual(fetch(NOW + 2000), (0, 0))
            minute = 60 * 1000
            self.assertEqual(fetch(NOW + 15 * minute), (0, 3))
            self.assertEqual(fetch(NOW + 16 * minute), (0, 0))
            self.assertEqual(fetch(NOW + 46 * minute), (0, 3))
            self.assertEqual({f["fails"] for f in json.loads(memory.read_text()).values()}, {3})
            for data in bads:
                (self.s4 / "ASKS" / "bad.assets" / f"{served(data, 'png')[:24]}.png").write_bytes(data)
            self.assertEqual(fetch(NOW + 48 * 60 * minute), (3, 0))
        self.assertFalse(memory.exists())

    def test_master_remembers_a_failed_image(self):
        self.attach(self.s4, "model-node", "there", JPEG, "there.jpg")
        (self.s4 / "ASKS" / "there.assets" / f"{served(JPEG, 'jpg')[:24]}.jpg").write_bytes(JPEG[:-1] + b"Z")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        memory = json.loads((self.hq / "INBOX" / desk.ASK_IMAGE_FAILURES).read_text())
        self.assertEqual(list(memory), [hashlib.sha256(JPEG).hexdigest()])
        calls = (self.world / "calls.log").read_text().count("ASKS")
        self.assertEqual(call("master", "--registry", str(self.registry), "--out", str(self.hq))[0], 0)
        self.assertEqual((self.world / "calls.log").read_text().count("ASKS"), calls)

    def test_json_nested_too_deep_from_a_bot_fails_that_bot_only(self):
        deep = "[" * 200000 + "]" * 200000
        real_run = desk.run

        def run(argv, *a, **kw):
            if "exec" in argv and "model-node" in argv:
                return desk.subprocess.CompletedProcess(argv, 0, stdout=deep, stderr="")
            return real_run(argv, *a, **kw)
        from unittest import mock
        with mock.patch.object(desk, "run", run):
            code, out, err = call("master", "--registry", str(self.registry), "--out", str(self.hq))
        self.assertEqual(code, 0, err)
        self.assertIn("(1 unreachable)", out)
        with mock.patch.object(desk, "run", run):
            self.assertEqual(desk.gather_desk({"machine": "model-node", "path": "/x"}, "hub-node")["error"],
                             "unreadable reply")
        self.attach(self.s4, "model-node", "there", JPEG, "there.jpg")
        snap = {"ok": True, "asks": [json.loads((self.s4 / "ASKS" / "there.json").read_text())]}
        import contextlib, io
        with mock.patch.object(desk, "run_on", lambda *a, **kw: deep.encode()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            got = desk.fetch_ask_images([{"machine": "model-node", "path": str(self.s4)}], [snap], "hub-node",
                                        self.tmp / "store")
        self.assertEqual(got, (0, 1))
        self.assertIn("nested too deeply", err.getvalue())

    def test_an_ask_without_images_is_as_before(self):
        self.cd(self.hq)
        call("ask", "--kind", "decision", "--key", "plain", "--option", "A: You accept", "--option", "B: You decline", stdin=QUESTION)
        call("master", "--registry", str(self.registry), "--out", str(self.hq))
        ask = json.loads((self.hq / "data" / "asks.json").read_text())["asks"][0]
        self.assertNotIn("images", ask)
        self.assertNotIn("images_missing", ask)


class Ranges(IsolatedCase):
    def img(self, n, c="a"):
        return {"sha256": c * 64, "type": "png", "bytes": n}

    def test_ranges_keep_to_the_chunk_and_the_pass(self):
        mb = 1024 * 1024
        a, b, c, d = self.img(3 * mb, "a"), self.img(10 * mb, "b"), self.img(10 * mb, "c"), self.img(4 * mb, "d")
        batches = desk.ask_image_ranges([a, b, c, d])
        self.assertTrue(all(sum(n for _, _, n in batch) <= desk.ASK_IMAGE_CHUNK for batch in batches))
        sent = {}
        for batch in batches:
            for img, off, n in batch:
                self.assertEqual(off, sent.get(img["sha256"], 0))
                sent[img["sha256"]] = off + n

        self.assertEqual(sent, {"a" * 64: 3 * mb, "b" * 64: 10 * mb, "c" * 64: 10 * mb})
        self.assertEqual(desk.ask_image_ranges([self.img(26 * mb)]), [])


class MacPushesImages(TmpCase):


    def setUp(self):
        super().setUp()
        self.fake_hc()
        os.environ["XDG_STATE_HOME"] = str(self.tmp / "state-home")
        self.hq = self.tmp / "hq"
        call("init", str(self.hq), "--space", "HQ", "--title", "Headquarters")
        self.answers = self.tmp / "answers.jsonl"
        self.tooling = self.tmp / "mac" / "tooling"
        call("init", str(self.tooling), "--space", "Tooling", "--title", "tooling")
        self.registry = self.tmp / "mac" / "desks.json"
        self.registry.write_text(json.dumps({"desks": [{"machine": "mac", "local": True, "path": str(self.tooling)}]}))
        os.environ["DESK_MACHINE"] = "mac"
        self.cd(self.tooling)
        self.big = PNG + bytes(range(256)) * (6 * 4096)
        files = []
        for name, data in (("a.png", self.big), ("b.jpg", JPEG)):
            (self.tmp / name).write_bytes(data)
            files += ["--attach", str(self.tmp / name)]
        code, _, err = call("ask", "--kind", "decision", "--key", "look", "--option", "A: You accept", "--option", "B: You decline", *files, stdin=QUESTION)
        self.assertEqual(code, 0, err)
        self.calls = []

    def at_hq(self, fn, *args):
        old = os.environ["DESK_MACHINE"]
        os.environ["DESK_MACHINE"] = "hub-node"
        try:
            return json.loads(json.dumps(fn(*args)))
        finally:
            os.environ["DESK_MACHINE"] = old

    def exchange(self, payload):
        return self.at_hq(desk.hq_exchange, str(self.hq), "mac", json.loads(json.dumps(payload)), self.answers, NOW)

    def send(self, payload):
        self.calls.append(len(json.dumps(payload)))
        return self.at_hq(desk.hq_images_in, str(self.hq), "mac", json.loads(json.dumps(payload)))

    def test_sync_pushes_the_wanted_images_and_the_portal_shows_them(self):
        lines = desk.sync_hq(self.registry, self.exchange, NOW, self.send)
        self.assertIn("2 image(s) stored at HQ", lines[0])
        self.assertTrue(all(n < 8 * 1024 * 1024 for n in self.calls), self.calls)
        self.assertGreaterEqual(len(self.calls), 2)
        store = self.hq / "INBOX" / "attachments"
        self.assertEqual((store / served(self.big, "png")).read_bytes(), self.big)
        self.assertEqual((store / served(JPEG, "jpg")).read_bytes(), JPEG)
        self.assertEqual(list((self.hq / "PUSHED" / "mac.images").iterdir()), [])
        self.assertEqual(self.exchange(desk.push_payload(desk.local_desks(self.registry, "mac"), []))["want"], [])
        self.calls.clear()
        self.assertNotIn("image(s)", desk.sync_hq(self.registry, self.exchange, NOW, self.send)[0])
        self.assertEqual(self.calls, [])
        os.environ["DESK_MACHINE"] = "hub-node"
        (self.hq / "desks.json").write_text(json.dumps({"desks": [{"machine": "hub-node", "path": str(self.hq)}]}))
        self.fake_hc_ls()
        desk.watch(self.hq / "desks.json", self.hq, "hub-node", now=NOW, answers=self.answers)
        [ask] = json.loads((self.hq / "data" / "asks.json").read_text())["asks"]
        self.assertEqual((sorted(ask["images"]), ask["images_missing"]),
                         (sorted([served(self.big, "png"), served(JPEG, "jpg")]), 0))

    def fake_hc_ls(self):
        (Path(os.environ["FAKE_HC"]) / "ls.json").write_text(json.dumps({"machines": [], "terminals": []}))

    def test_sync_without_an_image_sender_is_as_before(self):
        self.assertNotIn("image", desk.sync_hq(self.registry, self.exchange, NOW)[0])
        self.assertEqual(len(self.exchange(desk.push_payload(desk.local_desks(self.registry, "mac"), []))["want"]), 2)

    def test_hq_takes_only_listed_whole_checked_images(self):
        self.exchange(desk.push_payload(desk.local_desks(self.registry, "mac"), []))
        sha = hashlib.sha256(JPEG).hexdigest()
        b64 = lambda b: __import__("base64").b64encode(b).decode()
        with self.assertRaises(desk.DeskError):
            self.at_hq(desk.hq_images_in, str(self.hq), "hub-node", {"parts": []})
        with self.assertRaises(desk.DeskError):
            self.at_hq(desk.hq_images_in, str(self.hq), "../x", {"parts": []})
        with self.assertRaises(desk.DeskError):
            self.send({"images": []})
        other = hashlib.sha256(GIF).hexdigest()
        bad = [{"sha256": other, "offset": 0, "data": b64(GIF)},
               {"sha256": "../../x", "offset": 0, "data": b64(JPEG)},
               {"sha256": sha, "offset": 5, "data": b64(JPEG[5:])},
               {"sha256": sha, "offset": 0, "data": b64(JPEG + b"more")},
               {"sha256": sha, "offset": 0, "data": "not base64!"}, "x"]
        self.assertEqual(self.send({"parts": bad})["stored"], 0)
        self.assertFalse((self.hq / "INBOX" / "attachments").exists())
        self.assertFalse(list((self.hq / "PUSHED").glob("**/*.gif")))
        wrong = JPEG[:-1] + b"Z"
        self.assertEqual(self.send({"parts": [{"sha256": sha, "offset": 0, "data": b64(wrong)}]})["stored"], 0)
        self.assertFalse((self.hq / "INBOX" / "attachments").exists())
        got = self.send({"parts": [{"sha256": sha, "offset": 0, "data": b64(JPEG[:10])},
                                   {"sha256": sha, "offset": 10, "data": b64(JPEG[10:])}]})
        self.assertEqual(got["stored"], 1)
        self.assertNotIn(sha, got["want"])
        self.assertEqual((self.hq / "INBOX" / "attachments" / served(JPEG, "jpg")).read_bytes(), JPEG)

    def test_staging_is_bounded_and_cleaned(self):
        self.exchange(desk.push_payload(desk.local_desks(self.registry, "mac"), []))
        pushed_path = self.hq / "PUSHED" / "mac.json"
        pushed = json.loads(pushed_path.read_text())
        fakes = [hashlib.sha256(str(i).encode()).hexdigest() for i in range(40)]
        pushed["desks"].append({"path": "/elsewhere", "asks": [
            {"key": f"k{a}", "state": "open", "images": [{"sha256": sha, "type": "png", "bytes": 6 * 1024 * 1024}
                                                         for sha in fakes[a * 8:a * 8 + 8]]} for a in range(5)]})
        pushed_path.write_text(json.dumps(pushed))
        import base64
        mb = base64.b64encode(b"\x00" * (1024 * 1024)).decode()
        staging = self.hq / "PUSHED" / "mac.images"
        size = lambda: sum(f.stat().st_size for f in staging.iterdir())
        for sha in fakes:
            self.send({"parts": [{"sha256": sha, "offset": 0, "data": mb}]})
            self.assertLessEqual(size(), desk.ASK_IMAGES_STAGED)
        self.assertEqual(size(), desk.ASK_IMAGES_STAGED)
        self.assertEqual({f.name for f in staging.iterdir()}, {f"{sha}.part" for sha in fakes[15:]})

        self.assertIn("2 image(s) stored at HQ", desk.sync_hq(self.registry, self.exchange, NOW, self.send)[0])

        self.send({"parts": []})
        self.assertEqual(list(staging.iterdir()), [])

        (self.hq / "INBOX" / "attachments" / served(self.big, "png")).unlink()
        self.send({"parts": [{"sha256": hashlib.sha256(self.big).hexdigest(), "offset": 0, "data": mb}]})
        [part] = staging.iterdir()
        os.utime(part, (part.stat().st_mtime - 3601,) * 2)
        self.send({"parts": []})
        self.assertEqual(list(staging.iterdir()), [])

    def test_the_mac_sends_no_image_whose_kind_is_not_its_record(self):
        ask_path = self.tooling / "ASKS" / "look.json"
        ask = json.loads(ask_path.read_text())
        jpeg = next(i for i in ask["images"] if i["type"] == "jpg")
        assets = self.tooling / "ASKS" / "look.assets"
        (assets / desk.ask_image_file(jpeg)).rename(assets / desk.ask_image_file(dict(jpeg, type="png")))
        jpeg["type"] = "png"
        ask_path.write_text(json.dumps(ask))
        sent = []
        send = lambda payload: (sent.extend(p["sha256"] for p in payload["parts"]), self.send(payload))[1]
        self.assertIn("1 image(s) stored at HQ", desk.sync_hq(self.registry, self.exchange, NOW, send)[0])
        self.assertNotIn(jpeg["sha256"], sent)
        self.assertIn(jpeg["sha256"], self.exchange(desk.push_payload(desk.local_desks(self.registry, "mac"),
                                                                      []))["want"])
        sent.clear()
        desk.sync_hq(self.registry, self.exchange, NOW, send)
        self.assertEqual(sent, [])

    def test_hq_refuses_json_nested_too_deep_on_stdin(self):
        deep = "[" * 200000 + "]" * 200000
        for cmd in ("hq-images-in", "hq-exchange"):
            code, _, err = call(cmd, "--machine", "mac", "--out", str(self.hq), stdin=deep)
            self.assertEqual((code, err.strip()), (2, "desk: stdin is not JSON"), cmd)


if __name__ == "__main__":
    unittest.main()
