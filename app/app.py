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

STUDENT_ID_TYPES = {".pdf": [b"%PDF"], ".jpg": [b"\xff\xd8\xff"], ".jpeg": [b"\xff\xd8\xff"],
                    ".png": [b"\x89PNG\r\n\x1a\n"]}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")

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
    MAX_CONTENT_LENGTH=MAX_FILE + 1024 * 1024,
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
        "now": now,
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

CREATE TABLE IF NOT EXISTS abstracts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  abs_no TEXT UNIQUE,
  created_at TEXT NOT NULL,
  type TEXT NOT NULL,
  title TEXT NOT NULL,
  authors TEXT NOT NULL,      -- JSON：[{name, affiliation, attending}]
  body TEXT NOT NULL,
  keywords TEXT NOT NULL,     -- JSON：["...", ...]
  lang TEXT NOT NULL,         -- zh 或 en
  contact_name TEXT NOT NULL,
  contact_email TEXT NOT NULL,
  published INTEGER NOT NULL DEFAULT 0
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


def confirmation_body(conf, r, ident_label):
    lines = [
        f"{r['name']} 您好：",
        "",
        f"已收到您的「{conf['title']}」報名。",
        f"報名編號：{r['reg_no']}",
        f"身分：{ident_label}",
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


def abstract_mail_body(conf, a):
    authors = "、".join(x["name"] + ("（參加年會）" if x["attending"] else "") for x in a["authors_raw"])
    lines = [
        f"{a['contact_name']} 您好：",
        "",
        f"已收到您為「{conf['title']}」繳交的摘要。",
        f"摘要編號：{a['abs_no']}",
        f"類型：{a['type']}",
        f"標題：{a['title']}",
        f"作者：{authors}",
        "",
        "如需修改內容，請於摘要截止日前來信並註明摘要編號。",
        f"聯絡信箱：{conf['contact_email']}",
        "",
        conf["society"],
    ]
    return "\n".join(lines)


def try_mail(to, subject, body, tag):
    if not smtp_ready():
        return False
    try:
        send_mail(to, subject, body)
        return True
    except Exception:
        log.exception("寄信失敗：%s", tag)
        return False


# ---------- 摘要 ----------
def abstract_conf(conf):
    a = conf.get("abstract") or {}
    return {
        "types": a.get("types") or ["一般發表"],
        "limit_zh": int(a.get("limit_zh", 400)),
        "limit_en": int(a.get("limit_en", 300)),
        "max_keywords": int(a.get("max_keywords", 5)),
        "max_authors": int(a.get("max_authors", 20)),
        "notes": a.get("notes") or [],
        "template_file": a.get("template_file") or "",
    }


def count_abstract(text):
    """含中文字時以字計（不含空白與換行），否則以英文字數計。回傳 (數量, 'zh' 或 'en')。"""
    if CJK_RE.search(text):
        return len(re.sub(r"\s", "", text)), "zh"
    return len(text.split()), "en"


def split_affs(text):
    return [x.strip() for x in re.split(r"[;；]", text or "") if x.strip()]


def author_layout(authors):
    """把作者的單位去重並依出現順序編號，回傳 (作者列, 單位清單)。"""
    affs, rows = [], []
    for a in authors:
        nums = []
        for aff in split_affs(a["affiliation"]):
            if aff not in affs:
                affs.append(aff)
            nums.append(affs.index(aff) + 1)
        rows.append({"name": a["name"], "sup": ",".join(map(str, nums)), "attending": a["attending"]})
    return rows, affs


def abstract_view(row):
    authors = json.loads(row["authors"])
    rows, affs = author_layout(authors)
    return {"id": row["id"], "abs_no": row["abs_no"], "type": row["type"], "title": row["title"],
            "authors": rows, "authors_raw": authors, "affiliations": affs, "body": row["body"],
            "keywords": json.loads(row["keywords"]), "lang": row["lang"],
            "contact_name": row["contact_name"], "contact_email": row["contact_email"],
            "created_at": row["created_at"], "published": bool(row["published"])}


# ---------- 防灌表（報名與摘要共用） ----------
def spam_gate(prefix, ts_key):
    """回傳 (被擋下時的回應或 None, ip, 驗證碼是否正確, 是否送出太快)。"""
    ip = request.remote_addr or "?"
    conn = db()
    if antispam.over_limit(conn, ip, prefix + "post", antispam.POSTS_PER_10MIN, 600) or \
            antispam.over_limit(conn, ip, prefix + "success", antispam.SUCCESS_PER_HOUR, 3600):
        return (render_template("message.html", heading="送出次數過多",
                                text="這個網路在短時間內送出太多次，請稍後再試；如需協助請來信聯絡主辦單位。"), 429), ip, False, False
    antispam.hit(conn, ip, prefix + "post")
    if request.form.get(antispam.HONEYPOT_FIELD):
        log.warning("誘餌欄位被填寫，拒絕：%s", ip)
        abort(400, "無法送出，請重新整理頁面後再試。")
    too_fast = time.time() - session.get(ts_key, 0) < antispam.MIN_FILL_SECONDS
    captcha_ok = antispam.check_captcha(conn, app.config["SECRET_KEY"], session.pop("captcha_id", None),
                                        request.form.get("captcha", ""))
    return None, ip, captcha_ok, too_fast


def captcha_error(errors, captcha_ok, too_fast):
    if not captcha_ok:
        errors["captcha"] = "驗證碼不正確或已過期，請輸入新的驗證碼。"
    elif too_fast:
        errors["captcha"] = "送出太快了，請確認資料後再送出一次。"


# ---------- 頁面 ----------
@app.get("/")
def index():
    ac = abstract_conf(load_conf())
    return render_template("index.html", ac=ac, abstract_types=ac["types"])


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
        return render_template("closed.html", what="報名"), 410
    fees = fee_table(conf, st["early"])
    form, errors = {}, {}
    if request.method == "POST":
        check_csrf()
        blocked, ip, captcha_ok, too_fast = spam_gate("", "form_ts")
        if blocked:
            return blocked
        form = {k: (request.form.get(k) or "").strip() for k in
                ["identity", "name", "email", "org", "job_title", "phone", "receipt_title", "meal"]}
        form["consent"] = request.form.get("consent") == "yes"

        for k, label in [("name", "姓名"), ("email", "電子郵件"), ("org", "服務單位／學校")]:
            if not form[k]:
                errors[k] = f"請填寫{label}。"
        for k, v in form.items():
            if isinstance(v, str) and len(v) > 300:
                errors[k] = "內容過長。"
        if form["email"] and not EMAIL_RE.match(form["email"]):
            errors["email"] = "電子郵件格式不正確。"
        if form["identity"] not in fees:
            errors["identity"] = "請選擇身分別。"
        if form["meal"] not in conf["meals"]:
            errors["meal"] = "請選擇午餐。"
        if not form["consent"]:
            errors["consent"] = "請勾選同意個人資料使用。"
        captcha_error(errors, captcha_ok, too_fast)

        student = None
        if fees.get(form["identity"], {}).get("student"):
            student = check_upload(request.files.get("student_file"), STUDENT_ID_TYPES, "student_file", errors)
            if student is None and "student_file" not in errors:
                errors["student_file"] = "請上傳學生證。"

        if not errors:
            s_name = None
            try:
                s_name = save_upload(student[0], student[1]) if student else None
                conn = db()
                with conn:
                    # presentation 欄位保留給舊資料庫相容；摘要已改由「繳交摘要」表單處理
                    cur = conn.execute(
                        """INSERT INTO registrations (created_at, identity, name, email, org, job_title, phone,
                           receipt_title, meal, presentation, student_file, student_orig, fee, early_bird)
                           VALUES (?,?,?,?,?,?,?,?,?,'none',?,?,?,?)""",
                        (dt.datetime.now(TZ).isoformat(timespec="seconds"), form["identity"], form["name"],
                         form["email"], form["org"], form["job_title"], form["phone"], form["receipt_title"],
                         form["meal"], s_name, student[2] if student else None,
                         fees[form["identity"]]["price"], int(st["early"])))
                    reg_no = f"{conf['reg_prefix']}-{cur.lastrowid:04d}"
                    conn.execute("UPDATE registrations SET reg_no=? WHERE id=?", (reg_no, cur.lastrowid))
            except Exception:
                if s_name:
                    (UPLOAD_DIR / s_name).unlink(missing_ok=True)
                raise
            row = db().execute("SELECT * FROM registrations WHERE reg_no=?", (reg_no,)).fetchone()
            ident = fees[row["identity"]]["label"]
            mailed = try_mail(row["email"], f"【報名確認】{conf['title']}（{reg_no}）",
                              confirmation_body(conf, row, ident), reg_no)
            notify = os.environ.get("ADMIN_NOTIFY_EMAIL")
            if mailed and notify:
                try_mail(notify, f"新報名 {reg_no}：{row['name']}（{ident}）",
                         f"{row['name']} / {row['org']} / {row['email']}", reg_no)
            antispam.hit(db(), ip, "success")
            session["done"] = {"reg_no": reg_no, "fee": row["fee"], "mailed": mailed, "email": row["email"]}
            return redirect(url_for("done"))

    session["form_ts"] = time.time()
    if not form:
        form = {"identity": conf["fees"][0]["id"], "meal": conf["meals"][0]}
    return render_template("register.html", form=form, errors=errors, fees=fees,
                           fees_json=json.dumps(fees, ensure_ascii=False)), (400 if errors else 200)


@app.route("/abstract", methods=["GET", "POST"])
def submit_abstract():
    conf = load_conf()
    st = status(conf)
    ac = abstract_conf(conf)
    if not st["abstract_open"]:
        return render_template("closed.html", what="摘要繳交"), 410
    form, errors = {}, {}
    if request.method == "POST":
        check_csrf()
        blocked, ip, captcha_ok, too_fast = spam_gate("abs_", "abs_form_ts")
        if blocked:
            return blocked
        form = {k: (request.form.get(k) or "").strip() for k in
                ["type", "title", "body", "contact_name", "contact_email"]}
        form["body"] = (request.form.get("body") or "").replace("\r\n", "\n").strip()
        form["consent"] = request.form.get("consent") == "yes"
        names = request.form.getlist("author_name")
        affs = request.form.getlist("author_aff")
        attend = set(request.form.getlist("author_attend"))
        authors = []
        for i, (n, a) in enumerate(zip(names, affs)):
            n, a = n.strip(), a.strip()
            if n or a:
                authors.append({"name": n, "affiliation": a, "attending": str(i) in attend})
        form["authors"] = authors
        form["keywords"] = [k.strip() for k in request.form.getlist("keyword")][:ac["max_keywords"]]
        keywords = [k for k in form["keywords"] if k]

        if form["type"] not in ac["types"]:
            errors["type"] = "請選擇摘要類型。"
        if not form["title"]:
            errors["title"] = "請填寫標題。"
        elif len(form["title"]) > 300:
            errors["title"] = "標題過長。"
        if not authors:
            errors["authors"] = "請至少填寫一位作者。"
        elif len(authors) > ac["max_authors"]:
            errors["authors"] = f"作者最多 {ac['max_authors']} 位。"
        elif any(not a["name"] or not a["affiliation"] for a in authors):
            errors["authors"] = "每位作者都需要填寫姓名與單位。"
        elif any(len(a["name"]) > 100 or len(a["affiliation"]) > 300 for a in authors):
            errors["authors"] = "作者姓名或單位過長。"
        elif not any(a["attending"] for a in authors):
            errors["authors"] = "請勾選至少一位參加年會的作者（摘要中會在姓名下方加底線）。"
        n, lang = count_abstract(form["body"])
        if not form["body"]:
            errors["body"] = "請填寫摘要內容。"
        elif lang == "zh" and n > ac["limit_zh"]:
            errors["body"] = f"中文摘要以 {ac['limit_zh']} 字為限，目前 {n} 字。"
        elif lang == "en" and n > ac["limit_en"]:
            errors["body"] = f"英文摘要以 {ac['limit_en']} 字為限，目前 {n} 字。"
        if any(len(k) > 60 for k in keywords):
            errors["keywords"] = "每個關鍵字請在 60 字以內。"
        if not form["contact_name"]:
            errors["contact_name"] = "請填寫聯絡人姓名。"
        if not EMAIL_RE.match(form["contact_email"]):
            errors["contact_email"] = "請填寫正確的電子郵件。"
        if len(form["contact_name"]) > 100 or len(form["contact_email"]) > 200:
            errors["contact_name"] = "內容過長。"
        if not form["consent"]:
            errors["consent"] = "請勾選同意個人資料使用。"
        captcha_error(errors, captcha_ok, too_fast)

        if not errors:
            conn = db()
            with conn:
                cur = conn.execute(
                    """INSERT INTO abstracts (created_at, type, title, authors, body, keywords, lang,
                       contact_name, contact_email) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (dt.datetime.now(TZ).isoformat(timespec="seconds"), form["type"], form["title"],
                     json.dumps(authors, ensure_ascii=False), form["body"],
                     json.dumps(keywords, ensure_ascii=False), lang, form["contact_name"], form["contact_email"]))
                abs_no = f"{conf['reg_prefix']}-A{cur.lastrowid:03d}"
                conn.execute("UPDATE abstracts SET abs_no=? WHERE id=?", (abs_no, cur.lastrowid))
            a = abstract_view(db().execute("SELECT * FROM abstracts WHERE abs_no=?", (abs_no,)).fetchone())
            mailed = try_mail(a["contact_email"], f"【摘要收件】{conf['title']}（{abs_no}）",
                              abstract_mail_body(conf, a), abs_no)
            notify = os.environ.get("ADMIN_NOTIFY_EMAIL")
            if mailed and notify:
                try_mail(notify, f"新摘要 {abs_no}：{a['title']}", f"{a['type']}\n{a['contact_name']} / {a['contact_email']}", abs_no)
            antispam.hit(db(), ip, "abs_success")
            session["abs_done"] = {"abs_no": abs_no, "mailed": mailed, "email": a["contact_email"]}
            return redirect(url_for("abstract_done"))

    session["abs_form_ts"] = time.time()
    if not form:
        form = {"type": "", "authors": [], "keywords": []}
    rows = list(form["authors"])
    while len(rows) < 3:
        rows.append({"name": "", "affiliation": "", "attending": False})
    kws = list(form["keywords"]) + [""] * ac["max_keywords"]
    return render_template("abstract_form.html", form=form, errors=errors, ac=ac, author_rows=rows,
                           keyword_rows=kws[:ac["max_keywords"]]), (400 if errors else 200)


@app.get("/abstract/done")
def abstract_done():
    info = session.get("abs_done")
    if not info:
        return redirect(url_for("submit_abstract"))
    row = db().execute("SELECT * FROM abstracts WHERE abs_no=?", (info["abs_no"],)).fetchone()
    if not row:
        return redirect(url_for("submit_abstract"))
    return render_template("abstract_done.html", info=info, a=abstract_view(row))


def published_abstracts():
    conf = load_conf()
    order = {t: i for i, t in enumerate(abstract_conf(conf)["types"])}
    rows = [abstract_view(r) for r in db().execute("SELECT * FROM abstracts WHERE published=1 ORDER BY id")]
    groups = {}
    for a in sorted(rows, key=lambda a: (order.get(a["type"], 99), a["id"])):
        groups.setdefault(a["type"], []).append(a)
    return groups


@app.get("/abstracts")
def abstracts():
    return render_template("abstracts.html", groups=published_abstracts())


@app.get("/abstracts/<abs_no>")
def abstract_page(abs_no):
    row = db().execute("SELECT * FROM abstracts WHERE abs_no=? AND published=1", (abs_no,)).fetchone()
    if not row:
        abort(404)
    return render_template("abstract_page.html", a=abstract_view(row))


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
def admin_accounts():
    """主要管理帳號，加上選填的測試專用帳號（TESTER_USER／TESTER_PASSWORD，上線前從 .env 刪除即停用）。"""
    accounts = {}
    if os.environ.get("ADMIN_PASSWORD"):
        accounts[os.environ.get("ADMIN_USER", "admin")] = (os.environ["ADMIN_PASSWORD"], False)
    if os.environ.get("TESTER_PASSWORD"):
        accounts[os.environ.get("TESTER_USER", "tester")] = (os.environ["TESTER_PASSWORD"], True)
    return accounts


def require_admin():
    accounts = admin_accounts()
    if not accounts:
        abort(404)
    auth = request.authorization
    ip = request.remote_addr or "?"
    # 失敗太多次就暫停這個 IP 的登入（密碼正確也擋），避免被暴力猜密碼
    if auth and antispam.over_limit(db(), ip, "admin_fail", antispam.ADMIN_FAILS_PER_10MIN, 600):
        return Response("登入失敗次數過多，請 10 分鐘後再試。", 429, {"Retry-After": "600"})
    entry = accounts.get(auth.username) if auth else None
    if not entry or not hmac.compare_digest((auth.password or "").encode(), entry[0].encode()):
        if auth:  # 瀏覽器第一次開頁不帶帳密，不算失敗
            antispam.hit(db(), ip, "admin_fail")
            log.warning("管理頁登入失敗：%s", ip)
        return Response("需要登入", 401, {"WWW-Authenticate": 'Basic realm="admin", charset="UTF-8"'})
    g.admin_user, g.is_tester = auth.username, entry[1]
    return None


@app.get("/admin")
def admin():
    if (r := require_admin()):
        return r
    rows = db().execute("SELECT * FROM registrations ORDER BY id DESC").fetchall()
    labels = {f["id"]: f["label"] for f in load_conf()["fees"]}
    n_abs = db().execute("SELECT COUNT(*) FROM abstracts").fetchone()[0]
    counts = {"total": len(rows), "fee": sum(r["fee"] for r in rows), "abstracts": n_abs}
    return render_template("admin.html", rows=rows, labels=labels, counts=counts)


def csv_safe(v):
    # 避免 Excel 把使用者輸入的 =、+、-、@ 開頭內容當成公式執行
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def csv_response(header, rows, name):
    buf = io.StringIO()
    buf.write("\ufeff")  # 讓 Excel 正確顯示中文
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([csv_safe(v) for v in r])
    stamp = dt.datetime.now(TZ).strftime("%Y%m%d-%H%M")
    return Response(buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename={name}-{stamp}.csv"})


@app.get("/admin/export.csv")
def admin_export():
    if (r := require_admin()):
        return r
    rows = db().execute("SELECT * FROM registrations ORDER BY id").fetchall()
    labels = {f["id"]: f["label"] for f in load_conf()["fees"]}
    return csv_response(
        ["報名編號", "報名時間", "身分", "姓名", "電子郵件", "單位", "職稱", "手機", "收據抬頭", "午餐",
         "學生證檔名", "應繳金額", "早鳥"],
        [[x["reg_no"], x["created_at"], labels.get(x["identity"], x["identity"]), x["name"], x["email"],
          x["org"], x["job_title"], x["phone"], x["receipt_title"], x["meal"], x["student_orig"],
          x["fee"], "是" if x["early_bird"] else "否"] for x in rows],
        "registrations")


@app.get("/admin/abstracts")
def admin_abstracts():
    if (r := require_admin()):
        return r
    items = [abstract_view(x) for x in db().execute("SELECT * FROM abstracts ORDER BY id DESC")]
    return render_template("admin_abstracts.html", items=items,
                           published=sum(a["published"] for a in items))


@app.post("/admin/abstracts/<int:aid>/publish")
def admin_abstract_publish(aid):
    if (r := require_admin()):
        return r
    check_csrf()
    value = 1 if request.form.get("published") == "1" else 0
    with db() as conn:
        conn.execute("UPDATE abstracts SET published=? WHERE id=?", (value, aid))
    log.info("摘要 %s %s，操作者：%s", aid, "公開" if value else "取消公開", g.admin_user)
    return redirect(url_for("admin_abstracts") + f"#a{aid}")


@app.get("/admin/abstracts/<int:aid>")
def admin_abstract_view(aid):
    if (r := require_admin()):
        return r
    row = db().execute("SELECT * FROM abstracts WHERE id=?", (aid,)).fetchone()
    if not row:
        abort(404)
    return render_template("abstract_page.html", a=abstract_view(row), admin=True)


@app.get("/admin/abstracts/print")
def admin_abstracts_print():
    if (r := require_admin()):
        return r
    only = request.args.get("only") == "published"
    sql = "SELECT * FROM abstracts" + (" WHERE published=1" if only else "") + " ORDER BY id"
    order = {t: i for i, t in enumerate(abstract_conf(load_conf())["types"])}
    items = sorted((abstract_view(x) for x in db().execute(sql)), key=lambda a: (order.get(a["type"], 99), a["id"]))
    return render_template("abstracts_print.html", items=items)


@app.get("/admin/abstracts.csv")
def admin_abstracts_csv():
    if (r := require_admin()):
        return r
    rows = []
    for x in db().execute("SELECT * FROM abstracts ORDER BY id"):
        a = abstract_view(x)
        rows.append([a["abs_no"], a["created_at"], a["type"], a["title"],
                     "、".join(f"{p['name']}{p['sup']}" + ("*" if p["attending"] else "") for p in a["authors"]),
                     "；".join(f"{i}. {t}" for i, t in enumerate(a["affiliations"], 1)),
                     "、".join(a["keywords"]), a["body"], a["contact_name"], a["contact_email"],
                     "是" if a["published"] else "否"])
    return csv_response(["摘要編號", "繳交時間", "類型", "標題", "作者（*為參加年會）", "單位", "關鍵字", "摘要",
                         "聯絡人", "聯絡信箱", "已公開"], rows, "abstracts")


@app.get("/admin/file/<int:rid>/<kind>")
def admin_file(rid, kind):
    if (r := require_admin()):
        return r
    if kind != "student":
        abort(404)
    row = db().execute("SELECT * FROM registrations WHERE id=?", (rid,)).fetchone()
    if not row or not row[f"{kind}_file"]:
        abort(404)
    stored = UPLOAD_DIR / os.path.basename(row[f"{kind}_file"])
    ext = os.path.splitext(stored.name)[1]
    download = f"{row['reg_no']}-學生證{ext}"
    return send_file(stored, as_attachment=True, download_name=download)
