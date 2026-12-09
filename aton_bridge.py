#!/usr/bin/env python3
"""aton-bridge: local transparent proxy between an ATON storage inverter and the ATON cloud.

What it does
- Accepts the inverter's TCP connection (redirected by a DNAT rule on your router)
- Forwards every byte, unchanged, to the real ATON server (the official app keeps working)
- Records ALL messages, in both directions, in daily raw log files
- Decodes the data frames (type 0x0b, 130 bytes) and publishes them to MQTT
  with Home Assistant MQTT discovery

Decoding runs on a copy of the data: a decoding error never interrupts forwarding.

Not affiliated with ATON. Provided "as is", without warranty of any kind (see LICENSE and DISCLAIMER.md).
"""

import asyncio
import configparser
import datetime as dt
import json
import logging
import os
import re
import struct
import sys
import time

try:
    import paho.mqtt.client as mqtt
except ImportError:  # MQTT is optional (useful for tests)
    mqtt = None

LOG = logging.getLogger("aton-bridge")

FRAME_TYPE_DATA = 0x0B
FRAME_LEN_DATA = 130
SERIAL_RE = re.compile(rb"\x0b([A-Z0-9]{11})")


# --------------------------------------------------------------------------
# Decoding
# --------------------------------------------------------------------------
def u16(b, o):
    return struct.unpack_from(">H", b, o)[0]


def s16(b, o):
    """Signed integer, two's complement."""
    return struct.unpack_from(">h", b, o)[0]


def sm16(b, o):
    """Signed integer, sign-magnitude: top bit = negative (0x8320 = -800, 0x8000 = -0)."""
    v = u16(b, o)
    return -(v & 0x7FFF) if v & 0x8000 else v


# Fields verified by comparing frames with the ATON cloud values at the same timestamp.
# Scale: 1 = as is, N = divide by N, -1 = absolute value, -2 = sign inverted.
# key: (offset, reader, scale, name, unit, device_class, state_class)
FIELDS = {
    "soc":            (22, u16, 10,   "Battery SOC",                          "%",  "battery",     "measurement"),
    "soc_bms":        (79, None, 1,   "Battery SOC BMS",                      "%",  "battery",     "measurement"),
    "soc_inv":        (80, None, 1,   "Battery SOC inverter",                 "%",  "battery",     "measurement"),
    "soc_ah":         (78, None, 1,   "Battery SOC Ah",                       "%",  "battery",     "measurement"),
    "batt_voltage":   (20, u16, 100,  "Battery voltage",              "V",  "voltage",     "measurement"),
    "batt_current":   (18, s16, 10,   "Battery current",              "A",  "current",     "measurement"),
    "batt_power":     (40, sm16, -2,  "Battery power (+charge / -discharge)", "W", "power", "measurement"),
    "load_power":     (38, sm16, -2,  "House load",                   "W",  "power",       "measurement"),
    "grid_power":     (42, sm16, 1,   "Grid power (+import / -export)", "W", "power",      "measurement"),
    "inverter_ac_power": (76, sm16, -2, "Inverter AC power",          "W",  "power",       "measurement"),
    "pv_power":       (36, sm16, -2,  "PV power",                     "W",  "power",       "measurement"),
    "string1_current": (24, u16, 10,  "String 1 current",          "A",  "current",     "measurement"),
    "string2_current": (28, u16, 10,  "String 2 current",          "A",  "current",     "measurement"),
    "load_power_calc": (112, sm16, -2, "House load (calculated)",     "W",  "power",       "measurement"),
    "grid_power_calc": (44, sm16, 1,  "Grid power (calculated)",      "W",  "power",       "measurement"),
    "load_current":   (32, u16, 10,   "House current",                 "A",  "current",     "measurement"),
    "string1_voltage": (26, u16, 10,  "String 1 voltage",          "V",  "voltage",     "measurement"),
    "string2_voltage": (30, u16, 10,  "String 2 voltage",          "V",  "voltage",     "measurement"),
    "grid_voltage":   (116, u16, 10,  "Grid voltage",                 "V",  "voltage",     "measurement"),
    "grid_frequency": (118, u16, 100, "Grid frequency",               "Hz", "frequency",   "measurement"),
    "board_voltage":  (122, u16, 100, "Battery voltage (board)",      "V",  "voltage",     "measurement"),
    "temperature":    (98, u16, 10,   "Inverter temperature",         "°C", "temperature", "measurement"),
    "e_pv_today":     (84, sm16, -1,  "PV energy today",              "Wh", "energy",      "total_increasing"),
    "e_batt_today":   (88, sm16, -1,  "Battery energy today",         "Wh", "energy",      "total_increasing"),
    "e_import_today": (92, sm16, -1,  "Grid imported energy today",        "Wh", "energy",      "total_increasing"),
    "p_pv_max_today": (82, sm16, -1,  "PV max power today",           "W",  "power",       "measurement"),
    "p_batt_max_today": (86, sm16, -1, "Battery max power today",     "W",  "power",       "measurement"),
    "p_import_max_today": (90, sm16, -1, "Grid max import power today",    "W",  "power",       "measurement"),
    "ah_charged_today": (94, sm16, -1, "Battery Ah charged today",            "Ah", None,          "total_increasing"),
    "ah_discharged_today": (96, sm16, -1, "Battery Ah discharged today",      "Ah", None,          "total_increasing"),
}


# Energy flows: bitmask in bytes 114-115 (the cloud's "statusMan" field).
# Bit meanings taken from the existing cloud integration ("status" field).
FLOW_BITS = {
    "flow_grid_to_house":    (1,  "Flow grid to house"),
    "flow_solar_to_battery": (2,  "Flow solar to battery"),
    "flow_solar_to_grid":    (4,  "Flow solar to grid"),
    "flow_battery_to_house": (8,  "Flow battery to house"),
    "flow_solar_to_house":   (16, "Flow solar to house"),
    "flow_grid_to_battery":  (32, "Flow grid to battery"),
    "flow_battery_to_grid":  (64, "Flow battery to grid"),
}

# Values calculated by this program (not present in the frame)
CALC_SENSORS = {
    "e_load_today":      ("House consumption today (calculated)", "Wh", "energy", "total_increasing"),
    "self_sufficiency":  ("House self-sufficiency today (calculated)", "%", None, "measurement"),
}


def decode_data_frame(frame: bytes) -> dict:
    """Decode a 130-byte data frame. Raises ValueError if it is not one."""
    if len(frame) != FRAME_LEN_DATA or frame[0] != FRAME_TYPE_DATA:
        raise ValueError("not a data frame")
    out = {"serial": frame[1:12].decode("ascii")}
    # Measurement time: Unix seconds that represent the plant's LOCAL time
    ts = struct.unpack_from(">I", frame, 14)[0]
    out["measured_at"] = dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None).isoformat()
    for key, (off, fn, scale, *_rest) in FIELDS.items():
        raw = frame[off] if fn is None else fn(frame, off)
        if scale == -1:          # sign-magnitude, absolute value only
            val = abs(raw)
        elif scale == -2:        # sign-magnitude, consumption written as negative
            val = -raw
        elif scale == 1:
            val = raw
        else:
            val = round(raw / scale, 2)
        out[key] = val
    mask = u16(frame, 114)
    out["flow_mask"] = mask
    for key, (bit, _name) in FLOW_BITS.items():
        out[key] = "ON" if mask & bit else "OFF"
    return out


class DailyEnergy:
    """Integrates the house load over time (Wh today), saved to a file to survive restarts."""

    MAX_GAP = 60  # seconds: data gaps longer than this are not integrated

    def __init__(self, path: str):
        self.path = path
        self.day = dt.date.today().isoformat()
        self.wh = 0.0
        self.last = None
        try:
            with open(path) as fh:
                st = json.load(fh)
            if st.get("day") == self.day:
                self.wh = float(st.get("wh", 0))
        except Exception:
            pass
        self._saved = time.monotonic()

    def add(self, watts: float) -> float:
        now = time.time()
        today = dt.date.today().isoformat()
        if today != self.day:
            self.day, self.wh, self.last = today, 0.0, None
        if self.last is not None:
            gap = now - self.last
            if 0 < gap <= self.MAX_GAP:
                self.wh += max(watts, 0) * gap / 3600.0
        self.last = now
        if time.monotonic() - self._saved > 60:
            self._save()
        return round(self.wh, 1)

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as fh:
                json.dump({"day": self.day, "wh": self.wh}, fh)
            os.replace(tmp, self.path)
            self._saved = time.monotonic()
        except Exception:
            LOG.exception("could not save the energy state")


# --------------------------------------------------------------------------
# Raw recording
# --------------------------------------------------------------------------
class RawRecorder:
    def __init__(self, directory: str, keep_days: int):
        self.dir = directory
        self.keep_days = keep_days
        os.makedirs(directory, exist_ok=True)
        self._day = None
        self._fh = None

    def _file(self):
        today = dt.date.today()
        if today != self._day:
            if self._fh:
                self._fh.close()
            self._day = today
            self._fh = open(os.path.join(self.dir, f"raw-{today.isoformat()}.log"), "a", buffering=1)
            self._cleanup()
        return self._fh

    def _cleanup(self):
        limit = time.time() - self.keep_days * 86400
        for name in os.listdir(self.dir):
            p = os.path.join(self.dir, name)
            if name.startswith("raw-") and os.path.getmtime(p) < limit:
                try:
                    os.remove(p)
                except OSError:
                    pass

    def write(self, direction: str, data: bytes):
        try:
            now = dt.datetime.now().isoformat(timespec="milliseconds")
            self._file().write(f"{now} {direction} {len(data)} {data.hex()}\n")
        except Exception:  # recording must never stop forwarding
            LOG.exception("raw recording error")

    def event(self, text: str):
        try:
            now = dt.datetime.now().isoformat(timespec="milliseconds")
            self._file().write(f"{now} EVT {text}\n")
        except Exception:  # recording must never stop forwarding
            LOG.exception("raw recording error")


# --------------------------------------------------------------------------
# MQTT
# --------------------------------------------------------------------------
class Publisher:
    def __init__(self, cfg):
        self.enabled = cfg.getboolean("mqtt", "enabled", fallback=True) and mqtt is not None
        self.prefix = cfg.get("mqtt", "topic_prefix", fallback="aton")
        self.disc_prefix = cfg.get("mqtt", "discovery_prefix", fallback="homeassistant")
        self.announced = set()
        if not self.enabled:
            LOG.warning("MQTT disabled")
            return
        if hasattr(mqtt, "CallbackAPIVersion"):   # paho-mqtt 2.x
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="aton-bridge", clean_session=True)
        else:                                      # paho-mqtt 1.x (e.g. Debian 12 package)
            self.client = mqtt.Client(client_id="aton-bridge", clean_session=True)
        user = cfg.get("mqtt", "username", fallback="")
        if user:
            self.client.username_pw_set(user, cfg.get("mqtt", "password", fallback=""))
        self.client.will_set(f"{self.prefix}/bridge/status", "offline", retain=True)
        self.client.on_connect = self._on_connect
        self.client.reconnect_delay_set(min_delay=2, max_delay=60)
        self.client.connect_async(cfg.get("mqtt", "host"), cfg.getint("mqtt", "port", fallback=1883), keepalive=60)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            LOG.info("MQTT connected")
            client.publish(f"{self.prefix}/bridge/status", "online", retain=True)
            self.announced.clear()  # publish discovery again after a reconnection
        else:
            LOG.error("MQTT connection refused, code %s (check username/password)", rc)

    def _announce(self, serial):
        if serial in self.announced:
            return
        device = {
            "identifiers": [f"aton_{serial}"],
            "name": f"ATON {serial} (local)",
            "manufacturer": "ATON",
            "model": "Inverter (local readout)",
        }
        state_topic = f"{self.prefix}/{serial}/state"
        for key, (_o, _f, _s, name, unit, dclass, sclass) in FIELDS.items():
            cfg = {
                "name": name,
                "unique_id": f"aton_{serial}_{key}",
                "state_topic": state_topic,
                "value_template": "{{ value_json.%s }}" % key,
                "availability_topic": f"{self.prefix}/bridge/status",
                "device": device,
                "state_class": sclass,
            }
            if unit:
                cfg["unit_of_measurement"] = unit
            if dclass:
                cfg["device_class"] = dclass
            self.client.publish(f"{self.disc_prefix}/sensor/aton_{serial}/{key}/config", json.dumps(cfg), retain=True)
        for key, (name, unit, dclass, sclass) in CALC_SENSORS.items():
            cfg = {
                "name": name,
                "unique_id": f"aton_{serial}_{key}",
                "state_topic": state_topic,
                "value_template": "{{ value_json.%s }}" % key,
                "availability_topic": f"{self.prefix}/bridge/status",
                "device": device,
                "state_class": sclass,
                "unit_of_measurement": unit,
            }
            if dclass:
                cfg["device_class"] = dclass
            self.client.publish(f"{self.disc_prefix}/sensor/aton_{serial}/{key}/config", json.dumps(cfg), retain=True)
        for key, (_bit, name) in FLOW_BITS.items():
            cfg = {
                "name": name,
                "unique_id": f"aton_{serial}_{key}",
                "state_topic": state_topic,
                "value_template": "{{ value_json.%s }}" % key,
                "availability_topic": f"{self.prefix}/bridge/status",
                "device": device,
                "entity_category": "diagnostic",
            }
            self.client.publish(f"{self.disc_prefix}/binary_sensor/aton_{serial}/{key}/config", json.dumps(cfg), retain=True)
        # Inverter connected: ON at every frame, turns OFF by itself after 60 s without frames
        cfg = {
            "name": "Inverter connected",
            "unique_id": f"aton_{serial}_connected",
            "state_topic": f"{self.prefix}/{serial}/connected",
            "device_class": "connectivity",
            "off_delay": 60,
            "device": device,
            "entity_category": "diagnostic",
        }
        self.client.publish(f"{self.disc_prefix}/binary_sensor/aton_{serial}/connected/config", json.dumps(cfg), retain=True)
        # Last frame received: useful as a watchdog in Home Assistant
        cfg = {
            "name": "Inverter last frame",
            "unique_id": f"aton_{serial}_last_frame",
            "state_topic": state_topic,
            "value_template": "{{ value_json.received_at }}",
            "device_class": "timestamp",
            "availability_topic": f"{self.prefix}/bridge/status",
            "device": device,
            "entity_category": "diagnostic",
        }
        self.client.publish(f"{self.disc_prefix}/sensor/aton_{serial}/last_frame/config", json.dumps(cfg), retain=True)
        self.announced.add(serial)

    def publish_frame(self, values: dict, raw: bytes):
        if not self.enabled:
            return
        serial = values["serial"]
        self._announce(serial)
        values = dict(values)
        values["received_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.client.publish(f"{self.prefix}/{serial}/state", json.dumps(values), retain=True)
        self.client.publish(f"{self.prefix}/{serial}/connected", "ON")
        self.client.publish(f"{self.prefix}/{serial}/raw", raw.hex())


# --------------------------------------------------------------------------
# Parsing of the inverter -> cloud stream (on a copy of the data)
# --------------------------------------------------------------------------
class StreamParser:
    def __init__(self, publisher: Publisher, energy: "DailyEnergy"):
        self.buf = b""
        self.pub = publisher
        self.energy = energy

    def feed(self, data: bytes):
        try:
            self.buf += data
            while True:
                m = SERIAL_RE.search(self.buf)
                if not m:
                    self.buf = self.buf[-12:]  # keep a short tail for frames split across reads
                    return
                start = m.start()
                if len(self.buf) - start < FRAME_LEN_DATA:
                    self.buf = self.buf[start:]
                    return
                frame = self.buf[start:start + FRAME_LEN_DATA]
                self.buf = self.buf[start + FRAME_LEN_DATA:]
                values = decode_data_frame(frame)
                e_load = self.energy.add(values["load_power"])
                values["e_load_today"] = e_load
                values["self_sufficiency"] = (
                    round(max(0.0, 100 - values["e_import_today"] / e_load * 100), 1) if e_load > 0 else 100.0)
                LOG.debug("SOC %s%% battery %s W", values["soc"], values["batt_power"])
                self.pub.publish_frame(values, frame)
        except Exception:
            LOG.exception("decoding error (forwarding continues)")
            self.buf = b""


# --------------------------------------------------------------------------
# Proxy
# --------------------------------------------------------------------------
class Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.upstream_host = cfg.get("cloud", "host")
        self.upstream_port = cfg.getint("cloud", "port", fallback=55567)
        self.rec = RawRecorder(cfg.get("bridge", "raw_dir", fallback="/var/lib/aton-bridge"),
                               cfg.getint("bridge", "keep_days", fallback=90))
        self.pub = Publisher(cfg)
        self.energy = DailyEnergy(os.path.join(cfg.get("bridge", "raw_dir", fallback="/var/lib/aton-bridge"),
                                               "energy_state.json"))

    async def _pipe(self, reader, writer, direction, parser=None):
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                writer.write(data)          # forward first...
                await writer.drain()
                self.rec.write(direction, data)   # ...then record
                if parser:
                    parser.feed(data)
        except (ConnectionError, asyncio.IncompleteReadError, OSError) as e:
            LOG.info("%s: connection closed (%s)", direction, e)
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def handle_inverter(self, inv_reader, inv_writer):
        peer = inv_writer.get_extra_info("peername")
        LOG.info("inverter connected from %s", peer)
        allowed = [a.strip() for a in self.cfg.get("bridge", "allowed_sources", fallback="").split(",") if a.strip()]
        if allowed and peer and peer[0] not in allowed:
            LOG.warning("connection refused from %s (not in allowed_sources)", peer)
            inv_writer.close()
            return
        self.rec.event(f"connect {peer[0]}:{peer[1]}")
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(self.upstream_host, self.upstream_port), timeout=15)
        except Exception as e:
            LOG.error("ATON cloud unreachable (%s): closing, the inverter will retry", e)
            self.rec.event(f"cloud_unreachable {e}")
            inv_writer.close()
            return
        parser = StreamParser(self.pub, self.energy)
        t1 = asyncio.create_task(self._pipe(inv_reader, up_writer, "I2C", parser))
        t2 = asyncio.create_task(self._pipe(up_reader, inv_writer, "C2I"))
        done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for w in (inv_writer, up_writer):
            try:
                w.close()
            except Exception:
                pass
        self.rec.event("disconnect")
        LOG.info("inverter session ended")

    async def run(self):
        host = self.cfg.get("bridge", "listen_host", fallback="0.0.0.0")
        port = self.cfg.getint("bridge", "listen_port", fallback=55567)
        server = await asyncio.start_server(self.handle_inverter, host, port)
        LOG.info("listening on %s:%s, forwarding to %s:%s", host, port, self.upstream_host, self.upstream_port)
        async with server:
            await server.serve_forever()


def check_config(cfg) -> list:
    """Return a list of problems with values that still look like the example placeholders."""
    problems = []
    if cfg.get("cloud", "host", fallback="").strip() in ("", "0.0.0.0", "ATON_SERVER_IP"):
        problems.append("[cloud] host: set the IP of the ATON server your inverter connects to")
    if cfg.getboolean("mqtt", "enabled", fallback=True):
        if cfg.get("mqtt", "host", fallback="").strip() in ("", "MQTT_BROKER_IP"):
            problems.append("[mqtt] host: set the IP or hostname of your MQTT broker")
        if cfg.get("mqtt", "password", fallback="") == "CHANGE_ME":
            problems.append("[mqtt] password: replace CHANGE_ME with your MQTT password")
    if cfg.get("bridge", "allowed_sources", fallback="").strip() in ("INVERTER_IP",):
        problems.append("[bridge] allowed_sources: set your inverter's LAN IP (or leave it empty)")
    return problems


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "/etc/aton-bridge/config.ini"
    cfg = configparser.ConfigParser()
    if not cfg.read(path):
        print(f"configuration file not found: {path}", file=sys.stderr)
        sys.exit(1)
    logging.basicConfig(level=cfg.get("bridge", "log_level", fallback="INFO"),
                        format="%(asctime)s %(levelname)s %(message)s")
    problems = check_config(cfg)
    if problems:
        for p in problems:
            LOG.error("configuration: %s", p)
        sys.exit(2)
    if not cfg.get("bridge", "allowed_sources", fallback="").strip():
        LOG.warning("allowed_sources is empty: any device on your network can connect to the bridge")
    asyncio.run(Bridge(cfg).run())


if __name__ == "__main__":
    main()
