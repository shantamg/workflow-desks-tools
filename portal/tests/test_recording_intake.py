# Review source
import json
import stat
import unittest
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch

import test_portal as tp
import test_shortcut as ts
import test_voice as tv
import voice
from voice_smoke import FakeAssemblyAI

portal = tp.portal


class LongRecording(FakeAssemblyAI):
    def get(self, tid):
        return dict(super().get(tid), audio_duration=601)


class RecordingIntake(ts.ShortcutFixture):
    def test_filename_and_note_and_long_auto_carry_into_meeting_without_guessing(self):
        body, ctype = tp.multipart(
            {"filename": "Planning sync - Ada, Bea.m4a", "note": "An invented note"},
            [("audio", "recording.m4a", "audio/mp4", tv.M4A)],
        )
        status, _, response = self.upload(body, ts.sc(**{"Content-Type": ctype}), desk=ts.TOOLING)
        self.assertEqual(status, 201)
        rid = response["job"]
        job = portal.read_voice_job(self.cfg.state, rid)
        self.assertEqual(job["title"], "Planning sync - Ada, Bea.m4a")
        self.assertEqual(job["text"], "An invented note")
        self.assertEqual(job["proposed_speakers"], 2)
        filed = []
        def file_at(desk, mid, data):
            filed.append((desk, mid, data))
            return {"meeting": mid, "machine": "hub-node", "path": f"/fake/meetings/{mid}"}

        vendor = LongRecording()
        voice.Worker(self.hq, self.cfg.state, client=vendor, filer=file_at).run()
        self.assertNotIn("speakers_expected", vendor.created[0])
        job = portal.read_voice_job(self.cfg.state, rid)
        note = self.hq / "INBOX" / job["file"]
        self.assertIn(portal.SPEAKER_WARNING, note.read_text())
        self.assertIn("speakers: 2 (from the file name)", note.read_text())
        self.assertIn("An invented note", note.read_text())
        self.assertIn("A meeting uploaded through Send to HQ", note.read_text())
        self.assertNotIn("Meeting was ticked", note.read_text())
        self.assertIn(portal.SPEAKER_WARNING, self.page_text())
        self.assertEqual(len(filed), 1)
        parent = self.hq / "INBOX" / "attachments"
        folder = parent / f"{rid}-meeting"
        metadata = json.loads((folder / "transcript.metadata.json").read_text())
        self.assertTrue(metadata["speaker_warning"])
        self.assertEqual(metadata["portal_recording"], rid)
        for path in (parent, folder):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        files = [parent / job["audio"], *parent.glob("*.transcript.*"), *folder.iterdir()]
        self.assertEqual(len(files), 6)
        for path in files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(job["audio_state"], "kept")

    def test_portal_confirmation_is_required_for_proposal_to_be_sent(self):
        status, _, response = self.upload(filename="Ada Bea.m4a")
        self.assertEqual(status, 201)
        rid = response["job"]
        self.assertIn("Confirm 2 speakers", self.page_text())
        payload = urlencode({"token": self.token(), "note": rid}).encode()
        headers = tp.owner(Origin=tp.ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded"})
        paths = portal.watched_paths(self.cfg)
        before = portal.page_version(paths)
        self.assertEqual(self.req("POST", "/confirm-speakers", headers, payload)[0], 303)
        self.assertNotEqual(portal.page_version(paths), before)
        self.assertNotIn("Confirm 2 speakers", self.page_text())
        vendor = LongRecording()
        voice.Worker(self.hq, self.cfg.state, client=vendor).run()
        self.assertEqual(vendor.created[0]["speakers_expected"], 2)
        self.assertNotIn(portal.SPEAKER_WARNING, self.page_text())

    def test_confirmation_follows_job_moved_while_opening_it(self):
        status, _, response = self.upload(filename="Ada Bea.m4a")
        self.assertEqual(status, 201)
        rid = response["job"]
        spool = voice.Spool(self.cfg.state)
        pending = spool.new / f"{rid}.json"
        original = Path.read_text

        def open_during_handoff(path, *args, **kwargs):
            if path == pending:
                spool.take_new()
            return original(path, *args, **kwargs)

        payload = urlencode({"token": self.token(), "note": rid}).encode()
        headers = tp.owner(Origin=tp.ORIGIN, **{"Content-Type": "application/x-www-form-urlencoded"})
        with patch.object(Path, "read_text", open_during_handoff):
            self.assertEqual(self.req("POST", "/confirm-speakers", headers, payload)[0], 303)
        vendor = LongRecording()
        voice.Worker(self.hq, self.cfg.state, client=vendor).run()
        self.assertEqual(vendor.created[0]["speakers_expected"], 2)

    def test_generic_name_is_a_title_not_a_count(self):
        for filename in ("Voice memo.m4a", "New Recording 12.m4a"):
            status, _, response = self.upload(filename=filename)
            self.assertEqual(status, 201)
            job = portal.read_voice_job(self.cfg.state, response["job"])
            self.assertEqual(job["title"], filename)
            self.assertIsNone(job["proposed_speakers"])


class FormPrivacy(tv.Base):
    def test_form_recording_and_transcripts_are_private(self):
        rid = self.memo()
        self.put_key()
        self.worker().run()
        self.assertEqual(stat.S_IMODE(self.att.stat().st_mode), 0o700)
        files = list(self.att.glob(f"{rid}-voice.*"))
        self.assertEqual(len(files), 3)
        for path in files:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


class WebFormProposal(tv.Base):


    def test_meeting_named_for_its_attendees_proposes_a_speaker_count(self):
        rid = self.memo(name="Planning sync - Ada, Bea.m4a")
        job = portal.read_voice_job(self.cfg.state, rid)
        self.assertEqual(job["filename"], "Planning sync - Ada, Bea.m4a")
        self.assertEqual(job["title"], "Planning sync - Ada, Bea.m4a")
        self.assertEqual(job["proposed_speakers"], 2)
        self.assertEqual(job["speakers"], portal.SPEAKERS_AUTO)
        self.assertFalse(job["shortcut"])
        self.assertIn("Confirm 2 speakers", tp.HttpTests.page_text(self))

    def test_no_proposal_from_a_generic_name_or_without_the_meeting_box(self):
        for name, meeting in (("New Recording.m4a", True), ("Ada Bea.m4a", False)):
            with self.subTest(name=name, meeting=meeting):
                job = portal.read_voice_job(self.cfg.state, self.memo(name=name, meeting=meeting))
                self.assertEqual(job["filename"], "")
                self.assertIsNone(job["proposed_speakers"])
                self.assertTrue(job["title"].startswith("Voice memo"))
