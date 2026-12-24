import os
import io
import base64
import sqlite3
import requests
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, g, jsonify
)
from werkzeug.utils import secure_filename
import qrcode

# ------------------------------------------------------------------
# CONFIG
# ------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
TEMPLATE_FOLDER = os.path.join(BASE_DIR, "templates")
CUSTOM_TEMPLATE_FOLDER = os.path.join(TEMPLATE_FOLDER, "custom")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(CUSTOM_TEMPLATE_FOLDER, exist_ok=True)

TURSO_URL = os.environ.get("TURSO_DATABASE_URL", "").strip()
TURSO_TOKEN = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
LOCAL_DB = "/tmp/store.db"

DEFAULT_ADMIN_PASSWORD = "1538"
ADMIN_PANEL_PATH = "panel-1538"
SECRET_KEY = os.environ.get("SECRET_KEY", "change-this-to-random-string-998877")

app = Flask(
    __name__,
    template_folder=TEMPLATE_FOLDER,
    static_folder=os.path.join(BASE_DIR, "static")
)
app.config["SECRET_KEY"] = SECRET_KEY
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

DEFAULTS = {
    "site_name": "Digital Store",
    "upi_id": "nephron-here@ptyes",
    "upi_name": "",               # Optional now — leave blank to hide Name on payment page & QR
    "contact_email": "",
    "contact_phone": "",
    "contact_telegram": "",
    "contact_instagram": "",
    "contact_whatsapp": "",
    "hero_badge": "✨ 100% Instant Digital Delivery",
    "hero_title": "Premium",
    "hero_highlight": "Digital Products",
    "hero_subtitle": "Instant access to reels bundles, presets & templates",
    "section_title": "Our Digital Products",
    "footer_tagline": "Thank you for shopping with us!",
    "payment_instructions": "Scan the QR or pay to the UPI ID. After payment, paste your UTR / Transaction ID below.",
    "theme_primary": "#6c5ce7",
    "theme_accent": "#00d2d3",
    "theme_bg1": "#0f0c29",
    "theme_bg2": "#302b63",
    "theme_bg3": "#24243e",
    "theme_card": "rgba(255,255,255,0.08)",
    "theme_text": "#ffffff",
    "theme_muted": "#b8b8d0",
    "highlight_color": "#a29bfe",
    "highlight_color2": "#00d2d3",
    "custom_template": "",
    "custom_bg_url": "",
    "admin_password": DEFAULT_ADMIN_PASSWORD,
}

# ------------------------------------------------------------------
# TURSO HTTP CLIENT + LOCAL SQLITE ENGINE
# ------------------------------------------------------------------
def use_turso():
    return bool(TURSO_URL and TURSO_TOKEN)

def turso_http_url():
    url = TURSO_URL
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://"):]
    return url.rstrip("/") + "/v2/pipeline"

def sqlite_value_to_arg(val):
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": str(int(val))}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    return {"type": "text", "value": str(val)}

def arg_to_python(arg):
    if not isinstance(arg, dict):
        return None
    t = arg.get("type")
    v = arg.get("value")
    if t == "null" or v is None:
        return None
    if t == "integer":
        try:
            return int(v)
        except Exception:
            return v
    if t == "float":
        try:
            return float(v)
        except Exception:
            return v
    return v

def turso_execute(sql, args=None, fetch=False):
    stmt = {"sql": sql}
    if args:
        stmt["args"] = [sqlite_value_to_arg(a) for a in args]

    payload = {"requests": [{"type": "execute", "stmt": stmt}, {"type": "close"}]}
    headers = {
        "Authorization": f"Bearer {TURSO_TOKEN}",
        "Content-Type": "application/json",
    }

    resp = requests.post(turso_http_url(), headers=headers, json=payload, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    results = data.get("results") or []
    if not results:
        return [] if fetch else None

    first = results[0]
    if first.get("type") == "error":
        err = first.get("error") or {}
        raise RuntimeError(err.get("message", "Turso SQL error"))

    if not fetch:
        return None

    response = first.get("response") or {}
    result = response.get("result") or {}
    rows_raw = result.get("rows") or []
    cols = [c.get("name") for c in (result.get("cols") or [])]

    rows = []
    for r in rows_raw:
        vals = [arg_to_python(cell) for cell in r]
        if cols and len(cols) == len(vals):
            rows.append(dict(zip(cols, vals)))
        else:
            rows.append(tuple(vals))
    return rows

def local_connect():
    conn = sqlite3.connect(LOCAL_DB, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    except Exception:
        pass
    return conn

def db_query(sql, args=None):
    if use_turso():
        try:
            rows = turso_execute(sql, args, fetch=True) or []
            return [r if isinstance(r, dict) else {"row": r} for r in rows]
        except Exception as e:
            print("Turso query error:", e)

    conn = local_connect()
    try:
        cur = conn.execute(sql, args or ())
        rows = cur.fetchall()
        return [{k: r[k] for k in r.keys()} for r in rows]
    finally:
        conn.close()

def db_exec(sql, args=None):
    """Execute write statement. Returns lastrowid for INSERT."""
    if use_turso():
        try:
            turso_execute(sql, args, fetch=False)
            # If it's an INSERT into orders/products, fetch max id reliably
            if sql.strip().upper().startswith("INSERT"):
                table = "orders" if "orders" in sql.lower() else "products"
                rows = db_query(f"SELECT MAX(id) AS m FROM {table}")
                return rows[0]["m"] if rows else None
            return True
        except Exception as e:
            print("Turso write error:", e)

    conn = local_connect()
    try:
        cur = conn.execute(sql, args or ())
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()

def db_exec_script(statements):
    if use_turso():
        for s in statements:
            try:
                turso_execute(s, None, fetch=False)
            except Exception as e:
                print("Turso init stmt error:", e)
        return

    conn = local_connect()
    try:
        for s in statements:
            try:
                conn.execute(s)
            except Exception as e:
                print("Local init stmt error:", e)
        conn.commit()
    finally:
        conn.close()

# ------------------------------------------------------------------
# LAZY INITIALIZATION
# ------------------------------------------------------------------
_db_ready = False

def init_db():
    stmts = [
        """CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            price REAL NOT NULL,
            image TEXT,
            image_url TEXT,
            delivery_note TEXT,
            created_at TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            buyer_email TEXT NOT NULL,
            buyer_name TEXT,
            amount REAL NOT NULL,
            utr TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT,
            approved_at TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS visitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip TEXT,
            user_agent TEXT,
            path TEXT,
            visited_at TEXT
        )"""
    ]

    for k, v in DEFAULTS.items():
        safe_v = str(v).replace("'", "''")
        safe_k = str(k).replace("'", "''")
        stmts.append(
            f"INSERT OR IGNORE INTO settings(key,value) VALUES ('{safe_k}','{safe_v}')"
        )

    db_exec_script(stmts)

    try:
        rows = db_query("SELECT COUNT(*) AS c FROM products")
        count = rows[0]["c"] if rows else 0
        if count == 0:
            now = datetime.utcnow().isoformat()
            db_exec(
                "INSERT INTO products(title,description,price,image,image_url,delivery_note,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    "Reel Bundle Pack",
                    "50+ trending reel templates + editing presets. Instant delivery after payment approval.",
                    199.0, "", "", "Download link will be emailed after approval.", now
                )
            )
    except Exception as e:
        print("Seed error:", e)

def ensure_db():
    global _db_ready
    if not _db_ready:
        try:
            init_db()
        except Exception as e:
            print("init_db error:", e)
        _db_ready = True

def get_all_settings():
    ensure_db()
    data = {}
    try:
        rows = db_query("SELECT key, value FROM settings")
        for r in rows:
            k = r.get("key")
            v = r.get("value")
            if k is not None:
                data[k] = v if v is not None else ""
    except Exception as e:
        print("get_all_settings error:", e)

    for k, v in DEFAULTS.items():
        if k not in data or data[k] is None:
            data[k] = v
    return data

def save_settings(updates):
    ensure_db()
    for key, value in updates.items():
        val = str(value if value is not None else "")
        try:
            db_exec(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, val)
            )
        except Exception as e:
            print("save_settings error:", key, e)

def get_admin_password():
    data = get_all_settings()
    pw = (data.get("admin_password") or "").strip()
    return pw if pw else DEFAULT_ADMIN_PASSWORD

# ------------------------------------------------------------------
# QR GENERATOR (uses exact product/order amount + optional name)
# ------------------------------------------------------------------
def make_upi_qr(upi_id, name="", amount=None):
    try:
        upi_id = (upi_id or "nephron-here@ptyes").strip()
        params = [f"pa={upi_id}"]
        # ONLY add pn= if name is provided (optional)
        name_clean = (name or "").strip()
        if name_clean:
            params.append(f"pn={name_clean.replace(' ', '%20')}")
        # ALWAYS add exact amount when given (even if 0, use .2f)
        if amount is not None:
            try:
                amt_val = round(float(amount), 2)
                params.append(f"am={amt_val:.2f}")
            except Exception:
                pass
        params.append("cu=INR")

        upi_uri = "upi://pay?" + "&".join(params)

        qr = qrcode.QRCode(version=None, box_size=10, border=4,
                           error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(upi_uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception as e:
        print("QR error:", e)
        return ""

# ------------------------------------------------------------------
# HEALTH CHECK
# ------------------------------------------------------------------
@app.route("/health")
def health():
    return jsonify(status="ok"), 200

# ------------------------------------------------------------------
# VISITOR TRACKING
# ------------------------------------------------------------------
@app.before_request
def track_visitor():
    if request.endpoint and request.endpoint.startswith("static"):
        return
    if request.path in ("/health",) or request.path.startswith("/api"):
        return
    if request.path.startswith(f"/{ADMIN_PANEL_PATH}"):
        return
    try:
        ensure_db()
        db_exec(
            "INSERT INTO visitors(ip,user_agent,path,visited_at) VALUES(?,?,?,?)",
            (
                request.remote_addr or "",
                (request.headers.get("User-Agent", "") or "")[:300],
                request.path,
                datetime.utcnow().isoformat()
            )
        )
    except Exception:
        pass

# ------------------------------------------------------------------
# AUTH
# ------------------------------------------------------------------
def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper

# ------------------------------------------------------------------
# PUBLIC ROUTES
# ------------------------------------------------------------------
@app.route("/")
def index():
    ensure_db()
    products = db_query("SELECT * FROM products ORDER BY id DESC")
    site = get_all_settings()

    custom_tpl = (site.get("custom_template") or "").strip()
    if custom_tpl:
        tpl_path = os.path.join(CUSTOM_TEMPLATE_FOLDER, custom_tpl)
        if os.path.isfile(tpl_path):
            try:
                return render_template(f"custom/{custom_tpl}", products=products, site=site)
            except Exception as e:
                print("Custom template error:", e)

    return render_template("index.html", products=products, site=site)

@app.route("/product/<int:pid>")
def product(pid):
    ensure_db()
    rows = db_query("SELECT * FROM products WHERE id=?", (pid,))
    if not rows:
        return "Product not found", 404
    p = rows[0]
    site = get_all_settings()
    return render_template("product.html", p=p, site=site)

@app.route("/checkout/<int:pid>", methods=["GET", "POST"])
def checkout(pid):
    ensure_db()
    rows = db_query("SELECT * FROM products WHERE id=?", (pid,))
    if not rows:
        return "Product not found", 404
    p = rows[0]
    site = get_all_settings()

    if request.method == "POST":
        email = request.form.get("email", "").strip()
        name = request.form.get("name", "").strip()
        if not email or "@" not in email:
            flash("Please enter a valid email address.", "error")
            return redirect(url_for("checkout", pid=pid))

        try:
            # ALWAYS take current product price from DB at order creation
            amount = float(p["price"])
            order_id = db_exec(
                "INSERT INTO orders(product_id,buyer_email,buyer_name,amount,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (pid, email, name, amount, "pending", datetime.utcnow().isoformat())
            )
            return redirect(url_for("pay", order_id=order_id))
        except Exception as e:
            print("Checkout error:", e)
            flash("Could not create order. Try again.", "error")
            return redirect(url_for("checkout", pid=pid))

    return render_template("checkout.html", pay_step=False, p=p, site=site)

@app.route("/pay/<int:order_id>", methods=["GET", "POST"])
def pay(order_id):
    ensure_db()
    orders = db_query("SELECT * FROM orders WHERE id=?", (order_id,))
    if not orders:
        return "Order not found", 404
    order = orders[0]

    prods = db_query("SELECT * FROM products WHERE id=?", (order["product_id"],))
    if not prods:
        return "Product not found", 404
    product_dict = prods[0]
    site = get_all_settings()

    if request.method == "POST":
        utr = request.form.get("utr", "").strip()
        if len(utr) < 6:
            flash("Please enter a valid UTR.", "error")
            return redirect(url_for("pay", order_id=order_id))
        db_exec("UPDATE orders SET utr=? WHERE id=?", (utr, order_id))
        return redirect(url_for("thank_you", order_id=order_id))

    # Force float amount from the order row
    try:
        order_amount = float(order["amount"])
    except Exception:
        order_amount = float(product_dict["price"])

    upi_id_val = (site.get("upi_id") or "nephron-here@ptyes").strip()
    upi_name_val = (site.get("upi_name") or "").strip()   # Optional

    # QR includes exact order_amount, and pn only if upi_name_val is set
    qr = make_upi_qr(upi_id_val, upi_name_val, amount=order_amount)

    site["_pay_upi_id"] = upi_id_val
    site["_pay_upi_name"] = upi_name_val
    site["_pay_amount"] = f"{order_amount:.2f}"

    return render_template(
        "checkout.html",
        pay_step=True,
        order=order,
        p=product_dict,
        qr=qr,
        site=site
    )

@app.route("/thank-you/<int:order_id>")
def thank_you(order_id):
    ensure_db()
    rows = db_query("SELECT * FROM orders WHERE id=?", (order_id,))
    if not rows:
        return "Order not found", 404
    order = rows[0]
    site = get_all_settings()
    return render_template("thank_you.html", order=order, site=site)

# ------------------------------------------------------------------
# ADMIN
# ------------------------------------------------------------------
@app.route(f"/{ADMIN_PANEL_PATH}", methods=["GET", "POST"])
def admin_login():
    site = get_all_settings()
    if session.get("admin"):
        return redirect(url_for("admin_dashboard"))
    if request.method == "POST":
        if request.form.get("password") == get_admin_password():
            session["admin"] = True
            return redirect(url_for("admin_dashboard"))
        flash("Wrong password", "error")
    return render_template("admin_login.html", site=site)

@app.route(f"/{ADMIN_PANEL_PATH}/logout")
def admin_logout():
    session.pop("admin", None)
    return redirect(url_for("admin_login"))

@app.route(f"/{ADMIN_PANEL_PATH}/dashboard")
@admin_required
def admin_dashboard():
    ensure_db()
    total_products = db_query("SELECT COUNT(*) AS c FROM products")[0]["c"]
    total_orders = db_query("SELECT COUNT(*) AS c FROM orders")[0]["c"]
    pending_orders = db_query("SELECT COUNT(*) AS c FROM orders WHERE status='pending'")[0]["c"]
    approved_orders = db_query("SELECT COUNT(*) AS c FROM orders WHERE status='approved'")[0]["c"]
    rejected_orders = db_query("SELECT COUNT(*) AS c FROM orders WHERE status='rejected'")[0]["c"]

    total_visitors = db_query("SELECT COUNT(DISTINCT ip) AS c FROM visitors")[0]["c"]
    total_views = db_query("SELECT COUNT(*) AS c FROM visitors")[0]["c"]

    cutoff = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    active_users = db_query(
        "SELECT COUNT(DISTINCT ip) AS c FROM visitors WHERE visited_at >= ?", (cutoff,)
    )[0]["c"]

    recent_orders = db_query(
        "SELECT o.*, p.title FROM orders o LEFT JOIN products p "
        "ON o.product_id=p.id ORDER BY o.id DESC LIMIT 10"
    )

    sales = db_query(
        "SELECT p.title, COUNT(o.id) AS cnt, COALESCE(SUM(o.amount),0) AS rev "
        "FROM products p LEFT JOIN orders o ON o.product_id=p.id AND o.status='approved' "
        "GROUP BY p.id ORDER BY cnt DESC"
    )

    site = get_all_settings()
    return render_template(
        "admin_dashboard.html",
        total_products=total_products,
        total_orders=total_orders,
        pending_orders=pending_orders,
        approved_orders=approved_orders,
        rejected_orders=rejected_orders,
        total_visitors=total_visitors,
        total_views=total_views,
        active_users=active_users,
        recent_orders=recent_orders,
        sales=sales,
        site=site
    )

@app.route(f"/{ADMIN_PANEL_PATH}/products")
@admin_required
def admin_products():
    ensure_db()
    products = db_query("SELECT * FROM products ORDER BY id DESC")
    site = get_all_settings()
    return render_template("admin_products.html", products=products, site=site)

@app.route(f"/{ADMIN_PANEL_PATH}/products/add", methods=["POST"])
@admin_required
def admin_product_add():
    ensure_db()
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    try:
        price = float(request.form.get("price", 0) or 0)
    except Exception:
        price = 0.0
    delivery_note = request.form.get("delivery_note", "").strip()
    image_url = request.form.get("image_url", "").strip()

    image_file = request.files.get("image")
    image_filename = ""
    if image_file and image_file.filename:
        image_filename = secure_filename(image_file.filename)
        image_file.save(os.path.join(UPLOAD_FOLDER, image_filename))

    db_exec(
        "INSERT INTO products(title,description,price,image,image_url,delivery_note,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (title, description, price, image_filename, image_url, delivery_note, datetime.utcnow().isoformat())
    )
    flash("Product added successfully.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/products/update/<int:pid>", methods=["POST"])
@admin_required
def admin_product_update(pid):
    ensure_db()
    rows = db_query("SELECT * FROM products WHERE id=?", (pid,))
    if not rows:
        return "Not found", 404
    p = rows[0]

    title = request.form.get("title", p["title"]).strip()
    description = request.form.get("description", p.get("description") or "").strip()
    try:
        price = float(request.form.get("price", p["price"]) or p["price"])
    except Exception:
        price = float(p["price"])
    delivery_note = request.form.get("delivery_note", p.get("delivery_note") or "").strip()
    image_url = request.form.get("image_url", p.get("image_url") or "").strip()

    image_filename = p.get("image") or ""
    image_file = request.files.get("image")
    if image_file and image_file.filename:
        image_filename = secure_filename(image_file.filename)
        image_file.save(os.path.join(UPLOAD_FOLDER, image_filename))

    db_exec(
        "UPDATE products SET title=?, description=?, price=?, image=?, image_url=?, delivery_note=? WHERE id=?",
        (title, description, price, image_filename, image_url, delivery_note, pid)
    )
    flash("Product updated.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/products/delete/<int:pid>", methods=["POST"])
@admin_required
def admin_product_delete(pid):
    ensure_db()
    db_exec("DELETE FROM products WHERE id=?", (pid,))
    flash("Product deleted.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/orders")
@admin_required
def admin_orders():
    ensure_db()
    orders = db_query(
        "SELECT o.*, p.title FROM orders o LEFT JOIN products p "
        "ON o.product_id=p.id ORDER BY o.id DESC"
    )
    site = get_all_settings()
    return render_template("admin_orders.html", orders=orders, site=site)

@app.route(f"/{ADMIN_PANEL_PATH}/orders/<int:oid>/approve", methods=["POST"])
@admin_required
def admin_order_approve(oid):
    ensure_db()
    db_exec("UPDATE orders SET status='approved', approved_at=? WHERE id=?",
            (datetime.utcnow().isoformat(), oid))
    flash("Order approved.", "success")
    return redirect(url_for("admin_orders"))

@app.route(f"/{ADMIN_PANEL_PATH}/orders/<int:oid>/reject", methods=["POST"])
@admin_required
def admin_order_reject(oid):
    ensure_db()
    db_exec("UPDATE orders SET status='rejected' WHERE id=?", (oid,))
    flash("Order rejected.", "success")
    return redirect(url_for("admin_orders"))

@app.route(f"/{ADMIN_PANEL_PATH}/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    ensure_db()
    if request.method == "POST":
        keys = [
            "site_name", "upi_id", "upi_name",
            "contact_email", "contact_phone", "contact_telegram",
            "contact_instagram", "contact_whatsapp",
            "hero_badge", "hero_title", "hero_highlight", "hero_subtitle",
            "section_title", "footer_tagline", "payment_instructions",
            "theme_primary", "theme_accent", "theme_bg1", "theme_bg2", "theme_bg3",
            "theme_card", "theme_text", "theme_muted",
            "highlight_color", "highlight_color2",
            "custom_bg_url"
        ]
        updates = {}
        for key in keys:
            if key in request.form:
                updates[key] = request.form.get(key, "").strip()

        new_pw = request.form.get("new_admin_password", "").strip()
        confirm_pw = request.form.get("confirm_admin_password", "").strip()
        if new_pw:
            if new_pw == confirm_pw:
                if len(new_pw) >= 3:
                    updates["admin_password"] = new_pw
                    flash("Admin password updated permanently.", "success")
                else:
                    flash("Password must be at least 3 characters.", "error")
            else:
                flash("New password and confirm password do not match.", "error")

        tpl_file = request.files.get("custom_template_file")
        if tpl_file and tpl_file.filename:
            fname = secure_filename(tpl_file.filename)
            if fname.lower().endswith(".html"):
                tpl_file.save(os.path.join(CUSTOM_TEMPLATE_FOLDER, fname))
                updates["custom_template"] = fname
                flash(f"Custom template '{fname}' uploaded.", "success")
            else:
                flash("Template must be .html file.", "error")

        if request.form.get("remove_custom_template") == "1":
            updates["custom_template"] = ""
            flash("Custom template removed.", "success")

        save_settings(updates)
        flash("All settings saved successfully.", "success")
        return redirect(url_for("admin_settings"))

    site = get_all_settings()
    qr = make_upi_qr(site.get("upi_id") or "nephron-here@ptyes",
                     site.get("upi_name") or "")
    return render_template("admin_settings.html", settings=site, site=site, qr=qr)

@app.route("/api/active")
@admin_required
def api_active():
    ensure_db()
    cutoff = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    rows = db_query(
        "SELECT COUNT(DISTINCT ip) AS c FROM visitors WHERE visited_at >= ?", (cutoff,)
    )
    active = rows[0]["c"] if rows else 0
    return jsonify(active=active)

# ------------------------------------------------------------------
# STARTUP
# ------------------------------------------------------------------
if __name__ == "__main__":
    ensure_db()
    app.run(debug=True, host="0.0.0.0", port=5000)
