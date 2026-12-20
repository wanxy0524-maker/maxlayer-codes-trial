#!/usr/bin/env python3
# 商品编码库 + 投产利润计算器
# 单文件，只用 Python3 标准库。用法: python3 app.py [端口]  默认 80
import os, sys, json, csv, io, re, time, base64, sqlite3, zipfile, mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", BASE)
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "data.db")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

PLATFORMS = ["拼多多", "1688", "淘宝", "抖音", "其他"]
STATUSES = ["在售", "下架", "待上架", "观察"]

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")

def init_db():
    conn = db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS products(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL DEFAULT '',
        platform TEXT DEFAULT '拼多多',
        goods_id TEXT DEFAULT '',
        category TEXT DEFAULT '',
        supplier TEXT DEFAULT '',
        status TEXT DEFAULT '在售',
        photo TEXT DEFAULT '',
        notes TEXT DEFAULT '',
        tags TEXT DEFAULT '',
        created TEXT, updated TEXT
    );
    CREATE TABLE IF NOT EXISTS skus(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        code TEXT DEFAULT '',
        spec TEXT DEFAULT '',
        color TEXT DEFAULT '',
        size TEXT DEFAULT '',
        photo TEXT DEFAULT '',
        cost REAL DEFAULT 0,
        ship REAL DEFAULT 0,
        price REAL DEFAULT 0,
        stock INTEGER DEFAULT 0,
        barcode TEXT DEFAULT '',
        notes TEXT DEFAULT '',
        created TEXT, updated TEXT
    );
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    seeded = conn.execute("SELECT value FROM meta WHERE key='seeded'").fetchone()
    if not seeded and os.environ.get("SEED_DATA") == "1":
        seed(conn)
        conn.execute("INSERT INTO meta(key,value) VALUES('seeded','1')")
    conn.commit()
    conn.close()

def seed(conn):
    pass  # trial package: no seed data

def row_dict(r):
    return dict(r) if r else None

def sku_out(s):
    d = dict(s)
    d["profit"] = round((d["price"] or 0) - (d["cost"] or 0) - (d["ship"] or 0), 2)
    d["margin"] = round(d["profit"] / d["price"] * 100, 1) if d["price"] else 0
    return d

CSV_FIELDS = ["商品名","平台","商品ID","类目","供应商","状态","标签","商品备注",
              "SKU编码","规格","颜色","尺寸","拿货价","运费","售价","库存","条码","SKU备注"]

def fnum(v):
    try: return float(v)
    except Exception: return 0.0

def inum(v):
    try: return int(float(v))
    except Exception: return 0

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def send_bytes(self, data, ctype="text/html; charset=utf-8", code=200, filename=None):
        if isinstance(data, str): data = data.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + filename)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, obj, code=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", code)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    # ---------- GET ----------
    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        try:
            if path in ("/", "/calc", "/calc.html"):
                calc = os.path.join(BASE, "calc.html")
                if os.path.exists(calc):
                    with open(calc, "rb") as f: return self.send_bytes(f.read())
                return self.send_bytes("calc.html 不存在", code=404)
            if path in ("/codes", "/codes/"):
                return self.send_bytes(HTML)
            if path.startswith("/uploads/"):
                return self.serve_upload(unquote(path[len("/uploads/"):]))
            if path == "/api/products": return self.api_products(qs)
            if path == "/api/stats": return self.api_stats()
            if path == "/api/check-code": return self.api_check_code(qs)
            if path == "/api/template.csv": return self.api_template()
            if path == "/api/export.csv": return self.api_export_csv()
            if path == "/api/export.json": return self.api_export_json()
            if path == "/api/export-photos.zip": return self.api_export_zip()
            return self.send_json({"error": "not found"}, 404)
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)

    def serve_upload(self, name):
        name = os.path.basename(name)
        fp = os.path.join(UPLOAD_DIR, name)
        if not os.path.isfile(fp):
            return self.send_json({"error": "no file"}, 404)
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        with open(fp, "rb") as f: data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def api_products(self, qs):
        q = (qs.get("q", [""])[0] or "").strip()
        platform = qs.get("platform", [""])[0]
        status = qs.get("status", [""])[0]
        supplier = qs.get("supplier", [""])[0]
        sort = qs.get("sort", ["updated"])[0]
        conn = db()
        products = [dict(r) for r in conn.execute("SELECT * FROM products").fetchall()]
        skus = [sku_out(r) for r in conn.execute("SELECT * FROM skus ORDER BY id").fetchall()]
        conn.close()
        by_pid = {}
        for s in skus: by_pid.setdefault(s["product_id"], []).append(s)
        out = []
        for p in products:
            p["skus"] = by_pid.get(p["id"], [])
            if platform and p["platform"] != platform: continue
            if status and p["status"] != status: continue
            if supplier and p["supplier"] != supplier: continue
            if q:
                hay = " ".join([p["name"], p["goods_id"], p["category"], p["supplier"], p["tags"]] +
                               [s["code"] + " " + s["spec"] + " " + s["color"] + " " + s["size"] + " " + s["barcode"] for s in p["skus"]])
                if q.lower() not in hay.lower(): continue
            out.append(p)
        if sort == "price":
            out.sort(key=lambda p: max([s["price"] for s in p["skus"]], default=0), reverse=True)
        elif sort == "profit":
            out.sort(key=lambda p: max([s["profit"] for s in p["skus"]], default=0), reverse=True)
        elif sort == "name":
            out.sort(key=lambda p: p["name"])
        else:
            out.sort(key=lambda p: p["updated"] or "", reverse=True)
        suppliers = sorted({p["supplier"] for p in products if p["supplier"]})
        self.send_json({"products": out, "suppliers": suppliers})

    def api_stats(self):
        conn = db()
        p_total = conn.execute("SELECT COUNT(*) c FROM products").fetchone()["c"]
        p_on = conn.execute("SELECT COUNT(*) c FROM products WHERE status='在售'").fetchone()["c"]
        skus = [sku_out(r) for r in conn.execute("SELECT * FROM skus").fetchall()]
        conn.close()
        low = [s for s in skus if (s["stock"] or 0) < 10]
        margins = [s["margin"] for s in skus if s["price"]]
        self.send_json({
            "products": p_total, "on_sale": p_on, "skus": len(skus),
            "low_stock": len(low),
            "avg_margin": round(sum(margins)/len(margins), 1) if margins else 0,
            "no_code": len([s for s in skus if not s["code"]]),
        })

    def api_check_code(self, qs):
        code = (qs.get("code", [""])[0] or "").strip()
        exclude = inum(qs.get("exclude", ["0"])[0])
        if not code: return self.send_json({"dup": False})
        conn = db()
        r = conn.execute(
            "SELECT s.id, p.name FROM skus s JOIN products p ON p.id=s.product_id WHERE s.code=? AND s.id<>?",
            (code, exclude)).fetchone()
        conn.close()
        self.send_json({"dup": bool(r), "where": r["name"] if r else ""})

    def api_template(self):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(CSV_FIELDS)
        w.writerow(["示例商品","拼多多","123456789","收纳箱","示例供应商","在售","主推","商品备注示例",
                    "ABC-001","大号 2个装","米色","42L","6.7","2.8","19.9","100","","SKU备注示例"])
        self.send_bytes("\ufeff" + buf.getvalue(), "text/csv; charset=utf-8", filename="template.csv")

    def export_rows(self):
        conn = db()
        rows = conn.execute(
            "SELECT p.*, s.code,s.spec,s.color,s.size,s.cost,s.ship,s.price,s.stock,s.barcode,"
            "s.notes AS sku_notes, s.photo AS sku_photo, p.photo AS product_photo "
            "FROM products p LEFT JOIN skus s ON s.product_id=p.id ORDER BY p.id, s.id").fetchall()
        conn.close()
        return rows

    def api_export_csv(self):
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(CSV_FIELDS + ["毛利","利润率%","商品照片","SKU照片"])
        for r in self.export_rows():
            price, cost, ship = r["price"] or 0, r["cost"] or 0, r["ship"] or 0
            profit = round(price - cost - ship, 2)
            margin = round(profit/price*100, 1) if price else 0
            w.writerow([r["name"],r["platform"],r["goods_id"],r["category"],r["supplier"],r["status"],
                        r["tags"],r["notes"],r["code"] or "",r["spec"] or "",r["color"] or "",r["size"] or "",
                        cost,ship,price,r["stock"] or 0,r["barcode"] or "",r["sku_notes"] or "",
                        profit,margin,r["product_photo"] or "",r["sku_photo"] or ""])
        self.send_bytes("\ufeff" + buf.getvalue(), "text/csv; charset=utf-8", filename="codes-export.csv")

    def api_export_json(self):
        conn = db()
        products = [dict(r) for r in conn.execute("SELECT * FROM products").fetchall()]
        skus = [dict(r) for r in conn.execute("SELECT * FROM skus").fetchall()]
        conn.close()
        data = {"exported_at": now(), "products": products, "skus": skus}
        self.send_bytes(json.dumps(data, ensure_ascii=False, indent=1),
                        "application/json; charset=utf-8", filename="codes-backup.json")

    def api_export_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for fn in sorted(os.listdir(UPLOAD_DIR)):
                z.write(os.path.join(UPLOAD_DIR, fn), "uploads/" + fn)
            conn = db()
            products = [dict(r) for r in conn.execute("SELECT * FROM products").fetchall()]
            skus = [dict(r) for r in conn.execute("SELECT * FROM skus").fetchall()]
            conn.close()
            z.writestr("backup.json", json.dumps({"products": products, "skus": skus}, ensure_ascii=False, indent=1))
        self.send_bytes(buf.getvalue(), "application/zip", filename="codes-photos.zip")

    # ---------- POST/PUT/DELETE ----------
    def do_POST(self): self.handle_write("POST")
    def do_PUT(self): self.handle_write("PUT")
    def do_DELETE(self): self.handle_write("DELETE")

    def handle_write(self, method):
        path = urlparse(self.path).path
        try:
            body = self.read_json() if method in ("POST", "PUT") else {}
            m = re.match(r"^/api/products/(\d+)$", path)
            if path == "/api/products" and method == "POST": return self.save_product(None, body)
            if m and method == "PUT": return self.save_product(int(m.group(1)), body)
            if m and method == "DELETE": return self.delete_product(int(m.group(1)))
            if path == "/api/products/batch-delete": return self.batch_delete(body)
            m2 = re.match(r"^/api/products/(\d+)/delete$", path)
            if m2 and method == "POST": return self.delete_product(int(m2.group(1)))
            m2 = re.match(r"^/api/skus/(\d+)/delete$", path)
            if m2 and method == "POST": return self.delete_sku(int(m2.group(1)))
            if path == "/api/products/batch-status": return self.batch_status(body)
            m = re.match(r"^/api/skus/(\d+)$", path)
            if path == "/api/skus" and method == "POST": return self.save_sku(None, body)
            if m and method == "PUT": return self.save_sku(int(m.group(1)), body)
            if m and method == "DELETE": return self.delete_sku(int(m.group(1)))
            if path == "/api/upload": return self.upload(body)
            if path == "/api/photo/delete": return self.photo_delete(body)
            if path == "/api/import-csv": return self.import_csv(body)
            if path == "/api/import-json": return self.import_json(body)
            return self.send_json({"error": "not found"}, 404)
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)

    def save_product(self, pid, b):
        name = (b.get("name") or "").strip()
        if not name: return self.send_json({"error": "商品名不能为空"}, 400)
        vals = (name, b.get("platform") or "拼多多", (b.get("goods_id") or "").strip(),
                b.get("category") or "", b.get("supplier") or "", b.get("status") or "在售",
                b.get("photo") or "", b.get("notes") or "", b.get("tags") or "")
        conn = db(); t = now()
        if pid:
            conn.execute("UPDATE products SET name=?,platform=?,goods_id=?,category=?,supplier=?,status=?,photo=?,notes=?,tags=?,updated=? WHERE id=?",
                         vals + (t, pid))
        else:
            cur = conn.execute("INSERT INTO products(name,platform,goods_id,category,supplier,status,photo,notes,tags,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                               vals + (t, t))
            pid = cur.lastrowid
        conn.commit(); conn.close()
        self.send_json({"ok": True, "id": pid})

    def delete_product(self, pid):
        conn = db()
        photos = [r["photo"] for r in conn.execute("SELECT photo FROM skus WHERE product_id=?", (pid,)).fetchall()]
        pr = conn.execute("SELECT photo FROM products WHERE id=?", (pid,)).fetchone()
        if pr: photos.append(pr["photo"])
        conn.execute("DELETE FROM skus WHERE product_id=?", (pid,))
        conn.execute("DELETE FROM products WHERE id=?", (pid,))
        conn.commit(); conn.close()
        for ph in photos: self.remove_photo_file(ph)
        self.send_json({"ok": True})

    def batch_delete(self, b):
        for pid in b.get("ids") or []:
            conn = db()
            conn.execute("DELETE FROM skus WHERE product_id=?", (inum(pid),))
            conn.execute("DELETE FROM products WHERE id=?", (inum(pid),))
            conn.commit(); conn.close()
        self.send_json({"ok": True, "count": len(b.get("ids") or [])})

    def batch_status(self, b):
        status = b.get("status") or "在售"
        conn = db()
        for pid in b.get("ids") or []:
            conn.execute("UPDATE products SET status=?,updated=? WHERE id=?", (status, now(), inum(pid)))
        conn.commit(); conn.close()
        self.send_json({"ok": True, "count": len(b.get("ids") or [])})

    def save_sku(self, sid, b):
        code = (b.get("code") or "").strip()
        conn = db(); t = now()
        dup = None
        if code:
            dup = conn.execute("SELECT s.id,p.name FROM skus s JOIN products p ON p.id=s.product_id WHERE s.code=? AND s.id<>?",
                               (code, sid or 0)).fetchone()
        vals = (inum(b.get("product_id")), code, b.get("spec") or "", b.get("color") or "",
                b.get("size") or "", b.get("photo") or "", fnum(b.get("cost")), fnum(b.get("ship")),
                fnum(b.get("price")), inum(b.get("stock")), b.get("barcode") or "", b.get("notes") or "")
        if sid:
            conn.execute("UPDATE skus SET product_id=?,code=?,spec=?,color=?,size=?,photo=?,cost=?,ship=?,price=?,stock=?,barcode=?,notes=?,updated=? WHERE id=?",
                         vals + (t, sid))
        else:
            if not vals[0]:
                conn.close(); return self.send_json({"error": "缺商品"}, 400)
            cur = conn.execute("INSERT INTO skus(product_id,code,spec,color,size,photo,cost,ship,price,stock,barcode,notes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               vals + (t, t))
            sid = cur.lastrowid
        conn.commit(); conn.close()
        self.send_json({"ok": True, "id": sid,
                        "dup_warning": ("编码与「%s」重复" % dup["name"]) if dup else ""})

    def delete_sku(self, sid):
        conn = db()
        r = conn.execute("SELECT photo FROM skus WHERE id=?", (sid,)).fetchone()
        conn.execute("DELETE FROM skus WHERE id=?", (sid,))
        conn.commit(); conn.close()
        if r: self.remove_photo_file(r["photo"])
        self.send_json({"ok": True})

    def remove_photo_file(self, photo):
        if photo and photo.startswith("/uploads/"):
            fp = os.path.join(UPLOAD_DIR, os.path.basename(photo))
            try: os.remove(fp)
            except OSError: pass

    def upload(self, b):
        data = b.get("data") or ""
        if "," in data and data.startswith("data:"):
            head, data = data.split(",", 1)
        try:
            raw = base64.b64decode(data)
        except Exception:
            return self.send_json({"error": "图片数据不对"}, 400)
        if len(raw) > 5 * 1024 * 1024:
            return self.send_json({"error": "单张不能超过5MB"}, 400)
        ext = ".jpg"
        if raw[:8] == b"\x89PNG\r\n\x1a\n": ext = ".png"
        elif raw[:4] == b"GIF8": ext = ".gif"
        elif raw[:4] == b"RIFF": ext = ".webp"
        elif raw[:2] != b"\xff\xd8":
            return self.send_json({"error": "只支持jpg/png/gif/webp图片"}, 400)
        fn = "%d_%s%s" % (int(time.time() * 1000), os.urandom(3).hex(), ext)
        with open(os.path.join(UPLOAD_DIR, fn), "wb") as f: f.write(raw)
        self.send_json({"ok": True, "path": "/uploads/" + fn, "bytes": len(raw)})

    def photo_delete(self, b):
        self.remove_photo_file(b.get("path") or "")
        self.send_json({"ok": True})

    def import_csv(self, b):
        text = b.get("csv") or ""
        mode = b.get("mode") or "skip"  # skip / overwrite
        text = text.lstrip("\ufeff")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or "商品名" not in reader.fieldnames:
            return self.send_json({"error": "CSV格式不对，请先下载模板照着填"}, 400)
        conn = db(); t = now()
        added_p = added_s = skipped = overwritten = 0
        dups = []
        prod_cache = {}
        for row in reader:
            name = (row.get("商品名") or "").strip()
            if not name: continue
            gid = (row.get("商品ID") or "").strip()
            key = (name, gid)
            if key not in prod_cache:
                r = None
                if gid:
                    r = conn.execute("SELECT id FROM products WHERE goods_id=?", (gid,)).fetchone()
                if not r:
                    r = conn.execute("SELECT id FROM products WHERE name=?", (name,)).fetchone()
                if r:
                    prod_cache[key] = r["id"]
                else:
                    cur = conn.execute(
                        "INSERT INTO products(name,platform,goods_id,category,supplier,status,tags,notes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (name, (row.get("平台") or "拼多多").strip(), gid, row.get("类目") or "",
                         row.get("供应商") or "", (row.get("状态") or "在售").strip(),
                         row.get("标签") or "", row.get("商品备注") or "", t, t))
                    prod_cache[key] = cur.lastrowid
                    added_p += 1
            pid = prod_cache[key]
            code = (row.get("SKU编码") or "").strip()
            vals = (pid, code, row.get("规格") or "", row.get("颜色") or "", row.get("尺寸") or "",
                    fnum(row.get("拿货价")), fnum(row.get("运费")), fnum(row.get("售价")),
                    inum(row.get("库存")), row.get("条码") or "", row.get("SKU备注") or "")
            existing = None
            if code:
                existing = conn.execute("SELECT id FROM skus WHERE code=?", (code,)).fetchone()
            if existing:
                dups.append(code)
                if mode == "overwrite":
                    conn.execute("UPDATE skus SET product_id=?,spec=?,color=?,size=?,cost=?,ship=?,price=?,stock=?,barcode=?,notes=?,updated=? WHERE id=?",
                                 (vals[0], vals[2], vals[3], vals[4], vals[5], vals[6], vals[7], vals[8], vals[9], vals[10], t, existing["id"]))
                    overwritten += 1
                else:
                    skipped += 1
                continue
            conn.execute("INSERT INTO skus(product_id,code,spec,color,size,cost,ship,price,stock,barcode,notes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         vals + (t, t))
            added_s += 1
        conn.commit(); conn.close()
        self.send_json({"ok": True, "products_added": added_p, "skus_added": added_s,
                        "skipped_dup": skipped, "overwritten": overwritten, "dup_codes": dups})

    def import_json(self, b):
        data = b.get("data") or {}
        mode = b.get("mode") or "merge"  # merge / replace
        products = data.get("products") or []
        skus = data.get("skus") or []
        conn = db(); t = now()
        if mode == "replace":
            conn.execute("DELETE FROM skus"); conn.execute("DELETE FROM products")
        id_map = {}
        for p in products:
            cur = conn.execute(
                "INSERT INTO products(name,platform,goods_id,category,supplier,status,photo,notes,tags,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (p.get("name") or "", p.get("platform") or "拼多多", p.get("goods_id") or "",
                 p.get("category") or "", p.get("supplier") or "", p.get("status") or "在售",
                 p.get("photo") or "", p.get("notes") or "", p.get("tags") or "",
                 p.get("created") or t, t))
            id_map[p.get("id")] = cur.lastrowid
        n = 0
        for s in skus:
            pid = id_map.get(s.get("product_id"))
            if not pid: continue
            conn.execute("INSERT INTO skus(product_id,code,spec,color,size,photo,cost,ship,price,stock,barcode,notes,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (pid, s.get("code") or "", s.get("spec") or "", s.get("color") or "",
                          s.get("size") or "", s.get("photo") or "", fnum(s.get("cost")),
                          fnum(s.get("ship")), fnum(s.get("price")), inum(s.get("stock")),
                          s.get("barcode") or "", s.get("notes") or "", s.get("created") or t, t))
            n += 1
        conn.commit(); conn.close()
        self.send_json({"ok": True, "products_added": len(products), "skus_added": n})


HTML = r'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>商品编码库 · 载泽-办公室</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:linear-gradient(160deg,#0b1220,#12233d 55%,#0d2b26);color:#e8f1f8;min-height:100vh;padding:16px 12px 60px}
.wrap{max-width:900px;margin:0 auto}
h1{font-size:24px;text-align:center;margin:6px 0 2px}
.sub{text-align:center;color:#9fb8cc;font-size:13px;margin-bottom:14px}
.sub a{color:#35c48d}
.card{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:16px;padding:14px;margin-bottom:12px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.stat{background:#0d1b2e;border-radius:12px;padding:12px;text-align:center}
.stat .k{font-size:12px;color:#9fb8cc}.stat .v{font-size:24px;font-weight:700}
.good{color:#35e0a1}.bad{color:#ff7a7a}.warn{color:#ffd166}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
button{background:#173a5e;color:#cfe8ff;border:1px solid #2b5a8a;border-radius:10px;padding:10px 14px;font-size:14px;cursor:pointer}
button:active{background:#1f4d7a}
button.primary{background:#0f7a55;border-color:#35c48d;color:#fff;font-weight:700}
button.danger{background:#5e1a1a;border-color:#8a2b2b;color:#ffd7d7}
input,select,textarea{background:#0d1b2e;border:1px solid #2b4a68;color:#fff;border-radius:10px;padding:10px 11px;font-size:15px;outline:none;width:100%}
input:focus,select:focus,textarea:focus{border-color:#35c48d}
.filters{display:grid;grid-template-columns:2fr 1fr 1fr 1fr;gap:8px}
@media(max-width:640px){.filters{grid-template-columns:1fr 1fr}.stats{grid-template-columns:repeat(2,1fr)}}
.phead{display:flex;gap:12px;align-items:flex-start}
.thumb{width:72px;height:72px;object-fit:cover;border-radius:10px;background:#0d1b2e;cursor:pointer;flex:none}
.thumb.sm{width:48px;height:48px}
.noimg{display:flex;align-items:center;justify-content:center;color:#5b7690;font-size:12px;border:1px dashed #2b4a68}
.pname{font-size:17px;font-weight:700}
.meta{font-size:13px;color:#9fb8cc;line-height:1.6}
.tag{display:inline-block;background:#173a5e;border-radius:999px;padding:1px 9px;font-size:12px;margin-right:4px}
.st-在售{color:#35e0a1}.st-下架{color:#ff7a7a}.st-待上架{color:#ffd166}.st-观察{color:#9fb8cc}
table{width:100%;border-collapse:collapse;font-size:13px;margin-top:10px}
th,td{padding:7px 5px;text-align:left;border-bottom:1px solid rgba(255,255,255,.08);vertical-align:middle}
th{color:#9fb8cc;font-weight:500}
.low{color:#ff7a7a;font-weight:700}
.mini{padding:5px 9px;font-size:12px;border-radius:8px}
.modal{display:none;position:fixed;inset:0;background:rgba(0,0,0,.7);z-index:50;overflow:auto;padding:16px 10px}
.modal.open{display:block}
.box{background:#10203a;border:1px solid #2b4a68;border-radius:16px;max-width:620px;margin:0 auto;padding:18px}
.box h2{font-size:18px;margin-bottom:14px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:11px}
.full{grid-column:1/-1}
label{font-size:13px;color:#9fb8cc;display:block;margin-bottom:4px}
#lightbox{display:none;position:fixed;inset:0;background:rgba(0,0,0,.92);z-index:99;align-items:center;justify-content:center}
#lightbox img{max-width:96vw;max-height:94vh;border-radius:8px}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#0f7a55;color:#fff;padding:11px 20px;border-radius:999px;font-size:14px;display:none;z-index:100;max-width:92vw;text-align:center}
.toast.err{background:#a83232}
.check{width:20px;height:20px;flex:none;margin-top:4px}
</style></head><body>
<div class="wrap">
<h1>📦 商品编码库</h1>
<div class="sub">载泽-办公室 · <a href="/">投产利润计算器</a></div>

<div class="card"><div class="stats">
<div class="stat"><div class="k">商品总数</div><div class="v" id="s-products">-</div></div>
<div class="stat"><div class="k">SKU总数</div><div class="v" id="s-skus">-</div></div>
<div class="stat"><div class="k">在售商品</div><div class="v good" id="s-onsale">-</div></div>
<div class="stat"><div class="k">低库存SKU(&lt;10)</div><div class="v bad" id="s-low">-</div></div>
<div class="stat"><div class="k">平均利润率</div><div class="v" id="s-margin">-</div></div>
<div class="stat"><div class="k">编码待填SKU</div><div class="v warn" id="s-nocode">-</div></div>
</div></div>

<div class="card">
<div class="filters">
<input id="q" placeholder="搜编码/商品名/规格/商品ID">
<select id="f-platform"><option value="">全部平台</option><option>拼多多</option><option>1688</option><option>淘宝</option><option>抖音</option><option>其他</option></select>
<select id="f-status"><option value="">全部状态</option><option>在售</option><option>下架</option><option>待上架</option><option>观察</option></select>
<select id="f-supplier"><option value="">全部供应商</option></select>
<select id="f-sort"><option value="updated">按更新时间</option><option value="price">按售价</option><option value="profit">按毛利</option><option value="name">按商品名</option></select>
<button onclick="load()">🔍 搜索</button>
</div>
<div class="row" style="margin-top:12px">
<button class="primary" onclick="openProduct()">＋ 新增商品</button>
<button onclick="document.getElementById('csvfile').click()">⬆ 导入CSV</button>
<select id="import-mode" style="width:auto"><option value="skip">重复编码跳过</option><option value="overwrite">重复编码覆盖</option></select>
<button onclick="location.href='/api/template.csv'">⬇ 导入模板</button>
<button onclick="location.href='/api/export.csv'">⬇ 导出CSV</button>
<button onclick="location.href='/api/export.json'">⬇ JSON备份</button>
<button onclick="location.href='/api/export-photos.zip'">⬇ 照片打包</button>
<button onclick="document.getElementById('jsonfile').click()">⬆ 恢复JSON备份</button>
<input type="file" id="csvfile" accept=".csv" style="display:none">
<input type="file" id="jsonfile" accept=".json" style="display:none">
</div>
<div class="row" style="margin-top:10px">
<span class="meta">批量操作（先勾选商品）：</span>
<select id="batch-status" style="width:auto"><option>在售</option><option>下架</option><option>待上架</option><option>观察</option></select>
<button onclick="batchStatus()">批量改状态</button>
<button class="danger" onclick="batchDelete()">批量删除</button>
</div>
</div>

<div id="list"></div>
<div class="sub" id="empty" style="display:none">没有找到商品，点「新增商品」开始录入。</div>
</div>

<!-- 商品弹窗 -->
<div class="modal" id="p-modal"><div class="box">
<h2 id="p-title">新增商品</h2>
<div class="grid">
<div class="full"><label>商品名 *</label><input id="p-name"></div>
<div><label>平台</label><select id="p-platform"><option>拼多多</option><option>1688</option><option>淘宝</option><option>抖音</option><option>其他</option></select></div>
<div><label>状态</label><select id="p-status"><option>在售</option><option>下架</option><option>待上架</option><option>观察</option></select></div>
<div><label>商品ID</label><input id="p-goods_id"></div>
<div><label>类目</label><input id="p-category"></div>
<div><label>供应商/代发店家</label><input id="p-supplier"></div>
<div><label>标签（逗号分隔）</label><input id="p-tags"></div>
<div class="full"><label>商品主图</label>
<div class="row"><img id="p-photo-preview" class="thumb" style="display:none">
<button onclick="document.getElementById('p-photo-file').click()">上传照片</button>
<button class="danger" onclick="clearPhoto('p')">删照片</button>
<input type="file" id="p-photo-file" accept="image/*" style="display:none"></div></div>
<div class="full"><label>备注</label><textarea id="p-notes" rows="2"></textarea></div>
</div>
<div class="row" style="margin-top:16px"><button class="primary" onclick="saveProduct()">保存</button>
<button onclick="closeModal('p-modal')">取消</button></div>
</div></div>

<!-- SKU弹窗 -->
<div class="modal" id="s-modal"><div class="box">
<h2 id="s-title">新增SKU</h2>
<div class="grid">
<div><label>SKU编码</label><input id="s-code" onblur="checkCode()"><div class="meta warn" id="s-dup"></div></div>
<div><label>规格</label><input id="s-spec" placeholder="如 大号 2个装"></div>
<div><label>颜色</label><input id="s-color"></div>
<div><label>尺寸</label><input id="s-size" placeholder="如 42L"></div>
<div><label>拿货价（元）</label><input id="s-cost" type="number" step="0.01"></div>
<div><label>运费（元）</label><input id="s-ship" type="number" step="0.01"></div>
<div><label>售价（元）</label><input id="s-price" type="number" step="0.01"></div>
<div><label>库存</label><input id="s-stock" type="number" step="1"></div>
<div><label>条码</label><input id="s-barcode"></div>
<div><label>毛利预览</label><input id="s-profit" disabled></div>
<div class="full"><label>SKU照片</label>
<div class="row"><img id="s-photo-preview" class="thumb" style="display:none">
<button onclick="document.getElementById('s-photo-file').click()">上传照片</button>
<button class="danger" onclick="clearPhoto('s')">删照片</button>
<input type="file" id="s-photo-file" accept="image/*" style="display:none"></div></div>
<div class="full"><label>备注</label><textarea id="s-notes" rows="2"></textarea></div>
</div>
<div class="row" style="margin-top:16px"><button class="primary" onclick="saveSku()">保存</button>
<button onclick="closeModal('s-modal')">取消</button></div>
</div></div>

<div id="lightbox" onclick="this.style.display='none'"><img id="lightbox-img"></div>
<div class="toast" id="toast"></div>

<script>
let PRODUCTS=[], editPid=null, editSid=null, skuPid=null, pPhoto='', sPhoto='';
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(msg,err){const t=$('toast');t.textContent=msg;t.className='toast'+(err?' err':'');t.style.display='block';setTimeout(()=>t.style.display='none',3200)}
async function api(url,method,body){
  const r=await fetch(url,{method:method||'GET',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||'请求失败');
  return d;
}
function bigPhoto(src){$('lightbox-img').src=src;$('lightbox').style.display='flex'}
function imgHtml(src,cls){return src?`<img class="thumb ${cls||''}" src="${esc(src)}" onclick="bigPhoto('${esc(src)}')">`:`<div class="thumb noimg ${cls||''}">无图</div>`}

async function load(){
  const params=new URLSearchParams({q:$('q').value,platform:$('f-platform').value,status:$('f-status').value,supplier:$('f-supplier').value,sort:$('f-sort').value});
  const [data,stats]=await Promise.all([api('/api/products?'+params),api('/api/stats')]);
  PRODUCTS=data.products;
  const cur=$('f-supplier').value;
  $('f-supplier').innerHTML='<option value="">全部供应商</option>'+data.suppliers.map(s=>`<option ${s===cur?'selected':''}>${esc(s)}</option>`).join('');
  $('s-products').textContent=stats.products;$('s-skus').textContent=stats.skus;
  $('s-onsale').textContent=stats.on_sale;$('s-low').textContent=stats.low_stock;
  $('s-margin').textContent=stats.avg_margin+'%';$('s-nocode').textContent=stats.no_code;
  render();
}
function render(){
  $('empty').style.display=PRODUCTS.length?'none':'block';
  $('list').innerHTML=PRODUCTS.map(p=>`
  <div class="card">
    <div class="phead">
      <input type="checkbox" class="check p-check" value="${p.id}">
      ${imgHtml(p.photo)}
      <div style="flex:1;min-width:0">
        <div class="pname">${esc(p.name)} <span class="st-${esc(p.status)}" style="font-size:13px">● ${esc(p.status)}</span></div>
        <div class="meta">${esc(p.platform)}${p.goods_id?' · ID '+esc(p.goods_id):''}${p.category?' · '+esc(p.category):''}${p.supplier?' · 供应商 '+esc(p.supplier):''}</div>
        <div class="meta">${(p.tags||'').split(',').filter(Boolean).map(t=>`<span class="tag">${esc(t.trim())}</span>`).join('')}${p.notes?esc(p.notes):''}</div>
        <div class="meta">更新 ${esc(p.updated||'')}</div>
      </div>
    </div>
    <table><thead><tr><th>照片</th><th>编码</th><th>规格</th><th>拿货</th><th>运费</th><th>售价</th><th>毛利</th><th>库存</th><th>操作</th></tr></thead>
    <tbody>${p.skus.map(s=>`<tr>
      <td>${imgHtml(s.photo,'sm')}</td>
      <td>${s.code?esc(s.code):'<span class="warn">待填</span>'}</td>
      <td>${esc([s.spec,s.color,s.size].filter(Boolean).join(' / ')||'-')}</td>
      <td>¥${s.cost}</td><td>¥${s.ship}</td><td>¥${s.price}</td>
      <td class="${s.profit>=0?'good':'bad'}">¥${s.profit} (${s.margin}%)</td>
      <td class="${s.stock<10?'low':''}">${s.stock}</td>
      <td><button class="mini" onclick="openSku(${p.id},${s.id})">编辑</button>
      <button class="mini danger" onclick="delSku(${s.id})">删</button></td></tr>`).join('')||'<tr><td colspan="9" class="meta">暂无SKU</td></tr>'}
    </tbody></table>
    <div class="row" style="margin-top:10px">
      <button class="mini primary" onclick="openSku(${p.id})">＋ 加SKU</button>
      <button class="mini" onclick="openProduct(${p.id})">编辑商品</button>
      <button class="mini danger" onclick="delProduct(${p.id})">删除商品</button>
    </div>
  </div>`).join('');
}
function closeModal(id){$(id).classList.remove('open')}
function setPhoto(prefix,path){
  if(prefix==='p')pPhoto=path;else sPhoto=path;
  const img=$(prefix+'-photo-preview');
  img.src=path;img.style.display=path?'block':'none';
  img.onclick=()=>bigPhoto(path);
}
async function clearPhoto(prefix){
  const path=prefix==='p'?pPhoto:sPhoto;
  if(path)await api('/api/photo/delete','POST',{path}).catch(()=>{});
  setPhoto(prefix,'');
}
async function uploadPhoto(prefix,file){
  if(!file)return;
  if(file.size>5*1024*1024){toast('单张不能超过5MB',1);return}
  const reader=new FileReader();
  reader.onload=async()=>{
    try{const d=await api('/api/upload','POST',{data:reader.result});setPhoto(prefix,d.path);toast('照片上传成功')}
    catch(e){toast(e.message,1)}
  };
  reader.readAsDataURL(file);
}
$('p-photo-file').onchange=e=>uploadPhoto('p',e.target.files[0]);
$('s-photo-file').onchange=e=>uploadPhoto('s',e.target.files[0]);

function openProduct(id){
  editPid=id||null;
  const p=PRODUCTS.find(x=>x.id===id)||{};
  $('p-title').textContent=id?'编辑商品':'新增商品';
  $('p-name').value=p.name||'';$('p-platform').value=p.platform||'拼多多';
  $('p-status').value=p.status||'在售';$('p-goods_id').value=p.goods_id||'';
  $('p-category').value=p.category||'';$('p-supplier').value=p.supplier||'';
  $('p-tags').value=p.tags||'';$('p-notes').value=p.notes||'';
  setPhoto('p',p.photo||'');
  $('p-modal').classList.add('open');
}
async function saveProduct(){
  const body={name:$('p-name').value,platform:$('p-platform').value,status:$('p-status').value,
    goods_id:$('p-goods_id').value,category:$('p-category').value,supplier:$('p-supplier').value,
    tags:$('p-tags').value,notes:$('p-notes').value,photo:pPhoto};
  try{
    await api(editPid?'/api/products/'+editPid:'/api/products',editPid?'PUT':'POST',body);
    closeModal('p-modal');toast('商品已保存');load();
  }catch(e){toast(e.message,1)}
}
async function delProduct(id){
  const p=PRODUCTS.find(x=>x.id===id);
  if(!confirm('确定删除商品「'+(p?p.name:'')+'」和它的全部SKU吗？'))return;
  try{await api('/api/products/'+id+'/delete','POST',{});toast('已删除');load()}catch(e){toast('删除失败：'+e.message,1)}
}
function openSku(pid,sid){
  skuPid=pid;editSid=sid||null;
  const p=PRODUCTS.find(x=>x.id===pid);
  const s=(p&&p.skus.find(x=>x.id===sid))||{};
  $('s-title').textContent=(sid?'编辑SKU':'新增SKU')+(p?' · '+p.name:'');
  $('s-code').value=s.code||'';$('s-spec').value=s.spec||'';$('s-color').value=s.color||'';
  $('s-size').value=s.size||'';$('s-cost').value=s.cost??'';$('s-ship').value=s.ship??'';
  $('s-price').value=s.price??'';$('s-stock').value=s.stock??'';$('s-barcode').value=s.barcode||'';
  $('s-notes').value=s.notes||'';$('s-dup').textContent='';
  setPhoto('s',s.photo||'');previewProfit();
  $('s-modal').classList.add('open');
}
function previewProfit(){
  const price=+$('s-price').value||0,cost=+$('s-cost').value||0,ship=+$('s-ship').value||0;
  const profit=(price-cost-ship).toFixed(2);
  $('s-profit').value='¥'+profit+(price?' ('+(profit/price*100).toFixed(1)+'%)':'');
}
['s-price','s-cost','s-ship'].forEach(id=>$(id).addEventListener('input',previewProfit));
async function checkCode(){
  const code=$('s-code').value.trim();
  if(!code){$('s-dup').textContent='';return}
  const d=await api('/api/check-code?code='+encodeURIComponent(code)+'&exclude='+(editSid||0));
  $('s-dup').textContent=d.dup?('⚠️ 编码与「'+d.where+'」重复'):'';
}
async function saveSku(){
  const body={product_id:skuPid,code:$('s-code').value,spec:$('s-spec').value,color:$('s-color').value,
    size:$('s-size').value,cost:$('s-cost').value,ship:$('s-ship').value,price:$('s-price').value,
    stock:$('s-stock').value,barcode:$('s-barcode').value,notes:$('s-notes').value,photo:sPhoto};
  try{
    const d=await api(editSid?'/api/skus/'+editSid:'/api/skus',editSid?'PUT':'POST',body);
    closeModal('s-modal');
    toast(d.dup_warning?('已保存，但'+d.dup_warning):'SKU已保存',!!d.dup_warning);
    load();
  }catch(e){toast(e.message,1)}
}
async function delSku(id){
  if(!confirm('确定删除这个SKU吗？'))return;
  try{await api('/api/skus/'+id+'/delete','POST',{});toast('已删除');load()}catch(e){toast('删除失败：'+e.message,1)}
}
function checkedIds(){return [...document.querySelectorAll('.p-check:checked')].map(c=>+c.value)}
async function batchDelete(){
  const ids=checkedIds();
  if(!ids.length){toast('先勾选商品',1);return}
  if(!confirm('确定批量删除 '+ids.length+' 个商品吗？'))return;
  await api('/api/products/batch-delete','POST',{ids});toast('已批量删除');load();
}
async function batchStatus(){
  const ids=checkedIds();
  if(!ids.length){toast('先勾选商品',1);return}
  await api('/api/products/batch-status','POST',{ids,status:$('batch-status').value});
  toast('状态已更新');load();
}
$('csvfile').onchange=e=>{
  const file=e.target.files[0];if(!file)return;
  const reader=new FileReader();
  reader.onload=async()=>{
    try{
      const d=await api('/api/import-csv','POST',{csv:reader.result,mode:$('import-mode').value});
      toast(`导入完成：新增商品${d.products_added}，新增SKU${d.skus_added}，重复跳过${d.skipped_dup}，覆盖${d.overwritten}`);
      load();
    }catch(err){toast(err.message,1)}
    e.target.value='';
  };
  reader.readAsText(file,'utf-8');
};
$('jsonfile').onchange=e=>{
  const file=e.target.files[0];if(!file)return;
  if(!confirm('恢复JSON备份会把数据合并导入（不删除现有），继续吗？')){e.target.value='';return}
  const reader=new FileReader();
  reader.onload=async()=>{
    try{
      const d=await api('/api/import-json','POST',{data:JSON.parse(reader.result),mode:'merge'});
      toast(`恢复完成：商品${d.products_added}，SKU${d.skus_added}`);load();
    }catch(err){toast('JSON格式不对：'+err.message,1)}
    e.target.value='';
  };
  reader.readAsText(file,'utf-8');
};
$('q').addEventListener('keydown',e=>{if(e.key==='Enter')load()});
['f-platform','f-status','f-supplier','f-sort'].forEach(id=>$(id).addEventListener('change',load));
load().catch(e=>toast(e.message,1));
</script></body></html>'''

def main():
    init_db()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("listening on", port, flush=True)
    server.serve_forever()

if __name__ == "__main__":
    main()
