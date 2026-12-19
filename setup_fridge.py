"""Guided setup: run this once, near the fridge, and follow the prompts.

  python setup_fridge.py

It asks for your Wi-Fi details and an email address, creates the Midea account
(Midea emails you a code), pairs the fridge over Bluetooth, links it (you open the
fridge door once), and checks that local control works. Safe to run again: steps
that are already done are skipped.
"""
import asyncio
import getpass
import sys

import config


def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    while True:
        v = input(f"{prompt}{suffix}: ").strip()
        if v or default is not None:
            return v or default


def yes(prompt):
    return ask(prompt + " (y/n)", "y").lower().startswith("y")


def step(n, title):
    print(f"\n=== Step {n}: {title} ===")


def wifi_settings():
    step(1, "Your Wi-Fi")
    p = config.path("setup.json")
    if p.exists():
        cur = config.load("setup.json")
        if yes(f"Use the saved Wi-Fi settings for '{cur.get('ssid')}'?"):
            return cur
    print("The fridge needs a 2.4 GHz network. Mesh routers that combine bands are fine.")
    s = {"ssid": ask("Wi-Fi name (SSID)")}
    while True:
        pw = getpass.getpass("Wi-Fi password (hidden): ")
        if pw and pw == getpass.getpass("Type it again: "):
            break
        print("Those didn't match (or were empty). Try again.")
    s["password"] = pw
    s["country"] = ask("Two-letter country code", "US").upper()
    s["time_zone"] = ask("Time zone (IANA name, used by Midea's cloud)", "America/New_York")
    s["name"] = ask("A name for the fridge in your account", "Fridge")
    config.save("setup.json", s)
    print(f"Saved to {p} (keep this folder private).")
    return s


def account(settings):
    import account as acc_mod
    step(2, "Midea account (no app needed)")
    if config.path("account.json").exists():
        acc = config.load("account.json")
        if acc.get("registered"):
            print(f"Using the account already created for {acc['email']}.")
            asyncio.run(acc_mod.check_login())
            print("Login OK.")
            return
    print("Midea requires an account, and it emails a one-time code to confirm it.")
    print("Tip: a +alias such as you+midea@gmail.com works and is easy to filter.")
    email = ask("Email address for the Midea account")
    asyncio.run(acc_mod.signup(email, settings.get("country", "US")))
    print(f"Midea has sent a 6-digit code to {email}. It can take a minute (check spam).")
    while True:
        code = ask("Code from the email")
        try:
            asyncio.run(acc_mod.verify(code))
            break
        except Exception as e:  # wrong or expired code
            print(f"That didn't work ({e}). Check the code and try again, or Ctrl+C to stop.")
    asyncio.run(acc_mod.check_login())
    print("Account created and login works. The password is saved in private/account.json.")


def pair_and_link():
    import link
    step(3, "Pair and link the fridge")
    if config.path("fridge.json").exists() and not yes(
            "This fridge already has a saved local key. Pair and link it again?"):
        return
    print("1. Bring this computer near the fridge, with Bluetooth on.")
    print("2. Open the fridge and touch the control panel to wake it.")
    print("3. Hold MODE for 3 seconds, until the Wi-Fi icon blinks.")
    print("   (A short tap changes the mode instead. If that happens, tap until it's back.)")
    input("Press Enter when the Wi-Fi icon is blinking...")
    print("\nWhen you see 'CONFIRM ON FRIDGE' below, open the fridge door once, then close it.\n")
    try:
        asyncio.run(link.main())
    except SystemExit as e:
        print(f"\nLinking stopped: {e}")
    if config.path("fridge.json").exists():
        return
    if config.path("cloud_link.json").exists() and yes(
            "The fridge was linked but not confirmed in time. Retry the door confirmation now?"):
        import finish
        print("Have someone ready at the fridge door.")
        asyncio.run(finish.main())
    if not config.path("fridge.json").exists():
        raise SystemExit("Setup didn't finish. See Troubleshooting in README.md, then run "
                         "setup_fridge.py again. Completed steps will be skipped.")


def check():
    import fridge
    step(4, "Check local control")
    asyncio.run(fridge.status())
    print("\nDone! Next:")
    print("  python fridge.py status")
    print("  python fridge.py set coldest|colder|colder2|cold")
    print("  python web.py      (a web page for your phone)")


def main():
    print(__doc__.split("\n\n")[1])
    try:
        settings = wifi_settings()
        account(settings)
        pair_and_link()
        check()
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run setup_fridge.py again to continue where you left off.")


if __name__ == "__main__":
    main()
