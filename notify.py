"""Alerts: phone push notifications (ntfy) and spoken announcements (Google Home / Nest).

  python notify.py setup               create private/notify.json with a random private topic
  python notify.py speakers            list Google Home / Nest / Chromecast devices on the network
  python notify.py test-push           send a test notification to your phone(s)
  python notify.py test-speaker        speak a test announcement on the configured speaker

Phone: install the free "ntfy" app (Android or iPhone) and subscribe to the topic
that `setup` prints. Anyone who knows the topic name can read and send messages, so
treat it like a password. Messages go through the public ntfy.sh server unless you
set "ntfy_server" to your own.

Speaker: text is turned into speech with gTTS (Google's text-to-speech service, so
it needs internet), served from this computer, and played on the speaker over your
local network with pychromecast.
"""
import http.server
import io
import re
import secrets
import socket
import sys
import threading
import time
from datetime import datetime

import httpx

import config

DEFAULTS = {
    "enabled": True,
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": None,
    "speaker": None,           # friendly name, e.g. "Kitchen speaker"; None = no announcements
    "speaker_volume": 0.6,     # 0.0-1.0, restored afterwards
    "quiet_hours": [22, 7],    # no announcements from 22:00 to 07:00 (push still sent)
    "fridge_name": "garage fridge",
    "units": "F",              # "F" or "C": how alerts state temperatures (the fridge reports C)
    # False: every lasting warm spell alerts, with the trend ("cooling down: -5 C 10 min ago").
    # True: skip warm alerts during a normal defrost (< 90 min) or while it is clearly
    # cooling back down within 2 h after one. A stuck defrost, a stalled recovery, or a
    # freezer above -5 C still alerts.
    "quiet_during_defrost": False,
}


def settings():
    s = dict(DEFAULTS)
    if config.path("notify.json").exists():
        s.update(config.load("notify.json"))
    return s


_TEMP = re.compile(r"(-?\d+(?:\.\d+)?) C\b")


def temps(text, spoken=False, units=None):
    """Restate temperatures written as "-2 C" in the chosen units: "28\u00b0F" for a push,
    "28 degrees" for speech (or "-2\u00b0C" / "minus 2 degrees" with units "C")."""
    if not text:
        return text
    f = (units or settings().get("units") or "F").upper() != "C"
    named = []  # speech names the unit once: "28 degrees Fahrenheit ... 30 degrees"

    def one(m):
        v = float(m.group(1))
        v = round(v * 9 / 5 + 32) if f else round(v)
        if spoken:
            word = "" if named else (" Fahrenheit" if f else " Celsius")
            named.append(1)
            return ("minus " if v < 0 else "") + f"{abs(v)} degree{'' if abs(v) == 1 else 's'}{word}"
        return f"{v}\u00b0{'F' if f else 'C'}"
    return _TEMP.sub(one, text)


# ---------- phone push (ntfy) ----------

def push(title, message, priority="default", tags=None):
    s = settings()
    if not (s["enabled"] and s["ntfy_topic"]):
        return False
    headers = {"Title": title, "Priority": priority}
    if tags:
        headers["Tags"] = ",".join(tags)
    r = httpx.post(f"{s['ntfy_server'].rstrip('/')}/{s['ntfy_topic']}",
                   content=message.encode("utf-8"), headers=headers, timeout=15)
    r.raise_for_status()
    return True


# ---------- speaker (Google Home / Nest via Chromecast protocol) ----------

def _local_ip():
    # The address other devices on the LAN can reach this computer at.
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # no packet is sent; this just picks the LAN interface
        return s.getsockname()[0]
    finally:
        s.close()


def _serve_once(data, ctype="audio/mpeg", seconds=60):
    """Serve one audio clip on a random port for a short while; returns its URL."""
    token = secrets.token_urlsafe(8)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != f"/{token}.mp3":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("0.0.0.0", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Timer(seconds, srv.shutdown).start()
    return f"http://{_local_ip()}:{srv.server_address[1]}/{token}.mp3"


def find_speakers(timeout=8):
    import pychromecast
    casts, browser = pychromecast.get_chromecasts(timeout=timeout)
    browser.stop_discovery()
    return casts


def _connect_speaker(s):
    """Find the speaker by name (full discovery resolves its address), connect, and
    remember its address so the next time also works if discovery is slow."""
    import pychromecast
    from pychromecast.models import CastInfo
    # Keep discovery running until connected: the cast resolves its address through it.
    casts, browser = pychromecast.get_listed_chromecasts(friendly_names=[s["speaker"]], timeout=10)
    cast = casts[0] if casts else None
    if cast is not None:
        cast.wait(timeout=15)
    browser.stop_discovery()
    if (cast is None or not cast.socket_client.is_connected) and s.get("speaker_host"):
        import uuid
        info = CastInfo(services=set(), uuid=uuid.uuid4(), model_name=None,
                        friendly_name=s["speaker"], host=s["speaker_host"], port=8009,
                        cast_type=None, manufacturer=None)
        cast = pychromecast.get_chromecast_from_cast_info(info, zconf=None)
    if cast is None:
        raise RuntimeError(f"speaker {s['speaker']!r} not found on the network")
    cast.wait(timeout=15)
    if not cast.socket_client.is_connected:
        raise RuntimeError(f"could not connect to speaker {s['speaker']!r}")
    host = cast.cast_info.host
    if host and host != s.get("speaker_host") and config.path("notify.json").exists():
        saved = config.load("notify.json")
        saved["speaker_host"] = host
        config.save("notify.json", saved)
    return cast


def quiet_now(s=None):
    s = s or settings()
    start, end = s.get("quiet_hours") or (None, None)
    if start is None:
        return False
    h = datetime.now().hour
    return (h >= start or h < end) if start > end else (start <= h < end)


def say(text, force=False):
    """Speak text on the configured speaker. Returns False if skipped."""
    s = settings()
    if not (s["enabled"] and s["speaker"]) or (quiet_now(s) and not force):
        return False
    from gtts import gTTS
    buf = io.BytesIO()
    gTTS(text, lang="en").write_to_fp(buf)
    url = _serve_once(buf.getvalue())
    cast = _connect_speaker(s)
    old_volume = cast.status.volume_level if cast.status else None
    cast.set_volume(float(s["speaker_volume"]))
    mc = cast.media_controller
    mc.play_media(url, "audio/mpeg", title="Fridge alert")
    mc.block_until_active(timeout=15)
    time.sleep(2)
    for _ in range(40):  # wait for the clip to finish, up to ~20 s
        if mc.status.player_state not in ("PLAYING", "BUFFERING"):
            break
        time.sleep(0.5)
    if old_volume is not None:
        cast.set_volume(old_volume)
    cast.disconnect()
    return True


def alert(title, message, speak=None, priority="high", tags=("warning",)):
    """Send a push and, optionally, a spoken announcement. Never raises."""
    results = {}
    try:
        results["push"] = push(title, message, priority, list(tags))
    except Exception as e:  # noqa: BLE001
        results["push"] = f"failed: {e}"
    if speak:
        try:
            results["speaker"] = say(speak)
        except Exception as e:  # noqa: BLE001
            results["speaker"] = f"failed: {e}"
    print(time.strftime("%H:%M:%S"), "ALERT", title, "-", message, results, flush=True)
    return results


# ---------- command line ----------

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "setup":
        s = settings()
        if not s["ntfy_topic"]:
            # lowercase, no look-alike characters (l/1, o/0), easy to type on a phone
            abc = "abcdefghijkmnpqrstuvwxyz23456789"
            s["ntfy_topic"] = "fridge-" + "".join(secrets.choice(abc) for _ in range(20))
        if len(sys.argv) > 2:
            s["speaker"] = " ".join(sys.argv[2:])
        config.save("notify.json", s)
        print("Saved private/notify.json")
        print("In the ntfy app: tap +, and subscribe to this topic (keep it private):")
        print("   ", s["ntfy_topic"])
        print("Speaker:", s["speaker"] or "(none; run: python notify.py setup \"Kitchen speaker\")")
    elif cmd == "speakers":
        for c in find_speakers():
            ci = c.cast_info
            print(f"{ci.friendly_name!r:24} {ci.model_name} ({ci.cast_type})")
    elif cmd == "test-push":
        name = settings()["fridge_name"]
        print("sent" if push(f"Test from the {name}",
                             "If you can read this, fridge alerts will reach this phone.",
                             tags=["white_check_mark"]) else "not configured: run setup first")
    elif cmd == "test-speaker":
        name = settings()["fridge_name"]
        ok = say(f"This is a test of the {name} alert.", force=True)
        print("played" if ok else "no speaker configured: python notify.py setup \"Speaker name\"")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
