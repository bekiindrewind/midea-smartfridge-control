"""Local control of a Midea convertible fridge/freezer over your home network.

Tested on the Midea MRU21C7BST (20 cu ft "50/50 Flex" convertible). Needs
private/fridge.json, which link.py creates.

  python fridge.py status [-v]             read-only: current state (-v: every decoded field)
  python fridge.py set LEVEL               set the TEMP step: coldest|colder|colder2|cold
  python fridge.py snapshot LABEL          save raw status frames (read-only), for research
  python fridge.py diff LABEL_A LABEL_B    show which status bytes differ between snapshots

Field names, conversions and the control-message rules follow Midea's own protocol
script for appliance type 0xCA (T_0000_CA_21.lua). See docs/protocol.md.
"""
import asyncio
import json
import sys

from msmart.lan import LAN

import config

CA = 0xCA


def frame(msg_type, body, proto=0):
    data = bytearray([0xAA, 10 + len(body), CA, 0, 0, 0, 0, 0, proto, msg_type]) + bytes(body)
    data.append((~sum(data[1:]) + 1) & 0xFF)
    return bytes(data)


def decode_general(b):
    """b = message body starting at body-type byte (0x00). Field names and
    conversions follow Midea's T_0000_CA_21.lua (binToModel/dataToJson)."""
    real = lambda i: (b[i] - 100) // 2 if len(b) > i else None  # noqa: E731
    return {
        "storage_mode(code)": bool(b[1] & 0x01), "freezing_mode(quick freeze)": bool(b[1] & 0x02),
        "intelligent_mode": bool(b[1] & 0x04), "energy_saving_mode": bool(b[1] & 0x08),
        "holiday_mode": bool(b[1] & 0x10),
        "storage_temperature_set_C": b[2] & 0x0F,
        "freezing_temperature_set_C": -12 - ((b[2] & 0xF0) >> 4),
        "lVariable_raw": b[3], "rVariable_raw": b[4], "variable_mode": b[5],
        "storage_power": "off" if b[6] & 0x01 else "on",
        "freezing_power": "off" if b[6] & 0x10 else "on",
        "all_refrigeration_power": "on" if b[6] & 0x80 else "off",
        "temperature_unit_F": bool(b[7] & 0x08),
        "refrigeration_real_C": real(17), "freezing_real_C": real(18),
        "lVariable_real_C": real(19), "rVariable_real_C": real(20),
        "storage_F_set": b[35] if len(b) > 35 else None,
        "freezing_F_set": b[36] if len(b) > 36 else None,
        "is_error": bool(b[16] & 0x01),
        # Convertible mode, found by diffing panel presses (not in the generic Lua):
        "convertible_mode": {1: "REF/REF (both fridge)", 2: "FRZ/FRZ (both freezer)",
                             3: "REF/FRZ (half/half)"}.get(b[105], f"unknown {b[105]}")
        if len(b) > 105 else None,
        "raw_0_24": b[:25].hex(" "),
    }


async def connect():
    dev = config.load("fridge.json")
    lan = LAN(dev["ip"], dev["port"], dev["device_id"])
    await lan.authenticate(dev["token"], dev["key"])
    return lan


async def status():
    lan = await connect()
    try:
        b = await read_general(lan)
        alarms = await read_alarms(lan)
        extra = await read_extra(lan) or {}
    finally:
        close(lan)
    s = summarize(b)
    s["coil_C"] = extra.get("coil_C")
    f = lambda c: f"{c} C / {round(c * 9 / 5 + 32)} F" if c is not None else "?"  # noqa: E731
    print(f"Mode:          {s['mode'] or 'unknown'}   (change on the panel)")
    print(f"TEMP step:     {s['level'] or 'unknown'}   "
          f"(fridge target {s['set_fridge_C']} C, freezer target {s['set_freezer_C']} C)")
    print(f"Upper section: {f(s['upper_C'])}")
    print(f"Lower section: {f(s['lower_C'])}")
    flags = [n for n, on in (("holiday mode", s["holiday"]), ("energy saving", s["energy_saving"]),
                             ("quick freeze", s["quick_freeze"]), ("ERROR reported", s["error"])) if on]
    print(f"Flags:         {', '.join(flags) or 'none'}")
    print(f"Coil (est.):   {f(s['coil_C'])}   -> {cooling_state(s)}")
    print(f"Doors:         upper {'OPEN' if s['upper_door_open'] else 'closed'}, "
          f"lower {'OPEN' if s['lower_door_open'] else 'closed'}")
    h = health(s, alarms)
    print("Health:        " + ("OK" if h["ok"] else "; ".join(h["issues"])))
    if "-v" in sys.argv:
        for k, v in decode_general(b).items():
            print(f"    {k}: {v}")


# The four panel steps: (fridge C, freezer C). Byte 2 = (freezer_code << 4) | fridge_C,
# freezer_C = -12 - freezer_code  (T_0000_CA_21.lua).
LEVELS = {"coldest": (2, -24), "colder": (4, -20), "colder2": (6, -18), "cold": (8, -16)}

# Bytes of a control body copied from the 0x03/0x00 status body, with the masks Midea's
# jsonToData applies; everything else is zero (T_0000_CA_21.lua jsonToData).
CONTROL_MASKS = {1: 0xFF, 2: 0xFF, 3: 0xFF, 4: 0xFF, 5: 0xFF, 6: 0xFD, 7: 0xDF, 8: 0xFF,
                 14: 0x10, 16: 0xFE, 25: 0x0F, 27: 0xFF, 28: 0xFF, 29: 0xFF, 30: 0xFF,
                 31: 0xFF, 33: 0x81, 35: 0xFF, 36: 0xFF, 37: 0xFF, 38: 0x01, 39: 0xFF,
                 40: 0x05, 42: 0x3F, 43: 0xFF, 47: 0xFF, 48: 0xFF, 49: 0xFF, 50: 0xFF}


async def read_general(lan):
    # (type 0x03, body 0x00) and (type 0x04, body 0x02) share one layout per the Lua.
    for _ in range(4):
        for r in await lan.send(frame(0x03, [0x00])):
            r = bytes(r)
            if len(r) > 40 and r[0] == 0xAA and (r[9], r[10]) in ((0x03, 0x00), (0x04, 0x02)):
                return r[10:-1]
        await asyncio.sleep(1)
    raise RuntimeError("no general status reply")


def control_frame(body):
    data = bytearray([0xAA, 0, CA, 0, 0, 0, 0, 0, 0, 0x02]) + bytes(body)
    data[1] = len(data)  # = total length - 1 once the checksum is appended
    data[3] = data[1] ^ CA
    data.append((~sum(data[1:]) + 1) & 0xFF)
    return bytes(data)


MODES = {1: "REF/REF", 2: "FRZ/FRZ", 3: "REF/FRZ"}


def summarize(b):
    """Short, stable dict for the web page and other tools."""
    d = decode_general(b)
    level = next((n for n, (fc, zc) in LEVELS.items()
                  if (fc, zc) == (d["storage_temperature_set_C"], d["freezing_temperature_set_C"])),
                 None)
    return {
        "level": level,
        "set_fridge_C": d["storage_temperature_set_C"],
        "set_freezer_C": d["freezing_temperature_set_C"],
        "upper_C": d["refrigeration_real_C"], "lower_C": d["freezing_real_C"],
        "mode": MODES.get(b[105]) if len(b) > 105 else None,
        "holiday": d["holiday_mode"], "energy_saving": d["energy_saving_mode"],
        "quick_freeze": d["freezing_mode(quick freeze)"], "error": d["is_error"],
        # Door bits verified on the MRU21C7BST by opening each door: byte 15 bit0/bit1.
        "upper_door_open": bool(b[15] & 0x01), "lower_door_open": bool(b[15] & 0x02),
    }


# Alarm/fault bits of the (0x03, body 0x02) reply, from Midea's script. Only the
# all-clear state has been observed on a real fridge; each bit is as Midea names it.
ALARMS = {
    (1, 0x01): "Upper door open too long", (1, 0x02): "Lower door open too long",
    (2, 0x01): "Upper temperature sensor fault", (2, 0x02): "Upper defrost sensor fault",
    (2, 0x04): "Ambient temperature sensor fault", (2, 0x20): "Freezer temperature too high",
    (2, 0x40): "Lower temperature sensor fault", (2, 0x80): "Lower defrost sensor fault",
    (3, 0x02): "Upper defrost took too long", (3, 0x04): "Lower defrost took too long",
    (3, 0x08): "Power zero-crossing check fault", (3, 0x10): "Memory (EEPROM) fault",
    (3, 0x80): "Display communication fault",
    (6, 0x01): "Doors opened too often", (6, 0x02): "Upper door opened too often",
    (6, 0x04): "Lower door opened too often", (6, 0x40): "Fridge section too warm",
    (6, 0x80): "Fridge section too cold",
    (7, 0x02): "Internal communication fault",
}


def decode_alarms(b):
    """b = body of the (0x03, 0x02) / (0x06, 0x01) reply. Returns a list of names,
    including 'unknown' bits so nothing reported is silently dropped."""
    out = []
    for i in range(1, min(len(b), 9)):
        for bit in range(8):
            m = 1 << bit
            if b[i] & m:
                out.append(ALARMS.get((i, m), f"Other fault code {i}.{m:#04x}"))
    return out


async def read_alarms(lan):
    for _ in range(3):
        for r in await lan.send(frame(0x03, [0x02])):
            r = bytes(r)
            if len(r) > 12 and r[0] == 0xAA and (r[9], r[10]) in ((0x03, 0x02), (0x06, 0x01)):
                return decode_alarms(r[10:-1])
        await asyncio.sleep(1)
    return None  # the fridge doesn't always answer this query; unknown is not "OK"


async def read_extra(lan):
    """Second status report (query body 0x01). Byte 13 behaves like the cooling-coil
    (evaporator) sensor: about -25 C while cooling, rising to 0 C and above during a
    defrost. Midea's script doesn't name it, so treat it as an estimate."""
    for _ in range(3):
        for r in await lan.send(frame(0x03, [0x01])):
            r = bytes(r)
            if len(r) > 25 and r[0] == 0xAA and (r[9], r[10]) in ((0x03, 0x01), (0x04, 0x01)):
                b = r[10:-1]
                return {"coil_C": (b[13] - 100) // 2 if b[13] else None,
                        "stage_raw": b[1:6].hex(" ")}
        await asyncio.sleep(1)
    return None


def cooling_state(s):
    """Guess whether the fridge is cooling or defrosting from the coil estimate."""
    coil = s.get("coil_C")
    temps = [t for t in (s.get("upper_C"), s.get("lower_C")) if t is not None]
    if coil is None or not temps:
        return "unknown"
    if coil >= -5 and coil > max(temps):
        return "defrosting"   # coil warmer than the food: the defrost heater is on
    if coil < min(temps) - 2:
        return "cooling"
    return "unknown"


# What each half is doing, by convertible mode: (upper, lower).
ROLES = {"REF/REF": ("fridge", "fridge"), "FRZ/FRZ": ("freezer", "freezer"),
         "REF/FRZ": ("fridge", "freezer")}


def health(s, alarms):
    """Local health check from the fridge's own readings (no cloud)."""
    issues = []
    if s["error"]:
        issues.append("The fridge reports an error")
    if alarms is None:
        issues.append("Fault status unavailable right now")
    else:
        issues += alarms
    for half, role in zip(("upper", "lower"), ROLES.get(s["mode"], ())):
        t = s[f"{half}_C"]
        if t is None:
            continue
        if role == "freezer" and t > -12:
            issues.append(f"{half.title()} freezer is warm ({t} C, want -12 C or colder)")
        if role == "fridge" and t > 7:
            issues.append(f"{half.title()} fridge is warm ({t} C, want 7 C or colder)")
        if role == "fridge" and t < -1:
            issues.append(f"{half.title()} fridge is below freezing ({t} C)")
    return {"ok": not issues, "issues": issues}


def close(lan):
    """Close the TCP connection; the fridge's module only allows a few at once."""
    try:
        lan._disconnect()  # msmart has no public close()
    except Exception:
        pass


async def read_state(lan):
    s = summarize(await read_general(lan))
    extra = await read_extra(lan) or {}
    s["coil_C"] = extra.get("coil_C")
    s["cooling"] = cooling_state(s)
    s["alarms"] = await read_alarms(lan)
    s["health"] = health(s, s["alarms"])
    return s


class Unsupported(Exception):
    """The fridge doesn't look like a model this tool has been verified on."""


def check_can_set(st):
    """Refuse to change settings unless the fridge's state matches the tested layout.

    A different model could use other set points or another message layout, and a
    control message is built from the current state. So the current state must be
    one this tool understands: a known TEMP step, a known convertible mode and no
    error flag. Otherwise only reading is allowed.
    """
    s = summarize(st)
    problems = []
    if len(st) <= 105 or s["mode"] is None:
        problems.append("convertible mode byte not recognised")
    if s["level"] is None:
        problems.append(f"current set points ({s['set_fridge_C']} C / {s['set_freezer_C']} C) "
                        "are not one of the known TEMP steps")
    if s["error"]:
        problems.append("the fridge reports an error")
    if problems:
        raise Unsupported("Not changing anything: " + "; ".join(problems) + ". Reading still "
                          "works. Please open a \"Model report\" issue on GitHub with the output of "
                          "`python fridge.py status -v` (see README).")
    return s


async def apply_level(lan, name):
    """Change only the temperature step; returns the state read back afterwards."""
    if name not in LEVELS:
        raise ValueError(f"unknown level {name!r}; use one of {', '.join(LEVELS)}")
    st = await read_general(lan)
    before = check_can_set(st)
    if before["level"] == name:
        return before
    body = bytearray(61)
    for i, m in CONTROL_MASKS.items():
        if i < len(st):
            body[i] = st[i] & m
    fridge_c, freezer_c = LEVELS[name]
    body[2] = (((-12 - freezer_c) & 0x0F) << 4) | (fridge_c & 0x0F)
    await lan.send(control_frame(body))
    await asyncio.sleep(2)
    after = summarize(await read_general(lan))
    if after["mode"] != before["mode"]:  # should never happen; stop loudly if it does
        raise RuntimeError(f"mode changed from {before['mode']} to {after['mode']}; "
                           "check the panel and please report this on GitHub")
    return after


async def set_level(name):
    lan = await connect()
    try:
        s = await apply_level(lan, name)
    except Unsupported as e:
        raise SystemExit(str(e))
    finally:
        close(lan)
    if s["level"] == name:
        print(f"TEMP step is now {name} (fridge target {s['set_fridge_C']} C, "
              f"freezer target {s['set_freezer_C']} C). Mode unchanged: {s['mode']}.")
    else:
        print(f"Sent, but the fridge reports step {s['level']}. Check the panel.")


async def snapshot(label):
    """Save every status frame (query body types 00/01/02) under a label for diffing."""
    lan = await connect()
    frames = {}
    for body in (0x00, 0x01, 0x02):
        for r in await lan.send(frame(0x03, [body])):
            r = bytes(r)
            if len(r) > 11 and r[0] == 0xAA:
                frames[f"type{r[9]:02X}_body{r[10]:02X}"] = r[10:-1].hex()
    snaps = config.path("snapshots.json")
    data = json.loads(snaps.read_text()) if snaps.exists() else {}
    data[label] = frames
    config.save("snapshots.json", data)
    close(lan)
    print(f"saved '{label}':", ", ".join(frames))


def diff(a, b):
    data = config.load("snapshots.json")
    for k in sorted(set(data[a]) | set(data[b])):
        x, y = bytes.fromhex(data[a].get(k, "")), bytes.fromhex(data[b].get(k, ""))
        changes = [(i, x[i] if i < len(x) else None, y[i] if i < len(y) else None)
                   for i in range(max(len(x), len(y)))
                   if (x[i] if i < len(x) else None) != (y[i] if i < len(y) else None)]
        print(k, "changes:", ", ".join(f"[{i}] {p}->{q}" for i, p, q in changes) or "none")


if __name__ == "__main__":
    cmd, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("status", [])
    if cmd == "status" and args in ([], ["-v"]):
        asyncio.run(status())
    elif cmd == "set" and len(args) == 1 and args[0] in LEVELS:
        asyncio.run(set_level(args[0]))
    elif cmd == "snapshot" and len(args) == 1:
        asyncio.run(snapshot(args[0]))
    elif cmd == "diff" and len(args) == 2:
        diff(*args)
    else:
        raise SystemExit(__doc__)
