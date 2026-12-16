# Review source
'voice relay'
import argparse
import hmac
import json
import os
from pathlib import Path
import select
import socket
import socketserver
import stat
import time

MODEL = "assemblyai-stt-3-7-realtime-agent"
UPSTREAM = ("wss://streaming.assemblyai.com:443/v3/ws?"
            f"sample_rate=16000&encoding=pcm_s16le&speech_model={MODEL}")
MAX_AUDIO = 16000
PEER_TIMEOUT = 6
MISSING = "Voice relay credential is not installed."
VENDOR_KEY = "assemblyai-voice-review.key"


PORTAL_TOKEN = "portal-voice-relay.token"


def credential(env):
    path = env.get("CREDENTIALS_DIRECTORY")
    try:
        if path:
            with (Path(path) / VENDOR_KEY).open() as src:
                key = src.read(1024).strip()
            if key and key.isascii() and key.isalnum():
                return key
    except (OSError, UnicodeError):
        pass
    raise ValueError(MISSING)


def portal_token(env):

    path = env.get("CREDENTIALS_DIRECTORY")
    try:
        raw = (Path(path) / PORTAL_TOKEN).read_bytes() if path else b""
    except OSError:
        return None
    return raw.hex() if len(raw) == 32 else None


def open_vendor(key):
    import websocket


    return websocket.create_connection(
        UPSTREAM, header={"Authorization": key}, timeout=4, redirect_limit=0,
        http_no_proxy=["streaming.assemblyai.com"])


def read_vendor_event(vendor):
    row = json.loads(vendor.recv())
    if not isinstance(row, dict) or "error" in row or row.get("type") in ("Error", "Termination"):
        raise ValueError
    return row


class Relay(socketserver.BaseRequestHandler):
    def authorized(self):

        token = self.server.token
        try:
            hello = self.request.recv(MAX_AUDIO + 2)
        except OSError:
            return False
        return bool(token) and hmac.compare_digest(hello, b"S" + token.encode())

    def handle(self):
        peer = self.request
        peer.settimeout(PEER_TIMEOUT)
        if not self.authorized():
            return
        vendor = None
        try:
            if not self.server.key:
                return self.reply(error=MISSING)
            vendor = self.server.open_vendor(self.server.key)
            if read_vendor_event(vendor).get("type") != "Begin":
                raise ValueError
            self.reply()
            end = time.monotonic() + 180
            while time.monotonic() < end:
                packet = peer.recv(MAX_AUDIO + 2)
                if not packet:
                    break
                if packet == b"E":
                    vendor.send('{"type":"ForceEndpoint"}')
                elif packet[:1] == b"A" and len(packet) <= MAX_AUDIO + 1 and len(packet) % 2:
                    if packet[1:]:
                        vendor.send_binary(packet[1:])
                else:
                    break
                events = []
                for _ in range(32):
                    if not vendor.sock.pending() and not select.select([vendor.sock], [], [], 0)[0]:
                        break
                    row = read_vendor_event(vendor)
                    if row.get("type") == "Turn" and isinstance(row.get("transcript"), str):
                        events.append({"text": row["transcript"][:512], "final": row.get("end_of_turn") is True})
                self.reply(events)
        except Exception:

            try:
                self.reply(error="Voice relay disconnected.")
            except OSError:
                pass
        finally:
            if vendor is not None:
                try:
                    vendor.send('{"type":"Terminate"}')
                except Exception:
                    pass
                vendor.shutdown()

    def reply(self, events=(), error=None):
        raw = json.dumps({"events": events, "error": error}, ensure_ascii=False).encode()
        self.request.sendall(raw)


class Listener(socketserver.UnixStreamServer):
    socket_type = socket.SOCK_SEQPACKET


def make_listener(path, key=None, connect=open_vendor, *, token=None):
    old = os.umask(0o177)
    try:
        server = Listener(str(path), Relay)
    finally:
        os.umask(old)
    server.key = key
    server.token = token
    server.open_vendor = connect
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--socket", required=True, type=Path)
    args = parser.parse_args()
    try:
        key = credential(os.environ)
    except ValueError:
        key = None
    token = portal_token(os.environ)

    with make_listener(args.socket, key, token=token) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
