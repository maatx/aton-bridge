# aton-bridge

🇮🇹 [Leggi in italiano](README.it.md)

Read your **ATON** storage inverter's data **locally**, every 10 seconds, and get it in **Home Assistant**
through MQTT, while the official ATON app and cloud keep working exactly as before.

> **Read [DISCLAIMER.md](DISCLAIMER.md) first.** Independent community project, not affiliated with ATON.
> Use at your own risk. Values come from an undocumented protocol observed on one plant
> (firmware `atn815 V204`, ATN830 communication module) and may differ on yours.

---

## Contents

- [What you get](#what-you-get)
- [How it works](#how-it-works)
- [What you need](#what-you-need)
- [Values you must fill in](#values-you-must-fill-in)
- [Installation, step by step](#installation-step-by-step)
- [Rollback](#rollback)
- [Troubleshooting](#troubleshooting)
- [Sensors published](#sensors-published)
- [Not decoded yet / not implemented](#not-decoded-yet--not-implemented)
- [How the data was obtained](#how-the-data-was-obtained)
- [Protocol reference](#protocol-reference)
- [Contributing](#contributing)
- [Support](#support)
- [Credits, license, disclaimer](#credits-license-disclaimer)

---

## What you get

- **41 entities** in Home Assistant, created automatically (MQTT discovery): SOC (also BMS and
  inverter values), battery voltage/current/power, house load, grid power, inverter AC power,
  PV power, PV string voltages and currents, grid voltage/frequency, inverter temperature, daily energy counters, energy-flow
  flags, a "connected" sensor for watchdogs.
- **Updates every 10 s**, straight from the inverter.
- A **raw log of every message**, in both directions, kept 90 days by default: useful to decode new fields.
- The **ATON app and portal keep working**: every byte is forwarded unchanged to the ATON cloud.
- No changes to the inverter. Runs anywhere Python 3 runs: Docker (amd64, arm64, armv7), a Proxmox LXC,
  a Raspberry Pi, a NAS.

## How it works

The inverter keeps a permanent, **outbound, unencrypted TCP connection** to an ATON server on port
**55567**. A DNAT rule on your router redirects that connection to aton-bridge, which forwards it to the
real server and reads a copy of the data on the way.

```
                         before:  inverter ─────────────────────────────────> ATON cloud ──> ATON app

                         after:   inverter ──> router (DNAT) ──> aton-bridge ──> ATON cloud ──> ATON app
                                                                     │
                                                                     ├──> MQTT ──> Home Assistant
                                                                     └──> raw logs (90 days)
```

## What you need

- An ATON storage system connected to your network (cable or Wi-Fi).
- A router that can do **destination NAT (DNAT)** with a **source-IP condition**: UniFi, OpenWrt,
  pfSense/OPNsense, MikroTik or any Linux router. Many ISP-supplied routers **cannot** do this.
- A machine that is always on, to run the bridge: Docker host, NAS, LXC container, Raspberry Pi…
  It must have a **fixed IP**, ideally in a **different subnet/VLAN from the inverter** (see Step 4).
- An MQTT broker reachable from Home Assistant (for example the Mosquitto add-on).

## Values you must fill in

Nothing in this repository contains real network data: **you** provide these values.
Keep them private and never commit them (the `.gitignore` already excludes `config/` and `data/`).

| Placeholder | What it is | Where it goes |
|---|---|---|
| `INVERTER_IP` | LAN IP of your inverter | `config.ini` → `[bridge] allowed_sources`; router DNAT rule |
| `ATON_SERVER_IP` | IP of the ATON server your inverter connects to (Step 1) | `config.ini` → `[cloud] host`; router DNAT rule |
| `BRIDGE_IP` | Fixed LAN IP of the machine running aton-bridge | router DNAT rule and firewall rule |
| `MQTT_BROKER_IP` | IP or hostname of your MQTT broker | `config.ini` → `[mqtt] host` |
| `aton-bridge` / `CHANGE_ME` | MQTT username and password | `config.ini` → `[mqtt] username`, `password` |
| `TZ` | Your time zone, e.g. `Europe/Berlin` | `docker-compose.yml` (daily counters reset at local midnight) |
| `YOUR_SERIAL`, `YOUR_PHONE` | Entity id and notify service | `examples/home_assistant_watchdog.yaml` |

The bridge **refuses to start** while `config.ini` still contains the example placeholders.

---

## Installation, step by step

### Step 1 - Find your inverter and its ATON server

1. Give the inverter a **DHCP reservation** (fixed IP) on your router. Note it: `INVERTER_IP`.
2. Find the server it talks to. The inverter has one long-lived TCP connection to port **55567**:
   - **Router UI**: look at the inverter's active connections or traffic flows.
   - **Linux-based router via SSH** (UniFi, OpenWrt…):
     ```bash
     grep "src=INVERTER_IP " /proc/net/nf_conntrack | grep "dport=55567"
     ```
     The `dst=` address of that line is `ATON_SERVER_IP`.

   On the plant used for development the server was an AWS address in Frankfurt. Yours may differ.

### Step 2 - Create an MQTT user

Create a dedicated user, e.g. `aton-bridge`. With the Home Assistant Mosquitto add-on you can create a
Home Assistant user (local access only, not administrator) or add a login in the add-on configuration.

### Step 3 - Install and start the bridge

#### Option A - Docker / Docker Compose (any architecture)

```bash
git clone <this repository> aton-bridge
cd aton-bridge
mkdir -p config data
cp config.example.ini config/config.ini
nano config/config.ini          # fill in every value marked "<-- FILL IN"
nano docker-compose.yml         # set TZ
docker compose up -d --build
docker logs -f aton-bridge
```

The image is based on `python:3.12-slim` (multi-arch), so it also builds on ARM NAS devices.
`network_mode: host` keeps the inverter's real source IP visible to the bridge.

#### Option B - Plain Linux with systemd (Debian/Ubuntu, Proxmox LXC, Raspberry Pi)

```bash
sudo apt install -y python3 python3-paho-mqtt
sudo useradd --system --home /var/lib/aton-bridge --shell /usr/sbin/nologin aton-bridge
sudo mkdir -p /opt/aton-bridge /etc/aton-bridge /var/lib/aton-bridge
sudo cp aton_bridge.py /opt/aton-bridge/
sudo cp config.example.ini /etc/aton-bridge/config.ini
sudo nano /etc/aton-bridge/config.ini   # fill in; set raw_dir = /var/lib/aton-bridge
sudo chown aton-bridge: /var/lib/aton-bridge
sudo chown root:aton-bridge /etc/aton-bridge/config.ini && sudo chmod 640 /etc/aton-bridge/config.ini
```

Create `/etc/systemd/system/aton-bridge.service`:

```ini
[Unit]
Description=aton-bridge (local proxy ATON inverter -> cloud + MQTT)
After=network-online.target
Wants=network-online.target

[Service]
User=aton-bridge
ExecStart=/usr/bin/python3 /opt/aton-bridge/aton_bridge.py /etc/aton-bridge/config.ini
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now aton-bridge
journalctl -u aton-bridge -f
```

**Expected log at this point:** `listening on 0.0.0.0:55567, forwarding to ...` and `MQTT connected`.
No inverter data yet: the redirect is not active.

### Step 4 - Redirect the inverter on your router

Create a **DNAT** rule:

| Field | Value |
|---|---|
| Source | `INVERTER_IP` **only** |
| Destination | `ATON_SERVER_IP`, TCP port 55567 |
| Translate to | `BRIDGE_IP`, port 55567 |

Three things matter:

1. **Restrict the source to the inverter.** The bridge connects to the same server and port: without
   this condition the rule would redirect the bridge onto itself.
2. **Put the bridge in a different subnet from the inverter**, or also add SNAT (hairpin NAT). Otherwise
   the bridge answers the inverter directly, bypassing the router, and the connection fails.
3. **Firewall:** if the inverter's VLAN is isolated, allow `INVERTER_IP` → `BRIDGE_IP` on TCP 55567 only,
   placed above the blocking rule.

Ready-made examples for UniFi, iptables and OpenWrt: [examples/router_examples.md](examples/router_examples.md).

### Step 5 - Force a new connection and verify

DNAT only applies to **new** connections, and the inverter keeps its connection open for hours. Close it:

- Linux-based router via SSH: `conntrack -D -s INVERTER_IP -d ATON_SERVER_IP`
- or reconnect/reboot the inverter's network module, or reboot the router.

The inverter reconnects by itself (observed: from a few seconds to about 6 minutes). Then check:

1. Bridge log: `inverter connected from ('INVERTER_IP', ...)`.
2. Home Assistant → Settings → Devices & services → MQTT: device **"ATON &lt;serial&gt; (local)"**, values updating.
3. The **ATON app** still shows live data.

### Step 6 - (Recommended) Watchdog

Import [examples/home_assistant_watchdog.yaml](examples/home_assistant_watchdog.yaml) as an automation:
it notifies you if the bridge receives no data for more than 3 minutes.

## Rollback

Disable the DNAT rule and force a new connection (Step 5). The inverter goes back to the ATON cloud
directly. Stopping the bridge **without** disabling the rule leaves the inverter unable to reach the cloud.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| Bridge exits with `configuration: ...` | A placeholder is still in `config.ini`: fill it in. |
| `MQTT connection refused, code 5` | Wrong MQTT username or password. |
| No `inverter connected` after 10 minutes | The old direct connection is still open (Step 5); wrong `ATON_SERVER_IP`; DNAT rule on the wrong interface; firewall blocking. |
| `connection refused from ... (not in allowed_sources)` | `allowed_sources` does not match the IP the bridge sees. With Docker use `network_mode: host`. |
| Inverter connects to the bridge but the session drops at once | Bridge in the same subnet as the inverter without SNAT (Step 4, point 2). |
| `ATON cloud unreachable` | The bridge host cannot reach `ATON_SERVER_IP:55567` (outbound firewall, or a loop because the DNAT rule has no source condition). |
| Values in HA update less often than every 10 s | Home Assistant records a new point only when a value changes. "Inverter last frame" changes every 10 s. |
| Data arrives only every ~20 minutes | See [Protocol notes](#protocol-notes): the fast rate seems to be requested by the cloud only while someone is watching. |

---

## Sensors published

All under the device **"ATON &lt;serial&gt; (local)"**.

| Group | Entities |
|---|---|
| Battery | Battery SOC, Battery SOC BMS, Battery SOC inverter, Battery SOC Ah, Battery voltage, Battery voltage (board), Battery current, Battery power (+charge / -discharge) |
| House | House load, House load (calculated), House current |
| Grid | Grid power (+import / -export), Grid power (calculated), Grid voltage, Grid frequency |
| PV | PV power, String 1 voltage, String 1 current, String 2 voltage, String 2 current |
| Daily counters (from the inverter) | PV energy today, Battery energy today, Grid imported energy today, PV max power today, Battery max power today, Grid max import power today, Battery Ah charged today, Battery Ah discharged today |
| Calculated by the bridge | House consumption today (calculated), House self-sufficiency today (calculated); both count from the bridge's first start of the day |
| Inverter | Inverter AC power, Inverter temperature, Inverter connected, Inverter last frame |
| Flows | 7 flags: Flow grid to house, Flow solar to battery, Flow solar to grid, Flow battery to house, Flow solar to house, Flow grid to battery, Flow battery to grid |

### MQTT topics

| Topic | Content |
|---|---|
| `aton/bridge/status` | `online` / `offline` (MQTT last will), retained |
| `aton/<serial>/state` | JSON with all decoded values, retained, at every frame (10 s) |
| `aton/<serial>/raw` | The 130-byte frame as hex |
| `aton/<serial>/connected` | `ON` at every frame |
| `homeassistant/sensor/aton_<serial>/<key>/config` | Discovery, one per sensor |
| `homeassistant/binary_sensor/aton_<serial>/<key>/config` | Discovery for flow flags and "connected" (`off_delay: 60`) |

---

## Not decoded yet / not implemented

### Not decoded yet (pull requests welcome)

These values exist in the ATON cloud but their position in the frame has **not been identified or
verified yet**, mostly because the reference data did not cover those situations:

| Value | Status |
|---|---|
| **Export sign of grid power** | Import verified; export assumed negative, needs a sunny day with export |
| **Alarms** | Not located: no alarm was active during the analysis |
| **Digital inputs/outputs**, run mode | Candidates found (offsets 50, 58, 100), meaning not confirmed, not published as sensors |
| **Messages of type 0x03, 0x04, 0x06** | Recorded but not decoded (every ~12–14 min) |
| Offset 126 (value 18625) | Unknown, possibly the temperature with more decimals |

### Not implemented on purpose

| Feature | Why |
|---|---|
| **EV charger data** (ATON wallbox) | The development plant has no ATON charger, so these fields could not be located or verified. Publishing guessed values could look plausible and be wrong. Pull requests based on real charger data are welcome. |
| **Sending commands to the inverter** | Unknown commands could change charging or safety settings. The bridge only forwards what the cloud sends. |
| **Working when the ATON cloud is down** | Currently the bridge closes the session if the cloud is unreachable. A fallback mode is planned once the handshake is fully understood. |
| **Faster than 10 s** | Not supported by any observed command and not tested; the inverter firmware limits are unknown. |

---

## How the data was obtained

All the work was done by observing the network traffic of the author's **own** inverter, on the
author's own network, without opening or modifying the device and without accessing ATON systems.

1. **Starting point.** The existing cloud integration for Home Assistant logs in to the ATON portal and
   polls its JSON endpoints. Its debug log provided the reference values (`soc`, `vb`, `pUtenzeReal`,
   `timestampScheda`, …) with timestamps.
2. **Finding the connection.** The router's connection tracking table (`/proc/net/nf_conntrack`) showed
   that the inverter keeps one permanent **outbound** TCP connection to an ATON server on port 55567.
   The inverter exposes no local services: all common ports (Modbus 502, HTTP, MQTT…) answered with a
   reset.
3. **Capturing the traffic.** `tcpdump` on the router. The router's hardware offload hid established
   connections from the capture, so the connection was removed from the tracking table
   (`conntrack -D`): the inverter opened a new one and its first minutes were visible.
4. **Plaintext, not TLS.** The server sent 3-byte messages, impossible with TLS (whose records have a
   5-byte header). The data frames contained the serial number in ASCII: a fixed-layout binary protocol.
5. **Mapping the fields.** Every 130-byte frame carries its own measurement time (offset 14), which
   matches the cloud's `timestampScheda`. Frames and cloud values with the same timestamp were compared
   field by field: searching each known value as an unsigned, two's-complement and sign-magnitude
   16-bit number, with scales 1, 10, 100. This revealed the sign-magnitude encoding used by the power
   fields.
6. **Cross-checking in different conditions.** The mapping was checked with the battery discharging into
   the house, at the minimum reserve with the house fed by the grid, and in daylight with the battery
   charging from PV. This caught wrong first guesses: while the battery feeds the whole house, some
   fields coincide (house load and inverter output, battery power and inverter AC power), and only
   other conditions tell them apart.
7. **Continuous recording.** Once the bridge was in place, it recorded every message for further analysis.
   `tools/raw_to_csv.py` turns these logs into a CSV (decoded values plus every 16-bit word in three
   interpretations) to map the remaining fields.

The analysis was done with the help of an AI assistant (Claude, by Anthropic), which proved very useful,
if not essential, for matching raw bytes with cloud values and keeping track of hypotheses.
Testing on the real plant was done by the author.

---

## Protocol reference

### Data frame (type 0x0b, 130 bytes, every 10 s, inverter → cloud)

Big-endian. **SM** = sign-magnitude 16-bit: top bit = negative (`0x8320` = −800, `0x8000` = −0).
"Verified" = matched against the ATON cloud values at the same timestamp.

| Offset | Size | Type | Conversion | Meaning | Cloud key | Status |
|---|---|---|---|---|---|---|
| 0 | 1 | u8 | | message type `0x0b` | | verified |
| 1 | 11 | ASCII | | serial number | serialNumber | verified |
| 12 | 2 | u16 | | always 2000 | | unknown |
| 14 | 4 | u32 | Unix seconds representing **local** time | measurement time | timestampScheda | verified |
| 18 | 2 | s16 | ÷10 | battery current, A | ib | verified |
| 20 | 2 | u16 | ÷100 | battery voltage, V | vb | verified |
| 22 | 2 | u16 | ÷10 | SOC, % | soc | verified |
| 24 | 2 | u16 | ÷10 | PV string 1 current, A | string1I | verified |
| 26 | 2 | u16 | ÷10 | PV string 1 voltage, V | string1V | verified |
| 28 | 2 | u16 | ÷10 | PV string 2 current, A | string2I | verified |
| 30 | 2 | u16 | ÷10 | PV string 2 voltage, V | string2V | verified |
| 32 | 2 | u16 | ÷10 | load current, A | utenzeI | verified |
| 34 | 2 | u16 | ÷10 | load voltage, V | utenzeV | verified |
| 36 | 2 | SM | × −1 | PV power, W | pSolare | verified |
| 38 | 2 | SM | × −1 | house load, W | pUtenzeReal | verified |
| 40 | 2 | SM | × −1 | battery power, W (+ charge / − discharge) | pBatteria | verified |
| 42 | 2 | SM | | grid power, W (+ import) | −pReteReal | verified (import only) |
| 44 | 2 | SM | | grid power (calculated), W | −pRete | verified |
| 50 | 1 | u8 | | digital inputs, group 2 (?) | ingressi2 | matches (constant) |
| 58 | 1 | u8 | | digital outputs, group 2 (?) | uscite2 | matches (2 at night, 10 by day) |
| 75 | 1 | u8 | bitmask | energy flows, filtered (same bits as offset 114) | status | matches |
| 76 | 2 | SM | × −1 | inverter AC power, W | pGrid | verified |
| 78 | 1 | u8 | | SOC Ah, % | socAh | verified |
| 79 | 1 | u8 | | SOC BMS, % | socBms | verified |
| 80 | 1 | u8 | | SOC inverter, % | socInv | verified |
| 82 | 2 | SM | abs | max PV power today, W | pMaxPannelli | verified |
| 84 | 2 | SM | abs | PV energy today, Wh | ePannelli | verified |
| 86 | 2 | SM | abs | max battery power today, W | pMaxBatteria | verified |
| 88 | 2 | SM | abs | battery energy today, Wh | eBatteria | verified |
| 90 | 2 | SM | abs | max import power today, W | pMaxComprata | verified |
| 92 | 2 | SM | abs | imported energy today, Wh | eComprata | verified |
| 94 | 2 | SM | abs | Ah charged today | ahCaricati | verified |
| 96 | 2 | SM | abs | Ah discharged today | ahScaricati | verified |
| 98 | 2 | u16 | ÷10 | inverter temperature, °C | temperatura | verified |
| 100 | 2 | u16 | | 2 (run mode or number of batteries: both are 2 here) | runMode / numBatterie ? | ambiguous |
| 112 | 2 | SM | × −1 | house load (calculated), W | pUtenze | verified |
| 114 | 2 | u16 | bitmask | energy flows (below) | statusMan | values 1, 8, 9 seen |
| 116 | 2 | u16 | ÷10 | grid voltage, V | gridV | verified |
| 118 | 2 | u16 | ÷100 | grid frequency, Hz | gridHz | verified |
| 120 | 2 | u16 | | 60000 | exportLimit | matches |
| 122 | 2 | u16 | ÷100 | battery voltage (board), V | vbScheda | verified |
| 126 | 2 | u16 | ÷1000 ? | 18625 | | unknown |

**Energy-flow bitmask (offset 114):** 1 grid→house · 2 solar→battery · 4 solar→grid · 8 battery→house ·
16 solar→house · 32 grid→battery · 64 battery→grid (bit meanings from the cloud integration's `status` field).

### Other messages

| Direction | Content | Notes |
|---|---|---|
| inverter → cloud | `0c` + 4 bytes, every ~2 min | keepalive; cloud answers `81` or `0c 78 00` + the same 4 bytes reversed |
| inverter → cloud | ~87 bytes ASCII, at connection | `<serial>_CONNECTED!` + firmware version and date, `TCP`, module name, module MAC address |
| inverter → cloud | types `03` (128 B), `04` (82 B), `06` (82 B), every ~12–14 min | not decoded; the cloud acknowledges each with 8 bytes starting with the same type |
| cloud → inverter | `0b 0a 00`, `0b b0 04` | see protocol notes |

### Protocol notes

- **Data rate (hypothesis).** Read as little-endian seconds, `0b 0a 00` = 10 s and `0b b0 04` = 1200 s
  (20 minutes). The cloud seems to keep the inverter at 10 s only while the app or the cloud integration
  is watching, and to request 20 minutes otherwise. Not yet confirmed.
- **SOC in the ATON app.** The app appears to show the *usable* charge: with the SOC at the 19–20%
  discharge reserve, the app shows 0%. The exact formula is not confirmed.
- **SOC spikes.** Short jumps from ~20% to ~30% at the reserve are present in the inverter's own frames
  (the BMS reports them) when the battery starts discharging. They are not created by the bridge,
  the cloud or Home Assistant.

---

## Contributing

Contributions are welcome as **pull requests**: code, decoding of new fields or support for other
models, tested on your own system and documented (what you changed, how you verified it, on which
model and firmware).

If you work on decoding, record and compare frames on your own system: the method is in
[How the data was obtained](#how-the-data-was-obtained). Before publishing anything in a pull request,
remove personal data with `tools/raw_to_csv.py --anonymize`:

```bash
python3 tools/raw_to_csv.py data/raw-YYYY-MM-DD.log -o frames.csv --anonymize
```

**Never publish** `config.ini`, raw `.log` files or the cloud integration's debug log as they are: they
contain your serial number, network addresses and, in the connection message, the MAC address of your
inverter's module.

Please don't send raw logs or captures for someone else to analyse: see [Support](#support).

## Support

aton-bridge is a personal project, shared as-is in case it is useful to someone else.
Please read this before opening an issue.

- **It is not a Home Assistant integration.** There is nothing to install from HACS and nothing to
  configure from the UI. It requires changing your router's NAT and firewall rules, running a service
  on your own server and reading logs. If that sounds unfamiliar, this project is probably not for you:
  the cloud integration [hass-atonstorage](https://github.com/wilds/hass-atonstorage) is the simpler choice.
- **Tested on one system only.** Other inverter models, firmware versions, communication modules or
  batteries may use a different connection or a different frame format. Checking compatibility, and
  adapting the decoding if needed, is up to each user: [How the data was obtained](#how-the-data-was-obtained)
  describes the method.
- **No individual support.** I can't help with router or network configuration, Docker, MQTT or
  Home Assistant setup, and I can't analyse other systems or review captures and logs. Requests of
  this kind may remain unanswered.
- **Issues** are welcome for bugs in the code, with the relevant bridge log attached and personal
  data removed.
- **Pull requests** are welcome, including support for other models, as long as they are tested and
  documented.

## Credits, license, disclaimer

- Developed with the help of an AI assistant (Claude, by Anthropic); tested on a real plant by the author.
- Thanks to the authors of the existing ATON cloud integration for Home Assistant, whose field names
  were used as the reference.
- License: [MIT](LICENSE). Provided "as is", without warranty of any kind.
- Please read the full [DISCLAIMER.md](DISCLAIMER.md).
