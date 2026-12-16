# Review source
'voice review'
from dataclasses import dataclass
import hashlib
import json
import re
import secrets
import socket
import time


@dataclass(frozen=True)
class Ask:
    id: str
    version: int
    text: str
    choices: tuple
    followup: str



ASKS = (
    Ask("demo-meeting-day", 1, "For this practice ask, should we meet on Tuesday or Wednesday?",
        ("tuesday", "wednesday"), "Which day should I propose, Tuesday or Wednesday?"),
    Ask("demo-call-time", 1, "Second practice ask. The design review moved to next week, and last week's "
        "notes are still open. Nothing changes until you answer. Should the follow-up call be in the "
        "morning or the afternoon?", ("morning", "afternoon"), "Should I propose morning or afternoon?"),
)
ASK = ASKS[0]
CLIPPED = 512
STREAM_IDLE_SECONDS = 20
PROMPT_IDLE_SECONDS = 10 * 60
EXPIRED = "This voice review expired."
MAX_AUDIO = 16000
RELAY_TOKEN_FILE = "voice-relay.token"


class FakeProvider:
    def __init__(self):
        self.events = []
        self.closed = False
        self.audio = []

    def exchange(self, audio, endpoint):
        self.audio.append((audio, endpoint))
        events, self.events = self.events, []
        return events

    def close(self):
        self.closed = True


class RelayProvider:
    def __init__(self, path, token):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.socket.settimeout(6)
        try:
            self.socket.connect(str(path))
            self.socket.sendall(b"S" + token.encode())
            self.exchange(b"", False, ready=True)
        except (OSError, ValueError):
            self.close()
            raise ValueError("Voice relay unavailable. Check that its credential is installed.") from None

    def exchange(self, audio, endpoint, *, ready=False):
        try:
            if not ready:
                self.socket.sendall(b"E" if endpoint else b"A" + audio)
            response = json.loads(self.socket.recv(65536))
            if response.get("error"):
                raise ValueError
            return [(r["text"], r["final"]) for r in response["events"]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ValueError("Voice stream disconnected. Start again to retry.") from None

    def close(self):
        self.socket.close()


class Review:
    def __init__(self, open_provider):
        self.open_provider = open_provider
        self.session = secrets.token_urlsafe(32)
        self.state = "idle"
        self.provider = None
        self.proposal = None
        self.answer = None
        self.writes = []
        self.index = 0
        self.last_seen = time.monotonic()
        self.partial = ""

    def close_stream(self):
        if self.provider is not None:
            self.provider.close()
            self.provider = None

    @property
    def ask(self):
        return ASKS[min(self.index, len(ASKS) - 1)]

    @property
    def done(self):
        return len(self.writes) == len(ASKS)

    def stop(self):
        self.close_stream()
        if not self.done:
            self.state = "idle"
        self.proposal = None
        self.partial = ""

    def view(self, say=""):
        return {"state": self.state, "say": say, "partial": self.partial,
                "proposal": self.proposal, "ask": self.ask.text,
                "mock": ", ".join(w[0] for w in self.writes) if self.done else None}

    def next_turn(self, proposal=None, *, interrupt=False):
        if proposal is not None:
            if self.state != "readback" or proposal != self.proposal or interrupt:
                raise ValueError("That proposal is no longer current.")
            return "confirming"
        elif self.state in ("idle", "followup") or (self.state == "readback" and interrupt):
            return "answering"
        raise ValueError("Finish or interrupt the current readback first.")

    def listen(self, proposal=None, *, interrupt=False):
        if self.done:
            return self.view()
        state = self.next_turn(proposal, interrupt=interrupt)
        self.provider = self.open_provider()
        if state == "answering":
            self.proposal = None
        self.state = state
        self.partial = ""
        return self.view()

    def exchange(self, audio, endpoint):
        if self.done:
            return self.view()
        if self.provider is None:
            raise ValueError("Not listening.")
        try:
            for transcript, final in self.provider.exchange(audio, endpoint):
                if not transcript.strip():
                    continue
                if final:
                    self.close_stream()
                    self.partial = ""
                    return self.interpret(transcript)
                self.partial = transcript
        except ValueError:
            self.stop()
            raise
        return self.view()

    def interpret(self, transcript):
        ask = self.ask
        if len(transcript) >= CLIPPED:
            self.proposal = None
            self.state = "followup"
            return self.view("I may have missed the end of that. " + ask.followup)
        words = transcript.strip().lower().rstrip(".!?")
        if self.state == "confirming" and words == "confirm":
            self.writes.append((self.answer, ask.id, ask.version))
            self.proposal = None
            receipt = f"Practice receipt: {self.answer}, not saved anywhere. "
            if self.done:
                self.state = "written"
                return self.view(receipt + "Both practice asks are done.")
            self.index += 1
            self.state = "idle"
            return self.view(receipt + "Next practice ask. " + self.ask.text)
        chosen = {word.strip(".,!?") for word in words.split()} & set(ask.choices)
        if len(chosen) != 1:
            if self.state == "confirming" and words not in {"no", "cancel", "stop", "reject"}:
                return self.readback("I didn't hear a clear correction. ")
            self.proposal = None
            self.state = "followup"
            return self.view(ask.followup)
        self.answer = next(iter(chosen)).title()
        return self.readback()

    def readback(self, prefix=""):
        self.state = "readback"
        self.proposal = {"nonce": secrets.token_urlsafe(24), "session": self.session,
                         "ask": self.ask.id, "version": self.ask.version}
        return self.view(f"{prefix}My proposed answer is {self.answer}. Is that right?")




VOICE_KINDS = (None, "decision", "plan", "fyi")
OPTION_RE = re.compile(r"^([A-Za-z0-9]{1,12}):\s+(\S.*)$", re.S)


CODE_RE = re.compile(r"```|~~~|^[ \t]{0,3}(?:`{3,}|~{3,})", re.M)


PORTAL_ONLY_PAUSES = ("money", "security", "production", "delete-data", "irreversible")
SCOPE_KEY = "scope-"
MAX_SPOKEN_QUESTION = 4000
MAX_OPTIONS = 6
COMMANDS = {"confirm", "repeat", "skip", "stop", "no", "cancel", "wrong", "next"}
REPEAT = {"repeat", "repeat that", "say again", "say that again", "again", "repeat it", "repeat the question"}
SKIP = {"skip", "skip it", "skip this", "skip this one", "skip this ask", "next", "next ask", "wrong ask",
        "wrong question", "thats the wrong ask", "that's the wrong ask"}
STOP = {"stop", "stop review", "stop the review", "stop reviewing", "end review"}
NO = {"no", "nope", "cancel", "not that", "wrong", "reject"}
FILLER = {"option", "choice", "answer", "please", "i", "choose", "pick", "go", "with", "the", "um", "uh", "say",
          "take", "letter", "ill", "i'll", "lets", "let's", "my", "is", "its", "it's", "for", "we", "want", "id",
          "i'd", "like", "think", "chose", "choosing", "picking", "then", "actually", "make", "that", "it"}
SOUNDS = {"ay": "a", "eh": "a", "bee": "b", "be": "b", "see": "c", "sea": "c", "dee": "d", "okay": "ok"}
REAL_HINT = "Listening. Say an option, or repeat, skip or stop."
CONFIRM_HINT = "Say “Confirm” to record this answer, or say another option."


def words_of(transcript):
    return [w for w in (part.strip(".,!?;:\"“”'") for part in transcript.lower().split()) if w]


def spoken(text):

    out = []
    for line in str(text).splitlines():
        line = re.sub(r"[*_`#>|]+", " ", line)
        line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = " ".join(line.split()).strip(" -")
        if line:
            out.append(line if line[-1] in ".!?:;" else line + ".")
    return " ".join(out)


def revision(ask):

    desk = ask.get("desk") or {}
    seen = [ask.get("asked_at"), ask.get("question"), list(ask.get("options") or []),
            desk.get("machine"), desk.get("path"), desk.get("label")]
    return hashlib.sha256(json.dumps(seen, ensure_ascii=False).encode()).hexdigest()[:16]


def portal_only(ask, held=False):

    return bool(ask.get("priority") == 1 or ask.get("urgent") or ask.get("pause") in PORTAL_ONLY_PAUSES
                or ask.get("approves") or ask.get("kind") == "review" or ask.get("test")
                or str(ask.get("key")).startswith(SCOPE_KEY) or ask.get("mac_run") or held)


def voice_ask(ask, held=False):

    question = ask.get("question")
    options = ask.get("options")
    if (portal_only(ask, held) or ask.get("kind") not in VOICE_KINDS or ask.get("review") is not None
            or ask.get("images") or ask.get("files") or ask.get("images_missing")
            or not isinstance(question, str) or not question.strip() or CODE_RE.search(question)
            or len(question) > MAX_SPOKEN_QUESTION or str(ask.get("key") or "").startswith("review-")
            or not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS):
        return None
    parsed = []
    for option in options:
        m = OPTION_RE.match(option) if isinstance(option, str) else None
        if not m or m.group(1).lower() in COMMANDS | FILLER | set(SOUNDS):
            return None
        parsed.append((m.group(1), spoken(m.group(2))))
    if len({label.lower() for label, _ in parsed}) != len(parsed):
        return None
    desk = ask.get("desk") or {}
    label = " ".join(str(desk.get("label") or desk.get("path") or "A desk").split())
    lines = [line for line in question.splitlines() if line.strip()]
    return {"id": ask["id"], "revision": revision(ask), "desk": label, "title": spoken(lines[0]),
            "question": spoken(question), "options": parsed}


def options_line(ask):
    return " ".join(f"{label}: {text}" for label, text in ask["options"])


def intro(ask):
    return (f"From {ask['desk']}. {ask['question']} The options are. {options_line(ask)} "
            "Say an option, or say repeat, skip or stop.")


class RealReview(Review):


    def __init__(self, open_provider, desk, who):
        super().__init__(open_provider)
        self.desk = desk
        self.who = who
        self.current = None
        self.pending = None
        self.skipped = set()
        self.receipts = []
        self.receipt = None
        self.end = None

    @property
    def done(self):
        return self.state == "done"

    def view(self, say=""):
        c = self.current
        hint = CONFIRM_HINT if self.state == "confirming" else REAL_HINT
        shown = f"{c['desk']}: {c['question']}\n{options_line(c)}" if c else ""
        return {"state": self.state, "say": say, "partial": self.partial, "proposal": self.proposal,
                "ask": shown, "hint": hint, "end": self.end, "receipt": self.receipt}

    def stop(self):
        super().stop()
        self.pending = None

    def listen(self, proposal=None, *, interrupt=False):
        view = super().listen(proposal, interrupt=interrupt)
        if self.state == "answering":
            self.pending = None
        return view

    def begin(self, after=None):

        prefix = ""
        if after is not None:
            rec = self.desk.lookup(after)
            if rec is not None and rec.get("type") == "answer" and rec.get("by") == self.who[0]:
                prefix = f"Your last confirmation was recorded: {rec.get('choice')}, for {rec.get('desk', {}).get('label')}. "
            else:
                prefix = "Your last confirmation was not recorded. "
        return self.next_ask(prefix)

    def next_ask(self, prefix=""):
        self.proposal = self.pending = None
        asks = [a for a in self.desk.asks() if (a["id"], a["revision"]) not in self.skipped]
        if not asks:
            self.current = None
            self.state = "done"
            self.end = "No more asks to review by voice."
            return self.view(prefix + "There are no more asks to review by voice. Anything else is in the portal.")
        self.current = asks[0]
        self.state = "idle"
        return self.view(prefix + intro(self.current))

    def from_the_top(self, ask, prefix):
        self.proposal = self.pending = None
        self.current = ask
        self.state = "idle"
        return self.view(prefix + "Here it is from the beginning. " + intro(ask))

    def interpret(self, transcript):
        words = words_of(transcript)
        phrase = " ".join(words)
        pending, confirming = self.pending, self.state == "confirming"
        self.proposal = self.pending = None
        if len(transcript) >= CLIPPED:
            self.state = "followup"
            return self.view("I may have missed the end of that. Which option? " + options_line(self.current))
        if confirming and phrase == "confirm" and pending is not None:
            return self.commit(pending)
        if phrase in STOP:
            self.state = "idle"
            self.end = "Stopped by voice. Nothing more was recorded."
            return self.view("Stopping the review.")
        if phrase in SKIP:
            self.skipped.add((self.current["id"], self.current["revision"]))
            return self.next_ask("Skipped. ")
        now = next((a for a in self.desk.asks() if a["id"] == self.current["id"]), None)
        if now is None:
            return self.next_ask("That ask was answered elsewhere or closed. ")
        if now["revision"] != self.current["revision"]:
            return self.from_the_top(now, "That question changed. ")
        if phrase in REPEAT:
            if pending is not None:
                return self.readback(pending["label"])
            self.state = "idle"
            return self.view(intro(self.current))
        labels = {label.lower(): label for label, _ in self.current["options"]}
        said = {SOUNDS.get(w, w) for w in words} - FILLER
        chosen = said & set(labels)
        if len(chosen) == 1 and len(said) == 1:
            return self.readback(labels[chosen.pop()])
        if confirming and pending is not None and not chosen and phrase not in NO:
            return self.readback(pending["label"], "I didn't hear Confirm or another option. ")
        self.state = "followup"
        lead = "Which option, then? " if phrase in NO else "I didn't catch one option. "
        return self.view(lead + options_line(self.current) + " Or say repeat, skip or stop.")

    def readback(self, label, prefix=""):
        c = self.current
        text = dict(c["options"])[label]
        self.state = "readback"
        self.pending = {"op": secrets.token_hex(12), "ask": c["id"], "revision": c["revision"], "label": label}
        self.proposal = {"nonce": secrets.token_urlsafe(24), "session": self.session, "ask": c["id"],
                         "revision": c["revision"], "choice": label, "op": self.pending["op"]}
        return self.view(f"{prefix}For {c['desk']}: {c['title']} Proposed answer: {label}. {text} "
                         "Say Confirm to record it, or say another option.")

    def commit(self, pending):
        outcome, rec = self.desk.commit(pending, *self.who)
        if outcome == "recorded":
            if pending["op"] in self.receipts:
                return self.next_ask()
            self.receipts.append(pending["op"])
            self.receipt = {"id": rec["id"], "choice": rec.get("choice"), "desk": self.current["desk"]}
            return self.next_ask(
                f"Recorded on HQ: {pending['label']}, for {self.current['desk']}. It goes to the desk after "
                f"the {self.desk.undo_seconds}-second undo window. Undo it in the portal until then. ")
        if outcome == "changed" and rec is not None:
            return self.from_the_top(rec, "That question changed before it was recorded. Nothing was saved. ")
        if outcome == "changed":
            return self.next_ask("That question changed, so nothing was recorded. It now needs the portal. ")
        if outcome == "gone":
            return self.next_ask("That ask was answered elsewhere or closed, so nothing was recorded. ")
        self.state = "idle"
        if outcome == "unsure":
            self.end = "Saving that answer failed partway. It may be recorded: check it in the portal."
            return self.view("Saving that answer failed partway, so it may be recorded. Please check it in the portal.")
        self.end = "That answer could not be saved. Nothing was recorded. Answer it in the portal."
        return self.view("That answer could not be saved, so nothing was recorded. Please answer it in the portal.")


class App:

    def __init__(self, path, token, *, open_provider=None, desk=None):
        import threading

        self.open_provider = open_provider or (lambda: RelayProvider(path, token))
        self.desk = desk
        self.lock = threading.Lock()
        self.owner = None
        self.review = None

    def request(self, owner, action, body, epoch):
        with self.lock:
            now = time.monotonic()
            review = self.review
            if review and review.state in ("answering", "confirming", "readback", "followup"):
                limit = STREAM_IDLE_SECONDS if review.provider is not None else PROMPT_IDLE_SECONDS
                if now - review.last_seen > limit:
                    review.stop()
                    review.state = "expired"
            if action == "start" and self.desk is not None:
                return self.start_real(owner, body, review, now)
            if action == "start" and not body:
                if owner != self.owner:
                    if review and review.state not in ("idle", "written", "expired"):
                        raise ValueError("Another page is reviewing the practice ask.")
                    self.owner, self.review = owner, Review(self.open_provider)
                elif review.done:
                    review.stop()
                else:
                    review.stop()
                    self.review = Review(self.open_provider)
                self.review.last_seen = now
                return self.review.view()
            if owner != self.owner or review is None:
                raise ValueError("Start a review on this page first.")
            if action == "stop" and not body:
                review.stop()
                return review.view()
            if review.state == "expired":
                raise ValueError(EXPIRED)
            if action in ("prepare", "listen"):
                if len(body) > 1024:
                    raise ValueError("Invalid readback acknowledgement.")
                try:
                    control = json.loads(body)
                except (ValueError, UnicodeError):
                    raise ValueError("Invalid readback acknowledgement.") from None
                if not isinstance(control, dict) or set(control) - {"proposal", "interrupt"}:
                    raise ValueError("Invalid readback acknowledgement.")
                proposal = control.get("proposal")
                interrupt = control.get("interrupt") is True
                if action == "prepare":
                    review.next_turn(proposal, interrupt=interrupt)
                    review.last_seen = now
                    return review.view()
                result = review.listen(proposal, interrupt=interrupt)
                review.epoch = secrets.token_urlsafe(24)
                review.last_seen = now
                return {**result, "epoch": review.epoch}
            if action in ("audio", "send"):
                if epoch is None or epoch != getattr(review, "epoch", None):
                    raise ValueError("Voice frame is from an older listening turn.")
                if len(body) % 2 or (action == "send" and body):
                    raise ValueError("Invalid PCM frame.")
                result = review.exchange(body, action == "send")
                review.last_seen = now
                return result
            raise ValueError("Unknown voice review action.")

    def start_real(self, owner, body, review, now):

        after = None
        if body:
            try:
                control = json.loads(body) if len(body) <= 256 else None
            except (ValueError, UnicodeError):
                control = None
            if (not isinstance(control, dict) or set(control) != {"after"}
                    or not re.fullmatch(r"[0-9a-f]{24}", str(control["after"]))):
                raise ValueError("Invalid voice review start.")
            after = control["after"]
        if owner != self.owner and review and review.state not in ("idle", "written", "expired", "done"):
            raise ValueError("Another page is reviewing your asks.")
        if review is not None:
            review.stop()
        self.owner, self.review = owner, RealReview(self.open_provider, self.desk, owner[:2])
        self.review.last_seen = now
        return self.review.begin(after)


def page(token, real=False):
    if real:
        return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Voice review</title>
<body data-token="{token}" data-mode="real">
<main>
<h1>Voice review</h1>
<p id="ask">Tap Start to hear your first open ask.</p>
<p>Your open choice asks, one at a time. An answer is recorded only after its readback, when you say
“Confirm”. Undo it in the portal before it goes to the desk.</p>
<p id="status" role="status">Tap Start, then allow the microphone.</p>
<p><small id="voice">Voice: looking for an English voice on this device…</small></p>
<p id="prompt"></p>
<p id="partial" aria-label="Live transcript"></p>
<ul id="receipts"></ul>
<button id="start">Start</button>
<button id="send" disabled>Send</button>
<button id="stop" disabled>Stop</button>
<button id="read" hidden>Read aloud</button>
<button id="continue" hidden>Continue</button>
<button id="interrupt" hidden>Correct answer</button>
</main>
<script src="/voice-review.js" defer></script>
</body></html>"""
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Practice voice review</title>
<body data-token="{token}">
<main>
<h1>Practice voice review</h1>
<p id="ask">{ASK.text}</p>
<p>This uses a synthetic ask. Nothing is sent to your real queue.</p>
<p id="status" role="status">Tap Start to read the ask and grant microphone access.</p>
<p><small id="voice">Voice: looking for an English voice on this device…</small></p>
<p id="prompt"></p>
<p id="partial" aria-label="Live transcript"></p>
<button id="start">Start</button>
<button id="send" disabled>Send</button>
<button id="stop" disabled>Stop</button>
<button id="read" hidden>Read aloud</button>
<button id="continue" hidden>Continue</button>
<button id="interrupt" hidden>Correct answer</button>
</main>
<script src="/voice-review.js" defer></script>
</body></html>"""
