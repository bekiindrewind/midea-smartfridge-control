"""Tiny local web page for the fridge: live temperatures + the four TEMP steps.

  python web.py [port]     serves http://<this-computer>:8080 on the home network

Uses only the standard library on top of fridge.py. No login: anyone on
your Wi-Fi can open it, so do not expose this port to the internet.

One connection to the fridge is kept open and reused. Opening a new one per request
exhausts the Wi-Fi module's few connection slots and it stops answering for a while.
"""
import asyncio
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import fridge

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
PAGE = (Path(__file__).resolve().parent / "web.html").read_bytes()
CACHE_SECONDS = 20  # several open pages share one fridge read


class FridgeLink:
    """Owns one asyncio loop thread and one authenticated LAN connection."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.lan = None
        self.lock = threading.Lock()
        self.cached, self.cached_at = None, 0.0

    async def _lan(self):
        if self.lan is None:
            self.lan = await fridge.connect()
        return self.lan

    def _run(self, make):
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

    def state(self):
        with self.lock:
            if self.cached and time.time() - self.cached_at < CACHE_SECONDS:
                return self.cached
        s = self._run(fridge.read_state)
        self.cached, self.cached_at = s, time.time()
        return s

    def set_level(self, name):
        s = self._run(lambda lan: fridge.apply_level(lan, name))
        self.cached, self.cached_at = s, time.time()
        return s


LINK = FridgeLink()


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, fn):
        try:
            self.reply(200, json.dumps(fn()).encode())
        except fridge.Unsupported as e:  # safeguard refused a change; reading still works
            self.reply(409, json.dumps({"error": str(e)}).encode())
        except Exception as e:  # report fridge/network problems to the page
            msg = f"{type(e).__name__}: {e}".rstrip(": ")
            print("fridge error:", msg, flush=True)
            self.reply(502, json.dumps({"error": msg}).encode())

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.reply(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self.json(LINK.state)
        else:
            self.reply(404, b'{"error":"not found"}')

    def do_POST(self):
        if self.path.startswith("/api/level/"):
            name = self.path.rsplit("/", 1)[1]
            if name not in fridge.LEVELS:
                return self.reply(400, b'{"error":"unknown level"}')
            self.json(lambda: LINK.set_level(name))
        else:
            self.reply(404, b'{"error":"not found"}')

    def log_message(self, fmt, *args):
        print(time.strftime("%H:%M:%S"), self.address_string(), fmt % args, flush=True)


if __name__ == "__main__":
    ip = socket.gethostbyname(socket.gethostname())
    print(f"Fridge page: http://{ip}:{PORT}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
