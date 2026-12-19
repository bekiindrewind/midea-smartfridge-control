"""Create and check a Midea SmartHome account from your computer (no app).

  python account.py signup EMAIL [COUNTRY]  -> sends a 6-digit code to EMAIL (country default US)
  python account.py verify CODE      -> verifies the code and creates the account
  python account.py login            -> checks the saved login works, lists appliances
"""
import asyncio
import secrets
import string
import sys
import httpx

import config
from smarthome_cloud import SmartHome


def gen_password():
    alphabet = string.ascii_letters + string.digits
    while True:
        p = "".join(secrets.choice(alphabet) for _ in range(16))
        if any(c.isdigit() for c in p) and any(c.isalpha() for c in p):
            return p


async def signup(email, country="US"):
    """Send Midea's verification code to email and save a generated password."""
    async with httpx.AsyncClient() as http:
        acc = {"email": email, "password": gen_password(), "country": country}
        sh = SmartHome(http)
        await sh.prepare_registration(email, country)
        await sh.send_code(email)
        acc["device_id"], acc["signup_base_url"] = sh.device_id, sh.base_url
        config.save("account.json", acc)


async def verify(code):
    async with httpx.AsyncClient() as http:
        acc = config.load("account.json")
        sh = SmartHome(http, acc["device_id"], acc["signup_base_url"])
        rc = await sh.verify_code(acc["email"], code.strip())
        await sh.register(acc["email"], acc["password"], rc, acc["country"])
        acc["registered"] = True
        config.save("account.json", acc)


async def check_login():
    async with httpx.AsyncClient() as http:
        acc = config.load("account.json")
        sh = SmartHome(http, acc["device_id"])
        await sh.login(acc["email"], acc["password"])
        return await sh.appliances()


async def main():
    cmd = sys.argv[1]
    if cmd == "signup":
        await signup(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "US")
        print("Verification code sent to", sys.argv[2])
        print("Account password generated and saved in private/account.json")
    elif cmd == "verify":
        await verify(sys.argv[2])
        print("Account created.")
    elif cmd == "login":
        apps = await check_login()
        print(f"Login OK. {len(apps)} appliance(s) linked.")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("signup", "verify", "login"):
        raise SystemExit(__doc__)
    asyncio.run(main())
