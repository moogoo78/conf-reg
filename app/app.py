"""研討會報名網站。每屆的內容都在 conference/conference.yaml。"""
import csv
import datetime as dt
import hmac
import io
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import time
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
import antispam
from flask import (Flask, Response, abort, g, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONF_DIR = Path(os.environ.get("CONF_DIR", "/conference"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "registrations.sqlite3"
TZ = ZoneInfo("Asia/Taipei")
MAX_FILE = 10 * 1024 * 1024

PRESENTATIONS = [
    ("none", "不發表", "僅參加"),
    ("oral", "口頭發表", "15 分鐘含問答"),
    ("poster", "海報發表", "A0 直式"),
]
ABSTRACT_TYPES = {".pdf": [b"%PDF"], ".docx": [b"PK\x03\x04"]}
STUDENT_ID_TYPES = {".pdf": [b"%PDF"], ".jpg": [b"\xff\xd8\xff"], ".jpeg": [b"\xff\xd8\xff"],
                    ".png": [b"\x89PNG\r\n\x1a\n"]}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

log = logging.getLogger("registration")
logging.basicConfig(level=logging.INFO)

secret_key = os.environ.get("SECRET_KEY")
if not secret_key:
    raise RuntimeError("請在 .env 設定 SECRET_KEY（可用 python -c 'import secrets;print(secrets.token_hex(32))' 產生）")

app = Flask(__name__)
# 前面有 Caddy/Nginx 時設 TRUSTED_PROXIES=1，才會採信它轉來的真實 IP；直接對外時保持 0，避免 IP 被偽造
_proxies = int(os.environ.get("TRUSTED_PROXIES", "0"))
if _proxies:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=_proxies, x_proto=_proxies, x_host=_proxies)
app.config.update(
    SECRET_KEY=secret_key,
    MAX_CONTENT_LENGTH=2 * MAX_FILE + 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)

# ---------- 設定檔 ----------
_conf_cache = {"mtime": None, "conf": None}


def _to_date(v):
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v))


def load_conf():
    path = CONF_DIR / "conference.yaml"
    mtime = path.stat().st_mtime
    if _conf_cache["mtime"] != mtime:
        with open(path, encoding="utf-8") as f:
            c = yaml.safe_load(f)
        c["deadlines"] = {k: _to_date(v) for k, v in c["deadlines"].items()}
        _conf_cache.update(mtime=mtime, conf=c)
    return _conf_cache["conf"]


def ends(day):
    """截止日當天 23:59:59（台灣時間）之後即視為截止。"""
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), TZ)


def status(conf):
    now = dt.datetime.now(TZ)
    d = conf["deadlines"]
    return {
        "early": now < ends(d["early_bird"]),
        "abstract_open": now < ends(d["abstract"]),
        "registration_open": now < ends(d["registration"]),
    }


def fmt_date(d):
    return f"{d.year}/{d.month:02d}/{d.day:02d}"


def money(n):
    return f"NT$ {n:,}"


app.jinja_env.filters["date"] = fmt_date
app.jinja_env.filters["money"] = money


@app.context_processor
def inject():
    conf = load_conf()
    return {"conf": conf, "st": status(conf), "csrf_token": csrf_token()}


# ---------- 資料庫 ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS registrations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  reg_no TEXT UNIQUE,
  created_at TEXT NOT NULL,
  identity TEXT NOT NULL,
  name TEXT NOT NULL,
  email TEXT NOT NULL,
  org TEXT NOT NULL,
  job_title TEXT,
  phone TEXT,
  receipt_title TEXT,
  meal TEXT,
  presentation TEXT NOT NULL,
  abstract_title TEXT,
  authors TEXT,
  keywords TEXT,
  abstract_file TEXT,
  abstract_orig TEXT,
  student_file TEXT,
  student_orig TEXT,
  fee INTEGER NOT NULL,
  early_bird INTEGER NOT NULL
);
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_storage():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.executescript(antispam.SCHEMA)


init_storage()


# ---------- CSRF ----------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def check_csrf():
    sent = request.form.get("csrf", "")
    if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
        abort(400, "表單已過期，請重新整理頁面後再送出。")


# ---------- 檔案 ----------
def check_upload(storage, allowed, label, errors):
    """檢查副檔名、檔頭與大小；通過時回傳 (位元組, 副檔名, 原始檔名)。"""
    if not storage or not storage.filename:
        return None
    ext = os.path.splitext(storage.filename)[1].lower()
    if ext not in allowed:
        errors[label] = "檔案格式不符，請上傳 " + "、".join(sorted({e.lstrip('.').upper() for e in allowed})) + "。"
        return None
    data = storage.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        errors[label] = "檔案超過 10 MB。"
        return None
    if not any(data.startswith(sig) for sig in allowed[ext]):
        errors[label] = "檔案內容與副檔名不符，請確認檔案是否正確。"
        return None
    return data, ext, os.path.basename(storage.filename)[:200]


def save_upload(data, ext):
    name = secrets.token_hex(16) + ext
    (UPLOAD_DIR / name).write_bytes(data)
    return name


# ---------- 郵件 ----------
def smtp_ready():
    return bool(os.environ.get("SMTP_HOST") and os.environ.get("MAIL_FROM"))


def send_mail(to, subject, body):
    msg = EmailMessage()
    msg["From"] = os.environ["MAIL_FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT", "587"))
    user, pw = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD")
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
        if os.environ.get("SMTP_STARTTLS", "true").lower() == "true":
            server.starttls()
    with server:
        if user:
            server.login(user, pw or "")
        server.send_message(msg)


def confirmation_body(conf, r, pres_label, ident_label):
    lines = [
        f"{r['name']} 您好：",
        "",
        f"已收到您的「{conf['title']}」報名。",
        f"報名編號：{r['reg_no']}",
        f"身分：{ident_label}",
        f"發表：{pres_label}" + (f"（{r['abstract_title']}）" if r["abstract_title"] else ""),
        f"應繳金額：{money(r['fee'])}" + ("（早鳥價）" if r["early_bird"] else ""),
        "",
        "繳費方式：",
        conf.get("payment_info", "").strip(),
        "",
        f"會議日期：{conf['date_text']}　地點：{conf['venue']}",
        f"如有問題請來信 {conf['contact_email']}",
        "",
        conf["society"],
    ]
    return "\n".join(lines)


# ---------- 頁面 ----------
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/files/abstract-template")
def abstract_template():
    name = load_conf().get("abstract", {}).get("template_file") or ""
    path = (CONF_DIR / "files" / os.path.basename(name)) if name else None
    if not path or not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=path.name)


def fee_table(conf, early):
    return {f["id"]: {"label": f["label"], "price": f["early"] if early else f["regular"],
                      "student": bool(f.get("needs_student_id"))} for f in conf["fees"]}


@app.get("/captcha.png")
def captcha_image():
    ip = request.remote_addr or "?"
    conn = db()
    if antispam.over_limit(conn, ip, "captcha", antispam.CAPTCHAS_PER_10MIN, 600):
        abort(429)
    antispam.hit(conn, ip, "captcha")
    cid, png = antispam.new_captcha(conn, app.config["SECRET_KEY"])
    session["captcha_id"] = cid
    return Response(png, mimetype="image/png", headers={"Cache-Control": "no-store"})


@app.route("/register", methods=["GET", "POST"])
def register():
    conf = load_conf()
    st = status(conf)
    if not st["registration_open"]:
        return render_template("closed.html"), 410
    fees = fee_table(conf, st["early"])
    form, errors = {}, {}
    if request.method == "POST":
        check_csrf()
        ip = request.remote_addr or "?"
        conn = db()
        if antispam.over_limit(conn, ip, "post", antispam.POSTS_PER_10MIN, 600) or \
                antispam.over_limit(conn, ip, "success", antispam.SUCCESS_PER_HOUR, 3600):
            return render_template("message.html", heading="送出次數過多",
                                   text="這個網路在短時間內送出太多次報名，請稍後再試；如需協助請來信聯絡主辦單位。"), 429
        antispam.hit(conn, ip, "post")
        if request.form.get(antispam.HONEYPOT_FIELD):
            log.warning("誘餌欄位被填寫，拒絕：%s", ip)
            abort(400, "無法送出報名，請重新整理頁面後再試。")
        too_fast = time.time() - session.get("form_ts", 0) < antispam.MIN_FILL_SECONDS
        captcha_ok = antispam.check_captcha(conn, app.config["SECRET_KEY"], session.pop("captcha_id", None),
                                            request.form.get("captcha", ""))
        form = {k: (request.form.get(k) or "").strip() for k in
                ["identity", "name", "email", "org", "job_title", "phone", "receipt_title",
                 "meal", "presentation", "abstract_title", "authors", "keywords"]}
        form["consent"] = request.form.get("consent") == "yes"

        for k, label in [("name", "姓名"), ("email", "電子郵件"), ("org", "服務單位／學校")]:
            if not form[k]:
                errors[k] = f"請填寫{label}。"
        for k, v in form.items():
            if isinstance(v, str) and len(v) > (2000 if k == "authors" else 300):
                errors[k] = "內容過長。"
        if form["email"] and not EMAIL_RE.match(form["email"]):
            errors["email"] = "電子郵件格式不正確。"
        if form["identity"] not in fees:
            errors["identity"] = "請選擇身分別。"
        if form["meal"] not in conf["meals"]:
            errors["meal"] = "請選擇午餐。"
        if form["presentation"] not in {p[0] for p in PRESENTATIONS}:
            errors["presentation"] = "請選擇發表類型。"
        presenting = form["presentation"] in ("oral", "poster")
        if presenting and not st["abstract_open"]:
            errors["presentation"] = "摘要投稿已截止，目前僅能以「不發表」報名。"
        if not form["consent"]:
            errors["consent"] = "請勾選同意個人資料使用。"
        if not captcha_ok:
            errors["captcha"] = "驗證碼不正確或已過期，請輸入新的驗證碼。"
        elif too_fast:
            errors["captcha"] = "送出太快了，請確認資料後再送出一次。"

        abstract = student = None
        if presenting:
            if not form["abstract_title"]:
                errors["abstract_title"] = "請填寫摘要題目。"
            if not form["authors"]:
                errors["authors"] = "請填寫作者。"
            abstract = check_upload(request.files.get("abstract_file"), ABSTRACT_TYPES, "abstract_file", errors)
            if abstract is None and "abstract_file" not in errors:
                errors["abstract_file"] = "請上傳摘要檔案。"
        else:
            form["abstract_title"] = form["authors"] = form["keywords"] = ""
        if fees.get(form["identity"], {}).get("student"):
            student = check_upload(request.files.get("student_file"), STUDENT_ID_TYPES, "student_file", errors)
            if student is None and "student_file" not in errors:
                errors["student_file"] = "請上傳學生證。"

        if not errors:
            saved = []
            try:
                a_name = save_upload(abstract[0], abstract[1]) if abstract else None
                if a_name:
                    saved.append(a_name)
                s_name = save_upload(student[0], student[1]) if student else None
                if s_name:
                    saved.append(s_name)
                conn = db()
                with conn:
                    cur = conn.execute(
                        """INSERT INTO registrations (created_at, identity, name, email, org, job_title, phone,
                           receipt_title, meal, presentation, abstract_title, authors, keywords, abstract_file,
                           abstract_orig, student_file, student_orig, fee, early_bird)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (dt.datetime.now(TZ).isoformat(timespec="seconds"), form["identity"], form["name"],
                         form["email"], form["org"], form["job_title"], form["phone"], form["receipt_title"],
                         form["meal"], form["presentation"], form["abstract_title"], form["authors"],
                         form["keywords"], a_name, abstract[2] if abstract else None, s_name,
                         student[2] if student else None, fees[form["identity"]]["price"], int(st["early"])))
                    reg_no = f"{conf['reg_prefix']}-{cur.lastrowid:04d}"
                    conn.execute("UPDATE registrations SET reg_no=? WHERE id=?", (reg_no, cur.lastrowid))
            except Exception:
                for n in saved:
                    (UPLOAD_DIR / n).unlink(missing_ok=True)
                raise
            row = db().execute("SELECT * FROM registrations WHERE reg_no=?", (reg_no,)).fetchone()
            pres_label = dict((p[0], p[1]) for p in PRESENTATIONS)[row["presentation"]]
            mailed = False
            if smtp_ready():
                try:
                    send_mail(row["email"], f"【報名確認】{conf['title']}（{reg_no}）",
                              confirmation_body(conf, row, pres_label, fees[row["identity"]]["label"]))
                    mailed = True
                    notify = os.environ.get("ADMIN_NOTIFY_EMAIL")
                    if notify:
                        send_mail(notify, f"新報名 {reg_no}：{row['name']}（{pres_label}）",
                                  f"{row['name']} / {row['org']} / {row['email']}\n{pres_label} {row['abstract_title'] or ''}")
                except Exception:
                    log.exception("寄送確認信失敗：%s", reg_no)
            antispam.hit(db(), ip, "success")
            session["done"] = {"reg_no": reg_no, "fee": row["fee"], "mailed": mailed,
                               "presenting": presenting, "email": row["email"]}
            return redirect(url_for("done"))

    session["form_ts"] = time.time()
    if not form:
        form = {"identity": conf["fees"][0]["id"], "meal": conf["meals"][0],
                "presentation": "poster" if st["abstract_open"] else "none"}
    return render_template("register.html", form=form, errors=errors, fees=fees,
                           fees_json=json.dumps(fees, ensure_ascii=False),
                           presentations=PRESENTATIONS), (400 if errors else 200)


@app.get("/register/done")
def done():
    info = session.get("done")
    if not info:
        return redirect(url_for("register"))
    return render_template("done.html", info=info)


@app.errorhandler(RequestEntityTooLarge)
def too_large(_e):
    return render_template("message.html", heading="檔案太大",
                           text="上傳的檔案合計超過上限（每個檔案 10 MB 以內），請壓縮後再試一次。"), 413


@app.errorhandler(400)
def bad_request(e):
    return render_template("message.html", heading="無法處理這個請求", text=e.description), 400


@app.get("/healthz")
def healthz():
    return "ok"


# ---------- 管理 ----------
def require_admin():
    pw = os.environ.get("ADMIN_PASSWORD")
    if not pw:
        abort(404)
    auth = request.authorization
    if not auth or auth.username != os.environ.get("ADMIN_USER", "admin") \
            or not hmac.compare_digest(auth.password or "", pw):
        return Response("需要登入", 401, {"WWW-Authenticate": 'Basic realm="admin", charset="UTF-8"'})
    return None


@app.get("/admin")
def admin():
    if (r := require_admin()):
        return r
    rows = db().execute("SELECT * FROM registrations ORDER BY id DESC").fetchall()
    labels = {f["id"]: f["label"] for f in load_conf()["fees"]}
    pres = {p[0]: p[1] for p in PRESENTATIONS}
    counts = {"total": len(rows), "oral": sum(r["presentation"] == "oral" for r in rows),
              "poster": sum(r["presentation"] == "poster" for r in rows),
              "fee": sum(r["fee"] for r in rows)}
    return render_template("admin.html", rows=rows, labels=labels, pres=pres, counts=counts)


@app.get("/admin/export.csv")
def admin_export():
    if (r := require_admin()):
        return r
    rows = db().execute("SELECT * FROM registrations ORDER BY id").fetchall()
    labels = {f["id"]: f["label"] for f in load_conf()["fees"]}
    pres = {p[0]: p[1] for p in PRESENTATIONS}
    buf = io.StringIO()
    buf.write("﻿")  # 讓 Excel 正確顯示中文
    w = csv.writer(buf)
    w.writerow(["報名編號", "報名時間", "身分", "姓名", "電子郵件", "單位", "職稱", "手機", "收據抬頭", "午餐",
                "發表類型", "摘要題目", "作者", "關鍵字", "摘要檔名", "學生證檔名", "應繳金額", "早鳥"])
    def safe(v):
        # 避免 Excel 把報名者輸入的 =、+、-、@ 開頭內容當成公式執行
        if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
            return "'" + v
        return v

    for x in rows:
        w.writerow([safe(v) for v in [x["reg_no"], x["created_at"], labels.get(x["identity"], x["identity"]), x["name"], x["email"],
                    x["org"], x["job_title"], x["phone"], x["receipt_title"], x["meal"], pres.get(x["presentation"]),
                    x["abstract_title"], x["authors"], x["keywords"], x["abstract_orig"], x["student_orig"],
                    x["fee"], "是" if x["early_bird"] else "否"]])
    stamp = dt.datetime.now(TZ).strftime("%Y%m%d-%H%M")
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=registrations-{stamp}.csv"})


@app.get("/admin/file/<int:rid>/<kind>")
def admin_file(rid, kind):
    if (r := require_admin()):
        return r
    if kind not in ("abstract", "student"):
        abort(404)
    row = db().execute("SELECT * FROM registrations WHERE id=?", (rid,)).fetchone()
    if not row or not row[f"{kind}_file"]:
        abort(404)
    stored = UPLOAD_DIR / os.path.basename(row[f"{kind}_file"])
    ext = os.path.splitext(stored.name)[1]
    download = f"{row['reg_no']}-{'摘要' if kind == 'abstract' else '學生證'}{ext}"
    return send_file(stored, as_attachment=True, download_name=download)
