"""Read-only scan for a Midea appliance in pairing mode.

Listens for Bluetooth LE advertisements and looks for Wi-Fi hotspots named
net_* / midea_*. Sends nothing to the fridge; it only listens.

Usage:  .venv\\Scripts\\python.exe scan.py [seconds]
"""
import asyncio
import re
import subprocess
import sys
import time

from bleak import BleakScanner

DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 120
seen_ble = {}
seen_wifi = set()


def wifi_scan():
    try:
        out = subprocess.run(["netsh", "wlan", "show", "networks", "mode=bssid"],
                             capture_output=True, text=True, errors="replace").stdout
    except Exception as e:  # noqa: BLE001
        return [f"wifi scan error: {e}"]
    found = []
    for line in out.splitlines():
        m = re.match(r"\s*SSID \d+ : (.*)", line)
        if m:
            ssid = m.group(1).strip()
            if re.match(r"(?i)(net_|midea_)", ssid) and ssid not in seen_wifi:
                seen_wifi.add(ssid)
                found.append(ssid)
    return found


def on_adv(device, adv):
    key = device.address
    name = adv.local_name or device.name or ""
    mfr = {f"0x{k:04X}": v.hex() for k, v in adv.manufacturer_data.items()}
    info = (name, tuple(sorted(mfr.items())), tuple(adv.service_uuids))
    if seen_ble.get(key) == info:
        return
    first = key not in seen_ble
    seen_ble[key] = info
    likely = bool(re.search(r"(?i)midea|net_|^ca|smart", name)) or any(
        "a8" in k.lower() for k in mfr)
    tag = "<<< POSSIBLE MIDEA" if likely else ""
    print(f"[BLE {'new' if first else 'upd'}] {key} rssi={adv.rssi} name={name!r} "
          f"mfr={mfr} svc={list(adv.service_uuids)} {tag}", flush=True)


async def main():
    print(f"Scanning {DURATION}s (Bluetooth + Wi-Fi). Listening only.", flush=True)
    scanner = BleakScanner(on_adv)
    await scanner.start()
    end = time.time() + DURATION
    while time.time() < end:
        for ssid in wifi_scan():
            print(f"[WIFI] Midea-style hotspot found: {ssid!r}", flush=True)
        await asyncio.sleep(5)
    await scanner.stop()
    print(f"Done. {len(seen_ble)} BLE devices seen; Midea-style hotspots: {sorted(seen_wifi) or 'none'}")


asyncio.run(main())
