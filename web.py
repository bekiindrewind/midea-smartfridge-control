"""Local web page for the fridge: temperatures, doors, health, history and TEMP steps.

  python web.py [port]     serves http://<this-computer>:8080 on the home network

Uses only the standard library on top of fridge.py. No login: anyone on your Wi-Fi
can open it, so do not expose this port to the internet.

A background thread polls the fridge every POLL_SECONDS on ONE reused connection.
Opening a new connection per request fills the Wi-Fi module's few connection slots,
and then it stops answering for a while. Pages only read the cached result. A
temperature sample is appended to private/history.csv every HISTORY_SECONDS.
"""
import asyncio
import csv
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import config
import fridge

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
PAGE = (Path(__file__).resolve().parent / "web.html").read_bytes()
POLL_SECONDS = 15
HISTORY_SECONDS = 300
HISTORY_DAYS = 7
DOOR_ALARM_SECONDS = 120
HISTORY = config.path("history.csv")


class FridgeLink:
    """Owns one asyncio loop thread and one authenticated LAN connection."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.lan = None
        self.lock = threading.Lock()

    async def _lan(self):
        if self.lan is None:
            self.lan = await fridge.connect()
        return self.lan

    def run(self, make):
        async def job():
            try:
                return await asyncio.wait_for(make(await self._lan()), 25)
            except fridge.Unsupported:
                raise
            except Exception:
                if self.lan is not None:  # drop a broken connection; next call reconnects
                    fridge.close(self.lan)
                    self.lan = None
                raise
        with self.lock:
            return asyncio.run_coroutine_threadsafe(job(), self.loop).result(30)


class Monitor:
    """Polls the fridge, tracks door-open time and keeps temperature history."""

    def __init__(self, link):
        self.link = link
        self.state, self.error, self.updated = None, None, 0.0
        self.door_since = {"upper": None, "lower": None}
        self.history = self._load_history()
        self.last_sample = self.history[-1][0] if self.history else 0
        self.mutex = threading.Lock()

    @staticmethod
    def _load_history():
        if not HISTORY.exists():
            return []
        cutoff = time.time() - HISTORY_DAYS * 86400
        rows = []
        with HISTORY.open(newline="") as f:
            for r in csv.reader(f):
                try:
                    t = float(r[0])
                    if t >= cutoff:
                        rows.append([t, float(r[1]) if r[1] else None,
                                     float(r[2]) if r[2] else None])
                except (ValueError, IndexError):
                    continue
        return rows

    def _record(self, s, now):
        if now - self.last_sample < HISTORY_SECONDS:
            return
        self.last_sample = now
        row = [round(now), s["upper_C"], s["lower_C"]]
        self.history.append(row)
        cutoff = now - HISTORY_DAYS * 86400
        while self.history and self.history[0][0] < cutoff:
            self.history.pop(0)
        config.PRIVATE.mkdir(exist_ok=True)
        with HISTORY.open("a", newline="") as f:
            csv.writer(f).writerow(["" if v is None else v for v in row])

    def update(self, s):
        now = time.time()
        with self.mutex:
            for half in ("upper", "lower"):
                if s[f"{half}_door_open"]:
                    self.door_since[half] = self.door_since[half] or now
                else:
                    self.door_since[half] = None
            self.state, self.error, self.updated = s, None, now
            self._record(s, now)

    def poll_forever(self):
        while True:
            try:
                self.update(self.link.run(fridge.read_state))
            except Exception as e:  # keep polling; the page shows the error
                with self.mutex:
                    self.error = f"{type(e).__name__}: {e}".rstrip(": ")
                print(time.strftime("%H:%M:%S"), "fridge error:", self.error, flush=True)
            time.sleep(POLL_SECONDS)

    def snapshot(self):
        now = time.time()
        with self.mutex:
            s = dict(self.state or {})
            doors = {}
            for half in ("upper", "lower"):
                since = self.door_since[half]
                secs = int(now - since) if since else 0
                doors[half] = {"open": bool(since), "seconds": secs,
                               "alarm": secs >= DOOR_ALARM_SECONDS}
            return {"state": s or None, "doors": doors, "error": self.error,
                    "age_seconds": int(now - self.updated) if self.updated else None,
                    "door_alarm_seconds": DOOR_ALARM_SECONDS}

    def history_since(self, hours):
        cutoff = time.time() - hours * 3600
        with self.mutex:
            return [r for r in self.history if r[0] >= cutoff]


LINK = FridgeLink()
MONITOR = Monitor(LINK)


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, code=200):
        self.reply(code, json.dumps(data).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html"):
            self.reply(200, PAGE, "text/html; charset=utf-8")
        elif url.path == "/api/state":
            self.send_json(MONITOR.snapshot())
        elif url.path == "/api/history":
            try:
                hours = float(parse_qs(url.query).get("hours", ["24"])[0])
                hours = min(max(hours, 1), 24 * HISTORY_DAYS)
            except ValueError:
                hours = 24
            self.send_json({"interval_seconds": HISTORY_SECONDS,
                            "points": MONITOR.history_since(hours)})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.path.startswith("/api/level/"):
            return self.send_json({"error": "not found"}, 404)
        name = self.path.rsplit("/", 1)[1]
        if name not in fridge.LEVELS:
            return self.send_json({"error": "unknown level"}, 400)
        try:
            LINK.run(lambda lan: fridge.apply_level(lan, name))
            MONITOR.update(LINK.run(fridge.read_state))
            self.send_json(MONITOR.snapshot())
        except fridge.Unsupported as e:  # safeguard refused; reading still works
            self.send_json({"error": str(e)}, 409)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}".rstrip(": ")
            print("fridge error:", msg, flush=True)
            self.send_json({"error": msg}, 502)

    def log_message(self, fmt, *args):
        if args and "/api/state" in str(args[0]):  # the page polls this often
            return
        print(time.strftime("%H:%M:%S"), self.address_string(), fmt % args, flush=True)


if __name__ == "__main__":
    threading.Thread(target=MONITOR.poll_forever, daemon=True).start()
    ip = socket.gethostbyname(socket.gethostname())
    print(f"Fridge page: http://{ip}:{PORT}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
