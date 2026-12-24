#!/usr/bin/env python3
"""Controller Wake spoof helper: shows a real controller to Steam as a different model.

Runs as root (setup-controllers.sh installs a root-owned copy and a systemd service). For each configured
controller it reads the real one exclusively, hides it from Steam, and feeds a virtual controller made with
/dev/uhid (or /dev/uinput for Xbox models). Rumble goes back the other way. Standard library only, and it
never touches the network.

    real controller -> Source (kernel input events) -> State -> Target (the model's own reports) -> Steam

Any source works with any target, because both only know about State. The report layouts follow SDL's hidapi
drivers and the Linux kernel's drivers for the same controllers, which are what reads them at the other end.
"""
import base64
import errno
import hashlib
import json
import logging
import math
import os
import re
import select
import signal
import stat
import struct
import sys
import threading
import time
from pathlib import Path

CONFIG = Path("/etc/controller-wake/spoof.json")
READY = Path("/run/controller-wake/ready")  # the udev rule only hides controllers while this exists
GUIDE = Path("/run/controller-wake/guide")  # rewritten at each Guide press, so the main app can turn the TV on
LIVE = Path("/run/controller-wake/live")    # settings the app changes without a password: rumble, light colour, tests
SYS_INPUT = Path("/sys/class/input")
PHYS_PREFIX = "controller-wake/"            # marks our own virtual controllers
HEARTBEAT = 0.02                            # Steam needs a report soon after it opens the device
MOTION_INTERVAL = 0.004                     # motion alone is forwarded at most this often

ID_RE = re.compile(r"[0-9a-f]{4}:[0-9a-f]{4}|([0-9a-f]{2}:){5}[0-9a-f]{2}")  # USB ID or Bluetooth address
MAPPING_RE = re.compile(r"([a-z0-9]{1,16}:[+-]?(b\d{1,3}|a\d{1,2}|h\d\.\d)~?,){1,40}")
log = logging.getLogger("controller-spoof")


# ------------------------------------------------------------------ state
class State:
    """What the player is doing, independent of any controller model.

    b: pressed buttons. a/b/x/y are positions (south/east/west/north), not labels; l4/r4 and l5/r5 are the first and
    second pair of extra buttons; misc is Share/Capture/Quick Access; mute is a sixth extra button; pad is a touchpad
    click. battery is 0..100, or None where the real controller doesn't say.
    Sticks are -1..1 with down and right positive, triggers 0..1. Motion uses SDL's axes: x right, y up, z towards
    the player, in degrees per second and g. touch: up to two fingers as (x, y) in 0..1, or None.
    """

    def __init__(self, b=(), lx=0.0, ly=0.0, rx=0.0, ry=0.0, lt=0.0, rt=0.0,
                 gyro=(0.0, 0.0, 0.0), accel=(0.0, 1.0, 0.0), touch=(None, None), battery=None, charging=False):
        self.b, self.lx, self.ly, self.rx, self.ry, self.lt, self.rt = set(b), lx, ly, rx, ry, lt, rt
        self.gyro, self.accel, self.touch = gyro, accel, touch
        self.battery, self.charging = battery, charging

    def mask(self, table):
        """OR together the bits of every pressed button in {name: bit}."""
        return sum(bit for name, bit in table.items() if name in self.b)

    def hat(self, neutral):
        x, y = ("right" in self.b) - ("left" in self.b), ("down" in self.b) - ("up" in self.b)
        return HATS.get((x, y), neutral)


HATS = {(0, -1): 0, (1, -1): 1, (1, 0): 2, (1, 1): 3, (0, 1): 4, (-1, 1): 5, (-1, 0): 6, (-1, -1): 7}


def u8(v, centre):
    """A stick as a byte that rests at centre."""
    return centre + round(v * (255 - centre if v >= 0 else centre))


def s16(v):
    return max(-32768, min(32767, round(v)))


def vec(values, scale):
    return struct.pack("<3h", *(s16(v * scale) for v in values))


# ------------------------------------------------------------------ evdev
EV_SYN, EV_KEY, EV_ABS, EV_FF, EV_UINPUT = 0, 1, 3, 0x15, 0x101
SYN_REPORT, SYN_DROPPED = 0, 3
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_GAS, ABS_BRAKE, ABS_HAT0X, ABS_HAT0Y = 0, 1, 2, 3, 4, 5, 9, 10, 16, 17
ABS_MT_SLOT, ABS_MT_X, ABS_MT_Y, ABS_MT_ID = 0x2F, 0x35, 0x36, 0x39
KEY_BYTES = 96  # KEY_MAX 0x2ff
EVENT = struct.Struct("llHHi")
EVIOCGRAB = 0x40044590
EVIOCSFF = 0x40304580
EVIOCGKEY = 0x80000000 | (KEY_BYTES << 16) | (0x45 << 8) | 0x18
FF_RUMBLE = 0x50


def _ioctl(fd, request, arg):
    import fcntl
    return fcntl.ioctl(fd, request, arg)


def abs_info(fd, axis):
    """(value, min, max, resolution) of an axis, or None."""
    try:
        value, lo, hi, _fuzz, _flat, res = struct.unpack("6i", _ioctl(fd, 0x80184540 + axis, bytes(24)))
    except OSError:
        return None
    return (value, lo, hi, res) if hi > lo else None


# GameSir pads send only the standard buttons. Their extra ones can be set (in GameSir Connect) to type key combinations
# on the keyboard built into the dongle; we take those keys and make them the extra buttons.
KEY_VENDORS = {0x3537}
COMBO_MODIFIERS = ({29, 97}, {56, 100})             # Ctrl and Alt, either side
COMBO_KEYS = {2: "l4", 3: "r4", 4: "l5", 5: "r5", 6: "misc", 7: "mute"}   # the number keys 1 to 6


def combos(keys):
    """The extra buttons held, going by the keys held: Ctrl+Alt+1..6."""
    if not all(keys & side for side in COMBO_MODIFIERS):
        return set()
    return {name for code, name in COMBO_KEYS.items() if code in keys}


MODIFIERS = {29: 29, 97: 29, 42: 42, 54: 42, 56: 56, 100: 56, 125: 125, 126: 125}  # right-hand ones count as left

# What a physical input of a "generic" controller can be made to be; "" is nothing.
TARGETS = ("", "a", "b", "x", "y", "lb", "rb", "l2", "r2", "back", "start", "guide", "l3", "r3",
           "up", "down", "left", "right", "l4", "r4", "l5", "r5", "misc", "mute",
           "key-screenshot", "key-overlay", "key-esc", "key-f13", "quickaccess")
# What a button set to a "key-..." target types, on a keyboard of our own.
KEY_ACTIONS = {"key-screenshot": (88,), "key-overlay": (42, 15), "key-esc": (1,), "key-f13": (183,)}
# A button can also be set to any keys and mouse buttons held together: "keys:29.46" is Ctrl+C.
COMBO_RE = re.compile(r"keys:\d{1,3}(\.\d{1,3}){0,5}")
MOUSE_BUTTONS = (272, 273, 274, 275, 276)  # left, right, middle, back, forward
MODIFIER_KEYS = (29, 97, 42, 54, 56, 100, 125, 126)


def key_codes(target):
    """The keys and mouse buttons a target holds down; empty for anything else."""
    if target in KEY_ACTIONS:
        return KEY_ACTIONS[target]
    if not COMBO_RE.fullmatch(target):
        return ()
    codes = tuple(int(c) for c in target[5:].split("."))
    return codes if all(1 <= c <= 248 or c in MOUSE_BUTTONS for c in codes) else ()


INPUT_RE = re.compile(r"b\d{1,3}|h\d{1,2}[+-]|hat-(up|down|left|right)|kb-\d{1,3}(\.\d{1,3}){0,8}|chord-(up|down|left|right|l3|r3)")


QAM_LEAD, QAM_TAP = 0.1, 0.25  # Home goes down this long before A; a short tap is still held this long


def quick_access(buttons, has_button, now, since):
    """A button set to open Steam's Quick Access menu: that button where the model has one, else Steam's own
    shortcut, Home then A, which also works in games. Returns when the press began (0 when it is over)."""
    held = "quickaccess" in buttons
    buttons.discard("quickaccess")
    if not held and (not since or now - since >= QAM_TAP):
        return 0.0
    since = since or now
    if has_button:
        buttons.add("misc")
    else:
        buttons.add("guide")
        if now - since >= QAM_LEAD:
            buttons.add("a")
    return since


# For pads whose software can only record macros of their own buttons: LB + RB + one more, pressed together, is a button
# of its own. What it does until told otherwise is given here.
CHORD_THIRDS = {"left": "l4", "right": "r4", "up": "l5", "down": "r5", "l3": "", "r3": ""}
CHORD_WAIT = 0.04   # the three must arrive this close together, so this long a bumper waits for the others
CHORD_HOLD = 0.05   # the shortest press passed on, as a macro or a quick tap can be over at once
# Some software can only play a macro's buttons one after another. A controller set for that ("sequence") also counts
# LB, then RB (either way round), then the third, each following the last at once. The price is a longer wait.
SEQ_STEP = 0.07     # longest a macro holds one step, and so how long a bumper is held back
SEQ_GAP = 0.025     # longest from letting one step go to pressing the next


class Chords:
    """Turns those combinations into one button each, holding back the presses that make them up."""
    MEMBERS = ("lb", "rb", *CHORD_THIRDS)

    def __init__(self, sequence=False):
        self.sequence = sequence
        self.primed = {}    # sequence: {bumper let go: (input, until when the next step may still follow)}
        self.since = {}     # {button: (when it was pressed, input)}
        self.eaten = set()  # part of a combination: not passed on until let go
        self.fired = {}     # {third button: earliest time the combination may end}
        self.taps = {}      # {input: (button, until)} let go while still being held back

    def _waiting(self, name, now):
        """Might this press still turn out to be part of a combination? The others only wait next to a bumper."""
        when = self.since[name][0]
        if now - when >= (SEQ_STEP if self.sequence and name in ("lb", "rb") else CHORD_WAIT):
            return False
        return name in ("lb", "rb") or any(b in self.since and abs(self.since[b][0] - when) <= CHORD_WAIT for b in ("lb", "rb"))

    def apply(self, held, now):
        """held: {input: button}. Returns the same with combinations in place of the buttons that make them."""
        names = {name: ident for ident, name in held.items() if name in self.MEMBERS}
        for name, ident in names.items():
            self.since.setdefault(name, (now, ident))
        for name in [n for n in self.since if n not in names]:
            if name not in self.eaten and self._waiting(name, now):
                if self.sequence and name in ("lb", "rb"):
                    self.primed[name] = self.since[name][1], now + SEQ_GAP
                    self.primed = {n: (ident, now + SEQ_GAP) for n, (ident, _until) in self.primed.items()}
                else:
                    self.taps[self.since[name][1]] = name, now + CHORD_HOLD
            del self.since[name]
            self.eaten.discard(name)
        for third in CHORD_THIRDS:
            if third not in self.since or third in self.eaten:
                continue
            start = self.since[third][0]
            together = [b for b in ("lb", "rb") if b in self.since and b not in self.eaten
                        and abs(self.since[b][0] - start) <= CHORD_WAIT]
            steps = [b for b in ("lb", "rb") if b in self.primed or (b in self.since and b not in self.eaten)]
            if len(together) == 2 or (len(steps) == 2 and self.primed and now - start < CHORD_WAIT):
                self.eaten.update((third, *(b for b in ("lb", "rb") if b in self.since)))
                self.primed = {}
                self.fired[third] = now + CHORD_HOLD
        # a step that nothing followed was an ordinary press after all
        going = any(b in self.since and now - self.since[b][0] < SEQ_STEP for b in ("lb", "rb"))
        for name, (ident, until) in list(self.primed.items()):
            if now >= until and not going:
                self.taps[ident] = name, now + CHORD_HOLD
                del self.primed[name]
        out = {i: n for i, n in held.items() if n not in self.since or not (n in self.eaten or self._waiting(n, now))}
        for third, until in list(self.fired.items()):
            if now < until or (third in self.since and third in self.eaten):
                out["chord-" + third] = CHORD_THIRDS[third]
            else:
                del self.fired[third]
        for ident, (name, until) in list(self.taps.items()):
            if now < until:
                out[ident] = name
            else:
                del self.taps[ident]
        return out


def custom_pid(key):
    """Each generic controller gets a product number of its own, so Steam keeps its settings apart."""
    return 0xC000 | int(hashlib.sha256(key.lower().encode()).hexdigest()[:3], 16)


# ---------------------------------------------------------------- layouts
class Layout:
    """How one family of controllers uses evdev codes. axes: role -> (code, +1/-1), halves: a button on an axis."""

    def __init__(self, buttons, axes, halves=(), centre=None):
        self.buttons, self.axes, self.halves, self.centre = buttons, axes, tuple(halves), centre


_COMMON = {0x130: "a", 0x131: "b", 0x136: "lb", 0x137: "rb", 0x138: "l2", 0x139: "r2", 0x13A: "back", 0x13B: "start",
           0x13C: "guide", 0x13D: "l3", 0x13E: "r3", 0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right"}
_XY = {**_COMMON, 0x133: "x", 0x134: "y"}
_POSITIONAL = {**_COMMON, 0x133: "y", 0x134: "x"}  # PlayStation and Nintendo drivers use the kernel's NORTH and WEST
_STANDARD_AXES = {"lx": (ABS_X, 1), "ly": (ABS_Y, 1), "rx": (ABS_RX, 1), "ry": (ABS_RY, 1), "lt": (ABS_Z, 1), "rt": (ABS_RZ, 1)}
_DINPUT_AXES = {"lx": (ABS_X, 1), "ly": (ABS_Y, 1), "rx": (ABS_Z, 1), "ry": (ABS_RZ, 1), "lt": (ABS_BRAKE, 1), "rt": (ABS_GAS, 1)}

XBOX = Layout({**_XY, 0x224: "l4", 0x225: "r4", 0x226: "l5", 0x227: "r5", 0xA7: "misc"}, _STANDARD_AXES)
PLAYSTATION = Layout({**_POSITIONAL, 0x2C0: "l4", 0x2C1: "r4", 0x2C2: "l5", 0x2C3: "r5"}, _STANDARD_AXES)
NINTENDO = Layout({**_POSITIONAL, 0x135: "misc"}, {k: _STANDARD_AXES[k] for k in ("lx", "ly", "rx", "ry")})
HORIPAD = Layout({**_XY, 0x132: "misc", 0x135: "l5", 0x13F: "r5", 0x2C3: "l4", 0x2C2: "r4"}, _DINPUT_AXES)
EIGHTBITDO = Layout({**_XY, 0x135: "l5", 0x132: "r5", 0x2C0: "l4", 0x2C1: "r4"}, _DINPUT_AXES, centre=127)
# 8BitDo's 2.4GHz dongles in D-input mode have 28 buttons, with the extra ones somewhere else.
EIGHTBITDO_28 = Layout({**_XY, 0x2C3: "l4", 0x2C7: "r4", 0x2CA: "misc"}, _DINPUT_AXES, centre=127)
GENERIC_DINPUT = Layout({**_XY, 0xA7: "misc"}, _DINPUT_AXES)
GENERIC = Layout({**_XY, 0xA7: "misc"}, _STANDARD_AXES)
GENERIC_Z = Layout(_XY, {k: _DINPUT_AXES[k] for k in ("lx", "ly", "rx", "ry")})  # right stick on Z and RZ, digital triggers

SDL_BUTTONS = {
    "a": "a", "b": "b", "x": "x", "y": "y", "back": "back", "start": "start", "guide": "guide", "leftshoulder": "lb",
    "rightshoulder": "rb", "leftstick": "l3", "rightstick": "r3", "dpup": "up", "dpdown": "down", "dpleft": "left",
    "dpright": "right", "misc1": "misc", "touchpad": "pad", "paddle1": "r4", "paddle2": "l4", "paddle3": "r5",
    "paddle4": "l5", "lefttrigger": "l2", "righttrigger": "r2"}
SDL_AXES = {"leftx": "lx", "lefty": "ly", "rightx": "rx", "righty": "ry", "lefttrigger": "lt", "righttrigger": "rt"}


def sdl_layout(mapping, keys, axes):
    """A Layout from Steam's own mapping text ("a:b0,leftx:a0,...") and the controller's evdev codes.

    SDL numbers buttons from 0x120 up and then the ones below it, and axes in order without the hats.
    """
    order = [k for k in sorted(keys) if k >= 0x120] + [k for k in sorted(keys) if k < 0x120]
    sticks = [a for a in sorted(axes) if not 0x10 <= a <= 0x17 and a < ABS_MT_SLOT]
    buttons, roles, halves = {}, {}, []
    for item in mapping.strip(",").split(","):
        name, _, where = item.partition(":")
        sign, where = (-1 if where[0] == "-" else 1), where.lstrip("+-")
        flip, where = (-1 if where.endswith("~") else 1), where.rstrip("~")
        if where[0] == "b" and name in SDL_BUTTONS and int(where[1:]) < len(order):
            buttons[order[int(where[1:])]] = SDL_BUTTONS[name]
        elif where[0] == "a" and int(where[1:]) < len(sticks):
            code = sticks[int(where[1:])]
            if name in SDL_AXES:
                roles[SDL_AXES[name]] = (code, flip)
            elif name in SDL_BUTTONS:
                halves.append((code, sign, SDL_BUTTONS[name]))
    return Layout(buttons, roles, halves) if buttons else None  # hats are always read as the d-pad


def choose_layout(vid, pid, driver, keys, axes, mapping=""):
    """The layout for a controller. Known drivers and models come first, then what Steam knows, then a good guess."""
    dinput = ABS_GAS in axes and ABS_BRAKE in axes
    if driver in ("xpad", "xpadneo"):
        return XBOX
    if driver in ("playstation", "sony"):
        return PLAYSTATION
    if driver == "nintendo":
        return NINTENDO
    if vid == 0x2DC8 and dinput:
        return EIGHTBITDO_28 if 0x2CB in keys else EIGHTBITDO
    if vid == 0x0F0D and pid in (0x0196, 0x01AB):
        return HORIPAD
    layout = sdl_layout(mapping, keys, axes) if mapping else None
    if layout:
        return layout
    if dinput:
        return GENERIC_DINPUT
    return GENERIC_Z if ABS_Z in axes and ABS_RZ in axes and ABS_RX not in axes else GENERIC


# ----------------------------------------------------------------- finding
def _read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _bits(text):
    """Set bit numbers of a sysfs bitmap ("fff 0 0 ffff000000000000 0")."""
    words = [int(w, 16) for w in text.split()]
    return {i * 64 + n for i, w in enumerate(reversed(words)) for n in range(64) if w >> n & 1}


CAPACITY_WORDS = {"full": 100, "high": 75, "normal": 55, "low": 20, "critical": 5}


def battery_of(supply):
    """(0..100 or None, charging) of a sysfs power supply."""
    if not supply:
        return None, False
    supply = Path(supply)
    text = _read(supply / "capacity")
    level = max(0, min(100, int(text))) if text.isdigit() else CAPACITY_WORDS.get(_read(supply / "capacity_level").lower())
    return level, _read(supply / "status") == "Charging"


def _write_sys(path, value):
    try:
        path.write_text(value)
    except OSError as e:
        log.debug("%s: %s", path, e)


def set_leds(leds, color=None, player=None):
    """Light colour (r, g, b) and player number on whatever lights the real controller has."""
    names = {Path(d).name.rsplit(":", 1)[-1]: Path(d) for d in leds}
    if color is not None:
        multi = next((Path(d) for d in leds if (Path(d) / "multi_index").exists()), None)
        parts = dict(zip(("red", "green", "blue"), color))
        if multi:
            _write_sys(multi / "multi_intensity", " ".join(str(parts.get(c, 0)) for c in _read(multi / "multi_index").split()))
            _write_sys(multi / "brightness", _read(multi / "max_brightness") or "255")
        else:
            for part, value in parts.items():
                if part in names:
                    _write_sys(names[part] / "brightness", str(value))
    if player is None:
        return
    numbered = {int(n[-1]): d for n, d in names.items() if re.fullmatch(r"(player-|sony)[1-7]", n)}
    if len(numbered) == 5:    # DualSense: the pattern is centred
        lit = {1: {3}, 2: {2, 4}, 3: {1, 3, 5}, 4: {1, 2, 4, 5}}.get(player, set())
    elif any(n.startswith("sony") for n in names):
        lit = {player}
    else:                     # Nintendo counts up from one side
        lit = set(range(1, player + 1))
    for number, d in numbered.items():
        _write_sys(d / "brightness", (_read(d / "max_brightness") or "1") if number in lit else "0")
    pattern = next((Path(d) for d in leds if re.fullmatch(r"xpad\d+", Path(d).name)), None)
    if pattern and 1 <= player <= 4:
        _write_sys(pattern / "brightness", str(player + 5))  # xpad: 6..9 light one quarter of the ring


class Found:
    """One real controller that is connected now."""

    def __init__(self, inp, root, js=""):
        self.path, self.js = inp, js
        self.name = _read(inp / "name")
        self.vid, self.pid = (int(_read(inp / "id" / f) or "0", 16) for f in ("vendor", "product"))
        self.uniq = _read(inp / "uniq").lower()
        self.keys, self.axes = _bits(_read(inp / "capabilities/key")), _bits(_read(inp / "capabilities/abs"))
        self.rumbles = FF_RUMBLE in _bits(_read(inp / "capabilities/ff"))
        self.bluetooth = _read(inp / "id/bustype") == "0005"
        self.usb_id, self.port = "", "bluetooth"
        dev = inp
        while dev != dev.parent and not (dev / "idVendor").exists():
            dev = dev.parent
        if dev != dev.parent and not self.bluetooth:
            self.usb_id, self.port = f"{_read(dev / 'idVendor')}:{_read(dev / 'idProduct')}".lower(), dev.name
        parent = (inp / "device").resolve()  # the HID device, or the USB interface of an X-input controller
        self.driver = (parent / "driver").resolve().name if (parent / "driver").exists() else ""
        self.event = next((f"{root}/input/{p.name}" for p in sorted(inp.glob("event*"))), "")
        self.nodes = [f"{root}/input/{p.name}" for p in (*parent.glob("input/input*/event*"), *parent.glob("input/input*/js*"))]
        self.hidraw = next((f"{root}/{p.name}" for p in sorted(parent.glob("hidraw/hidraw*"))), "")
        self.keyboard = ""
        if self.usb_id:
            needed = {29, 56} | set(COMBO_KEYS)
            for other in sorted(dev.glob("*/*/input/input*")):
                if needed <= _bits(_read(other / "capabilities/key")):
                    self.keyboard = next((f"{root}/input/{p.name}" for p in other.glob("event*")), "")
                    break
        self.supply = next((str(p) for p in sorted(parent.glob("power_supply/*"))), "")
        self.leds = [str(p) for p in sorted(parent.glob("leds/*"))]
        self.motion = self.touchpad = ""
        for other in sorted(parent.glob("input/input*")):
            event = next((f"{root}/input/{p.name}" for p in other.glob("event*")), "")
            if other.name == inp.name or not event:
                continue
            if 6 in _bits(_read(other / "properties") or "0"):  # INPUT_PROP_ACCELEROMETER
                self.motion = event
            elif ABS_MT_SLOT in _bits(_read(other / "capabilities/abs")):
                self.touchpad = event

    @property
    def ids(self):
        return [i for i in (self.uniq, self.usb_id) if ID_RE.fullmatch(i)]


def find_controllers(sys_input=SYS_INPUT, dev="/dev"):
    """Every real gamepad, whether it is connected by Bluetooth, dongle or cable."""
    out = []
    for js in sorted(sys_input.glob("js*")):
        try:
            inp = (js / "device").resolve(strict=True)
        except OSError:
            continue
        caps = _bits(_read(inp / "capabilities/key"))
        if _read(inp / "phys").startswith(PHYS_PREFIX) or not caps & {0x120, 0x130}:
            continue  # one of ours, or a motion sensor
        found = Found(inp, dev, js.name)
        if found.event and found.ids:  # Steam's own virtual gamepads have neither a USB device nor an address
            out.append(found)
    return out


# ------------------------------------------------------------------ source
class Source:
    """Reads one real controller, and stops everything else from reading it."""

    assign, typed = {}, frozenset()  # {input: target} of a generic controller; keys held on a dongle's keyboard
    chords = None
    battery, charging = None, False

    def __init__(self, found, mapping="", custom=None, grab=True):
        self.found, self.grab = found, grab  # grab=False: only look, as the app's check-up does
        self.layout = choose_layout(found.vid, found.pid, found.driver, found.keys, found.axes, mapping)
        self.keys, self.axes, self.ranges = set(), {}, {}
        self.motion_axes, self.motion_res = {}, {}
        self.touch_range, self.slot, self.fingers, self.pad_click = (1, 1), 0, {}, False
        self.gyro, self.accel = (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)
        self.effect, self.fds = -1, {}
        self.typed, self.logged = set(), set()
        self.chords = Chords(bool((custom or {}).get("sequence")))
        self.hid_rumble = found.vid == 0x2DC8 and found.driver != "xpad" and not found.rumbles and bool(found.hidraw)
        self.hid_motion = self.layout is HORIPAD and bool(found.hidraw)
        try:
            self.pad = self._open(found.event, "pad")
            if grab:
                _ioctl(self.pad, EVIOCGRAB, 1)
            self.sync()
            self.assign = (custom or {}).get("assign", {})
            keyboard = found.keyboard if custom is not None or found.vid in KEY_VENDORS else ""
            for role, node in (("motion", found.motion), ("touch", found.touchpad), ("keys", keyboard)):
                if node:
                    self._open_extra(role, node)
            self.raw = None
            if self.hid_rumble or self.hid_motion:
                try:
                    self.raw = os.open(found.hidraw, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
                    self.fds[self.raw] = "hidraw"
                except OSError as e:
                    log.warning("%s: %s", found.hidraw, e)
        except OSError:
            self.close()
            raise

    def _open(self, node, role):
        fd = os.open(node, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        self.fds[fd] = role
        return fd

    def _open_extra(self, role, node):
        """Motion sensors and touchpad: nice to have, so a problem here isn't fatal."""
        try:
            fd = self._open(node, role)
            if self.grab:
                _ioctl(fd, EVIOCGRAB, 1)
        except OSError as e:
            log.warning("%s: %s", node, e)
            return
        if role == "touch":
            x, y = abs_info(fd, ABS_MT_X), abs_info(fd, ABS_MT_Y)
            self.touch_range = (x[2] if x else 1, y[2] if y else 1)
        elif role == "motion":
            for axis in range(6):
                info = abs_info(fd, axis)
                if info:
                    self.motion_axes[axis], self.motion_res[axis] = info[0], info[3] or 1

    def sync(self):
        """Read the whole state, at the start and after the kernel says events were lost."""
        raw = _ioctl(self.pad, EVIOCGKEY, bytes(KEY_BYTES))
        self.keys = {c for c in self.found.keys if c < KEY_BYTES * 8 and raw[c // 8] >> (c % 8) & 1}
        for axis in self.found.axes:
            info = abs_info(self.pad, axis)
            if info:
                self.axes[axis], self.ranges[axis] = info[0], info[1:3]

    def read(self, fd):
        """Handle input on one of our files. Returns "pad" or "motion" if there is something new to send."""
        role = self.fds[fd]
        if role == "hidraw":
            try:
                return self._read_hidraw(os.read(fd, 512))
            except OSError:  # unplugged: the event file reports that properly
                del self.fds[fd]
                os.close(fd)
                self.raw = None
                return None
        done = False
        data = os.read(fd, EVENT.size * 64)
        for _s, _u, kind, code, value in EVENT.iter_unpack(data[:len(data) // EVENT.size * EVENT.size]):
            if kind == EV_SYN:
                done = True
                if code == SYN_DROPPED and role == "pad":
                    self.sync()
            else:
                getattr(self, "_on_" + role)(kind, code, value)
        if done and role == "motion":
            self._update_motion()
        return ("motion" if role == "motion" else "pad") if done else None

    def _on_pad(self, kind, code, value):
        if kind == EV_KEY:
            (self.keys.add if value else self.keys.discard)(code)
        elif kind == EV_ABS:
            self.axes[code] = value

    def _on_keys(self, kind, code, value):
        if kind == EV_KEY:
            (self.typed.add if value else self.typed.discard)(code)
            held = tuple(sorted(self.typed))
            if value == 1 and held not in self.logged and len(self.logged) < 40:  # once each, to help with setting up
                self.logged.add(held)
                log.info("The dongle's keyboard sent key codes %s: %s", list(held),
                         ", ".join(sorted(combos(self.typed))) or "no button of ours")

    def _on_motion(self, kind, code, value):
        if kind == EV_ABS:
            self.motion_axes[code] = value

    def _on_touch(self, kind, code, value):
        if kind == EV_KEY and code == 0x110:  # BTN_LEFT: the touchpad is a big button
            self.pad_click = bool(value)
        elif kind == EV_ABS:
            if code == ABS_MT_SLOT:
                self.slot = value
            elif code == ABS_MT_ID:
                if value < 0:
                    self.fingers.pop(self.slot, None)
                else:
                    self.fingers[self.slot] = [0, 0]
            elif code in (ABS_MT_X, ABS_MT_Y) and self.slot in self.fingers:
                self.fingers[self.slot][code == ABS_MT_Y] = value

    def _update_motion(self):
        v = [self.motion_axes.get(i, 0) / self.motion_res.get(i, 1) for i in range(6)]
        accel, gyro = v[:3], v[3:]
        if self.layout is NINTENDO:  # its axes point to the triggers, left, and up
            accel, gyro = ((-m[1], m[2], -m[0]) for m in (accel, gyro))
        self.accel, self.gyro = tuple(accel), tuple(gyro)

    def _read_hidraw(self, data):
        """The HORIPAD's motion sensors only appear in its raw reports."""
        if not self.hid_motion or len(data) < 24 or data[0] not in (0, 7):
            return None
        g1, g2, g0, a2, a1, a0 = struct.unpack_from("<6h", data, 12)
        self.gyro = (-g0 / 16, -g1 / 16, -g2 / 16)
        self.accel = (a0 / 4096, -a1 / 4096, a2 / 4096)
        return "motion"

    def _axis(self, role):
        code, flip = self.layout.axes.get(role, (None, 1))
        if code not in self.ranges:
            return None
        lo, hi = self.ranges[code]
        v = max(lo, min(hi, self.axes[code]))
        if role in ("lt", "rt"):
            v = (v - lo) / (hi - lo)
            return 1 - v if flip < 0 else v
        mid = self.layout.centre if self.layout.centre is not None and (lo, hi) == (0, 255) else (lo + hi + 1) // 2
        return flip * ((v - mid) / (hi - mid) if v >= mid else (v - mid) / (mid - lo))

    def active(self):
        """{physical input being held: the button it is unless assigned otherwise ("" for none)}"""
        out = {f"b{k}": self.layout.buttons.get(k, "") for k in self.keys}
        for code, sign, name in self.layout.halves:
            if code in self.ranges:
                lo, hi = self.ranges[code]
                if (self.axes[code] - (lo + hi) / 2) * sign > (hi - lo) / 4:
                    out[f"h{code}{'+' if sign > 0 else '-'}"] = name
        for axis, low, high in ((ABS_HAT0X, "left", "right"), (ABS_HAT0Y, "up", "down")):
            v = self.axes.get(axis, 0)
            if v:
                out["hat-" + (low if v < 0 else high)] = low if v < 0 else high
        mods = sorted({MODIFIERS[k] for k in self.typed if k in MODIFIERS})
        for key in sorted(k for k in self.typed if k not in MODIFIERS) or ([None] if mods else []):
            keys = mods + ([key] if key else [])
            name = COMBO_KEYS.get(key, "") if {29, 56} <= set(mods) else ""
            out["kb-" + ".".join(map(str, keys))] = name
        return self.chords.apply(out, time.monotonic()) if self.chords else out

    def state(self):
        held = self.active()
        b = {self.assign.get(i, name) for i, name in held.items()} - {""}
        forced = {self.assign[i] for i in held if i in self.assign}  # an assigned button pulls a trigger fully
        if self.pad_click:
            b.add("pad")
        lt, rt = self._axis("lt"), self._axis("rt")
        fingers = [(x / self.touch_range[0], y / self.touch_range[1]) for _slot, (x, y) in sorted(self.fingers.items())][:2]
        return State(b, *(self._axis(r) or 0.0 for r in ("lx", "ly", "rx", "ry")),
                     float("l2" in b) if lt is None or "l2" in forced else lt,
                     float("r2" in b) if rt is None or "r2" in forced else rt,
                     self.gyro, self.accel, tuple(fingers + [None] * (2 - len(fingers))), self.battery, self.charging)

    def refresh_battery(self):
        self.battery, self.charging = battery_of(self.found.supply)

    def snapshot(self, state=None):
        """For the check-up screen: what the controller is sending, and what that amounts to."""
        s = state or self.state()
        return {"active": self.active(), "sent": sorted(s.b), "lt": round(s.lt, 2), "rt": round(s.rt, 2),
                "ls": round(math.hypot(s.lx, s.ly), 2), "rs": round(math.hypot(s.rx, s.ry), 2),
                "turn": round(math.hypot(*s.gyro)), "motion": self.has_motion, "time": time.time()}

    @property
    def has_motion(self):
        return "motion" in self.fds.values() or (self.hid_motion and self.raw is not None)

    def rumble(self, strong, weak):
        """Motor strengths, 0..65535."""
        try:
            if self.found.rumbles:
                if strong or weak:
                    effect = bytearray(struct.pack("=HhHHHHH2xHH", FF_RUMBLE, self.effect, 0, 0, 0, 0, 0, strong, weak)
                                       .ljust(48, b"\0"))
                    _ioctl(self.pad, EVIOCSFF, effect)
                    self.effect = struct.unpack_from("=h", effect, 2)[0]
                if self.effect >= 0:
                    os.write(self.pad, EVENT.pack(0, 0, EV_FF, self.effect, 1 if strong or weak else 0))
            elif self.hid_rumble and self.raw is not None:
                os.write(self.raw, bytes([5, strong >> 8, weak >> 8, 0, 0]))
        except OSError as e:
            log.debug("rumble: %s", e)

    def close(self):
        for fd in self.fds:
            os.close(fd)
        self.fds = {}


# --------------------------------------------------------- virtual HID device
UHID_DESTROY, UHID_CLOSE, UHID_OUTPUT = 1, 5, 6
UHID_GET_REPORT, UHID_GET_REPORT_REPLY, UHID_CREATE2, UHID_INPUT2 = 9, 10, 11, 12
UHID_SET_REPORT, UHID_SET_REPORT_REPLY = 13, 14
UHID_EVENT_SIZE = 4380


def descriptor(inputs, outputs=None, features=None, usage=(1, 5)):
    """A HID descriptor that only declares report sizes: {report ID: bytes after the ID}. ID 0 means no ID."""
    page, use = usage
    d = b"\x06" + struct.pack("<H", page) + bytes([0x09, use, 0xA1, 0x01, 0x06, 0x00, 0xFF, 0x15, 0, 0x26, 0xFF, 0, 0x75, 8])
    for item, reports in ((0x81, inputs), (0x91, outputs or {}), (0xB1, features or {})):
        for rid, size in reports.items():
            d += (bytes([0x85, rid]) if rid else b"") + bytes([0x09, 0x20, 0x95, size, item, 0x02])
    return d + b"\xC0"


class HidTarget:
    """A virtual HID controller. Subclasses describe one family's reports."""
    BUS = 3  # USB
    VERSION = 0x0100
    DESCRIPTOR = b""
    RUMBLE_TIMEOUT = None  # seconds after which a rumble that isn't repeated stops

    def __init__(self, vid, pid, name, mac):
        self.vid, self.pid, self.name, self.mac = vid, pid, name, mac
        self.count = 0
        self.fd = None
        self.color = self.player = None  # the lights Steam or a game asked for

    # --- what a family defines
    def report(self, s):
        """The State as an input report."""
        raise NotImplementedError

    def feature(self, rid):
        """The answer to "get feature report", or None."""
        return None

    def set_feature(self, data):
        """A feature report was written. Returns (strong, weak) if it was a rumble command."""
        return None

    def output(self, data):
        """An output report was written. Returns (strong, weak) or None."""
        return None

    def replies(self):
        """Extra input reports to send now, as answers to commands."""
        return []

    # --- plumbing
    def open(self, phys):
        self.fd = os.open("/dev/uhid", os.O_RDWR | os.O_CLOEXEC)
        os.write(self.fd, struct.pack("<I128s64s64sHHIIII", UHID_CREATE2, self.name.encode(), phys.encode(),
                                      self.mac.hex(":").encode(), len(self.DESCRIPTOR), self.BUS, self.vid, self.pid,
                                      self.VERSION, 0) + self.DESCRIPTOR)
        return self.fd

    def send(self, state):
        self._input(self.report(state))
        self.count += 1

    def _input(self, report):
        os.write(self.fd, struct.pack("<IH", UHID_INPUT2, len(report)) + report)

    def handle(self):
        """Answer one request from the kernel or Steam. Returns (strong, weak) for a rumble command, else None."""
        answer, rumble = self.respond(os.read(self.fd, UHID_EVENT_SIZE).ljust(UHID_EVENT_SIZE, b"\0"))
        if answer:
            os.write(self.fd, answer)
        for report in self.replies():
            self._input(report)
        return rumble

    def respond(self, event):
        kind, rid = struct.unpack_from("<II", event)
        if kind == UHID_GET_REPORT:
            data = self.feature(event[8]) or b""
            return struct.pack("<IIHH", UHID_GET_REPORT_REPLY, rid, 0 if data else errno.EIO, len(data)) + data, None
        if kind == UHID_SET_REPORT:
            size = struct.unpack_from("<H", event, 10)[0]
            handler = self.output if event[9] == 1 else self.set_feature  # an output report can come this way too
            return struct.pack("<IIH", UHID_SET_REPORT_REPLY, rid, 0), handler(event[12:12 + size])
        if kind == UHID_OUTPUT:
            size = struct.unpack_from("<H", event, 4 + 4096)[0]
            return None, self.output(event[4:4 + size])
        return None, (0, 0) if kind == UHID_CLOSE else None  # nobody is left to stop a rumble

    def close(self):
        if self.fd is not None:
            try:
                os.write(self.fd, struct.pack("<I", UHID_DESTROY))
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


class EightBitDo(HidTarget):
    # Report 1 (input): hat, X Y Z Rz, accelerator, brake, 24 buttons, 23 vendor bytes. Report 5 (output): rumble.
    DESCRIPTOR = bytes.fromhex(
        "05010905a1018501"
        "050115002507463b01950175046514093981427501950481011500"
        "26ff00093009310932093595047508810205021500"
        "26ff0009c409c5950275088102"
        "05091901291815002501750195188102"
        "0600ff0920750895178102"
        "050f0970850515002564750895049102c0")

    def report(self, s):
        r = bytearray(34)
        r[0] = 0x01
        r[1] = s.hat(0x0F)
        r[2:8] = (u8(s.lx, 127), u8(s.ly, 127), u8(s.rx, 127), u8(s.ry, 127), round(s.rt * 255), round(s.lt * 255))
        r[8] = s.mask({"a": 0x01, "b": 0x02, "r5": 0x04, "x": 0x08, "y": 0x10, "l5": 0x20, "lb": 0x40, "rb": 0x80})
        r[9] = s.mask({"back": 0x04, "start": 0x08, "guide": 0x10, "l3": 0x20, "r3": 0x40})
        r[10] = s.mask({"l4": 0x01, "r4": 0x02})
        r[14] = (100 if s.battery is None else s.battery) | (0x80 if s.charging else 0)
        r[15:27] = vec((-s.accel[2], -s.accel[0], s.accel[1]), 4096) + \
            vec((-s.gyro[2], -s.gyro[0], s.gyro[1]), 32767 / 2000)
        return bytes(r)

    def feature(self, rid):
        # This is how SDL checks that a Pro 2, Pro 3 or SN30 Pro supports rumble. It carries the address.
        return bytes([6, 0, 0, 0, 0]) + self.mac[::-1] + b"\0" if rid == 6 else None

    def output(self, data):
        return (data[1] * 257, data[2] * 257) if len(data) >= 3 and data[0] == 5 else None


class EightBitDoPro2(EightBitDo):
    """Its only extra buttons are the two on the back."""

    def report(self, s):
        r = bytearray(super().report(s))
        r[8] |= s.mask({"r4": 0x04, "l4": 0x20})
        r[10] = 0
        return bytes(r)


# Motion calibration shared by the PlayStation models: 16 units per degree per second, 8192 per g.
_PS_CALIBRATION = struct.pack("<17h", 0, 0, 0, 8640, -8640, 8640, -8640, 8640, -8640, 540, 540,
                              8192, -8192, 8192, -8192, 8192, -8192)


def ps_buttons(s):
    """The first two button bytes, which every PlayStation model shares."""
    return (s.hat(8) | s.mask({"x": 0x10, "a": 0x20, "b": 0x40, "y": 0x80}),
            s.mask({"lb": 0x01, "rb": 0x02, "back": 0x10, "start": 0x20, "l3": 0x40, "r3": 0x80})
            | (0x04 if s.lt > 0.1 else 0) | (0x08 if s.rt > 0.1 else 0))


class PlayStation(HidTarget):
    TOUCH_HEIGHT = 1080

    def __init__(self, *args):
        super().__init__(*args)
        self.touch_ids, self.touching = [0, 0], [False, False]

    def touch_bytes(self, s):
        out = b""
        for i, p in enumerate(s.touch):
            if p and not self.touching[i]:
                self.touch_ids[i] = (self.touch_ids[i] + 1) & 0x7F
            self.touching[i] = bool(p)
            x, y = (min(1919, round(p[0] * 1919)), min(self.TOUCH_HEIGHT - 1, round(p[1] * (self.TOUCH_HEIGHT - 1)))) if p else (0, 0)
            out += bytes([self.touch_ids[i] | (0 if p else 0x80), x & 0xFF, x >> 8 | (y & 0x0F) << 4, y >> 4])
        return out


class DualSense(PlayStation):
    DESCRIPTOR = descriptor({1: 63}, {2: 63}, {5: 40, 9: 19, 0x20: 63})
    EXTRA = {}

    def report(self, s):
        b0, b1 = ps_buttons(s)
        b2 = s.mask({"guide": 0x01, "mute": 0x04, **self.EXTRA}) | (0x02 if s.b & {"pad", "misc"} else 0)
        micros = time.monotonic_ns() // 1000
        r = bytes([1, u8(s.lx, 128), u8(s.ly, 128), u8(s.rx, 128), u8(s.ry, 128), round(s.lt * 255), round(s.rt * 255),
                   self.count & 0xFF, b0, b1, b2, 0]) + struct.pack("<I", self.count & 0xFFFFFFFF)
        r += vec(s.gyro, 16) + vec(s.accel, 8192) + struct.pack("<IB", micros * 3 & 0xFFFFFFFF, 0) + self.touch_bytes(s)
        if s.battery is None:
            power = 0x2A  # full
        else:
            power = (0x10 if s.charging else 0x20 if s.battery >= 100 else 0) | min(10, s.battery // 10)
        return (r + bytes(12) + bytes([power])).ljust(64, b"\0")

    def feature(self, rid):
        if rid == 0x05:
            return (bytes([5]) + _PS_CALIBRATION).ljust(41, b"\0")
        if rid == 0x09:
            return (bytes([9]) + self.mac[::-1]).ljust(20, b"\0")
        if rid == 0x20:
            r = bytearray(64)
            r[0] = 0x20
            struct.pack_into("<II", r, 24, 0x0100, 0x01000000)
            struct.pack_into("<H", r, 44, 0x0630)  # firmware with the newer rumble mode
            return bytes(r)
        return None

    def output(self, data):
        if len(data) < 40 or data[0] != 2:
            return None
        if len(data) >= 48 and data[2] & 0x04:
            self.color = tuple(data[45:48])
        if len(data) >= 45 and data[2] & 0x10:
            self.player = {0x04: 1, 0x0A: 2, 0x15: 3, 0x1B: 4}.get(data[44] & 0x1F, self.player)
        on = data[1] & 0x03 or data[39] & 0x04
        return (data[4] * 257, data[3] * 257) if on else (0, 0)


class DualSenseEdge(DualSense):
    EXTRA = {"l4": 0x40, "r4": 0x80, "l5": 0x10, "r5": 0x20}


class DualShock4(PlayStation):
    DESCRIPTOR = descriptor({1: 63}, {5: 31}, {2: 36, 0x12: 15, 0xA3: 48})
    TOUCH_HEIGHT = 942

    def report(self, s):
        b0, b1 = ps_buttons(s)
        b2 = (0x01 if "guide" in s.b else 0) | (0x02 if s.b & {"pad", "misc"} else 0) | (self.count & 0x3F) << 2
        stamp = time.monotonic_ns() * 3 // 16000 & 0xFFFF
        r = bytes([1, u8(s.lx, 128), u8(s.ly, 128), u8(s.rx, 128), u8(s.ry, 128), b0, b1, b2, round(s.lt * 255),
                   round(s.rt * 255)]) + struct.pack("<HB", stamp, 0) + vec(s.gyro, 16) + vec(s.accel, 8192)
        if s.battery is None:
            power = 0x1B  # on a cable, fully charged
        else:
            power = (0x10 if s.charging else 0) | min(9 if s.charging else 8, s.battery // 10)
        r += bytes(5) + bytes([power, 0, 0, 1, self.count & 0xFF]) + self.touch_bytes(s)
        return r.ljust(64, b"\0")

    def feature(self, rid):
        if rid == 0x02:
            return (bytes([2]) + _PS_CALIBRATION).ljust(37, b"\0")
        if rid == 0x12:
            return (bytes([0x12]) + self.mac[::-1]).ljust(16, b"\0")
        if rid == 0xA3:
            r = bytearray(49)
            r[0] = 0xA3
            struct.pack_into("<H", r, 35, 0x0100)
            struct.pack_into("<H", r, 41, 0xA00B)
            return bytes(r)
        return None

    def output(self, data):
        if len(data) >= 9 and data[0] == 5 and data[1] & 2:
            self.color = tuple(data[6:9])
        return (data[5] * 257, data[4] * 257) if len(data) >= 6 and data[0] == 5 and data[1] & 1 else None


def _pack12(x, y):
    return bytes([x & 0xFF, x >> 8 | (y & 0x0F) << 4, y >> 4])


def switch_amplitude(i):
    """Step 0..100 of Nintendo's logarithmic rumble scale, as 0..65535."""
    if i <= 0:
        return 0
    if i < 16:
        return round(7400 * 2 ** ((i - 16) / 4))
    if i < 32:
        return round(15024 * 2 ** ((i - 32) / 16))
    return min(65535, round(65535 * 2 ** ((i - 100) / 32)))


class SwitchPro(HidTarget):
    """The only model with a conversation: both the kernel and Steam ask it questions with numbered commands."""
    VERSION = 0x0200
    DESCRIPTOR = descriptor({0x30: 63, 0x21: 63, 0x81: 63}, {0x01: 63, 0x10: 63, 0x80: 63, 0x82: 63}, usage=(1, 4))
    CENTRE, RANGE = 2048, 1536

    def __init__(self, *args):
        super().__init__(*args)
        self.pending, self.last = [], State()
        c, r = _pack12(self.CENTRE, self.CENTRE), _pack12(self.RANGE, self.RANGE)
        self.flash = {0x603D: r + c + r + c + r + r,                                       # stick calibration
                      0x6020: struct.pack("<12h", 0, 0, 0, *[16384] * 3, 0, 0, 0, *[13371] * 3),  # motion calibration
                      0x6050: bytes.fromhex("323232ffffff323232323232")}                  # colours

    def controls(self, s):
        b = (s.mask({"x": 0x01, "y": 0x02, "a": 0x04, "b": 0x08, "rb": 0x40}) | (0x80 if s.rt > 0.3 else 0),
             s.mask({"back": 0x01, "start": 0x02, "r3": 0x04, "l3": 0x08, "guide": 0x10})
             | (0x20 if s.b & {"misc", "pad"} else 0),
             s.mask({"down": 0x01, "up": 0x02, "right": 0x04, "left": 0x08, "lb": 0x40}) | (0x80 if s.lt > 0.3 else 0))
        sticks = (_pack12(self.CENTRE + round(x * self.RANGE), self.CENTRE - round(y * self.RANGE))
                  for x, y in ((s.lx, s.ly), (s.rx, s.ry)))
        if s.battery is None:
            power = 0x91  # full, powered by USB
        else:
            step = 8 if s.battery > 70 else 6 if s.battery > 45 else 4 if s.battery > 20 else 2 if s.battery > 5 else 0
            power = (step | bool(s.charging)) << 4 | 1
        return bytes([self.count & 0xFF, power, *b]) + b"".join(sticks) + b"\0"

    def report(self, s):
        self.last = s
        sample = vec((-s.accel[2], -s.accel[0], s.accel[1]), 4096) + vec((-s.gyro[2], -s.gyro[0], s.gyro[1]), 13371 / 936)
        return (b"\x30" + self.controls(s) + sample * 3).ljust(64, b"\0")

    def read_flash(self, address, size):
        out = bytearray(b"\xFF" * size)
        for start, data in self.flash.items():
            for i, value in enumerate(data):
                if 0 <= start + i - address < size:
                    out[start + i - address] = value
        return bytes(out)

    def output(self, data):
        if len(data) < 2:
            return None
        if data[0] == 0x80:
            if data[1] == 0x01:
                self.pending.append(bytes([0x81, 1, 0, 3]) + self.mac[::-1])
            elif data[1] not in (0x04, 0x05):  # these two have no answer
                self.pending.append(bytes([0x81, data[1]]))
            return None
        if data[0] == 0x01 and len(data) >= 11:
            command, ack, body = data[10], 0x80, b""
            if command == 0x30 and len(data) >= 12:
                self.player = bin((data[11] | data[11] >> 4) & 0x0F).count("1") or self.player
            if command == 0x02:
                ack, body = 0x82, bytes([4, 0x21, 3, 2]) + self.mac + b"\x01\x01"
            elif command == 0x10 and len(data) >= 16:
                address, size = struct.unpack_from("<IB", data, 11)
                size = min(size, 30)
                ack, body = 0x90, struct.pack("<IB", address, size) + self.read_flash(address, size)
            self.pending.append(b"\x21" + self.controls(self.last) + bytes([ack, command]) + body)
        if data[0] in (0x01, 0x10) and len(data) >= 10:
            left, right = data[2:6], data[6:10]
            high = max(d[1] & 0xFE for d in (left, right)) // 2
            low = max((d[3] - 0x40) * 2 + (d[2] >> 7) for d in (left, right))
            return switch_amplitude(low), switch_amplitude(high)
        return None

    def replies(self):
        out, self.pending = [r.ljust(64, b"\0") for r in self.pending], []
        return out


class Horipad(HidTarget):
    DESCRIPTOR = descriptor({7: 47}, {5: 32})

    def report(self, s):
        r = bytearray(48)
        r[0] = 7
        r[1:5] = (u8(s.lx, 128), u8(s.ly, 128), u8(s.rx, 128), u8(s.ry, 128))
        r[5] = s.hat(8) | s.mask({"a": 0x10, "b": 0x20, "misc": 0x40, "x": 0x80})
        r[6] = s.mask({"y": 0x01, "l5": 0x02, "lb": 0x04, "rb": 0x08, "back": 0x40, "start": 0x80}) \
            | (0x10 if s.lt > 0.9 else 0) | (0x20 if s.rt > 0.9 else 0)
        r[7] = s.mask({"guide": 0x01, "l3": 0x02, "r3": 0x04, "r5": 0x08, "r4": 0x40, "l4": 0x80})
        r[8], r[9] = round(s.rt * 255), round(s.lt * 255)
        struct.pack_into("<H", r, 10, time.monotonic_ns() // 1000 & 0xFFFF)
        r[12:18] = vec((-s.gyro[1], -s.gyro[2], -s.gyro[0]), 16)
        r[18:24] = vec((s.accel[2], -s.accel[1], s.accel[0]), 4096)
        r[24] = 0x0A if s.battery is None else s.battery // 10
        r[38:44] = self.mac
        return bytes(r)


class ValveTarget(HidTarget):
    """Valve's controllers take commands as feature reports: write a command, then read its answer."""
    ATTRIBUTES = {}
    FEATURE_SIZE = 64

    def __init__(self, *args):
        super().__init__(*args)
        self.serial = b"CW" + self.mac.hex().upper().encode()[:8]
        self.answer = b"\0\0"

    def command(self, data):
        """Handle a command (without its report ID) and prepare the answer."""
        cmd = data[0] if data else 0
        body = b""
        if cmd == 0x83:    # attributes
            body = b"".join(struct.pack("<BI", tag, value) for tag, value in self.ATTRIBUTES.items())
        elif cmd == 0xAE:  # serial numbers
            body = bytes([data[2] if len(data) > 2 else 1]) + self.serial.ljust(20, b"\0")
        elif cmd == 0xBA:  # chip ID
            body = b"\0" + hashlib.sha256(self.mac).digest()[:16]
        self.answer = bytes([cmd, len(body)]) + body
        if cmd == 0xEB and len(data) >= 9:
            return struct.unpack_from("<HH", data, 5)
        return None

    def set_feature(self, data):
        return self.command(data[1:])

    def feature(self, rid):
        return (bytes([rid]) + self.answer).ljust(self.FEATURE_SIZE, b"\0")


def valve_motion(s):
    """Accelerometer then gyroscope in Valve's axes."""
    return vec((s.accel[0], -s.accel[2], s.accel[1]), 16384) + vec((s.gyro[0], -s.gyro[2], s.gyro[1]), 32768 / 2000)


def valve_pad(s):
    """A finger on the real touchpad moves on the right trackpad."""
    p = s.touch[0]
    return (s16((p[0] - 0.5) * 65535), s16((0.5 - p[1]) * 65535)) if p else (0, 0)


def valve_sticks(s):
    return struct.pack("<4h", *(s16(v * 32767) for v in (s.lx, -s.ly, s.rx, -s.ry)))


class SteamDeck(ValveTarget):
    VERSION = 0x1000
    DESCRIPTOR = descriptor({0: 64}, features={0: 64}, usage=(0xFFFF, 1))
    FEATURE_SIZE = 65
    ATTRIBUTES = {1: 0x1205, 2: 0, 10: 0x62A9122B, 4: 0x65E4F1AD, 9: 0x2E, 11: 4000, 13: 0, 12: 0, 14: 0}
    LOW = {"rb": 0x04, "lb": 0x08, "y": 0x10, "b": 0x20, "x": 0x40, "a": 0x80, "up": 0x100, "right": 0x200, "left": 0x400,
           "down": 0x800, "back": 0x1000, "guide": 0x2000, "start": 0x4000, "l5": 0x8000, "r5": 0x10000, "pad": 0x40000,
           "l3": 0x400000, "r3": 0x4000000}
    HIGH = {"l4": 0x200, "r4": 0x400, "misc": 0x40000}

    def report(self, s):
        low = s.mask(self.LOW) | (0x01 if s.rt > 0.9 else 0) | (0x02 if s.lt > 0.9 else 0) | (0x100000 if s.touch[0] else 0)
        r = struct.pack("<BBBBIII", 1, 0, 9, 60, self.count & 0xFFFFFFFF, low, s.mask(self.HIGH))
        r += struct.pack("<4h", 0, 0, *valve_pad(s)) + valve_motion(s) + bytes(8)
        r += struct.pack("<2H", round(s.lt * 32767), round(s.rt * 32767)) + valve_sticks(s)
        return r.ljust(64, b"\0")


class SteamController2026(ValveTarget):
    VERSION = 0x0100
    DESCRIPTOR = descriptor({0x42: 53, 0x43: 14, 0x45: 45, 0x79: 1},
                            {0x80: 9, 0x81: 7, 0x82: 3, 0x83: 9, 0x84: 8, 0x85: 3}, {1: 63, 2: 63})
    RUMBLE_TIMEOUT = 0.2  # Steam repeats it all the time, as the real one stops by itself
    ATTRIBUTES = {1: 0x1302, 2: 0, 10: 0x6C000000, 4: 0x6C000000, 9: 1, 11: 4000}  # dated ahead, so no update is offered
    BITS = {"a": 0x01, "b": 0x02, "x": 0x04, "y": 0x08, "misc": 0x10, "r3": 0x20, "start": 0x40, "r4": 0x80, "r5": 0x100,
            "rb": 0x200, "down": 0x400, "right": 0x800, "left": 0x1000, "up": 0x2000, "back": 0x4000, "l3": 0x8000,
            "guide": 0x10000, "l4": 0x20000, "l5": 0x40000, "lb": 0x80000, "pad": 0x400000}

    def report(self, s):
        bits = s.mask(self.BITS) | (0x800000 if s.rt > 0.9 else 0) | (0x8000000 if s.lt > 0.9 else 0) \
            | (0x200000 if s.touch[0] else 0)
        r = struct.pack("<BBI2h", 0x42, self.count & 0xFF, bits, round(s.lt * 32767), round(s.rt * 32767)) + valve_sticks(s)
        r += struct.pack("<2hH2hH", 0, 0, 0, *valve_pad(s), 8192 if s.touch[0] else 0)
        r += struct.pack("<I", time.monotonic_ns() // 1000 & 0xFFFFFFFF) + valve_motion(s)
        return r.ljust(54, b"\0")

    def output(self, data):
        if len(data) < 9 or data[0] != 0x80:
            return None
        return struct.unpack_from("<H", data, 4)[0], struct.unpack_from("<H", data, 7)[0]


class SteamController2015(ValveTarget):
    """As a Bluetooth controller: over USB, Steam insists on the real one's three separate USB interfaces.

    It has one stick and two trackpads, so the right stick becomes the right trackpad and the d-pad the left one.
    """
    BUS = 5
    VERSION = 0x0001
    DESCRIPTOR = descriptor({3: 19}, features={3: 19}, usage=(0xFF00, 1))
    ATTRIBUTES = {1: 0x1106, 2: 0, 10: 0x6C000000, 4: 0x6C000000, 5: 0x6C000000, 9: 1, 11: 9000}
    BITS = {"rb": 0x04, "lb": 0x08, "y": 0x10, "b": 0x20, "x": 0x40, "a": 0x80, "up": 0x100, "right": 0x200, "left": 0x400,
            "down": 0x800, "back": 0x1000, "guide": 0x2000, "start": 0x4000, "l4": 0x8000, "r4": 0x10000, "r3": 0x40000,
            "l3": 0x400000}
    TILT = 0.261799  # each trackpad is turned by 15 degrees, which Steam undoes

    def __init__(self, *args):
        super().__init__(*args)
        self.incoming, self.queue = b"", []

    @staticmethod
    def segments(data):
        """Cut a message into numbered 20-byte Bluetooth reports."""
        parts = [data[i:i + 18] for i in range(0, len(data), 18)] or [b""]
        return [bytes([3, 0x80 | i | (0x40 if i == len(parts) - 1 else 0)]) + p.ljust(18, b"\0") for i, p in enumerate(parts)]

    def _tilted(self, x, y, angle):
        return struct.pack("<2h", s16((math.cos(angle) * x - math.sin(angle) * y) * 32767),
                           s16((math.sin(angle) * x + math.cos(angle) * y) * 32767))

    def report(self, s):
        bits = s.mask(self.BITS) | (0x01 if s.rt > 0.9 else 0) | (0x02 if s.lt > 0.9 else 0)
        dx, dy = ("right" in s.b) - ("left" in s.b), ("up" in s.b) - ("down" in s.b)
        if dx or dy:
            bits |= 0x20000 | 0x80000    # left trackpad pressed and touched
        if s.touch[0]:
            rx, ry = (s.touch[0][0] - 0.5) * 2, (0.5 - s.touch[0][1]) * 2
        else:
            rx, ry = s.rx, -s.ry
        if s.touch[0] or math.hypot(rx, ry) > 0.05:
            bits |= 0x100000             # right trackpad touched
        else:
            rx = ry = 0
        # 4: a state report. The other bits say which parts follow: buttons, triggers, stick, both pads and motion.
        r = struct.pack("<H", 4 | 0x10 | 0x20 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800) + bits.to_bytes(3, "little")
        r += bytes([round(s.lt * 203), round(s.rt * 203)]) + struct.pack("<2h", s16(s.lx * 32767), s16(-s.ly * 32767))
        r += self._tilted(dx * 0.7, dy * 0.7, self.TILT) + self._tilted(rx, ry, -self.TILT)
        first, *self.rest = self.segments(r + vec((s.accel[0], -s.accel[2], s.accel[1]), 16384)
                                          + vec((s.gyro[0], s.gyro[2], s.gyro[1]), 32768 / 2000))
        return first

    def send(self, state):
        super().send(state)
        for part in self.rest:
            self._input(part)

    def set_feature(self, data):
        if len(data) < 2 or data[0] != 3 or not data[1] & 0x80:
            return None
        self.incoming = data[2:20] if not data[1] & 0x07 else self.incoming + data[2:20]
        if not data[1] & 0x40:
            return None
        rumble = self.command(self.incoming)
        self.queue = self.segments(self.answer)
        return rumble

    def feature(self, rid):
        return self.queue.pop(0) if self.queue else bytes([3]) + bytes(19)


# ------------------------------------------------------ virtual Xbox controller
UI_DEV_CREATE, UI_DEV_DESTROY, UI_DEV_SETUP, UI_ABS_SETUP = 0x5501, 0x5502, 0x405C5503, 0x401C5504
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_ABSBIT, UI_SET_FFBIT, UI_SET_PHYS = 0x40045564, 0x40045565, 0x40045567, 0x4004556B, 0x4008556C
UI_SET_RELBIT, EV_REL = 0x40045566, 0x02
UI_SET_MSCBIT, UI_SET_PROPBIT = 0x40045568, 0x4004556E
EV_MSC, MSC_TIMESTAMP, INPUT_PROP_ACCELEROMETER = 4, 5, 6
ACCEL_RES, GYRO_RES = 8192, 1024  # steps per g and per degree a second
UI_BEGIN_FF_UPLOAD, UI_END_FF_UPLOAD = 0xC06855C8, 0x406855C9
UI_BEGIN_FF_ERASE, UI_END_FF_ERASE = 0xC00C55CA, 0x400C55CB


class Xbox(HidTarget):
    """Steam reads Xbox controllers through the kernel's driver, so this one is an input device, not a HID device."""
    BUTTONS = {"a": 0x130, "b": 0x131, "x": 0x133, "y": 0x134, "lb": 0x136, "rb": 0x137, "back": 0x13A, "start": 0x13B,
               "guide": 0x13C, "l3": 0x13D, "r3": 0x13E}
    TRIGGER_MAX = 255
    HAT = True  # the D-pad is a pair of axes
    VERSION = 0x0114

    def open(self, phys):
        self.sent, self.effects = {}, {}
        self.fd = fd = os.open("/dev/uinput", os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
        for kind in (EV_KEY, EV_ABS, EV_FF):
            _ioctl(fd, UI_SET_EVBIT, kind)
        for code in self.BUTTONS.values():
            _ioctl(fd, UI_SET_KEYBIT, code)
        _ioctl(fd, UI_SET_FFBIT, FF_RUMBLE)
        hats = ((ABS_HAT0X, -1, 1, 0, 0), (ABS_HAT0Y, -1, 1, 0, 0)) if self.HAT else ()
        for axis, lo, hi, fuzz, flat in (*((a, -32768, 32767, 16, 128) for a in (ABS_X, ABS_Y, ABS_RX, ABS_RY)),
                                         (ABS_Z, 0, self.TRIGGER_MAX, 0, 0), (ABS_RZ, 0, self.TRIGGER_MAX, 0, 0), *hats):
            _ioctl(fd, UI_SET_ABSBIT, axis)
            _ioctl(fd, UI_ABS_SETUP, struct.pack("=H2x6i", axis, 0, lo, hi, fuzz, flat, 0))
        self._set_phys(fd, phys)
        _ioctl(fd, UI_DEV_SETUP, struct.pack("=4H80sI", self.BUS, self.vid, self.pid, self.VERSION, self.name.encode(), 16))
        _ioctl(fd, UI_DEV_CREATE, 0)
        return fd

    @staticmethod
    def _set_phys(fd, phys):
        import ctypes  # this request takes a pointer to text, but its size says "a pointer", which confuses fcntl
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.ioctl(fd, ctypes.c_ulong(UI_SET_PHYS), ctypes.c_char_p(phys.encode())) < 0:
            raise OSError(ctypes.get_errno(), "UI_SET_PHYS")

    def values(self, s):
        """{(event type, code): value} for the whole controller."""
        out = {(EV_KEY, code): int(name in s.b or (name == "misc" and "pad" in s.b)) for name, code in self.BUTTONS.items()}
        for axis, v in ((ABS_X, s.lx), (ABS_Y, s.ly), (ABS_RX, s.rx), (ABS_RY, s.ry)):
            out[EV_ABS, axis] = s16(v * 32767)
        out[EV_ABS, ABS_Z], out[EV_ABS, ABS_RZ] = round(s.lt * self.TRIGGER_MAX), round(s.rt * self.TRIGGER_MAX)
        if self.HAT:
            out[EV_ABS, ABS_HAT0X] = ("right" in s.b) - ("left" in s.b)
            out[EV_ABS, ABS_HAT0Y] = ("down" in s.b) - ("up" in s.b)
        return out

    def send(self, state):
        now = self.values(state)
        changes = [(k, v) for k, v in now.items() if self.sent.get(k, 0) != v]
        self.sent = now
        if changes:
            os.write(self.fd, b"".join(EVENT.pack(0, 0, kind, code, v) for (kind, code), v in changes)
                     + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))

    def handle(self):
        rumble = None
        data = os.read(self.fd, EVENT.size * 16)
        for _s, _u, kind, code, value in EVENT.iter_unpack(data):
            if kind == EV_UINPUT and code == 1:    # a game uploads an effect: remember its two strengths
                buf = bytearray(104)
                struct.pack_into("=I", buf, 0, value)
                _ioctl(self.fd, UI_BEGIN_FF_UPLOAD, buf)
                self.effects[struct.unpack_from("=h", buf, 10)[0]] = struct.unpack_from("=HH", buf, 8 + 16)
                struct.pack_into("=i", buf, 4, 0)
                _ioctl(self.fd, UI_END_FF_UPLOAD, buf)
            elif kind == EV_UINPUT and code == 2:  # and erases it
                buf = bytearray(12)
                struct.pack_into("=I", buf, 0, value)
                _ioctl(self.fd, UI_BEGIN_FF_ERASE, buf)
                self.effects.pop(struct.unpack_from("=I", buf, 8)[0], None)
                _ioctl(self.fd, UI_END_FF_ERASE, buf)
                rumble = (0, 0)
            elif kind == EV_FF:
                rumble = self.effects.get(code, (0, 0)) if value else (0, 0)
        return rumble

    def close(self):
        if self.fd is not None:
            try:
                _ioctl(self.fd, UI_DEV_DESTROY, 0)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None


class XboxSeries(Xbox):
    BUTTONS = {**Xbox.BUTTONS, "misc": 0xA7}
    TRIGGER_MAX = 1023
    VERSION = 0x0507


class XboxElite2(Xbox):
    BUTTONS = {**Xbox.BUTTONS, "l4": 0x224, "r4": 0x225, "l5": 0x226, "r5": 0x227}
    TRIGGER_MAX = 1023
    VERSION = 0x0407


class GenericPad(XboxElite2):
    """Our own model, not a copy of one: you choose what each button is, and Steam treats it as a generic gamepad. Its library maps the four grip buttons
    and the Record key by itself, so no mapping has to be written."""
    BUTTONS = {**XboxElite2.BUTTONS, "misc": 0xA7}
    VERSION = 0x0001
    with_motion = False  # set before open() when the real controller has motion sensors
    motion_fd = None

    def open(self, phys):
        if self.with_motion:
            # A second input device for the sensors. Steam's library pairs it with the gamepad whose serial number
            # matches; uinput can't set one, and two empty ones match. So it goes first, ready for the gamepad.
            self.motion_fd = self._open_motion(phys)
            time.sleep(0.3)  # udev has to let Steam read it before the gamepad appears
        return super().open(phys)

    def _open_motion(self, phys):
        fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        for kind in (EV_ABS, EV_MSC):
            _ioctl(fd, UI_SET_EVBIT, kind)
        _ioctl(fd, UI_SET_MSCBIT, MSC_TIMESTAMP)
        _ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_ACCELEROMETER)
        for axis in range(6):  # ABS_X to ABS_Z are the accelerometer, ABS_RX to ABS_RZ the gyroscope
            _ioctl(fd, UI_SET_ABSBIT, axis)
            span, res = (8 * ACCEL_RES, ACCEL_RES) if axis < 3 else (2000 * GYRO_RES, GYRO_RES)
            _ioctl(fd, UI_ABS_SETUP, struct.pack("=H2x6i", axis, 0, -span, span, 0, 0, res))
        self._set_phys(fd, phys)
        _ioctl(fd, UI_DEV_SETUP, struct.pack("=4H80sI", self.BUS, self.vid, self.pid, self.VERSION,
                                              f"{self.name} Motion Sensors".encode(), 0))
        _ioctl(fd, UI_DEV_CREATE, 0)
        return fd

    def send(self, state):
        super().send(state)
        if self.motion_fd is None:
            return
        values = [*(round(v * ACCEL_RES) for v in state.accel), *(round(v * GYRO_RES) for v in state.gyro)]
        # The timestamp always differs, so the kernel passes on every sample, also from a controller lying still.
        stamp = time.monotonic_ns() // 1000 & 0x7FFFFFFF
        os.write(self.motion_fd, b"".join(EVENT.pack(0, 0, EV_ABS, a, v) for a, v in enumerate(values))
                 + EVENT.pack(0, 0, EV_MSC, MSC_TIMESTAMP, stamp) + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))

    def close(self):
        if self.motion_fd is not None:
            try:
                _ioctl(self.motion_fd, UI_DEV_DESTROY, 0)
            except OSError:
                pass
            os.close(self.motion_fd)
            self.motion_fd = None
        super().close()


class PlayStation3(Xbox):
    """Laid out as the kernel's Sony driver reports a real one; the version number says so to Steam's library."""
    BUTTONS = {"a": 0x130, "b": 0x131, "y": 0x133, "x": 0x134, "lb": 0x136, "rb": 0x137, "l2": 0x138, "r2": 0x139,
               "back": 0x13A, "start": 0x13B, "guide": 0x13C, "l3": 0x13D, "r3": 0x13E,
               "up": 0x220, "down": 0x221, "left": 0x222, "right": 0x223}
    VERSION = 0x8111
    HAT = False

    def values(self, s):
        out = super().values(s)
        for name, pull in (("l2", s.lt), ("r2", s.rt)):
            out[EV_KEY, self.BUTTONS[name]] = int(name in s.b or pull > 0.1)
        return out


class SteamPad(GenericPad):
    """A model Steam recognises by its USB ID alone: every button, on the standard layout."""
    VERSION = 0x0100


class Keyboard(Xbox):
    """For buttons set to type a key, such as Steam's screenshot key."""

    def open(self, phys):
        self.held = set()
        self.fd = fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        _ioctl(fd, UI_SET_EVBIT, EV_KEY)
        for code in (*range(1, 249), *MOUSE_BUTTONS):
            _ioctl(fd, UI_SET_KEYBIT, code)
        _ioctl(fd, UI_SET_EVBIT, EV_REL)  # it never moves, but without the axes its mouse buttons are ignored
        for axis in (0, 1):
            _ioctl(fd, UI_SET_RELBIT, axis)
        self._set_phys(fd, phys)
        _ioctl(fd, UI_DEV_SETUP, struct.pack("=4H80sI", self.BUS, self.vid, self.pid, self.VERSION, self.name.encode(), 0))
        _ioctl(fd, UI_DEV_CREATE, 0)
        return fd

    def send(self, state):
        now = {c for name in state.b for c in key_codes(name)}
        if now == self.held:
            return
        # modifiers go down first and come up last
        changes = [(c, 1) for c in sorted(now - self.held, key=lambda c: c not in MODIFIER_KEYS)] + \
                  [(c, 0) for c in sorted(self.held - now, key=lambda c: c in MODIFIER_KEYS)]
        self.held = now
        for code, value in changes:
            os.write(self.fd, EVENT.pack(0, 0, EV_KEY, code, value) + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))


_STANDARD = ("a", "b", "x", "y", "up", "down", "left", "right", "lb", "rb", "l2", "r2", "back", "start", "guide", "l3", "r3")
_FOUR = ("l4", "r4", "l5", "r5")


def carries(identity):
    """What Steam can receive from a controller shown as this model."""
    cls = IDENTITIES[identity][2]
    extra = {EightBitDo: _FOUR, EightBitDoPro2: ("l4", "r4"), SteamDeck: (*_FOUR, "misc", "pad"),
             SteamController2026: (*_FOUR, "misc", "pad"), SteamController2015: ("l4", "r4", "pad"),
             Horipad: (*_FOUR, "misc"), DualSense: ("misc", "mute", "pad"), DualSenseEdge: (*_FOUR, "misc", "mute", "pad"),
             DualShock4: ("misc", "pad"), PlayStation3: (), SwitchPro: ("misc",), SteamPad: (*_FOUR, "misc"),
             Xbox: (), XboxSeries: ("misc",), XboxElite2: _FOUR, GenericPad: (*_FOUR, "misc")}[cls]
    sony = cls in (DualSense, DualSenseEdge, DualShock4)
    return {"buttons": [*_STANDARD, *extra],
            "gyro": cls not in (Xbox, XboxSeries, XboxElite2, PlayStation3, SteamPad),
            "touchpad": sony or cls in (SteamDeck, SteamController2026, SteamController2015),
            "battery": sony or cls in (EightBitDo, EightBitDoPro2, SwitchPro, Horipad),
            "color": sony, "player": cls in (DualSense, DualSenseEdge, SwitchPro),
            "rumble": cls is not SteamController2015, "keys": cls is GenericPad}


# ---------------------------------------------------------------- identities
IDENTITIES = {  # key -> (brand, name, class, vendor, product)
    "ultimate2": ("8BitDo", "8BitDo Ultimate 2 Wireless Controller", EightBitDo, 0x2DC8, 0x6012),
    "pro3": ("8BitDo", "8BitDo Pro 3", EightBitDo, 0x2DC8, 0x6009),
    "pro2": ("8BitDo", "8BitDo Pro 2", EightBitDoPro2, 0x2DC8, 0x6003),
    "sn30pro": ("8BitDo", "8BitDo SN30 Pro", EightBitDo, 0x2DC8, 0x6001),
    "steamdeck": ("Steam", "Steam Deck Controller", SteamDeck, 0x28DE, 0x1205),
    "steamcontroller2": ("Steam", "Steam Controller (2026)", SteamController2026, 0x28DE, 0x1302),
    "steamcontroller": ("Steam", "Steam Controller (2015)", SteamController2015, 0x28DE, 0x1106),
    "horipad": ("Steam", "HORIPAD for Steam", Horipad, 0x0F0D, 0x01AB),
    "dualsense": ("PlayStation", "DualSense Wireless Controller", DualSense, 0x054C, 0x0CE6),
    "dualsenseedge": ("PlayStation", "DualSense Edge Wireless Controller", DualSenseEdge, 0x054C, 0x0DF2),
    "dualshock4": ("PlayStation", "DualShock 4 Wireless Controller", DualShock4, 0x054C, 0x09CC),
    "ps3": ("PlayStation", "PlayStation 3 Controller", PlayStation3, 0x054C, 0x0268),
    "switchpro": ("Nintendo", "Nintendo Switch Pro Controller", SwitchPro, 0x057E, 0x2009),
    "switch2pro": ("Nintendo", "Nintendo Switch 2 Pro Controller", SteamPad, 0x057E, 0x2069),
    "joyconpair": ("Nintendo", "Joy-Con pair", SteamPad, 0x057E, 0x2008),
    "joyconleft": ("Nintendo", "Joy-Con (L)", SteamPad, 0x057E, 0x2006),
    "joyconright": ("Nintendo", "Joy-Con (R)", SteamPad, 0x057E, 0x2007),
    "xbox360": ("Xbox", "Microsoft X-Box 360 pad", Xbox, 0x045E, 0x028E),
    "xboxseries": ("Xbox", "Microsoft Xbox Series S|X Controller", XboxSeries, 0x045E, 0x0B12),
    "xboxelite2": ("Xbox", "Microsoft X-Box One Elite 2 pad", XboxElite2, 0x045E, 0x0B00),
    # 1209 is the open-source vendor number; the product number is made up per controller (custom_pid).
    "generic": ("Generic", "Generic controller", GenericPad, 0x1209, 0xC000),
}


def make_target(identity, mac):
    _brand, name, cls, vid, pid = IDENTITIES[identity]
    return cls(vid, pid, name, mac)


# ------------------------------------------------------------ live settings
def check_live(data):
    """Settings the app may change while we run, with anything invalid replaced."""
    data = data if isinstance(data, dict) else {}

    def number(name, low, high, default):
        v = data.get(name)
        return min(high, max(low, v)) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else default
    color = str(data.get("color", ""))
    return {"rumble": int(number("rumble", 0, 150, 100)), "test": number("test", 0, 1e11, 0),
            "check": number("check", 0, 1e11, 0), "color": color if re.fullmatch("#[0-9a-fA-F]{6}", color) else ""}


def read_live(path):
    """The app writes these as the logged-in user, so trust nothing: a small ordinary file, or nothing."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, AttributeError):
        return check_live({})
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2048:
            return check_live({})
        return check_live(json.loads(os.read(fd, 2048) or b"{}"))
    except (OSError, ValueError, RecursionError):
        return check_live({})
    finally:
        os.close(fd)


def scaled(level, percent):
    return tuple(min(65535, v * percent // 100) for v in level)


# ------------------------------------------------------------------- bridge
class Bridge(threading.Thread):
    """One real controller and its virtual twin."""

    def __init__(self, found, key, identity, mapping="", custom=None):
        super().__init__(daemon=True)
        self.found, self.key, self.identity, self.mapping = found, key, identity, mapping
        # button set-up: every generic controller has one, other models once a button has been given a job
        self.generic, self.reported = identity == "generic", None
        self.custom = (custom or {}) if self.generic or (custom or {}).get("assign") or (custom or {}).get("sequence") else None
        # Stable made-up address (the 02 marks it as locally assigned), so Steam keeps per-controller settings.
        self.mac = b"\x02" + hashlib.sha256(f"{key}/{found.port}/{identity}".encode()).digest()[:5]
        self.stopping = False
        self.retry_at = 0.0

    def hide(self):
        """Steam must not see the same controller twice."""
        for node in {*self.found.nodes, self.found.event, self.found.hidraw} - {""}:
            try:
                os.chmod(node, 0o600)
            except OSError as e:
                log.warning("%s: %s", node, e)

    def run(self):
        source = target = keys = None
        where = "Bluetooth" if self.found.bluetooth else f"USB port {self.found.port}"
        try:
            source = Source(self.found, self.mapping, self.custom)
            target = make_target(self.identity, self.mac)
            if self.generic:
                target.pid, target.name = custom_pid(self.key), self.custom.get("name") or target.name
                target.with_motion = source.has_motion
            target.open(PHYS_PREFIX + self.key)
            if self.custom and any(map(key_codes, self.custom.get("assign", {}).values())):
                keys = Keyboard(0x1209, custom_pid(self.key) ^ 0x1000, "Controller Bridge keys", self.mac)
                keys.open(PHYS_PREFIX + self.key)
            self.hide()
            log.info("%s (%s, %s) is shown to Steam as %s", self.found.name, self.key, where, target.name)
            self.pump(source, target, keys)
        except OSError as e:
            if e.errno == errno.ENODEV:
                log.info("%s (%s) disconnected", self.found.name, self.key)
            else:
                log.error("%s (%s): %s (trying again in 10s)", self.found.name, self.key, e)
                self.retry_at = time.monotonic() + 10
        except Exception:
            log.exception("%s (%s): unexpected problem (trying again in 10s)", self.found.name, self.key)
            self.retry_at = time.monotonic() + 10
        finally:
            for x in (keys, target, source):
                if x:
                    x.close()

    def pump(self, source, target, keys=None):
        last = rumble_until = test_until = next_live = next_battery = reported_at = 0.0
        waiting = guide = False
        qam = 0.0
        live, tested, lights = check_live({}), None, (None, None)
        while not self.stopping:
            timeout = max(0.0, last + MOTION_INTERVAL - time.monotonic()) if waiting else HEARTBEAT
            ready, _, _ = select.select([*source.fds, target.fd], [], [], timeout)
            now = time.monotonic()
            if now >= next_live:
                next_live = now + 0.25
                live = read_live(LIVE / f"{self.key.lower()}.json")
                if tested is None:
                    tested = live["test"]  # an old request from before we started
                elif live["test"] != tested:
                    tested = live["test"]
                    source.rumble(*scaled((0xC000, 0xC000), live["rumble"]))
                    test_until = now + 0.8
            if now >= next_battery:
                next_battery = now + 10
                source.refresh_battery()
            if test_until and now > test_until:
                source.rumble(0, 0)
                test_until = 0.0
            if target.fd in ready:
                level = target.handle()
                if level is not None:
                    source.rumble(*scaled(level, live["rumble"]))
                    rumble_until = now + target.RUMBLE_TIMEOUT if target.RUMBLE_TIMEOUT and any(level) else 0.0
            color = tuple(bytes.fromhex(live["color"][1:])) if live["color"] else target.color
            if (color, target.player) != lights:
                lights = color, target.player
                set_leds(source.found.leds, color, target.player)
            if rumble_until and now > rumble_until:
                source.rumble(0, 0)
                rumble_until = 0.0
            news = {source.read(fd) for fd in ready if fd != target.fd}
            waiting = waiting or "motion" in news
            if "pad" in news or now - last >= (MOTION_INTERVAL if waiting else HEARTBEAT):
                state = source.state()
                home = "guide" in state.b  # the real Home button, which also wakes the TV
                qam = quick_access(state.b, IDENTITIES[self.identity][2] in (SteamDeck, SteamController2026), now, qam)
                target.send(state)
                if keys:
                    keys.send(state)
                last, waiting = now, False
                checking = time.time() - live["check"] < 5
                held = source.active()  # for the set-up screen, which every model has
                if held != self.reported or (checking and now - reported_at >= 0.2):
                    self.reported, reported_at = held, now
                    self.report(source.snapshot(state))
                if home != guide:
                    guide = not guide
                    if guide:
                        self.announce_guide()

    def report(self, seen):
        """For the app's setup and check-up screens: what the controller is sending."""
        try:
            tmp = GUIDE.parent / f".inputs.{threading.get_ident()}"
            tmp.write_text(json.dumps(seen))
            tmp.chmod(0o644)
            os.replace(tmp, GUIDE.parent / f"inputs-{self.key.lower()}.json")
        except OSError as e:
            log.debug("inputs: %s", e)

    def announce_guide(self):
        try:
            tmp = GUIDE.with_suffix(f".{threading.get_ident()}")
            tmp.write_text(f"{self.key} {time.time()}\n")
            os.replace(tmp, GUIDE)
        except OSError as e:
            log.debug("guide: %s", e)


# ------------------------------------------------------------------- config
RENAMED = {"gamesirpro": "generic", "custom": "generic"}


def check_custom(data):
    """A generic controller's settings with anything invalid left out."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(data.get("name", "")))[:40]
    assign = {k: v for k, v in dict(data.get("assign") or {}).items() if INPUT_RE.fullmatch(k) and (v in TARGETS or key_codes(str(v)))}
    out = {"name": name, "assign": dict(list(assign.items())[:80])}
    return {**out, "sequence": True} if data.get("sequence") else out


def pack_custom(data):
    return base64.urlsafe_b64encode(json.dumps(check_custom(data)).encode()).decode().rstrip("=")


def load(path=CONFIG):
    """({controller: identity}, {controller: mapping}), ignoring anything invalid."""
    data = json.loads(path.read_text())
    devices = {k: RENAMED.get(v, v) for k, v in data.get("devices", {}).items() if ID_RE.fullmatch(k)}
    devices = {k: v for k, v in devices.items() if v in IDENTITIES}
    maps = {k: v for k, v in data.get("maps", {}).items() if k in devices and MAPPING_RE.fullmatch(str(v))}
    return devices, maps


def load_custom(path=CONFIG):
    data = json.loads(path.read_text()).get("custom", {})
    return {k: check_custom(v) for k, v in data.items() if ID_RE.fullmatch(k) and isinstance(v, dict)}


def write_config(pairs, path):
    """Used by setup-controllers.sh: save arguments like 2dc8:3106=ultimate2 or aa:bb:cc:dd:ee:ff=dualsense[=mapping].
    A generic controller adds its settings: KEY=generic=[mapping]=packed."""
    devices, maps, custom = {}, {}, {}
    for pair in pairs:
        key, _, rest = pair.partition("=")
        identity, _, rest = rest.partition("=")
        mapping, _, packed = rest.partition("=")
        identity = RENAMED.get(identity, identity)
        if not ID_RE.fullmatch(key) or identity not in IDENTITIES or (mapping and not MAPPING_RE.fullmatch(mapping)):
            sys.exit(f"Bad controller setting: {pair}")
        devices[key] = identity
        if mapping:
            maps[key] = mapping
        if packed:
            try:
                custom[key] = check_custom(json.loads(base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4))))
            except (ValueError, TypeError, AttributeError):
                sys.exit(f"Bad controller setting: {key}")
    owner = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID") or ""  # who may change the live settings
    Path(path).write_text(json.dumps({"devices": devices, "maps": maps, "custom": custom,
                                      "owner": int(owner) if owner.isdigit() else 0}, indent=2) + "\n")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if sys.argv[1:2] == ["--write-config"]:
        return write_config(sys.argv[3:], sys.argv[2])
    devices, maps = load()
    custom = load_custom()
    for node in ("/dev/uhid", "/dev/uinput"):  # fail now, before any controller is hidden
        os.close(os.open(node, os.O_RDWR))
    READY.touch()
    try:
        LIVE.mkdir(mode=0o700, exist_ok=True)
        os.chown(LIVE, int(json.loads(CONFIG.read_text()).get("owner", 0)), -1)
    except (OSError, ValueError, TypeError) as e:
        log.warning("Live settings are off: %s", e)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    bridges = {}
    try:
        while True:
            for found in find_controllers():
                key = next((i for i in found.ids if i in devices), None)
                old = bridges.get(found.event)
                if key and not (old and (old.is_alive() or time.monotonic() < old.retry_at)):
                    bridges[found.event] = Bridge(found, key, devices[key], maps.get(key, ""), custom.get(key))
                    bridges[found.event].start()
            time.sleep(0.5)
    finally:
        READY.unlink(missing_ok=True)
        for b in bridges.values():
            b.stopping = True
        for b in bridges.values():
            b.join(timeout=1)


if __name__ == "__main__":
    main()
