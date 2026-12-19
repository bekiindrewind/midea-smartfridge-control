# Protocol notes

What was learned while getting a Midea MRU21C7BST convertible fridge/freezer working
without the SmartHome app. Byte offsets are 0-based. Everything here was observed on
one fridge; "verified" means confirmed against the physical control panel.

## 1. Bluetooth setup (Midea BLE v1)

The Wi-Fi/BLE module (MWB-S-WB01 here) advertises with manufacturer ID `0x06A8`
while it is in pairing mode (hold **MODE** 3 s; the Wi-Fi icon blinks).

- Two advertisement records: one with the 14-character appliance ID (characters
  8-9 are the appliance type, `CA` = refrigerator), and a flag record. In the flag
  record, byte 2 bit 2 = "function set" and bit 3 = "region". This fridge reports
  `0xDC` (both set), which changes the Wi-Fi payload (below).
- GATT: write `ff81`, notify `ff82`. Writes are split into 20-byte chunks.
- Frame: `AA 55 len seq cmd payload checksum`, payload AES-128-ECB with PKCS7.
  `len` = payload length + 4; checksum = `-sum(len..payload) & 0xFF`.
- Handshake: command `0x01` encrypted with the bootstrap key `xhdiwjnchekd4d51`,
  P-256 ECDH, session key = first 16 bytes of the shared secret, proof
  `midea_blekeyc` encrypted with the session key.
- `0x63` = module info (serial at bytes 1-32). `0x0D` = unsolicited status
  (stage, error). `0x69` = Wi-Fi connect.

### `0x69` Wi-Fi payload

`mode(1) bssid(6) security(1) len(ssid) len(pw) ssid pw random(16) channel(1) regionId(int32 LE)`

`random` = 2 random bytes + `md5(bssid + password)[:14]`. The cloud later checks
this random code during binding, so it is saved (`private/random_code.json`).

With **function set**, append:
`functionType(1)=2 (overseas)`, `country(2)="US"`, `timezone(1)` (17 here = UTC−5; computed from the computer clock: UTC+h → h, UTC−h → 12+h, UTC → 0),
`len(domain)`, `domain="module.appsmb.com"`, `port(LE16)=443`,
`nChannels`, then per channel `(first, count, txPower, dfs)`:
`(1,11,36,0) (36,4,36,0) (52,4,24,1) (100,11,24,1) (149,5,36,0)`.

With **region** as well: `adsId` (3 bytes big-endian, `132353`) and `0x00`.
`regionId` is `12871` when the region flag is set, `0` otherwise.

These are the values that worked for a US fridge. Override them with a
`"ble_ext"` object in `private/setup.json` (keys: `region_id`, `country`,
`timezone`, `domain`, `port`, `channels`, `ads_id`, `function_type`).

`0x69` reply codes: `0` ok, `1` bad parameters, `2` auth, `3` already has Wi-Fi
info, `5` no 5 GHz, `6` already bound, `0x11` country code error (seen when the
extended fields are missing), `0x12` timezone, `0x13` domain, `0x14` channel list,
`0x15` ADS domain.

Status (`0x0D`) error `2` = could not join the router (wrong password, or a band
or security mismatch).

**The module will not stay on Wi-Fi unless the cloud binding finishes.** It
drops back to pairing mode after a few minutes. That is why setup links an
account, and why the fridge needs to keep its internet access.

## 2. Cloud linking (one time)

Via the SmartHome cloud API (endpoints from fiam/home-assistant-midea-connect):

1. Account: `prepare_registration` → `send_code` (emailed 6-digit code) →
   `verify_code` → `register`.
2. Login → BLE Wi-Fi write → poll `apExists` with the serial and random code
   until the fridge has checked in → `bind`.
3. Ownership confirmation: `AUTH_GET` status 1/2 means "confirm on the
   appliance". `AUTH_CONFIRM` starts a short window; the instruction for this
   model is "open the refrigerator door once". Status becomes 0 when confirmed.
   Error 3176 means the window expired; start it again (`finish.py`).
4. `getToken(udpid, applianceCode)` returns the LAN token and key. `udpid` is
   derived from the 6-byte device ID (`msmart.lan.Security.udpid`); try both byte
   orders.

The cloud-free "default key" approach (SHA-256 of SSID + password + MAC) was
rejected by this module.

## 3. Local control (LAN, msmart V3 protocol)

TCP 6444, discovery on UDP 6445, authenticated with the token and key above.
Inside, standard Midea "AA" frames:

`AA len CA x 00 00 00 00 proto msgType body checksum`
`len` = total length - 1; checksum = `(~sum(bytes[1:]) + 1) & 0xFF`.

- Query: message type `0x03`, body `[0x00]` (also `0x01`, `0x02`).
- Control: message type `0x02`, 61-byte body.
- The fridge also sends type `0x04` notifications. `(0x04, body 0x02)` has the
  same layout as `(0x03, body 0x00)`.

**Use one connection and reuse it.** Opening a new TCP connection per request
fills the module's few connection slots and it stops answering for a while.

### Status body (type 0x03, body type 0x00)

| Byte | Meaning |
|---|---|
| 1 | bit0 storage mode, bit1 quick freeze, bit2 intelligent, bit3 energy saving, bit4 holiday |
| 2 | low nibble = fridge set point °C; high nibble `n` → freezer set point = `-12 - n` °C (**verified**) |
| 3, 4, 5 | variable-zone temperatures / mode (unused on this model) |
| 6 | bit0 fridge section off, bit4 freezer section off, bit7 all-refrigeration |
| 7 | bit3 °F display |
| 15 | **doors: bit0 = upper door open, bit1 = lower door open** (**verified** by opening each door) |
| 16 | bit0 error |
| 17, 18 | sensor temperatures, `(x - 100) / 2` °C. 17 = upper section, 18 = lower section on this fridge |
| 35, 36 | set points in °F |
| 105 | **convertible mode: 1 = REF/REF, 2 = FRZ/FRZ, 3 = REF/FRZ** (**verified** by pressing MODE; not in Midea's generic script) |

Bytes around 52, 53 and 85 change every read (clock or counters).

### Second status report (query body `0x01`)

Byte 13 behaves like the **cooling-coil (evaporator) sensor**, `(x - 100) / 2` °C.
This is an inference: Midea's script doesn't name the byte. Observed on one fridge,
it read −25 °C while cooling. During a long defrost it rose to 0 °C and stayed there
while frost melted, then went to +1 / +2 °C, while both compartments warmed. Bytes
1-5 changed step by step during that defrost (possibly a stage indicator; unconfirmed).
The defrost then ended by itself, with no reset: the coil fell from +1 °C to −13 °C
within minutes as the compressor restarted, and the compartments began cooling.
That full cycle is why this byte is treated as the coil sensor. The whole defrost
took about 1.5 hours, after a morning of frequent door openings.
`fridge.py` calls it "defrosting" when the coil is ≥ −5 °C and warmer than both
compartments, and "cooling" when it is more than 2 °C colder than both.

### Alarm and fault flags (query body `0x02`)

Query type `0x03` with body `[0x02]`. The reply (type `0x03`, body `0x02`; or
pushed as type `0x06`, body `0x01`) carries bit flags in bytes 1-8. The fridge
doesn't always answer this query. Names from Midea's script; `fridge.py ALARMS`
has the full list used here. Only the all-clear state has been observed.

| Byte | Bits |
|---|---|
| 1 | 0x01 upper ("storage") door open too long, 0x02 lower ("freezer") door open too long |
| 2 | 0x01 upper sensor, 0x02 upper defrost sensor, 0x04 ambient sensor, 0x20 freezer too warm, 0x40 lower sensor, 0x80 lower defrost sensor |
| 3 | 0x02 / 0x04 upper / lower defrost overtime, 0x08 zero-crossing check, 0x10 EEPROM, 0x80 display communication |
| 6 | 0x01 doors opened too often, 0x40 fridge section too warm, 0x80 fridge section too cold |
| 7 | 0x02 UART receive error |

The fridge also pushes type `0x04`, body `0x00` when a door opens or closes.

### Panel TEMP steps (verified)

| Step | Fridge set point | Freezer set point | Byte 2 |
|---|---|---|---|
| coldest | 2 °C | −24 °C | `0xC2` |
| colder | 4 °C | −20 °C | `0x84` |
| colder2 | 6 °C | −18 °C | `0x66` |
| cold | 8 °C | −16 °C | `0x48` |

### Changing the temperature step

Midea's script builds a control message from the **current** state: copy these
bytes of the status body with these masks, set every other byte to zero, change
only the fields you want, and send the 61 bytes as type `0x02`:

```
1:FF 2:FF 3:FF 4:FF 5:FF 6:FD 7:DF 8:FF 14:10 16:FE 25:0F 27:FF 28:FF 29:FF
30:FF 31:FF 33:81 35:FF 36:FF 37:FF 38:01 39:FF 40:05 42:3F 43:FF 47:FF 48:FF
49:FF 50:FF
```

`fridge.py set` changes byte 2 only. The fridge replies with its new state,
which is read back to confirm.

### Not supported (on purpose)

The convertible mode (byte 105) lies beyond the 61-byte control body in the
script used here, so the format for setting it is unknown. Guessing could put the
fridge in a state nobody can explain, so mode changes stay on the panel.

## Finding more fields yourself

`fridge.py snapshot NAME` saves every status frame without changing anything;
`fridge.py diff A B` lists the bytes that differ. Take two snapshots a minute
apart to see the bytes that drift by themselves. Then press **one** panel button,
take another, and diff. That is how byte 105 was found.
