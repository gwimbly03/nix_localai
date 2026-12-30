"""Exercise the snapshot boundary without connecting to a public relay."""

import http.client
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import share


class MockTunnel:
    def start(self):
        return "https://example.invalid:10000"


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(share, "ROOT", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.public = share.listener(True)
        self.private = share.listener(False)
        self.private.publish_lock = threading.Lock()
        self.private.tunnel = MockTunnel()
        for srv in (self.public, self.private):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)

    def request(self, srv, path, method="GET", fields=None, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=4)
        headers = {
            "Origin": origin or srv.origin,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        conn.request(method, path, urllib.parse.urlencode(fields or {}), headers)
        res = conn.getresponse()
        body = res.read().decode()
        conn.close()
        return res.status, body

    def publish(self, owner):
        key = share.secrets.token_urlsafe(32)
        draft = {
            "rows": ["visible", "excluded"],
            "session": owner,
            "ttl": 3600,
            "nonce": "test",
            "expires": time.time() + 600,
        }
        share.store(share.ROOT / (key + ".draft"), draft)
        path = "/review/" + key
        self.assertEqual(self.request(self.public, path)[0], 404)
        self.assertEqual(self.request(self.private, path)[0], 200)
        form = {"row": "0", "nonce": "test"}
        self.assertEqual(
            self.request(self.private, path, "POST", form, "https://example.invalid")[
                0
            ],
            403,
        )
        self.assertEqual(self.request(self.private, path, "POST", {"row": "0"})[0], 403)
        code, body = self.request(self.private, path, "POST", form)
        self.assertEqual(code, 200)
        self.assertEqual(self.request(self.private, path, "POST", form)[0], 404)
        return re.search(r":10000(/[A-Za-z0-9_-]{43})", body)[1]

    def test_scope_and_expiration(self):
        a = self.publish("first")
        b = self.publish("second")
        self.assertNotEqual(a, b)
        for path in ["/", "/api", "/../", a + "?other", a + "/"]:
            self.assertEqual(self.request(self.public, path)[0], 404)
        self.assertEqual(self.request(self.public, a, "POST")[0], 405)
        status, body = self.request(self.public, a)
        self.assertEqual(status, 200)
        self.assertIn("visible", body)
        self.assertNotIn("excluded", body)
        for path, item in list(share.records("live")):
            if item["session"] == "first":
                with patch.object(sys, "argv", ["helper", "revoke", path.stem]):
                    share.main()
        self.assertEqual(self.request(self.public, a)[0], 404)
        self.assertEqual(self.request(self.public, b)[0], 200)
        with patch("time.time", return_value=time.time() + 4000):
            self.assertEqual(self.request(self.public, b)[0], 404)
        self.assertFalse(list(share.records("live")))

    def test_redaction(self):
        def user(t):
            return {"type": "user", "text": t}

        def reply(t):
            return {
                "type": "assistant",
                "finish": "stop",
                "content": [
                    {"type": "reasoning", "text": "hidden"},
                    {"type": "text", "text": t},
                ],
            }

        out = share.transcript(
            [
                user("token=hidden"),
                reply("hi <script>alert(1)</script> ![img](https://example.invalid/x)"),
                {"type": "synthetic"},
                reply("hidden"),
                user("hi"),
                reply("**Objective:** hidden"),
                user("[Local snapshot command] hidden"),
                reply("hidden"),
            ]
        )
        self.assertEqual(len(out), 3)
        self.assertNotRegex("".join(out), r"hidden|<script|<img")

    def test_duration(self):
        self.assertEqual(share.duration("1h"), 3600)
        self.assertEqual(share.duration("24h"), 86400)
        for arg in ("25h", "0m", "-1h", "1h;ls", "1d"):
            with self.assertRaises(share.argparse.ArgumentTypeError):
                share.duration(arg)


if __name__ == "__main__":
    unittest.main()
