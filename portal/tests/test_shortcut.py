# Review source
'test shortcut'
import json
import socket
import threading
import uuid
from urllib.parse import urlencode

import test_portal as tp  # noqa: E402  (sets sys.path and loads portal)
from test_voice import M4A  # noqa: E402
import voice
import voice_smoke

portal = tp.portal
TOOLING = "hub-node:/opt/demo/desks/hq"
SCHED = "model-node:/opt/demo/desks/product/planner"


def sc(**extra):
    return tp.owner(tp.IPHONE, **dict({"X-HQ-Client": "shortcut"}, **extra))


class ShortcutFixture(tp.Fixture):

    H = tp.HttpTests
    req, token, post, page_text = H.req, H.token, H.post, H.page_text

    def setUp(self):
        tp.Fixture.setUp(self)
        self.sock = str(self.tmp.name) + "/p.sock"
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def tearDown(self):
        self.tearDown_server()
        tp.Fixture.tearDown(self)

    def voice_url(self, request=None, **params):
        params["request"] = request or str(uuid.uuid4())
        return "/shortcut/voice?" + urlencode(params)

    def upload(self, data=M4A, headers=None, **params):
        status, h, body = self.req("POST", self.voice_url(**params), headers or sc(), data)
        return status, h, json.loads(body)

    def written(self):
        state = self.cfg.state
        return {"ledger": portal.read_jsonl(state / "notes.jsonl"),
                "jobs": sorted(p.name for p in (state / "voice-queue").rglob("*.json")),
                "audio": sorted(p.name for p in (self.hq / "INBOX").rglob("*-voice.*")),
                "notes": sorted(p.name for p in (self.hq / "INBOX").glob("*.md"))}

    def assert_nothing_written(self):
        self.assertEqual(self.written(), {"ledger": [], "jobs": [], "audio": [], "notes": []})

    def assert_error(self, resp, status, code):
        self.assertEqual(resp[0], status, resp)
        self.assertEqual(resp[1]["Content-Type"], "application/json; charset=utf-8")
        body = resp[2] if isinstance(resp[2], dict) else json.loads(resp[2])
        self.assertEqual((body["v"], body["error"]), (1, code), body)
        self.assertTrue(body["message"])

    def tearDown_server(self):
        portal.Handler.portal.watcher.stop()
        self.server.shutdown()
        self.server.server_close()



class ShortcutTests(ShortcutFixture):


    def test_desks_lists_hq_first_with_unique_labels_and_a_fresh_request(self):
        self.write_data("desks", self.desks + [
            {"machine": "hub-node", "path": "/opt/demo/desks/other", "label": "HQ / Headquarters"},
            {"machine": "hub-node", "path": "/x", "label": "HQ / Headquarters (hub-node) 2"}])
        status, h, body = self.req("GET", "/shortcut/desks", sc())
        self.assertEqual(status, 200)
        self.assertEqual(h["Content-Type"], "application/json; charset=utf-8")
        self.assertIn("no-store", [v.strip() for v in h["Cache-Control"].split(",")])
        self.assertNotIn("Access-Control-Allow-Origin", h)
        data = json.loads(body)
        self.assertEqual(data["v"], 1)
        self.assertEqual(data["desks"], [
            {"id": "hq", "label": "HQ decides"},
            {"id": TOOLING, "label": "HQ / Headquarters (hub-node)"},
            {"id": SCHED, "label": "Product / <b>planner</b> (model-node)"},
            {"id": "hub-node:/opt/demo/desks/other", "label": "HQ / Headquarters (hub-node) 2"},
            {"id": "hub-node:/x", "label": "HQ / Headquarters (hub-node) 2 (hub-node)"}])
        self.assertEqual(data["choices"], {d["label"]: d["id"] for d in data["desks"]})
        self.assertEqual(list(data["choices"])[0], "HQ decides")
        self.assertEqual(uuid.UUID(data["request"]).version, 4)
        self.assertEqual(str(uuid.UUID(data["request"])), data["request"])
        again = json.loads(self.req("GET", "/shortcut/desks", sc())[2])["request"]
        self.assertNotEqual(again, data["request"])
        self.assertEqual(self.req("HEAD", "/shortcut/desks", sc())[0], 200)

    def test_desks_with_no_desk_list_is_hq_alone(self):
        (self.hq / "data" / "desks.json").unlink()
        data = json.loads(self.req("GET", "/shortcut/desks", sc())[2])
        self.assertEqual((data["desks"], data["choices"]), ([{"id": "hq", "label": "HQ decides"}], {"HQ decides": "hq"}))



    def test_new_memo_is_201_and_saved_like_the_forms(self):
        status, _, body = self.upload(desk=SCHED, request="0d2c5e6a-1b7f-4c3e-9a1d-2f5e8b7c6d4a")
        job = portal.request_nonce("0d2c5e6a-1b7f-4c3e-9a1d-2f5e8b7c6d4a")
        self.assertEqual(status, 201)
        self.assertEqual(body, {"v": 1, "job": job, "status": "transcribing", "status_url": f"/shortcut/voice/{job}"})
        queued = portal.read_voice_job(self.cfg.state, job)
        self.assertEqual((queued["kind"], queued["for"], queued["speakers"], queued["title"], queued["text"]),
                         ("note", f"Product / <b>planner</b> ({SCHED})", "auto", "Voice memo", ""))
        self.assertEqual((self.hq / "INBOX" / "attachments" / f"{job}-voice.m4a").read_bytes(), M4A)
        w = self.written()
        self.assertEqual((len(w["ledger"]), w["notes"]), (1, []))
        self.assertIn("Voice memo", self.page_text())

    def test_multipart_attaches_owner_note_to_the_same_memo_and_keeps_original_on_retry(self):
        audio = [("audio", "memo.m4a", "audio/mp4", M4A)]
        note = "Please split follow-ups by project.\n\nCafé check-in."
        data, content_type = tp.multipart({"note": note}, audio)
        request = str(uuid.uuid4())
        status, _, receipt = self.upload(data, sc(**{"Content-Type": content_type}), desk=SCHED, request=request)
        self.assertEqual(status, 201)
        self.assertNotIn("note", receipt)
        job = portal.read_voice_job(self.cfg.state, receipt["job"])
        self.assertEqual(job["text"], note)
        self.assertTrue(job["for"].endswith(f"({SCHED})"))
        self.assertEqual((self.hq / "INBOX" / "attachments" / job["audio"]).read_bytes(), M4A)
        data, content_type = tp.multipart({"note": "Replacement"}, audio)
        again = self.upload(data, sc(**{"Content-Type": content_type}), desk=SCHED, request=request)
        self.assertEqual((again[0], again[2]), (200, receipt))
        self.assertEqual(portal.read_voice_job(self.cfg.state, receipt["job"])["text"], note)
        fake = voice_smoke.FakeAssemblyAI()
        fake.crash_after_create = False
        voice.Worker(self.hq, self.cfg.state, client=fake, sleep=lambda _: None).run()
        [delivered] = (self.hq / "INBOX").glob("*.md")
        self.assertIn(note + "\n\n[0:00:00] Speaker A:", delivered.read_text())

    def test_multipart_without_a_note_is_accepted(self):
        audio = [("audio", "memo.m4a", "audio/mp4", M4A)]
        for fields in ({}, {"note": " \r\n "}):
            with self.subTest(fields=fields):
                data, content_type = tp.multipart(fields, audio)
                status, _, receipt = self.upload(data, sc(**{"Content-Type": content_type}))
                self.assertEqual(status, 201)
                self.assertEqual(portal.read_voice_job(self.cfg.state, receipt["job"])["text"], "")

    def test_invalid_shortcut_forms_write_nothing(self):
        audio = [("audio", "memo.m4a", "audio/mp4", M4A)]
        for fields, files, code in (
            ({"note": "memo"}, [], "bad_form"),
            ({"extra": "memo"}, audio, "bad_form"),
            ({}, audio + audio, "bad_form"),
            ({"note": "é" * portal.MAX_BODY}, audio, "bad_note"),
            ({"note": "x" * (portal.MAX_TEXT + 1)}, audio, "bad_note"),
        ):
            with self.subTest(code=code, fields=tuple(fields), file_count=len(files)):
                data, content_type = tp.multipart(fields, files)
                self.assert_error(self.upload(data, sc(**{"Content-Type": content_type})), 400, code)
        self.assert_nothing_written()

    def test_desk_hq_or_missing_means_hq_decides_and_speakers_and_title(self):
        _, _, a = self.upload(desk="hq", speakers="3", title="  Call\tthe plumber\n ")
        _, _, b = self.upload()
        _, _, c = self.upload(speakers="1", title="x" * 200)
        ja, jb, jc = (portal.read_voice_job(self.cfg.state, r["job"]) for r in (a, b, c))
        self.assertEqual((ja["for"], ja["speakers"], ja["title"]), (None, 3, "Call the plumber"))
        self.assertEqual((jb["for"], jb["speakers"], jb["title"]), (None, "auto", "Voice memo"))
        self.assertEqual((jc["speakers"], len(jc["title"])), (1, portal.TITLE_LEN))

    def test_speaker_choice_reaches_the_worker_and_status(self):
        for requested, expected in (("1", 1), ("2", 2), ("10", 10), ("auto", "auto"), (None, "auto")):
            with self.subTest(requested=requested):
                params = {} if requested is None else {"speakers": requested}
                body, content_type = tp.multipart({}, [("audio", "test.m4a", "audio/mp4", M4A)])
                status, _, receipt = self.upload(body, sc(**{"Content-Type": content_type}), **params)
                self.assertEqual(status, 201)
                job = portal.read_voice_job(self.cfg.state, receipt["job"])
                self.assertEqual(job["speakers"], expected)
                payload = voice.request_params(dict(job, upload_url="https://example.invalid/audio"))
                self.assertTrue(payload["speaker_labels"])
                if expected == "auto":
                    self.assertNotIn("speakers_expected", payload)
                else:
                    self.assertEqual(payload["speakers_expected"], expected)
                status, _, response = self.req("GET", receipt["status_url"], sc())
                self.assertEqual((status, json.loads(response)["speakers"]), (200, expected))

    def test_a_memo_with_no_count_lets_assemblyai_detect_the_speakers(self):

        _, _, plain = self.upload()
        _, _, two = self.upload(speakers="2")
        payloads = [voice.request_params(dict(portal.read_voice_job(self.cfg.state, r["job"]),
                                              upload_url="https://example.invalid/audio")) for r in (plain, two)]
        self.assertTrue(all(p["speaker_labels"] for p in payloads))
        self.assertNotIn("speakers_expected", payloads[0])
        self.assertEqual(payloads[1]["speakers_expected"], 2)

    def test_invalid_speaker_choices_do_not_write(self):
        for count in ("", "0", "11", "2.5", "abc"):
            with self.subTest(count=count):
                self.assert_error(self.upload(speakers=count), 400, "bad_speakers")
        self.assert_nothing_written()

    def test_retry_keeps_the_first_speaker_choice(self):
        request = str(uuid.uuid4())
        first = self.upload(request=request, speakers="auto")
        again = self.upload(request=request, speakers="2")
        self.assertEqual((first[0], again[0], again[2]), (201, 200, first[2]))
        self.assertEqual(portal.read_voice_job(self.cfg.state, first[2]["job"])["speakers"], "auto")

    def test_a_retry_is_200_with_the_same_audio_and_409_with_other_audio(self):
        request = str(uuid.uuid4())
        first = self.upload(request=request, desk=SCHED)
        again = self.upload(request=request.upper(), desk=SCHED)
        data, content_type = tp.multipart({"note": "ignored on a retry"}, [("audio", "m.m4a", "audio/mp4", M4A)])
        as_form = self.upload(data, sc(**{"Content-Type": content_type}), request=request)
        self.assertEqual([r[0] for r in (first, again, as_form)], [201, 200, 200])
        self.assertEqual(first[2], again[2])
        self.assertEqual(first[2], as_form[2])
        self.assertEqual(self.upload(data=tp.PNG, request=request)[:3:2], (200, first[2]))
        for other in (M4A + b"\x00", M4A[:-1]):
            self.assert_error(self.upload(data=other, request=request), 409, "request_reused")
        self.assertEqual(self.written()["ledger"][0]["voice"]["sha256"], portal.hashlib.sha256(M4A).hexdigest())
        w = self.written()
        self.assertEqual((len(w["ledger"]), len(w["jobs"]), len(w["audio"])), (1, 1, 1))

    def test_a_retry_after_its_desk_left_the_list_is_still_200(self):
        request = str(uuid.uuid4())
        first = self.upload(request=request, desk=SCHED)
        (self.hq / "data" / "desks.json").write_text(json.dumps({"desks": []}))
        again = self.upload(request=request, desk=SCHED)
        self.assertEqual((first[0], again[0]), (201, 200))
        self.assertEqual(first[2], again[2])
        self.assertEqual(len(self.written()["ledger"]), 1)

    def test_a_retry_reads_past_its_body_and_keeps_the_connection(self):
        request = str(uuid.uuid4())
        big = M4A + b"x" * (3 * 1048576)
        first = self.upload(data=big, request=request)
        conn = tp.UnixConnection(self.sock)
        try:
            conn.request("POST", self.voice_url(request), body=big, headers=sc())
            resp = conn.getresponse()
            self.assertEqual((resp.status, json.loads(resp.read())), (200, first[2]))
            conn.request("GET", "/shortcut/desks", headers=sc())
            self.assertEqual(conn.getresponse().status, 200)
        finally:
            conn.close()

    def test_a_retry_after_a_restart_is_still_the_same_job(self):
        request = str(uuid.uuid4())
        first = self.upload(request=request)
        self.tearDown_server()
        self.server = portal.make_server(self.cfg, socket_path=self.sock)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        again = self.upload(request=request)
        self.assertEqual((first[0], again[0], first[2]), (201, 200, again[2]))
        self.assertEqual(len(self.written()["ledger"]), 1)

    def test_two_identical_posts_at_once_make_one_job(self):
        for _ in range(5):
            request, gate, out = str(uuid.uuid4()), threading.Barrier(2), []

            def post():
                gate.wait()
                out.append(self.upload(request=request))
            threads = [threading.Thread(target=post) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            self.assertEqual(sorted(r[0] for r in out), [200, 201])
            self.assertEqual(out[0][2], out[1][2])
        w = self.written()
        self.assertEqual((len(w["ledger"]), len(w["jobs"]), len(w["audio"])), (5, 5, 5))
        self.assertEqual(len({e["nonce"] for e in w["ledger"]}), 5)

    def test_bad_request_ids_desks_and_audio_are_400_and_write_nothing(self):
        for request in ["", "nope", "0d2c5e6a1b7f4c3e9a1d2f5e8b7c6d4a", "{0d2c5e6a-1b7f-4c3e-9a1d-2f5e8b7c6d4a}",
                        "0d2c5e6a-1b7f-4c3e-9a1d-2f5e8b7c6d4"]:
            resp = self.req("POST", "/shortcut/voice?" + urlencode({"request": request}), sc(), M4A)
            self.assert_error(resp, 400, "bad_request_id")
        self.assert_error(self.req("POST", "/shortcut/voice", sc(), M4A), 400, "bad_request_id")
        self.assert_error(self.upload(desk="model-node:/gone"), 400, "bad_desk")
        for data in [tp.PNG, b"<svg onload=alert(1)>", b"#!/bin/sh\n", b""]:
            self.assert_error(self.upload(data=data), 400, "bad_audio")
        self.assert_nothing_written()

    def test_a_refused_request_id_can_be_used_once_the_audio_is_good(self):
        request = str(uuid.uuid4())
        self.assert_error(self.upload(data=tp.PNG, request=request), 400, "bad_audio")
        self.assertEqual(self.upload(request=request)[0], 201)

    def test_no_length_is_411_and_too_large_is_413_before_reading(self):
        raw = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        raw.settimeout(10)
        raw.connect(self.sock)
        head = "".join(f"{k}: {v}\r\n" for k, v in sc(**{"Transfer-Encoding": "chunked"}).items())
        raw.sendall(f"POST {self.voice_url()} HTTP/1.1\r\nHost: x\r\n{head}\r\n".encode()
                    + b"%x\r\n" % len(M4A) + M4A + b"\r\n0\r\n\r\n")
        answer = b""
        while chunk := raw.recv(65536):
            answer += chunk
        raw.close()
        status_line, _, rest = answer.partition(b"\r\n")
        self.assertIn(b" 411 ", status_line)
        self.assertEqual(json.loads(rest.split(b"\r\n\r\n", 1)[1])["error"], "length_required")
        h = sc(**{"Content-Length": str(self.cfg.meeting_max + 1)})
        self.assert_error(self.req("POST", self.voice_url(), h, M4A), 413, "too_large")
        self.assert_nothing_written()



    def test_status_names_the_state_and_desk_but_no_transcript(self):
        _, _, made = self.upload(desk=SCHED)
        job = made["job"]
        status, h, body = self.req("GET", made["status_url"], sc())
        self.assertEqual(status, 200)
        self.assertIn("no-store", h["Cache-Control"])
        self.assertEqual(json.loads(body), {"v": 1, "job": job, "status": "transcribing",
                                            "for": "Product / <b>planner</b> (model-node)", "delivered_at": None,
                                            "speakers": "auto"})
        path = self.cfg.state / "voice-queue" / "new" / f"{job}.json"
        data = json.loads(path.read_text())
        data.update(status="delivered", delivered_at="2026-12-04T10:00:00Z", transcript="SECRET words")
        path.write_text(json.dumps(data))
        got = json.loads(self.req("GET", made["status_url"], sc())[2])
        self.assertEqual((got["status"], got["delivered_at"]), ("delivered", "2026-12-04T10:00:00Z"))
        self.assertNotIn(b"SECRET", self.req("GET", made["status_url"], sc())[2])
        _, _, hq = self.upload()
        self.assertEqual(json.loads(self.req("GET", hq["status_url"], sc())[2])["for"], "HQ decides")
        (self.hq / "data" / "desks.json").unlink()
        self.assertEqual(json.loads(self.req("GET", made["status_url"], sc())[2])["for"],
                         "Product / <b>planner</b> (model-node)")

    def test_unknown_jobs_and_paths_are_404(self):
        self.post({"token": self.token(), "kind": "note", "text": "typed, not a memo"})
        typed = self.written()["ledger"][0]["nonce"]
        for path in ["/shortcut/voice/" + "0" * 24, "/shortcut/voice/" + typed, "/shortcut/voice/../desks",
                     "/shortcut/voice/", "/shortcut/voice", "/shortcut/nope"]:
            self.assert_error(self.req("GET", path, sc()), 404, "not_found")
        self.assert_error(self.req("POST", "/shortcut/desks?request=" + str(uuid.uuid4()), sc(), M4A), 404, "not_found")



    def test_every_shortcut_route_needs_the_owner(self):
        job = self.upload()[2]["job"]
        routes = [("GET", "/shortcut/desks", None), ("GET", f"/shortcut/voice/{job}", None),
                  ("POST", self.voice_url(), M4A), ("OPTIONS", "/shortcut/voice", None)]
        for method, path, body in routes:
            for headers in [{"X-HQ-Client": "shortcut"}, sc(**{"X-Forwarded-For": tp.BOT}),
                            sc(**{"Tailscale-User-Login": "user11@example.invalid"})]:
                self.assert_error(self.req(method, path, headers, body), 403, "forbidden")
        self.assertEqual(len(self.written()["ledger"]), 1)

    def test_only_the_shortcut_header_from_no_other_site_gets_in(self):
        job = self.upload()[2]["job"]
        refused = [tp.owner(tp.IPHONE), sc(**{"X-HQ-Client": "browser"}), sc(Origin="https://evil.example"),
                   sc(Origin="null"), sc(**{"Sec-Fetch-Site": "cross-site"}), sc(**{"Sec-Fetch-Site": "same-site"})]
        for headers in refused:
            for method, path, body in [("GET", "/shortcut/desks", None), ("GET", f"/shortcut/voice/{job}", None),
                                       ("POST", self.voice_url(), M4A)]:
                self.assert_error(self.req(method, path, headers, body), 403, "forbidden")
        self.assertEqual(len(self.written()["ledger"]), 1)
        for headers in [sc(Origin=tp.ORIGIN), sc(**{"Sec-Fetch-Site": "same-origin"}), sc(**{"Sec-Fetch-Site": "none"})]:
            self.assertEqual(self.req("GET", "/shortcut/desks", headers)[0], 200, headers)
            self.assertEqual(self.upload(headers=headers)[0], 201, headers)

    def test_options_is_405_without_cors_headers(self):
        for path in ["/shortcut/voice", "/shortcut/desks", "/", "/note"]:
            status, h, _ = self.req("OPTIONS", path, sc(Origin="https://evil.example", **{
                "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-hq-client"}))
            self.assertEqual(status, 405, path)
            self.assertFalse([k for k in h if k.lower().startswith("access-control-")], h)

    def test_browser_routes_keep_their_origin_rule(self):
        token = self.token()
        status, _, _ = self.post({"token": token, "kind": "note", "text": "hi"},
                                 {"Origin": "", "X-HQ-Client": "shortcut", "Sec-Fetch-Site": "none"})
        self.assertEqual(status, 403)
        self.assertEqual(self.written()["ledger"], [])


if __name__ == "__main__":
    import unittest
    unittest.main()
