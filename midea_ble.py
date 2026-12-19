"""Midea BLE-v1 setup channel for the appliance's Wi-Fi/BLE module (e.g. MWB-S-WB01).

Protocol adapted from fiam/home-assistant-midea-connect (bluetooth_transport.py),
itself derived from the NetHome Plus app. Talks only to the Wi-Fi module's setup
channel: no appliance (temperature/mode) commands, no reset, no factory mode.

Commands:
  probe             handshake + identity query (changes nothing)
  wifi              send Wi-Fi name/password (reads private/setup.json), then watch status

Normally you run link.py instead, which does the Wi-Fi step and the account linking.
"""
import asyncio
import json
import re
import sys
import time
from hashlib import md5
from pathlib import Path
from secrets import token_bytes

from bleak import BleakClient, BleakScanner
from cryptography.hazmat.primitives import padding, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import config

WRITE_UUID = "0000ff81-0000-1000-8000-00805f9b34fb"
REPLY_UUID = "0000ff82-0000-1000-8000-00805f9b34fb"
BOOTSTRAP = b"xhdiwjnchekd4d51"
PROOF = b"midea_blekeyc"
MFR_ID = 0x06A8


def enc(body, key):
    p = padding.PKCS7(128).padder()
    data = p.update(body) + p.finalize()
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(data) + e.finalize()


def dec(body, key):
    d = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    data = d.update(body) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(data) + u.finalize()


def frame(seq, cmd, body, key):
    e = enc(body, key)
    content = bytes([len(e) + 4, seq, cmd]) + e
    return b"\xaa\x55" + content + bytes([-sum(content) & 255])


async def find_fridge(timeout=20):
    print("Looking for the fridge over Bluetooth...", flush=True)
    found = {}
    flag_rec = {}

    def cb(dev, adv):
        v = adv.manufacturer_data.get(MFR_ID)
        if not v:
            return
        if len(v) >= 15 and v[0] in (1, 2) and re.fullmatch(
                rb"[A-Za-z0-9]{8}[A-Z]{2}[0-9A-Fa-f]{4}", v[1:15]):
            found[dev.address] = (dev, v, adv.rssi)
        elif len(v) >= 9 and v[0] in (1, 2):
            # Second record: ver, status flags, feature flags (bit2 function set, bit3 region), rssi, mac
            flag_rec[dev.address] = v

    async with BleakScanner(cb):
        for _ in range(timeout * 2):
            await asyncio.sleep(0.5)
            if found and any(a in flag_rec for a in found):
                break
    if not found:
        raise SystemExit("Fridge not found over Bluetooth.")
    dev, v, rssi = max(found.values(), key=lambda t: t[2])
    ident = v[1:15].decode()
    print(f"Found {dev.address} id={ident} type={ident[8:10]} ble_protocol={v[0]} rssi={rssi}")
    if v[0] != 1:
        raise SystemExit("BLE protocol version is not 1; stopping (unsupported).")
    fr = flag_rec.get(dev.address)
    if fr is None:
        raise SystemExit("Did not see the module's feature-flag advertisement; try again.")
    print(f"Flag record: {fr.hex()}")
    return dev, ident, fr[2]


class Session:
    def __init__(self, dev):
        self.dev = dev
        self.buf = bytearray()
        self.q = asyncio.Queue()
        self.status_q = asyncio.Queue()
        self.seq = 0
        self.key = None

    def _rx(self, _c, data):
        self.buf.extend(data)
        while len(self.buf) >= 3 and self.buf[:2] == b"\xaa\x55":
            n = self.buf[2] + 2
            if len(self.buf) < n:
                break
            f = bytes(self.buf[:n])
            del self.buf[:n]
            (self.status_q if f[4] == 0x0D else self.q).put_nowait(f)
        if len(self.buf) >= 2 and self.buf[:2] != b"\xaa\x55":
            print(f"  (discarding unexpected bytes {bytes(self.buf).hex()})")
            self.buf.clear()

    async def send(self, cmd, body, key):
        self.seq = (self.seq + 1) % 256 or 1
        f = frame(self.seq, cmd, body, key)
        for i in range(0, len(f), 20):
            await self.client.write_gatt_char(WRITE_UUID, f[i:i + 20], response=True)

    async def reply(self, cmd, key, timeout=12):
        q = self.status_q if cmd == 0x0D else self.q
        while True:
            f = await asyncio.wait_for(q.get(), timeout)
            if f[4] != cmd:
                print(f"  (ignoring frame cmd=0x{f[4]:02X})")
                continue
            if cmd != 0x0D:
                self.seq = f[3]
            return dec(f[5:-1], key)

    async def __aenter__(self):
        self.client = BleakClient(self.dev, timeout=30)
        await self.client.connect()
        print("Connected.")
        await self.client.start_notify(REPLY_UUID, self._rx)
        # ECDH handshake (P-256), bootstrap-key framed
        await self.send(0x01, b"\x01" + bytes(9), BOOTSTRAP)
        peer = await self.reply(0x01, BOOTSTRAP)
        if len(peer) != 66 or peer[:2] != b"\x01\x02":
            raise SystemExit(f"Unexpected handshake reply: {peer.hex()}")
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + peer[2:])
        priv = ec.generate_private_key(ec.SECP256R1())
        key = priv.exchange(ec.ECDH(), pub)[:16]
        own = priv.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)[1:]
        await self.send(0x01, b"\x02\x02" + own + enc(PROOF, key), BOOTSTRAP)
        ack = await self.reply(0x01, BOOTSTRAP)
        if len(ack) < 3 or ack[0] != 2 or ack[2] != 0:
            raise SystemExit(f"Handshake rejected: {ack.hex()}")
        self.key = key
        print("Secure handshake OK.")
        return self

    async def __aexit__(self, *a):
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    async def info(self):
        await self.send(0x63, bytes(19), self.key)
        while True:
            b = await self.reply(0x63, self.key)
            if b[:1] == b"\x00":
                break
        serial = b[1:33].decode("ascii", "replace")
        ver = b[40:40 + b[39]].hex() if len(b) > 39 else ""
        print(f"Module serial: {serial[:10]}... (full value saved in private/)")
        print(f"Module version bytes: {ver}")
        return serial


def midea_timezone_code():
    """The app's MSTimeZone code for this computer's standard (non-DST) UTC offset:
    0 = UTC, 1..12 = UTC+1..+12, 13..24 = UTC-1..-12. Half-hour zones round."""
    hours_east = round(-time.timezone / 3600)
    if hours_east == 0:
        return 0
    return hours_east if hours_east > 0 else 12 - hours_east


def wifi_payload(ssid, password, bssid_str, mode, *, function_set=False, region=False,
                 security=0, channel=0, ext=None):
    """0x69 CONNECT body, as built by NetHome Plus MSDeviceBleConfig1Task.

    Layout: mode, bssid[6], security, len(ssid), len(pw), ssid, pw, random[16],
    channel, regionId(LE int32); if function_set: functionType, country[2], tz,
    len(domain), domain, port(LE16), nChannels, nChannels*(first,num,txpwr,dfs);
    if function_set and region: adsId (3 bytes, big-endian), adsDomainLen=0.
    """
    ext = ext or {}
    bssid = bytes.fromhex(bssid_str.replace(":", ""))
    s, p = ssid.encode(), password.encode()
    rc = token_bytes(2) + md5(bssid + p).digest()[:14]
    body = bytes([mode]) + bssid + bytes([security, len(s), len(p)]) + s + p + rc
    body += bytes([channel])
    body += (ext.get("region_id", 12871) if region else 0).to_bytes(4, "little", signed=True)
    if function_set:
        dom = ext.get("domain", "module.appsmb.com").encode()
        chans = ext.get("channels", [(1, 11, 36, 0), (36, 4, 36, 0), (52, 4, 24, 1),
                                     (100, 11, 24, 1), (149, 5, 36, 0)])
        body += bytes([ext.get("function_type", 2)]) + ext.get("country", "US").encode()[:2]
        body += bytes([ext.get("timezone", midea_timezone_code()), len(dom)]) + dom
        body += int(ext.get("port", 443)).to_bytes(2, "little")
        body += bytes([len(chans)]) + b"".join(bytes(c) for c in chans)
        if region:
            body += int(ext.get("ads_id", 132353)).to_bytes(3, "big") + b"\x00"
    # keep the random code: Midea's cloud binding checks it against the module's copy
    config.save("random_code.json", {"random_code": rc.hex(), "bssid": bssid_str,
                                     "domain": ext.get("domain", "module.appsmb.com")})
    return body


async def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "probe"
    dev, ident, adv_flags = await find_fridge()
    async with Session(dev) as s:
        s.adv_flags = adv_flags
        serial = await s.info()
        config.save("identity.json", {"ble_address": dev.address, "ble_id": ident, "serial": serial})
        if cmd == "probe":
            print("Probe done. Nothing was changed.")
            return
        if cmd != "wifi":
            raise SystemExit(f"unknown command {cmd}")
        cfg = config.load("setup.json")
        mode = int(cfg.get("mode", 1))
        bssid = cfg.get("bssid") or dev.address  # app's documented fallback
        flags = s.adv_flags
        fse, reg = bool(flags & 0x04), bool(flags & 0x08)
        print(f"Module feature flags 0x{flags:02X}: function_set={fse} region={reg}")
        payload = wifi_payload(cfg["ssid"], cfg["password"], bssid, mode,
                               function_set=fse, region=reg,
                               security=int(cfg.get("security", 0)),
                               channel=int(cfg.get("channel", 0)), ext=cfg.get("ble_ext"))
        print(f"Payload length {len(payload)} bytes")
        print(f"Sending Wi-Fi settings (mode {mode})...")
        await s.send(0x69, payload, s.key)
        ack = await s.reply(0x69, s.key)
        names = {0: "accepted", 1: "invalid parameters", 2: "auth required", 3: "already had Wi-Fi info",
                 5: "5 GHz not supported", 6: "already bound", 17: "country code error",
                 18: "timezone error", 19: "server domain error", 20: "channel list error",
                 21: "ADS domain error"}
        print(f"Module reply: {ack.hex()} -> {names.get(ack[0], 'unknown')}")
        if ack[0] not in (0, 3):
            return
        stages = {1: "connecting to router", 2: "got IP", 3: "connecting to cloud", 4: "cloud login"}
        errs = {1: "Wi-Fi network not found", 2: "wrong Wi-Fi password", 3: "DNS failed", 13: "DHCP failed"}
        print("Watching join progress (up to 90 s)...")
        try:
            end = asyncio.get_running_loop().time() + 90
            while asyncio.get_running_loop().time() < end:
                try:
                    b = await s.reply(0x0D, s.key, timeout=10)
                except asyncio.TimeoutError:
                    if not s.client.is_connected:
                        print("Bluetooth disconnected (normal once it joins Wi-Fi).")
                        break
                    continue
                print(f"  status raw={b.hex()}")
                if len(b) >= 3 and b[0] == 1:
                    print(f"  stage {b[1]} ({stages.get(b[1], '?')}), error {b[2]} "
                          f"({errs.get(b[2], 'none' if b[2] == 0 else 'other')})")
                    if b[2] or b[1] >= 2:
                        if b[1] >= 2 and not b[2]:
                            print("Joined the Wi-Fi network and has an IP address.")
                        if b[2] or b[1] >= 4:
                            break
        except Exception as e:  # noqa: BLE001
            print(f"Status watch ended: {type(e).__name__}")


if __name__ == "__main__":
    asyncio.run(main())
