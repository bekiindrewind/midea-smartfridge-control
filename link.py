"""Step 2 of setup: give the fridge your Wi-Fi over Bluetooth, link it to your
SmartHome account (no app), then fetch and verify the local LAN token/key.

Run near the fridge after holding MODE for 3 s (Wi-Fi icon blinking). When asked,
open and close the fridge door once. If that window expires, run finish.py.
Order follows the SmartHome app:
login -> BLE Wi-Fi write -> cloud lookup immediately -> bind -> confirm -> token.
"""
import asyncio

import httpx
import msmart.base_device as bd
from msmart.discover import Discover
from msmart.lan import LAN, Security

import config
import midea_ble as mb
from smarthome_cloud import SmartHome, AccountError

bd.Device.construct = staticmethod(lambda **kw: kw)  # msmart has no fridge class


async def ble_provision():
    dev, ident, flags = await mb.find_fridge()
    cfg = config.load("setup.json")
    async with mb.Session(dev) as s:
        serial = await s.info()
        payload = mb.wifi_payload(cfg["ssid"], cfg["password"], dev.address, 1,
                                  function_set=bool(flags & 4), region=bool(flags & 8),
                                  security=int(cfg.get("security", 0)), channel=0,
                                  ext={"country": cfg.get("country", "US"), **cfg.get("ble_ext", {})})
        rc = bytes.fromhex(config.load("random_code.json")["random_code"])
        await s.send(0x69, payload, s.key)
        ack = await s.reply(0x69, s.key)
        print(f"Wi-Fi write reply: {ack.hex()}")
        if ack[0] not in (0, 3):
            raise SystemExit("Fridge rejected Wi-Fi settings")
    return serial, ident[8:10], rc


async def find_lan(serial, tries=12):
    for _ in range(tries):
        for d in await Discover.discover(auto_connect=False, timeout=4):
            if isinstance(d, dict) and d.get("sn") == serial:
                return d
        await asyncio.sleep(3)
    return None


async def main():
    acc = config.load("account.json")
    setup = config.load("setup.json")
    async with httpx.AsyncClient() as http:
        sh = SmartHome(http, acc["device_id"])
        await sh.login(acc["email"], acc["password"])
        print("Logged in.")
        serial, atype, rc = await ble_provision()
        print(f"Appliance type {atype}. Waiting for fridge to check in with the cloud...")

        meta = None
        for i in range(40):
            try:
                meta = await sh.lookup(serial, rc)
            except AccountError as e:
                print("  lookup:", e)
            if meta:
                break
            await asyncio.sleep(3)
        if not meta:
            raise SystemExit("Fridge never appeared in the cloud lookup.")
        print("Cloud sees the fridge:", meta)

        code = await sh.bind(serial, setup.get("name", "Fridge"), atype,
                             setup.get("time_zone", "America/New_York"), meta.get("model_number"))
        print("Bound, appliance code", code)
        state = {"appliance_code": code, "serial": serial}
        config.save("cloud_link.json", state)

        status = await sh.confirmation_status(code)
        print("Confirmation status:", status)
        if status in (1, 2):
            await sh.start_confirmation(code)
            print("CONFIRM ON FRIDGE:", await sh.confirmation_instructions(serial, atype))
            for _ in range(60):
                await asyncio.sleep(5)
                status = await sh.confirmation_status(code)
                print("  status", status, flush=True)
                if status in (0, 3):
                    break

        lan = await find_lan(serial)
        print("Found on LAN at", lan and lan.get("ip"))
        if not lan:
            raise SystemExit("Fridge not found on LAN")
        for endian in ("little", "big"):
            udpid = Security.udpid(lan["device_id"].to_bytes(6, endian)).hex()
            try:
                token, key = await sh.get_token(udpid, code)
            except AccountError as e:
                print(f"  token ({endian}):", e)
                continue
            l = LAN(lan["ip"], lan["port"], lan["device_id"])
            try:
                await l.authenticate(token, key)
            except Exception as e:  # noqa: BLE001
                print(f"  auth ({endian}) failed: {type(e).__name__}")
                continue
            print("LOCAL AUTH OK")
            out = {k: lan[k] for k in ("ip", "port", "device_id", "sn")}
            out.update(token=token, key=key, appliance_code=code)
            config.save("fridge.json", out)
            print("Saved private/fridge.json. Try: python fridge.py status")
            return
        print("Could not get a working token.")


if __name__ == "__main__":
    asyncio.run(main())
