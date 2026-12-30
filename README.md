# midea-smartfridge-control

Control a Midea smart fridge/freezer from your own computer, **without installing
the Midea SmartHome app**. Set it up over Bluetooth, then read temperatures and
change the temperature setting over your home Wi-Fi from a terminal or a simple
web page on your phone.

Tested on the **Midea MRU21C7BST** (20 cu ft "50/50 Flex" convertible upright, two
doors, hidden "Convertible Control" panel with MODE and TEMP buttons). Other Midea
fridges with the same Wi-Fi/Bluetooth module (appliance type `0xCA`) may work, but
haven't been tried. Please report what you find.

> Not affiliated with or endorsed by Midea. Use at your own risk. The tool only
> sends the same kind of messages the official app sends, and it was built to
> change as little as possible (see [Safety](#safety)). Still, it comes with no
> warranty.

> **You will need a Midea SmartHome account, and that part is unavoidable.** The
> fridge's Wi-Fi module only stays connected once it's registered to an account,
> and Midea only hands over the fridge's local key to the account it's linked to.
> You don't need the app: the tool creates the account from your computer. You
> do need an email address you can check, because Midea sends a one-time
> verification code to it during setup.

## What it can do

| | |
|---|---|
| Read real temperatures of the upper and lower sections | yes |
| Read the convertible mode (REF/REF, FRZ/FRZ, REF/FRZ) | yes |
| Read the TEMP step and the holiday / energy-saving / quick-freeze / error flags | yes |
| Door open/closed (each door) | yes, verified on the panel |
| Fault and alarm flags, local health check | yes (flag meanings from Midea's script) |
| Temperature history chart | yes, on the web page |
| **Change the TEMP step** (Coldest, Colder, Colder 2, Cold) | yes, verified on the panel |
| Change the convertible mode | no, use the panel ([why](docs/protocol.md#not-supported-on-purpose)) |
| Firmware updates, factory reset, anything else | no |

TEMP steps on the MRU21C7BST:

| Step | In fridge mode | In freezer mode |
|---|---|---|
| `coldest` | 2 °C / 36 °F | −24 °C / −11 °F |
| `colder` | 4 °C / 39 °F | −20 °C / −4 °F |
| `colder2` | 6 °C / 43 °F | −18 °C / 0 °F |
| `cold` | 8 °C / 46 °F | −16 °C / 3 °F |

## How it works (short version)

1. **Bluetooth setup.** In pairing mode the fridge's Wi-Fi module accepts your
   Wi-Fi name and password over Bluetooth, the same way the app does it.
2. **One-time cloud link.** The module only stays on Wi-Fi after it has been
   registered to a Midea SmartHome account, so the tool creates an account and
   links the fridge from your computer. You prove you own the fridge by opening its
   door once. The cloud then hands over the fridge's **local** key.
3. **Local control.** After that, your computer talks to the fridge directly over
   your home network (TCP port 6444). Day-to-day use doesn't go through the cloud.

The fridge must **keep its internet access**. When it can't reach Midea's servers
it eventually drops off Wi-Fi, and local control stops too.

Details in [docs/protocol.md](docs/protocol.md).

## Requirements

- A computer with **Bluetooth** and **Wi-Fi**, near the fridge for the one-time
  setup. Developed on Windows 11; the code is cross-platform Python, but setup has
  only been tested on Windows.
- **Python 3.9 or newer.**
- A **2.4 GHz** Wi-Fi network. The module doesn't support 5 GHz. Mesh systems that
  combine bands under one name (Google Wifi, Eero, etc.) worked fine in testing.
- An email address that can receive Midea's verification code. A `+alias`
  (`you+midea@gmail.com`) works and keeps it easy to filter.

## Setup

```sh
git clone https://github.com/bekiindrewind/midea-smartfridge-control
cd midea-smartfridge-control
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Guided setup (recommended)

Stand near the fridge with your computer, Bluetooth on, and run:

```sh
python setup_fridge.py
```

It walks you through everything:

1. **Your Wi-Fi.** You type the name and password (the password is hidden).
2. **The Midea account.** You give an email address. Midea emails a 6-digit code,
   and you type it in. A strong password is generated for you.
3. **Pairing.** It tells you when to **hold MODE for 3 seconds** (until the Wi-Fi
   icon blinks) and when to **open the fridge door once** to confirm ownership.
4. **A check.** It reads the fridge over your network and shows its status.

If anything goes wrong, fix it (see [Troubleshooting](#troubleshooting)) and run
it again. Steps that are already done are skipped.

Everything the tool saves goes into `private/`: your Wi-Fi password, the account
login and the fridge's key. That folder is in `.gitignore`. **Never commit or
share it.**

> Outside the US? Enter your country code when asked. The Bluetooth step also
> uses some US region values by default (the time zone is taken from your
> computer). See [docs/protocol.md](docs/protocol.md#0x69-wi-fi-payload) to
> override them. This hasn't been tested outside the US.

### Use it

```sh
python fridge.py status
python fridge.py set colder
```

```
Mode:          FRZ/FRZ   (change on the panel)
TEMP step:     cold   (fridge target 8 C, freezer target -16 C)
Upper section: -18 C / 0 F
Lower section: -20 C / -4 F
Flags:         none
```

The panel buttons keep working as normal alongside the tool.

**Model safeguard.** `set` only changes anything when the fridge's current state
matches the layout this tool was verified on: a known TEMP step, a known
convertible mode and no error flag. On any other fridge it refuses and stays
read-only, and it asks you to file a model report. After a change it reads the
state back and stops loudly if anything other than the TEMP step changed.

<details>
<summary>Manual setup (the individual steps the guided setup runs)</summary>

1. Copy `examples/setup.example.json` to `private/setup.json` and fill in your
   Wi-Fi name and password (optional: `"country": "US"`).
2. Create the account:
   ```sh
   python account.py signup you+midea@example.com   # Midea emails a 6-digit code
   python account.py verify 123456
   python account.py login                          # optional check
   ```
3. Hold **MODE** for 3 s until the Wi-Fi icon blinks. Optional read-only checks:
   `python scan.py 30` (listens only) and `python midea_ble.py probe` (reads the
   module's identity, changes nothing).
4. `python link.py`. When it prints **"CONFIRM ON FRIDGE"**, open the fridge door
   once and close it. If the window runs out, run `python finish.py` and open the
   door when it says so.

</details>

## Web page

```sh
python web.py          # optional port: python web.py 8081
```

Open the address it prints (for example `http://192.168.1.20:8080`) on any phone
or computer on the same Wi-Fi. It shows:

- **Temperatures** of the upper and lower sections, in °C and °F.
- **Doors:** open or closed for each door, with a timer while one is open.
- **Door alarm:** a red banner if a door has been open for over 2 minutes. Tap
  *Turn on sound* once to also get a beep; phones also vibrate. The page must be
  open for this to work.
- **Health:** fault and alarm flags reported by the fridge (sensor and defrost
  faults, doors left open), its error flag, and whether each section's temperature
  is sensible for its mode (freezer −12 °C or colder, fridge 0-7 °C). All local,
  with no cloud involved.
- **Cooling / defrost:** an *estimated* cooling-coil temperature (an unnamed sensor
  that behaves like one) and whether the fridge is probably cooling or defrosting,
  with an alert if a defrost runs over 90 minutes.
- **Temperature history:** a chart of the last 6 hours, 24 hours or 7 days (upper,
  lower and coil), with a table view. Dotted lines mark the current setting and the
  "too warm" limit. A point is saved to `private/history.csv` every 5 minutes while
  `web.py` runs.
- **TEMP steps:** tap to change, with the model safeguard applied.

Notes:
- `web.py` polls the fridge every 15 seconds over a single, reused connection.
  Run only one copy at a time.
- On Windows, allow Python through the firewall for **private** networks when asked.
- The page has **no login**. Anyone on your Wi-Fi can use it. Don't forward the
  port to the internet.
- It runs only while the computer is awake and `web.py` is running.
- The app's *energy statistics* and *self-check* come from Midea's servers, not
  the fridge (the fridge reports 0 for energy use), so they aren't available here.
  The Health panel covers the self-check locally. For real energy figures, use a
  smart plug with energy monitoring.

## Alerts: phone notifications and Google Home announcements

While `web.py` runs, it can alert you when:

- a **door has been open 2 minutes** (repeated every 10 minutes, then "door closed");
- a **health problem lasts 15 minutes**, such as a section too warm or a fault from the
  fridge (then "back to normal");
- the **fridge can't be reached for 10 minutes** (power, breaker or Wi-Fi).
  Time when the computer running `web.py` is asleep doesn't count. **No alerts of any
  kind are sent while it's asleep**, so use an always-on computer for full coverage.

**Phone (Android or iPhone):** install the free [ntfy](https://ntfy.sh) app, then:

```sh
python notify.py setup               # prints your private topic name
```

In the app, tap **+**, type the topic name exactly, leave "Use another server" off,
and subscribe. Anyone who knows the topic can read your alerts, so keep it private.
Messages go through the public ntfy.sh server, or set `ntfy_server` in
`private/notify.json` to your own.

**Speaker (Google Home, Nest, any Chromecast audio device):**

```sh
python notify.py speakers                      # list devices on your network
python notify.py setup "Kitchen speaker"       # choose one
python notify.py test-speaker
```

**Warm alerts and defrosts.** Each "too warm" alert says which way the temperature
is heading, for example *"Cooling down: 23°F 10 min ago; a defrost ended 9 min ago."*
Choose on the page (Alerts → *When a section gets too warm*), or set
`"quiet_during_defrost": true` in `private/notify.json`, to skip warm alerts during
a defrost and for 2 hours after it ends, however warm the air gets (the sensors read
air near the coil, which can briefly pass freezing while the food stays frozen).
You'll still be alerted if a defrost runs over 90 minutes, or if a section isn't back
to normal 2 hours after one.

**Switching a section from freezer to fridge.** It starts far below freezing, so the
"below freezing" alert is held until the section first reaches −1 °C, for up to 6 hours.
The page also marks TEMP steps that are too warm for a fridge section (above 4 °C).

Speech is generated with Google's text-to-speech service and played locally. There
are no announcements from 22:00 to 07:00 (`quiet_hours`); phone alerts still come.
Volume is set to `speaker_volume` and then restored.

**Units.** Alerts give temperatures in °F ("28°F" on the phone, "28 degrees Fahrenheit"
on the speaker). Set `"units": "C"` in `private/notify.json` for Celsius. The web page
has its own °F / °C switch.

Timers and alert state (door-open time, defrost tracking, alerts already sent) are
saved in `private/monitor_state.json`, so restarting `web.py` doesn't repeat alerts or
lose a defrost in progress. Saved timers older than 2 hours are ignored.

Test both from the page with **Send test alert**. If you change settings, restart
`web.py`.

> Alerts only work while something at home runs `web.py`. A laptop that sleeps or
> leaves the house will miss them. For round-the-clock alerts, run it on an always-on
> device such as a Raspberry Pi.

## Safety

The tool was built for a fridge with food in it, so it is deliberately cautious:

- **Nothing touches firmware.** No updates, resets, factory or debug modes.
- **A setting change copies the fridge's current state** the way Midea's own
  protocol script does, and changes only the temperature byte. The fridge's reply
  is read back so you can see it took effect.
- **Unknown fields are never guessed.** The mode setting stays on the panel
  because its control format isn't known.
- **Setup is undoable from the panel.** Holding MODE for 3 s puts the module back
  in pairing mode.

If you research new fields, take snapshots (`fridge.py snapshot` / `diff`, which
are read-only) while pressing panel buttons. Don't send experimental bytes.

## Other models: please report

If you try this on any Midea fridge, open a
[**Model report**](../../issues/new?template=model-report.yml) issue and say how far
it got, even if it didn't work. Include `python fridge.py status -v` output and
what the panel shows. Remove anything private first. Never paste files from
`private/`. That's how support for more models grows.

## Troubleshooting

| Problem | What to try |
|---|---|
| `Fridge not found over Bluetooth` | Hold MODE 3 s until the Wi-Fi icon blinks. Move closer. Turn Bluetooth on. |
| Wi-Fi reply `country code error` | Your module wants the extended payload. This is automatic when its flags say so; see the protocol notes. |
| Status error 2 (router connect failed) | Wrong password, a 5 GHz-only network, or WPA3-only security. |
| Fridge joins Wi-Fi, then drops off after a few minutes | The cloud link didn't finish. Run `setup_fridge.py` again. |
| `TimeoutError` / page says it can't reach the fridge | Too many open connections. Wait a minute and try again. Only one `web.py` should run at a time. |
| The fridge's IP address changed | Reserve its address in your router, or run `setup_fridge.py` again and choose to re-pair. |
| `set` says "Not changing anything" | The model safeguard didn't recognise your fridge's state. Reading still works. Please file a model report. |

## Files

| File | Purpose |
|---|---|
| `scan.py` | Listen-only Bluetooth/Wi-Fi scan for a fridge in pairing mode |
| `midea_ble.py` | Bluetooth setup protocol (`probe` is read-only) |
| `account.py` | Create and check the SmartHome account |
| `smarthome_cloud.py` | SmartHome cloud API client (setup only) |
| `setup_fridge.py` | Guided one-time setup (runs the steps below in order) |
| `link.py`, `finish.py` | One-time Wi-Fi + account link, and the local key fetch |
| `fridge.py` | Local status and control, plus `snapshot`/`diff` research tools |
| `web.py`, `web.html` | Local web page, monitoring and alert rules |
| `notify.py` | Phone push (ntfy) and Google Home / Nest announcements |
| `config.py` | Reads and writes your `private/` files |
| `docs/protocol.md` | Everything learned about the protocol |

## Credits

- **[fiam/home-assistant-midea-connect](https://github.com/fiam/home-assistant-midea-connect)**:
  the Bluetooth setup protocol and the SmartHome account and binding endpoints that
  `midea_ble.py` and `smarthome_cloud.py` are adapted from. That project is a fork of
  **[mill1000/midea-ac-py](https://github.com/mill1000/midea-ac-py)** (MIT).
- **[mill1000/midea-msmart](https://github.com/mill1000/midea-msmart)** (`msmart-ng`):
  local LAN protocol, discovery and authentication.
- Field names and the control-message rules follow Midea's protocol script for
  appliance type `0xCA`. That script is Midea's and is **not** included here; only
  the facts learned from it are documented.

Built by [@bekiindrewind](https://github.com/bekiindrewind) with Claude (Anthropic).

## License

MIT, see [LICENSE](LICENSE). Adapted portions keep their original authors' terms.
