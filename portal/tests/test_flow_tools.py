# Review source
'test flow tools'
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import portal  # noqa: E402

TOOLING = "hub-node:/opt/demo/desks/tooling"


class ServeWorld(unittest.TestCase):


    def test_a_local_request_passes_the_owner_check_only_through_the_helper(self):
        import http.client
        import serve_world
        with tempfile.TemporaryDirectory() as tmp:
            server, world = serve_world.serve(tmp, 0)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
            try:
                port = server.server_address[1]

                def get(path, headers=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request("GET", path, headers=headers or {})
                    resp = conn.getresponse()
                    body = resp.read().decode()
                    conn.close()
                    return resp.status, body
                status, page = get("/flow")
                self.assertEqual(status, 200)
                self.assertIn("Tooling / tooling", page)

                self.assertEqual(get("/flow", {"Tailscale-User-Login": "user8@example.invalid"})[0], 200)
                self.assertEqual(get("/__world/refresh")[0], 200)
                self.assertEqual(get(f"/flow?item={TOOLING}%5Egate&frag=1")[0], 200)
            finally:
                portal.Handler.portal.watcher.stop()
                portal.Handler.portal.flow_watcher.stop()
                server.shutdown()
                server.server_close()

        self.assertFalse(hasattr(portal.Handler, "parse_request") and "LocalOwner" in portal.Handler.__name__)
        self.assertNotIn("__world", Path(portal.__file__).read_text())


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ShotsScript(unittest.TestCase):
    def test_the_screenshot_script_parses(self):
        p = subprocess.run(["node", "--check", str(HERE / "flow_shots.js")], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_it_finds_the_tooling_desk_by_the_id_the_page_gives_it(self):
        text = (HERE / "flow_shots.js").read_text()
        self.assertIn("'d:" + TOOLING + "'", text)
        self.assertIn("slice(0, 12)", text)
        self.assertEqual(len(portal.flow.dom_id("d:" + TOOLING)), 13)


if __name__ == "__main__":
    unittest.main()
