#!/usr/bin/env python3
"""Mock Panasonic PTZ voor tests (zonder echte camera).
Gebruik: python3 mock_camera.py 127.0.0.11 8080 AW-UE150 "CAM 1"
Leest catalog.js om te weten welke scène-commando's het model kent.
"""
import json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOST, PORT, MODEL, TITLE = sys.argv[1], int(sys.argv[2]), sys.argv[3], (sys.argv[4] if len(sys.argv) > 4 else "")
BASIC_ONLY = len(sys.argv) > 5 and sys.argv[5] == "basic"  # title only on /cgi-bin/get_basic, like older models
AUTH = os.environ.get("MOCK_AUTH", "")  # "user:pass": User Auth on (Basic), anything else answers 401
root = os.path.join(os.path.dirname(__file__), "..")
cat = json.loads(re.search(r"window\.PANA_CATALOG = (.*);\s*$", open(os.path.join(root, "app", "web", "catalog.js")).read(), re.S).group(1))
fam = "UE160" if "UE160" in MODEL else "UE80" if re.search(r"UE(80|50|40)", MODEL) else "UE150"
params = {p["cmd"]: p for p in cat[fam]}
NSCENE = 8 if fam == "UE160" else 4
lock = threading.Lock()

def default(p, scene):
    if p["cmd"] in ("OSI:20", "OSJ:4A", "OSL:2F"):
        return f"{3200 + scene * 100:05X}:0"
    if p["t"] == "ptz":
        return "0"
    d = p.get("dec")
    if d and d["kind"] == "lin":
        v = (d["lo"] + d["hi"]) // 2 + scene
        return f"{v:0{max(2, len(format(d['hi'], 'X')))}X}"
    return str(scene % 2)

scenes = {s: {c: default(p, s) for c, p in params.items()} for s in range(1, NSCENE + 1)}
START_SCENES = {n: dict(sc) for n, sc in scenes.items()}  # for Initialize in the camera menu
cur = {"scene": 1, "store": {}}

# Camera menu model of an AW-UE150 (operating manual): Top Menu = Camera, System, Output, Pan/Tilt, Preset,
# Maintenance; Maintenance = Firmware Version, IP Network, Initialize, Hour Meter, HDMI Status, Error Status,
# Return; Initialize asks CANCEL / O.K. Choosing O.K. puts every scene and operator setting back to the start values.
MENU = {"page": "top", "pos": 0, "initialized": 0}
MENU_SIZE = {"top": 6, "maint": 7, "confirm": 2}


def menu_key(c):
    page, pos = MENU["page"], MENU["pos"]
    if c[:3] in ("DUP", "DLT"):
        MENU["pos"] = max(0, pos - 1)
    elif c[:3] in ("DDW", "DRT"):
        MENU["pos"] = min(MENU_SIZE[page] - 1, pos + 1)
    elif c == "DPG:1":
        MENU.update(page={"top": "top", "maint": "top", "confirm": "maint"}[page], pos=0)
    elif c == "DIT:1":
        if page == "top" and pos == 5:
            MENU.update(page="maint", pos=0)
        elif page == "maint" and pos == 2:
            MENU.update(page="confirm", pos=0)
        elif page == "confirm":
            if pos == 1:
                factory_reset()
            MENU.update(page="maint", pos=2)
    last["menu"] = f"{MENU['page']}:{MENU['pos']}"


def factory_reset():
    global extra
    for n, sc in START_SCENES.items():
        scenes[n].clear(); scenes[n].update(sc)
    extra = {}
    MENU["initialized"] += 1

# Pan/tilt/zoom positions and presets, so a timeline can be tried: #R moves to a preset in the preset time
# (Preset Speed Unit = Time: #UPVS in seconds, hex), #APC/#GZ read where the camera is, #S the last recalled preset,
# #PE00-#PE02 which presets exist. #APCppppttt sets a position at once, like someone with an RP panel.
POS = {"p": 0x8000, "t": 0x8000, "z": 0x555, "move": None, "last": None, "unit": "0"}
PRESETS = {i: (0x8000 + (i - 4) * 0x0800, 0x8000 + ((i % 3) - 1) * 0x0400, 0x555 + i * 0x60) for i in range(1, 7)}


def ptz_now():
    m = POS["move"]
    if m:
        f = min(1.0, (time.time() - m["t0"]) / m["dur"]) if m["dur"] > 0 else 1.0
        for k, a, b in (("p", m["a"][0], m["b"][0]), ("t", m["a"][1], m["b"][1]), ("z", m["a"][2], m["b"][2])):
            POS[k] = int(a + (b - a) * f)
        if f >= 1.0:
            POS["move"] = None
    return POS["p"], POS["t"], POS["z"]


def ptz_cmd(c):
    m = re.match(r"#R(\d{2})$", c)
    if m:
        n = int(m.group(1)) + 1
        if n not in PRESETS:
            return "rER" + m.group(1)
        ptz_now()
        try:
            secs = int(extra.get("#UPVS", "0"), 16) if POS["unit"] == "1" else 0
        except ValueError:
            secs = 0
        POS["move"] = {"a": (POS["p"], POS["t"], POS["z"]), "b": PRESETS[n], "t0": time.time(), "dur": secs if secs > 0 else 2.0}
        POS["last"] = int(m.group(1))
        return "s" + m.group(1)
    m = re.match(r"#M(\d{2})$", c)
    if m:
        PRESETS[int(m.group(1)) + 1] = ptz_now(); return "s" + m.group(1)
    m = re.match(r"#C(\d{2})$", c)
    if m:
        PRESETS.pop(int(m.group(1)) + 1, None); return "s" + m.group(1)
    if c == "#S":
        return "s" + ("%02d" % POS["last"] if POS["last"] is not None else "--")
    if c == "#APC":
        p, t, _ = ptz_now(); return "aPC%04X%04X" % (p, t)
    if c == "#GZ":
        return "gz%03X" % ptz_now()[2]
    m = re.match(r"#APC([0-9A-F]{4})([0-9A-F]{4})$", c)
    if m:
        POS["move"] = None; POS["p"], POS["t"] = int(m.group(1), 16), int(m.group(2), 16); return "aPC" + m.group(1) + m.group(2)
    m = re.match(r"#PE0([0-2])$", c)
    if m:
        blk = int(m.group(1)); bits = 0
        for n in PRESETS:
            if blk * 40 < n <= blk * 40 + 40:
                bits |= 1 << (n - 1 - blk * 40)
        return "pE0%d%010X" % (blk, bits)
    return None

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        u = urlparse(self.path)
        if AUTH:
            import base64
            if self.headers.get("Authorization", "") != "Basic " + base64.b64encode(AUTH.encode()).decode():
                self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="mock"'); self.send_header("Content-Length", "0"); self.end_headers(); return
        if u.path == "/cgi-bin/mjpeg":
            return self.mjpeg()
        if u.path == "/cgi-bin/get_basic":
            b = f"cam_title={cur.get('webtitle', cur.get('title', TITLE))}\r\nmodel={MODEL}\r\n".encode(); self.send_response(200); self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if u.path == "/cgi-bin/set_basic":  # web/network camera name
            t = parse_qs(u.query).get("cam_title", [""])[0]
            if t: cur["webtitle"] = t
            b = b"OK"; self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b); return
        if re.match(r"/cgi-bin/set_h264(_[234])?$", u.path):  # H.264 stream on/off
            v = parse_qs(u.query).get("h264_transmit", [""])[0]; cur[u.path] = v
            b = b"OK"; self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b); return
        cmd = parse_qs(u.query).get("cmd", [""])[0]
        body = self.handle_cmd(cmd, u.path.endswith("aw_ptz"))
        b = body.encode(); self.send_response(200); self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def mjpeg(self):
        import io, time
        from PIL import Image, ImageDraw
        self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=myboundary"); self.end_headers()
        try:
            while True:
                im = Image.new("RGB", (640, 360), (30, 40, 55)); d = ImageDraw.Draw(im)
                x = int(time.time() * 80) % 640
                d.rectangle([x, 300, x + 60, 330], fill=(255, 176, 32))
                d.text((20, 20), f"{MODEL} {TITLE}  scene {cur['scene']}", fill=(255, 255, 255))
                d.text((20, 44), f"last: {last.get('ptz', '-')}", fill=(200, 220, 255))
                d.text((20, 68), time.strftime("%H:%M:%S"), fill=(200, 200, 200))
                b = io.BytesIO(); im.save(b, "JPEG", quality=70); jpg = b.getvalue()
                self.wfile.write(b"--myboundary\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                time.sleep(0.1)
        except Exception:
            pass
    def handle_cmd(self, c, ptz):
        global extra
        with lock:
            st = scenes[cur["scene"]]
            if ptz:
                last["ptz"] = c
                if c == "#O": return "p" + cur.get("power", "1")
                m = re.match(r"#O([01])$", c)
                if m: cur["power"] = m.group(1); return "p" + m.group(1)
                if c == "#DA": return "dA" + cur.get("tallyR", "0")
                if c == "#INS": return "iNS" + cur.get("ins", "0")
                m = re.match(r"#INS([01])$", c)
                if m: cur["ins"] = m.group(1); return "iNS" + m.group(1)
                m = re.match(r"#DA([01])$", c)
                if m: cur["tallyR"] = m.group(1); return "dA" + m.group(1)
                r = ptz_cmd(c)
                if r is not None:
                    return r
                m = re.match(r"#(PTS)(\d{4})$|#([ZFI])(\d{2})$|#([RM])(\d{2})$|#O([01])$|#D([13])([01])$", c)
                if m: return c[1:].lower()
                if c == "#D6": return "d6" + st["#D6"]
                m = re.match(r"#D6([01])$", c)
                if m: st["#D6"] = m.group(1); return "d6" + m.group(1)
                for k in ("#UPVS", "#PST", "#PRF", "#SWZ", "#SPF", "#TAE"):  # operator settings (camera-wide)
                    if c == k: return k[1:].lower() + extra.get(k, "0")
                    if c.startswith(k): extra[k] = c[len(k):]; return k[1:].lower() + c[len(k):]
                return "eR1"
            if c == "QID": return "OID:" + MODEL
            if c == "QSJ:29": return "OSJ:29:" + POS["unit"]
            m = re.match(r"OSJ:29:([01])$", c)
            if m: POS["unit"] = m.group(1); return c
            # camera menu (OSD): open/close, arrows (1 or A steps), enter, cancel
            if re.match(r"DUS:[01]$", c):
                cur["menu"] = c[-1]; MENU.update(page="top", pos=0); return c
            if c == "QUS": return "DUS:" + cur.get("menu", "0")
            if c == "QMOCKMENU": return json.dumps(MENU)  # test hook: where the menu cursor is
            if re.match(r"D(UP|DW|LT|RT):[1A]$", c) or c in ("DIT:1", "DPG:1"):
                if cur.get("menu") != "1":
                    return "ER2:" + c[:3]
                menu_key(c)
                return c
            if c == "QSF": return f"OSF:{cur['scene'] - 1}"
            m = re.match(r"XSF:(\d)$", c)
            if m:
                n = int(m.group(1))
                if 1 <= n <= NSCENE: cur["scene"] = n; return c
                return "ER3:XSF"
            if c == "QSJ:5C" and BASIC_ONLY: return "ER1:QSJ"
            if c == "QSJ:5C": return "OSJ:5C:" + cur.get("title", TITLE) if cur.get("title", TITLE) else "ER1:QSJ"
            m = re.match(r"OSJ:5C:(.{1,40})$", c)
            if m: cur["title"] = m.group(1); return c
            m = re.match(r"TL([RG]):([01])$", c)
            if m: cur["tally" + m.group(1)] = m.group(2); return c
            m = re.match(r"QL([RG])$", c)
            if m: return f"OL{m.group(1)}:" + cur.get("tally" + m.group(1), "0")
            if c == "QAW": return "OAW:" + {"1": "2", "2": "3", "3": "0"}.get(st.get("OAW", "1"), st.get("OAW", "1"))  # query numbers like a real UE150
            if c == "QSI:30": return "OSI:30:" + cur.get("shoot", "0")
            m = re.match(r"OSI:30:([01])$", c)
            if m: cur["shoot"] = m.group(1); return c
            m = re.match(r"OAW:([0123459])$", c)
            if m: st["OAW"] = m.group(1); return c
            # values that only take a write in a certain mode, like a real AW-UE150 (ER2 otherwise)
            DEPS = {"OSI:20": [("OAW", "9")], "OSD:48": [("ORS", "1")], "OSJ:06": [("OSJ:03", "1")], "OSJ:09": [("OSJ:03", "2")], "OSD:BF": [("OSJ:03", "3")],
                    "OSA:20": [("OSA:2D", "1")], "OSA:24": [("OSA:2D", "1")], "OSD:A4": [("OSE:31", "3")], "OSD:87": [("OSE:31", "3")],
                    "OSI:40": [("OSE:72", "7")], "OSI:41": [("OSE:72", "7"), ("OSI:40", "1")]}
            mm = re.match(r"(O[A-Z]{2}(?::[0-9A-F]{2})?):", c)
            if mm and mm.group(1) in DEPS and not all(st.get(k) == v for k, v in DEPS[mm.group(1)]): return "ER2:" + c[:3]
            if c in ("OWS", "OAS"): return c
            m = re.match(r"OSL:90:(\d)$", c)
            if m and fam == "UE160": cur["store"][int(m.group(1))] = dict(st); return c
            if c.startswith("Q"):
                key = "O" + c[1:]
                if key in params: return f"{key}:{st[key]}"
                if c[1:4] not in ("SJ:", "SE:", "AF", "AZ", "IS", "SA:"): return "ER1:" + c[:6]
            m = re.match(r"(O[A-Z]{2}(?::[0-9A-F]{2})?):(.+)$", c)
            if m and m.group(1) in params:
                key, val = m.group(1), m.group(2)
                # afhankelijkheid testen: R/B gain enkel als WB-mode niet 4 (=ATW in deze mock)
                if key in ("OSG:39", "OSG:3A") and st.get("OAW") == "0": return "ER3:" + key
                st[key] = val.upper(); return c
            if c.startswith("Q") and c[1:4] in ("SJ:", "SE:", "AF", "AZ", "IS", "SA:"):  # operator settings
                key = "O" + c[1:]; return f"{key}:{extra.get(key, '0')}"
            m = re.match(r"(O[A-Z]{2}(?::[0-9A-F]{2})?):(.+)$", c)
            if m: extra[m.group(1)] = m.group(2).upper(); return c
            return "ER1:" + c[:6]

extra = {}
last = {}
print(f"Mock {MODEL} ({fam}, {len(params)} params) op http://{HOST}:{PORT}")
ThreadingHTTPServer((HOST, PORT), H).serve_forever()
