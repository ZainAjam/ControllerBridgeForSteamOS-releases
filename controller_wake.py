#!/usr/bin/env python3
"""Controller Wake: turn on the TV (and pick its HDMI input) when a Bluetooth
controller connects, either by talking to a Samsung TV directly or via Home Assistant. Configured entirely from a local web GUI.

Standard library only. Linux/BlueZ (SteamOS) for the Bluetooth watching; the GUI
itself runs anywhere.
"""
import argparse
import base64
import collections
import copy
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import itertools
import json
import logging
import os
import re
import shlex
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get(
    "CONTROLLER_WAKE_CONFIG", Path.home() / ".config/controller-wake/config.json"))
UNIT_NAME = "controller-wake.service"
UNIT_PATH = Path.home() / ".config/systemd/user" / UNIT_NAME
DEFAULT_PORT = 8484
APP_VERSION = "20"  # bump when the GUI and backend change together; the GUI warns if they differ

DEFAULTS = {
    "controller": {"devices": [], "adapter": "", "guide_switch": 1, "cooldown_seconds": 60, "resume_settle_seconds": 5},
    "home_assistant": {"url": "", "token": ""},
    "tv": {"method": "ha", "power_entity": "", "source_entity": "", "source": "", "source_delay": 10, "sleep_off": 1},
    "samsung": {"ip": "", "port": 1516, "token": "", "fingerprint": ""},  # direct control ("IP Remote" on the TV)
    "timing": {"network_wait_seconds": 40, "tv_wait_seconds": 45, "power_retry_seconds": 8, "settle_seconds": 0,
               "input_check_seconds": 2, "input_retries": 3, "input_retry_seconds": 3, "service_retries": 6,
               "service_retry_seconds": 3, "guide_debounce_seconds": 3, "sleep_timeout_seconds": 4},
    "web": {"lan": 0, "salt": "", "password_hash": ""},  # access from other devices on the home network
    "setup": {"done": []},  # checklist items the user ticked (or the app verified)
}

def _t(group, section, key, label, help, rec, lo, hi, unit="s", warn_above=None, warn=""):
    return {"group": group, "section": section, "key": key, "label": label, "help": help,
            "recommended": rec, "min": lo, "max": hi, "unit": unit, "warn_above": warn_above, "warn": warn}


# Every timing the app uses, with the value we recommend. The GUI builds its Timing card from this list.
TIMING_SPEC = [
    _t("Waking up and connecting", "controller", "cooldown_seconds", "Ignore repeat connects for",
       "After the TV sequence runs, further controller connects are ignored for this long. Stops two controllers, or a flaky connection, from running it twice.", 60, 0, 600),
    _t("Waking up and connecting", "controller", "resume_settle_seconds", "Wait after the PC wakes before checking controllers",
       "Gives the controller time to reconnect after the PC resumes from sleep.", 5, 0, 60),
    _t("Waking up and connecting", "timing", "network_wait_seconds", "Longest wait for the network after waking",
       "The network can take a few seconds to come back after sleep. The app checks every second, for up to this long, until it can reach the TV (or Home Assistant).", 40, 0, 300),
    _t("TV power and input", "timing", "tv_wait_seconds", "Longest wait for the TV to turn on",
       "After sending power-on, the app waits for the TV to report on, up to this long, then switches input anyway.", 45, 5, 300),
    _t("TV power and input", "timing", "power_retry_seconds", "Re-send power-on every",
       "If the TV is still off, the power-on command is sent again this often. A TV that was just switched off ignores it for a while.", 8, 2, 60),
    _t("TV power and input", "timing", "settle_seconds", "Pause once the TV reports on, before switching input",
       "A short pause so the TV is ready to accept an input change.", 0, 0, 30),
    _t("TV power and input", "tv", "source_delay", "Fixed delay if the TV's state can't be read",
       "Only used when the app can't tell whether the TV is on. The app then waits this long before switching input.", 10, 0, 120),
    _t("TV power and input", "timing", "input_check_seconds", "Wait before checking the input changed",
       "After switching input, the app waits this long and then checks the TV really is on the chosen input.", 2, 0, 30),
    _t("TV power and input", "timing", "input_retries", "Input switch attempts",
       "If the TV ends up on the wrong input, the app tries again, up to this many times.", 3, 1, 10, unit="tries"),
    _t("TV power and input", "timing", "input_retry_seconds", "Wait between input attempts",
       "Pause before trying the input switch again.", 3, 0, 30),
    _t("TV commands", "timing", "service_retries", "Attempts per command",
       "How many times a failed TV command (power on, switch input) is tried before giving up.", 6, 1, 20, unit="tries"),
    _t("TV commands", "timing", "service_retry_seconds", "Wait between attempts",
       "Pause before a failed TV command is tried again.", 3, 1, 30),
    _t("Guide button", "timing", "guide_debounce_seconds", "Ignore repeat Guide presses for",
       "Stops a double press from sending two TV commands.", 3, 0, 30),
    _t("Sleep", "timing", "sleep_timeout_seconds", "Time allowed to turn the TV off when the PC sleeps",
       "The PC briefly holds off sleeping while the TV-off command is sent. The system forces sleep after about 5 seconds regardless, so keep this at 4 or less.",
       4, 1, 10, warn_above=4, warn="Over 4 seconds is risky: the system forces sleep after about 5, so the TV command may be cut off."),
]
TIMING_BY_KEY = {(t["section"], t["key"]): t for t in TIMING_SPEC}

log = logging.getLogger("controller-wake")
LOG_BUFFER = collections.deque(maxlen=300)


class AppError(Exception):
    """An error whose message is safe and useful to show in the GUI."""


# --------------------------------------------------------------------- config
_config_lock = threading.Lock()
_update_lock = threading.Lock()  # serialises read-modify-write of the config file


def _merge(base, extra):
    for k, v in extra.items():
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            _merge(base[k], v)
        elif k in base:
            base[k] = v
    return base


def load_config():
    cfg = copy.deepcopy(DEFAULTS)
    with _config_lock:
        try:
            raw = json.loads(CONFIG_PATH.read_text())
            old = raw.get("controller", {})
            if old.get("mac") and not old.get("devices"):  # config from the single-controller version
                old["devices"] = [{"mac": old["mac"], "name": old.get("name", "")}]
            _merge(cfg, raw)
        except FileNotFoundError:
            pass
        except json.JSONDecodeError as e:
            log.error("Config file is corrupt (%s); using defaults", e)
    return cfg


def save_config(cfg):
    with _config_lock:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # holds the HA token
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)


MAC_RE = re.compile(r"([0-9A-F]{2}:){5}[0-9A-F]{2}")


def clean_devices(items):
    if not isinstance(items, list):
        raise AppError("Controller list is invalid")
    out, seen = [], set()
    for d in items:
        mac = str(d.get("mac", "")).strip().upper() if isinstance(d, dict) else ""
        if not MAC_RE.fullmatch(mac):
            raise AppError(f"'{mac}' isn't a valid Bluetooth address (expected AA:BB:CC:DD:EE:FF)")
        if mac not in seen:
            seen.add(mac)
            out.append({"mac": mac, "name": str(d.get("name", "")).strip()[:60]})
    return out


def clean_tv_ip(value):
    """Only an address on the local network: the pairing token is never sent anywhere else."""
    try:
        ip = ipaddress.IPv4Address(str(value).strip())
    except ValueError:
        raise AppError("Enter the TV's IP address, for example 192.168.1.50")
    if not ip.is_private:
        raise AppError("The TV's address must be on your local network")
    return str(ip)


def update_config(patch):
    with _update_lock:
        return _update_config(patch)


def _update_config(patch):
    """Validate and apply a partial config from the GUI."""
    cfg = load_config()
    for section, values in patch.items():
        if section not in cfg or not isinstance(values, dict):
            continue
        for key, val in values.items():
            if key not in cfg[section]:
                continue
            if section == "setup":
                continue  # managed through set_done()
            if section == "web":
                continue  # managed through set_web_access(), from this PC only
            if section == "samsung" and key != "ip":
                continue  # set only by pairing with the TV
            if key == "devices":
                cfg[section][key] = clean_devices(val)
                continue
            if isinstance(DEFAULTS[section][key], int):
                try:
                    val = max(0, int(val))
                except (TypeError, ValueError):
                    raise AppError(f"{key.replace('_', ' ')} must be a whole number")
                spec = TIMING_BY_KEY.get((section, key))
                if spec:
                    val = min(spec["max"], max(spec["min"], val))
            else:
                val = str(val).strip()
            if key == "adapter":
                val = val.upper()
                if val and not MAC_RE.fullmatch(val):
                    raise AppError("Bluetooth adapter address is invalid")
            if section == "home_assistant" and key == "token" and not val:
                continue  # blank = keep the stored token (it is never sent to the GUI)
            if section == "tv" and key == "method" and val not in ("ha", "direct"):
                raise AppError("Unknown TV connection type")
            if section == "samsung" and key == "ip":
                val = clean_tv_ip(val) if val else ""
                if val != cfg["samsung"]["ip"]:
                    cfg["samsung"].update(token="", fingerprint="")  # a different TV needs pairing again
            if section == "home_assistant" and key == "url":
                val = val.rstrip("/")
                if val and not re.match(r"^https?://", val):
                    raise AppError("Home Assistant URL must start with http:// or https://")
            cfg[section][key] = val
    save_config(cfg)
    return cfg


def public_config(cfg):
    out = copy.deepcopy(cfg)
    out["home_assistant"]["token_set"] = bool(out["home_assistant"].pop("token"))
    out["samsung"]["paired"] = bool(out["samsung"].pop("token"))
    out["samsung"].pop("fingerprint")
    out["web"] = {"lan": out["web"]["lan"], "password_set": bool(out["web"]["password_hash"])}
    return out


# -------------------------------------------------------------- home assistant
def ha_request(cfg, method, path, body=None, timeout=10):
    ha = cfg["home_assistant"]
    if not ha["url"] or not ha["token"]:
        raise AppError("Set the Home Assistant URL and token first.")
    req = urllib.request.Request(
        ha["url"] + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {ha['token']}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        hint = " (the token is wrong or expired)" if e.code == 401 else ""
        raise AppError(f"Home Assistant returned HTTP {e.code}{hint}")
    except (urllib.error.URLError, OSError) as e:
        raise AppError(f"Can't reach Home Assistant: {getattr(e, 'reason', e)}")


def call_service(cfg, service, data, retries=None):
    domain, name = service.split(".", 1)
    retries = retries or cfg["timing"]["service_retries"]
    for attempt in range(1, retries + 1):
        try:
            ha_request(cfg, "POST", f"/api/services/{domain}/{name}", data)
            log.info("%s %s: ok", service, data.get("source", ""))
            return
        except AppError as e:
            log.warning("%s failed (%d/%d): %s", service, attempt, retries, e)
            if attempt == retries:
                raise
            time.sleep(cfg["timing"]["service_retry_seconds"])


def ha_entities(cfg):
    states = ha_request(cfg, "GET", "/api/states") or []
    return sorted(
        ({"id": s["entity_id"], "name": s.get("attributes", {}).get("friendly_name", ""),
          "state": s.get("state", "")}
         for s in states if s["entity_id"].startswith("media_player.")),
        key=lambda e: e["id"])


def ha_sources(cfg, entity):
    if not entity:
        raise AppError("Choose a TV entity first.")
    state = ha_request(cfg, "GET", f"/api/states/{entity}")
    sources = state.get("attributes", {}).get("source_list") or []
    hdmi = [s for s in sources if "hdmi" in s.lower()]
    return {"hdmi": hdmi, "other": [s for s in sources if s not in hdmi], "state": state.get("state")}


# ---------------------------------------------------------- samsung tv (direct)
# Samsung's "IP Control" (TV setting: IP Remote): JSON-RPC over HTTPS with a self-signed certificate.
# The certificate seen at pairing is pinned, and checked before the token is sent.
SAMSUNG_PORTS = (1516, 1515)  # 2020 and later, then older models
SAMSUNG_INPUTS = ("TV", "HDMI1", "HDMI2", "HDMI3", "HDMI4")
_rpc_ids = itertools.count(1)
_SAMSUNG_SSL_CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
_SAMSUNG_SSL_CTX.check_hostname = False
_SAMSUNG_SSL_CTX.verify_mode = ssl.CERT_NONE


def samsung_rpc(ip, port, method, params=None, token="", fingerprint="", timeout=5):
    """Returns (result, certificate fingerprint)."""
    conn = http.client.HTTPSConnection(ip, port, context=_SAMSUNG_SSL_CTX, timeout=timeout)
    rid = str(next(_rpc_ids))
    body = {"jsonrpc": "2.0", "id": rid, "method": method}
    if token:
        params = {"AccessToken": token, **(params or {})}
    if params:
        body["params"] = params
    try:
        conn.connect()
        seen = hashlib.sha256(conn.sock.getpeercert(True)).hexdigest()
        if fingerprint and seen != fingerprint:
            raise AppError("The TV's security certificate has changed, so nothing was sent. Pair with the TV again.")
        conn.request("POST", "/", json.dumps(body),
                     {"Accept": "application/json", "Content-Type": "application/json"})
        r = conn.getresponse()
        reply = json.loads(r.read(65536) or b"{}")
    except (OSError, http.client.HTTPException) as e:
        raise AppError(f"Can't reach the TV: {e}")
    except ValueError:
        raise AppError("The TV sent a reply the app couldn't read")
    finally:
        conn.close()
    if not isinstance(reply, dict):
        raise AppError("The TV sent a reply the app couldn't read")
    error = reply.get("error") or (reply if "code" in reply else None)  # some errors arrive without an envelope
    if error:
        code = error.get("code")
        if code == -32010 or (code == -32700 and token):
            raise AppError("The TV refused the pairing. Pair with the TV again, and choose Allow on the TV.")
        raise AppError(f"The TV refused {method}: {error.get('message', 'error')} ({code})")
    result = reply.get("result")
    if not isinstance(result, dict):
        raise AppError(f"The TV gave no result for {method}")
    return result, seen


def is_direct(cfg):
    return cfg["tv"]["method"] == "direct"


def tv_call(cfg, method, params=None, timeout=5):
    s = cfg["samsung"]
    if not s["ip"] or not s["token"]:
        raise AppError("Pair with the TV first.")
    return samsung_rpc(s["ip"], s["port"], method, params, s["token"], s["fingerprint"], timeout)[0]


def tv_command(cfg, method, params, retries=None):
    """A command that changes something on the TV, retried like a Home Assistant command."""
    retries = retries or cfg["timing"]["service_retries"]
    what = " ".join(str(v) for v in params.values())
    for attempt in range(1, retries + 1):
        try:
            tv_call(cfg, method, params)
            log.info("TV %s: ok", what)
            return
        except AppError as e:
            log.warning("TV %s failed (%d/%d): %s", what, attempt, retries, e)
            if attempt == retries:
                raise
            time.sleep(cfg["timing"]["service_retry_seconds"])


def direct_input(source):
    name = str(source).upper().replace(" ", "")
    if name not in SAMSUNG_INPUTS:
        raise AppError(f"'{source}' isn't an input the TV accepts. Choose HDMI1 to HDMI4.")
    return name


def pair_tv(ip):
    ip = clean_tv_ip(ip)
    for port in SAMSUNG_PORTS:
        try:
            with socket.create_connection((ip, port), timeout=3):
                break
        except OSError:
            continue
    else:
        raise AppError("The TV isn't accepting connections. Check the address, turn the TV on, and turn on "
                       "IP Remote (Settings > Connection > Network > Expert Settings).")
    log.info("Pairing with the TV: choose Allow on the TV")
    result, seen = samsung_rpc(ip, port, "createAccessToken", timeout=75)
    token = result.get("AccessToken")
    if not token:
        raise AppError("The TV didn't give permission. Try again and choose Allow on the TV.")
    with _update_lock:
        cfg = load_config()
        cfg["samsung"] = {"ip": ip, "port": port, "token": token, "fingerprint": seen}
        cfg["tv"]["method"] = "direct"
        save_config(cfg)
    log.info("Paired with the TV")


# ----------------------------------------------------------------- tv actions
def can_power(cfg):
    if is_direct(cfg):
        return bool(cfg["samsung"]["token"])
    return bool(cfg["tv"]["power_entity"])


def input_entity(cfg):
    """What the input and state are read from: a Home Assistant entity, or the paired TV itself."""
    if is_direct(cfg):
        return "tv" if cfg["samsung"]["token"] else ""
    return cfg["tv"]["source_entity"] or cfg["tv"]["power_entity"]


def power_on(cfg, retries=None):
    if is_direct(cfg):
        tv_command(cfg, "powerControl", {"power": "powerOn"}, retries)
        return
    entity = cfg["tv"]["power_entity"]
    if not entity:
        raise AppError("Choose the TV (power) entity first.")
    call_service(cfg, "media_player.turn_on", {"entity_id": entity}, retries)


def switch_source(cfg, retries=None):
    tv = cfg["tv"]
    entity = input_entity(cfg)
    if not entity or not tv["source"]:
        raise AppError("Pair with the TV and choose an HDMI input first." if is_direct(cfg)
                       else "Choose the input entity and HDMI input first.")
    if is_direct(cfg):
        tv_command(cfg, "inputSourceControl", {"inputSource": direct_input(tv["source"])}, retries)
        return
    call_service(cfg, "media_player.select_source", {"entity_id": entity, "source": tv["source"]}, retries)


def turn_off(cfg, timeout):
    if is_direct(cfg):
        tv_call(cfg, "powerControl", {"power": "powerOff"}, timeout)
    else:
        ha_request(cfg, "POST", "/api/services/media_player/turn_off", {"entity_id": input_entity(cfg)}, timeout=timeout)


def read_tv(cfg, entity, timeout=5):
    """The TV as {"state": ..., "attributes": {"source": ...}}; raises AppError if it can't be read."""
    if not is_direct(cfg):
        return ha_request(cfg, "GET", f"/api/states/{entity}", timeout=timeout) or {}
    end = time.monotonic() + timeout
    if tv_call(cfg, "powerControl", timeout=timeout).get("power") != "powerOn":
        return {"state": "off", "attributes": {}}
    try:
        states = tv_call(cfg, "getTVStates", timeout=max(0.5, end - time.monotonic()))
    except AppError:
        states = {}  # on, but not ready to report its input yet
    return {"state": "on", "attributes": {"source": states.get("inputSource") or ""}}


def wait_for_ha(cfg, seconds=None):
    """After waking from sleep the network can take a few seconds to come back; probe quickly instead of
    waiting out long request timeouts. Returns (reachable, direct_power_result_or_None)."""
    seconds = cfg["timing"]["network_wait_seconds"] if seconds is None else seconds
    end = time.monotonic() + seconds
    direct = is_direct(cfg)
    while True:
        try:
            if direct:
                return True, tv_call(cfg, "powerControl", timeout=1)
            ha_request(cfg, "GET", "/api/", timeout=1)
            return True, None
        except AppError as e:
            if not str(e).startswith("Can't reach"):
                return True, None   # it answered (even with an error), so the network is up
            if time.monotonic() >= end:
                log.warning("%s still not reachable after %ds: %s", "The TV" if direct else "Home Assistant", seconds, e)
                return False, None
            time.sleep(0.25)


def tv_state(cfg, entity):
    """The entity's state, or None if it can't be read."""
    try:
        return read_tv(cfg, entity)
    except AppError:
        return None


def tv_is_up(st):
    return st is not None and st.get("state") not in ("off", "unavailable", "unknown")


def _source_matches(st, target):
    cur = ((st or {}).get("attributes") or {}).get("source")
    return bool(cur and str(cur).lower() == target.lower())


def run_all(cfg):
    tv, tm = cfg["tv"], cfg["timing"]
    if not (can_power(cfg) or tv["source"]):
        raise AppError("Nothing to do: set up the TV and choose an HDMI input first.")
    _, initial_power = wait_for_ha(cfg)
    src_entity = input_entity(cfg)
    initial_st = None
    if tv["source"] and src_entity:
        if is_direct(cfg) and isinstance(initial_power, dict):
            was_up = initial_power.get("power") == "powerOn"
            if was_up:
                try:
                    states = tv_call(cfg, "getTVStates", timeout=5)
                except AppError:
                    states = {}
                initial_st = {"state": "on", "attributes": {"source": states.get("inputSource") or ""}}
        else:
            initial_st = tv_state(cfg, src_entity)
            was_up = tv_is_up(initial_st)
    else:
        was_up = False
    if can_power(cfg) and not (was_up and is_direct(cfg)):
        power_on(cfg)
    if not tv["source"]:
        return
    if was_up:
        if _source_matches(initial_st, tv["source"]):
            log.info("TV is already on %s", tv["source"])
            return
        log.info("TV is already on: switching input now")
    else:
        # Wait until the TV reports it is on instead of a fixed delay; settle briefly once it is.
        end = time.monotonic() + tm["tv_wait_seconds"]
        up, readable, misses = False, False, 0
        last_try = time.monotonic()
        poll_interval = 0.3 if is_direct(cfg) else 1
        st = None
        while time.monotonic() < end:
            st = tv_state(cfg, src_entity)
            readable = readable or st is not None
            misses = 0 if st is not None else misses + 1
            if not readable and misses >= 4 and not is_direct(cfg):
                break   # the TV's state can't be read at all: fall back to the fixed delay below
            if tv_is_up(st):
                up = True
                break
            # A TV that has just been switched off ignores power-on commands for a while: keep asking.
            if can_power(cfg) and time.monotonic() - last_try >= tm["power_retry_seconds"]:
                last_try = time.monotonic()
                log.info("TV still off: sending power-on again")
                try:
                    power_on(cfg, retries=1)
                except AppError:
                    pass
            time.sleep(poll_interval)
        if up:
            if _source_matches(st, tv["source"]):
                log.info("TV is on and already on %s", tv["source"])
                return
            log.info("TV is on: switching input")
            time.sleep(tm["settle_seconds"])
        else:
            log.warning("TV did not report being on within the wait; trying the input switch anyway")
            if not readable and not is_direct(cfg):
                time.sleep(tv["source_delay"])
    for attempt in range(1, tm["input_retries"] + 1):
        switch_source(cfg)
        time.sleep(tm["input_check_seconds"])
        st = tv_state(cfg, src_entity)
        cur = ((st or {}).get("attributes") or {}).get("source")
        if not cur or str(cur).lower() == tv["source"].lower():
            return
        log.warning("TV is on %r, not %r (attempt %d/%d); retrying", cur, tv["source"], attempt, tm["input_retries"])
        time.sleep(tm["input_retry_seconds"])


# ------------------------------------------------------------------- bluetooth
def _run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""


SYS_BLUETOOTH = Path("/sys/class/bluetooth")
BTCTL = ["bluetoothctl"]


def _jv(x):
    """busctl's JSON wraps variants as {"type": ..., "data": ...}."""
    return x.get("data") if isinstance(x, dict) and "data" in x else x


def bt_state():
    """Everything BlueZ knows, in one D-Bus call: {"adapters": [...], "devices": [...]}. None if it can't be read."""
    if not shutil.which("busctl"):
        return None
    try:
        r = subprocess.run(["busctl", "--system", "--json=short", "call", "org.bluez", "/",
                            "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode:
            return None
        objs = json.loads(r.stdout)["data"][0]
        adapters, devices = {}, []
        for path, ifaces in objs.items():
            a = ifaces.get("org.bluez.Adapter1")
            if a is not None:
                adapters[path] = {"path": path, "hci": path.rsplit("/", 1)[-1],
                                  "address": str(_jv(a.get("Address", ""))).upper(),
                                  "powered": bool(_jv(a.get("Powered", False)))}
            d = ifaces.get("org.bluez.Device1")
            if d is not None:
                devices.append({
                    "adapter_path": _jv(d.get("Adapter", "")), "mac": str(_jv(d.get("Address", ""))).upper(),
                    "name": str(_jv(d.get("Alias") or d.get("Name") or "")),
                    "paired": bool(_jv(d.get("Paired", False))), "connected": bool(_jv(d.get("Connected", False))),
                    "trusted": bool(_jv(d.get("Trusted", False))),
                    "wake_allowed": _jv(d["WakeAllowed"]) if "WakeAllowed" in d else None})
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None
    for d in devices:
        d["adapter"] = adapters.get(d["adapter_path"], {}).get("address", "")
    return {"adapters": sorted(adapters.values(), key=lambda a: a["hci"]), "devices": devices}


def _hci_device_path(hci):
    try:
        return (SYS_BLUETOOTH / hci / "device").resolve()
    except OSError:
        return None


def _adapter_hw(hci):
    """Hardware facts from sysfs: is it a USB dongle or built in, and is it behind a hub?"""
    info = {"usb": False, "wake_capable": None, "kind": "other", "behind_hub": False, "vendor": "", "product": "", "label": ""}
    dev = _hci_device_path(hci)
    while dev is not None and dev != dev.parent and str(dev) != "/sys":
        if (dev / "idVendor").exists():
            def rd(name):
                try:
                    return (dev / name).read_text().strip()
                except OSError:
                    return ""
            info.update(usb=True, wake_capable=(dev / "power/wakeup").exists(), vendor=rd("idVendor"), product=rd("idProduct"), label=rd("product"),
                        kind={"removable": "dongle", "fixed": "built-in"}.get(rd("removable"), "unknown"),
                        behind_hub="." in dev.name)  # USB port path like 1-4.2 means port 2 of a hub
            return info
        dev = dev.parent
    return info


def bt_adapters():
    st = bt_state()
    if st:
        base = st["adapters"]
    elif SYS_BLUETOOTH.exists():
        base = [{"hci": p.name, "address": "", "powered": None, "path": f"/org/bluez/{p.name}"}
                for p in sorted(SYS_BLUETOOTH.glob("hci*"))]
    else:
        base = []
    return [{**a, **_adapter_hw(a["hci"])} for a in base]


def resolve_adapter(cfg):
    """The adapter to use: the one the user chose, or the only one. Raises AppError if it's ambiguous."""
    ads = bt_adapters()
    chosen = cfg["controller"]["adapter"]
    if chosen:
        for a in ads:
            if a["address"] == chosen:
                return a
        raise AppError("The Bluetooth adapter you chose isn't plugged in any more. Choose one under 1. Controllers.")
    if len(ads) == 1:
        return ads[0]
    if not ads:
        raise AppError("No Bluetooth adapter found. Plug in the USB Bluetooth adapter that came with the controller.")
    raise AppError("This PC has more than one Bluetooth adapter. Choose which one to use under 1. Controllers "
                   "(the USB adapter that came with the controller is usually the best choice).")


def bluetooth_devices():
    st = bt_state()
    if st is not None:
        by_path = {a["path"]: a for a in st["adapters"]}
        out = [{"mac": d["mac"], "name": d["name"], "paired": d["paired"], "connected": d["connected"],
                "trusted": d["trusted"], "adapter": d["adapter"], "hci": by_path.get(d["adapter_path"], {}).get("hci", "")}
               for d in st["devices"] if d["paired"] or d["name"].replace("-", ":").upper() != d["mac"]]
        out.sort(key=lambda d: (not d["connected"], not d["paired"], d["name"].lower()))
        return out
    devices = []
    for line in _run(["bluetoothctl", "devices"]).splitlines()[:60]:
        m = re.match(r"Device\s+((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\s+(.*)", line)
        if not m:
            continue
        mac, name = m.group(1).upper(), m.group(2)
        info = _run(["bluetoothctl", "info", mac])
        paired = "Paired: yes" in info
        if not paired and name.replace("-", ":").upper() == mac:
            continue  # unnamed nearby device (phones, beacons...)
        devices.append({"mac": mac, "name": name, "paired": paired, "connected": "Connected: yes" in info,
                        "trusted": "Trusted: yes" in info, "adapter": "", "hci": ""})
    devices.sort(key=lambda d: (not d["connected"], not d["paired"], d["name"].lower()))
    return devices


def connected_targets(macs):
    """Return the subset of MAC addresses currently connected, using a single D-Bus query when possible."""
    st = bt_state()
    if st is not None:
        up = {d["mac"] for d in st["devices"] if d["connected"]}
        return [m for m in macs if m in up]
    return [m for m in macs if "Connected: yes" in _run(["bluetoothctl", "info", m])]


def is_connected(mac):
    return bool(connected_targets([mac]))


def _wake_nodes(hci):
    """(name, state) for every device from the Bluetooth adapter up to the root that has a wake switch."""
    dev = _hci_device_path(hci)
    nodes = []
    while dev is not None and dev != dev.parent and str(dev) != "/sys":
        f = dev / "power/wakeup"
        try:
            if f.exists():
                nodes.append((dev.name, f.read_text().strip()))
        except OSError:
            pass
        dev = dev.parent
    return nodes


def wake_status(cfg):
    macs = " ".join(d["mac"] for d in cfg["controller"]["devices"]) or "AA:BB:CC:DD:EE:FF"
    script = f"sudo bash '{APP_DIR / 'enable-bt-wake.sh'}'"
    try:
        ad = resolve_adapter(cfg)
    except AppError as e:
        return {"supported": False, "enabled": None, "command": f"{script} {macs}", "detail": str(e)}
    cmd = f"{script} --adapter {ad['hci']} {macs}"
    if ad.get("wake_capable") is False:
        return {"supported": False, "enabled": None, "command": cmd,
                "detail": f"{ad['hci']} ({ad.get('label') or 'USB adapter'}) can't wake the PC: it doesn't support USB remote wake-up, "
                          "so no setting can fix it. Use an adapter that can (for example the PC's built-in Bluetooth, or a different dongle)."}
    nodes = _wake_nodes(ad["hci"])
    if not nodes:
        return {"supported": False, "enabled": None, "command": cmd,
                "detail": f"{ad['hci']} has no wake support (or this isn't Linux)."}
    off = [name for name, state in nodes if state != "enabled"]
    notes = []
    try:
        notes.append("Sleep mode: " + Path("/sys/power/mem_sleep").read_text().strip() + ".")
    except OSError:
        pass
    st = bt_state()
    if st:
        for d in cfg["controller"]["devices"]:
            if any(x["mac"] == d["mac"] and x["adapter"] == ad["address"] and x["wake_allowed"] is False for x in st["devices"]):
                off.append(f"{d['name'] or d['mac']} (BlueZ WakeAllowed)")
    head = ("Still off: " + ", ".join(off) + ".") if off else \
        f"Wake is on for all {len(nodes)} devices between {ad['hci']} and the CPU."
    return {"supported": True, "enabled": not off, "command": cmd, "detail": f"{head} {' '.join(notes)}".strip()}


# ------------------------------------------------------------ setup actions
RULES_PATH = Path("/etc/udev/rules.d/90-bluetooth-wake.rules")
OLD_GAME_ENTRY = Path.home() / ".local/share/applications/controller-wake-gamemode.desktop"  # from older versions
MENU_ENTRY = Path.home() / ".local/share/applications/controller-wake.desktop"
INSTALL_DIR = Path.home() / ".local/share/controller-wake"


def _bt(*args, timeout=15):
    try:
        r = subprocess.run([*BTCTL, *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise AppError("bluetoothctl isn't installed on this system.")
    except subprocess.TimeoutExpired:
        raise AppError("Bluetooth didn't respond in time.")
    return (r.stdout + r.stderr).strip()


def _bt_session(addr, steps):
    """Drive one interactive bluetoothctl so commands go to a specific adapter.
    steps: (command, wait) or (command, predicate, max_wait); wait is seconds, or a function polled until true."""
    try:
        p = subprocess.Popen(BTCTL, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    except FileNotFoundError:
        raise AppError("bluetoothctl isn't installed on this system.")
    out = []
    threading.Thread(target=lambda: out.extend(line.rstrip() for line in p.stdout), daemon=True).start()

    def send(cmd):
        try:
            p.stdin.write(cmd + "\n")
            p.stdin.flush()
        except OSError:
            pass
    try:
        if addr:
            send(f"select {addr}")
            time.sleep(0.6)
        for step in steps:
            send(step[0])
            if callable(step[1]):
                end = time.monotonic() + (step[2] if len(step) > 2 else 30)
                while time.monotonic() < end and not step[1]():
                    time.sleep(0.5)
            else:
                time.sleep(step[1])
        send("quit")
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass
    finally:
        if p.poll() is None:
            p.kill()
    return "\n".join(out)


def _multi(adapter):
    return adapter is not None and len(bt_adapters()) > 1


def _adapter_powered(adapter):
    st = bt_state()
    if st and adapter:
        return any(a["path"] == adapter["path"] and a["powered"] for a in st["adapters"])
    return bt_adapter()["powered"]


def bt_adapter():
    out = _run(["bluetoothctl", "show"])
    if "Controller" not in out:
        return {"present": False, "powered": False}
    return {"present": True, "powered": "Powered: yes" in out}


def bt_power_on(adapter=None):
    _run(["rfkill", "unblock", "bluetooth"])
    if _multi(adapter):
        _bt_session(adapter["address"], [("power on", 1)])
    else:
        _bt("power", "on")
    if not _adapter_powered(adapter):
        raise AppError("Couldn't turn Bluetooth on. Check it is enabled in the BIOS (or plug in the USB adapter).")


def bt_scan(seconds=8, adapter=None):
    if not _adapter_powered(adapter):
        bt_power_on(adapter)
    log.info("Scanning for Bluetooth devices on %s (%ds)...", adapter["hci"] if adapter else "default adapter", seconds)
    if _multi(adapter):
        _bt_session(adapter["address"], [("scan on", seconds), ("scan off", 0.5)])
    else:
        try:
            subprocess.run([*BTCTL, "--timeout", str(seconds), "scan", "on"],
                           capture_output=True, text=True, timeout=seconds + 10)
        except FileNotFoundError:
            raise AppError("bluetoothctl isn't installed on this system.")
        except subprocess.TimeoutExpired:
            pass
    return bluetooth_devices()


def bt_pair(mac, adapter=None):
    mac = str(mac).upper()
    if not MAC_RE.fullmatch(mac):
        raise AppError("Invalid Bluetooth address.")
    if not _adapter_powered(adapter):
        bt_power_on(adapter)
    log.info("Pairing %s on %s...", mac, adapter["hci"] if adapter else "the default adapter")

    def paired():
        st = bt_state()
        return bool(st) and any(d["mac"] == mac and d["paired"] and (adapter is None or d["adapter_path"] == adapter["path"])
                                for d in st["devices"])
    if _multi(adapter):
        _bt_session(adapter["address"], [("agent on", 0.3), ("default-agent", 0.3), (f"pair {mac}", paired, 45),
                                         (f"trust {mac}", 0.6), (f"wake {mac} on", 0.6), (f"connect {mac}", 5)])
        ok = paired()
    else:
        _bt("pair", mac, timeout=45)
        ok = "Paired: yes" in _bt("info", mac)
        if ok:
            _bt("trust", mac)
            _bt("wake", mac, "on")      # lets it wake the PC; older BlueZ has no such command, which is fine
            _bt("connect", mac, timeout=20)
    if not ok:
        raise AppError("Pairing failed. Put the controller into Bluetooth pairing mode (see its manual; hold the pairing "
                       "button for 3 seconds), click Scan again, and retry straight away.")
    log.info("Paired and trusted %s", mac)


def bt_unpair_others(mac, keep):
    """Remove the controller from every adapter except `keep`, so it reconnects to the right one."""
    st = bt_state()
    if not st:
        raise AppError("Couldn't read the Bluetooth state.")
    by_path = {a["path"]: a for a in st["adapters"]}
    n = 0
    for d in st["devices"]:
        if d["mac"] == mac and d["adapter_path"] != keep["path"] and d["adapter_path"] in by_path:
            _bt_session(by_path[d["adapter_path"]]["address"], [(f"remove {mac}", 1.5)])
            log.info("Removed %s from %s", mac, by_path[d["adapter_path"]]["hci"])
            n += 1
    return n


def enable_wake_privileged(cfg):
    """Run enable-bt-wake.sh as root via polkit (shows the desktop's password prompt)."""
    macs = [d["mac"] for d in cfg["controller"]["devices"]]
    if not macs:
        raise AppError("Add at least one controller first.")
    ad = resolve_adapter(cfg)
    pk = shutil.which("pkexec")
    if not pk:
        raise AppError("This system has no pkexec, so the app can't ask for your password. "
                       "Run the command shown in the checklist in a terminal instead.")
    log.info("Asking for permission to enable wake-from-sleep on %s...", ad["hci"])
    try:
        r = subprocess.run([pk, shutil.which("bash") or "/bin/bash", str(APP_DIR / "enable-bt-wake.sh"),
                            "--adapter", ad["hci"], *macs], capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        raise AppError("Timed out waiting for the password prompt. It appears on the desktop, not in Game Mode.")
    out = (r.stdout + r.stderr).strip()
    for line in out.splitlines():
        log.info("wake setup: %s", line)
    if r.returncode in (126, 127):
        raise AppError("The password prompt was cancelled or authentication failed. If you have never set a password "
                       "for this user, open a terminal, run `passwd`, then try again.")
    if r.returncode:
        raise AppError("The setup script failed: " + out[-300:])


def net_interfaces():
    base = Path("/sys/class/net")
    out = []
    if not base.exists():
        return out
    for p in sorted(base.iterdir()):
        try:
            if (p / "device").exists() and not (p / "wireless").exists() and (p / "type").read_text().strip() == "1":
                out.append({"name": p.name, "mac": (p / "address").read_text().strip().upper()})
        except OSError:
            pass
    return out


def _set_wol(mode):
    for row in _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"]).splitlines():
        parts = row.split(":")
        if len(parts) >= 4 and parts[1] == "ethernet" and parts[2] == "connected" and parts[3]:
            dev, conn = parts[0], ":".join(parts[3:])
            r = subprocess.run(["nmcli", "connection", "modify", conn, "802-3-ethernet.wake-on-lan", mode],
                               capture_output=True, text=True, timeout=15)
            if r.returncode:
                raise AppError("NetworkManager refused: " + (r.stderr.strip() or "unknown error"))
            subprocess.run(["nmcli", "device", "reapply", dev], capture_output=True, text=True, timeout=15)
            return dev, conn
    raise AppError("No connected wired network found. Plug in Ethernet; Wi-Fi can't reliably wake a sleeping PC.")


def enable_wol():
    if not shutil.which("nmcli"):
        raise AppError("NetworkManager (nmcli) wasn't found. In a terminal run: sudo ethtool -s <interface> wol g")
    dev, conn = _set_wol("magic")
    log.info("Wake-on-LAN enabled for %s (%s)", conn, dev)
    return f"Wake-on-LAN enabled for {conn} ({dev})."


def set_done(item, flag):
    with _update_lock:
        cfg = load_config()
        done = set(cfg["setup"]["done"])
        (done.add if flag else done.discard)(item)
        cfg["setup"]["done"] = sorted(done)
        save_config(cfg)


def build_checks(cfg, last_resume=None):
    """The setup checklist: what is done, what the app can do, and what only the user can do."""
    done = set(cfg["setup"]["done"])
    devs = cfg["controller"]["devices"]
    ha, tv = cfg["home_assistant"], cfg["tv"]
    checks = []

    def add(id, title, ok, detail="", steps=None, action=None, manual=False, optional=False, link=None, command=None):
        if manual:
            ok = id in done
        checks.append({"id": id, "title": title, "status": "ok" if ok else ("manual" if manual else "todo"),
                       "detail": detail, "steps": steps or [], "action": action, "manual": manual,
                       "optional": optional, "link": link, "command": command})

    missing = [t for t in ("bluetoothctl", "dbus-monitor") if not shutil.which(t)]
    add("tools", "Bluetooth tools are installed", not missing,
        ("Missing: " + ", ".join(missing)) if missing else "",
        ["SteamOS normally includes bluetoothctl and dbus-monitor, so this is unusual.",
         "In a terminal run: sudo steamos-readonly disable && sudo pacman -S --needed bluez-utils dbus && sudo steamos-readonly enable",
         "Then press Recheck."])

    ads = bt_adapters()
    st = bt_state()
    try:
        chosen, amsg = resolve_adapter(cfg), ""
    except AppError as e:
        chosen, amsg = None, str(e)
    kinds = {"dongle": "USB dongle", "built-in": "built-in", "unknown": "USB adapter"}
    listing = "; ".join(
        f"{a['hci']} = {kinds.get(a['kind'], 'adapter')}{' (' + a['label'] + ')' if a['label'] else ''}"
        f"{', behind a USB hub' if a['behind_hub'] else ''}{', switched off' if a['powered'] is False else ''}" for a in ads)
    problems = [] if ads else ["No Bluetooth adapter was found."]
    if ads and chosen is None:
        problems.append(amsg)
    if chosen:
        if chosen.get("wake_capable") is False:
            problems.append(f"{chosen['hci']} can't wake the PC from sleep (this adapter doesn't support USB remote wake-up). "
                            "Choose a different adapter, such as the built-in Bluetooth, or use a different dongle.")
        if chosen["powered"] is False:
            problems.append(f"{chosen['hci']} is switched off.")
        if chosen["behind_hub"]:
            problems.append("It looks plugged into a USB hub. HORI advises against hubs, and hubs often lose power while the "
                            "PC sleeps. Use a USB port directly on the back of the PC.")
    tip = ("Tip: the USB adapter that came with the controller is usually the best choice for waking the PC."
           if chosen and chosen["kind"] == "built-in" and any(a["kind"] == "dongle" for a in ads) else "")
    add("adapter", "Bluetooth adapter is chosen and ready", bool(ads) and chosen is not None and not problems,
        " ".join(x for x in [listing + "." if listing else "", *problems, tip] if x),
        ["Plug the USB Bluetooth adapter that came with the controller straight into a USB port on the back of the PC, not a hub.",
         "If the PC also has built-in Bluetooth, pick the USB adapter under Bluetooth adapter in 1. Controllers.",
         "Make sure Bluetooth is enabled in the BIOS. If an adapter is switched off, press the button or run `rfkill unblock bluetooth`."],
        action={"label": "Turn Bluetooth on", "endpoint": "/api/bt/power", "body": {}}
        if any(a["powered"] is False for a in ads) else None)

    def paired_on(mac):
        if st is None:
            return "Paired: yes" in _run(["bluetoothctl", "info", mac])
        return any(d["mac"] == mac and d["paired"] and (chosen is None or not chosen["address"] or d["adapter"] == chosen["address"])
                   for d in st["devices"])

    def elsewhere(mac):
        return st is not None and chosen is not None and bool(chosen["address"]) and any(
            d["mac"] == mac and d["paired"] and d["adapter"] != chosen["address"] for d in st["devices"])
    unpaired = [d["name"] or d["mac"] for d in devs if not paired_on(d["mac"])]
    dups = [d["name"] or d["mac"] for d in devs if elsewhere(d["mac"])]
    add("controllers", "Controllers are paired on the chosen adapter", bool(devs) and not unpaired and not dups,
        " ".join(x for x in [
            "No controllers added yet." if not devs else "",
            ("Not paired: " + ", ".join(unpaired) + ".") if unpaired else "",
            ("Also paired with another adapter: " + ", ".join(dups) + ". It may reconnect there instead. "
             "Use Remove from other adapters under 1. Controllers.") if dups else ""] if x)
        or f"{len(devs)} controller(s) paired.",
        ["Put the controller into Bluetooth pairing mode (see its manual; hold the pairing button for 3 seconds).",
         "Under 1. Controllers, click Scan for controllers, choose it, and click Pair & add.",
         "If it was previously paired to the PC's built-in Bluetooth, click Remove from other adapters so it reconnects to the USB adapter."])

    if is_direct(cfg):
        paired = bool(cfg["samsung"]["token"])
        ok, detail = False, "Not paired yet."
        if paired:
            try:
                st_tv = read_tv(cfg, "tv", timeout=4)
                ok = True
                detail = "The TV is off (standby)." if st_tv["state"] == "off" else \
                         f"The TV is on {st_tv['attributes']['source'] or 'an unknown input'}."
            except AppError as e:
                detail = str(e)
        add("tvlink", "Paired with the TV", ok, detail,
            ["On the TV: Settings > Connection > Network > Expert Settings > turn on IP Remote (menu names vary by model year).",
             "Under 2. TV connection, enter the TV's IP address, click Pair with TV, and choose Allow on the TV.",
             "Reserve that IP address for the TV in your router, so it doesn't change."])
        add("tv", "HDMI input chosen", paired and tv["source"].upper().replace(" ", "") in SAMSUNG_INPUTS, "",
            ["Under 3. TV, click the HDMI input your PC is on.",
             "Use the Test buttons to confirm, then Save."])
    else:
        ha_ok, ha_detail = False, ""
        if ha["url"] and ha["token"]:
            try:
                ha_request(cfg, "GET", "/api/", timeout=4)
                ha_ok = True
            except AppError as e:
                ha_detail = str(e)
        else:
            ha_detail = "URL or token not set."
        add("ha", "Connected to Home Assistant", ha_ok, ha_detail,
            ["In Home Assistant, open your profile (bottom-left) and go to the Security tab (the link below opens it).",
             "Scroll to Long-lived access tokens, click Create token, give it any name, and copy it. It is shown only once.",
             "Paste the Home Assistant URL and the token into 2. TV connection and click Connect."],
            link={"label": "Open Home Assistant token page", "url": ha["url"] + "/profile/security"} if ha["url"] else None)

        add("tv", "TV and HDMI input chosen", bool(tv["power_entity"] and tv["source"]), "",
            ["Under 3. TV, pick the TV from the list of media players.",
             "Click the HDMI input your PC is on (for Samsung, pick the SmartThings player to see HDMI1, HDMI2...).",
             "Use the Test buttons to confirm, then Save."])

        add("tv_settings", "TV is set up to be switched on remotely", False,
            "", ["On the Samsung TV: Settings > General > Network > Expert Settings > turn on Power On with Mobile (menu names vary by model year).",
                 "Connect the TV with Ethernet if you can; Wi-Fi often can't wake it from standby.",
                 "In Home Assistant, add the Samsung TV integration (powers on via Wake-on-LAN) and the SmartThings integration (switches HDMI inputs).",
                 "Tick the box when done."], manual=True)

    enabled, linger, active = autostart_enabled(), linger_enabled(), service_active()
    add("autostart", "Runs in the background in both Desktop and Game Mode", enabled and linger,
        f"Background service: {'running' if active else 'not running'}. Starts at boot: {'yes' if enabled else 'no'}. "
        f"Keeps running when you switch modes: {'yes' if linger else 'no'}.",
        ["Press the button. The app installs one background service that starts when the PC boots and keeps running "
         "through every switch between Desktop Mode and Game Mode.",
         f"If it can't enable that by itself, run once in a terminal: sudo loginctl enable-linger {getpass.getuser()}",
         "If it says the service is not running, run: journalctl --user -u controller-wake -n 30 and check the error.",
         "Opening or closing this window never affects the service."],
        action={"label": "Run in both modes", "endpoint": "/api/autostart", "body": {"enable": True}})

    w = wake_status(cfg)
    rules_ok = RULES_PATH.exists()
    wake_ok = bool(devs) and w["supported"] and bool(w["enabled"]) and rules_ok
    detail = w["detail"] + ("" if rules_ok or not w["supported"] else
                            " The saved boot rules are missing (an OS update can remove them), so run it again.")
    add("wake_linux", "PC is allowed to wake from the controller", wake_ok,
        ("Add a controller first. " if not devs else "") + detail,
        ["Press Enable now. A password prompt appears on the desktop (not in Game Mode) and the app applies the settings.",
         "If there's no prompt or it fails: open a terminal, run `passwd` once if you've never set a password, then run the command below.",
         "If it says no wake-capable device was found, this hardware can't wake from Bluetooth: use the Wake-on-LAN fallback under Access & system."],
        action={"label": "Enable now (asks for your password)", "endpoint": "/api/setup/wake", "body": {}},
        command=w["command"])

    add("bios", "BIOS allows waking from USB/Bluetooth", False, "",
        ["Restart the PC and open the BIOS (usually by tapping Del or F2 at startup).",
         "Look for options named something like: Wake on USB, USB Wake Support, Wake on Bluetooth, or USB Power in S3. Set them to Enabled.",
         "If you see ErP, EuP or Deep Sleep power saving, turn it off: it cuts power to USB while the PC sleeps.",
         "Save and exit, then tick the box."], manual=True)

    rd = ""
    if last_resume:
        rd = (f"Last wake from sleep: {last_resume['time']}, "
              + ("controller reconnected." if last_resume["connected"] else "no controller was connected."))
    add("wake_test", "Wake test passed", False, rd or "Not tested yet.",
        ["Finish the steps above first.",
         "Put the PC to sleep (Application menu > Leave > Sleep). Wait about 15 seconds.",
         "Press your controller's Home/Steam button. The PC should wake and the TV should turn on.",
         "This item turns green by itself when the app sees the PC wake with a controller connected.",
         "If the PC stays asleep: try another controller button, or pair a Bluetooth keyboard and try waking with that. "
         "If the keyboard works but the controller doesn't, the controller can't wake the PC; use the Wake-on-LAN fallback under Access & system."],
        manual=True)
    checks[-1]["status"] = "ok" if "wake_test" in done else "todo"
    checks[-1]["manual"] = False

    return checks


# -------------------------------------------------------------------- watcher
GUIDE_BUTTON = 12   # joydev index of BTN_MODE: the Steam/Guide button on the HORIPAD
MATCH_RULES = [
    "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties',"
    "member='PropertiesChanged',arg0='org.bluez.Device1'",
    "type='signal',interface='org.freedesktop.login1.Manager',member='PrepareForSleep'",
]
PATH_RE = re.compile(r"path=(/org/bluez/\S+?/dev_([0-9A-Fa-f_]{17}))[;\s]")
BOOL_RE = re.compile(r"boolean (true|false)")


def parse_events(lines):
    """Yield (mac, connected) from dbus-monitor output, and ("resume", True) after wake."""
    mac, want_bool, in_sleep = None, False, False
    for line in lines:
        if "member=PrepareForSleep" in line:
            in_sleep = True
            continue
        if in_sleep:
            b = BOOL_RE.search(line)
            if b:
                in_sleep = False
                yield ("resume" if b.group(1) == "false" else "sleep"), True
            continue
        m = PATH_RE.search(line)
        if m and "member=PropertiesChanged" in line:
            mac, want_bool = m.group(2).replace("_", ":").upper(), False
            continue
        if 'string "Connected"' in line:
            want_bool = True
            continue
        if want_bool:
            b = BOOL_RE.search(line)
            if b and mac:
                yield mac, b.group(1) == "true"
                want_bool = False


class Watcher(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.status = "Starting"
        self.connected = {}  # mac -> bool
        self.events = {}     # mac -> {state, time} of the last connect/disconnect seen
        self.last_trigger = None
        self.last_result = None
        self.last_resume = None
        self._last = None
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()   # held while the TV sequence is running
        self._inhibit = None                # systemd "delay sleep" lock, so the TV command can go out first
        self._guide_last = 0.0

    def trigger(self, reason):
        cfg = load_config()
        with self._lock:
            cooldown = cfg["controller"]["cooldown_seconds"]
            if self._last is not None and time.monotonic() - self._last < cooldown:
                log.info("%s ignored (cooldown)", reason)
                return
            self._last = time.monotonic()
        self.last_trigger = time.strftime("%H:%M:%S")
        log.info("%s: waking TV", reason)
        try:
            with self._run_lock:
                run_all(cfg)
            self.last_result = "ok"
        except AppError as e:
            self.last_result = f"failed: {e}"
            log.error("TV wake failed: %s", e)

    def guide_pressed(self, name):
        """The Steam/Guide button was pressed: make sure the TV is on the PC's input."""
        cfg = load_config()
        tv = cfg["tv"]
        if not cfg["controller"]["guide_switch"] or not tv["source"] or not input_entity(cfg):
            return
        if time.monotonic() - self._guide_last < cfg["timing"]["guide_debounce_seconds"]:
            return
        self._guide_last = time.monotonic()
        if not self._run_lock.acquire(blocking=False):
            log.info("Guide button: TV sequence already running")
            return
        try:
            st = tv_state(cfg, input_entity(cfg))
            if st is not None and not tv_is_up(st):
                log.info("Guide button (%s): TV is off, turning it on", name)
                run_all(cfg)
            elif st is not None and str((st.get("attributes") or {}).get("source") or "").lower() == tv["source"].lower():
                log.info("Guide button (%s): TV is already on %s", name, tv["source"])
            else:
                log.info("Guide button (%s): switching TV to %s", name, tv["source"])
                switch_source(cfg)
            self.last_trigger = time.strftime("%H:%M:%S")
            self.last_result = "ok"
        except AppError as e:
            self.last_result = f"failed: {e}"
            log.error("Guide button: TV switch failed: %s", e)
        finally:
            self._run_lock.release()

    def _take_inhibit(self):
        """Ask the system to wait briefly before sleeping, so we can turn the TV off first."""
        if self._inhibit is not None and self._inhibit.poll() is None:
            return
        if not shutil.which("systemd-inhibit") or not load_config()["tv"]["sleep_off"]:
            self._inhibit = None
            return
        try:
            self._inhibit = subprocess.Popen(
                ["systemd-inhibit", "--what=sleep", "--mode=delay", "--who=Controller Wake",
                 "--why=Turning the TV off before the PC sleeps", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self._inhibit = None

    def _release_inhibit(self):
        p, self._inhibit = self._inhibit, None
        if p is not None:
            try:
                p.stdin.close()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def going_to_sleep(self):
        """The PC is about to sleep: turn the TV off if it is showing this PC."""
        started = time.monotonic()
        with self._lock:
            self._last = None   # the monotonic clock stops while asleep, so a sleep must reset the repeat-connect cooldown
        try:
            cfg = load_config()
            tv = cfg["tv"]
            entity = input_entity(cfg)
            if not tv["sleep_off"] or not tv["source"] or not entity:
                return
            budget = cfg["timing"]["sleep_timeout_seconds"]
            st = read_tv(cfg, entity, timeout=max(1, budget / 2))
            cur = str(((st or {}).get("attributes") or {}).get("source") or "")
            if not tv_is_up(st):
                log.info("PC sleeping: TV is already off")
            elif cur.lower() != tv["source"].lower():
                log.info("PC sleeping: TV is on %s, not %s, so leaving it on", cur or "another input", tv["source"])
            else:
                turn_off(cfg, max(1, budget - (time.monotonic() - started)))
                log.info("PC sleeping: TV turned off (%.1fs)", time.monotonic() - started)
        except AppError as e:
            log.warning("PC sleeping: couldn't turn the TV off: %s", e)
        finally:
            self._release_inhibit()

    def watch_buttons(self):
        """Read the Steam/Guide button (joystick button 12) from each configured controller."""
        reading = set()

        def read(node, mac, name):
            try:
                fd = os.open(node, os.O_RDONLY)
                log.info("Listening for the Guide button on %s (%s)", name, node)
                try:
                    while True:
                        data = os.read(fd, 8 * 16)
                        if not data:
                            break
                        for i in range(0, len(data) - 7, 8):
                            _t, value, kind, number = struct.unpack("IhBB", data[i:i + 8])
                            if kind == 1 and number == GUIDE_BUTTON and value == 1:
                                self.guide_pressed(name)
                finally:
                    os.close(fd)
            except OSError:
                pass
            finally:
                reading.discard(node)

        while True:
            try:
                targets = {d["mac"].lower(): d["name"] or d["mac"] for d in load_config()["controller"]["devices"]}
                for js in sorted(Path("/sys/class/input").glob("js*")):
                    node = f"/dev/input/{js.name}"
                    try:
                        uniq = (js / "device/uniq").read_text().strip().lower()
                    except OSError:
                        continue
                    if uniq in targets and node not in reading:
                        reading.add(node)
                        threading.Thread(target=read, args=(node, uniq, targets[uniq]), daemon=True).start()
            except Exception as e:  # never let this thread die
                log.debug("button watcher: %s", e)
            time.sleep(2)

    def _handle_resume(self, targets, settle_seconds):
        """Poll for a reconnected controller after resume so we trigger immediately instead of waiting a fixed delay."""
        end = time.monotonic() + settle_seconds
        up = []
        while True:
            up = connected_targets(targets)
            if up or time.monotonic() >= end:
                break
            time.sleep(0.2)
        for m in targets:
            self.connected[m] = m in up
        self.last_resume = {"time": time.strftime("%H:%M:%S"), "connected": [targets[m] for m in up]}
        if up:
            set_done("wake_test", True)  # the controller woke the PC: verified
            self.trigger("Resumed from sleep")

    def run(self):
        while True:
            if not shutil.which("dbus-monitor"):
                self.status = "dbus-monitor not found (Bluetooth watching needs Linux/BlueZ)"
                time.sleep(15)
                continue
            try:
                # stdbuf keeps dbus-monitor line-buffered so events arrive instantly, not in 4 KB batches.
                cmd = ["dbus-monitor", "--system", *MATCH_RULES]
                if shutil.which("stdbuf"):
                    cmd = ["stdbuf", "-oL", *cmd]
                proc = subprocess.Popen(cmd,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, bufsize=1)
            except OSError as e:
                self.status = f"Can't start dbus-monitor: {e}"
                time.sleep(15)
                continue
            self.status = "Watching"
            self._take_inhibit()
            for mac, connected in parse_events(proc.stdout):
                if mac == "sleep":
                    self.going_to_sleep()
                    continue
                if mac == "resume":
                    self._take_inhibit()
                cfg = load_config()
                targets = {d["mac"]: d["name"] or d["mac"] for d in cfg["controller"]["devices"]}
                if not targets:
                    continue
                if mac == "resume":
                    threading.Thread(target=self._handle_resume,
                                     args=(targets, cfg["controller"]["resume_settle_seconds"]),
                                     daemon=True).start()
                elif mac in targets:
                    self.connected[mac] = connected
                    self.events[mac] = {"state": "connected" if connected else "disconnected", "time": time.strftime("%H:%M:%S")}
                    log.info("%s %s", targets[mac], "connected" if connected else "disconnected")
                    if connected:
                        threading.Thread(target=self.trigger, args=(f"{targets[mac]} connected",), daemon=True).start()
            self.status = "dbus-monitor stopped; restarting"
            log.error("dbus-monitor exited; restarting in 5s")
            time.sleep(5)


# ------------------------------------------------------------------ autostart
def _systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)


def autostart_enabled():
    try:
        return _systemctl("is-enabled", UNIT_NAME).stdout.strip() == "enabled"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def service_active():
    try:
        return _systemctl("is-active", UNIT_NAME).stdout.strip() == "active"
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def linger_enabled():
    """Linger keeps the user's services running with no login session, i.e. through Desktop <-> Game Mode switches."""
    try:
        out = subprocess.run(["loginctl", "show-user", getpass.getuser(), "-p", "Linger"],
                             capture_output=True, text=True, timeout=10).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return "Linger=yes" in out


def set_linger():
    if linger_enabled():
        return
    user = getpass.getuser()
    try:
        r = subprocess.run(["loginctl", "enable-linger", user], capture_output=True, text=True, timeout=30)
        if r.returncode and shutil.which("pkexec"):
            subprocess.run(["pkexec", "loginctl", "enable-linger", user], capture_output=True, text=True, timeout=120)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    if not linger_enabled():
        raise AppError("The service is installed, but it could not be made to survive switching between Desktop and "
                       f"Game Mode. In a terminal run: sudo loginctl enable-linger {user}")


def set_autostart(enable):
    try:
        if enable:
            UNIT_PATH.parent.mkdir(parents=True, exist_ok=True)
            UNIT_PATH.write_text(
                "[Unit]\nDescription=Controller Wake\n\n"
                f'[Service]\nExecStart="{sys.executable}" "{Path(__file__).resolve()}" --no-open --wait\n'
                "Environment=PYTHONUNBUFFERED=1\nRestart=always\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n")
            _systemctl("daemon-reload")
            r = _systemctl("enable", "--now", UNIT_NAME)
        else:
            r = _systemctl("disable", UNIT_NAME)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        raise AppError("systemd isn't available here.")
    if r.returncode:
        raise AppError(r.stderr.strip() or "systemctl failed")
    if enable:
        set_linger()


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------- uninstall
def _shutdown_self():
    """Stop this process (and the service that runs it) once the uninstall report has been sent."""
    if os.environ.get("INVOCATION_ID"):  # we are the systemd service
        try:
            _systemctl("stop", UNIT_NAME)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
    time.sleep(1)
    os._exit(0)


def uninstall(settings=True, rules=True, linger=False, wol=False):
    """Remove everything the app installed. Returns (report, followups); never raises."""
    report = []

    def step(name, fn):
        try:
            report.append({"step": name, "ok": True, "message": fn() or "Done"})
        except Exception as e:  # report and carry on with the other steps
            report.append({"step": name, "ok": False, "message": str(e)})

    def service():
        user_unit = UNIT_PATH.exists()
        try:
            was_enabled = autostart_enabled()
            if user_unit or was_enabled:
                _systemctl("disable", UNIT_NAME)
                if not os.environ.get("INVOCATION_ID"):  # if we ARE the service, we stop at the very end instead
                    _systemctl("stop", UNIT_NAME)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        UNIT_PATH.unlink(missing_ok=True)
        try:
            _systemctl("daemon-reload")
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return "Background service removed" if user_unit else "There was no background service"

    def entries():
        n = 0
        for f in (MENU_ENTRY, OLD_GAME_ENTRY):
            if f.exists():
                f.unlink()
                n += 1
        return f"Removed {n} menu entr{'y' if n == 1 else 'ies'}"

    def config():
        if not settings:
            return f"Kept your settings in {CONFIG_PATH.parent}"
        for name in (CONFIG_PATH.name, "config.tmp", "config.toml"):
            (CONFIG_PATH.parent / name).unlink(missing_ok=True)
        try:
            CONFIG_PATH.parent.rmdir()
        except OSError:
            pass
        return "Deleted your settings, including the saved TV and Home Assistant tokens"

    def system():
        user = getpass.getuser()
        todo = []
        if linger and linger_enabled():
            r = subprocess.run(["loginctl", "disable-linger", user], capture_output=True, text=True, timeout=30)
            if r.returncode or linger_enabled():
                todo.append(f"loginctl disable-linger {shlex.quote(user)}")
        if rules and RULES_PATH.exists():
            todo += [f"rm -f {shlex.quote(str(RULES_PATH))}", "udevadm control --reload"]
        if not todo:
            return "Nothing to remove"
        manual = "sudo sh -c " + shlex.quote("; ".join(todo))
        if not shutil.which("pkexec"):
            raise AppError(f"Couldn't ask for your password. Run this in a terminal: {manual}")
        r = subprocess.run(["pkexec", "sh", "-c", "; ".join(todo)], capture_output=True, text=True, timeout=180)
        if r.returncode:
            raise AppError(f"Not done (password prompt cancelled or failed). Run this in a terminal instead: {manual}")
        return "System changes removed"

    def wol_step():
        if not shutil.which("nmcli"):
            raise AppError("NetworkManager (nmcli) wasn't found; nothing changed.")
        dev, conn = _set_wol("default")
        return f"Wake-on-LAN put back to default for {conn} ({dev})"

    def files():
        try:
            same = APP_DIR.resolve() == INSTALL_DIR.resolve()
        except OSError:
            same = False
        if not same:
            return f"Left {APP_DIR} in place: it isn't the installed copy. Delete that folder yourself if you want."
        shutil.rmtree(INSTALL_DIR, ignore_errors=True)
        return "Deleted the installed app files"

    step("Background service", service)
    step("Menu entries", entries)
    if wol:
        step("Wake-on-LAN", wol_step)
    if rules or linger:
        step("Wake-from-sleep rule / lingering", system)
    step("Settings", config)
    step("App files", files)

    followups = ["Your controllers are still paired. Remove them in Bluetooth settings if you want them gone."]
    return report, followups


# ------------------------------------------------------------- network access
MIN_PASSWORD = 8
MAX_FAILURES, LOCK_SECONDS = 5, 60
_auth_lock = threading.Lock()
_auth_failures = {}  # peer address -> (count, time of the last one)
_auth_ok = set()     # digests of accepted Authorization headers, so PBKDF2 runs once, not on every poll
REQUEST = threading.local()


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def lan_enabled(cfg):
    return bool(cfg["web"]["lan"] and cfg["web"]["password_hash"])


def lan_address():
    """This PC's address on the home network (no traffic is sent to find it)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def set_web_access(enabled, password):
    """Returns True if the listening address changes, which needs a restart."""
    password = str(password or "")
    with _update_lock:
        cfg = load_config()
        was = lan_enabled(cfg)
        web = cfg["web"]
        if password:
            if len(password) < MIN_PASSWORD:
                raise AppError(f"Use a password of at least {MIN_PASSWORD} characters")
            web["salt"] = os.urandom(16).hex()
            web["password_hash"] = _hash_password(password, web["salt"])
        if enabled and not web["password_hash"]:
            raise AppError("Set a password first")
        web["lan"] = 1 if enabled else 0
        save_config(cfg)
    with _auth_lock:
        _auth_ok.clear()
        _auth_failures.clear()
    return was != lan_enabled(cfg)


def check_password(cfg, header, peer):
    """"ok", "wrong" (ask again) or "locked" for a request from another device."""
    key = hashlib.sha256("\n".join((peer, cfg["web"]["password_hash"], header)).encode()).hexdigest()
    with _auth_lock:
        if key in _auth_ok:
            return "ok"
        count, last = _auth_failures.get(peer, (0, 0.0))
        if count >= MAX_FAILURES:
            if time.monotonic() - last < LOCK_SECONDS:
                return "locked"
            count = 0
        if not header.startswith("Basic "):
            return "wrong"  # the browser's first request, before it asks for the password
        try:
            password = base64.b64decode(header[6:]).decode("utf-8").split(":", 1)[1]
        except (ValueError, IndexError):
            password = ""
        if hmac.compare_digest(_hash_password(password, cfg["web"]["salt"]), cfg["web"]["password_hash"]):
            _auth_ok.add(key)
            _auth_failures.pop(peer, None)
            return "ok"
        _auth_failures[peer] = (count + 1, time.monotonic())
        log.warning("Wrong password from %s", peer)
        return "wrong"


def lan_host_ok(host, port):
    """Only an address or this PC's own name: a website can't point its domain here (DNS rebinding)."""
    name, _, given = host.lower().rpartition(":")
    if given != str(port) or not name:
        return False
    own = socket.gethostname().lower()
    if name in (own, own + ".local"):
        return True
    try:
        return ipaddress.IPv4Address(name).is_private
    except ValueError:
        return False


# ------------------------------------------------------------------------ http
class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows this flag lets two copies share a port; the port is our lock


class Handler(BaseHTTPRequestHandler):
    watcher = None

    def log_message(self, *a):
        pass

    timeout = 30  # drop connections that stall

    def _peer(self):
        return self.client_address[0]

    def _is_local(self):
        return self._peer() == "127.0.0.1"

    def _gate(self):
        """Refuses the request (and returns False) unless it may use the app."""
        port = self.server.server_address[1]
        host = self.headers.get("Host") or ""
        origin = self.headers.get("Origin")
        if self._is_local():
            # Blocks other websites (CSRF / DNS rebinding) from driving this local app.
            ok = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if host in ok and (not origin or origin in {f"http://{h}" for h in ok}):
                return True
        else:
            cfg = load_config()
            if (lan_enabled(cfg) and ipaddress.ip_address(self._peer()).is_private and lan_host_ok(host, port)
                    and (not origin or origin == f"http://{host}")):
                result = check_password(cfg, self.headers.get("Authorization") or "", self._peer())
                if result == "ok":
                    return True
                if result == "locked":
                    self._send(429, {"error": "Too many wrong passwords. Wait a minute and try again."})
                else:
                    self._send(401, {"error": "Password required"},
                               extra={"WWW-Authenticate": 'Basic realm="Controller Wake", charset="UTF-8"'})
                return False
        self._send(403, {"error": "Forbidden"})
        return False

    def _send(self, code, payload, ctype="application/json", extra=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, routes, body=None):
        path, _, query = self.path.partition("?")
        fn = routes.get(path)
        if not fn:
            return self._send(404, {"error": "Not found"})
        REQUEST.local = self._is_local()
        if path in LOCAL_ONLY and not REQUEST.local:
            return self._send(403, {"error": "This can only be done on the PC itself."})
        try:
            entity = urllib.parse.parse_qs(query).get("entity", [""])[0]
            self._send(200, fn(body, entity))
        except AppError as e:
            self._send(400, {"error": str(e)})
        except Exception as e:  # keep the GUI alive on unexpected bugs
            log.exception("API error")
            self._send(500, {"error": f"Unexpected error: {e}"})

    def do_GET(self):
        if not self._gate():
            return
        if self.path.split("?")[0] == "/":
            return self._send(200, (APP_DIR / "ui.html").read_bytes(), "text/html; charset=utf-8")
        self._dispatch(GET_ROUTES)

    def do_POST(self):
        if not self._gate():
            return
        if "application/json" not in self.headers.get("Content-Type", ""):
            return self._send(415, {"error": "JSON only"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 <= n <= 1_000_000:
                return self._send(400, {"error": "Request too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "Bad JSON"})
        self._dispatch(POST_ROUTES, body)


def api_status(_b, _e):
    w = Handler.watcher
    return {"watcher": w.status, "connected": dict(w.connected), "events": dict(w.events),
            "last_trigger": w.last_trigger, "last_result": w.last_result, "last_resume": w.last_resume,
            "log": list(LOG_BUFFER)[-120:]}


def api_state(_b, _e):
    cfg = load_config()
    return {"version": APP_VERSION, "config": public_config(cfg), "timing_spec": TIMING_SPEC, "status": api_status(None, None),
            "autostart": autostart_enabled(), "wake": wake_status(cfg),
            "local": getattr(REQUEST, "local", True), "lan_address": lan_address()}


def api_save(body, _e):
    return {"config": public_config(update_config(body))}


def api_tv_pair(body, _e):
    pair_tv(body.get("ip", ""))
    return {"ok": True}


def api_ha_test(body, _e):
    cfg = load_config()
    ha = cfg["home_assistant"]
    ha["url"] = str(body.get("url") or ha["url"]).strip().rstrip("/")  # test unsaved form values
    ha["token"] = str(body.get("token") or ha["token"]).strip()
    r = ha_request(cfg, "GET", "/api/")
    return {"message": (r or {}).get("message", "Connected")}


def _action(fn):
    def inner(_b, _e):
        fn(load_config())
        return {"ok": True}
    return inner


def api_checks(_b, _e):
    return {"checks": build_checks(load_config(), Handler.watcher.last_resume)}


def api_done(body, _e):
    set_done(str(body.get("id", "")), bool(body.get("done")))
    return {"ok": True}


def _chosen():
    return resolve_adapter(load_config())


def api_pair(body, _e):
    bt_pair(body.get("mac", ""), _chosen())
    return {"ok": True}


def api_power(_b, _e):
    try:
        ad = _chosen()
    except AppError:
        ad = None
    bt_power_on(ad)
    return {"ok": True}


def api_unpair_others(body, _e):
    return {"removed": bt_unpair_others(str(body.get("mac", "")).upper(), _chosen())}


def api_uninstall(body, _e):
    report, followups = uninstall(settings=bool(body.get("settings")), rules=bool(body.get("rules")),
                                  linger=bool(body.get("linger")), wol=bool(body.get("wol")))
    threading.Timer(1.5, _shutdown_self).start()  # let this response reach the browser first
    return {"report": report, "followups": followups}


def _restart_self():
    if os.environ.get("INVOCATION_ID"):  # running as the systemd service
        try:
            _systemctl("restart", UNIT_NAME)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return
    os.execv(sys.executable, [sys.executable, *sys.argv])


def api_restart(_b, _e):
    threading.Timer(1.0, _restart_self).start()  # after this response has been sent
    return {"ok": True}


def api_web(body, _e):
    if set_web_access(bool(body.get("enabled")), body.get("password")):
        threading.Timer(1.0, _restart_self).start()  # to start (or stop) listening on the network
        return {"restarting": True}
    return {"restarting": False}


def api_autostart(body, _e):
    set_autostart(bool(body.get("enable")))
    return {"autostart": autostart_enabled()}


GET_ROUTES = {
    "/api/state": api_state,
    "/api/status": api_status,
    "/api/devices": lambda b, e: {"devices": bluetooth_devices()},
    "/api/ha/entities": lambda b, e: {"entities": ha_entities(load_config())},
    "/api/ha/sources": lambda b, e: ha_sources(load_config(), e),
    "/api/checks": api_checks,
    "/api/bt/adapters": lambda b, e: {"adapters": bt_adapters(), "chosen": load_config()["controller"]["adapter"]},
    "/api/wol": lambda b, e: {"interfaces": net_interfaces()},
}
LOCAL_ONLY = {"/api/web", "/api/uninstall"}
POST_ROUTES = {
    "/api/web": api_web,
    "/api/config": api_save,
    "/api/ha/test": api_ha_test,
    "/api/tv/pair": api_tv_pair,
    "/api/test/power": _action(lambda c: power_on(c, 1)),
    "/api/test/source": _action(lambda c: switch_source(c, 2)),
    "/api/test/all": _action(run_all),
    "/api/autostart": api_autostart,
    "/api/uninstall": api_uninstall,
    "/api/restart": api_restart,
    "/api/setup/done": api_done,
    "/api/setup/wake": lambda b, e: enable_wake_privileged(load_config()) or {"ok": True},
    "/api/bt/power": api_power,
    "/api/bt/unpair-others": api_unpair_others,
    "/api/bt/scan": lambda b, e: {"devices": bt_scan(adapter=_chosen())},
    "/api/bt/pair": api_pair,
    "/api/net/wol": lambda b, e: {"message": enable_wol()},
}


class UILogHandler(logging.Handler):
    def emit(self, record):
        LOG_BUFFER.append(f"{time.strftime('%H:%M:%S', time.localtime(record.created))}  "
                          f"{record.levelname:<7} {record.getMessage()}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-open", action="store_true", help="don't open the browser")
    ap.add_argument("--uninstall", action="store_true", help="remove the service, menu entries, rules and app files, then exit")
    ap.add_argument("--keep-settings", action="store_true", help="with --uninstall: keep ~/.config/controller-wake")
    ap.add_argument("--wait", action="store_true", help="if another copy is running, wait and take over when it exits")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger().addHandler(UILogHandler())

    if args.uninstall:
        report, followups = uninstall(settings=not args.keep_settings, rules=True, linger=False, wol=False)
        for r in report:
            print(("OK   " if r["ok"] else "FAIL ") + f"{r['step']}: {r['message']}")
        print("\nStill to do by hand:")
        for f in followups:
            print(" - " + f)
        return
    url = f"http://localhost:{args.port}"
    if not args.wait and not args.no_open and autostart_enabled():
        # The background service does the real work; this launcher only opens its GUI.
        if not port_open(args.port):
            _systemctl("start", UNIT_NAME)
            for _ in range(20):
                if port_open(args.port):
                    break
                time.sleep(0.25)
        webbrowser.open(url)
        return
    server, warned = None, False
    while server is None:
        try:
            host = "0.0.0.0" if lan_enabled(load_config()) else "127.0.0.1"
            server = Server((host, args.port), Handler)
        except OSError:
            if not args.wait:
                if not args.no_open:
                    webbrowser.open(url)
                print(f"Already running at {url}")
                return
            if not warned:
                log.info("Another copy is running; waiting to take over")
                warned = True
            time.sleep(3)
    Handler.watcher = Watcher()
    Handler.watcher.start()
    if os.name != "nt":
        threading.Thread(target=Handler.watcher.watch_buttons, daemon=True).start()
    log.info("GUI at %s", url)
    if server.server_address[0] == "0.0.0.0":
        log.info("Also reachable from your network at http://%s:%d (password required)", lan_address(), args.port)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
