"""A controller's name and test-screen drawing in Steam.

Name: Steam keeps one per controller in preferences_<serial>.vdf; we write it there.
Drawing: Steam has no setting, and its program files must not be edited (that stopped Steam from starting). Instead
steam_overlay adds the drawing on screen while Steam runs, through Steam's debugging connection. That connection is
switched on only while a drawing is chosen, and switched off again if we were the ones to switch it on.
"""
import base64
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

import steam_art
import steam_glyphs
import steam_overlay
import steam_stock
from controller_spoof import IDENTITIES, INPUT_RE

STEAM = Path(os.environ.get("CONTROLLER_WAKE_STEAM", Path.home() / ".local/share/Steam"))
PREFS = "steamapps/common/Steam Controller Configs/*/config/preferences_*.vdf"
NAME_RE = re.compile(r'[^"\\\x00-\x1f]{1,40}')
MAX_DRAWINGS = 20
# The buttons of a drawing: what lights them in Steam. x1 to x3: buttons Steam has no name for.
STATES = {"a": "bButtonSouth", "b": "bButtonEast", "x": "bButtonWest", "y": "bButtonNorth", "lb": "bLeftBumper",
          "rb": "bRightBumper", "l2": "bLeftTrigger", "r2": "bRightTrigger", "back": "bViewButton", "start": "bOptionsButton",
          "guide": "bSteamButton", "misc": "bQuickAccessButton", "l4": "bL4", "r4": "bR4", "l5": "bL5", "r5": "bR5",
          "up": "bDPadUp", "down": "bDPadDown", "left": "bDPadLeft", "right": "bDPadRight", "l3": "bLeftStick", "r3": "bRightStick"}
SPOTS = {*STATES.values(), "x1", "x2", "x3", "x4", "x5"}


def clean_places(places):
    """{button on the drawing: physical input linked to it}, one place per input, anything invalid left out."""
    out = {}
    for spot, ident in dict(places or {}).items():
        if spot in SPOTS and isinstance(ident, str) and INPUT_RE.fullmatch(ident) and ident not in out.values():
            out[spot] = ident
    return out


def clean_buttons(buttons):
    """The inputs found on a controller, in the order they were found."""
    return list(dict.fromkeys(b for b in list(buttons or [])[:80] if isinstance(b, str) and INPUT_RE.fullmatch(b)))


def lights(links, held, assign):
    """For the buttons now held ({input: usual job}): which linked places light, and which of Steam's own not to."""
    lit = sorted(spot for spot, ident in links.items() if ident in held)
    dark = sorted({STATES[job] for ident, usual in held.items() if ident in links.values()
                   for job in [assign.get(ident, usual)] if job in STATES})
    return lit, dark


XBOX_PADS = ("xbox360", "xboxseries", "xboxelite2", "generic", "ps3", "switch2pro", "joyconpair", "joyconleft",
             "joyconright")  # input devices: Steam names them by model, not by serial number

class LookError(Exception):
    pass


def serial_files(key, identity, port, ids):
    """Steam's settings files for one controller: {serial: path}."""
    found = {p.stem[len("preferences_"):]: p for p in STEAM.glob(PREFS)}
    mac = key.replace(":", "").lower() if len(key) == 17 else ""
    if identity and identity not in XBOX_PADS:
        if not port:
            return {}
        # the made-up address that controller_spoof gives the virtual controller
        mac = (b"\x02" + hashlib.sha256(f"{key.lower()}/{port}/{identity}".encode()).digest()[:5]).hex()
        want = {mac, "nsp" + mac, "cw" + mac[:8]}
        return {s: p for s, p in found.items() if s.lower() in want}
    if identity and identity != "generic":  # a generic controller's own numbers are passed in
        ids = IDENTITIES[identity][3:5]
    if mac and not identity:
        return {s: p for s, p in found.items() if s.lower().endswith(mac)}
    if not ids:
        return {}
    model = "%x-%x-" % ids
    return {s: p for s, p in found.items() if s.lower().startswith(model)}


def _read(path):
    try:
        return path.read_bytes()
    except OSError:
        return None


def _write_file(path, data):
    tmp = path.with_name(f".{path.name}.controller-wake")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


# ------------------------------------------------------------------ names
NAME_LINE = re.compile(r'("name"[ \t]+")((?:[^"\\]|\\.)*)(")')


def read_name(path):
    m = NAME_LINE.search((_read(path) or b"").decode("utf-8", "replace"))
    return m[2] if m else None


def write_name(path, name):
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    new = NAME_LINE.sub(lambda m: m[1] + name + m[3], text, count=1)
    if new != text:
        _write_file(path, new.encode("utf-8", "surrogateescape"))
        return True
    return False


class Looks:
    """What was chosen."""

    def __init__(self, folder):
        self.path = Path(folder) / "looks.json"
        self.drawings = Path(folder) / "my-drawings"
        self.live = False  # drawings are in the running Steam
        self.linked = {}  # {serial number: (controller, {button on the drawing: input})}, to light them as they're pressed
        self.lock = threading.RLock()

    def load(self):
        d = {"controllers": {}, "names": {}, "changed": 0, "made_flag": False}
        try:
            d.update(json.loads(self.path.read_text()))
        except FileNotFoundError:
            pass
        except (ValueError, TypeError):
            raise LookError(f"{self.path} is damaged. Delete it to start again.") from None
        return d

    def _save(self, d):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, self.path)

    def _serials(self, d, key, info):
        """Steam's serial numbers for a controller, remembered for while it is off."""
        entry = d["controllers"][key]
        files = serial_files(key, info.get("identity"), info.get("port"), info.get("ids"))
        if files:
            entry["serials"], entry["identity"] = sorted(files), info.get("identity") or ""
        elif entry.get("identity", "") != (info.get("identity") or ""):
            entry["serials"] = []
        every = {p.stem[len("preferences_"):]: p for p in STEAM.glob(PREFS)}
        return {s: every[s] for s in entry.get("serials", []) if s in every}

    def sync(self, controllers):
        """controllers: {key: {"identity", "port", "ids"}} for those in the list. Returns problems."""
        with self.lock:
            d = self.load()
            if not d["controllers"] and not d["names"]:
                return []
            names, changed = {}, False
            for key, entry in d["controllers"].items():
                if key not in controllers:
                    continue
                for serial, path in self._serials(d, key, controllers[key]).items():
                    if entry.get("name"):
                        names[serial] = entry["name"], path
            every = {p.stem[len("preferences_"):]: p for p in STEAM.glob(PREFS)}
            for serial, (name, path) in names.items():
                if serial not in d["names"]:
                    d["names"][serial] = read_name(path)
                    self._save(d)  # the old name, before it is replaced
                changed |= write_name(path, name)
            for serial in [s for s in d["names"] if s not in names]:
                old = d["names"].pop(serial)
                if old is not None and serial in every:
                    changed |= write_name(every[serial], old)
            if changed:
                d["changed"] = int(time.time())
            self._save(d)
        return self.show(controllers)

    # ---- drawings
    def pictures(self):
        """The user's own drawings: {key: SVG text}."""
        return {"my:" + p.stem: p.read_text(encoding="utf-8") for p in sorted(self.drawings.glob("*.svg"))}

    def chosen(self, controllers):
        """{serial number: drawing} for the controllers in the list."""
        with self.lock:
            d, out = self.load(), {}
            known = {*steam_art.CUSTOM, *self.pictures(), *steam_stock.available(STEAM)}
            for key, entry in d["controllers"].items():
                if key in controllers and entry.get("drawing") in known:
                    out.update(dict.fromkeys(self._serials(d, key, controllers[key]), entry["drawing"]))
            return out

    def places(self, controllers):
        """{serial number: (controller, {button on the drawing: input})} where buttons were linked to a drawing."""
        with self.lock:
            d, out = self.load(), {}
            for key, entry in d["controllers"].items():
                found = clean_places(entry.get("places"))
                if key in controllers and found and entry.get("drawing") in steam_art.CUSTOM:
                    out.update(dict.fromkeys(self._serials(d, key, controllers[key]), (key, found)))
            return out

    def set_buttons(self, key, buttons):
        with self.lock:
            d = self.load()
            d["controllers"].setdefault(key, {})["buttons"] = clean_buttons(buttons)
            self._save(d)

    def set_places(self, key, places, controllers):
        with self.lock:
            d = self.load()
            d["controllers"].setdefault(key, {})["places"] = clean_places(places)
            self._save(d)
        return self.show(controllers)

    def _flag(self, wanted):
        """Steam's debugging connection. Returns True if it was just switched on."""
        flag = STEAM / ".cef-enable-remote-debugging"
        d = self.load()
        if wanted and not flag.exists():
            d["made_flag"] = True
            self._save(d)
            flag.touch()
            return True
        if not wanted and d["made_flag"]:
            flag.unlink(missing_ok=True)
            d["made_flag"] = False
            self._save(d)
        return False

    def show(self, controllers):
        """Keep the running Steam showing what was chosen. Returns problems."""
        with self.lock:
            choices = self.chosen(controllers)
            wanted = any(e.get("drawing") for k, e in self.load()["controllers"].items() if k in controllers)
            try:
                self._flag(wanted)
                self.linked = self.places(controllers)
                if choices:
                    self.live = steam_overlay.apply(choices, self.pictures(), steam_stock.spec(STEAM),
                                                    {s: sorted(links) for s, (_key, links) in self.linked.items()}) or self.live
                elif self.live:
                    steam_overlay.apply({}, {})
                    self.live = False
            except OSError as e:
                return [f"Drawing: {e}"]
            return []

    def add_picture(self, name, svg):
        name = re.sub(r"[^A-Za-z0-9 _-]", "", name).strip()[:30] or "My drawing"
        svg = re.sub(r"<\?xml[^>]*>|<!--.*?-->|<!DOCTYPE[^>\[]*>", "", svg, flags=re.S | re.I).strip()
        try:
            steam_glyphs.check_svg(svg)
        except steam_glyphs.GlyphError as e:
            raise LookError(str(e)) from None
        if len(list(self.drawings.glob("*.svg"))) >= MAX_DRAWINGS:
            raise LookError("Delete one of your drawings first.")
        self.drawings.mkdir(parents=True, exist_ok=True)
        (self.drawings / f"{name}.svg").write_text(svg, encoding="utf-8")
        return "my:" + name

    def delete_picture(self, key):
        if key not in self.pictures():
            raise LookError("Unknown drawing")
        (self.drawings / f"{key[3:]}.svg").unlink()

    def set(self, key, name, drawing, controllers):
        if key not in controllers:
            raise LookError("Add this controller first.")
        if name and not NAME_RE.fullmatch(name):
            raise LookError('A name can be up to 40 characters, without " or \\.')
        if drawing and drawing not in steam_art.CUSTOM and drawing not in self.pictures() \
                and drawing not in steam_stock.available(STEAM):
            raise LookError("Unknown drawing")
        with self.lock:
            d = self.load()
            d["controllers"].setdefault(key, {}).update(name=name, drawing=drawing)
            self._save(d)
            return self.sync(controllers)

    def _stock_pictures(self):
        """Pictures of Steam's own drawings, kept so they also show while Steam is closed."""
        found = steam_stock.spec(STEAM)
        if not found:
            return {}
        store = self.path.with_name("steam-drawings.json")
        stamp = hashlib.sha256(steam_stock.loader(found).encode()).hexdigest()[:16]
        try:
            kept = json.loads(store.read_text(encoding="utf-8"))
            if kept["stamp"] == stamp:
                return kept["pictures"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        drawn = {steam_stock.PREFIX + k: v for k, v in steam_overlay.stock_pictures(found).items()}
        if drawn:
            store.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(json.dumps({"stamp": stamp, "pictures": drawn}), encoding="utf-8")
        return drawn

    def describe(self, key, controllers):
        if key not in controllers:
            raise LookError("Add this controller first.")
        d = self.load()
        entry = d["controllers"].setdefault(key, {})
        files = self._serials(d, key, controllers[key])
        others = [k for k, i in controllers.items() if k != key
                  and set(files) & set(serial_files(k, i.get("identity"), i.get("port"), i.get("ids")))]
        mine = self.pictures()
        previews = [{"key": k, "label": label, "svg": steam_art.preview(k)} for k, (label, _parts) in steam_art.CUSTOM.items()]
        previews += [{"key": k, "label": k[3:], "svg": v} for k, v in mine.items()]
        theirs = self._stock_pictures()
        previews += [{"key": k, "label": label, "svg": theirs.get(k, ""), "stock": True}
                     for k, label in steam_stock.available(STEAM).items()]
        for p in previews:
            svg = p.pop("svg")
            p["image"] = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode() if svg else ""
        flag = (STEAM / ".cef-enable-remote-debugging").exists()
        return {"key": key, "steam_name": entry.get("name", ""), "drawing": entry.get("drawing", ""),
                "needs_restart": flag and steam_overlay.pages() is None, "drawings": previews,
                "known": bool(files), "current": next(filter(None, map(read_name, files.values())), ""), "shared": others}

    def restore(self, forget=False):
        """Put Steam's names back and take the drawings out."""
        with self.lock:
            d = self.load()
            if not (d["controllers"] or d["names"]):
                return
            self.sync({})
            steam_overlay.apply({}, {})
            self._flag(False)
            if forget:
                self.path.unlink(missing_ok=True)
                self.path.with_name("steam-drawings.json").unlink(missing_ok=True)
                for p in self.drawings.glob("*.svg"):
                    p.unlink()
                try:
                    self.drawings.rmdir()
                except OSError:
                    pass
