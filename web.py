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
import notify

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
PAGE_FILE = Path(__file__).resolve().parent / "web.html"   # re-read on each load
POLL_SECONDS = 15
HISTORY_SECONDS = 300
HISTORY_DAYS = 7
DOOR_ALARM_SECONDS = 120
DEFROST_LONG_MINUTES = 90      # a defrost normally takes 20-45 min
RECOVERY_MINUTES = 120         # after a defrost, allow this long to cool back down
CRITICAL_WARM_C = -5           # a freezer above this always alerts, defrost or not
SWITCH_HOURS = 6               # freezer -> fridge: hold "below freezing" alerts this long
TREND_MINUTES = 10             # compare with the reading this long ago
DOOR_REPEAT_SECONDS = 600      # repeat the door alert every 10 min while it stays open
ISSUE_DELAY_SECONDS = 900      # a health problem must last 15 min (door-open spikes pass)
ISSUE_REPEAT_SECONDS = 7200
OFFLINE_SECONDS = 600          # counted only while this computer is awake
SLEEP_GAP_SECONDS = 180        # a longer gap between checks means this computer slept
HISTORY = config.path("history.csv")
STATE_FILE = config.path("monitor_state.json")
STATE_MAX_AGE = 2 * 3600       # older saved timers are ignored (too stale to trust)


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
        self.last_tick = None      # time of the last check, to notice sleep
        self.offline_from = None   # last answer, or wake-up if that was later
        self.door_since = {"upper": None, "lower": None}
        self.defrost_since = None
        self.defrost_ended = None
        self.roles = {}            # half -> "fridge"/"freezer" at the last check
        self.switched = {}         # half -> time it went from freezer to fridge
        self.recent = []           # (time, upper_C, lower_C) for the trend, last 30 min
        self.history = self._load_history()
        self.last_sample = self.history[-1][0] if self.history else 0
        self.mutex = threading.Lock()

    def export(self):
        with self.mutex:
            return {"door_since": self.door_since, "defrost_since": self.defrost_since,
                    "defrost_ended": self.defrost_ended, "recent": self.recent,
                    "roles": self.roles, "switched": self.switched}

    def restore(self, d):
        with self.mutex:
            self.door_since = {**self.door_since, **(d.get("door_since") or {})}
            self.defrost_since = d.get("defrost_since")
            self.defrost_ended = d.get("defrost_ended")
            self.recent = [tuple(r) for r in d.get("recent") or []]

    def restore_roles(self, d):
        """Safe to restore at any age: a mode change while we were off still counts."""
        with self.mutex:
            self.roles = dict(d.get("roles") or {})
            self.switched = dict(d.get("switched") or {})

    def _track_switch(self, s, now):
        """List halves still warming up after a freezer -> fridge switch. Ends at the
        first reading of -1 C or warmer, or after SWITCH_HOURS."""
        for half, role in zip(("upper", "lower"), fridge.ROLES.get(s["mode"], ())):
            if role == "fridge" and self.roles.get(half) == "freezer":
                self.switched[half] = now
            self.roles[half] = role
            t = s[f"{half}_C"]
            if half in self.switched and (role != "fridge" or (t is not None and t >= -1)
                                          or now - self.switched[half] > SWITCH_HOURS * 3600):
                del self.switched[half]
        s["warming_up"] = sorted(self.switched)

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
                        num = lambda i: float(r[i]) if len(r) > i and r[i] else None  # noqa: E731
                        rows.append([t, num(1), num(2), num(3)])
                except (ValueError, IndexError):
                    continue
        return rows

    def _record(self, s, now):
        if now - self.last_sample < HISTORY_SECONDS:
            return
        self.last_sample = now
        row = [round(now), s["upper_C"], s["lower_C"], s.get("coil_C")]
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
            self._track_switch(s, now)
            for half in ("upper", "lower"):
                if s[f"{half}_door_open"]:
                    self.door_since[half] = self.door_since[half] or now
                else:
                    self.door_since[half] = None
            if s.get("cooling") == "defrosting":
                self.defrost_since = self.defrost_since or now
                self.defrost_ended = None
            elif s.get("cooling") == "cooling":
                if self.defrost_since:
                    self.defrost_ended = now
                self.defrost_since = None
            if self.defrost_ended and now - self.defrost_ended > RECOVERY_MINUTES * 60:
                self.defrost_ended = None
            s["after_defrost_minutes"] = (int((now - self.defrost_ended) / 60)
                                          if self.defrost_ended else None)
            self.recent = [r for r in self.recent if now - r[0] <= 1800] + [
                (now, s["upper_C"], s["lower_C"])]
            for i, half in ((1, "upper"), (2, "lower")):
                old = next((r for r in self.recent if now - r[0] <= TREND_MINUTES * 60 + 30), None)
                ago = int((now - old[0]) / 60) if old else 0
                if old and ago >= TREND_MINUTES - 2 and old[i] is not None and s[f"{half}_C"] is not None:
                    s[f"{half}_trend"] = {"was": old[i], "minutes": ago,
                                          "change": s[f"{half}_C"] - old[i]}
                else:
                    s[f"{half}_trend"] = None
            s["defrost_minutes"] = int((now - self.defrost_since) / 60) if self.defrost_since else None
            self.state, self.error, self.updated = s, None, now
            self._record(s, now)

    def note_tick(self, now):
        """Call once per check. If this computer slept since the last one, restart
        the timers: we don't know what the fridge did in between."""
        gap = now - self.last_tick if self.last_tick else 0
        self.last_tick = now
        if gap <= SLEEP_GAP_SECONDS:
            return False
        with self.mutex:
            self.offline_from = now
            self.door_since = {"upper": None, "lower": None}
            if self.defrost_since:
                self.defrost_since = now
        ALERTS.after_sleep(now)
        print(time.strftime("%H:%M:%S"), f"computer was asleep for about {int(gap / 60)} min; "
              "timers restarted", flush=True)
        return True

    def poll_forever(self):
        self.offline_from = time.time()  # offline timer starts now
        while True:
            self.note_tick(time.time())
            try:
                self.update(self.link.run(fridge.read_state))
                self.offline_from = time.time()
            except Exception as e:  # keep polling; the page shows the error
                with self.mutex:
                    self.error = f"{type(e).__name__}: {e}".rstrip(": ")
                print(time.strftime("%H:%M:%S"), "fridge error:", self.error, flush=True)
            self.note_tick(time.time())  # it may have slept during the read itself
            try:
                ALERTS.check(self.snapshot(), self.offline_from)
            except Exception as e:  # alerts must never stop monitoring
                print("alert check failed:", e, flush=True)
            save_state()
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
            ns = notify.settings()
            return {"state": s or None, "doors": doors, "error": self.error,
                    "alerts": {"push": bool(ns["enabled"] and ns["ntfy_topic"]),
                               "quiet_during_defrost": bool(ns.get("quiet_during_defrost")),
                               "speaker": ns["speaker"] if ns["enabled"] else None,
                               "recent": ALERTS.recent},
                    "age_seconds": int(now - self.updated) if self.updated else None,
                    "door_alarm_seconds": DOOR_ALARM_SECONDS}

    def history_since(self, hours):
        cutoff = time.time() - hours * 3600
        with self.mutex:
            return [r for r in self.history if r[0] >= cutoff]


class Alerts:
    """Turns monitor state into phone/speaker alerts, without repeating itself."""

    def __init__(self):
        self.door_sent = {"upper": None, "lower": None}   # time of last door alert
        self.issues = {}                                   # key -> {"since", "sent", "text"}
        self.offline_sent = False
        self.recent = []                                   # last alerts, for the page

    def export(self):
        return {"door_sent": self.door_sent, "issues": self.issues,
                "offline_sent": self.offline_sent, "recent": self.recent,
                "defrost_long_sent": getattr(self, "defrost_long_sent", False)}

    def restore(self, d, fresh):
        self.recent = d.get("recent") or []
        if fresh:
            self.door_sent = {**self.door_sent, **(d.get("door_sent") or {})}
            self.issues = d.get("issues") or {}
            self.offline_sent = bool(d.get("offline_sent"))
            self.defrost_long_sent = bool(d.get("defrost_long_sent"))

    def _send(self, title, message, speak=None, priority="high", tags=("warning",)):
        message, speak = notify.temps(message), notify.temps(speak, spoken=True)  # units setting
        self.recent = ([{"time": int(time.time()), "title": title, "message": message}]
                       + self.recent)[:10]
        name = notify.settings()["fridge_name"]
        threading.Thread(target=notify.alert, daemon=True, args=(
            f"{name.title()}: {title}", message),
            kwargs={"speak": speak, "priority": priority, "tags": tags}).start()

    @staticmethod
    def _context(st, text):
        """Explain a warm reading with the trend and defrost state.
        Returns (note, expected): expected=True for a normal defrost or recovery."""
        half = "upper" if text.lower().startswith("upper") else "lower" if text.lower().startswith("lower") else None
        tr = st.get(f"{half}_trend") if half else None
        t = st.get(f"{half}_C") if half else None
        parts = []
        if tr:
            c = tr["change"]
            how = "cooling down" if c <= -1 else "still warming" if c >= 1 else "holding steady"
            parts.append(f"{how}: {tr['was']} C {tr['minutes']} min ago")
        dm, am = st.get("defrost_minutes"), st.get("after_defrost_minutes")
        if dm is not None:
            parts.append(f"probably a defrost cycle, running {dm} min")
        elif am is not None:
            parts.append(f"a defrost ended {am} min ago")
        joined = "; ".join(parts)
        note = (" " + joined[:1].upper() + joined[1:] + ".") if parts else ""
        critical = t is not None and "freezer" in text.lower() and t > CRITICAL_WARM_C
        expected = not critical and (
            (dm is not None and dm < DEFROST_LONG_MINUTES)
            or (am is not None and tr is not None and tr["change"] <= -1))
        return note, expected

    def after_sleep(self, now):
        for it in self.issues.values():
            if it["sent"] is None:
                it["since"] = now

    def check(self, snap, last_ok):
        now = time.time()
        name = notify.settings()["fridge_name"]
        # offline
        if last_ok and now - last_ok > OFFLINE_SECONDS and not self.offline_sent:
            self.offline_sent = True
            self._send("can't reach the fridge",
                       f"No answer for {int((now - last_ok) / 60)} min. Power, breaker or Wi-Fi?",
                       speak=f"Warning. I can't reach the {name}. Check its power.")
        elif self.offline_sent and snap["error"] is None:
            self.offline_sent = False
            self._send("back online", "The fridge is answering again.", priority="default",
                       tags=("white_check_mark",))
        if not snap["state"] or snap["error"]:
            return
        # doors
        for half, d in snap["doors"].items():
            last = self.door_sent[half]
            if d["alarm"] and (last is None or now - last >= DOOR_REPEAT_SECONDS):
                self.door_sent[half] = now
                mins = max(1, round(d["seconds"] / 60))
                self._send(f"{half} door open", f"The {half} door has been open {mins} min.",
                           speak=f"The {half} door of the {name} has been open for {mins} "
                                 f"minute{'s' if mins != 1 else ''}.",
                           priority="urgent", tags=("door", "warning"))
            elif not d["open"] and last is not None:
                self.door_sent[half] = None
                self._send(f"{half} door closed", f"The {half} door is closed again.",
                           priority="default", tags=("white_check_mark",))
        st = snap["state"]
        dm = st.get("defrost_minutes")
        if dm is not None and dm >= DEFROST_LONG_MINUTES and not getattr(self, "defrost_long_sent", False):
            self.defrost_long_sent = True
            self._send("defrost running long",
                       f"It looks like a defrost has run {dm} min (normal is 20-45). If it keeps "
                       "warming, unplug the fridge for 5 minutes to reset it.",
                       speak=f"{name.title()} alert. A defrost has been running for {dm} minutes.")
        elif dm is None:
            self.defrost_long_sent = False
        # health problems that persist
        current = {}
        for text in snap["state"]["health"]["issues"]:
            if text.startswith("Fault status unavailable"):
                continue  # the fridge sometimes skips that reply; not worth waking anyone
            current["".join(c for c in text if not c.isdigit() and c not in "-.")] = text
        quiet = bool(notify.settings().get("quiet_during_defrost"))
        for key, text in current.items():
            it = self.issues.setdefault(key, {"since": now, "sent": None, "text": text})
            it["text"] = text
            if now - it["since"] >= ISSUE_DELAY_SECONDS and (
                    it["sent"] is None or now - it["sent"] >= ISSUE_REPEAT_SECONDS):
                if "below freezing" in text and text.split()[0].lower() in st.get("warming_up", ()):
                    continue  # just switched from freezer to fridge; still warming up
                note, expected = self._context(st, text)
                if quiet and expected:
                    continue  # option 2: a normal defrost/recovery; check again next poll
                it["sent"] = now
                self._send("needs attention", text + "." + note,
                           speak=f"{name.title()} alert. {text}.{note}")
        for key in list(self.issues):
            if key not in current:
                if self.issues[key]["sent"] is not None:
                    self._send("back to normal", f"Cleared: {self.issues[key]['text']}",
                               priority="default", tags=("white_check_mark",))
                del self.issues[key]


ALERTS = Alerts()
LINK = FridgeLink()
MONITOR = Monitor(LINK)


def save_state():
    """Remember timers and alert state across restarts (private/monitor_state.json)."""
    try:
        data = {"saved": time.time(), "monitor": MONITOR.export(), "alerts": ALERTS.export()}
        config.PRIVATE.mkdir(exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except Exception as e:  # never let saving stop monitoring
        print("could not save state:", e, flush=True)


def load_state():
    if not STATE_FILE.exists():
        return
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    fresh = time.time() - data.get("saved", 0) <= STATE_MAX_AGE
    if fresh:
        MONITOR.restore(data.get("monitor") or {})
    MONITOR.restore_roles(data.get("monitor") or {})
    ALERTS.restore(data.get("alerts") or {}, fresh)
    age = int((time.time() - data.get("saved", 0)) / 60)
    print(f"Restored saved state from {age} min ago" + ("" if fresh else " (alert history only; timers too old)"),
          flush=True)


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
            self.reply(200, PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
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
        if self.path == "/api/settings":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
            except ValueError:
                return self.send_json({"error": "bad request"}, 400)
            if "quiet_during_defrost" not in body:
                return self.send_json({"error": "nothing to change"}, 400)
            saved = config.load("notify.json") if config.path("notify.json").exists() else {}
            saved["quiet_during_defrost"] = bool(body["quiet_during_defrost"])
            config.save("notify.json", saved)
            return self.send_json({"ok": True, "quiet_during_defrost": saved["quiet_during_defrost"]})
        if self.path == "/api/test-alert":
            ALERTS._send("test alert", "Test from the fridge page. Alerts reach this phone.",
                         speak=f"This is a test of the {notify.settings()['fridge_name']} alert.",
                         priority="default", tags=("white_check_mark",))
            return self.send_json({"ok": True})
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
    load_state()
    threading.Thread(target=MONITOR.poll_forever, daemon=True).start()
    ip = socket.gethostbyname(socket.gethostname())
    print(f"Fridge page: http://{ip}:{PORT}  (Ctrl+C to stop)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
