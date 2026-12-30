"""Browser-only reference importer. No model tools, cookies, redirects or history."""
import io
import ipaddress
import json
import re
import socket
import ssl
import time
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

from PIL import Image, ImageOps

ORIGINS = {"http://127.0.0.1:8080", "http://localhost:8080"}
TYPES = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def parse_url(url):
    if (not isinstance(url, str) or len(url) > 4096 or not url.isascii()
            or re.search(r"[\x00-\x20\x7f\\]", url)):
        raise ValueError
    parts = urlsplit(url)
    # Plain DNS names on HTTPS only. No credentials, alternate ports or IP literals.
    if parts.scheme != "https" or not re.fullmatch(
        r"(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}", parts.netloc
    ):
        raise ValueError
    return parts.hostname, (parts.path or "/") + ("?" + parts.query if parts.query else "")


class Post(HTMLParser):
    image = None

    def handle_starttag(self, tag, attrs):
        meta = dict(attrs)
        if tag == "meta" and meta.get("property") == "og:image" and not self.image:
            self.image = meta.get("content")


def fetch(url):
    host, path = parse_url(url)
    # Resolve once and connect to the checked address, retaining TLS hostname checks.
    addresses = socket.getaddrinfo(host + ".", 443, socket.AF_INET, socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(item[4][0]) for item in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ValueError
    conn = HTTPSConnection(host, timeout=10)
    with socket.create_connection((str(ips[0]), 443), timeout=10) as raw:
        conn.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        try:
            conn.request("GET", path, headers={"User-Agent": "LocalReferenceReader/1.0"})
            response = conn.getresponse()
            mime = response.headers.get_content_type()
            post = mime == "text/html" and host in {"reddit.com", "www.reddit.com", "old.reddit.com"}
            if response.status != 200 or not (post or mime in TYPES):
                raise ValueError
            limit = (2 if post else 100) * 1024**2
            data = io.BytesIO()
            deadline = time.monotonic() + 30
            while chunk := response.read1(65536):
                data.write(chunk)
                if data.tell() > limit or time.monotonic() > deadline:
                    raise ValueError
                if post and b"</head>" in chunk:
                    break
        finally:
            conn.close()
    if post:
        parser = Post()
        parser.feed(data.getvalue().decode("utf-8", "replace"))
        domain, _ = parse_url(parser.image)
        if domain not in {"i.redd.it", "preview.redd.it", "external-preview.redd.it", "i.redditmedia.com"}:
            raise ValueError
        # Return the URL for a separate user decision. Never follow it here.
        return "application/json", json.dumps({"candidate": parser.image}).encode()
    with Image.open(data, formats=[TYPES[mime]]) as image:
        w, h = image.size
        if w*h > 32_000_000 or max(w,h) > 4*min(w,h) or getattr(image, "is_animated", False):
            raise ValueError
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        image.info.clear()
        output = io.BytesIO()
        image.save(output, "PNG")
        return "image/png", output.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(10)
        origin = self.headers.get("Origin")
        if (self.path != "/images/reference" or origin not in ORIGINS
                or origin != "http://" + self.headers.get("Host", "")
                or self.headers.get("Sec-Fetch-Site") != "same-origin"
                or self.headers.get("Content-Type") != "application/json"):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 8192:
                raise ValueError
            mime, data = fetch(json.loads(self.rfile.read(size)))
        except (HTTPException, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return self.send_error(400)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 5032), Handler).serve_forever()
