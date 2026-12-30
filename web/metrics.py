"""Read-only aggregate counters. Never query slots, conversations or image history."""
import json
import math
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

FIELDS = {"predicted_tokens_seconds", "prompt_tokens_seconds", "requests_processing",
          "requests_deferred", "tokens_predicted_total"}
lock = threading.Lock()
cached = {}
last = 0


def read(path):
    conn = HTTPConnection("127.0.0.1", 5030, timeout=1.5)
    try:
        conn.request("GET", path)
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError
        return res.read(2_000_000).decode()
    finally:
        conn.close()


def inference():
    try:
        models = json.loads(read("/models"))["data"]
        active = [m["id"] for m in models if m["status"]["value"] == "loaded"]
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return {"status": "Router unavailable"}
    if not active:
        return {"status": "No loaded model"}
    out = {"status": "Loaded", "model": active[0]}
    try:
        raw = read("/metrics?" + urlencode({"model": active[0], "autoload": "false"}))
        for line in raw.splitlines():
            name, _, value = line.partition(" ")
            key = name.removeprefix("llamacpp:")
            if key in FIELDS and math.isfinite(float(value)):
                out[key] = round(float(value), 1)
    except (OSError, HTTPException, ValueError):
        out["status"] = "Loaded · counters unavailable"
    return out


def cpu():
    ticks = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(ticks), ticks[3] + ticks[4]


def sample():
    global cached, last
    with lock:
        if cached and time.monotonic() - last < 2:
            return cached
        start = cpu()
        data = inference()
        mem = {k.rstrip(":"): int(v) for k, v, *_ in
               (line.split() for line in Path("/proc/meminfo").read_text().splitlines())}
        data["ram"] = round((mem["MemTotal"] - mem["MemAvailable"]) / 1048576, 1)
        data["ramMax"] = round(mem["MemTotal"] / 1048576, 1)
        try:
            row = subprocess.check_output([
                "/run/current-system/sw/bin/nvidia-smi", "-i", "0",
                "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits"], text=True, timeout=2, stderr=subprocess.DEVNULL)
            for k, v in zip(("gpu", "vram", "vramMax", "temp", "power"), row.split(",")):
                try:
                    if math.isfinite(float(v)):
                        data[k] = round(float(v), 1)
                except ValueError:
                    pass
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.15)
        total, idle = cpu()
        data["cpu"] = round(100 * (1 - (idle - start[1]) / max(1, total - start[0])), 1)
        cached, last = data, time.monotonic()
        return cached


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics/data":
            return self.send_error(404)
        body = json.dumps(sample()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 5033), Handler).serve_forever()
