'fakeapi'
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT, OUT = int(sys.argv[1]), Path(sys.argv[2])
GATE = sys.argv[3:4] == ["gate"]
OUT.mkdir(parents=True, exist_ok=True)
state = {"n": 0, "tool_sent": False}


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def reply(tool):
    msg = {"id": "msg_fake", "type": "message", "role": "assistant", "model": "fake", "content": [],
           "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
    if tool:
        block = {"type": "tool_use", "id": "toolu_fake1", "name": "Bash", "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": "npm test", "description": "run tests"})}
        stop = "tool_use"
    else:
        block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "ok"}, "end_turn"
    return sse([
        {"type": "message_start", "message": msg},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ])


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        state["n"] += 1
        name = self.path.strip("/").split("?")[0].replace("/", "_")
        (OUT / f"{state['n']:03d}-{name}.json").write_bytes(body)
        if self.path.startswith("/v1/messages") and "count_tokens" not in self.path:
            data = json.loads(body or b"{}")
            tool = GATE and data.get("tools") and not state["tool_sent"]
            if tool:
                state["tool_sent"] = True
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            self.wfile.write(reply(tool))
            return
        if "count_tokens" in self.path:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"input_tokens": 1}')
            return
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error": {"message": "fake endpoint: request recorded", "type": "invalid_request_error"}}')


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
