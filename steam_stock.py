"""Steam's own controller drawings, offered as choices for the test screen.

Steam draws them in code, so there are no picture files to copy. We read (never change) Steam's interface file to
learn which piece of its code draws which controller and what lights up, then ask the running Steam to draw it.
If a Steam update changes things so that this no longer matches, these choices just disappear.
"""
import hashlib
import json
import re
from pathlib import Path

PREFIX = "steam:"
ORDER = {  # drawing: name, in the order offered
    "std": "Generic gamepad", "sc2": "Steam Controller (2026)", "t2": "Steam Controller (2015)", "t4": "Steam Deck",
    "t49": "HORIPAD for Steam", "s5": "8BitDo Ultimate 2", "s4": "8BitDo Pro 2", "s3": "8BitDo SN30 Pro",
    "t45": "DualSense (PS5)", "t34": "DualShock 4 (PS4)", "t33": "PlayStation 3", "t38": "Switch Pro",
    "s2": "GameCube style", "t41": "Joy-Con pair", "t39": "Joy-Con (L)", "t40": "Joy-Con (R)",
    "t32": "Xbox One / Series", "t31": "Xbox 360", "t102": "Handheld PC",
}
STICKS = ("leftJoystickX", "leftJoystickY", "rightJoystickX", "rightJoystickY")
_cache = {}


def parse(text):
    """What Steam's file says about its test screen: {"jsx", "dom", "drawings": {id: {...}}}, or None."""
    imports = {}
    for names, source in re.findall(r'import\{([^}]*)\}from\s*["\'`](\./[^"\'`]+)', text):
        for part in names.split(","):
            a = part.strip().split(" as ")
            imports[a[-1]] = [source[2:], a[0]]
    start = re.search(r"function [\w$]+\([\w$]+\)\{let\{eFlow:", text)
    if not start:
        return None
    end = text.find("}function ", start.end())
    body = text[start.start():end]
    state = re.search(r"controllerSupportFlowState:([\w$]+)", body)
    jsx = re.search(r"\(0,([\w$]+)\.jsxs?\)\(", body)
    dom = re.search(r"([\w$]+)\.createRoot\)?\(", text)
    if not (state and jsx and dom):
        return None

    def made_by(name):  # var=require(imported()) -> where "imported" comes from
        m = re.search(r"(?<![\w$.])%s=(?:[\w$]+\()?([\w$]+)\(\)\)?[,;]" % re.escape(name), text)
        return imports.get(m[1]) if m else None

    r, drawings, last = re.escape(state[1]), {}, 0
    for m in re.finditer(r"\(0,%s\.jsx\)\(([\w$]+),\{(className:.*?)\}\)" % re.escape(jsx[1]), body):
        before, last = body[last:m.start()], m.end()
        number = re.search(r"eController(Type|Style)==(\d+)", before)
        if "ATTRIBCAP_AUX" in before:
            key = "sc2"
        elif "currentTestStep" in m[2]:
            key = "std"
        elif number:
            key = ("t" if number[1] == "Type" else "s") + number[2]
        else:
            continue
        lit = {}
        for prop, value in re.findall(r"(highlight\w+):([^,]+)", m[2]):
            wanted = re.findall(r"%s\?\.(b\w+)" % r, value.split("||")[0])
            if wanted:
                lit[prop] = wanted
        if m[1] in imports and lit:
            drawings.setdefault(key, {"from": imports[m[1]], "lit": lit,
                                      "sticks": [s for s in STICKS if s + ":" in m[2]]})
    spec = {"jsx": made_by(jsx[1]), "dom": made_by(dom[1]), "drawings": drawings}
    return spec if spec["jsx"] and spec["dom"] and drawings else None


def spec(steam):
    """parse() of the Steam installed in this folder, remembered until Steam updates."""
    for path in sorted(Path(steam, "steamui").glob("chunk~*.js")):
        try:
            seen = (str(path), path.stat().st_mtime_ns)
            if seen not in _cache:
                text = path.read_text(encoding="utf-8", errors="replace")
                _cache[seen] = parse(text) if "controllerSupportFlowState:" in text else None
        except OSError:
            continue
        if _cache[seen]:
            return _cache[seen]
    return None


def available(steam):
    """{key: name} of Steam's drawings that can be chosen."""
    found = spec(steam)
    return {PREFIX + k: name for k, name in ORDER.items() if found and k in found["drawings"]}


# Runs in Steam's main page, where its code is already loaded. Big Picture's windows reach it through window.opener.
LOADER = r"""(()=>{
const V=__V__,SPEC=__SPEC__,W=window;
if(W.__cwStock&&W.__cwStock.v===V)return W.__cwStock.loading;
const me=W.__cwStock={v:V};
const get=async([file,name])=>(await import(new URL('/'+file,location.href).href))[name];
me.loading=(async()=>{
 const J=(await get(SPEC.jsx))(),R=(await get(SPEC.dom))(),parts={};
 for(const[k,d]of Object.entries(SPEC.drawings))parts[k]=await get(d.from);
 const props=(k,st,cls)=>{const d=SPEC.drawings[k],p={className:cls};
  for(const[n,keys]of Object.entries(d.lit))p[n]=keys.every(x=>!!st[x]);
  for(const n of d.sticks){const axis=(n[0]==='l'?'Left':'Right')+'Joystick'+n.slice(-1);
   const v=Math.max(-1,Math.min(1,(st[axis]||0)/32768));p[n]=n.endsWith('Y')?-v:v}
  return p};
 me.has=k=>!!parts[k];
 me.mount=el=>{const root=R.createRoot(el);return{show:(k,st,cls)=>root.render(J.jsx(parts[k],props(k,st,cls))),
  end:()=>setTimeout(()=>root.unmount())}};
 me.pictures=async()=>{const out={};
  for(const k in parts){const el=document.createElement('div');document.body.append(el);const root=me.mount(el);
   try{root.show(k,{},'');await new Promise(r=>setTimeout(r,150));const s=el.querySelector('svg');
    if(s)out[k]=new XMLSerializer().serializeToString(s)}catch(e){}root.end();el.remove()}
  return out};
 return true})().catch(e=>{delete W.__cwStock;return false});
return me.loading})()"""


def loader(found):
    body = LOADER.replace("__SPEC__", json.dumps(found, sort_keys=True))
    return body.replace("__V__", json.dumps(hashlib.sha256(body.encode()).hexdigest()[:16]))
