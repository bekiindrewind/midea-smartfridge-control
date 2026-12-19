"""Finish linking if link.py timed out: (re)start the door-open confirmation,
then fetch and verify the LAN key. Have someone at the fridge door."""
import asyncio

import httpx
from msmart.lan import LAN, Security

import config
import link  # noqa: F401  (patches msmart for the fridge type)
from link import find_lan
from smarthome_cloud import SmartHome, AccountError


async def main():
    acc = config.load("account.json")
    st = config.load("cloud_link.json")
    code, serial = st["appliance_code"], st["serial"]
    async with httpx.AsyncClient() as http:
        sh = SmartHome(http, acc["device_id"])
        await sh.login(acc["email"], acc["password"])
        status = await sh.confirmation_status(code)
        print("Confirmation status:", status, flush=True)
        if status in (1, 2):
            await sh.start_confirmation(code)
            print(">>> OPEN THE FRIDGE DOOR ONCE NOW (then close it) <<<", flush=True)
            for _ in range(36):
                await asyncio.sleep(5)
                try:
                    status = await sh.confirmation_status(code)
                except AccountError as e:
                    print("  ", e, flush=True)
                    continue
                print("  status", status, flush=True)
                if status in (0, 3):
                    break
            if status not in (0, 3):
                raise SystemExit("Not confirmed in time.")
        print("Confirmed.", flush=True)
        lan = await find_lan(serial)
        print("Found on LAN at", lan and lan.get("ip"), flush=True)
        if not lan:
            raise SystemExit("Fridge not found on the LAN.")
        for endian in ("little", "big"):
            udpid = Security.udpid(lan["device_id"].to_bytes(6, endian)).hex()
            try:
                token, key = await sh.get_token(udpid, code)
            except AccountError as e:
                print(f"  token ({endian}):", e)
                continue
            lc = LAN(lan["ip"], lan["port"], lan["device_id"])
            try:
                await lc.authenticate(token, key)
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
