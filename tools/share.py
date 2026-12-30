"""Local OpenCode snapshot manager. The public listener serves exact read-only paths."""

import argparse
import hashlib
import html
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(os.environ["XDG_RUNTIME_DIR"]) / "opencode-share"
UNIT = "opencode-share.service"
ESC = html.escape
MD = (
    MarkdownIt("commonmark", {"html": False, "maxNesting": 24})
    .enable("table")
    .disable("image")
)
MD.validateLink = lambda url: url.startswith(("https://", "http://"))
CSS = Path(__file__).with_name("share.css").read_text()
MAX = 2_000_000


def redact(s):
    s = re.sub(r"(?is)<(?:think|reasoning)>.*?(?:</(?:think|reasoning)>|\Z)", "", s)
    s = re.sub(
        r"(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)",
        "[private key removed]",
        s,
    )
    s = re.sub(
        r"(?i)\b(?:bearer\s+|gh[pousr]_|github_pat_|sk-|AKIA|ses_|xox[baprs]-)[\w.+/=-]{8,}",
        "[redacted]",
        s,
    )
    s = re.sub(
        r"""(?i)\b(?:password|passwd|api[_-]?key|secret|token|authorization|cookie)["']?\s*[:=]\s*[^\n]+""",
        "[redacted]",
        s,
    )
    s = re.sub(
        r"https?://[^\s/]*(?:\.ts\.net:10000|127\.0\.0\.1:\d+|localhost:\d+)/\S+",
        "[private link]",
        s,
    )
    s = re.sub(
        r"(?i)https?://\S*(?:@|\?[^ \n]*(?:signature|credential|access_token|key)=)\S*",
        "[private link]",
        s,
    )
    return re.sub(r"/(?:home|Users)/[^/\s]+", "~", s)


def transcript(messages):
    rows = []
    waiting = False
    for m in messages:
        if m["type"] in ("synthetic", "compaction", "idle"):
            waiting = False
        if m["type"] == "user":
            waiting = False
            text = m.get("text", "")
            if re.match(
                r"^(?:/(?:share|shares|unshare)\b|\[Local snapshot command\])",
                text.strip(),
            ):
                continue
            waiting = True
            role = "You"
        elif waiting and m["type"] == "assistant" and m.get("finish") == "stop":
            waiting = False
            text = "\n\n".join(
                c["text"] for c in m["content"] if c.get("type") == "text"
            )
            if (
                m.get("agent") in ("compaction", "summary", "title")
                or re.search(
                    r"(?im)^\W*(?:objective|work done so far|context summary|what.s left / next steps):",
                    text,
                )
                or "/review/" in text
                or "OPENCODE_SESSION_ID" in text
            ):
                continue
            role = "Assistant"
        else:
            continue
        if text.strip():
            rows.append((role, redact(text)))
    if (
        not any(role == "Assistant" for role, _ in rows)
        or sum(len(t.encode()) for _, t in rows) > MAX
    ):
        raise ValueError("No visible replies or transcript over 2 MB.")
    return [f"<article><b>{role}</b>{MD.render(text)}</article>" for role, text in rows]


def stamp(epoch):
    return datetime.fromtimestamp(epoch, UTC).strftime("%d %b %Y · %H:%M UTC")


def page(title, content):
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f"<title>{ESC(title)}</title><style>{CSS}</style><main><h1>{ESC(title)}</h1>"
        f"{content}</main></html>"
    )


def duration(value):
    match = re.fullmatch(r"([1-9][0-9]{0,3})(m|h)", value)
    if match:
        secs = int(match[1]) * (60 if match[2] == "m" else 3600)
        if secs <= 86400:
            return secs
    raise argparse.ArgumentTypeError("Use 1m to 1440m or 1h to 24h.")


def store(path, data):
    tmp = ROOT / (secrets.token_hex(16) + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def records(kind):
    for path in ROOT.glob(f"*.{kind}"):
        try:
            item = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        if item["expires"] <= time.time():
            path.unlink(missing_ok=True)
        else:
            yield path, item


def new_share(draft, selected):
    rows = [row for i, row in enumerate(draft["rows"]) if str(i) in selected]
    if not rows:
        raise ValueError("Select at least one message.")
    expires = time.time() + draft["ttl"]
    return {
        "session": draft["session"],
        "expires": expires,
        "token": secrets.token_urlsafe(32),
        "body": page(
            "Shared conversation",
            f"<aside>Read only · Expires {stamp(expires)}</aside>" + "".join(rows),
        ),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "Snapshot"
    sys_version = ""

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def reply(self, code=404, body="Unavailable"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow, nosnippet, noarchive")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        forms = "'none'" if self.server.public else "'self'"
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            f"frame-ancestors 'none'; base-uri 'none'; form-action {forms}",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        if self.server.public:
            if re.fullmatch(r"/[A-Za-z0-9_-]{43}", self.path):
                for _, item in records("live"):
                    if secrets.compare_digest(self.path[1:], item["token"]):
                        return self.reply(200, item["body"])
            return self.reply()
        self.review()

    do_HEAD = do_GET

    def do_POST(self):
        if self.server.public:
            return self.reply(405)
        with self.server.publish_lock:
            self.review()

    def review(self):
        origin = self.server.origin
        if self.headers.get("Host") != urlsplit(origin).netloc or not re.fullmatch(
            r"/review/[A-Za-z0-9_-]{43}", self.path
        ):
            return self.reply()
        for path, draft in records("draft"):
            if secrets.compare_digest(path.stem, self.path.split("/")[-1]):
                break
        else:
            return self.reply()
        if self.command != "POST":
            cards = "".join(
                f'<section><label><input type="checkbox" name="row" value="{i}" checked> Include</label>{r}</section>'
                for i, r in enumerate(draft["rows"])
            )
            return self.reply(
                200,
                page(
                    "Review before sharing",
                    f"<aside>Private preview · expires {stamp(draft['expires'])}</aside>"
                    "<p>Anyone with the link can read and copy selected messages. Check for private details. "
                    "Automatic masking may miss secrets. Uncheck messages to omit them.</p>"
                    f'<form method="post"><input type="hidden" name="nonce" value="{draft["nonce"]}">'
                    f'{cards}<footer><button type="submit">Publish for {draft["ttl"] // 60} minutes</button></footer></form>',
                ),
            )
        length = self.headers.get("Content-Length", "")
        if (
            self.headers.get("Origin") != origin
            or not re.fullmatch("[0-9]{1,5}", length)
            or self.headers.get_content_type() != "application/x-www-form-urlencoded"
        ):
            return self.reply(403)
        fields = parse_qs(self.rfile.read(int(length)).decode("ascii", "replace"))
        if fields.get("nonce") != [draft["nonce"]]:
            return self.reply(403)
        try:
            item = new_share(draft, set(fields.get("row", [])))
            prefix = self.server.tunnel.start()
            if draft["expires"] <= time.time():
                return self.reply()
        except (ValueError, RuntimeError, subprocess.SubprocessError, OSError):
            return self.reply(
                503,
                "Nothing published. Check your selection and Tailscale Funnel on port 10000, then retry.",
            )
        share_id = secrets.token_hex(6)
        store(ROOT / (share_id + ".live"), item)
        path.unlink(missing_ok=True)
        link = ESC(prefix + "/" + item["token"])
        self.reply(
            200,
            page(
                "Your read-only link",
                f'<p><a href="{link}">{link}</a></p><aside>Expires {stamp(item["expires"])}</aside>'
                f"<p>Revoke in OpenCode with <code>/unshare {share_id}</code>.</p>",
            ),
        )


class Tunnel:
    proc = None

    def __init__(self, target):
        self.target = target

    def start(self):
        if self.proc and self.proc.poll() is None:
            return self.prefix
        current = (
            json.loads(
                subprocess.check_output(
                    ["tailscale", "serve", "status", "--json"], timeout=5
                )
            )
            or {}
        )
        for entry in [current, *(current.get("Foreground") or {}).values()]:
            if "10000" in (entry.get("TCP") or {}) or any(
                k.endswith(":10000") for k in (entry.get("Web") or {})
            ):
                raise RuntimeError("Port 10000 is already in use.")
        host = json.loads(
            subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
        )["Self"]["DNSName"].rstrip(".")
        if not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", host):
            raise RuntimeError("Unexpected tailnet name.")
        self.prefix = "https://" + host + ":10000"
        self.proc = subprocess.Popen(
            ["tailscale", "funnel", "--https=10000", self.target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(20):
                time.sleep(0.25)
                if self.proc.poll() is not None:
                    break
                status = json.loads(
                    subprocess.check_output(
                        ["tailscale", "funnel", "status", "--json"], timeout=3
                    )
                )
                key = host + ":10000"
                for entry in (status.get("Foreground") or {}).values():
                    if (entry.get("AllowFunnel") or {}).get(key) and entry.get(
                        "Web", {}
                    ).get(key, {}).get("Handlers", {}).get("/", {}).get(
                        "Proxy"
                    ) == self.target:
                        return self.prefix
            raise RuntimeError("Funnel unavailable.")
        except Exception:
            self.stop()
            raise

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)


def listener(public):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.public = public
    srv.origin = f"http://127.0.0.1:{srv.server_port}"
    return srv


def serve():
    public, review = listener(True), listener(False)
    review.tunnel = Tunnel(public.origin)
    review.publish_lock = threading.Lock()
    for srv in (public, review):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    store(ROOT / "control", {"pid": os.getpid(), "url": review.origin})
    try:
        while True:
            with review.publish_lock:
                live = list(records("live"))
                drafts = list(records("draft"))
                if live:
                    review.tunnel.start()
                else:
                    review.tunnel.stop()
                    if not drafts:
                        return
            time.sleep(2)
    finally:
        review.tunnel.stop()


def ensure_service():
    for i in range(40):
        if i in (0, 20):
            subprocess.run(
                [
                    "systemd-run",
                    "--user",
                    "--collect",
                    "--quiet",
                    "--unit=" + UNIT,
                    "--property=UMask=0077",
                    "--property=NoNewPrivileges=yes",
                    "--property=KillMode=control-group",
                    "--working-directory=" + str(ROOT),
                    os.environ["SHARE_BIN"],
                    "serve",
                ],
                check=False,
                stderr=subprocess.DEVNULL,
            )
        try:
            ctl = json.loads((ROOT / "control").read_text())
            with socket.create_connection(
                ("127.0.0.1", urlsplit(ctl["url"]).port), timeout=0.5
            ):
                return ctl["url"]
        except (OSError, ValueError):
            time.sleep(0.1)
    raise RuntimeError(
        "Cannot start the viewer. Check journalctl --user -u opencode-share."
    )


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, exist_ok=True)
    if (
        ROOT.is_symlink()
        or ROOT.stat().st_mode & 0o077
        or ROOT.stat().st_uid != os.getuid()
    ):
        raise RuntimeError("Unsafe runtime directory")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("preview").add_argument(
        "duration", type=duration, nargs="?", default="24h"
    )
    sub.add_parser("list")
    sub.add_parser("revoke").add_argument("id", nargs="?")
    sub.add_parser("serve")
    args = parser.parse_args()
    if args.action == "serve":
        return serve()
    active = sorted(records("live"), key=lambda pair: pair[1]["expires"])
    if args.action == "list":
        for path, item in active:
            print(path.stem, "expires", stamp(item["expires"]))
        if not active:
            print("No active shares.")
        return
    sid = os.environ.get("OPENCODE_SESSION_ID", "")
    owner = hashlib.sha256(sid.encode()).hexdigest()
    if args.action == "revoke":
        targets = [
            p
            for p, r in active
            if (p.stem == args.id if args.id else sid and r["session"] == owner)
        ]
        for p in targets:
            p.unlink(missing_ok=True)
        print(f"Revoked {len(targets)} link(s).")
        return
    if not re.fullmatch(r"ses_[A-Za-z0-9_-]+", sid):
        raise RuntimeError("Run from the current OpenCode session.")
    raw = subprocess.check_output(["opencode", "session", "export", sid], timeout=45)
    data = json.loads(raw)
    if data["info"]["id"] != sid:
        raise RuntimeError("Unexpected session.")
    key = secrets.token_urlsafe(32)
    store(
        ROOT / (key + ".draft"),
        {
            "rows": transcript(data["messages"]),
            "ttl": args.duration,
            "session": owner,
            "nonce": secrets.token_urlsafe(32),
            "expires": time.time() + 600,
        },
    )
    print(
        "Private preview on this PC (10 minutes). Review and click Publish to get a public link."
    )
    print(ensure_service() + "/review/" + key)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
