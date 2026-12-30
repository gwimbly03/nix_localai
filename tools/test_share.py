"""Exercise the snapshot boundary without connecting to a public relay."""

import http.client
import io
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

    def test_instruction_inside_tool_turn(self):
        user = {"type": "user", "text": "question", "id": "q"}
        tool = {
            "type": "assistant",
            "finish": "tool-calls",
            "content": [{"type": "text", "text": "hidden"}],
        }
        instruction = {
            "type": "synthetic",
            "metadata": {"instruction": True},
            "text": "hidden",
        }
        reply = {
            "id": "a",
            "type": "assistant",
            "finish": "stop",
            "content": [
                {"type": "reasoning", "text": "hidden"},
                {"type": "text", "text": "answer"},
            ],
        }
        messages = [
            user,
            tool,
            instruction,
            tool,
            reply,
            {"type": "idle"},
            {"type": "user", "text": "[Local snapshot command] hidden"},
            reply,
        ]
        rows = share.transcript(messages, indexed=True)
        self.assertEqual(list(rows), ["q", "a"])
        self.assertIn("answer", rows["a"])
        self.assertNotIn("hidden", "".join(rows.values()))
        with self.assertRaisesRegex(ValueError, "No completed"):
            share.transcript([user, tool, instruction])
        with self.assertRaisesRegex(ValueError, "No completed"):
            share.transcript(
                [
                    user,
                    {"type": "synthetic", "metadata": {"jobID": "background"}},
                    reply,
                ]
            )
        with (
            patch.object(share, "MAX", 5),
            self.assertRaisesRegex(ValueError, "byte limit"),
        ):
            share.transcript(messages)

    def test_follow_and_update(self):
        sid = "ses_example1234"
        owner = share.owner_id(sid)
        baseline = {"a": "first", "b": "private-row-marker", "c": "while reviewing"}
        draft = {
            "rows": ["first", "private-row-marker"],
            "ids": ["a", "b"],
            "ttl": 3600,
            "expires": time.time() + 60,
            "session": owner,
            "sid": sid,
            "follow": True,
        }
        with patch.object(share, "export", return_value=baseline):
            ident, live = share.publish(draft, {"0"}, True)
        path = share.ROOT / (ident + ".live")
        url = "/" + live["token"]
        share.refresh(path, live, baseline | {"d": "new question", "e": "new reply"})
        updated = share.target(ident, owner)
        self.assertIn("new reply", updated["body"])
        self.assertIn("new question", updated["body"])
        self.assertNotIn("private-row-marker", updated["body"])
        self.assertNotIn("while reviewing", updated["body"])
        self.assertIn('http-equiv="refresh"', updated["body"])
        self.assertEqual(self.request(self.public, url)[0], 200)
        with self.assertRaises(ValueError):
            share.target(ident, "other-session")
        edit = draft | {"update": ident, "revision": live["revision"]}
        ident2, frozen = share.publish(edit, {"1"}, False)
        self.assertEqual(ident, ident2)
        self.assertEqual(live["expires"], frozen["expires"])
        self.assertEqual(live["token"], frozen["token"])
        self.assertNotIn("sid", frozen)
        self.assertNotIn('http-equiv="refresh"', frozen["body"])
        self.assertIn("private-row-marker", self.request(self.public, url)[1])
        share.refresh(path, live, baseline | {"f": "stale refresh"})
        self.assertEqual(share.target(ident, owner), frozen)
        with self.assertRaises(ValueError):
            share.publish(edit, {"0"}, False)
        path.unlink()
        with self.assertRaises(ValueError):
            share.refresh(path, live, baseline | {"f": "late"})
        with self.assertRaises(ValueError):
            share.publish(edit, {"0"}, False)
        self.assertFalse(path.exists())

    def test_live_confirmation(self):
        key = share.secrets.token_urlsafe(32)
        path = "/review/" + key
        draft = {
            "rows": ["ok"],
            "ids": ["m"],
            "session": "test",
            "ttl": 60,
            "nonce": "n",
            "expires": time.time() + 60,
            "follow": True,
            "sid": "ses_test",
        }
        share.store(share.ROOT / (key + ".draft"), draft)
        self.assertIn("future prompts", self.request(self.private, path)[1])
        form = {"row": "0", "nonce": "n"}
        self.assertEqual(self.request(self.private, path, "POST", form)[0], 400)
        with patch.object(share, "export", return_value={"m": "ok"}):
            self.assertEqual(
                self.request(self.private, path, "POST", form | {"follow": "yes"})[0],
                200,
            )
        self.assertEqual(len(list(share.records("live"))), 1)

    def test_update_http(self):
        token = self.publish("owner")
        path, item = next(share.records("live"))
        draft = {
            "rows": ["replacement"],
            "ids": ["a"],
            "session": "owner",
            "nonce": "n",
            "expires": time.time() + 60,
            "update": path.stem,
            "revision": item["revision"],
            "checked": [],
        }
        key = share.secrets.token_urlsafe(32)
        share.store(share.ROOT / (key + ".draft"), draft)
        url = "/review/" + key
        status, preview = self.request(self.private, url)
        self.assertEqual(status, 200)
        self.assertNotIn('value="0" checked', preview)
        status, body = self.request(
            self.private, url, "POST", {"row": "0", "nonce": "n"}
        )
        self.assertEqual(status, 200)
        self.assertIn(token, body)
        self.assertIn("replacement", self.request(self.public, token)[1])
        self.assertEqual(item["expires"], share.target(path.stem, "owner")["expires"])

    def test_reserved_link_and_design(self):
        rows = share.transcript(
            [
                {"type": "user", "text": "test question"},
                {
                    "type": "assistant",
                    "finish": "stop",
                    "content": [{"type": "text", "text": "final answer"}],
                },
            ]
        )
        token = share.secrets.token_urlsafe(32)
        draft = {
            "rows": rows,
            "reserved": token,
            "session": "test",
            "ttl": 60,
            "nonce": "ok",
            "expires": time.time() + 60,
        }
        key = share.secrets.token_urlsafe(32)
        share.store(share.ROOT / (key + ".draft"), draft)
        url = "/" + token
        self.assertEqual(self.request(self.public, url)[0], 404)
        fields = {"row": "0", "nonce": "ok", "title": "<topic>"}
        status, html = self.request(self.private, "/review/" + key, "POST", fields)
        self.assertEqual(status, 200)
        self.assertIn(url, html)
        code, body = self.request(self.public, url)
        self.assertEqual(code, 200)
        self.assertIn("&lt;topic&gt;", body)
        self.assertIn('class="question"', body)
        self.assertNotIn("final answer", body)
        all_rows = share.render_body(rows, time.time() + 60, False)
        self.assertIn("<b>QWEN</b>", all_rows)
        self.assertIn('id="latest"', all_rows)

    def test_share_list_alias(self):
        with (
            patch.dict(share.os.environ, {"OPENCODE_SESSION_ID": "ses_here"}),
            patch.object(
                share, "export", side_effect=AssertionError("unexpected export")
            ),
            patch.object(share, "tailnet_host", return_value="test.example"),
        ):

            def listing(*args):
                with (
                    patch.object(sys, "argv", ["helper", *args]),
                    patch("sys.stdout", new_callable=io.StringIO) as out,
                ):
                    share.main()
                    return out.getvalue()

            self.assertEqual(listing("preview", "list"), "No active shares.\n")
            own = self.publish(share.owner_id("ses_here"))
            other = self.publish(share.owner_id("ses_elsewhere"))
            result = listing("preview", "list")
            self.assertEqual(result, listing("list"))
            for path, _ in share.records("live"):
                self.assertIn(path.stem, result)
            self.assertIn(own, result)
            self.assertNotIn(other, result)
            self.assertFalse(list(share.records("draft")))

    def test_direct_commands(self):
        def command(*args):
            with (
                patch.object(sys, "argv", ["helper", "share", *args]),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                share.main()
                return out.getvalue()

        with (
            patch.dict(share.os.environ, {"OPENCODE_SESSION_ID": "ses_here"}),
            patch.object(
                share, "export", return_value={"q": "question", "a": "answer"}
            ),
            patch.object(share, "ensure_service", return_value=self.private.origin),
            patch.object(share, "tailnet_host", return_value="example.invalid"),
        ):
            self.assertIn("No active shares", command("list"))
            self.assertIn("/review/", command("preview"))
            self.assertFalse(list(share.records("live")))
            for args in [(), ("live", "1h")]:
                result = command(*args)
                self.assertNotIn("/review/", result)
                url = re.search(r":10000(/[A-Za-z0-9_-]{43})", result)[1]
                status, body = self.request(self.public, url)
                self.assertEqual(status, 200)
                self.assertIn("answer", body)
                self.assertEqual('http-equiv="refresh"' in body, bool(args))
                self.assertIn(url, command("list"))
            self.assertEqual(len(list(share.records("live"))), 2)
            self.assertEqual(len(list(share.records("draft"))), 1)

    def test_duration(self):
        self.assertEqual(share.duration("1h"), 3600)
        self.assertEqual(share.duration("24h"), 86400)
        for arg in ("25h", "0m", "-1h", "1h;ls", "1d"):
            with self.assertRaises(share.argparse.ArgumentTypeError):
                share.duration(arg)


if __name__ == "__main__":
    unittest.main()
