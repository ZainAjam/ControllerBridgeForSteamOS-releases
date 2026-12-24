"""Show our drawings on Steam's controller test screen while Steam runs. No file of Steam's is changed.

Steam has a debugging connection (the one Decky Loader uses), switched on by a marker file and read when Steam starts.
It only listens on this PC. Through it a small script is added to Steam's own pages: it hides Steam's drawing for the
chosen controllers and puts ours in its place. If anything doesn't match, Steam's drawing simply stays.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import steam_art
import steam_stock

PORT = int(os.environ.get("CONTROLLER_WAKE_CEF_PORT", "8080"))
OWN_PAGES = ("https://steamloopback.host", "about:blank")  # Steam's own interface, never web pages shown inside it

SCRIPT = r"""(()=>{
const V=__V__,CHOICE=__CHOICE__,PLACES=__PLACES__,SVG=__SVG__,DRAW={__DRAW__},W=window,NS='http://www.w3.org/2000/svg',LIT='#1a9fff';
if(W.__cwDraw){if(W.__cwDraw.v===V)return'same';W.__cwDraw.stop()}
if(!Object.keys(CHOICE).length){delete W.__cwDraw;return'off'}
const live=new Map();
// read by name: Steam's state object may not list its own fields
const WATCH='bButtonSouth bButtonEast bButtonWest bButtonNorth bDPadUp bDPadDown bDPadLeft bDPadRight bLeftBumper bRightBumper bLeftTrigger bRightTrigger bViewButton bOptionsButton bSteamButton bQuickAccessButton bLeftStick bRightStick bL4 bL5 bR4 bR5 LeftJoystickX LeftJoystickY RightJoystickX RightJoystickY'.split(' ');
// Two screens of Steam's draw controllers. Find which one an svg belongs to from what React gave it:
//  - the test screen: an ancestor knows the controller and what is pressed
//  - Device Support: the drawing itself is told what to highlight, and the page's heading names the controller
const screenOf=svg=>{const k=Object.keys(svg).find(k=>k.startsWith('__reactFiber$'));let f=k&&svg[k];
 for(let i=0;f&&i<14;i++,f=f.return){const p=f.memoizedProps;if(!p)continue;
  if(p.eFlow===2&&p.controller&&'controllerSupportFlowState' in p)return{f,device:false};
  if('highlightLeftBumper' in p&&'leftJoystickX' in p)return{f,device:true}}
 return null};
// The picture Steam shows while a game starts is a stock animation (or still) in a part given the game's `config`.
const launchOf=el=>{if(!/\/(movies|images)\/(controller_generic|steamdeck|steamcontroller)/.test(el.src||el.innerHTML))return null;
 const k=Object.keys(el).find(k=>k.startsWith('__reactFiber$'));let f=k&&el[k];
 for(let i=0;f&&i<12;i++,f=f.return){const p=f.memoizedProps;if(p&&'config' in p&&'visible' in p)return{f,launch:true}}
 return null};
// The controller summary (Resume Game menu, controller settings) has its picture from the one part that looks at the
// layout's controller style: an svg, or an empty box with the picture as its background.
const summaryOf=el=>{const k=Object.keys(el).find(k=>k.startsWith('__reactFiber$'));let f=k&&el[k];
 for(let i=0;f&&i<8;i++,f=f.return)if(typeof f.type==='function'&&/EditingConfiguration\?\.controller_style/.test(String(f.type))){
  let serial='';for(let u=f,j=0;u&&j<30&&!serial;j++,u=u.return){const p=u.memoizedProps,c=p&&(p.controller||p.value&&p.value.controller);serial=c&&c.strSerialNumber||''}
  return{f,summary:true,serial}}
 return null};
const activeController=()=>{const s=(W.opener&&W.opener.SteamUIStore)||W.SteamUIStore;return s&&s.MostRecentlyActiveController};
// React keeps two copies of each component; the one that changed last is the current one.
const reader=f=>{let a,b,now=f.memoizedProps;return()=>{const x=f.memoizedProps,y=f.alternate&&f.alternate.memoizedProps;
 if(x!==a){if(a!==undefined)now=x;a=x}if(y!==b){if(b!==undefined&&y)now=y;b=y||null}return now}};
const RENAMED={Select:'bViewButton',Start:'bOptionsButton',Guide:'bSteamButton',Capture:'bQuickAccessButton',South:'bButtonSouth',East:'bButtonEast',West:'bButtonWest',North:'bButtonNorth'};
// Buttons linked by hand light when the real button is held, whatever it sends. The app says which that is (hold).
const HELD={},ALL=WATCH.concat('x1','x2','x3','x4','x5');
function placed(st,spots,held){const out={};
 for(const k of WATCH)out[k]=st[k];
 for(const k of held.dark.concat(spots))out[k]=false;
 for(const k of held.lit)out[k]=true;return out}
function fromDevice(p){const st={LeftJoystickX:p.leftJoystickX*32768,LeftJoystickY:-p.leftJoystickY*32768,RightJoystickX:p.rightJoystickX*32768,RightJoystickY:-p.rightJoystickY*32768};
 for(const k in p)if(k.startsWith('highlight')){const n=k.slice(9);st[RENAMED[n]||'b'+n]=p[k]}return st}
const heading=doc=>(/([^\s:]+)\s*\(0x[0-9a-f]{4},\s*0x[0-9a-f]{4}\)/i.exec(doc.body.innerText||'')||[])[1];
const make=doc=>(tag,props,key)=>{const e=doc.createElementNS(NS,tag);
 for(const[n,v]of Object.entries(props)){if(n==='children')[].concat(v).forEach(c=>e.append(c));
  else e.setAttribute(n==='className'?'class':n==='viewBox'?n:n.replace(/[A-Z]/g,m=>'-'+m.toLowerCase()),v)}return e};
function custom(doc,text,state,cls){
 const e=doc.importNode(new W.DOMParser().parseFromString(text,'image/svg+xml').documentElement,true);
 e.setAttribute('class',cls);
 const vb=(e.getAttribute('viewBox')||'0 0 400 280').split(/[ ,]+/).map(Number),move=vb[2]/45;
 for(const n of e.querySelectorAll('[id]')){const id=n.getAttribute('id');
  if(state[id])for(const x of[n,...n.querySelectorAll('*')])x.style.fill=LIT;
  const h=id==='bLeftStick'?'Left':id==='bRightStick'?'Right':'';
  if(h){const x=(state[h+'JoystickX']||0)/32768,y=(state[h+'JoystickY']||0)/32768;
   n.setAttribute('transform',`translate(${move*x} ${-move*y}) ${n.getAttribute('transform')||''}`)}}
 return e}
// Steam's own drawings are made by its code in the main page; Big Picture's windows ask for it there.
const stock=()=>(W.opener&&W.opener.__cwStock)||W.__cwStock;
const clear=s=>{s.root&&s.root.end();s.root=null;s.ours&&s.ours.remove();s.ours=null;s.seen=''};
const drop=(svg,s)=>{clear(s);svg.style.display=s.display;if(s.visibility!==undefined){svg.style.visibility=s.visibility;s.visibility=undefined}};
function paint(svg,s){
 const p=s.read();let key,st,serial;
 if(s.launch||s.summary){const c=s.serial?{strSerialNumber:s.serial}:activeController();key=c&&CHOICE[c.strSerialNumber];st={}}
 else if(s.device){serial=s.serial;key=CHOICE[serial];st=fromDevice(p)}
 else{serial=p.eFlow===2&&p.controller.strSerialNumber;key=serial&&CHOICE[serial];st=p.controllerSupportFlowState||{}}
 const P=PLACES[serial];if(P)st=placed(st,P,HELD[serial]||{lit:[],dark:[]});
 const theirs=key&&key.startsWith('steam:')?key.slice(6):'',S=theirs&&stock();
 if(!key||!(theirs?S&&S.has&&S.has(theirs):DRAW[key]||SVG[key]))return drop(svg,s);
 const seen=key+ALL.map(k=>st[k]).join();
 if(seen===s.seen&&s.ours&&s.ours.isConnected)return;
 const cls=s.launch||s.summary?'':svg.getAttribute('class')||'',doc=svg.ownerDocument;
 if(theirs){
  if(!s.root){clear(s);const box=doc.createElement('div');box.setAttribute('data-cw','');
   box.style.width=s.box.width+'px';box.style.height=s.box.height+'px';box.style.margin=s.launch?'0 auto':'';Object.assign(box.style,s.place||{});svg.after(box);s.ours=box;s.root=S.mount(box)}
  s.root.show(theirs,st,cls);s.seen=seen;
  const v=s.ours.querySelector('svg');
  if(v){v.style.width=s.box.width+'px';v.style.height=s.box.height+'px';unhide(svg,s);svg.style.display='none'}
  else{s.seen='';if(s.since&&Date.now()-s.since>1500)svg.style.visibility=s.visibility;else hide(svg,s)}  // Steam draws a moment later
  return}
 if(s.root)clear(s);
 const e=DRAW[key]?DRAW[key](make(doc),st,cls):custom(doc,SVG[key],st,cls);
 e.style.width=s.box.width+'px';e.style.height=s.box.height+'px';  // the room Steam's own drawing had
 if(s.launch){e.style.display='block';e.style.margin='0 auto'}
 if(s.place)Object.assign(e.style,s.place);
 s.ours?s.ours.replaceWith(e):svg.after(e);s.ours=e;s.seen=seen;unhide(svg,s);svg.style.display='none';
}
// The summary's picture is in the page before it has its full size (the screen is still opening). So Steam's is hidden
// the moment it appears, and ours goes in as soon as there's a size to fit; unhidden again if that never happens.
const kinds=new WeakMap(),waiting=new Map();
const wanted=serial=>{const c=serial?{strSerialNumber:serial}:activeController(),key=c&&CHOICE[c.strSerialNumber];
 if(!key)return false;if(key.startsWith('steam:')){const S=stock();return!!(S&&S.has&&S.has(key.slice(6)))}return!!(DRAW[key]||SVG[key])};
const hide=(el,s)=>{if(s.visibility===undefined){s.visibility=el.style.visibility;s.since=Date.now()}el.style.visibility='hidden'};
const unhide=(el,s)=>{if(s.visibility!==undefined){el.style.visibility=s.visibility;s.visibility=undefined}};
function summaries(){
 let added=false;
 for(const el of document.querySelectorAll('svg,div:empty')){
  if(live.has(el)||el.closest('[data-cw]'))continue;
  if(!kinds.has(el))kinds.set(el,summaryOf(el));
  const found=kinds.get(el);if(!found||[...live.values()].some(s=>s.ours===el))continue;
  let w=waiting.get(el);if(!w)waiting.set(el,w={});
  const c=el.ownerDocument.defaultView.getComputedStyle(el),width=parseFloat(c.width),height=parseFloat(c.height);
  // the layout size: an opening animation that scales the screen doesn't change it
  if(!el.getClientRects().length||!(width>=80&&height>=60)){
   if(!wanted(found.serial)||w.since&&Date.now()-w.since>1500)el.style.visibility=w.visibility??el.style.visibility;else hide(el,w);
   continue}
  unhide(el,w);waiting.delete(el);added=true;
  live.set(el,{read:reader(found.f),summary:true,serial:found.serial,box:{width,height},display:el.style.display,seen:'',ours:null,
   place:{position:c.position,left:c.left,top:c.top,margin:c.margin}});
 }
 for(const el of waiting.keys())if(!el.isConnected)waiting.delete(el);
 return added}
function scan(){
 for(const svg of document.querySelectorAll('svg')){
  if(live.has(svg)||svg.ownerSVGElement||svg.closest('[data-cw]')||[...live.values()].some(s=>s.ours===svg))continue;
  const box=svg.getBoundingClientRect();if(box.width<150)continue;
  const found=screenOf(svg);if(found)live.set(svg,{read:reader(found.f),device:found.device,box,display:svg.style.display,seen:'',ours:null});
 }
 for(const el of document.querySelectorAll('video,img')){
  if(live.has(el)||el.closest('[data-cw]'))continue;
  const found=launchOf(el);if(!found)continue;
  const width=el.getBoundingClientRect().width,w=width>=150?width:400;
  live.set(el,{read:reader(found.f),launch:true,box:{width:w,height:w*.7},display:el.style.display,seen:'',ours:null});
 }
 summaries();
 for(const[svg,s]of live)if(s.device)s.serial=heading(svg.ownerDocument);
}
function tick(){if(waiting.size)summaries();for(const[svg,s]of live){if(!svg.isConnected){clear(s);live.delete(svg)}else try{paint(svg,s)}catch(e){drop(svg,s)}}}
const timers=[setInterval(scan,500),setInterval(tick,33)];
// Swap a new drawing in before Steam's is ever shown: this runs after the page changes and before it is painted.
const watcher=new W.MutationObserver(changes=>{
 if(changes.some(c=>[...c.addedNodes].some(n=>/^(svg|video)$/i.test(n.nodeName)||n.matches&&n.matches('div:empty')||n.querySelector&&n.querySelector('svg,video,div:empty')))){scan();tick()}});
watcher.observe(document.documentElement,{childList:true,subtree:true});
// a screen can also be shown by restyling what's already there
const shown=new W.MutationObserver(()=>{if(summaries())tick()});
shown.observe(document.documentElement,{attributes:true,attributeFilter:['class','style'],subtree:true});
W.__cwDraw={v:V,hold(serial,lit,dark){HELD[serial]={lit,dark};tick();return live.size},stop(){watcher.disconnect();shown.disconnect();for(const[el,w]of waiting)unhide(el,w);waiting.clear();timers.forEach(clearInterval);for(const[svg,s]of live)drop(svg,s);live.clear();delete W.__cwDraw}};
return'on'})()"""


def script(choices, pictures, places=None):
    """choices: {serial: drawing}; pictures: {drawing: SVG text} for the user's own."""
    ours = [k for k in sorted(set(choices.values())) if k in steam_art.CUSTOM]
    body = SCRIPT.replace("__CHOICE__", json.dumps(choices, sort_keys=True)) \
        .replace("__PLACES__", json.dumps(places or {}, sort_keys=True)) \
        .replace("__SVG__", json.dumps({k: v for k, v in sorted(pictures.items()) if k in choices.values()})) \
        .replace("__DRAW__", ",".join(f"{json.dumps(k)}:({steam_art.script(k, 'f')})" for k in ours))
    return body.replace("__V__", json.dumps(hashlib.sha256(body.encode()).hexdigest()[:16]))


def _frame(payload, opcode=1):
    mask, n = os.urandom(4), len(payload)
    head = bytes([0x80 | opcode])
    head += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                                               else bytes([0x80 | 127]) + struct.pack(">Q", n))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def evaluate(url, expression, timeout=5):
    """Run JavaScript in one page over its debugging websocket. Returns the value."""
    u = urlsplit(url)
    with socket.create_connection((u.hostname, u.port), timeout=timeout) as s:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        f = s.makefile("rb")
        if b" 101 " not in f.readline():
            raise OSError("Steam refused the debugging connection")
        while f.readline() not in (b"\r\n", b""):
            pass
        s.sendall(_frame(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                     "params": {"expression": expression, "returnByValue": True, "awaitPromise": True}}).encode()))
        message = b""
        while True:
            head = f.read(2)
            if len(head) < 2:
                raise OSError("Steam closed the debugging connection")
            n = head[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", f.read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", f.read(8))[0]
            data = f.read(n)
            if head[0] & 0x0F == 9:
                s.sendall(_frame(data, 10))
                continue
            message += data
            if not head[0] & 0x80:
                continue
            answer, message = json.loads(message), b""
            if answer.get("id") == 1:
                result = answer.get("result", {})
                if "exceptionDetails" in result or "error" in answer:
                    raise OSError("The drawing script failed inside Steam")
                return result.get("result", {}).get("value")


def pages():
    """Steam's own interface pages, or None when the debugging connection isn't there."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=3) as r:
            listed = json.load(r)
    except (OSError, ValueError):
        return None
    found = [p for p in listed if p.get("type") == "page" and p.get("url", "").startswith(OWN_PAGES)
             and p.get("webSocketDebuggerUrl", "").startswith(("ws://127.0.0.1:", "ws://localhost:"))]
    # something else on this port is not Steam
    return found if any(p.get("title") == "SharedJSContext" for p in listed) else None


def main_page(found):
    return next((p for p in found if p.get("title") == "SharedJSContext"), None)


def stock_pictures(spec):
    """Steam's drawings as SVG text, drawn by the running Steam: {id: svg}."""
    main = main_page(pages() or [])
    if not main:
        return {}
    url = main["webSocketDebuggerUrl"]
    try:
        if not evaluate(url, steam_stock.loader(spec), 20):
            return {}
        return evaluate(url, "window.__cwStock.pictures()", 20) or {}
    except (OSError, ValueError):
        return {}


_seen_pages = [0.0, []]


def hold(serial, lit, dark):
    """Tell the drawings which linked buttons are held. Returns how many drawings are on screen."""
    if time.monotonic() - _seen_pages[0] > 2:
        _seen_pages[:] = time.monotonic(), pages() or []
    code = f"window.__cwDraw&&window.__cwDraw.hold?window.__cwDraw.hold({json.dumps(serial)},{json.dumps(lit)},{json.dumps(dark)}):0"
    shown = 0
    for p in _seen_pages[1]:
        try:
            shown += evaluate(p["webSocketDebuggerUrl"], code, 2) or 0
        except (OSError, ValueError):
            _seen_pages[0] = 0.0
    return shown


def apply(choices, pictures, spec=None, places=None):
    """Put the drawings into Steam (or, with no choices, take them out). False if Steam can't be reached."""
    found = pages()
    if found is None:
        return False
    code = script(choices, pictures, places)
    main = main_page(found)
    if spec and main and any(k.startswith(steam_stock.PREFIX) for k in choices.values()):
        try:
            evaluate(main["webSocketDebuggerUrl"], steam_stock.loader(spec), 20)
        except (OSError, ValueError):
            pass
    for p in found:
        try:
            evaluate(p["webSocketDebuggerUrl"], code)
        except (OSError, ValueError):
            pass  # a page that closed meanwhile
    return True
