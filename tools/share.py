"""Local OpenCode snapshot manager. The public listener serves exact read-only paths."""

import argparse
import fcntl
import hashlib
import html
import http.client
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(os.environ["XDG_RUNTIME_DIR"]) / "opencode-share"
UNIT = "opencode-share.service"
VIEWER_VERSION = 5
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


def transcript(messages, *, indexed=False):
    rows = []
    waiting = False
    for m in messages:
        # OpenCode can inject instructions between tool calls in the same turn.
        # Ignore the instruction itself without dropping the pending final answer.
        if m["type"] == "synthetic" and "instruction" in (m.get("metadata") or {}):
            continue
        if m["type"] in ("synthetic", "compaction", "idle"):
            waiting = False
        if m["type"] == "user":
            waiting = False
            text = m.get("text", "")
            if re.match(
                r"^(?:/(?:share|shares|unshare|update)\b|\[Local snapshot command\])",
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
            rows.append((m.get("id"), role, redact(text)))
    if not any(role == "Assistant" for _, role, _ in rows):
        raise ValueError(
            "No completed, shareable assistant reply found in this session."
        )
    size = sum(len(t.encode()) for _, _, t in rows)
    if size > MAX:
        raise ValueError(
            f"Visible transcript is {size:,} bytes, exceeding the {MAX:,}-byte limit."
        )
    rendered = [
        f'<article class="{"question" if role == "You" else "answer"}"><b>{"YOU" if role == "You" else "QWEN"}</b>{MD.render(text)}</article>'
        for _, role, text in rows
    ]
    if indexed:
        ids = [key for key, _, _ in rows]
        if not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(
            ids
        ):
            raise ValueError("Missing or duplicate OpenCode IDs.")
        return dict(zip(ids, rendered, strict=True))
    return rendered


def stamp(epoch):
    return datetime.fromtimestamp(epoch, UTC).strftime("%d %b %Y · %H:%M UTC")


def page(title, content, live=False, kicker="OpenCode · Private controls"):
    refresh = '<meta http-equiv="refresh" content="12">' if live else ""
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{refresh}<title>{ESC(title)}</title><style>{CSS}</style><main><b>{ESC(kicker)}</b><h1>{ESC(title)}</h1>"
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


@contextmanager
def locked():
    # Coordinate the CLI, publisher and refresh worker across processes.
    with (ROOT / "writes.lock").open("a") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def export(sid):
    raw = subprocess.check_output(
        ["opencode", "session", "export", sid],
        timeout=30,
        stderr=subprocess.DEVNULL,
    )
    filtered = subprocess.check_output(
        [os.environ["SHARE_FILTER"], sid], input=raw, timeout=30,
        stderr=subprocess.DEVNULL,
    )
    return transcript(json.loads(filtered), indexed=True)


def owner_id(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def target(share_id, owner):
    if not re.fullmatch("[a-f0-9]{12}", share_id):
        raise ValueError("Expected a 12-character share ID.")
    path = ROOT / (share_id + ".live")
    try:
        item = json.loads(path.read_text())
    except FileNotFoundError:
        item = {}
    if item.get("session") != owner or item.get("expires", 0) <= time.time():
        raise ValueError("No active link for this ID in the current conversation.")
    return item


def render_body(rows, expires, live, title="Shared conversation"):
    rows = list(rows)
    replies = [i for i, row in enumerate(rows) if 'class="answer"' in row]
    jump = ""
    if replies:
        idx = replies[-1]
        rows[idx] = rows[idx].replace("<article ", '<article id="latest" ', 1)
        jump = '<a href="#latest">Jump to the latest reply ↓</a>'
    label = "Live · Refreshes every 12 seconds" if live else "Snapshot"
    return page(
        title,
        f"<header><small>{label} · Link expires {stamp(expires)}</small>"
        f"<p>AI-generated answers may contain mistakes. Check important details.</p>{jump}</header>"
        + "".join(rows)
        + "<aside>End of excerpt · Tool logs and progress updates omitted.</aside>",
        live,
        "OpenCode · Read-only excerpt",
    )


def new_share(draft, selected, previous=None, baseline=None):
    pairs = [
        (key, row)
        for i, (key, row) in enumerate(
            zip(draft.get("ids", range(len(draft["rows"]))), draft["rows"], strict=True)
        )
        if str(i) in selected
    ]
    if not pairs:
        raise ValueError("Select at least one message.")
    expires = previous["expires"] if previous else time.time() + draft["ttl"]
    title = draft.get("title") or "Shared conversation"
    live = baseline is not None
    item = {
        "session": draft["session"],
        "expires": expires,
        "token": previous["token"]
        if previous
        else (draft.get("reserved") or secrets.token_urlsafe(32)),
        "title": title,
        "revision": secrets.token_hex(12),
        "included": [key for key, _ in pairs],
        "body": render_body([row for _, row in pairs], expires, live, title),
    }
    if live:
        # The approved rows stay frozen. Never backfill hidden history or
        # messages submitted between the preview and the publish click.
        if not set(draft["ids"]).issubset(baseline):
            raise ValueError("Transcript changed. Open a fresh preview.")
        item.update(sid=draft["sid"], baseline=list(baseline), initial=dict(pairs))
    return item


def refresh(path, old, rows):
    # If the conversation was rewound or compacted, fail closed.
    boundary = old["baseline"]
    if list(rows)[: len(boundary)] != boundary:
        return
    visible = old["initial"] | dict(list(rows.items())[len(boundary) :])
    body = render_body(
        visible.values(), old["expires"], True, old.get("title", "Shared conversation")
    )
    if body == old["body"]:
        return
    with locked():
        current = target(path.stem, old["session"])
        if current.get("revision") == old["revision"]:
            store(path, dict(old, body=body, included=list(visible)))


def follow():
    while True:
        cache = {}
        for path, item in records("live"):
            sid = item.get("sid")
            if not sid or owner_id(sid) != item["session"]:
                continue
            try:
                if sid not in cache:
                    cache[sid] = export(sid)
                refresh(path, item, cache[sid])
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
            ):
                # A failed read must never replace an approved snapshot.
                continue
        time.sleep(10)


def publish(draft, selected, follow_session):
    baseline = export(draft["sid"]) if follow_session else None
    with locked():
        if draft["expires"] <= time.time():
            raise ValueError("Expired preview.")
        share_id = draft.get("update")
        previous = None
        if share_id:
            previous = target(share_id, draft["session"])
            if previous.get("revision") != draft.get("revision"):
                raise ValueError("A newer edit exists. Review again.")
        else:
            share_id = secrets.token_hex(6)
        item = new_share(draft, selected, previous, baseline)
        store(ROOT / (share_id + ".live"), item)
        return share_id, item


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
        self.send_header(
            "Referrer-Policy", "no-referrer" if self.server.public else "same-origin"
        )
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
        if draft.get("update"):
            try:
                existing = target(draft["update"], draft["session"])
                if existing.get("revision") != draft.get("revision"):
                    return self.reply(
                        409, "This link has changed. Request another update."
                    )
            except ValueError:
                return self.reply()
        if self.command != "POST":
            checks = set(draft.get("checked", range(len(draft["rows"]))))
            action = (
                "Update this link"
                if draft.get("update")
                else f"Publish for {draft['ttl'] // 60} minutes"
            )
            title = ESC(draft.get("title", ""))
            notice = "<p><strong>Step 1 of 2</strong> · Review below. Your Tailscale link becomes active only after you publish.</p>"
            if draft.get("update"):
                mode = "live" if existing.get("sid") else "static"
                notice = f"<p>Updating {ESC(draft['update'])} ({mode}). The URL and expiry stay the same. Select the messages you want to appear on the updated page.</p>"
            live_control = ""
            if draft.get("follow") or draft.get("update"):
                required = (
                    "required"
                    if draft.get("follow") and not draft.get("update")
                    else ""
                )
                live_control = (
                    "<p><strong>Live sharing</strong> · Anyone with this link will see future prompts and final replies automatically. "
                    "They may contain private information. "
                    + (
                        "Leave unchecked to freeze the link as a snapshot. "
                        if draft.get("update")
                        else ""
                    )
                    + f'</p><label style="float:none"><input type="checkbox" name="follow" value="yes" {required}> Include future messages automatically</label><p></p>'
                )
            cards = "".join(
                f'<section><label><input type="checkbox" name="row" value="{i}" {"checked" if i in checks else ""}> Include</label>{r}</section>'
                for i, r in enumerate(draft["rows"])
            )
            return self.reply(
                200,
                page(
                    "Review before sharing",
                    f"<aside>Private preview · expires {stamp(draft['expires'])}</aside>"
                    f"{notice}<p>Anyone with the link can read and copy selected messages. Check for private details. "
                    "Automatic masking may miss secrets. Uncheck messages to omit them.</p>"
                    f'<form method="post"><input type="hidden" name="nonce" value="{draft["nonce"]}">'
                    f'<label class="title">Public title (optional)<input name="title" maxlength="100" value="{title}" placeholder="Shared conversation"></label>'
                    f'{cards}<footer>{live_control}<button type="submit">{action}</button></footer></form>',
                ),
            )
        length = self.headers.get("Content-Length", "")
        if (
            self.headers.get("Origin") != origin
            or not re.fullmatch("[0-9]{1,5}", length)
            or self.headers.get_content_type() != "application/x-www-form-urlencoded"
        ):
            return self.reply(
                403,
                "Could not verify the preview form. Open it on the host PC and try again.",
            )
        fields = parse_qs(self.rfile.read(int(length)).decode("ascii", "replace"))
        if fields.get("nonce") != [draft["nonce"]]:
            return self.reply(403)
        try:
            follow_session = fields.get("follow") == ["yes"]
            if follow_session and not (draft.get("follow") or draft.get("update")):
                return self.reply(403)
            if draft.get("follow") and not draft.get("update") and not follow_session:
                return self.reply(400, "Confirm live sharing first.")
            if not fields.get("row"):
                return self.reply(400, "Select at least one message.")
            draft["title"] = redact(fields.get("title", [""])[0].strip()[:100])
            prefix = self.server.tunnel.start()
            if draft.get("prefix", prefix) != prefix:
                return self.reply(
                    409, "Tailscale address changed. Create a new preview."
                )
            share_id, item = publish(draft, set(fields["row"]), follow_session)
        except ValueError:
            return self.reply(
                409,
                "Link or preview changed. Create a fresh preview in the original conversation.",
            )
        except (RuntimeError, subprocess.SubprocessError, OSError):
            return self.reply(
                503,
                "Nothing published. Check your selection and Tailscale Funnel on port 10000, then retry.",
            )
        path.unlink(missing_ok=True)
        link = ESC(prefix + "/" + item["token"])
        self.reply(
            200,
            page(
                "Your live link" if item.get("sid") else "Your read-only link",
                f'<p><strong>Published.</strong> Send this link to anyone, even without Tailscale.</p><p class="url"><a href="{link}">{link}</a></p><aside>Expires {stamp(item["expires"])}</aside>'
                f"<p>Revoke in OpenCode with <code>/unshare {share_id}</code>.</p>",
            ),
        )


def tailnet_host():
    host = json.loads(
        subprocess.check_output(["tailscale", "status", "--json"], timeout=5)
    )["Self"]["DNSName"].rstrip(".")
    if not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", host):
        raise RuntimeError("Unexpected tailnet name.")
    return host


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
        host = tailnet_host()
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
    threading.Thread(target=follow, daemon=True).start()
    store(
        ROOT / "control",
        {"version": VIEWER_VERSION, "pid": os.getpid(), "url": review.origin},
    )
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
    control = ROOT / "control"
    if (
        control.exists()
        and json.loads(control.read_text()).get("version") != VIEWER_VERSION
    ):
        # Upgrade the old transient viewer on first use, preserving link files.
        subprocess.run(
            ["systemctl", "--user", "stop", UNIT],
            check=False,
            stderr=subprocess.DEVNULL,
        )
        control.unlink(missing_ok=True)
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


def direct_share(key, draft):
    """Use the private listener to bring up Funnel and commit the share once."""
    origin = ensure_service()
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
        raise RuntimeError("Unexpected viewer address.")
    fields = {"row": draft["checked"], "nonce": draft["nonce"]}
    if draft["follow"]:
        fields["follow"] = "yes"
    conn = http.client.HTTPConnection("127.0.0.1", urlsplit(origin).port, timeout=60)
    try:
        conn.request(
            "POST",
            "/review/" + key,
            urlencode(fields, doseq=True),
            {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"},
        )
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(
                f"Share failed (HTTP {response.status}). Check /shares and Tailscale Funnel."
            )
        response.read()
    finally:
        conn.close()
    for path, item in records("live"):
        if item["session"] == draft["session"] and item["token"] == draft["reserved"]:
            print(
                "Public read-only link",
                "(live, includes future prompts and replies)"
                if item.get("sid")
                else "(snapshot)",
            )
            print(draft["prefix"] + "/" + item["token"])
            print(
                f"Expires {stamp(item['expires'])} · Revoke with /unshare {path.stem}"
            )
            return
    raise RuntimeError("Could not verify the new link. Check /shares.")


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
    sub.add_parser("share").add_argument("options", nargs="*")
    sub.add_parser("preview").add_argument("options", nargs="*")
    sub.add_parser("update").add_argument("id")
    sub.add_parser("list")
    sub.add_parser("revoke").add_argument("id", nargs="?")
    sub.add_parser("serve")
    args = parser.parse_args()
    if args.action == "share" and args.options[:1] == ["preview"]:
        args.action = "preview"
        args.options = args.options[1:]
    if args.action in ("preview", "share") and args.options == ["list"]:
        raise ValueError("Use /shares to list active links. Nothing was published.")
    if args.action == "serve":
        return serve()
    active = sorted(records("live"), key=lambda pair: pair[1]["expires"])
    sid = os.environ.get("OPENCODE_SESSION_ID", "")
    owner = owner_id(sid)
    if args.action == "list":
        prefix = None
        for path, item in active:
            print(
                path.stem,
                "live" if item.get("sid") else "snapshot",
                "expires",
                stamp(item["expires"]),
            )
            if sid and item["session"] == owner:
                prefix = prefix or "https://" + tailnet_host() + ":10000/"
                print(prefix + item["token"])
        if not active:
            print("No active shares.")
        return
    if args.action == "revoke":
        targets = [
            p
            for p, r in active
            if (p.stem == args.id if args.id else sid and r["session"] == owner)
        ]
        with locked():
            for p in targets:
                p.unlink(missing_ok=True)
        print(f"Revoked {len(targets)} link(s).")
        return
    if not re.fullmatch(r"ses_[A-Za-z0-9_-]+", sid):
        raise RuntimeError("Run from the current OpenCode session.")
    update = args.id if args.action == "update" else None
    previous = target(update, owner) if update else None
    options = [] if update else args.options
    live = options[:1] == ["live"]
    if live:
        options = options[1:]
    if len(options) > 1:
        parser.error("Use share [preview] [live] [duration]")
    ttl = duration(options[0] if options else "24h")
    rows = export(sid)
    prefix = "https://" + tailnet_host() + ":10000"
    reserved = previous["token"] if previous else secrets.token_urlsafe(32)
    allowed = set(previous.get("included", [])) if previous else set(rows)
    key = secrets.token_urlsafe(32)
    draft = {
        "rows": list(rows.values()),
        "reserved": reserved,
        "prefix": prefix,
        "title": previous.get("title", "") if previous else "",
        "ids": list(rows),
        "checked": [i for i, k in enumerate(rows) if k in allowed],
        "update": update,
        "revision": previous.get("revision") if previous else None,
        "follow": live,
        "sid": sid,
        "ttl": ttl,
        "session": owner,
        "nonce": secrets.token_urlsafe(32),
        "expires": time.time() + 600,
    }
    path = ROOT / (key + ".draft")
    store(path, draft)
    if args.action == "share":
        try:
            direct_share(key, draft)
        finally:
            path.unlink(missing_ok=True)
        return
    print(
        "Private preview on this PC (10 minutes). Review the selection and sharing mode before confirming."
    )
    print(ensure_service() + "/review/" + key)
    print(
        "Tailscale link (existing URL; changes require approval):"
        if update
        else "Tailscale link (inactive until you click Publish in the private preview):"
    )
    print(prefix + "/" + reserved)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        RuntimeError,
        ValueError,
        http.client.HTTPException,
        argparse.ArgumentTypeError,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(str(exc))
