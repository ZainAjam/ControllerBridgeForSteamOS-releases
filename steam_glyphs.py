"""Button pictures ("glyphs") for Steam's Big Picture, one set per controller profile ("Show in Steam as").

Steam has no setting for this. It picks picture files by controller type, so the only way to change what it shows is to
replace those files. The rules followed here:
  - Steam checks file sizes when it starts and downloads files of the wrong size again, so a replacement is padded to
    exactly the original's size, and one that is too big is refused.
  - A file is only replaced when its original is known for certain (it matches Steam's own list of installed files), and
    that original is kept until it has been put back.
  - Which file belongs to which button is read from Steam's own interface code, so it follows Steam's updates.
"""
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

from controller_spoof import IDENTITIES

STEAM = Path(os.environ.get("CONTROLLER_WAKE_STEAM", Path.home() / ".local/share/Steam"))
PICTURES = "controller_base/images/api/knockout"  # served to Big Picture as /steaminputglyphs/
MAX_SVG = 20_000

# Steam's name for a controller type -> (ours, its Home button picture). A Steam Deck's is text, not a picture.
TYPES = {
    "controller_8bitdo": ("8BitDo", "8bitdo_button_home"),
    "controller_xbox360": ("Xbox 360", "xbox_button_logo"),
    "controller_xboxone": ("Xbox One / Series", "xbox_button_logo"),
    "controller_xboxelite": ("Xbox Elite", "xbox_button_logo"),
    "controller_ps3": ("PlayStation 3", "ps4_button_logo"),
    "controller_ps4": ("PlayStation 4", "ps4_button_logo"),
    "controller_ps5": ("PlayStation 5", "ps4_button_logo"),
    "controller_ps5_edge": ("PlayStation 5 Edge", "ps4_button_logo"),
    "controller_switch_pro": ("Switch Pro", "switchpro_button_home"),
    "controller_switch2_pro": ("Switch 2 Pro", "switchpro_button_home"),
    "controller_steamcontroller_neptune": ("Steam Deck", None),
    "controller_steamcontroller_triton": ("Steam Controller (2026)", "sc_button_steam"),
    "controller_steamcontroller_gordon": ("Steam Controller (2015)", "sc_button_steam"),
    "controller_hori_steam": ("HORIPAD for Steam", "sc_button_steam"),
    "controller_generic": ("Generic controller", "xbox_button_logo"),
    "controller_switch_joycon_pair": ("Joy-Con pair", "switchpro_button_home"),
    "controller_switch_joycon_left": ("Joy-Con (L)", "switchpro_button_home"),
    "controller_switch_joycon_right": ("Joy-Con (R)", "switchpro_button_home"),
}
ULTIMATE, PRO, SN30 = 5, 3, 4  # Steam's styles within its 8BitDo type
IDENTITY_TYPES = {  # the models of "Show in Steam as"
    "ultimate2": ("controller_8bitdo", ULTIMATE), "pro3": ("controller_8bitdo", PRO), "pro2": ("controller_8bitdo", PRO),
    "sn30pro": ("controller_8bitdo", SN30), "steamdeck": ("controller_steamcontroller_neptune", 0),
    "steamcontroller2": ("controller_steamcontroller_triton", 0), "steamcontroller": ("controller_steamcontroller_gordon", 0),
    "horipad": ("controller_hori_steam", 0), "dualsense": ("controller_ps5", 0), "dualsenseedge": ("controller_ps5_edge", 0),
    "dualshock4": ("controller_ps4", 0), "switchpro": ("controller_switch_pro", 0), "xbox360": ("controller_xbox360", 0),
    "xboxseries": ("controller_xboxone", 0), "xboxelite2": ("controller_xboxelite", 0),
    "generic": ("controller_generic", 0),
    "ps3": ("controller_ps3", 0), "switch2pro": ("controller_switch2_pro", 0),
    "joyconpair": ("controller_switch_joycon_pair", 0), "joyconleft": ("controller_switch_joycon_left", 0),
    "joyconright": ("controller_switch_joycon_right", 0),
}
PROFILE_NAMES = {k: v[1] for k, v in IDENTITIES.items()}
NATIVE_TYPES = {  # models Steam knows by their USB ID
    (0x054C, 0x0CE6): "controller_ps5", (0x054C, 0x0DF2): "controller_ps5_edge", (0x054C, 0x0268): "controller_ps3",
    (0x057E, 0x2069): "controller_switch2_pro", (0x28DE, 0x1205): "controller_steamcontroller_neptune",
    (0x28DE, 0x1102): "controller_steamcontroller_gordon", (0x28DE, 0x1106): "controller_steamcontroller_gordon",
    (0x28DE, 0x1142): "controller_steamcontroller_gordon", (0x045E, 0x0B00): "controller_xboxelite",
    (0x045E, 0x0B12): "controller_xboxone", (0x045E, 0x0B13): "controller_xboxone",
    (0x045E, 0x02EA): "controller_xboxone", (0x045E, 0x02FD): "controller_xboxone",
}
NATIVE_8BITDO = {0x6012: ULTIMATE, 0x6009: PRO, 0x6003: PRO, 0x6006: PRO, 0x6001: SN30, 0x6101: SN30}
PROTOCOL_TYPES = {"X-input": "controller_xbox360", "PlayStation": "controller_ps4", "Nintendo Switch": "controller_switch_pro",
                  "HORIPAD Steam": "controller_hori_steam", "Steam": "controller_steamcontroller_triton"}

BUTTONS = [  # Steam's source.input numbers -> what we call it
    ("home", "Home / Guide"),
    ("4.12", "A (bottom)"), ("4.10", "B (right)"), ("4.11", "X (left)"), ("4.9", "Y (top)"),
    ("5.53", "Left bumper"), ("5.54", "Right bumper"),
    ("6.13", "Left trigger"), ("7.13", "Right trigger"), ("6.15", "Left trigger, soft pull"), ("7.15", "Right trigger, soft pull"),
    ("5.51", "View / Select"), ("5.52", "Menu / Start"), ("5.68", "Share / Capture"),
    ("5.57", "Back button, upper left (L4)"), ("5.58", "Back button, upper right (R4)"),
    ("5.55", "Back button, lower left (L5, PL)"), ("5.56", "Back button, lower right (R5, PR)"),
    ("3.13", "Left stick click"), ("12.13", "Right stick click"), ("3.0", "Left stick"), ("12.0", "Right stick"),
    ("13.1", "D-pad up"), ("13.5", "D-pad down"), ("13.7", "D-pad left"), ("13.3", "D-pad right"),
]
BUTTON_IDS = {b for b, _ in BUTTONS}
NAME_RE = re.compile(r"[a-z0-9_-]{1,60}")


class GlyphError(Exception):
    pass


def profile(identity, ids, protocol):
    """What a controller's pictures belong to: the model it is shown as, else "type:style" for what it is."""
    if identity in IDENTITY_TYPES:
        return identity
    if ids and ids[0] == 0x2DC8 and ids[1] in NATIVE_8BITDO:
        return f"controller_8bitdo:{NATIVE_8BITDO[ids[1]]}"
    if not ids and not protocol:
        return None
    return (NATIVE_TYPES.get(ids) or PROTOCOL_TYPES.get(protocol, "controller_generic")) + ":0"


def profile_type(key):
    """(type, style) Steam gives a profile, or None if it isn't one."""
    if key in IDENTITY_TYPES:
        return IDENTITY_TYPES[key]
    kind, _, style = str(key).partition(":")
    return (kind, int(style)) if kind in TYPES and style.isdigit() else None


def profile_name(key):
    return PROFILE_NAMES.get(key) or TYPES[profile_type(key)[0]][0] + " (its own profile)"


# ------------------------------------------------------- what Steam has installed
_cache = {}


def _table():
    """{type: [(button, style or None, knockout, picture)]} from the interface code, in Steam's order (first match wins)."""
    ui = STEAM / "steamui"
    hit = _cache.get("table")
    try:
        if hit and (hit[0].stat().st_mtime_ns, hit[0].stat().st_size) == hit[1]:
            return hit[2]
    except OSError:
        pass  # Steam was updated
    for f in sorted(ui.glob("*.js"), key=lambda f: -f.stat().st_size):
        code = f.read_text(encoding="utf-8", errors="replace")
        if "/steaminputglyphs/switchpro_button_minus.svg" not in code or "eSource:" not in code:
            continue
        numbers = {n: name for n, name in re.findall(r"\b(\d+):[`\"'](controller_[a-z0-9_]+)[`\"']", code) if name in TYPES}
        out = {}
        parts = re.split(r"[,{](\d+):\[(?=\{[^{}]*eSource:)", code)
        for n, block in zip(parts[1::2], parts[2::2]):
            rows = []
            for entry in re.findall(r"\{([^{}]*)\}", block.split("]", 1)[0]):
                src, inp = re.search(r"\beSource:(\d+)", entry), re.search(r"\beInput:(\d+)", entry)
                pic = re.search(r"/steaminputglyphs/([a-z0-9_-]+)\.svg", entry)
                style = re.search(r"\beControllerStyle:(\d+)", entry)
                if src and inp and pic:
                    rows.append((f"{src[1]}.{inp[1]}", int(style[1]) if style else None, "bKnockout:!0" in entry, pic[1]))
            if n in numbers and rows:
                out[numbers[n]] = rows
        if len(out) >= 8:
            st = f.stat()
            _cache["table"] = f, (st.st_mtime_ns, st.st_size), out
            return out
    raise GlyphError("Couldn't read which pictures Steam uses. Steam may have changed in an update; your pictures were left as they are.")


def files_for(kind, style, button):
    """The picture files Steam may show for one button of one controller type."""
    if button == "home":
        home = TYPES[kind][1]
        return (home,) if home else ()
    found = []
    for knockout in (False, True):
        for b, s, k, pic in _table().get(kind, ()):
            if b == button and s in (None, style) and k == knockout:
                if pic not in found:
                    found.append(pic)
                break
    return tuple(found)


def _manifest():
    """{picture: {(size, crc): time}} from Steam's lists of installed files."""
    lists = sorted((STEAM / "package").glob("*.installed"))
    stamp = [(f, f.stat().st_mtime_ns) for f in lists]
    if _cache.get("manifest", (None,))[0] != stamp:
        out = {}
        for f in lists:
            for name, size, when, crc in re.findall(re.escape(PICTURES) + r"/([a-z0-9_-]+)\.svg,(\d+);(\d+);(\d+)",
                                                    f.read_text(errors="replace")):
                out.setdefault(name, {})[int(size), int(crc)] = int(when)
        _cache["manifest"] = stamp, out
    return _cache["manifest"][1]


def _read(path):
    try:
        return path.read_bytes()
    except OSError:
        return None


# ------------------------------------------------------------------- pictures
def _numbers(d, digits):
    """A path's coordinates with fewer decimals and no spare characters."""
    out, prev = [], ""
    for tok in re.findall(r"[A-Za-z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d):
        if not tok.isalpha():
            tok = f"{float(tok):.{digits}f}"
            tok = (tok.rstrip("0").rstrip(".") if "." in tok else tok).replace("-0.", "-.")
            tok = "0" if tok in ("-0", "") else tok[1:] if tok.startswith("0.") else tok
            if prev and not prev.isalpha() and not tok.startswith("-") and not (tok[0] == "." and "." in prev):
                out.append(" ")
        out.append(tok)
        prev = tok
    return "".join(out)


def shrink(svg, digits=2):
    """The same picture in fewer bytes."""
    def path(m):
        d = m[1]
        if re.search(r"[aA]", d):  # arcs may be written with their flags run together
            return m[0]
        return f' d="{_numbers(d, digits + 1 if re.search("[a-y]", d) else digits)}"'
    s = re.sub(r"<!--.*?-->", "", svg, flags=re.S)
    s = re.sub(r"\sd=\"([^\"]*)\"", path, s)
    if "<clipPath" not in s:
        s = re.sub(r'\sclip-rule="\w+"', "", s)
    return re.sub(r"\s+", " ", re.sub(r">\s+<", "><", s)).strip()


def fit(svg, size):
    """The least changed version that fits in this many bytes, or None."""
    for make in (lambda: svg, lambda: shrink(svg), lambda: shrink(svg, 1)):
        out = make().encode()
        if len(out) <= size:
            return out
    return None


def check_svg(svg):
    """Refuse anything that isn't a plain, self-contained picture."""
    if not isinstance(svg, str) or len(svg.encode()) > MAX_SVG:
        raise GlyphError("That picture is too large.")
    if re.search(r"<!|<\?|<\s*(?:\w+:)?(?:script|style|foreignObject|use|animate|set)\b|\son\w+\s*=|url\s*\(|@import", svg, re.I):
        raise GlyphError("That SVG uses features that aren't allowed here. Export it as a plain SVG or a PNG.")
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        raise GlyphError("That isn't a valid SVG picture.") from None
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise GlyphError("That isn't a valid SVG picture.")
    for e in root.iter():
        for k, v in e.attrib.items():
            if k.endswith("href") and not re.match(r"data:image/(png|webp);base64,[A-Za-z0-9+/=]+$", v):
                raise GlyphError("That SVG refers to another file. Export it as a plain SVG or a PNG.")
    return svg


def clean_choice(c):
    if not isinstance(c, dict):
        raise GlyphError("Bad picture choice")
    out = {}
    if c.get("pic"):
        if not NAME_RE.fullmatch(str(c["pic"])):
            raise GlyphError("Unknown picture")
        out["pic"] = str(c["pic"])
    if c.get("svg"):
        out["svg"] = check_svg(c["svg"])
    if c.get("label"):
        out["label"] = str(c["label"])[:40]
    if "pic" not in out and "svg" not in out:
        raise GlyphError("Bad picture choice")
    return out


# ------------------------------------------------------------------ sets per profile
class Glyphs:
    """The saved sets, and the files in Steam's folder that they change.

    A set belongs to a profile and is in Steam's folder while a controller in the list uses that profile.
    controllers, wherever it is passed: {key: (name, profile or None)} for every controller in the app's list.
    """

    def __init__(self, folder):
        self.path = Path(folder) / "glyphs.json"
        self.originals = Path(folder) / "steam-glyph-originals"
        self.mine = Path(folder) / "my-glyphs"  # the person's own pictures, offered beside Steam's
        self.lock = threading.RLock()

    def load(self):
        try:
            d = json.loads(self.path.read_text())
            return {"sets": dict(d.get("sets", {})), "written": dict(d.get("written", {})), "changed": d.get("changed", 0)}
        except FileNotFoundError:
            return {"sets": {}, "written": {}, "changed": 0}
        except (ValueError, AttributeError, TypeError):
            raise GlyphError(f"{self.path} is damaged. Delete it to start again.") from None

    def _save(self, d):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, self.path)

    def own(self):
        """{name: SVG} of the usable pictures in my-glyphs."""
        out = {}
        for f in sorted(self.mine.glob("*.svg")):
            data = _read(f)
            if data is None or not NAME_RE.fullmatch(f.stem):
                continue
            try:
                out[f.stem] = check_svg(data.decode().strip())
            except (GlyphError, UnicodeDecodeError):
                pass
        return out

    def original(self, name):
        """Steam's own version of a picture, or None if we can't be sure of it."""
        known = _manifest().get(name, {})
        for data in (_read(STEAM / PICTURES / f"{name}.svg"), _read(self.originals / f"{name}.svg")):
            if data is not None and (len(data), zlib.crc32(data)) in known:
                return data
        return None

    def _wanted(self, d, controllers):
        """({file: bytes}, {file: profile whose picture it is}, problems). The set saved last wins a shared file."""
        want, owner, problems = {}, {}, []
        used = {p for _n, p in controllers.values()}
        for key, s in d["sets"].items():
            if not s.get("on") or key not in used or not profile_type(key):
                continue
            for button, label in BUTTONS:
                choice = s["pics"].get(button)
                for name in files_for(*profile_type(key), button) if choice else ():
                    orig = self.original(name)
                    if orig is None:
                        problems.append(f"{label}: Steam's own picture ({name}) isn't in its original state, so it was left alone.")
                        continue
                    data = self._render(choice, len(orig))
                    if data is None:
                        problems.append(f"{label}: the chosen picture has too much detail for this button. Choose a simpler one.")
                    else:
                        want[name], owner[name] = data.ljust(len(orig)), key
        return want, owner, problems

    def _render(self, choice, size):
        if "pic" in choice:
            src = self.original(choice["pic"]) or self.own().get(choice["pic"], "").encode()
            data = fit(src.decode(), size) if src else None
            if data:
                return data
        return fit(choice["svg"], size) if "svg" in choice else None

    def _put(self, name, data):
        target = STEAM / PICTURES / f"{name}.svg"
        tmp = target.with_name(f".{name}.controller-wake")
        tmp.write_bytes(data)
        os.chmod(tmp, 0o644)
        when = max(_manifest().get(name, {}).values(), default=None)
        if when:
            os.utime(tmp, (when, when))
        os.replace(tmp, target)

    def sync(self, controllers):
        """Make Steam's folder match the sets. Safe to repeat; also puts them back after a Steam update. Returns problems."""
        with self.lock:
            d = self.load()
            if not d["sets"] and not d["written"]:
                return []
            want, _owner, problems = self._wanted(d, controllers)
            return problems + self._write(d, want)

    def _write(self, d, want):
        problems, changed = [], False
        for name in sorted(set(want) | set(d["written"])):
            now, orig = _read(STEAM / PICTURES / f"{name}.svg"), self.original(name)
            if name in want:
                self.originals.mkdir(parents=True, exist_ok=True)
                if _read(self.originals / f"{name}.svg") != orig:
                    (self.originals / f"{name}.svg").write_bytes(orig)
                data = want[name]
            elif now is not None and zlib.crc32(now) != d["written"][name]:
                data = now  # Steam already replaced it
            else:
                data = orig
            if data is None:
                problems.append(f"Couldn't put back Steam's own picture {name}. Steam's next update will.")
                continue
            if name in want and d["written"].get(name) != zlib.crc32(data):
                d["written"][name] = zlib.crc32(data)
                self._save(d)  # before the file itself, so a change can always be recognised as ours
            if data != now:
                self._put(name, data)
                changed = True
            if name not in want:
                del d["written"][name]
                (self.originals / f"{name}.svg").unlink(missing_ok=True)
        if changed:
            d["changed"] = int(time.time())
        self._save(d)
        return problems

    def restore(self, forget=False):
        """Put every picture back, without needing to understand Steam's code. Returns how many."""
        with self.lock:
            d = self.load()
            n = len(d["written"])
            problems = self._write(d, {}) if n else []
            if problems:
                raise GlyphError(" ".join(problems))
            if forget:
                self.path.unlink(missing_ok=True)
                try:
                    self.originals.rmdir()
                except OSError:
                    pass
            return n

    def save_set(self, key, on, pics, controllers):
        if not profile_type(key):
            raise GlyphError("Unknown controller profile")
        if not isinstance(pics, dict) or not set(pics) <= BUTTON_IDS:
            raise GlyphError("Unknown button")
        pics = {b: clean_choice(c) for b, c in pics.items()}
        with self.lock:
            d = self.load()
            d["sets"].pop(key, None)  # it goes last, so it wins where profiles share a picture
            if pics:
                d["sets"][key] = {"on": bool(on), "pics": pics}
            want, _owner, problems = self._wanted(d, controllers)  # raises before anything is saved
            self._save(d)
            return problems + self._write(d, want)

    def describe(self, key, controllers):
        """Everything the editor needs for one profile."""
        if not profile_type(key):
            raise GlyphError("Unknown controller profile")
        d = self.load()
        kind, style = profile_type(key)
        users = {}
        for name, p in controllers.values():
            if p:
                users.setdefault(p, []).append(name)
        _want, owner, _ = self._wanted(d, controllers)
        mine = d["sets"].get(key, {"on": True, "pics": {}})
        rows = {}
        for button, label in BUTTONS:
            files = files_for(kind, style, button)
            sizes = [len(o) for o in map(self.original, files) if o]
            if not files or len(sizes) < len(files):
                continue
            row = rows.setdefault(files, {"ids": [], "labels": [], "pic": files[0], "size": min(sizes), "choice": None})
            row["ids"].append(button)
            row["labels"].append(label)
            row["choice"] = row["choice"] or mine["pics"].get(button)
        for files, row in rows.items():
            def uses(p):
                return any(f in files_for(*profile_type(p), b) for f in files for b in BUTTON_IDS)
            row["also"] = [f"{profile_name(p)} ({', '.join(n)})" for p, n in users.items() if p != key and uses(p)]
            taken = [owner[f] for f in files if f in owner and owner[f] != key]
            row["taken"] = profile_name(taken[0]) if taken else ""
        return {"key": key, "name": profile_name(key), "shown_as": TYPES[kind][0], "used_by": users.get(key, []),
                "on": mine["on"], "rows": list(rows.values()), "pics": mine["pics"],
                "looks": {TYPES[t][0]: {b: f[0] for b in BUTTON_IDS if (f := files_for(t, ULTIMATE, b))} for t in TYPES if t in _table()},
                "sets": [{"name": profile_name(k), "pics": s["pics"]} for k, s in d["sets"].items() if k != key and profile_type(k)],
                "restart": self.restart_needed(d)}

    def pictures(self):
        """{name: SVG}: the person's own pictures, then every picture Steam has in its original form."""
        out = {}
        for name in sorted(_manifest()):
            data = self.original(name)
            if data and len(data) <= MAX_SVG:
                out[name] = shrink(data.decode())
        if not out:
            raise GlyphError("Steam's button pictures weren't found on this PC.")
        return {**{k: v for k, v in self.own().items() if k not in out}, **out}

    def restart_needed(self, d=None):
        """Steam was already running when the pictures last changed, so it still shows the old ones."""
        d = d or self.load()
        try:
            pid = int((Path.home() / ".steam/steam.pid").read_text())
            ticks = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            boot = int(re.search(r"^btime (\d+)", Path("/proc/stat").read_text(), re.M)[1])
            return boot + ticks / os.sysconf("SC_CLK_TCK") < d["changed"]
        except (OSError, ValueError, IndexError, TypeError, AttributeError):
            return False
