from pathlib import Path

class Crash(Exception):
    pass


class FakeAssemblyAI:


    def __init__(self):
        self.uploads, self.transcripts, self.created, self.deleted = {}, {}, [], []
        self.crash_after_create = False

    def upload(self, path):
        url = f"https://cdn.fake.invalid/upload/{len(self.uploads) + 1}"
        self.uploads[url] = Path(path).read_bytes()
        return url

    def create(self, params):
        assert params["redact_pii"] is True and params["speaker_labels"] is True, params
        tid = f"fake-{len(self.created) + 1}"
        self.created.append(params)
        self.transcripts[tid] = {"id": tid, "audio_url": params["audio_url"], "status": "completed",
                                 "audio_duration": 7, "text": "Hello from the smoke check. Reply here.",
                                 "utterances": [{"speaker": "A", "start": 0, "end": 3000,
                                                 "text": "Hello from the smoke check."},
                                                {"speaker": "B", "start": 3500, "end": 6000, "text": "Reply here."}],
                                 "words": []}
        if self.crash_after_create:
            raise Crash("worker died after the create was sent")
        return tid

    def get(self, tid):
        return self.transcripts[tid]

    def find(self, upload_url):
        return next((t for t, r in self.transcripts.items() if r["audio_url"] == upload_url), None)

    def delete(self, tid):
        self.deleted.append(tid)
        r = self.transcripts.pop(tid, None)
        return {"id": tid, "audio_url": "http://deleted_by_user"} if r else {}


