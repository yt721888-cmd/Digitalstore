import os
import io
import base64
import sqlite3
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, g, jsonify
)
from werkzeug.utils import secure_filename
import qrcode

try:
    import libsql
except Exception:
    libsql = None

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
DB_PATH = "/tmp/store.db"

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
    "upi_name": "Digital Store",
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
    "admin_password": DEFAULT_ADMIN_PASSWORD
}

# ------------------------------------------------------------------
# DB CONNECTION (TURSO FIRST, LOCAL FALLBACK)
# ------------------------------------------------------------------
def _connect():
    if TURSO_URL and TURSO_TOKEN and libsql is not None:
        return libsql.connect(database=TURSO_URL, auth_token=TURSO_TOKEN)

    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    except Exception:
        pass
    return conn

def get_db():
    if "db" not in g:
        g.db = _connect()
    return g.db

@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass

def row_to_dict(row):
    if row is None:
        return None
    try:
        return {k: row[k] for k in row.keys()}
    except Exception:
        try:
            return dict(row)
        except Exception:
            return {}

# ------------------------------------------------------------------
# LAZY DB INITIALIZATION (fixes Render port detection)
# ------------------------------------------------------------------
_db_initialized = False

def init_db():
    conn = _connect()
    c = conn.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        price REAL NOT NULL,
        image TEXT,
        image_url TEXT,
        delivery_note TEXT,
        created_at TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        buyer_email TEXT NOT NULL,
        buyer_name TEXT,
        amount REAL NOT NULL,
        utr TEXT,
        status TEXT DEFAULT 'pending',
        created_at TEXT,
        approved_at TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS visitors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ip TEXT,
        user_agent TEXT,
        path TEXT,
        visited_at TEXT
    )""")

    try:
        c.execute("ALTER TABLE products ADD COLUMN image_url TEXT")
    except Exception:
        pass

    for k, v in DEFAULTS.items():
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)", (k, v))

    row = c.execute("SELECT COUNT(*) FROM products").fetchone()
    count = row[0] if row else 0
    if count == 0:
        c.execute(
            "INSERT INTO products(title,description,price,image,delivery_note,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                "Reel Bundle Pack",
                "50+ trending reel templates + editing presets. Instant delivery after payment approval.",
                199.0, "", "Download link will be emailed after approval.",
                datetime.utcnow().isoformat()
            )
        )

    conn.commit()
    try:
        conn.close()
    except Exception:
        pass

def ensure_db():
    global _db_initialized
    if not _db_initialized:
        try:
            init_db()
        except Exception as e:
            print("init_db error:", e)
        _db_initialized = True

def get_all_settings():
    ensure_db()
    conn = _connect()
    data = {}
    try:
        cur = conn.execute("SELECT key,value FROM settings")
        for r in cur.fetchall():
            try:
                data[r[0]] = r[1] if r[1] is not None else ""
            except Exception:
                pass
    except Exception:
        data = {}
    finally:
        try:
            conn.close()
        except Exception:
            pass

    for k, v in DEFAULTS.items():
        if k not in data or data[k] is None:
            data[k] = v
    return data

def save_settings(updates):
    ensure_db()
    conn = _connect()
    try:
        for key, value in updates.items():
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value if value is not None else ""))
            )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass

def get_admin_password():
    data = get_all_settings()
    pw = (data.get("admin_password") or "").strip()
    return pw if pw else DEFAULT_ADMIN_PASSWORD

# ------------------------------------------------------------------
# QR GENERATOR
# ------------------------------------------------------------------
def make_upi_qr(upi_id, name="", amount=None):
    try:
        upi_id = (upi_id or "nephron-here@ptyes").strip()
        params = f"pa={upi_id}"
        if name:
            params += f"&pn={name.replace(' ', '%20')}"
        if amount is not None:
            params += f"&am={amount}"
        params += "&cu=INR"
        upi_uri = f"upi://pay?{params}"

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
# HEALTH CHECK (for Render)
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
        conn = _connect()
        conn.execute(
            "INSERT INTO visitors(ip,user_agent,path,visited_at) VALUES(?,?,?,?)",
            (
                request.remote_addr or "",
                (request.headers.get("User-Agent", "") or "")[:300],
                request.path,
                datetime.utcnow().isoformat()
            )
        )
        conn.commit()
        conn.close()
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
    conn = _connect()
    rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    conn.close()
    products = [row_to_dict(r) for r in rows]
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
    conn = _connect()
    row = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    conn.close()
    if not row:
        return "Product not found", 404
    p = row_to_dict(row)
    site = get_all_settings()
    return render_template("product.html", p=p, site=site)

@app.route("/checkout/<int:pid>", methods=["GET", "POST"])
def checkout(pid):
    ensure_db()
    conn = _connect()
    row = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not row:
        conn.close()
        return "Product not found", 404
    p = row_to_dict(row)
    site = get_all_settings()

    if request.method == "POST":
        email = request.form.get("email", "").strip()
        name = request.form.get("name", "").strip()
        if not email or "@" not in email:
            conn.close()
            flash("Please enter a valid email address.", "error")
            return redirect(url_for("checkout", pid=pid))

        try:
            cur = conn.execute(
                "INSERT INTO orders(product_id,buyer_email,buyer_name,amount,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (pid, email, name, float(p["price"]), "pending", datetime.utcnow().isoformat())
            )
            conn.commit()
            order_id = cur.lastrowid
            if not order_id:
                r2 = conn.execute("SELECT last_insert_rowid()").fetchone()
                order_id = r2[0] if r2 else None
            conn.close()
            return redirect(url_for("pay", order_id=order_id))
        except Exception as e:
            print("Checkout error:", e)
            try:
                conn.rollback()
            except Exception:
                pass
            conn.close()
            flash("Could not create order. Try again.", "error")
            return redirect(url_for("checkout", pid=pid))

    conn.close()
    return render_template("checkout.html", pay_step=False, p=p, site=site)

@app.route("/pay/<int:order_id>", methods=["GET", "POST"])
def pay(order_id):
    ensure_db()
    conn = _connect()
    order_row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order_row:
        conn.close()
        return "Order not found", 404
    order = row_to_dict(order_row)

    prod_row = conn.execute("SELECT * FROM products WHERE id=?", (order["product_id"],)).fetchone()
    if not prod_row:
        conn.close()
        return "Product not found", 404
    product_dict = row_to_dict(prod_row)
    site = get_all_settings()

    if request.method == "POST":
        utr = request.form.get("utr", "").strip()
        if len(utr) < 6:
            conn.close()
            flash("Please enter a valid UTR.", "error")
            return redirect(url_for("pay", order_id=order_id))
        conn.execute("UPDATE orders SET utr=? WHERE id=?", (utr, order_id))
        conn.commit()
        conn.close()
        return redirect(url_for("thank_you", order_id=order_id))

    upi_id_val = site.get("upi_id") or "nephron-here@ptyes"
    upi_name_val = site.get("upi_name") or "Digital Store"
    qr = make_upi_qr(upi_id_val, upi_name_val, amount=order["amount"])
    conn.close()

    site["_pay_upi_id"] = upi_id_val
    site["_pay_upi_name"] = upi_name_val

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
    conn = _connect()
    row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    conn.close()
    if not row:
        return "Order not found", 404
    order = row_to_dict(row)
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
    conn = _connect()
    total_products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    total_orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    pending_orders = conn.execute("SELECT COUNT(*) FROM orders WHERE status='pending'").fetchone()[0]
    approved_orders = conn.execute("SELECT COUNT(*) FROM orders WHERE status='approved'").fetchone()[0]
    rejected_orders = conn.execute("SELECT COUNT(*) FROM orders WHERE status='rejected'").fetchone()[0]

    total_visitors = conn.execute("SELECT COUNT(DISTINCT ip) FROM visitors").fetchone()[0]
    total_views = conn.execute("SELECT COUNT(*) FROM visitors").fetchone()[0]

    cutoff = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    active_users = conn.execute(
        "SELECT COUNT(DISTINCT ip) FROM visitors WHERE visited_at >= ?", (cutoff,)
    ).fetchone()[0]

    recent_rows = conn.execute(
        "SELECT o.*, p.title FROM orders o LEFT JOIN products p "
        "ON o.product_id=p.id ORDER BY o.id DESC LIMIT 10"
    ).fetchall()

    sales_rows = conn.execute(
        "SELECT p.title, COUNT(o.id) cnt, COALESCE(SUM(o.amount),0) rev "
        "FROM products p LEFT JOIN orders o ON o.product_id=p.id AND o.status='approved' "
        "GROUP BY p.id ORDER BY cnt DESC"
    ).fetchall()
    conn.close()

    recent_orders = [row_to_dict(r) for r in recent_rows]
    sales = [row_to_dict(r) for r in sales_rows]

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
    conn = _connect()
    rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    conn.close()
    products = [row_to_dict(r) for r in rows]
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

    conn = _connect()
    conn.execute(
        "INSERT INTO products(title,description,price,image,image_url,delivery_note,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (title, description, price, image_filename, image_url, delivery_note, datetime.utcnow().isoformat())
    )
    conn.commit()
    conn.close()
    flash("Product added successfully.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/products/update/<int:pid>", methods=["POST"])
@admin_required
def admin_product_update(pid):
    ensure_db()
    conn = _connect()
    row = conn.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not row:
        conn.close()
        return "Not found", 404
    p = row_to_dict(row)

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

    conn.execute(
        "UPDATE products SET title=?, description=?, price=?, image=?, image_url=?, delivery_note=? WHERE id=?",
        (title, description, price, image_filename, image_url, delivery_note, pid)
    )
    conn.commit()
    conn.close()
    flash("Product updated.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/products/delete/<int:pid>", methods=["POST"])
@admin_required
def admin_product_delete(pid):
    ensure_db()
    conn = _connect()
    conn.execute("DELETE FROM products WHERE id=?", (pid,))
    conn.commit()
    conn.close()
    flash("Product deleted.", "success")
    return redirect(url_for("admin_products"))

@app.route(f"/{ADMIN_PANEL_PATH}/orders")
@admin_required
def admin_orders():
    ensure_db()
    conn = _connect()
    rows = conn.execute(
        "SELECT o.*, p.title FROM orders o LEFT JOIN products p "
        "ON o.product_id=p.id ORDER BY o.id DESC"
    ).fetchall()
    conn.close()
    orders = [row_to_dict(r) for r in rows]
    site = get_all_settings()
    return render_template("admin_orders.html", orders=orders, site=site)

@app.route(f"/{ADMIN_PANEL_PATH}/orders/<int:oid>/approve", methods=["POST"])
@admin_required
def admin_order_approve(oid):
    ensure_db()
    conn = _connect()
    conn.execute("UPDATE orders SET status='approved', approved_at=? WHERE id=?",
                 (datetime.utcnow().isoformat(), oid))
    conn.commit()
    conn.close()
    flash("Order approved.", "success")
    return redirect(url_for("admin_orders"))

@app.route(f"/{ADMIN_PANEL_PATH}/orders/<int:oid>/reject", methods=["POST"])
@admin_required
def admin_order_reject(oid):
    ensure_db()
    conn = _connect()
    conn.execute("UPDATE orders SET status='rejected' WHERE id=?", (oid,))
    conn.commit()
    conn.close()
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
                     site.get("upi_name") or "Digital Store")
    return render_template("admin_settings.html", settings=site, site=site, qr=qr)

@app.route("/api/active")
@admin_required
def api_active():
    ensure_db()
    cutoff = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
    conn = _connect()
    active = conn.execute(
        "SELECT COUNT(DISTINCT ip) FROM visitors WHERE visited_at >= ?", (cutoff,)
    ).fetchone()[0]
    conn.close()
    return jsonify(active=active)

# ------------------------------------------------------------------
# NO TOP-LEVEL init_db() HERE — Gunicorn binds port immediately!
# ------------------------------------------------------------------
if __name__ == "__main__":
    ensure_db()
    app.run(debug=True, host="0.0.0.0", port=5000)
