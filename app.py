import io, os, secrets, sqlite3, time, math
from datetime import datetime, timezone, timedelta
from functools import wraps
from flask import Flask, make_response, send_from_directory, render_template, request, session, redirect, jsonify, g, send_file, abort
from werkzeug.security import generate_password_hash, check_password_hash
from openpyxl import Workbook

BASE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(BASE, "parking.db")
TZ = timezone(timedelta(hours=5))  # Toshkent
SPOTS = 24
app = Flask(__name__)

def connect():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init():
    c = connect()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, hash TEXT, role TEXT);
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS subs(plate TEXT PRIMARY KEY, until TEXT);
    CREATE TABLE IF NOT EXISTS cars(id INTEGER PRIMARY KEY, plate TEXT, spot INTEGER, t_in REAL, t_out REAL, fee INTEGER);
    CREATE UNIQUE INDEX IF NOT EXISTS one_spot ON cars(spot) WHERE t_out IS NULL;
    CREATE UNIQUE INDEX IF NOT EXISTS one_plate ON cars(plate) WHERE t_out IS NULL;
    """)
    for k, v in {"day": 5000, "night": 3000, "free": 15, "secret": secrets.token_hex(32)}.items():
        c.execute("INSERT OR IGNORE INTO settings VALUES(?,?)", (k, str(v)))
    for name, role, env in (("admin", "admin", "ADMIN_PASSWORD"), ("qorovul", "guard", "GUARD_PASSWORD")):
        if not c.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
            pw = os.environ.get(env) or secrets.token_urlsafe(6)
            c.execute("INSERT INTO users VALUES(?,?,?)", (name, generate_password_hash(pw), role))
            print(f"YANGI FOYDALANUVCHI  login: {name}  parol: {pw}", flush=True)
    c.commit()
    app.secret_key = c.execute("SELECT v FROM settings WHERE k='secret'").fetchone()[0]
    c.close()

init()
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

def db():
    if "db" not in g:
        g.db = connect()
    return g.db

@app.teardown_appcontext
def close(_):
    if "db" in g:
        g.db.close()

def login_required(admin=False):
    def deco(f):
        @wraps(f)
        def inner(*a, **kw):
            if "role" not in session:
                return redirect("/login")
            if admin and session["role"] != "admin":
                abort(403)
            if request.method == "POST" and not request.is_json:
                abort(400)
            return f(*a, **kw)
        return inner
    return deco

def settings():
    return {k: int(v) for k, v in db().execute("SELECT k,v FROM settings WHERE k!='secret'")}

def day(t):
    return datetime.fromtimestamp(t, TZ)

def calc(plate, t_in, now, s):
    if now - t_in <= s["free"] * 60:
        return 0
    if db().execute("SELECT 1 FROM subs WHERE plate=? AND until>=?", (plate, day(now).strftime("%Y-%m-%d"))).fetchone():
        return 0
    total = 0
    for i in range(max(1, math.ceil((now - t_in) / 3600))):
        h = day(t_in + i * 3600).hour
        total += s["night"] if h >= 22 or h < 6 else s["day"]
    return total

@app.route("/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST":
        u = db().execute("SELECT * FROM users WHERE name=?", (request.form.get("name", ""),)).fetchone()
        if u and check_password_hash(u["hash"], request.form.get("password", "")):
            session["role"] = u["role"]
            return redirect("/")
        error = "Login yoki parol noto‘g‘ri."
    return render_template("login.html", error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/")
@login_required()
def home():
    return render_template("index.html", role=session["role"])

@app.route("/api/state")
@login_required()
def state():
    s, now = settings(), time.time()
    cars = [dict(r) for r in db().execute("SELECT * FROM cars WHERE t_out IS NULL")]
    for c in cars:
        c["fee"] = calc(c["plate"], c["t_in"], now, s)
    hist = [dict(r) for r in db().execute("SELECT * FROM cars WHERE t_out IS NOT NULL ORDER BY t_out DESC LIMIT 30")]
    week = []
    today = day(now).replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(6, -1, -1):
        a = today - timedelta(days=k)
        total = db().execute("SELECT COALESCE(SUM(fee),0) FROM cars WHERE t_out>=? AND t_out<?",
                             (a.timestamp(), (a + timedelta(days=1)).timestamp())).fetchone()[0]
        week.append({"label": a.strftime("%d.%m"), "sum": total})
    subs = [dict(r) for r in db().execute("SELECT * FROM subs ORDER BY until DESC")]
    return jsonify(spots=SPOTS, now=now, cars=cars, hist=hist, week=week, settings=s, subs=subs)

@app.post("/api/in")
@login_required()
def car_in():
    plate = " ".join(str(request.json.get("plate", "")).upper().split())[:12]
    if not plate:
        return jsonify(msg="Davlat raqamini yozing."), 400
    busy = {r[0] for r in db().execute("SELECT spot FROM cars WHERE t_out IS NULL")}
    spot = next((i for i in range(SPOTS) if i not in busy), None)
    if spot is None:
        return jsonify(msg="Bo‘sh joy yo‘q."), 400
    try:
        with db():
            db().execute("INSERT INTO cars(plate,spot,t_in) VALUES(?,?,?)", (plate, spot, time.time()))
    except sqlite3.IntegrityError:
        return jsonify(msg="Bu mashina allaqachon turargohda."), 400
    return jsonify(msg=f"{plate} {spot + 1}-joyga qo‘yildi.", spot=spot)

@app.post("/api/out")
@login_required()
def car_out():
    c = db().execute("SELECT * FROM cars WHERE id=? AND t_out IS NULL", (request.json.get("id"),)).fetchone()
    if not c:
        return jsonify(msg="Mashina topilmadi."), 404
    now = time.time()
    with db():
        db().execute("UPDATE cars SET t_out=?, fee=? WHERE id=?", (now, calc(c["plate"], c["t_in"], now, settings()), c["id"]))
    return jsonify(msg=f"{c['plate']} chiqarildi.", id=c["id"])

@app.post("/api/settings")
@login_required(admin=True)
def save_settings():
    try:
        values = [(str(max(0, int(request.json[k]))), k) for k in ("day", "night", "free")]
    except (KeyError, ValueError, TypeError):
        return jsonify(msg="Sonlarni to‘g‘ri kiriting."), 400
    with db():
        db().executemany("UPDATE settings SET v=? WHERE k=?", values)
    return jsonify(msg="Tarif saqlandi.")

@app.post("/api/subs")
@login_required(admin=True)
def add_sub():
    plate = " ".join(str(request.json.get("plate", "")).upper().split())[:12]
    until = str(request.json.get("until", ""))
    try:
        datetime.strptime(until, "%Y-%m-%d")
    except ValueError:
        return jsonify(msg="Sanani tanlang."), 400
    if not plate:
        return jsonify(msg="Davlat raqamini yozing."), 400
    with db():
        db().execute("INSERT OR REPLACE INTO subs VALUES(?,?)", (plate, until))
    return jsonify(msg="Abonement saqlandi.")

@app.route("/receipt/<int:car_id>")
@login_required()
def receipt(car_id):
    c = db().execute("SELECT * FROM cars WHERE id=? AND t_out IS NOT NULL", (car_id,)).fetchone()
    if not c:
        abort(404)
    f = lambda t: day(t).strftime("%d.%m.%Y %H:%M")
    return render_template("receipt.html", c=c, t_in=f(c["t_in"]), t_out=f(c["t_out"]))

@app.route("/export/<period>")
@login_required(admin=True)
def export(period):
    start = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "month":
        start = start.replace(day=1)
    wb = Workbook()
    ws = wb.active
    ws.append(["Raqam", "Joy", "Kirdi", "Chiqdi", "To‘lov"])
    total = 0
    f = lambda t: day(t).strftime("%d.%m.%Y %H:%M")
    for c in db().execute("SELECT * FROM cars WHERE t_out>=? ORDER BY t_out", (start.timestamp(),)):
        ws.append([c["plate"], c["spot"] + 1, f(c["t_in"]), f(c["t_out"]), c["fee"]])
        ws.cell(ws.max_row, 1).data_type = "s"
        total += c["fee"]
    ws.append(["Jami", None, None, None, total])
    for col in "ABCDE":
        ws.column_dimensions[col].width = 20
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"hisobot-{period}.xlsx")

STATIC = os.path.join(BASE, "static")

@app.route("/sw.js")
def sw():
    r = make_response(send_from_directory(STATIC, "sw.js", mimetype="application/javascript"))
    r.headers["Cache-Control"] = "no-cache"
    return r

@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(STATIC, "manifest.webmanifest", mimetype="application/manifest+json")

@app.route("/offline")
def offline():
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>Aloqa yo‘q</title><body style='font:18px system-ui;text-align:center;padding:20vh 20px'>"
            "<h1>Internet yo‘q</h1><p>Aloqa tiklangach, sahifani yangilang.</p>")

if __name__ == "__main__":
    app.run()
