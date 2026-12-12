# -*- coding: utf-8 -*-
"""
موقع اختيار ألعاب للمحل - تشغيل:  python server.py
- الزبون يختار الألعاب ويرسل طلب (ويحصل على كود + QR خاص به وبجهازه).
- صاحب المحل يدير الطلبات والزبائن والإعدادات من /admin.
التخزين: data.json (الألعاب والطلبات والزبائن) + config.json (الإعدادات).
لا يحتاج أي مكتبات إضافية (بايثون 3.8 أو أحدث فقط).
"""
import json, os, secrets, threading, base64, re, mimetypes, socket, time
import html as htmllib
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE, "data.json")
CONF_FILE = os.path.join(BASE, "config.json")
COVERS = os.path.join(BASE, "covers")
os.makedirs(COVERS, exist_ok=True)
LOCK = threading.Lock()
SESSIONS = set()

DEFAULT_DEVICES = ["PS4", "PS5", "PC", "Xbox", "Android", "أخرى"]


# ------------------------------------------------------------------ config
def save_conf(conf):
    tmp = CONF_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(conf, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONF_FILE)


def load_conf():
    if not os.path.exists(CONF_FILE):
        conf = {"password": secrets.token_urlsafe(6), "port": 8000,
                "site_name": "محل الألعاب", "phone": ""}
        save_conf(conf)
        print("\n*** تم إنشاء كلمة سر الأدمن:", conf["password"], "(تقدر تغيرها من لوحة التحكم) ***\n")
        return conf
    with open(CONF_FILE, encoding="utf-8") as f:
        conf = json.load(f)
    changed = False
    for k, v in (("password", secrets.token_urlsafe(6)), ("port", 8000),
                 ("site_name", "محل الألعاب"), ("phone", "")):
        if k not in conf:
            conf[k] = v
            changed = True
    if changed:
        save_conf(conf)
    return conf


CONF = load_conf()


# ------------------------------------------------------------------ data
def load_data():
    if not os.path.exists(DATA_FILE):
        d = {
            "categories": ["أكشن", "سباق", "رياضة", "استراتيجية", "مغامرة"],
            "platforms": ["PC", "PlayStation", "Xbox", "Android"],
            "devices": list(DEFAULT_DEVICES),
            "games": [], "orders": [], "customers": [], "cust_counter": 1000,
        }
        save_data(d)
        return d
    with open(DATA_FILE, encoding="utf-8") as f:
        d = json.load(f)
    d.setdefault("orders", [])
    d.setdefault("customers", [])
    d.setdefault("devices", list(DEFAULT_DEVICES))
    if "cust_counter" not in d:
        d["cust_counter"] = max([c.get("num", 1000) for c in d["customers"]] or [1000])
    return d


def save_data(d):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


def clean_path(p):
    return (p or "").strip().strip('"').strip("'")


def dir_size(p):
    if os.path.isfile(p):
        return os.path.getsize(p)
    t = 0
    for r, _, fs in os.walk(p):
        for f in fs:
            try:
                t += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return t


def save_cover(data_url):
    m = re.match(r"data:image/(png|jpeg|webp|gif);base64,(.+)$", data_url or "", re.S)
    if not m:
        return None
    raw = base64.b64decode(m.group(2))
    if len(raw) > 5 * 1024 * 1024:
        return None
    ext = "jpg" if m.group(1) == "jpeg" else m.group(1)
    name = secrets.token_hex(8) + "." + ext
    with open(os.path.join(COVERS, name), "wb") as f:
        f.write(raw)
    return name


def del_cover(name):
    if name:
        try:
            os.remove(os.path.join(COVERS, os.path.basename(name)))
        except OSError:
            pass


def public_game(g, admin=False):
    o = {
        "id": g["id"], "title": g["title"], "platform": g["platform"],
        "category": g["category"], "desc": g.get("desc", ""),
        "cover": g.get("cover", ""), "size": g.get("size", 0),
    }
    if admin:
        o["path"] = g.get("path", "")
        o["hdd"] = g.get("hdd", "")
    return o


# ------------------------------------------------------------------ customers
def norm_phone(p):
    s = re.sub(r"\D", "", p or "")
    if s.startswith("00"):
        s = s[2:]
    if s.startswith("964"):
        s = s[3:]
    return s.lstrip("0")


def find_customer(d, phone, device):
    np_ = norm_phone(phone)
    dev = (device or "").strip().lower()
    for c in d["customers"]:
        if norm_phone(c["phone"]) == np_ and c["device"].strip().lower() == dev:
            return c
    return None


def new_customer(d, name, phone, device, notes=""):
    d["cust_counter"] += 1
    num = d["cust_counter"]
    c = {"id": secrets.token_hex(6), "num": num, "code": "CUST-%d" % num,
         "name": name, "phone": phone, "device": device, "notes": notes,
         "created": int(time.time())}
    d["customers"].append(c)
    return c


def cust_summary(c, orders):
    mine = [o for o in orders if o.get("customer_id") == c["id"]]
    return {"id": c["id"], "code": c["code"], "name": c["name"], "phone": c["phone"],
            "device": c["device"], "orders": len(mine),
            "new": sum(1 for o in mine if o["status"] == "new"),
            "last": max([o["time"] for o in mine] or [c["created"]])}


META_KEYS = {"category": "categories", "device": "devices"}


# ------------------------------------------------------------------ http
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def send_bytes(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200, extra=None):
        self.send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", extra)

    def get_sid(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "sid":
                return v
        return ""

    def is_admin(self):
        return self.get_sid() in SESSIONS

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 12 * 1024 * 1024:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def page(self, tpl):
        return tpl.replace("%%NAME%%", htmllib.escape(CONF["site_name"])).encode("utf-8")

    def do_HEAD(self):
        self.send_bytes(200, b"")

    # ---------------- GET
    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        if path == "/":
            return self.send_bytes(200, self.page(PUBLIC_HTML))
        if path == "/admin":
            return self.send_bytes(200, self.page(ADMIN_HTML))
        if path == "/api/games":
            adm = self.is_admin()
            with LOCK:
                d = load_data()
            return self.send_json([public_game(g, adm) for g in d["games"]])
        if path == "/api/meta":
            with LOCK:
                d = load_data()
            return self.send_json({"categories": d["categories"], "platforms": d["platforms"],
                                   "devices": d["devices"], "admin": self.is_admin(),
                                   "site_name": CONF["site_name"], "phone": CONF.get("phone", "")})
        if path.startswith("/covers/"):
            fp = os.path.join(COVERS, os.path.basename(path))
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self.send_bytes(200, f.read(), mimetypes.guess_type(fp)[0] or "image/jpeg",
                                           {"Cache-Control": "max-age=86400"})
            return self.send_bytes(404, b"not found", "text/plain")

        if path in ("/api/orders", "/api/customers", "/api/customer"):
            if not self.is_admin():
                return self.send_json({"ok": False, "error": "غير مصرح"}, 401)
            with LOCK:
                d = load_data()
            if path == "/api/orders":
                return self.send_json(list(reversed(d["orders"])))
            if path == "/api/customers":
                q = (qs.get("q") or [""])[0].strip()
                ql, qd = q.lower(), norm_phone(q)
                custs = d["customers"]
                if q:
                    exact = [c for c in custs if c["code"].lower() == ql]
                    if exact:
                        custs = exact
                    else:
                        custs = [c for c in custs if ql in c["code"].lower() or ql in c["name"].lower()
                                 or (len(qd) >= 3 and qd in norm_phone(c["phone"]))]
                res = [cust_summary(c, d["orders"]) for c in custs]
                res.sort(key=lambda x: x["last"], reverse=True)
                return self.send_json(res[:50])
            cid = (qs.get("id") or [""])[0]
            c = next((x for x in d["customers"] if x["id"] == cid), None)
            if not c:
                return self.send_json({"ok": False, "error": "الزبون غير موجود"}, 404)
            orders = [o for o in reversed(d["orders"]) if o.get("customer_id") == cid]
            return self.send_json({"customer": c, "orders": orders})
        self.send_bytes(404, b"not found", "text/plain")

    # ---------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        b = self.body()

        # ---- طلب من الزبون (بدون تسجيل دخول) ----
        if path == "/api/order":
            ids = b.get("ids") or []
            name = str(b.get("name") or "").strip()[:60]
            phone = str(b.get("phone") or "").strip()[:30]
            device = str(b.get("device") or "").strip()[:30]
            notes = str(b.get("notes") or "").strip()[:300]
            code = str(b.get("code") or "").strip().upper()[:30]
            if not isinstance(ids, list) or not ids or len(ids) > 100:
                return self.send_json({"ok": False, "error": "اختار لعبة وحدة على الأقل"}, 400)
            with LOCK:
                d = load_data()
                if code:
                    cust = next((c for c in d["customers"] if c["code"] == code), None)
                    if not cust:
                        return self.send_json({"ok": False, "error": "الكود غير صحيح. تأكد منه أو اتركه فارغ واكتب بياناتك"}, 400)
                else:
                    if not name:
                        return self.send_json({"ok": False, "error": "اكتب اسمك"}, 400)
                    if len(norm_phone(phone)) < 6:
                        return self.send_json({"ok": False, "error": "اكتب رقم هاتف صحيح"}, 400)
                    if not device:
                        return self.send_json({"ok": False, "error": "اختار نوع الجهاز"}, 400)
                    cust = find_customer(d, phone, device) or new_customer(d, name, phone, device)
                items = []
                for gid in ids:
                    g = next((x for x in d["games"] if x["id"] == gid), None)
                    if g:
                        items.append({"id": g["id"], "title": g["title"], "platform": g["platform"],
                                      "category": g["category"], "size": g.get("size", 0),
                                      "hdd": g.get("hdd", ""), "path": g.get("path", "")})
                if not items:
                    return self.send_json({"ok": False, "error": "الألعاب المختارة غير موجودة"}, 400)
                num = (max([o["num"] for o in d["orders"]] or [0])) + 1
                d["orders"].append({"id": secrets.token_hex(6), "num": num, "time": int(time.time()),
                                    "name": cust["name"], "phone": cust["phone"], "device": cust["device"],
                                    "customer_id": cust["id"], "code": cust["code"],
                                    "notes": notes, "items": items,
                                    "total": sum(i["size"] for i in items), "status": "new"})
                save_data(d)
            return self.send_json({"ok": True, "num": num, "code": cust["code"], "name": cust["name"],
                                   "device": cust["device"], "phone": cust["phone"]})

        if path == "/api/login":
            if secrets.compare_digest(str(b.get("password", "")), str(CONF["password"])):
                sid = secrets.token_hex(16)
                SESSIONS.add(sid)
                return self.send_json({"ok": True}, extra={"Set-Cookie": "sid=%s; Path=/; HttpOnly; SameSite=Strict" % sid})
            return self.send_json({"ok": False, "error": "كلمة السر غلط"}, 403)
        if path == "/api/logout":
            SESSIONS.discard(self.get_sid())
            return self.send_json({"ok": True})
        if not self.is_admin():
            return self.send_json({"ok": False, "error": "غير مصرح"}, 401)

        # ---- إعدادات المحل ----
        if path == "/api/settings":
            with LOCK:
                if "site_name" in b:
                    name = str(b.get("site_name") or "").strip()[:60]
                    if not name:
                        return self.send_json({"ok": False, "error": "اكتب اسم المحل"}, 400)
                else:
                    name = CONF["site_name"]
                newpw = str(b.get("new_password") or "")
                if newpw:
                    if not secrets.compare_digest(str(b.get("current_password") or ""), str(CONF["password"])):
                        return self.send_json({"ok": False, "error": "كلمة السر الحالية غلط"}, 403)
                    if len(newpw) < 4:
                        return self.send_json({"ok": False, "error": "كلمة السر الجديدة قصيرة (4 أحرف على الأقل)"}, 400)
                    CONF["password"] = newpw
                CONF["site_name"] = name
                if "phone" in b:
                    CONF["phone"] = str(b.get("phone") or "").strip()[:30]
                save_conf(CONF)
                if newpw:  # إنهاء كل الجلسات الأخرى
                    me = self.get_sid()
                    SESSIONS.intersection_update({me})
            return self.send_json({"ok": True})

        with LOCK:
            d = load_data()
            if path == "/api/game":
                title = (b.get("title") or "").strip()
                fp = clean_path(b.get("path"))
                if not title:
                    return self.send_json({"ok": False, "error": "اكتب اسم اللعبة"}, 400)
                if b.get("platform") not in d["platforms"] or b.get("category") not in d["categories"]:
                    return self.send_json({"ok": False, "error": "اختار منصة وتصنيف صحيح"}, 400)
                if fp:
                    if not os.path.exists(fp):
                        return self.send_json({"ok": False, "error": "المسار غلط أو الهارد مو موصول"}, 400)
                    size = dir_size(fp)
                else:
                    try:
                        size = int(float(b.get("size_gb") or 0) * 1024 ** 3)
                    except ValueError:
                        size = 0
                    if size <= 0:
                        return self.send_json({"ok": False, "error": "اكتب المسار أو الحجم بالـGB"}, 400)
                gid = b.get("id")
                g = next((x for x in d["games"] if x["id"] == gid), None) if gid else None
                if gid and not g:
                    return self.send_json({"ok": False, "error": "اللعبة غير موجودة"}, 404)
                if not g:
                    g = {"id": secrets.token_hex(6), "added": int(time.time())}
                    d["games"].append(g)
                g.update(title=title, platform=b["platform"], category=b["category"], path=fp,
                         hdd=(b.get("hdd") or "").strip()[:60], size=size,
                         desc=(b.get("desc") or "").strip())
                if b.get("cover"):
                    new = save_cover(b["cover"])
                    if new:
                        del_cover(g.get("cover"))
                        g["cover"] = new
                save_data(d)
                return self.send_json({"ok": True})
            if path == "/api/game/delete":
                g = next((x for x in d["games"] if x["id"] == b.get("id")), None)
                if g:
                    del_cover(g.get("cover"))
                    d["games"].remove(g)
                    save_data(d)
                return self.send_json({"ok": True})
            if path in ("/api/meta/add", "/api/meta/delete"):
                key = META_KEYS.get(b.get("type"), "platforms")
                name = (b.get("name") or "").strip()
                if not name:
                    return self.send_json({"ok": False, "error": "اكتب الاسم"}, 400)
                if path.endswith("add"):
                    if name in d[key]:
                        return self.send_json({"ok": False, "error": "موجود من قبل"}, 400)
                    d[key].append(name)
                else:
                    field = {"categories": "category", "platforms": "platform"}.get(key)
                    if field and any(g[field] == name for g in d["games"]):
                        return self.send_json({"ok": False, "error": "في ألعاب مربوطة بهذا القسم، امسحها أو غيّرها أول"}, 400)
                    if name in d[key]:
                        d[key].remove(name)
                save_data(d)
                return self.send_json({"ok": True})
            if path == "/api/order/status":
                o = next((x for x in d["orders"] if x["id"] == b.get("id")), None)
                if o:
                    o["status"] = "done" if b.get("status") == "done" else "new"
                    save_data(d)
                return self.send_json({"ok": True})
            if path == "/api/order/delete":
                d["orders"] = [x for x in d["orders"] if x["id"] != b.get("id")]
                save_data(d)
                return self.send_json({"ok": True})
            if path == "/api/order/make_customer":
                o = next((x for x in d["orders"] if x["id"] == b.get("id")), None)
                if not o:
                    return self.send_json({"ok": False, "error": "الطلب غير موجود"}, 404)
                if o.get("customer_id"):
                    return self.send_json({"ok": True, "id": o["customer_id"]})
                if len(norm_phone(o.get("phone"))) < 6:
                    return self.send_json({"ok": False, "error": "الطلب بدون رقم هاتف صحيح"}, 400)
                dev = o.get("device") or "غير محدد"
                c = find_customer(d, o["phone"], dev) or new_customer(d, o["name"], o["phone"], dev)
                o.update(customer_id=c["id"], code=c["code"], device=dev)
                save_data(d)
                return self.send_json({"ok": True, "id": c["id"]})
            if path == "/api/customer":
                name = str(b.get("name") or "").strip()[:60]
                phone = str(b.get("phone") or "").strip()[:30]
                device = str(b.get("device") or "").strip()[:30]
                notes = str(b.get("notes") or "").strip()[:300]
                if not name:
                    return self.send_json({"ok": False, "error": "اكتب اسم الزبون"}, 400)
                if len(norm_phone(phone)) < 6:
                    return self.send_json({"ok": False, "error": "اكتب رقم هاتف صحيح"}, 400)
                if not device:
                    return self.send_json({"ok": False, "error": "اختار نوع الجهاز"}, 400)
                dup = find_customer(d, phone, device)
                cid = b.get("id")
                if cid:
                    c = next((x for x in d["customers"] if x["id"] == cid), None)
                    if not c:
                        return self.send_json({"ok": False, "error": "الزبون غير موجود"}, 404)
                    if dup and dup["id"] != cid:
                        return self.send_json({"ok": False, "error": "يوجد زبون آخر بنفس الرقم والجهاز (%s)" % dup["code"]}, 400)
                    c.update(name=name, phone=phone, device=device, notes=notes)
                else:
                    if dup:
                        return self.send_json({"ok": True, "existing": True, "id": dup["id"]})
                    c = new_customer(d, name, phone, device, notes)
                save_data(d)
                return self.send_json({"ok": True, "id": c["id"]})
            if path == "/api/customer/delete":
                d["customers"] = [x for x in d["customers"] if x["id"] != b.get("id")]
                save_data(d)
                return self.send_json({"ok": True})
        self.send_json({"ok": False}, 404)


# ------------------------------------------------------------------ واجهة
CSS = r"""
:root{--bg:#0f1117;--card:#1a1d27;--line:#2a2e3d;--txt:#e8eaf0;--mut:#9aa0b4;--acc:#6c5ce7;--acc2:#00cec9;--red:#e74c3c;--grn:#27ae60}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font-family:Tahoma,Segoe UI,Arial,sans-serif;direction:rtl}
a{color:inherit;text-decoration:none}header{padding:18px 20px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
h1{margin:0;font-size:22px;background:linear-gradient(90deg,var(--acc),var(--acc2));-webkit-background-clip:text;background-clip:text;color:transparent}
.wrap{max-width:1150px;margin:0 auto;padding:18px}
input,select,textarea,button{font:inherit;color:var(--txt);background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
input:focus,select:focus,textarea:focus{outline:2px solid var(--acc)}
button,.btn{cursor:pointer;background:var(--acc);border:0;color:#fff;display:inline-block;text-align:center;border-radius:10px;padding:10px 16px}
button.sec{background:var(--card);border:1px solid var(--line)}button.red{background:var(--red)}button.grn{background:var(--grn)}
.bar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px}.bar input{flex:1;min-width:180px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px}
.card{background:var(--card);border:2px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.card.sel{border-color:var(--acc2)}
.cover{height:150px;background:linear-gradient(135deg,#252a3d,#171a24);display:flex;align-items:center;justify-content:center;font-size:48px}
.cover img{width:100%;height:100%;object-fit:cover}.in{padding:14px;display:flex;flex-direction:column;gap:8px;flex:1}
.in h3{margin:0;font-size:17px}.tags{display:flex;gap:6px;flex-wrap:wrap}
.tag{font-size:12px;padding:3px 9px;border-radius:20px;background:#262b3f;color:var(--mut)}.tag.p{background:#2d2766;color:#c9c2ff}
.desc{font-size:13px;color:var(--mut);margin:0}.row{display:flex;justify-content:space-between;align-items:center;margin-top:auto;gap:8px}
.size{font-weight:bold;color:var(--acc2)}.empty{text-align:center;color:var(--mut);padding:40px 0}
.box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:18px}
.form{display:grid;grid-template-columns:1fr 1fr;gap:10px}.form .full{grid-column:1/-1}
@media(max-width:600px){.form{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse}td,th{padding:9px 6px;border-bottom:1px solid var(--line);text-align:right;font-size:14px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.chip{background:#262b3f;border-radius:20px;padding:5px 5px 5px 12px;display:flex;align-items:center;gap:8px}
.chip b{cursor:pointer;background:var(--red);color:#fff;border-radius:50%;width:20px;height:20px;line-height:20px;text-align:center;font-size:13px}
.tabs{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}.tabs button.on{background:var(--acc)}
.err{color:#ff8e8e;font-size:14px;min-height:20px}.warn{color:#ffb86b;font-size:12px}.ok{color:#7ff5ef;font-size:14px;min-height:20px}
.cart{position:fixed;bottom:0;left:0;right:0;background:#161925;border-top:1px solid var(--line);padding:12px 18px;display:none;justify-content:space-between;align-items:center;gap:10px;z-index:5}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.7);display:none;align-items:center;justify-content:center;padding:14px;z-index:10}
.modal .m{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;width:100%;max-width:440px;max-height:90vh;overflow:auto}
.m input,.m textarea,.m select{width:100%;margin-bottom:10px}.li{display:flex;justify-content:space-between;gap:8px;font-size:14px;padding:7px 0;border-bottom:1px solid var(--line)}
.ord{border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:14px}.ord.new{border-color:var(--acc2)}
.badge{background:var(--red);border-radius:20px;padding:0 7px;font-size:12px;margin-right:4px}
.code{font-size:26px;font-weight:bold;letter-spacing:2px;direction:ltr;font-family:Consolas,monospace;color:var(--acc2)}
.qrbox{background:#fff;border-radius:10px;padding:2px}
"""

JS_COMMON = r"""
let SHOP='';
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function fmt(b){if(!b)return '—';const u=['B','KB','MB','GB','TB'];let i=0;while(b>=1024&&i<4){b/=1024;i++}return (i>1?b.toFixed(2):Math.round(b))+' '+u[i]}
async function api(p,body){const r=await fetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});return r.json()}
function waLink(p){let d=String(p||'').replace(/\D/g,'');if(d.startsWith('00'))d=d.slice(2);else if(d.startsWith('0'))d='964'+d.slice(1);return 'https://wa.me/'+d}

/* ---- مولّد QR (بدون مكتبات): وضع bytes، تصحيح M، نسخ 1-10 ---- */
function qrSvg(text){
 const bytes=Array.from(new TextEncoder().encode(text));
 const ECC=[-1,10,16,26,18,24,16,18,22,22,26],BLK=[-1,1,1,1,2,2,4,4,4,5,5];
 const raw=v=>{let r=(16*v+128)*v+64;if(v>=2){const n=Math.floor(v/7)+2;r-=(25*n-10)*n-55;if(v>=7)r-=36}return r};
 let ver=0,dataCw=0;
 for(let v=1;v<=10;v++){const dc=Math.floor(raw(v)/8)-ECC[v]*BLK[v];if(4+(v<10?8:16)+8*bytes.length<=dc*8){ver=v;dataCw=dc;break}}
 if(!ver)throw new Error('النص طويل');
 const bits=[];const put=(val,len)=>{for(let i=len-1;i>=0;i--)bits.push((val>>>i)&1)};
 put(4,4);put(bytes.length,ver<10?8:16);bytes.forEach(b=>put(b,8));
 put(0,Math.min(4,dataCw*8-bits.length));
 while(bits.length%8)bits.push(0);
 for(let p=0xEC;bits.length<dataCw*8;p^=0xEC^0x11)put(p,8);
 const data=[];for(let i=0;i<bits.length;i+=8){let x=0;for(let j=0;j<8;j++)x=(x<<1)|bits[i+j];data.push(x)}
 const mul=(x,y)=>{let z=0;for(let i=7;i>=0;i--){z=(z<<1)^((z>>>7)*0x11D);z^=((y>>>i)&1)*x}return z};
 const eccLen=ECC[ver],nb=BLK[ver],rawCw=Math.floor(raw(ver)/8),nShort=nb-rawCw%nb,shortLen=Math.floor(rawCw/nb);
 const div=(()=>{const r=new Array(eccLen).fill(0);r[eccLen-1]=1;let root=1;for(let i=0;i<eccLen;i++){for(let j=0;j<eccLen;j++){r[j]=mul(r[j],root);if(j+1<eccLen)r[j]^=r[j+1]}root=mul(root,2)}return r})();
 const rem=d=>{const r=new Array(eccLen).fill(0);for(const b of d){const f=b^r.shift();r.push(0);div.forEach((c,i)=>r[i]^=mul(c,f))}return r};
 const blocks=[];
 for(let i=0,k=0;i<nb;i++){const dat=data.slice(k,k+shortLen-eccLen+(i<nShort?0:1));k+=dat.length;const e=rem(dat);if(i<nShort)dat.push(0);blocks.push(dat.concat(e))}
 const all=[];for(let i=0;i<blocks[0].length;i++)blocks.forEach((b,j)=>{if(i!==shortLen-eccLen||j>=nShort)all.push(b[i])});
 const N=ver*4+17;
 const M=Array.from({length:N},()=>new Array(N).fill(false)),F=Array.from({length:N},()=>new Array(N).fill(false));
 const setF=(x,y,d)=>{M[y][x]=d;F[y][x]=true};
 for(let i=0;i<N;i++){setF(6,i,i%2===0);setF(i,6,i%2===0)}
 const finder=(x,y)=>{for(let dy=-4;dy<=4;dy++)for(let dx=-4;dx<=4;dx++){const d=Math.max(Math.abs(dx),Math.abs(dy)),xx=x+dx,yy=y+dy;if(xx>=0&&xx<N&&yy>=0&&yy<N)setF(xx,yy,d!==2&&d!==4)}};
 finder(3,3);finder(N-4,3);finder(3,N-4);
 const pos=[];if(ver>1){const n=Math.floor(ver/7)+2,step=Math.ceil((ver*4+4)/(n*2-2))*2;pos.push(6);for(let p=N-7;pos.length<n;p-=step)pos.splice(1,0,p)}
 for(let i=0;i<pos.length;i++)for(let j=0;j<pos.length;j++){
  if((i===0&&j===0)||(i===0&&j===pos.length-1)||(i===pos.length-1&&j===0))continue;
  for(let dy=-2;dy<=2;dy++)for(let dx=-2;dx<=2;dx++)setF(pos[i]+dx,pos[j]+dy,Math.max(Math.abs(dx),Math.abs(dy))!==1)}
 const bit=(x,i)=>((x>>>i)&1)!==0;
 const fmtBits=mask=>{const data=mask;let r=data;for(let i=0;i<10;i++)r=(r<<1)^((r>>>9)*0x537);const bits=((data<<10)|r)^0x5412;
  for(let i=0;i<=5;i++)setF(8,i,bit(bits,i));setF(8,7,bit(bits,6));setF(8,8,bit(bits,7));setF(7,8,bit(bits,8));
  for(let i=9;i<15;i++)setF(14-i,8,bit(bits,i));
  for(let i=0;i<8;i++)setF(N-1-i,8,bit(bits,i));
  for(let i=8;i<15;i++)setF(8,N-15+i,bit(bits,i));
  setF(8,N-8,true)};
 fmtBits(0);
 if(ver>=7){let r=ver;for(let i=0;i<12;i++)r=(r<<1)^((r>>>11)*0x1F25);const bits=(ver<<12)|r;
  for(let i=0;i<18;i++){const c=bit(bits,i),a=N-11+i%3,b=Math.floor(i/3);setF(a,b,c);setF(b,a,c)}}
 let bi=0;
 for(let right=N-1;right>=1;right-=2){if(right===6)right=5;
  for(let vert=0;vert<N;vert++)for(let j=0;j<2;j++){const x=right-j,up=((right+1)&2)===0,y=up?N-1-vert:vert;
   if(!F[y][x]&&bi<all.length*8){M[y][x]=bit(all[bi>>>3],7-(bi&7));bi++}}}
 const mk=(m,x,y)=>{switch(m){case 0:return (x+y)%2===0;case 1:return y%2===0;case 2:return x%3===0;case 3:return (x+y)%3===0;
  case 4:return (Math.floor(x/3)+Math.floor(y/2))%2===0;case 5:return x*y%2+x*y%3===0;case 6:return (x*y%2+x*y%3)%2===0;default:return ((x+y)%2+x*y%3)%2===0}};
 const apply=m=>{for(let y=0;y<N;y++)for(let x=0;x<N;x++)if(!F[y][x]&&mk(m,x,y))M[y][x]=!M[y][x]};
 const penalty=()=>{let p=0;
  const line=g=>{let run=1;for(let i=1;i<N;i++){if(g(i)===g(i-1))run++;else{if(run>=5)p+=3+run-5;run=1}}if(run>=5)p+=3+run-5};
  for(let a=0;a<N;a++){line(i=>M[a][i]);line(i=>M[i][a])}
  for(let y=0;y<N-1;y++)for(let x=0;x<N-1;x++){const c=M[y][x];if(c===M[y][x+1]&&c===M[y+1][x]&&c===M[y+1][x+1])p+=3}
  const A=[1,0,1,1,1,0,1,0,0,0,0],B=[0,0,0,0,1,0,1,1,1,0,1];
  const chk=g=>{for(let i=0;i+11<=N;i++){let a=true,b=true;for(let k=0;k<11;k++){const v=g(i+k)?1:0;if(v!==A[k])a=false;if(v!==B[k])b=false}if(a)p+=40;if(b)p+=40}};
  for(let a=0;a<N;a++){chk(i=>M[a][i]);chk(i=>M[i][a])}
  let dark=0;for(const r of M)for(const c of r)if(c)dark++;
  return p+10*Math.floor(Math.abs(dark*100/(N*N)-50)/5)};
 let best=0,bp=Infinity;
 for(let m=0;m<8;m++){fmtBits(m);apply(m);const p=penalty();apply(m);if(p<bp){bp=p;best=m}}
 fmtBits(best);apply(best);
 let d='';for(let y=0;y<N;y++)for(let x=0;x<N;x++)if(M[y][x])d+='M'+(x+4)+','+(y+4)+'h1v1h-1z';
 const S=N+8;
 return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 '+S+' '+S+'" shape-rendering="crispEdges" style="width:100%;height:auto;display:block"><rect width="'+S+'" height="'+S+'" fill="#fff"/><path d="'+d+'" fill="#000"/></svg>';
}
function dlPng(text,name){
 const svg=qrSvg(text).replace('style="width:100%;height:auto;display:block"','width="600" height="600"');
 const img=new Image();
 img.onload=()=>{const c=document.createElement('canvas');c.width=c.height=600;const x=c.getContext('2d');x.fillStyle='#fff';x.fillRect(0,0,600,600);x.imageSmoothingEnabled=false;x.drawImage(img,0,0,600,600);
  c.toBlob(b=>{const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download=name+'.png';a.click()})};
 img.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent(svg);
}
function printLabel(c){
 const w=window.open('','_blank','width=440,height=620');
 if(!w){alert('اسمح بالنوافذ المنبثقة (Pop-ups) حتى تقدر تطبع');return}
 w.document.write('<!doctype html><html dir="rtl"><head><meta charset="utf-8"><title>'+esc(c.code)+'</title><style>body{font-family:Tahoma,Arial,sans-serif;text-align:center;margin:16px}.c{border:2px dashed #000;padding:16px;display:inline-block;min-width:300px}h2{margin:6px 0}.code{font-size:28px;font-weight:bold;letter-spacing:2px;direction:ltr;font-family:Consolas,monospace}</style></head><body><div class="c"><div style="font-weight:bold">'
  +esc(SHOP)+'</div><div style="width:240px;margin:8px auto">'+qrSvg(c.code)+'</div><div class="code">'+esc(c.code)+'</div><h2>'+esc(c.name)+'</h2><div>'+esc(c.device)+(c.phone?' &nbsp; <span dir="ltr">'+esc(c.phone)+'</span>':'')+'</div></div><scr'+'ipt>onload=function(){print()}</scr'+'ipt></body></html>');
 w.document.close();
}
"""

PUBLIC_HTML = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>%%NAME%%</title><style>""" + CSS + r"""</style></head><body>
<header><h1 id="sn">🎮 %%NAME%%</h1><div style="display:flex;gap:8px;align-items:center"><a id="wa" class="tag" target="_blank" style="display:none;color:#7ff5ef"></a><a href="/admin" class="tag">لوحة التحكم</a></div></header>
<div class="wrap" style="padding-bottom:90px">
<div class="bar"><input id="q" placeholder="ابحث عن لعبة...">
<select id="fp"><option value="">كل المنصات</option></select>
<select id="fc"><option value="">كل التصنيفات</option></select></div>
<div id="grid" class="grid"></div></div>

<div class="cart" id="cart"><div><b id="cn"></b> &nbsp; <span class="size" id="ct"></span></div>
<div style="display:flex;gap:8px"><button class="sec" id="clr">مسح الكل</button><button id="open">إرسال الطلب</button></div></div>

<div class="modal" id="modal"><div class="m">
 <div id="form">
  <h3 style="margin-top:0">تأكيد الطلب</h3><div id="list" style="margin-bottom:12px"></div>
  <input id="cd" dir="ltr" placeholder="عندك كود سابق؟ اكتبه هنا (مثال CUST-1001)">
  <div class="warn" style="margin:-4px 0 10px">إذا كتبت الكود تكدر تترك الاسم والرقم والجهاز فارغين.</div>
  <input id="nm" placeholder="اسمك"><input id="ph" type="tel" placeholder="رقم الهاتف">
  <select id="dv"></select>
  <textarea id="nt" rows="2" placeholder="ملاحظات (اختياري)"></textarea>
  <div class="err" id="er"></div>
  <div style="display:flex;gap:8px"><button id="send" style="flex:1">إرسال</button><button class="sec" id="back">رجوع</button></div>
 </div>
 <div id="done" style="display:none;text-align:center"><div style="font-size:40px">✅</div><h3 style="margin:4px 0">تم إرسال طلبك</h3>
  <p style="margin:4px 0">رقم طلبك: <b id="on" style="font-size:20px;color:var(--acc2)"></b></p>
  <div class="qrbox" id="qr" style="width:200px;margin:10px auto"></div>
  <div class="code" id="cc"></div><div id="cname" style="margin:4px 0 8px"></div>
  <p class="desc" style="margin-bottom:10px">هذا الكود خاص بك وبجهازك. صوّر الباركود أو احتفظ بالكود، وعطيه لصاحب المحل كل مرة.</p>
  <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap"><button class="sec" id="pl">🖨 طباعة</button><button class="sec" id="dp">⬇ حفظ الصورة</button><button id="ok">تمام</button></div></div>
</div></div>

<script>""" + JS_COMMON + r"""
let games=[],sel=new Set(),last=null;
try{sel=new Set(JSON.parse(localStorage.getItem('sel')||'[]'))}catch(e){}
function persist(){try{localStorage.setItem('sel',JSON.stringify([...sel]))}catch(e){}}
async function load(){
 const [g,m]=await Promise.all([fetch('/api/games').then(r=>r.json()),fetch('/api/meta').then(r=>r.json())]);
 games=g;sel=new Set([...sel].filter(id=>games.some(x=>x.id===id)));SHOP=m.site_name;
 document.title=m.site_name;$('#sn').textContent='🎮 '+m.site_name;
 if(m.phone){const a=$('#wa');a.href=waLink(m.phone);a.textContent='📞 '+m.phone;a.style.display='inline-block'}
 $('#fp').innerHTML='<option value="">كل المنصات</option>'+m.platforms.map(x=>'<option>'+esc(x)+'</option>').join('');
 $('#fc').innerHTML='<option value="">كل التصنيفات</option>'+m.categories.map(x=>'<option>'+esc(x)+'</option>').join('');
 $('#dv').innerHTML='<option value="">نوع جهازك...</option>'+m.devices.map(x=>'<option>'+esc(x)+'</option>').join('');
 render();cartUI();
}
function render(){
 const q=$('#q').value.trim().toLowerCase(),p=$('#fp').value,c=$('#fc').value;
 const list=games.filter(g=>(!q||g.title.toLowerCase().includes(q))&&(!p||g.platform===p)&&(!c||g.category===c));
 $('#grid').innerHTML=list.length?list.map(g=>`
 <div class="card ${sel.has(g.id)?'sel':''}"><div class="cover">${g.cover?'<img loading="lazy" src="/covers/'+esc(g.cover)+'">':'🎮'}</div>
 <div class="in"><h3>${esc(g.title)}</h3>
 <div class="tags"><span class="tag p">${esc(g.platform)}</span><span class="tag">${esc(g.category)}</span></div>
 ${g.desc?'<p class="desc">'+esc(g.desc)+'</p>':''}
 <div class="row"><span class="size">${fmt(g.size)}</span>
 <button data-id="${g.id}" class="${sel.has(g.id)?'grn':''}">${sel.has(g.id)?'✔ مختارة':'＋ اختيار'}</button></div></div></div>`).join(''):'<div class="empty" style="grid-column:1/-1">لا توجد ألعاب</div>';
}
function chosen(){return games.filter(g=>sel.has(g.id))}
function cartUI(){
 const c=chosen(),t=c.reduce((a,g)=>a+g.size,0);
 $('#cart').style.display=c.length?'flex':'none';
 $('#cn').textContent=c.length+' ألعاب مختارة';$('#ct').textContent='الحجم الكلي: '+fmt(t);
}
document.addEventListener('click',e=>{const id=e.target.dataset&&e.target.dataset.id;if(!id)return;
 sel.has(id)?sel.delete(id):sel.add(id);persist();render();cartUI()});
['q','fp','fc'].forEach(i=>$('#'+i).addEventListener('input',render));
$('#clr').onclick=()=>{sel.clear();persist();render();cartUI()};
$('#open').onclick=()=>{const c=chosen();
 $('#list').innerHTML=c.map(g=>'<div class="li"><span>'+esc(g.title)+' <span class="tag">'+esc(g.platform)+'</span></span><span class="size">'+fmt(g.size)+'</span></div>').join('')
 +'<div class="li"><b>المجموع</b><b class="size">'+fmt(c.reduce((a,g)=>a+g.size,0))+'</b></div>';
 $('#form').style.display='block';$('#done').style.display='none';$('#er').textContent='';$('#modal').style.display='flex'};
$('#back').onclick=()=>$('#modal').style.display='none';
$('#send').onclick=async()=>{
 const r=await api('/api/order',{ids:[...sel],name:$('#nm').value,phone:$('#ph').value,device:$('#dv').value,code:$('#cd').value,notes:$('#nt').value});
 if(!r.ok){$('#er').textContent=r.error;return}
 last=r;sel.clear();persist();
 $('#on').textContent='#'+r.num;$('#qr').innerHTML=qrSvg(r.code);$('#cc').textContent=r.code;$('#cname').textContent=r.name+' — '+r.device;
 $('#form').style.display='none';$('#done').style.display='block';
};
$('#pl').onclick=()=>last&&printLabel(last);
$('#dp').onclick=()=>last&&dlPng(last.code,last.code);
$('#ok').onclick=()=>{$('#modal').style.display='none';['cd','nm','ph','nt'].forEach(i=>$('#'+i).value='');render();cartUI()};
load();
</script></body></html>"""

ADMIN_HTML = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة التحكم - %%NAME%%</title><style>""" + CSS + r"""</style></head><body>
<header><h1>⚙️ لوحة التحكم</h1><div><a href="/" class="tag">عرض الموقع</a> <button class="sec" id="lo" style="display:none">خروج</button></div></header>
<div class="wrap">
<div id="login" class="box" style="display:none;max-width:380px;margin:40px auto">
 <h3 style="margin-top:0">تسجيل الدخول</h3>
 <input id="pw" type="password" placeholder="كلمة السر" style="width:100%;margin-bottom:10px">
 <button id="go" style="width:100%">دخول</button><div class="err" id="le"></div></div>

<div id="app" style="display:none">
 <div class="box" style="display:flex;gap:8px;align-items:center;padding:10px">
  <input id="gs" style="flex:1" placeholder="🔎 امسح الباركود أو اكتب كود الزبون / رقم الهاتف / الاسم ثم Enter">
  <button id="gb">بحث</button><button class="sec" id="cam" title="مسح بالكاميرا">📷</button></div>

 <div class="tabs">
  <button data-t="o" class="on">الطلبات <span class="badge" id="nb" style="display:none"></span></button>
  <button data-t="c" class="sec">الزبائن</button><button data-t="g" class="sec">الألعاب</button>
  <button data-t="m" class="sec">الأقسام والأجهزة</button><button data-t="s" class="sec">الإعدادات</button></div>

 <div id="to"><div id="orders"></div></div>

 <div id="tc" style="display:none">
  <div class="box"><h3 style="margin-top:0" id="cft">تسجيل زبون جديد</h3>
   <div class="form">
    <input id="cn" placeholder="اسم الزبون"><input id="cph" type="tel" placeholder="رقم الهاتف">
    <select id="cdv"></select><input id="cnt" placeholder="ملاحظات (اختياري)">
    <div class="full" style="display:flex;gap:10px"><button id="csave">حفظ وإنشاء الكود</button><button class="sec" id="ccancel" style="display:none">إلغاء التعديل</button></div>
    <div class="err full" id="cerr"></div></div></div>
  <div class="box" style="padding:8px 16px"><div id="cres"></div></div>
  <div id="cfile"></div>
 </div>

 <div id="tg" style="display:none">
  <div class="box"><h3 style="margin-top:0" id="ft">إضافة لعبة</h3>
   <div class="form">
    <input id="title" placeholder="اسم اللعبة">
    <input id="hdd" placeholder="اسم الهارد / مكانها (مثال: هارد 2 - أزرق)">
    <select id="plat"></select><select id="cat"></select>
    <input id="path" class="full" dir="ltr" placeholder="مسار اللعبة على الهارد (اختياري) مثال: E:\Games\GTA5">
    <input id="sgb" type="number" step="0.1" min="0" placeholder="الحجم بالـGB (إذا ما كتبت مسار)">
    <input id="cover" type="file" accept="image/*">
    <textarea id="desc" class="full" rows="2" placeholder="وصف (اختياري)"></textarea>
    <div class="full" style="display:flex;gap:10px"><button id="save">حفظ</button><button class="sec" id="cancel" style="display:none">إلغاء التعديل</button></div>
    <div class="err full" id="ge"></div>
    <div class="warn full">إذا كتبت المسار (ملف أو فولدر) الحجم يندحسب تلقائياً. والمسار يطلع لك بالطلب حتى تعرف وين اللعبة.</div>
   </div></div>
  <div class="box"><table><thead><tr><th>اللعبة</th><th>المنصة</th><th>التصنيف</th><th>الحجم</th><th>المكان</th><th></th></tr></thead><tbody id="rows"></tbody></table></div>
 </div>

 <div id="tm" style="display:none">
  <div class="box"><h3 style="margin-top:0">المنصات</h3>
   <div style="display:flex;gap:8px"><input id="np" placeholder="منصة جديدة"><button id="ap">إضافة</button></div><div class="chips" id="cp"></div></div>
  <div class="box"><h3 style="margin-top:0">التصنيفات</h3>
   <div style="display:flex;gap:8px"><input id="nc" placeholder="تصنيف جديد"><button id="ac">إضافة</button></div><div class="chips" id="cc"></div></div>
  <div class="box"><h3 style="margin-top:0">أنواع أجهزة الزبائن</h3>
   <div style="display:flex;gap:8px"><input id="nd" placeholder="جهاز جديد (مثال: Switch)"><button id="ad">إضافة</button></div><div class="chips" id="cd"></div></div>
  <div class="err" id="me"></div>
 </div>

 <div id="ts" style="display:none">
  <div class="box"><h3 style="margin-top:0">معلومات المحل</h3>
   <div class="form"><input id="sname" class="full" placeholder="اسم المحل (يظهر أعلى الموقع)">
    <input id="sphone" class="full" dir="ltr" placeholder="رقم الهاتف / واتساب مثال: 07701234567">
    <div class="full"><button id="ssave">حفظ</button></div><div class="full" id="smsg"></div></div></div>
  <div class="box"><h3 style="margin-top:0">تغيير كلمة سر الأدمن</h3>
   <div class="form"><input id="pc" type="password" class="full" placeholder="كلمة السر الحالية">
    <input id="pn" type="password" placeholder="كلمة السر الجديدة"><input id="pn2" type="password" placeholder="تأكيد كلمة السر الجديدة">
    <div class="full"><button id="pchg">تغيير كلمة السر</button></div><div class="full" id="pmsg"></div></div></div>
 </div>
</div></div>

<div class="modal" id="cm"><div class="m"><video id="vid" style="width:100%;border-radius:10px" playsinline muted></video>
 <button class="sec" id="cx" style="margin-top:10px;width:100%">إغلاق</button></div></div>

<script>""" + JS_COMMON + r"""
let meta={},games=[],orders=[],editId=null,cEditId=null,curCust=null,cLoaded=false;
async function init(){
 meta=await fetch('/api/meta').then(r=>r.json());SHOP=meta.site_name;
 $('#login').style.display=meta.admin?'none':'block';
 $('#app').style.display=meta.admin?'block':'none';
 $('#lo').style.display=meta.admin?'inline-block':'none';
 if(meta.admin){refresh();setInterval(loadOrders,15000);$('#gs').focus()}
}
function showTab(t){
 document.querySelectorAll('.tabs button').forEach(b=>b.className=b.dataset.t===t?'on':'sec');
 ['o','c','g','m','s'].forEach(x=>$('#t'+x).style.display=x===t?'block':'none');
 if(t==='c'&&!cLoaded)searchC('');
}
document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>showTab(b.dataset.t));
function msg(el,text,ok){el.className=ok?'ok':'err';el.textContent=text}

function orderHTML(o,inCust){
 return `<div class="ord ${o.status}">
  <div style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px">
   <div><b style="font-size:18px">طلب #${o.num}</b> — ${esc(o.name)} ${o.phone?'📞 <span dir="ltr">'+esc(o.phone)+'</span>':''}
    ${o.device?' <span class="tag p">'+esc(o.device)+'</span>':''}
    ${o.code&&!inCust?' <a class="tag" style="cursor:pointer;color:#7ff5ef" data-cust="'+esc(o.customer_id)+'">'+esc(o.code)+'</a>':''}
    <div class="warn">${new Date(o.time*1000).toLocaleString('ar-IQ')}</div></div>
   <span class="tag" style="${o.status==='new'?'background:#12423f;color:#7ff5ef':''}">${o.status==='new'?'جديد':'تم التنزيل'}</span></div>
  ${o.notes?'<p class="desc">📝 '+esc(o.notes)+'</p>':''}
  <table><thead><tr><th>اللعبة</th><th>المنصة</th><th>المكان على الهارد</th><th>الحجم</th></tr></thead><tbody>
  ${o.items.map(i=>'<tr><td>'+esc(i.title)+'</td><td>'+esc(i.platform)+'</td><td>'+esc(i.hdd)+(i.path?' <span dir="ltr" class="warn">'+esc(i.path)+'</span>':'')+'</td><td>'+fmt(i.size)+'</td></tr>').join('')}
  <tr><td colspan="3"><b>المجموع</b></td><td><b class="size">${fmt(o.total)}</b></td></tr></tbody></table>
  <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap">
   <button class="${o.status==='new'?'grn':'sec'}" data-st="${o.id}" data-v="${o.status==='new'?'done':'new'}">${o.status==='new'?'✔ تم التنزيل':'إرجاع كجديد'}</button>
   ${o.customer_id?'':'<button class="sec" data-mk="'+o.id+'">إنشاء ملف زبون</button>'}
   <button class="red" data-od="${o.id}">حذف</button></div></div>`;
}
async function loadOrders(){
 const r=await fetch('/api/orders');
 if(r.status===401){location.reload();return}
 orders=await r.json();
 const n=orders.filter(o=>o.status==='new').length;
 $('#nb').style.display=n?'inline':'none';$('#nb').textContent=n;
 $('#orders').innerHTML=orders.length?orders.map(o=>orderHTML(o,false)).join(''):'<div class="empty">ما وصلت طلبات بعد</div>';
}
async function refresh(){
 meta=await fetch('/api/meta').then(r=>r.json());SHOP=meta.site_name;
 games=await fetch('/api/games').then(r=>r.json());
 const keep={p:$('#plat').value,c:$('#cat').value,d:$('#cdv').value};
 $('#plat').innerHTML=meta.platforms.map(x=>'<option>'+esc(x)+'</option>').join('');
 $('#cat').innerHTML=meta.categories.map(x=>'<option>'+esc(x)+'</option>').join('');
 $('#cdv').innerHTML=meta.devices.map(x=>'<option>'+esc(x)+'</option>').join('');
 if(keep.p)$('#plat').value=keep.p;if(keep.c)$('#cat').value=keep.c;if(keep.d)$('#cdv').value=keep.d;
 $('#rows').innerHTML=games.length?games.map(g=>`<tr><td>${esc(g.title)}</td><td>${esc(g.platform)}</td><td>${esc(g.category)}</td><td>${fmt(g.size)}</td><td>${esc(g.hdd)}</td>
 <td style="white-space:nowrap"><button class="sec" data-e="${g.id}">تعديل</button> <button class="red" data-d="${g.id}">حذف</button></td></tr>`).join(''):'<tr><td colspan="6" class="empty">ما أضفت ألعاب بعد</td></tr>';
 const chips=(arr,t)=>arr.map(x=>'<span class="chip">'+esc(x)+'<b data-dm="'+t+'" data-n="'+esc(x)+'">×</b></span>').join('');
 $('#cp').innerHTML=chips(meta.platforms,'platform');$('#cc').innerHTML=chips(meta.categories,'category');$('#cd').innerHTML=chips(meta.devices,'device');
 if(document.activeElement!==$('#sname')&&document.activeElement!==$('#sphone')){$('#sname').value=meta.site_name;$('#sphone').value=meta.phone||''}
 loadOrders();
}
$('#go').onclick=async()=>{const r=await api('/api/login',{password:$('#pw').value});if(r.ok)init();else $('#le').textContent=r.error};
$('#pw').addEventListener('keydown',e=>{if(e.key==='Enter')$('#go').click()});
$('#lo').onclick=async()=>{await api('/api/logout');location.reload()};

/* ---------- الزبائن ---------- */
async function searchC(q){
 cLoaded=true;
 const r=await fetch('/api/customers?q='+encodeURIComponent(q));
 if(r.status===401){location.reload();return}
 const list=await r.json();
 $('#cres').innerHTML=list.length?list.map(c=>`<div class="li" style="cursor:pointer" data-cust="${c.id}"><span><b dir="ltr">${esc(c.code)}</b> — ${esc(c.name)} <span class="tag p">${esc(c.device)}</span> <span dir="ltr" class="warn">${esc(c.phone)}</span></span><span>${c.new?'<span class="badge">'+c.new+' جديد</span> ':''}${c.orders} طلب</span></div>`).join(''):'<div class="empty">ما لقيت زبون</div>';
 if(q&&list.length===1)openCustomer(list[0].id);
 else if(q&&!list.length){curCust=null;$('#cfile').innerHTML=''}
}
async function openCustomer(id,stay){
 if(!stay)showTab('c');
 const r=await fetch('/api/customer?id='+encodeURIComponent(id));
 if(!r.ok){curCust=null;$('#cfile').innerHTML='';return}
 const {customer:c,orders:os}=await r.json();curCust=c;
 const gm={};
 os.forEach(o=>o.items.forEach(i=>{const g=gm[i.title]||(gm[i.title]={platform:i.platform,done:0,pending:0});o.status==='done'?g.done++:g.pending++}));
 const names=Object.keys(gm);
 $('#cfile').innerHTML=`
 <div class="box"><div style="display:flex;gap:18px;flex-wrap:wrap;align-items:center">
  <div class="qrbox" style="width:170px">${qrSvg(c.code)}</div>
  <div style="flex:1;min-width:220px"><div class="code">${esc(c.code)}</div>
   <h2 style="margin:4px 0">${esc(c.name)}</h2>
   <div style="margin-bottom:6px"><span class="tag p">${esc(c.device)}</span> 📞 <a dir="ltr" href="tel:${esc(c.phone)}">${esc(c.phone)}</a> <a class="tag" target="_blank" style="color:#7ff5ef" href="${esc(waLink(c.phone))}">واتساب</a></div>
   ${c.notes?'<p class="desc">📝 '+esc(c.notes)+'</p>':''}
   <div class="warn">مسجّل: ${new Date(c.created*1000).toLocaleDateString('ar-IQ')}</div>
   <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
    <button data-pl="1">🖨 طباعة</button><button class="sec" data-dp="1">⬇ صورة الباركود</button>
    <button class="sec" data-ec="1">تعديل</button><button class="red" data-dc="1">حذف الزبون</button></div></div></div></div>
 <div class="box"><h3 style="margin-top:0">سجل الألعاب</h3>
  ${names.length?'<table><thead><tr><th>اللعبة</th><th>المنصة</th><th>الحالة</th></tr></thead><tbody>'+names.map(n=>{const g=gm[n];return '<tr><td>'+esc(n)+'</td><td>'+esc(g.platform)+'</td><td>'+(g.done?'<span class="tag" style="color:#7ff5ef">نُزّلت'+(g.done>1?' ×'+g.done:'')+'</span> ':'')+(g.pending?'<span class="tag" style="color:#ffb86b">مطلوبة حالياً</span>':'')+'</td></tr>'}).join('')+'</tbody></table>':'<div class="empty">ما عنده طلبات بعد</div>'}</div>
 <h3>الطلبات (${os.length})</h3>${os.map(o=>orderHTML(o,true)).join('')}`;
}
function resetC(){cEditId=null;['cn','cph','cnt'].forEach(i=>$('#'+i).value='');$('#cft').textContent='تسجيل زبون جديد';$('#ccancel').style.display='none';$('#cerr').textContent=''}
$('#ccancel').onclick=resetC;
$('#csave').onclick=async()=>{
 const r=await api('/api/customer',{id:cEditId,name:$('#cn').value,phone:$('#cph').value,device:$('#cdv').value,notes:$('#cnt').value});
 if(!r.ok){msg($('#cerr'),r.error,false);return}
 resetC();if(r.existing)msg($('#cerr'),'هذا الزبون مسجّل من قبل بنفس الرقم والجهاز — هذا ملفه',true);
 searchC('');openCustomer(r.id);
};
function doSearch(){const q=$('#gs').value.trim();showTab('c');searchC(q);$('#gs').select()}
$('#gs').addEventListener('keydown',e=>{if(e.key==='Enter')doSearch()});
$('#gb').onclick=doSearch;

/* ---------- مسح بالكاميرا ---------- */
let camStream=null,camTimer=null;
function camStop(){clearInterval(camTimer);if(camStream)camStream.getTracks().forEach(t=>t.stop());camStream=null;$('#cm').style.display='none'}
$('#cam').onclick=async()=>{
 if(!('BarcodeDetector' in window)){alert('هذا المتصفح لا يدعم مسح الكاميرا. استخدم جهاز قارئ باركود (يكتب الكود ويضغط Enter)، أو اكتب الكود يدوياً.');return}
 try{
  const det=new BarcodeDetector({formats:['qr_code']});
  camStream=await navigator.mediaDevices.getUserMedia({video:{facingMode:'environment'}});
  const v=$('#vid');v.srcObject=camStream;await v.play();$('#cm').style.display='flex';
  camTimer=setInterval(async()=>{try{const f=await det.detect(v);if(f.length){const q=f[0].rawValue;camStop();$('#gs').value=q;showTab('c');searchC(q)}}catch(e){}},300);
 }catch(e){alert('تعذّر تشغيل الكاميرا. افتح لوحة التحكم من جهاز المحل (localhost) أو عبر HTTPS واسمح بالكاميرا.');camStop()}
};
$('#cx').onclick=camStop;

/* ---------- الألعاب ---------- */
function resetForm(){editId=null;['title','path','desc','hdd','sgb'].forEach(i=>$('#'+i).value='');$('#cover').value='';$('#ft').textContent='إضافة لعبة';$('#cancel').style.display='none';$('#ge').textContent=''}
$('#cancel').onclick=resetForm;
$('#save').onclick=async()=>{
 let cover='';const f=$('#cover').files[0];
 if(f){cover=await new Promise(res=>{const r=new FileReader();r.onload=()=>res(r.result);r.readAsDataURL(f)})}
 const r=await api('/api/game',{id:editId,title:$('#title').value,path:$('#path').value,hdd:$('#hdd').value,size_gb:$('#sgb').value,platform:$('#plat').value,category:$('#cat').value,desc:$('#desc').value,cover});
 if(r.ok){resetForm();refresh()}else $('#ge').textContent=r.error;
};
async function addMeta(type,inp){const r=await api('/api/meta/add',{type,name:$(inp).value});$('#me').textContent=r.ok?'':r.error;if(r.ok)$(inp).value='';refresh()}
$('#ap').onclick=()=>addMeta('platform','#np');$('#ac').onclick=()=>addMeta('category','#nc');$('#ad').onclick=()=>addMeta('device','#nd');

/* ---------- الإعدادات ---------- */
$('#ssave').onclick=async()=>{
 const r=await api('/api/settings',{site_name:$('#sname').value,phone:$('#sphone').value});
 msg($('#smsg'),r.ok?'تم الحفظ ✔ — التغيير ظاهر الآن في الموقع':r.error,r.ok);if(r.ok)refresh();
};
$('#pchg').onclick=async()=>{
 if($('#pn').value!==$('#pn2').value){msg($('#pmsg'),'تأكيد كلمة السر ما يطابق',false);return}
 if(!$('#pn').value){msg($('#pmsg'),'اكتب كلمة السر الجديدة',false);return}
 const r=await api('/api/settings',{current_password:$('#pc').value,new_password:$('#pn').value});
 msg($('#pmsg'),r.ok?'تم تغيير كلمة السر ✔ (حُفظت في config.json)':r.error,r.ok);
 if(r.ok)['pc','pn','pn2'].forEach(i=>$('#'+i).value='');
};

/* ---------- نقرات عامة ---------- */
document.addEventListener('click',async e=>{
 const t=e.target.closest('[data-d],[data-e],[data-dm],[data-st],[data-od],[data-mk],[data-cust],[data-pl],[data-dp],[data-ec],[data-dc]');
 if(!t)return;const ds=t.dataset;
 const inC=()=>$('#tc').style.display!=='none';
 const reload=async()=>{await loadOrders();if(curCust&&inC())openCustomer(curCust.id,true)};
 if(ds.d&&confirm('تحذف هذي اللعبة من الموقع؟ (الملف على الهارد ما يتأثر)')){await api('/api/game/delete',{id:ds.d});refresh()}
 if(ds.e){const g=games.find(x=>x.id===ds.e);editId=g.id;$('#title').value=g.title;$('#desc').value=g.desc||'';$('#plat').value=g.platform;$('#cat').value=g.category;$('#path').value=g.path||'';$('#hdd').value=g.hdd||'';$('#sgb').value=g.path?'':(g.size/1024**3).toFixed(2);$('#ge').textContent='';$('#ft').textContent='تعديل: '+g.title;$('#cancel').style.display='inline-block';showTab('g');scrollTo(0,0)}
 if(ds.dm&&confirm('تحذف "'+ds.n+'"؟')){const r=await api('/api/meta/delete',{type:ds.dm,name:ds.n});$('#me').textContent=r.ok?'':r.error;refresh()}
 if(ds.st){await api('/api/order/status',{id:ds.st,status:ds.v});reload()}
 if(ds.od&&confirm('تحذف هذا الطلب؟')){await api('/api/order/delete',{id:ds.od});reload()}
 if(ds.mk){const r=await api('/api/order/make_customer',{id:ds.mk});if(r.ok){await loadOrders();openCustomer(r.id)}else alert(r.error)}
 if(ds.cust)openCustomer(ds.cust);
 if(ds.pl&&curCust)printLabel(curCust);
 if(ds.dp&&curCust)dlPng(curCust.code,curCust.code);
 if(ds.ec&&curCust){cEditId=curCust.id;$('#cn').value=curCust.name;$('#cph').value=curCust.phone;$('#cdv').value=curCust.device;$('#cnt').value=curCust.notes||'';$('#cft').textContent='تعديل: '+curCust.code;$('#ccancel').style.display='inline-block';$('#cerr').textContent='';scrollTo(0,0)}
 if(ds.dc&&curCust&&confirm('تحذف ملف الزبون '+curCust.code+'؟ (الطلبات القديمة تبقى بالسجل)')){await api('/api/customer/delete',{id:curCust.id});curCust=null;$('#cfile').innerHTML='';searchC('');loadOrders()}
});
init();
</script></body></html>"""


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    port = int(CONF.get("port", 8000))
    load_data()
    print("الموقع يشتغل:")
    print("  على جهازك:        http://localhost:%d" % port)
    print("  من نفس الشبكة:     http://%s:%d" % (lan_ip(), port))
    print("  لوحة التحكم:       http://localhost:%d/admin" % port)
    print("اضغط Ctrl+C للإيقاف")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
