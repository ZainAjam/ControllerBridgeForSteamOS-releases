"""Controller drawings of this app's own, for Steam's test screen. Drawn after the maker's product photos,
as white line diagrams like Steam's own.

A drawing is a list of parts: (state that lights it up, SVG tag, attributes, which stick moves it).
The state names are the ones Steam's test screen uses.
"""
import json
from xml.sax.saxutils import escape

LINE, BODY, DARK, LIT = "#c6d4df", "#23262e", "#171a21", "#1a9fff"
WHITE, GREY = "#ffffff", "#8b929a"
VIEW = "215 40 1565 1050"


def _path(state, d, fill=DARK, stroke=LINE, width=2):
    return (state, "path", {"d": d, "fill": fill, "stroke": stroke, "strokeWidth": width}, "")


def _circle(state, x, y, r, fill=DARK, stick="", width=2):
    return (state, "circle", {"cx": x, "cy": y, "r": r, "fill": fill, "stroke": LINE, "strokeWidth": width}, stick)


def _text(x, y, label, size=11, stick="", fill=LINE):
    return ("", "text", {"x": x, "y": y, "fill": fill, "fontSize": size, "fontFamily": "Arial", "fontWeight": "bold", "textAnchor": "middle",
                         "children": label}, stick)


EMBLEM = ('M77 2l1 0c10 2 19 6 26 12l1 1c4 3 8 7 11 12l1 0 1 3-2-2c-5-5-10-8-15-11l-1-1c-10-6-22-9-33-9l-1 0-3 0 1 1 1 1 0 1 3 4-1 0c-14 0-27 5-38 15l-1 1 1 0 8 2-2 2c-9 7-14 19-15 30l0 2c5-5 5-5 8-5l-1 1c-1 11 2 22 9 30 6 8 15 13 26 14l6 1 0-1 1-3c3-7 4-14 3-22l-2 0c-4-1-8-1-11 0l-2 2-1-1c3-4 5-7 10-9 2-1 3-3 4-6l1-1 3-1 3-1 1 0 5-1 4-1 5-1 1 0 1 0 4-1 1-1 1 0 4 0 1 1c1 0 2 0 2 1l1 0 7 4 1 0 9 10 0 1 1 3 0 1 0 1c-4 13-12 25-23 33l-1 0-8 5-1 1c-15 7-32 8-48 3l-9-4-1 0c-14-8-25-22-30-37-5-17-3-35 6-50 2-5 6-9 9-13l1-1c9-8 20-14 32-16l1 0c7-2 16-2 23 0zM94 69l-1 0-1 0-2 1-3 0-3 1-6 2 2 1 1 0 1 1 3 0 1 1 5 1 2-3 1-1 0-1 1-1 1-2c-1-1-1 0-2 0z',
          'M74 14c12 2 24 7 33 15l0 1 0 1-1 1 0 1-2 18-11 3-2 0-4 1-5 1-4 1-2 0-5 2-2 0-2 1-3 0-1-1-3-2-1-1c-2-1-4-2-7-2l-1-1c-6-1-13-1-19 1l-3 0c1-7 8-13 13-17l9-5-8-4 1-2 1 0 1 0 0-1 1 0 9-3 1 0c6-1 14-1 20 1l0-1-1-3-1-1 0-1 0-1-1-2z')


def tarantula_pro():
    parts = [  # no triggers: Steam shows those in boxes of their own
        # body: long straight grips and a flat underside
        _path("", "M360 135Q420 100 640 62L700 92L1300 92L1360 62Q1580 100 1640 140Q1690 250 1718 420Q1765 650 1770 870"
                  "Q1772 1040 1680 1068Q1590 1085 1530 1025Q1470 940 1412 800Q1375 712 1300 694L1150 690L1125 668L875 668"
                  "L850 690L700 694Q625 712 588 800Q530 940 470 1025Q410 1085 320 1068Q228 1040 225 870Q232 650 280 420"
                  "Q310 250 360 135Z", BODY, width=6),
        _path("bLeftBumper", "M360 135Q425 62 640 56L690 90Q520 88 385 165Z", width=5), _text(520, 102, "LB", 34),
        _path("bRightBumper", "M1640 140Q1575 62 1360 56L1310 90Q1480 88 1615 165Z", width=5), _text(1480, 102, "RB", 34),
        # faceplate with its camouflage
        _path("", "M345 262Q370 150 470 132Q580 120 660 180L820 298Q860 330 920 332L1080 332Q1140 330 1180 298L1340 180"
                  "Q1420 120 1530 138Q1630 160 1655 300Q1668 420 1570 475L1420 540L1330 610Q1240 640 1150 600L1120 585"
                  "L880 585L850 600Q760 640 670 610L580 540L430 475Q332 420 345 262Z", "#383a41", "#6b6f78", 3),
        # the raised middle with the light strip
        _path("", "M712 78L1288 82L1272 102L1215 150L1130 215L870 215L785 148L728 100Z", "#2b2d33", "#6b6f78", 4),
        # pressing its face is one button; its top edge also pushes downwards, L4 on the left and R4 on the right
        _path("x3", "M742 116L1255 116L1215 150L1130 215L870 215L785 148Z", "#2b2d33", "none", 0),
        _path("bL4", "M712 78L1000 80L1000 116L742 116L728 100Z", "#2b2d33", "#6b6f78", 3),
        _path("bR4", "M1000 80L1288 82L1272 102L1255 116L1000 116Z", "#2b2d33", "#6b6f78", 3),
        _path("", "M785 147L868 204Q893 218 925 219L1000 219", "none", "#d35cf0", 11),
        _path("", "M1000 219L1078 218Q1108 217 1132 204L1212 147", "none", "#4f8dff", 11),
        _text(1000, 153, "GAMESIR", 44, fill="#9ba1ab"),
    ]
    for state, x, y, turn in (("bQuickAccessButton", 698, 163, 28), ("x4", 800, 228, 28), ("x5", 1200, 230, -28), ("x1", 1298, 166, -28)):
        parts.append((state, "rect", {"x": x - 46, "y": y - 21, "width": 92, "height": 42, "rx": 17, "fill": DARK,
                                      "stroke": LINE, "strokeWidth": 4, "transform": f"rotate({turn} {x} {y})"}, ""))
        parts.append(("", "path", {"d": f"M{x - 22} {y}h44", "stroke": "#6b6f78", "strokeWidth": 6,
                                   "transform": f"rotate({turn} {x} {y})"}, ""))
    for state, x, icon in (("bViewButton", 915, "M903 275h17v13h-17zM910 280h17v13h-17z"),
                           ("x2", 1000, "M989 283a11 11 0 1 0 22 0a11 11 0 1 0 -22 0"),
                           ("bOptionsButton", 1085, "M1072 275h26M1072 283h26M1072 291h26")):
        parts += [_circle(state, x, 283, 27, width=4), _path("", icon, "none", LINE, 3)]
    # the two buttons on the back, shown dashed where they sit behind the grips
    parts += [("bL5", "rect", {"x": 372, "y": 690, "width": 74, "height": 150, "rx": 36, "fill": DARK, "stroke": LINE,
                                     "strokeWidth": 5, "strokeDasharray": "14 10", "transform": "rotate(28 409 765)"}, ""),
              ("bR5", "rect", {"x": 1554, "y": 690, "width": 74, "height": 150, "rx": 36, "fill": DARK, "stroke": LINE,
                                      "strokeWidth": 5, "strokeDasharray": "14 10", "transform": "rotate(-28 1591 765)"}, "")]
    parts += [("", "rect", {"x": x - 13, "y": 354, "width": 26, "height": 11, "rx": 5, "fill": "#f4f7ff"}, "")
              for x in (903, 968, 1033, 1097)]
    parts += [_circle("", 512, 298, 130, "#22242a", width=4),  # d-pad on its dish
              _path("bDPadUp", "M474 186Q474 176 486 176L540 176Q552 176 552 188L552 262L513 300L474 262Z", "#44474f", width=4),
              _path("bDPadDown", "M474 334L513 300L552 334L552 410Q552 420 540 420L486 420Q474 420 474 408Z", "#44474f", width=4),
              _path("bDPadLeft", "M388 272Q388 260 400 260L474 262L513 300L474 334L400 336Q388 336 388 324Z", "#44474f", width=4),
              _path("bDPadRight", "M552 262L628 260Q640 260 640 272L640 324Q640 336 628 336L552 334L513 300Z", "#44474f", width=4),
              _path("", "M513 196l-10 15h20zM513 402l-10 -15h20zM408 298l15 -10v20zM620 298l-15 -10v20z", LINE, "none", 0)]
    for state, x, y, label, colour in (("bButtonNorth", 1480, 212, "Y", "#ffd21f"), ("bButtonSouth", 1478, 401, "A", "#7fe03a"),
                                       ("bButtonWest", 1382, 309, "X", "#35b4ff"), ("bButtonEast", 1579, 307, "B", "#ff5a36")):
        parts += [_circle(state, x, y, 52, "#0d0e11", width=5), _text(x, y + 25, label, 72, fill=colour)]
    parts += [_circle("bSteamButton", 999, 466, 68, "#f4f7ff", width=4), _circle("bSteamButton", 999, 466, 54, "#15161a", width=2)]
    place = {"transform": "translate(958 425) scale(0.64)"}
    parts += [("", "path", {"d": d, "fill": colour, **place}, "") for colour, d in zip(("#e9edf5", "#d8262f"), EMBLEM)]
    for click, x, side in (("bLeftStick", 752, "L"), ("bRightStick", 1247, "R")):
        parts += [_circle("", x, 495, 116, "#22242a", width=4), _circle(click, x, 495, 90, "#131418", side, 6),
                  _circle("", x, 495, 62, "none", side, 3)]
    return parts


# ---- the other drawings: one plan of a controller, with each model's shape and places
def _mirror(left):
    """A body outline from its left half: a start point on the centre line, then cubic curves down to the centre line."""
    start, curves = left[0], left[1:]
    d = "M%d %d" % start + "".join("C%d %d %d %d %d %d" % c for c in curves)
    points = [start] + [c[4:] for c in curves]
    for i in range(len(curves) - 1, -1, -1):
        x1, y1, x2, y2 = curves[i][:4]
        x, y = points[i]
        d += "C%d %d %d %d %d %d" % (2000 - x2, y2, 2000 - x1, y1, 2000 - x, y)
    return d + "Z"


# upright and full-fronted (8BitDo Ultimate)
_ULTIMATE = _mirror([(1000, 132), (850, 132, 700, 120, 560, 122), (420, 126, 345, 190, 320, 320), (280, 500, 235, 800, 270, 950),
                     (300, 1060, 420, 1085, 490, 990), (560, 890, 590, 790, 680, 770), (780, 750, 900, 760, 1000, 760)])
# slim waist and longer grips (GameSir's pads, Xbox style)
_XBOXLIKE = _mirror([(1000, 150), (880, 150, 760, 110, 620, 108), (470, 112, 390, 180, 350, 300), (290, 480, 225, 800, 255, 940),
                     (280, 1070, 390, 1100, 460, 1010), (540, 900, 610, 740, 720, 720), (810, 710, 900, 712, 1000, 712)])
# flat top and two long grips (8BitDo Pro)
_PRO = _mirror([(1000, 175), (860, 175, 720, 150, 560, 150), (380, 160, 280, 270, 270, 440), (255, 600, 230, 860, 270, 970),
                (310, 1070, 440, 1070, 495, 970), (560, 850, 590, 720, 700, 690), (800, 680, 900, 682, 1000, 682)])

_DPAD = "M-34 -112h68v78h78v68h-78v78h-68v-78h-78v-68h78z"
_ARROWS = {"bDPadUp": "M-34 -112h68v78L0 0L-34 -34z", "bDPadDown": "M-34 112h68v-78L0 0L-34 34z",
           "bDPadLeft": "M-112 -34v68h78L0 0L-34 -34z", "bDPadRight": "M112 -34v68h-78L0 0L34 -34z"}


def _small(state, x, y, kind="dot", r=26):
    """A small front button with a mark on it: view, menu, star or nothing."""
    marks = {"view": f"M{x - 12} {y - 8}h16v12h-16zM{x - 4} {y - 3}h16v12h-16z", "menu": f"M{x - 12} {y - 8}h24M{x - 12} {y}h24M{x - 12} {y + 8}h24",
             "minus": f"M{x - 12} {y}h24", "plus": f"M{x - 12} {y}h24M{x} {y - 12}v24",
             "star": f"M{x} {y - 13}l4 9h10l-8 7l3 10l-9 -6l-9 6l3 -10l-8 -7h10z"}
    out = [_circle(state, x, y, r, width=4)]
    if kind in marks:
        out.append(_path("", marks[kind], "none", LINE, 3))
    return out


def _pad(body, lstick, rstick, dpad, face, small, home, brand, labels="xbox", back=(), top=(), emblem=False, lights=None):
    """Positions are (x, y). small: [(state, x, y, mark)]. back: grip buttons to show. top: extra buttons by the bumpers."""
    parts = [
        _path("", body, BODY, width=6),
        _path("bLeftBumper", "M420 150Q470 72 650 74L700 108Q540 108 440 182Z", width=5), _text(548, 122, "LB" if labels == "xbox" else "L", 34),
        _path("bRightBumper", "M1580 150Q1530 72 1350 74L1300 108Q1460 108 1560 182Z", width=5), _text(1452, 122, "RB" if labels == "xbox" else "R", 34),
    ]
    for state, x, label in zip(("bL5", "bR5") if top else (), (765, 1235), top):
        parts += [("" if not state else state, "rect", {"x": x - 48, "y": 80, "width": 96, "height": 40, "rx": 16, "fill": DARK,
                                                        "stroke": LINE, "strokeWidth": 4}, ""), _text(x, 109, label, 26)]
    for state, x, turn in (("bL4", 385, 24), ("bR4", 1615, -24)):
        if state in back:  # on the back, shown dashed where it sits behind the grip
            parts.append((state, "rect", {"x": x - 34, "y": 690, "width": 68, "height": 150, "rx": 33, "fill": DARK, "stroke": LINE,
                                          "strokeWidth": 5, "strokeDasharray": "14 10", "transform": f"rotate({turn} {x} 765)"}, ""))
    x, y = dpad
    move = f"translate({x} {y})"
    parts.append(_circle("", x, y, 132, "#22242a", width=4))
    parts.append(("", "path", {"d": _DPAD, "fill": "#44474f", "stroke": LINE, "strokeWidth": 5, "transform": move}, ""))
    parts += [(state, "path", {"d": d, "fill": "#44474f", "stroke": "none", "transform": move}, "") for state, d in _ARROWS.items()]
    parts.append(("", "path", {"d": _DPAD, "fill": "none", "stroke": LINE, "strokeWidth": 5, "transform": move}, ""))
    x, y = face
    names = ("Y", "A", "X", "B") if labels == "xbox" else ("X", "B", "Y", "A")  # top, bottom, left, right
    for (state, dx, dy, colour), label in zip((("bButtonNorth", 0, -92, "#ffd21f"), ("bButtonSouth", 0, 92, "#7fe03a"),
                                               ("bButtonWest", -94, 0, "#35b4ff"), ("bButtonEast", 94, 0, "#ff5a36")), names):
        parts += [_circle(state, x + dx, y + dy, 49, "#0d0e11", width=5),
                  _text(x + dx, y + dy + 22, label, 62, fill=colour if labels == "xbox" else LINE)]
    for state, sx, sy, mark in small:
        parts += _small(state, sx, sy, mark)
    x, y = home
    parts += [_circle("bSteamButton", x, y, 50, "#f4f7ff", width=4), _circle("bSteamButton", x, y, 39, "#15161a", width=2)]
    if emblem:
        place = {"transform": f"translate({x - 29} {y - 29}) scale(0.46)"}
        parts += [("", "path", {"d": d, "fill": colour, **place}, "") for colour, d in zip(("#e9edf5", "#d8262f"), EMBLEM)]
    for click, (x, y), side in (("bLeftStick", lstick, "L"), ("bRightStick", rstick, "R")):
        parts += [_circle("", x, y, 108, "#22242a", width=4), _circle(click, x, y, 84, "#131418", side, 6),
                  _circle("", x, y, 56, lights or "none", side, 3) if lights else _circle("", x, y, 56, "none", side, 3)]
    parts.append(_text(*brand))
    return parts


def _three(y, middle="star"):
    return [("bViewButton", 905, y, "minus"), ("bQuickAccessButton", 1000, y, middle), ("bOptionsButton", 1095, y, "plus")]


def ultimate():
    return _pad(_ULTIMATE, (560, 300), (1215, 540), (755, 545), (1460, 320), _three(360), (1000, 232),
                (1000, 700, "8BitDo", 46), back=("bL4", "bR4"))


def ultimate2():
    return _pad(_ULTIMATE, (560, 300), (1215, 540), (755, 545), (1460, 320),
                [("bViewButton", 875, 230, "minus"), ("bOptionsButton", 1125, 230, "plus"), ("bQuickAccessButton", 1000, 385, "star")],
                (1000, 232), (1000, 700, "8BitDo", 46), back=("bL4", "bR4"), top=("L4", "R4"), lights="#1f6f80")


def pro3():
    return _pad(_PRO, (775, 540), (1225, 540), (535, 355), (1465, 355),
                [("bViewButton", 930, 330, "minus"), ("bOptionsButton", 1070, 330, "plus"), ("bQuickAccessButton", 545, 580, "star")],
                (1455, 580), (1000, 255, "8BitDo  Pro 3", 42), "nintendo", ("bL4", "bR4"), ("L4", "R4"))


def pro2():
    return _pad(_PRO, (780, 530), (1220, 530), (525, 360), (1475, 360),
                [("bViewButton", 930, 330, "minus"), ("bOptionsButton", 1070, 330, "plus"), ("bQuickAccessButton", 930, 640, "star")],
                (1070, 632), (1000, 255, "8BitDo  Pro 2", 42), "nintendo", ("bL4", "bR4"))


def cyclone2():
    return _pad(_XBOXLIKE, (565, 305), (1220, 530), (775, 535), (1440, 310),
                [("bViewButton", 885, 290, "view"), ("bOptionsButton", 1115, 290, "menu"), ("bQuickAccessButton", 1000, 385, "dot")],
                (1000, 222), (1000, 640, "GAMESIR", 44), back=("bL4", "bR4"), emblem=True)


def g7_pro():
    return _pad(_XBOXLIKE, (560, 310), (1225, 540), (770, 540), (1445, 315),
                [("bViewButton", 885, 325, "view"), ("bOptionsButton", 1115, 325, "menu"), ("bQuickAccessButton", 1000, 425, "dot")],
                (1000, 225), (1000, 650, "GAMESIR", 44), back=("bL4", "bR4"), top=("L5", "R5"), emblem=True)


def super_nova():
    return _pad(_XBOXLIKE, (560, 330), (1215, 525), (770, 530), (1450, 305),
                [("bViewButton", 880, 300, "view"), ("bOptionsButton", 1120, 300, "menu"), ("bQuickAccessButton", 1000, 525, "dot")],
                (1000, 218), (1000, 390, "GAMESIR", 44), back=("bL4", "bR4"), emblem=True)


def cyclone():
    return _pad(_XBOXLIKE, (545, 300), (1225, 490), (785, 535), (1450, 300),
                [("bViewButton", 850, 245, "view"), ("bOptionsButton", 1150, 245, "menu"), ("bQuickAccessButton", 1000, 335, "dot")],
                (1000, 232), (1000, 665, "GAMESIR", 44), back=("bL4", "bR4"), emblem=True)


def nova_lite():
    return _pad(_XBOXLIKE, (560, 300), (1215, 525), (775, 535), (1445, 310),
                [("bViewButton", 885, 265, "view"), ("bOptionsButton", 1115, 265, "menu"), ("bQuickAccessButton", 1000, 360, "dot")],
                (1000, 220), (1000, 640, "GAMESIR", 44), emblem=True)


def nova_lite2():
    return _pad(_XBOXLIKE, (545, 305), (1240, 505), (765, 540), (1455, 310),
                [("bViewButton", 870, 225, "view"), ("bOptionsButton", 1130, 225, "menu"), ("bQuickAccessButton", 1000, 560, "dot")],
                (1000, 218), (1000, 355, "GAMESIR", 44), back=("bL4", "bR4"), emblem=True)


CUSTOM = {"tarantulapro": ("GameSir Tarantula Pro", tarantula_pro),
          "gs-cyclone": ("GameSir Cyclone", cyclone), "gs-cyclone2": ("GameSir Cyclone 2", cyclone2),
          "gs-novalite": ("GameSir Nova Lite", nova_lite), "gs-novalite2": ("GameSir Nova Lite 2", nova_lite2), "gs-g7pro": ("GameSir G7 Pro", g7_pro),
          "gs-supernova": ("GameSir Super Nova", super_nova),
          "8bd-ultimate": ("8BitDo Ultimate 2.4G / Bluetooth", ultimate), "8bd-ultimate2": ("8BitDo Ultimate 2", ultimate2),
          "8bd-pro3": ("8BitDo Pro 3", pro3), "8bd-pro2": ("8BitDo Pro 2", pro2)}


def _lines(parts):
    """The plan of a controller as a line diagram: nothing filled or coloured until it is pressed."""
    out, body = [], True
    for state, tag, attrs, stick in parts:
        a = dict(attrs)
        if tag == "text" and a["y"] < 130:  # letters on the bumpers: Steam's drawings leave them plain
            continue
        if tag == "text":
            a["fill"] = WHITE
        elif str(a.get("d", "")).startswith(EMBLEM[0][:12]) or str(a.get("d", "")).startswith(EMBLEM[1][:12]):
            a["fill"] = WHITE
        elif tag == "rect" and a.get("fill") == "#f4f7ff":  # player lights
            a.update(fill="none", stroke=GREY, strokeWidth=3)
        else:
            stroke = a.get("stroke", "none")
            a["fill"] = "transparent"
            if stroke == "none":
                if not state:  # only filled: an arrow or other mark
                    a["fill"] = GREY
            elif stroke == LINE:
                a["stroke"] = WHITE
                a["strokeWidth"] = 8 if body else min(a.get("strokeWidth", 4), 5)
            else:
                a.update(stroke=GREY, strokeWidth=3)
            body = False
        out.append((state, tag, a, stick))
    return out


def parts_of(key):
    return _lines(CUSTOM[key][1]())


def preview(key, spots=False):
    """The drawing as a plain SVG, nothing pressed. spots: mark the buttons, for the set-up screen to pick from."""
    names = {"strokeWidth": "stroke-width", "fontSize": "font-size", "fontFamily": "font-family",
             "textAnchor": "text-anchor", "fontWeight": "font-weight", "strokeDasharray": "stroke-dasharray"}
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{VIEW}">']
    for state, tag, attrs, _stick in parts_of(key):
        a = " ".join(f'{names.get(k, k)}="{v}"' for k, v in attrs.items() if k != "children")
        if spots and state and tag != "text":
            a += f' data-spot="{state}"'
        out.append(f"<{tag} {a}>{escape(attrs['children'])}</{tag}>" if "children" in attrs else f"<{tag} {a}/>")
    return "".join(out) + "</svg>"


def script(key, name):
    """A JavaScript function name(jsx, state, className) that draws it."""
    parts = json.dumps(parts_of(key), separators=(",", ":"), ensure_ascii=True)
    return ("function %s(j,s,c){return j(`svg`,{className:c,viewBox:`%s`,children:%s.map(([f,t,a,m],i)=>{"
            "let p=f&&s?.[f]?{...a,fill:`%s`}:a;"
            "if(m){let h=m==`L`?`Left`:`Right`,x=(s?.[h+`JoystickX`]||0)/32768,y=(s?.[h+`JoystickY`]||0)/32768;"
            "p={...p,transform:`translate(${34*x} ${-34*y})`}}"
            "return j(t,p,i)})})}") % (name, VIEW, parts, LIT)
