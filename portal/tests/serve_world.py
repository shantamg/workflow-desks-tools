# Review source
'serve world'
import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import portal  # noqa: E402
import flow_world  # noqa: E402

OWNER = "user2@example.invalid"
DEVICE = "192.0.2.2"


def config(port):
    return {"viewers": [OWNER], "viewer_ips": [DEVICE], "origin": f"http://127.0.0.1:{port}", "machine": "hub-node"}


def local_handler(root):

    lock = threading.Lock()

    class LocalOwner(portal.Handler):
        def parse_request(self):
            ok = super().parse_request()
            if ok:
                for key, value in (("Tailscale-User-Login", OWNER), ("X-Forwarded-For", DEVICE)):
                    del self.headers[key]
                    self.headers[key] = value
            return ok

        def do_GET(self):
            if self.path.split("?", 1)[0] == "/__world/refresh":
                with lock:
                    flow_world.build(root, int(time.time() * 1000))
                return self._send(200, "ok\n")
            return super().do_GET()

    return LocalOwner


def serve(root, port):

    world = flow_world.build(root, int(time.time() * 1000))
    server = portal.LocalHTTPServer(("127.0.0.1", port), local_handler(root))
    port = server.server_address[1]
    portal.Handler.portal = portal.Portal(portal.Config(config(port), world["hq"], world["state"]))
    return server, world


def main(argv=None):
    ap = argparse.ArgumentParser(description="the portal on the invented Flow world, for a local browser")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dir", help="where to write the world (default: a new temporary folder)")
    args = ap.parse_args(argv)
    root = args.dir or tempfile.mkdtemp(prefix="flow-world-")
    server, _ = serve(root, args.port)
    print(f"serving the invented world in {root} at http://127.0.0.1:{server.server_address[1]}/flow", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        portal.Handler.portal.watcher.stop()
        portal.Handler.portal.flow_watcher.stop()
        server.server_close()


if __name__ == "__main__":
    main()
