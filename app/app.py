"""研討會報名網站。每屆的內容都在 conference/conference.yaml。"""
import csv
import datetime as dt
import fcntl
import hashlib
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
import unicodedata
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import markdown
import yaml
import antispam
from flask import (Flask, Response, abort, g, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)
from markupsafe import Markup, escape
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
# 入會申請書可能是填好的 Word 檔
FORM_TYPES = {**STUDENT_ID_TYPES, ".doc": [b"\xd0\xcf\x11\xe0"], ".docx": [b"PK\x03\x04"]}
# 報名與會費表單的上傳欄位：{欄位名稱: (名稱, 可接受的格式)}，資料庫另有對應的 *_orig 欄位存原始檔名
UPLOADS = {
    "student_file": ("學生證正面", STUDENT_ID_TYPES),
    "student_back_file": ("學生證反面", STUDENT_ID_TYPES),
    "application_file": ("入會申請書", FORM_TYPES),
    "proxy_file": ("代理出席委託書", STUDENT_ID_TYPES),
}
MEDIA_TYPES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
# 全形字：中文字、注音、假名與全形標點（含破折號、刪節號）。abstract.js 有相同的規則，要一起改
FULLWIDTH_RE = re.compile(r"[\u2014\u2026\u3001-\u30ff\u3100-\u312f\u3400-\u9fff\uf900-\ufaff"
                          r"\ufe30-\ufe4f\uff01-\uff60\uffe0-\uffe6\U00020000-\U0003ffff]")
# 摘要的斜體標記 *學名*：同一行內成對，星號緊貼文字、開頭不是標點，且含有字母（含中文字）。
# 因此「p < 0.05*」「2*3*4」「**」都照原樣顯示。abstract.js 有相同的規則，要一起改
ITALIC_RE = re.compile(r"(?<!\*)\*(?![\s,.;:!?、，。；：！？)）\]」』])(?=[^*\n]*[^\W\d_])([^*\n]*[^*\s])\*(?!\*)")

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
    MAX_CONTENT_LENGTH=len(UPLOADS) * MAX_FILE + 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)

# CSS、JS 網址後面的版本號（內容雜湊）。內容改了網址就不同，瀏覽器與 Cloudflare 不會沿用舊檔。
# 這些檔案包在映像檔裡，執行中不會變，啟動時算一次即可
STATIC_VERSIONS = {p.relative_to(app.static_folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()[:10]
                   for p in Path(app.static_folder).rglob("*") if p.is_file()}


@app.url_defaults
def static_version(endpoint, values):
    if endpoint == "static" and values.get("filename") in STATIC_VERSIONS:
        values.setdefault("v", STATIC_VERSIONS[values["filename"]])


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


def render_md(path):
    """把主辦單位寫在 conference/ 的 Markdown 轉成 HTML（內容由主辦單位提供，視為可信）。"""
    if not path.is_file():
        return ""
    return Markup(markdown.markdown(path.read_text(encoding="utf-8"), extensions=["nl2br", "sane_lists"]))


def ends(day):
    """截止日當天 23:59:59（台灣時間）之後即視為截止。"""
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0), TZ)


def status(conf):
    now = dt.datetime.now(TZ)
    d = conf["deadlines"]
    return {
        "abstract_open": now < ends(d["abstract"]),
        "now": now,
        "registration_open": now < ends(d["registration"]),
    }


def fmt_date(d):
    return f"{d.year}/{d.month:02d}/{d.day:02d}"


def fmt_deadline(d):
    return f"{fmt_date(d)}（{'一二三四五六日'[d.weekday()]}）23:59"


def money(n):
    return f"NT$ {n:,}"


def bold(text):
    """設定檔文字中的 **粗體** 轉成 <strong>，其餘照常跳脫。"""
    return Markup(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", str(escape(text))))


def italic(text):
    """摘要文字中的 *學名* 轉成斜體，其餘照常跳脫。"""
    parts = ITALIC_RE.split(text)   # 奇數項是斜體字。先切開再跳脫，&amp; 等才不會影響判斷
    return Markup("").join(Markup("<i>{}</i>").format(p) if i % 2 else p for i, p in enumerate(parts))


def plain(text):
    """去掉斜體標記，用在信件、網頁標題與搜尋等只能是純文字的地方。"""
    return ITALIC_RE.sub(r"\1", text)


app.jinja_env.filters["bold"] = bold
app.jinja_env.filters["italic"] = italic
app.jinja_env.filters["plain"] = plain
app.jinja_env.filters["date"] = fmt_date
app.jinja_env.filters["deadline"] = fmt_deadline
app.jinja_env.filters["money"] = money


@app.context_processor
def inject():
    conf = load_conf()
    # 還沒有任何公開的摘要時，選單與頁尾不顯示「摘要」連結
    has_abstracts = db().execute("SELECT 1 FROM abstracts WHERE published=1 LIMIT 1").fetchone() is not None
    return {"conf": conf, "st": status(conf), "csrf_token": csrf_token(), "has_abstracts": has_abstracts}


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

-- 會員名冊：由管理頁匯入 CSV，每次匯入整份取代
CREATE TABLE IF NOT EXISTS members (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  name_key TEXT NOT NULL,     -- 正規化後的姓名，查詢用
  status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS members_name_key ON members (name_key);
"""

# 後來新增的欄位；啟動時自動補到舊資料庫
NEW_COLUMNS = {
    "registrations": {
        "member_status": "TEXT",
        "fee_items": "TEXT",            # JSON：[["常年會費", 1000], ...]，保留報名當下的明細
        "student_back_file": "TEXT",
        "student_back_orig": "TEXT",
        "pay_status": "TEXT NOT NULL DEFAULT 'registered'",
        "paid_at": "TEXT",
        "pay_last5": "TEXT",
        "pay_amount": "INTEGER",
        "reported_at": "TEXT",
        "confirmed_at": "TEXT",
        "confirmed_by": "TEXT",
        "kind": "TEXT NOT NULL DEFAULT 'conference'",   # conference 報名年會；dues 只繳會費
        "address": "TEXT",
        "lodging": "TEXT",              # JSON：{"3/5（五）": "單床房"}，沒有需求的日期不列
        "application_file": "TEXT",
        "application_orig": "TEXT",
        "proxy_name": "TEXT",
        "proxy_file": "TEXT",
        "proxy_orig": "TEXT",
        "lookup_code": "TEXT",          # 查詢碼：隨機產生，與姓名一起用來查詢
    },
    "abstracts": {
        "auth_license": "INTEGER NOT NULL DEFAULT 0",
        "auth_original": "INTEGER NOT NULL DEFAULT 0",
        "approved_at": "TEXT",
        "approved_by": "TEXT",
        "approve_mailed_at": "TEXT",
        "lookup_code": "TEXT",          # 摘要查詢碼：與摘要編號一起用來修改摘要
        "updated_at": "TEXT",           # 投稿者最後一次修改的時間
        "revision_note": "TEXT",        # 最近一次寄給聯絡人的修改意見
        "revision_sent_at": "TEXT",
        "revision_by": "TEXT",
    },
}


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


CODE_CHARS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"     # 去掉容易混淆的 0、O、1、I、L


def new_lookup_code():
    return "-".join("".join(secrets.choice(CODE_CHARS) for _ in range(4)) for _ in range(2))


def clean_code(text):
    """整理使用者輸入的查詢碼：空白、連字號、大小寫與全形都不影響。"""
    code = re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", text).upper())
    return f"{code[:4]}-{code[4:]}"


def next_no(conn, table, col, prefix, width):
    """同一前綴的下一個編號。要在寫入交易內呼叫，才不會與別人同時取到同一號。"""
    pat = re.compile(re.escape(prefix) + r"([0-9]+)")
    used = [int(m[1]) for (v,) in conn.execute(f"SELECT {col} FROM {table}") if v and (m := pat.fullmatch(v))]
    return f"{prefix}{max(used, default=0) + 1:0{width}d}"


def init_storage():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col in have:
                    continue
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                except sqlite3.OperationalError as e:
                    # 多個 gunicorn worker 同時啟動時，可能已由另一個補上
                    if "duplicate column" not in str(e):
                        raise
        # 「榮譽」已改稱「名譽會員」
        conn.execute("UPDATE members SET status='名譽會員' WHERE status='榮譽'")
        conn.execute("UPDATE registrations SET member_status='名譽會員' WHERE member_status='榮譽'")
        # 舊資料補上查詢碼
        for table in ("registrations", "abstracts"):
            for (rid,) in conn.execute(f"SELECT id FROM {table} WHERE lookup_code IS NULL").fetchall():
                conn.execute(f"UPDATE {table} SET lookup_code=? WHERE id=? AND lookup_code IS NULL", (new_lookup_code(), rid))
            conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_lookup_code ON {table} (lookup_code)")
        conn.executescript(antispam.SCHEMA)


# 多個 gunicorn worker 會同時啟動，用檔案鎖輪流初始化，避免 database is locked
DATA_DIR.mkdir(parents=True, exist_ok=True)
with open(DATA_DIR / ".init.lock", "w") as _lock:
    fcntl.flock(_lock, fcntl.LOCK_EX)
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


def payment_text(conf):
    b = conf.get("bank") or {}
    lines = [f"{label}：{b[k]}" for k, label in [("name", "銀行"), ("account", "帳號"), ("holder", "戶名")] if b.get(k)]
    return "\n".join(lines + [conf.get("payment_info", "").strip()]).strip()


def confirmation_body(conf, r, ident_label, lookup_url):
    """確認信：列出表單填寫的所有資料與查詢碼。"""
    dues = r["kind"] == "dues"
    items = "、".join(f"{n} {money(v)}" for n, v in json.loads(r["fee_items"]))
    data = [("姓名", r["name"]), ("電子郵件", r["email"]), ("手機", r["phone"]), ("服務單位／學校", r["org"]),
            ("職稱／年級", r["job_title"]), *([("通訊地址", r["address"])] if dues else []),
            ("收據抬頭", r["receipt_title"]), ("會員狀態", r["member_status"]), ("身分別", ident_label)]
    if dues:
        data.append(("指定出席會員代理", r["proxy_name"]))
    else:
        rooms = json.loads(r["lodging"] or "{}")
        data += [("午餐", r["meal"]), *((f"住宿 {n}", rooms.get(n, "無住宿需求")) for n in lodging_conf(conf)["nights"])]
    data += [(label, r[k.replace("_file", "_orig")]) for k, (label, _) in UPLOADS.items() if r[k]]
    what = "回報繳費資訊" if dues else "查詢報名狀態、回報繳費資訊"
    return "\n".join([
        f"{r['name']} 您好：",
        "",
        "已收到您的會費繳納資料。" if dues else f"已收到您的「{conf['title']}」報名。",
        "",
        f"查詢碼：{r['lookup_code']}",
        f"{'會費編號' if dues else '報名編號'}：{r['reg_no']}",
        f"請保留查詢碼，後續可用「姓名」與「查詢碼」{what}：",
        lookup_url,
        "",
        "【填寫資料】",
        *(f"{label}：{v or '（未填）'}" for label, v in data),
        "",
        "【繳費】",
        f"應繳金額：{money(r['fee'])}（{items}）",
        f"狀態：{pay_label(r)}",
        payment_text(conf),
        "",
        *([] if dues else [f"會議日期：{conf['date_text']}　地點：{conf['venue']}"]),
        f"如有問題請來信 {conf['contact_email']}",
        "",
        conf["society"],
    ])


def abstract_mail_body(conf, a, edited=False):
    authors = "、".join(x["name"] + ("（報告人）" if x["attending"] else "") for x in a["authors_raw"])
    lines = [
        f"{a['contact_name']} 您好：",
        "",
        f"您為「{conf['title']}」繳交的摘要已更新。" if edited else f"已收到您為「{conf['title']}」繳交的摘要。",
        "",
        f"摘要編號：{a['abs_no']}",
        f"摘要查詢碼：{a['lookup_code']}",
        "",
        "【摘要內容】",
        f"類型：{a['type']}",
        f"標題：{plain(a['title'])}",
        f"作者：{authors}",
        "單位：" + "；".join(a["affiliations"]),
        f"關鍵字：{'、'.join(map(plain, a['keywords'])) or '（未填）'}",
        "",
        plain(a["body"]),
        "",
        *edit_hint(conf, a),
        f"如有問題請來信 {conf['contact_email']}",
        "",
        conf["society"],
    ]
    return "\n".join(lines)


def edit_hint(conf, a):
    """信件中說明如何修改摘要。"""
    if not status(conf)["abstract_open"]:
        return ["線上修改已截止。"]
    if a["locked"]:
        return ["這篇摘要已通過審查或已公開，目前無法線上修改；如需更正請來信。"]
    return ["如需修改摘要，請用摘要編號與摘要查詢碼在下列網頁查詢後修改：",
            url_for("abstract_lookup", _external=True),
            f"修改截止：{fmt_deadline(conf['deadlines']['abstract'])}，截止後不接受內容更正。"]


def revision_mail_body(conf, a, note):
    return "\n".join([
        f"{a['contact_name']} 您好：",
        "",
        f"您為「{conf['title']}」繳交的摘要經審查後，有以下修改意見：",
        "",
        note,
        "",
        f"摘要編號：{a['abs_no']}",
        f"摘要查詢碼：{a['lookup_code']}",
        f"標題：{plain(a['title'])}",
        "",
        *edit_hint(conf, a),
        f"如有問題請來信 {conf['contact_email']}",
        "",
        conf["society"],
    ])


def approval_mail_body(conf, a):
    return "\n".join([
        f"{a['contact_name']} 您好：",
        "",
        f"您為「{conf['title']}」繳交的摘要已通過審查。",
        f"摘要編號：{a['abs_no']}",
        f"類型：{a['type']}",
        f"標題：{plain(a['title'])}",
        "",
        f"會議日期：{conf['date_text']}　地點：{conf['venue']}",
        f"如有問題請來信 {conf['contact_email']}",
        "",
        conf["society"],
    ])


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
        "numbering": a.get("numbering") or {},
        "limit_zh": int(a.get("limit_zh", 400)),
        "limit_en": int(a.get("limit_en", 300)),
        "title_limit_zh": int(a.get("title_limit_zh", 50)),
        "title_limit_en": int(a.get("title_limit_en", 25)),
        "max_keywords": int(a.get("max_keywords", 5)),
        "max_authors": int(a.get("max_authors", 20)),
        "notes": a.get("notes") or [],
        "template_file": a.get("template_file") or "",
    }


def abstract_no(conn, conf, type_):
    """依類型編號：設定檔 numbering 寫的是第一號（例如 P01），由此得知前綴與位數；沒列的類型用 A001。"""
    m = re.fullmatch(r"([A-Z]+)([0-9]+)", str(abstract_conf(conf)["numbering"].get(type_, ""))) or ("", "A", "001")
    return next_no(conn, "abstracts", "abs_no", f"{conf['reg_prefix']}-{m[1]}", len(m[2]))


def sort_abstracts(items):
    """依設定檔的類型順序排列，同類型依繳交先後（也就是編號順序）。"""
    order = {t: i for i, t in enumerate(abstract_conf(load_conf())["types"])}
    return sorted(items, key=lambda a: (order.get(a["type"], 99), a["id"]))


def count_abstract(text):
    """含中文字時計全形字與全形標點，夾雜的英文單字各算 1 字；否則以英文字數計。回傳 (數量, 'zh' 或 'en')。"""
    if CJK_RE.search(text):
        words = [w for w in FULLWIDTH_RE.sub(" ", text).split() if any(ch.isalnum() for ch in w)]
        return len(FULLWIDTH_RE.findall(text)) + len(words), "zh"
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
            "created_at": row["created_at"], "published": bool(row["published"]),
            "authorized": bool(row["auth_license"] and row["auth_original"]),
            # 審查通過或公開後，投稿者不能再修改；管理員取消後才恢復
            "locked": bool(row["approved_at"] or row["published"]),
            "approved_at": row["approved_at"], "approve_mailed_at": row["approve_mailed_at"],
            "lookup_code": row["lookup_code"], "updated_at": row["updated_at"],
            # 審查通過後又改過內容（鎖定規則上線前的資料才會有），提醒管理者重看
            "changed": bool(row["approved_at"] and row["updated_at"] and row["updated_at"] > row["approved_at"]),
            "revision_note": row["revision_note"], "revision_sent_at": row["revision_sent_at"]}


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
    return render_template("index.html", ac=ac, abstract_types=ac["types"],
                           transport=render_md(CONF_DIR / "transport.md"))


@app.get("/media/<name>")
def media(name):
    if os.path.splitext(name)[1].lower() not in MEDIA_TYPES:
        abort(404)
    return send_from_directory(CONF_DIR / "files", name, max_age=3600)


@app.get("/pages/<slug>")
def page(slug):
    if not re.fullmatch(r"[a-z0-9-]+", slug):
        abort(404)
    path = CONF_DIR / "pages" / f"{slug}.md"
    if not path.is_file():
        abort(404)
    title = path.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
    return render_template("page.html", title=title, content=render_md(path))


@app.get("/files/abstract-template")
def abstract_template():
    name = load_conf().get("abstract", {}).get("template_file") or ""
    path = (CONF_DIR / "files" / os.path.basename(name)) if name else None
    if not path or not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=path.name)


def fee_table(conf):
    return {f["id"]: {"label": f["label"], "price": sum(v for _, v in f["items"]), "items": f["items"],
                      "member": bool(f.get("member")),
                      "student": bool(f.get("needs_student_id"))} for f in conf["fees"]}


# 改為四種身分之前的報名資料，管理頁仍要能顯示
OLD_IDENTITIES = {"member": "會員", "non_member": "非會員", "student": "學生"}


def identity_labels(conf):
    return {**OLD_IDENTITIES, **{f["id"]: f["label"] for f in conf["fees"]}}


# ---------- 會員狀態 ----------
# 同名多筆時，取排在前面的狀態
MEMBER_STATUSES = ["有效", "名譽會員", "無效", "已退會"]
STATUS_ALIASES = {"榮譽": "名譽會員", "榮譽會員": "名譽會員", "名譽": "名譽會員"}    # 匯入名冊時自動改成正式用詞
MEMBER_PRICE = {"有效", "名譽會員", "無效"}    # 適用會員價
STATUS_NOTES = {
    "無效": "（因前一年未繳會費故為無效會員狀態；連續二年未繳納會費者，視為自動退會）",
    "已退會": "（連續二年未繳納會費者，視為自動退會）",
}
NOT_FOUND = "查無資料"
NO_ROSTER = "未查詢（名冊未匯入）"


def name_key(name):
    """比對用的姓名：全形轉半形、去空白、不分大小寫。"""
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", name or "")).casefold()


def member_status(conn, name):
    if not conn.execute("SELECT 1 FROM members LIMIT 1").fetchone():
        return NO_ROSTER
    found = {r[0] for r in conn.execute("SELECT status FROM members WHERE name_key=?", (name_key(name),))}
    return next((s for s in MEMBER_STATUSES if s in found), NOT_FOUND)


def allowed_identities(fees, mstatus):
    """依會員狀態可選的身分別；名冊尚未匯入時不限制。"""
    if mstatus == NO_ROSTER:
        return list(fees)
    return [k for k, f in fees.items() if f["member"] == (mstatus in MEMBER_PRICE)]


def registered_names(conn, kind=None):
    """已送出資料的姓名（比對用）；kind 可只取報名年會或只繳會費者。"""
    sql, args = ("SELECT name FROM registrations WHERE kind=?", (kind,)) if kind else ("SELECT name FROM registrations", ())
    return {name_key(r[0]) for r in conn.execute(sql, args)}


def member_info(conn, name):
    """報名表姓名欄下方要顯示的資訊。"""
    s = member_status(conn, name)
    return {"status": s, "note": STATUS_NOTES.get(s, ""), "needs_application": s == NOT_FOUND,
            "duplicate": name_key(name) in registered_names(conn)}


@app.post("/member-status")
def member_status_lookup():
    check_csrf()
    name = (request.form.get("name") or "").strip()
    if not name or len(name) > 300:
        return {"error": "請先填寫姓名。"}, 400
    ip, conn = request.remote_addr or "?", db()
    if antispam.over_limit(conn, ip, "member", antispam.MEMBER_LOOKUPS_PER_10MIN, 600):
        return {"error": "查詢次數過多，請稍後再試。"}, 429
    antispam.hit(conn, ip, "member")
    info = member_info(conn, name)
    return {**info, "allowed": allowed_identities(fee_table(load_conf()), info["status"])}


# ---------- 報名狀態與繳費回報 ----------
PAY_STATUS = {
    "registered": "已報名，待繳費",
    "reported": "已回報繳費，待確認",
    "confirmed": "確認已繳費，報名成功",
}
DUES_STATUS = {
    "registered": "已送出，待繳費",
    "reported": "已回報繳費，待確認",
    "confirmed": "確認已繳費",
}


def pay_label(r):
    return (DUES_STATUS if r["kind"] == "dues" else PAY_STATUS)[r["pay_status"]]


def lodging_text(row):
    return "；".join(f"{n} {v}" for n, v in json.loads(row["lodging"] or "{}").items())


app.jinja_env.globals.update(PAY_STATUS=PAY_STATUS, pay_label=pay_label, lodging_text=lodging_text)


@app.template_filter("fee_items")
def fee_items(row):
    return json.loads(row["fee_items"]) if row["fee_items"] else []


@app.route("/registration/lookup", methods=["GET", "POST"])
def lookup():
    form, error = {}, None
    if request.method == "POST":
        check_csrf()
        ip, conn = request.remote_addr or "?", db()
        if antispam.over_limit(conn, ip, "lookup_fail", antispam.LOOKUP_FAILS_PER_10MIN, 600):
            return render_template("message.html", heading="查詢次數過多",
                                   text="這個網路在短時間內查詢失敗太多次，請稍後再試。"), 429
        form = {k: (request.form.get(k) or "").strip() for k in ["code", "name"]}
        code = clean_code(form["code"])
        row = conn.execute("SELECT * FROM registrations WHERE lookup_code=?", (code,)).fetchone()
        if row and name_key(row["name"]) == name_key(form["name"]):
            session["view_reg"] = row["reg_no"]
            return redirect(url_for("registration"))
        antispam.hit(conn, ip, "lookup_fail")
        error = "找不到符合的資料，請確認姓名與查詢碼。"
        if code.replace("-", "").startswith(re.sub(r"[^0-9A-Z]", "", load_conf()["reg_prefix"].upper())):
            error = "您輸入的是編號，請改填查詢碼（例如 AB2C-D3EF）。查詢碼在確認信裡，也可以在下方申請補發。"
    return render_template("lookup.html", form=form, error=error, can_mail=smtp_ready()), (400 if error else 200)


@app.post("/registration/forgot")
def resend_code():
    """把查詢碼寄到報名時填的信箱。不論有沒有找到，畫面都相同，避免被用來探查誰有報名。"""
    check_csrf()
    if not smtp_ready():
        abort(404)
    conf, conn, ip = load_conf(), db(), request.remote_addr or "?"
    if antispam.over_limit(conn, ip, "forgot", antispam.FORGOTS_PER_10MIN, 600):
        return render_template("message.html", heading="申請次數過多",
                               text="這個網路在短時間內申請太多次，請稍後再試。"), 429
    antispam.hit(conn, ip, "forgot")
    name, email = ((request.form.get(k) or "").strip() for k in ["name", "email"])
    if not name or not EMAIL_RE.match(email):
        return render_template("lookup.html", form={}, error=None, can_mail=True, forgot={"name": name, "email": email},
                               forgot_error="請填寫姓名與正確的電子郵件。"), 400
    rows = [r for r in conn.execute("SELECT * FROM registrations ORDER BY id")
            if r["email"].casefold() == email.casefold() and name_key(r["name"]) == name_key(name)]
    # 同一信箱每小時最多寄 3 封，避免被拿來騷擾別人
    to = email.casefold()
    if rows and not antispam.over_limit(conn, to, "forgot_to", 3, 3600):
        antispam.hit(conn, to, "forgot_to")
        codes = "\n".join(f"{r['lookup_code']}（{'只繳會費' if r['kind'] == 'dues' else '年會報名'} {r['reg_no']}，{pay_label(r)}）" for r in rows)
        try_mail(rows[0]["email"], f"【報名查詢碼】{conf['title']}", "\n".join([
            f"{rows[0]['name']} 您好：", "", "您申請補發的報名查詢碼如下：", codes, "",
            f"請用姓名與查詢碼查詢報名狀態、回報繳費：{url_for('lookup', _external=True)}", "",
            "如果您沒有提出申請，請忽略這封信。", f"聯絡信箱：{conf['contact_email']}", "", conf["society"]]), "補發查詢碼")
    return render_template("message.html", heading="已收到申請",
                           text=f"若輸入符合報名資料，系統將寄送報名查詢碼至 {email}。"
                                f"沒有收到的話，請檢查垃圾郵件匣，或來信 {conf['contact_email']}。")


def parse_payment(form):
    """檢查繳費回報，回傳 (整理後的值, 錯誤)。"""
    errors, amount = {}, None
    norm = {k: unicodedata.normalize("NFKC", v) for k, v in form.items()}
    paid_at = None
    try:
        # 時間為 24 小時制，也接受 1430、9:05 這類寫法
        m = re.fullmatch(r"(\d{1,2}):?(\d{2})", norm["paid_time"])
        paid = dt.datetime.strptime(f"{norm['paid_date']} {m[1]}:{m[2]}" if m else "", "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        paid_at = paid.strftime("%Y-%m-%dT%H:%M")
        if paid > dt.datetime.now(TZ) + dt.timedelta(minutes=5):
            errors["paid_at"] = "繳費時間不能晚於現在。"
    except ValueError:
        errors["paid_at"] = "請填寫繳費日期與時間（24 小時制，例如 14:30）。"
    if not re.fullmatch(r"[0-9]{5}", norm["pay_last5"]):
        errors["pay_last5"] = "請填寫 5 位數字。"
    digits = norm["pay_amount"].replace(",", "")
    if re.fullmatch(r"[0-9]{1,7}", digits) and int(digits) > 0:
        amount = int(digits)
    else:
        errors["pay_amount"] = "請填寫繳費金額（數字）。"
    return (paid_at, norm["pay_last5"], amount), errors


@app.route("/registration", methods=["GET", "POST"])
def registration():
    conn = db()
    row = conn.execute("SELECT * FROM registrations WHERE reg_no=?", (session.get("view_reg"),)).fetchone()
    if not row:
        return redirect(url_for("lookup"))
    form, errors = {k: row[k] or "" for k in ["pay_last5", "pay_amount"]}, {}
    form["paid_date"], _, form["paid_time"] = (row["paid_at"] or "").partition("T")
    if request.method == "POST":
        check_csrf()
        # 同時開著兩筆報名的分頁時，避免把繳費資訊記到另一筆
        if request.form.get("reg_no") != row["reg_no"]:
            abort(400, "頁面已切換到另一筆報名，請重新查詢後再回報。")
        form = {k: (request.form.get(k) or "").strip() for k in form}
        values, errors = parse_payment(form)
        if not errors:
            with conn:
                # 已確認的報名不能再改；寫在條件裡，避免與管理員的確認同時發生
                conn.execute(
                    """UPDATE registrations SET paid_at=?, pay_last5=?, pay_amount=?, reported_at=?,
                       pay_status='reported' WHERE id=? AND pay_status!='confirmed'""",
                    (*values, dt.datetime.now(TZ).isoformat(timespec="seconds"), row["id"]))
            return redirect(url_for("registration"))
    return render_template("registration.html", r=row, form=form, errors=errors,
                           today=dt.datetime.now(TZ).strftime("%Y-%m-%d"),
                           labels=identity_labels(load_conf())), (400 if errors else 200)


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


def valid_email(v):
    return bool(EMAIL_RE.match(v)) and len(v) <= 300


@app.post("/email-code")
def email_code():
    """報名表的信箱驗證：沒帶 code 時寄出驗證碼，有帶時檢查。未設定 SMTP 時不使用。"""
    check_csrf()
    if not smtp_ready():
        abort(404)
    email = (request.form.get("email") or "").strip()
    code = re.sub(r"\s", "", unicodedata.normalize("NFKC", request.form.get("code") or ""))
    if not valid_email(email):
        return {"error": "請先填寫正確的電子郵件。"}, 400
    conf, conn, ip, key = load_conf(), db(), request.remote_addr or "?", app.config["SECRET_KEY"]
    if code:
        if antispam.check_email_code(conn, key, csrf_token(), email, code):
            return {"verified": True}
        return {"error": "驗證碼不正確或已過期，請重新輸入；多次不成功請重新寄送。"}, 400
    if antispam.email_verified(conn, key, csrf_token(), email):
        return {"verified": True}
    to = email.casefold()
    if antispam.over_limit(conn, ip, "email_code", antispam.EMAIL_CODES_PER_10MIN, 600) or \
            antispam.over_limit(conn, to, "email_code_to", antispam.EMAIL_CODES_PER_ADDRESS, 3600):
        return {"error": f"寄送次數過多，請稍後再試，或來信 {conf['contact_email']}。"}, 429
    antispam.hit(conn, ip, "email_code")
    antispam.hit(conn, to, "email_code_to")
    code = antispam.new_email_code(conn, key, csrf_token(), email)
    if not try_mail(email, f"【信箱驗證碼】{conf['title']}", "\n".join([
            f"您的信箱驗證碼：{code}", "", f"請在 {antispam.EMAIL_CODE_TTL // 60} 分鐘內填回表單。",
            "如果您沒有填寫報名或會費表單，請忽略這封信。", "", conf["society"]]), "信箱驗證碼"):
        return {"error": f"驗證信寄送失敗，請確認信箱是否正確，或來信 {conf['contact_email']}。"}, 502
    return {"sent": True}


def lodging_conf(conf):
    lo = conf.get("lodging") or {}
    return {"note": lo.get("note", ""), "nights": lo.get("nights") or [], "rooms": lo.get("rooms") or []}


@app.route("/register", methods=["GET", "POST"])
def register():
    return registration_form("conference")


@app.route("/dues", methods=["GET", "POST"])
def dues():
    return registration_form("dues")


def registration_form(kind):
    """線上報名（conference）與只繳會費（dues）共用的表單。"""
    conf = load_conf()
    is_dues = kind == "dues"
    if not status(conf)["registration_open"]:
        return render_template("closed.html", what="會費繳納" if is_dues else "報名"), 410
    fees = fee_table(conf)
    lodging = {"nights": []} if is_dues else lodging_conf(conf)
    form, errors, info, email_ok = {}, {}, None, False
    if request.method == "POST":
        check_csrf()
        blocked, ip, captcha_ok, too_fast = spam_gate("", "form_ts")
        if blocked:
            return blocked
        fields = ["identity", "name", "email", "org", "job_title", "phone", "receipt_title"]
        fields += ["address", "proxy_name"] if is_dues else ["meal"]
        form = {k: (request.form.get(k) or "").strip() for k in fields}
        form["consent"] = request.form.get("consent") == "yes"
        form["lodging"] = [(request.form.get(f"lodging_{i}") or "").strip() for i in range(len(lodging["nights"]))]

        required = [("name", "姓名"), ("email", "電子郵件"), ("phone", "手機")]
        required += [("address", "通訊地址")] if is_dues else [("org", "服務單位／學校")]
        for k, label in required:
            if not form[k]:
                errors[k] = f"請填寫{label}。"
        for k, v in form.items():
            if isinstance(v, str) and len(v) > 300:
                errors[k] = "內容過長。"
        if form["email"] and not EMAIL_RE.match(form["email"]):
            errors["email"] = "電子郵件格式不正確。"
        email_ok = "email" not in errors and antispam.email_verified(db(), app.config["SECRET_KEY"], csrf_token(), form["email"])
        if smtp_ready() and "email" not in errors and not email_ok:
            errors["email"] = "請先完成電子郵件驗證：按「寄送驗證碼」，再填入信中的 6 位數字。"
        if form["identity"] not in fees:
            errors["identity"] = "請選擇身分別。"
        if form["name"]:
            # 以伺服器查到的狀態為準，不採信表單送來的值
            info = member_info(db(), form["name"])
            mstatus = info["status"]
            if "identity" not in errors and form["identity"] not in allowed_identities(fees, mstatus):
                group = "會員" if mstatus in MEMBER_PRICE else "非會員"
                errors["identity"] = f"您的會員狀態為「{mstatus}」，請選擇「{group}」的身分別。"
        if not is_dues and form["meal"] not in conf["meals"]:
            errors["meal"] = "請選擇午餐。"
        if any(v and v not in lodging["rooms"] for v in form["lodging"]):
            errors["lodging"] = "請選擇住宿需求。"
        if not form["consent"]:
            errors["consent"] = "請勾選同意個人資料使用。"
        captcha_error(errors, captcha_ok, too_fast)

        needed = []
        if fees.get(form["identity"], {}).get("student"):
            needed += ["student_file", "student_back_file"]
        if info and info["needs_application"]:
            needed.append("application_file")
        if is_dues:
            needed.append("proxy_file")
        uploads = {}
        for k in needed:
            label, allowed = UPLOADS[k]
            uploads[k] = check_upload(request.files.get(k), allowed, k, errors)
            if uploads[k] is None and k not in errors:
                errors[k] = f"請上傳{label}。"

        if not errors:
            saved = {}
            fee = fees[form["identity"]]
            rooms = {n: v for n, v in zip(lodging["nights"], form["lodging"]) if v}
            try:
                for k, up in uploads.items():
                    saved[k] = save_upload(up[0], up[1])
                values = {
                    "created_at": dt.datetime.now(TZ).isoformat(timespec="seconds"), "kind": kind,
                    **{k: form[k] for k in fields},
                    "lodging": json.dumps(rooms, ensure_ascii=False) if rooms else None,
                    "fee": fee["price"], "fee_items": json.dumps(fee["items"], ensure_ascii=False),
                    "member_status": info["status"],
                    # 這兩個欄位保留給舊資料庫相容；摘要已改由「繳交摘要」表單處理
                    "presentation": "none", "early_bird": 0,
                    **saved, **{k.replace("_file", "_orig"): up[2] for k, up in uploads.items()},
                }
                conn = db()
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    # 只繳會費的另外編號，不與年會報名混在一起
                    series = f"{conf['reg_prefix']}-{conf.get('dues_prefix') or 'F'}" if is_dues else f"{conf['reg_prefix']}-"
                    reg_no = next_no(conn, "registrations", "reg_no", series, 4)
                    values.update(reg_no=reg_no, lookup_code=new_lookup_code())
                    # 欄位名稱都來自程式本身，不含使用者輸入
                    conn.execute(f"INSERT INTO registrations ({', '.join(values)}) "
                                 f"VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
            except Exception:
                for f in saved.values():
                    (UPLOAD_DIR / f).unlink(missing_ok=True)
                raise
            row = db().execute("SELECT * FROM registrations WHERE reg_no=?", (reg_no,)).fetchone()
            ident = fees[row["identity"]]["label"]
            mailed = try_mail(row["email"], f"【{'繳納會費確認' if is_dues else '報名確認'}】{conf['title']}（{reg_no}）",
                              confirmation_body(conf, row, ident, url_for("lookup", _external=True)), reg_no)
            notify = os.environ.get("ADMIN_NOTIFY_EMAIL")
            if mailed and notify:
                try_mail(notify, f"{'只繳會費' if is_dues else '新報名'} {reg_no}：{row['name']}（{ident}）",
                         f"{row['name']} / {row['org']} / {row['email']}", reg_no)
            antispam.hit(db(), ip, "success")
            session["view_reg"] = reg_no
            session["done"] = {"reg_no": reg_no, "code": row["lookup_code"], "fee": row["fee"], "mailed": mailed, "email": row["email"], "kind": kind}
            return redirect(url_for("done"))

    session["form_ts"] = time.time()
    if not form:
        form = {"identity": "", "meal": conf["meals"][0], "lodging": [""] * len(lodging["nights"])}
    return render_template("register.html", form=form, errors=errors, fees=fees, info=info, dues=is_dues,
                           verify_email=smtp_ready(), email_ok=email_ok,
                           lodging=lodging, fees_json=json.dumps(fees, ensure_ascii=False)), (400 if errors else 200)


def read_abstract_form(ac, row=None):
    """讀取並檢查摘要表單，回傳 (form, errors)。row 是修改中的摘要；繳交新摘要時為 None。"""
    errors = {}
    form = {k: (request.form.get(k) or "").strip() for k in
            ["type", "title", "body", "contact_name", "contact_email"]}
    if row:
        form.update({k: row[k] for k in ["type", "contact_name", "contact_email"]})   # 送出後不得修改，不採信表單送來的值
    form["body"] = (request.form.get("body") or "").replace("\r\n", "\n").strip()
    for k in ["auth_license", "auth_original"]:
        form[k] = request.form.get(k) == "yes"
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

    if not row and form["type"] not in ac["types"]:
        errors["type"] = "請選擇摘要類型。"
    if not form["title"]:
        errors["title"] = "請填寫標題。"
    elif len(form["title"]) > 300:
        errors["title"] = "標題過長。"
    else:
        n, lang = count_abstract(form["title"])
        if n > ac[f"title_limit_{lang}"]:
            errors["title"] = (f"中文標題以 {ac['title_limit_zh']} 字為限，目前 {n} 字。" if lang == "zh" else
                               f"英文標題以 {ac['title_limit_en']} words 為限，目前 {n} words。")
    if not authors:
        errors["authors"] = "請至少填寫一位作者。"
    elif len(authors) > ac["max_authors"]:
        errors["authors"] = f"作者最多 {ac['max_authors']} 位。"
    elif any(not a["name"] or not a["affiliation"] for a in authors):
        errors["authors"] = "每位作者都需要填寫姓名與單位。"
    elif any(len(a["name"]) > 100 or len(a["affiliation"]) > 300 for a in authors):
        errors["authors"] = "作者姓名或單位過長。"
    elif not any(a["attending"] for a in authors):
        errors["authors"] = "請勾選至少一位報告人（摘要中會在姓名下方加底線）。"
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
    if not form["auth_license"]:
        errors["auth_license"] = "請勾選同意摘要授權。"
    if not form["auth_original"]:
        errors["auth_original"] = "請勾選確認著作為原創。"
    form["keywords"], form["lang"] = keywords, lang
    return form, errors


def render_abstract_form(ac, form, errors, editing=None):
    rows = list(form["authors"])
    while len(rows) < (1 if editing else 3):
        rows.append({"name": "", "affiliation": "", "attending": False})
    kws = list(form["keywords"]) + [""] * ac["max_keywords"]
    return render_template("abstract_form.html", form=form, errors=errors, ac=ac, author_rows=rows, editing=editing,
                           keyword_rows=kws[:ac["max_keywords"]]), (400 if errors else 200)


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
        form, errors = read_abstract_form(ac)
        captcha_error(errors, captcha_ok, too_fast)

        if not errors:
            conn = db()
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                abs_no = abstract_no(conn, conf, form["type"])
                conn.execute(
                    """INSERT INTO abstracts (abs_no, created_at, type, title, authors, body, keywords, lang,
                       contact_name, contact_email, lookup_code, auth_license, auth_original)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,1,1)""",
                    (abs_no, dt.datetime.now(TZ).isoformat(timespec="seconds"), form["type"], form["title"],
                     json.dumps(form["authors"], ensure_ascii=False), form["body"],
                     json.dumps(form["keywords"], ensure_ascii=False), form["lang"], form["contact_name"],
                     form["contact_email"], new_lookup_code()))
            a = abstract_view(db().execute("SELECT * FROM abstracts WHERE abs_no=?", (abs_no,)).fetchone())
            mailed = try_mail(a["contact_email"], f"【摘要收件】{conf['title']}（{abs_no}）",
                              abstract_mail_body(conf, a), abs_no)
            notify = os.environ.get("ADMIN_NOTIFY_EMAIL")
            if mailed and notify:
                try_mail(notify, f"新摘要 {abs_no}：{plain(a['title'])}", f"{a['type']}\n{a['contact_name']} / {a['contact_email']}", abs_no)
            antispam.hit(db(), ip, "abs_success")
            allow_edit(abs_no)
            session["abs_done"] = {"abs_no": abs_no, "mailed": mailed, "email": a["contact_email"]}
            return redirect(url_for("abstract_done"))

    session["abs_form_ts"] = time.time()
    if not form:
        form = {"type": "", "authors": [], "keywords": []}
    return render_abstract_form(ac, form, errors)


def abstract_locked(conf):
    return render_template("message.html", heading="這篇摘要目前不能修改",
                           text=f"摘要已通過審查或已公開，不再開放修改。如需更正，請來信 {conf['contact_email']}。"), 403


def can_edit(abs_no):
    return abs_no in session.get("abs_edit", [])


def allow_edit(abs_no):
    """記住這個瀏覽器可以修改哪些摘要（剛繳交的，或已用查詢碼查到的）。"""
    session["abs_edit"] = [x for x in session.get("abs_edit", []) if x != abs_no][-9:] + [abs_no]


@app.route("/abstract/edit", methods=["GET", "POST"])
def abstract_lookup():
    """用摘要編號與摘要查詢碼找到自己的摘要，再進入修改頁。"""
    conf = load_conf()
    if not status(conf)["abstract_open"]:
        return render_template("closed.html", what="摘要修改"), 410
    form, error = {}, None
    if request.method == "POST":
        check_csrf()
        ip, conn = request.remote_addr or "?", db()
        if antispam.over_limit(conn, ip, "abs_lookup_fail", antispam.LOOKUP_FAILS_PER_10MIN, 600):
            return render_template("message.html", heading="查詢次數過多",
                                   text="這個網路在短時間內查詢失敗太多次，請稍後再試。"), 429
        form = {k: (request.form.get(k) or "").strip() for k in ["abs_no", "code"]}
        abs_no = re.sub(r"\s", "", unicodedata.normalize("NFKC", form["abs_no"])).upper()
        row = conn.execute("SELECT abs_no FROM abstracts WHERE abs_no=? AND lookup_code=?",
                           (abs_no, clean_code(form["code"]))).fetchone()
        if row:
            allow_edit(row["abs_no"])
            return redirect(url_for("edit_abstract", abs_no=row["abs_no"]))
        antispam.hit(conn, ip, "abs_lookup_fail")
        error = "找不到符合的摘要，請確認摘要編號與摘要查詢碼。"
    return render_template("abstract_lookup.html", form=form, error=error), (400 if error else 200)


@app.route("/abstract/edit/<abs_no>", methods=["GET", "POST"])
def edit_abstract(abs_no):
    """修改已送出的摘要：直接覆蓋，不留舊版本；類型與聯絡人不得修改。審查通過或公開後不開放修改。"""
    conf = load_conf()
    ac = abstract_conf(conf)
    if not status(conf)["abstract_open"]:
        return render_template("closed.html", what="摘要修改"), 410
    if not can_edit(abs_no):
        return redirect(url_for("abstract_lookup"))
    conn = db()
    row = conn.execute("SELECT * FROM abstracts WHERE abs_no=?", (abs_no,)).fetchone()
    if not row:
        return redirect(url_for("abstract_lookup"))
    if abstract_view(row)["locked"]:
        return abstract_locked(conf)
    errors = {}
    if request.method == "POST":
        check_csrf()
        ip = request.remote_addr or "?"
        if antispam.over_limit(conn, ip, "abs_edit", antispam.POSTS_PER_10MIN, 600):
            return render_template("message.html", heading="送出次數過多",
                                   text="這個網路在短時間內送出太多次，請稍後再試；如需協助請來信聯絡主辦單位。"), 429
        antispam.hit(conn, ip, "abs_edit")
        form, errors = read_abstract_form(ac, row)
        if not errors:
            with conn:
                # 鎖定條件寫在 SQL 裡，避免與管理員的「審查通過」「公開」同時發生
                cur = conn.execute("""UPDATE abstracts SET title=?, authors=?, body=?, keywords=?, lang=?, updated_at=?,
                                auth_license=1, auth_original=1 WHERE id=? AND approved_at IS NULL AND published=0""",
                             (form["title"], json.dumps(form["authors"], ensure_ascii=False), form["body"],
                              json.dumps(form["keywords"], ensure_ascii=False), form["lang"],
                              dt.datetime.now(TZ).isoformat(timespec="seconds"), row["id"]))
            if not cur.rowcount:
                return abstract_locked(conf)
            a = abstract_view(conn.execute("SELECT * FROM abstracts WHERE id=?", (row["id"],)).fetchone())
            mailed = try_mail(a["contact_email"], f"【摘要修改確認】{conf['title']}（{abs_no}）",
                              abstract_mail_body(conf, a, edited=True), abs_no)
            log.info("摘要 %s 已由投稿者修改", abs_no)
            session["abs_done"] = {"abs_no": abs_no, "mailed": mailed, "email": a["contact_email"], "edited": True}
            return redirect(url_for("abstract_done"))
    else:
        form = {**{k: row[k] for k in ["type", "title", "body", "contact_name", "contact_email"]},
                "authors": json.loads(row["authors"]), "keywords": json.loads(row["keywords"]),
                "auth_license": True, "auth_original": True}
    return render_abstract_form(ac, form, errors, editing=abs_no)


@app.get("/abstract/done")
def abstract_done():
    info = session.get("abs_done")
    if not info:
        return redirect(url_for("submit_abstract"))
    row = db().execute("SELECT * FROM abstracts WHERE abs_no=?", (info["abs_no"],)).fetchone()
    if not row:
        return redirect(url_for("submit_abstract"))
    return render_template("abstract_done.html", info=info, a=abstract_view(row))


def search_text(text):
    """搜尋用：全形轉半形、不分大小寫。"""
    return unicodedata.normalize("NFKC", text).casefold()


def matches(a, words):
    marked = map(plain, [a["title"], a["body"], *a["keywords"]])
    text = search_text("\n".join([*marked, *(p["name"] for p in a["authors"])]))
    return all(w in text for w in words)


@app.get("/abstracts")
def abstracts():
    """公開的摘要。q：以空白分隔的關鍵字，要全部符合；type：只看某一類型。"""
    items = sort_abstracts(abstract_view(r) for r in db().execute("SELECT * FROM abstracts WHERE published=1"))
    total = len(items)
    q = (request.args.get("q") or "").strip()[:200]
    items = [a for a in items if matches(a, search_text(plain(q)).split())]
    # 標籤上的篇數是符合關鍵字的篇數；沒有任何公開摘要的類型不列
    groups, found = {}, len(items)
    for a in items:
        groups.setdefault(a["type"], []).append(a)
    counts = {t: len(v) for t, v in groups.items()}
    only = request.args.get("type") or None
    if only:
        groups = {only: groups[only]} if only in groups else {}
        counts.setdefault(only, 0)
    return render_template("abstracts.html", groups=groups, counts=counts, only=only, q=q, total=total, found=found)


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
    n_abs = db().execute("SELECT COUNT(*) FROM abstracts").fetchone()[0]
    counts = {"total": sum(r["kind"] != "dues" for r in rows), "all": len(rows),
              "dues": sum(r["kind"] == "dues" for r in rows), "fee": sum(r["fee"] for r in rows), "abstracts": n_abs,
              "confirmed_fee": sum(r["fee"] for r in rows if r["pay_status"] == "confirmed"),
              **{k: sum(r["pay_status"] == k for r in rows) for k in PAY_STATUS}}
    only = request.args.get("status")
    if only in PAY_STATUS:
        rows = [r for r in rows if r["pay_status"] == only]
    elif only == "dues":
        rows = [r for r in rows if r["kind"] == "dues"]
    else:
        only = None
    return render_template("admin.html", rows=rows, labels=identity_labels(load_conf()), counts=counts, only=only,
                           can_mail=smtp_ready())


@app.post("/admin/registrations/<int:rid>/payment")
def admin_payment(rid):
    if (r := require_admin()):
        return r
    check_csrf()
    confirm = request.form.get("confirm") == "1"
    with db() as conn:
        if confirm:
            # reported_at 要與管理員看到的相同；對方剛改過回報內容時就不確認，請管理員重看
            cur = conn.execute(
                """UPDATE registrations SET pay_status='confirmed', confirmed_at=?, confirmed_by=?
                   WHERE id=? AND pay_status!='confirmed' AND COALESCE(reported_at,'')=?""",
                (dt.datetime.now(TZ).isoformat(timespec="seconds"), g.admin_user, rid,
                 request.form.get("reported_at", "")))
        else:
            cur = conn.execute(
                """UPDATE registrations SET confirmed_at=NULL, confirmed_by=NULL,
                   pay_status=CASE WHEN reported_at IS NULL THEN 'registered' ELSE 'reported' END
                   WHERE id=? AND pay_status='confirmed'""", (rid,))
    if not cur.rowcount:
        abort(400, "這筆報名的狀態或繳費資訊剛有變動，請回報名名單重新查看。")
    log.info("報名 %s %s，操作者：%s", rid, "確認繳費" if confirm else "取消確認", g.admin_user)
    only = request.form.get("status")
    return redirect(url_for("admin", status=only if only in PAY_STATUS or only == "dues" else None))


def parse_roster(data):
    """解析會員名冊 CSV，回傳 (資料列, 錯誤清單)。"""
    for enc in ("utf-8-sig", "cp950"):  # Excel 另存 CSV 時可能是 Big5
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return [], ["無法辨識檔案編碼，請另存為「CSV UTF-8」再上傳。"]
    try:
        table = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error:
        return [], ["無法解析檔案，請確認是 CSV 格式。"]
    header = [h.strip() for h in table[0]] if table else []
    status_cols = [i for i, h in enumerate(header) if h == "會員狀態"] or \
                  [i for i, h in enumerate(header) if "狀態" in h]
    if header.count("姓名") != 1 or len(status_cols) != 1:
        return [], ["第一列需要有一個「姓名」欄與一個「會員狀態」欄。"]
    ni, si = header.index("姓名"), status_cols[0]
    rows, errors = [], []
    for line, r in enumerate(table[1:], 2):
        if not any(c.strip() for c in r):
            continue
        name, s = (r[i].strip() if i < len(r) else "" for i in (ni, si))
        s = STATUS_ALIASES.get(s, s)
        if not name:
            errors.append(f"第 {line} 列沒有姓名。")
        elif s not in MEMBER_STATUSES:
            errors.append(f"第 {line} 列的會員狀態「{s}」不在 {'、'.join(MEMBER_STATUSES)} 之中。")
        else:
            rows.append((name, name_key(name), s))
    if not rows and not errors:
        errors.append("檔案裡沒有會員資料。")
    return rows, errors


@app.route("/admin/members", methods=["GET", "POST"])
def admin_members():
    if (r := require_admin()):
        return r
    conn, errors, imported = db(), [], None
    if request.method == "POST":
        check_csrf()
        f = request.files.get("roster")
        rows, errors = parse_roster(f.read()) if f and f.filename else ([], ["請選擇 CSV 檔案。"])
        if not errors:
            with conn:
                conn.execute("DELETE FROM members")
                conn.executemany("INSERT INTO members (name, name_key, status) VALUES (?,?,?)", rows)
            imported = len(rows)
            log.info("匯入會員名冊 %s 筆，操作者：%s", imported, g.admin_user)
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM members GROUP BY status").fetchall())
    dupes = conn.execute("""SELECT MIN(name) AS name, GROUP_CONCAT(status, '、') AS statuses FROM members
                            GROUP BY name_key HAVING COUNT(*) > 1 ORDER BY MIN(id)""").fetchall()
    return render_template("admin_members.html", counts=counts, statuses=MEMBER_STATUSES, dupes=dupes,
                           errors=errors, imported=imported), (400 if errors else 200)


class Raw(str):
    """程式自己產生的公式，不需要 csv_safe 處理。"""


def csv_safe(v):
    if isinstance(v, Raw):
        return v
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
    conf = load_conf()
    labels = identity_labels(conf)
    lodgings = [json.loads(x["lodging"] or "{}") for x in rows]
    # 每晚一欄方便統計房數；設定檔改過日期時，舊資料的日期仍要列出
    nights = list(dict.fromkeys([*lodging_conf(conf)["nights"], *(n for lo in lodgings for n in lo)]))
    return csv_response(
        ["編號", "查詢碼", "項目", "報名時間", "身分", "姓名", "電子郵件", "單位", "職稱", "手機", "通訊地址", "收據抬頭", "午餐",
         *(f"住宿 {n}" for n in nights), "代理出席會員",
         "會員狀態", "學生證正面檔名", "學生證反面檔名", "入會申請書檔名", "代理出席委託書檔名", "應繳金額", "明細", "報名狀態", "繳費時間", "末五碼",
         "回報金額", "回報時間", "確認時間", "確認者"],
        [[x["reg_no"], x["lookup_code"], "只繳會費" if x["kind"] == "dues" else "報名年會", x["created_at"], labels.get(x["identity"], x["identity"]), x["name"], x["email"],
          x["org"], x["job_title"], x["phone"], x["address"], x["receipt_title"], x["meal"],
          *(lo.get(n, "") for n in nights), x["proxy_name"], x["member_status"],
          x["student_orig"], x["student_back_orig"], x["application_orig"], x["proxy_orig"], x["fee"],
          "、".join(f"{n} {v}" for n, v in fee_items(x)), pay_label(x),
          (x["paid_at"] or "").replace("T", " "),
          # 寫成 ="01234"，Excel 才不會吃掉開頭的 0（內容已限定為 5 位數字）
          Raw(f'="{x["pay_last5"]}"') if x["pay_last5"] else "",
          x["pay_amount"], x["reported_at"], x["confirmed_at"], x["confirmed_by"]]
         for x, lo in zip(rows, lodgings)],
        "registrations")


@app.get("/admin/abstracts")
def admin_abstracts():
    if (r := require_admin()):
        return r
    items = sort_abstracts(abstract_view(x) for x in db().execute("SELECT * FROM abstracts"))
    mark_registered_authors(items)
    return render_template("admin_abstracts.html", items=items, published=sum(a["published"] for a in items),
                           can_mail=smtp_ready(), approved=sum(bool(a["approved_at"]) for a in items))


def mark_registered_authors(items):
    """標出已報名年會的作者（以姓名比對；只繳會費的不算）。"""
    names = registered_names(db(), "conference")
    for a in items:
        a["registered"] = [p["name"] for p in a["authors_raw"] if name_key(p["name"]) in names]


def notify_approved(aid):
    """寄審查通過通知。先標記再寄，連按兩次也只會寄一封；寄送失敗就取消標記，可再重寄。"""
    if not smtp_ready():
        return
    conn, now = db(), dt.datetime.now(TZ).isoformat(timespec="seconds")
    with conn:
        cur = conn.execute("""UPDATE abstracts SET approve_mailed_at=?
                              WHERE id=? AND approved_at IS NOT NULL AND approve_mailed_at IS NULL""", (now, aid))
    if not cur.rowcount:
        return
    conf = load_conf()
    a = abstract_view(conn.execute("SELECT * FROM abstracts WHERE id=?", (aid,)).fetchone())
    if not try_mail(a["contact_email"], f"【摘要審查通過】{conf['title']}（{a['abs_no']}）",
                    approval_mail_body(conf, a), a["abs_no"]):
        with conn:
            conn.execute("UPDATE abstracts SET approve_mailed_at=NULL WHERE id=?", (aid,))


@app.post("/admin/abstracts/<int:aid>/review")
def admin_abstract_review(aid):
    """action：approve 審查通過並寄通知信；resend 補寄通知信；cancel 取消通過。"""
    if (r := require_admin()):
        return r
    check_csrf()
    action = request.form.get("action")
    if action not in ("approve", "resend", "cancel"):
        abort(400, "無法處理這個操作。")
    with db() as conn:
        if action == "approve":
            conn.execute("UPDATE abstracts SET approved_at=?, approved_by=? WHERE id=? AND approved_at IS NULL",
                         (dt.datetime.now(TZ).isoformat(timespec="seconds"), g.admin_user, aid))
        elif action == "cancel":
            conn.execute("UPDATE abstracts SET approved_at=NULL, approved_by=NULL, approve_mailed_at=NULL WHERE id=?", (aid,))
    if action != "cancel":
        notify_approved(aid)
    log.info("摘要 %s 審查 %s，操作者：%s", aid, action, g.admin_user)
    return redirect(url_for("admin_abstracts") + f"#a{aid}")


@app.post("/admin/abstracts/<int:aid>/revision")
def admin_abstract_revision(aid):
    """把修改意見寄給聯絡人。寄送成功才記錄，失敗時保留填寫內容讓管理者重試。"""
    if (r := require_admin()):
        return r
    check_csrf()
    row = db().execute("SELECT * FROM abstracts WHERE id=?", (aid,)).fetchone()
    if not row:
        abort(404)
    conf, a, error = load_conf(), abstract_view(row), None
    note = (request.form.get("note") or "").replace("\r\n", "\n").strip()
    if not note:
        error = "請填寫修改意見。"
    elif len(note) > 5000:
        error = "修改意見過長，請在 5000 字以內。"
    elif not smtp_ready():
        error = "尚未設定寄信（SMTP），無法寄送。"
    elif not try_mail(a["contact_email"], f"【摘要修改意見】{conf['title']}（{a['abs_no']}）",
                      revision_mail_body(conf, a, note), a["abs_no"]):
        error = "寄送失敗，修改意見尚未寄出，請稍後再試。"
    if error:
        return render_template("abstract_page.html", a=a, admin=True, can_mail=smtp_ready(), note=note, note_error=error), 400
    with db() as conn:
        conn.execute("UPDATE abstracts SET revision_note=?, revision_sent_at=?, revision_by=? WHERE id=?",
                     (note, dt.datetime.now(TZ).isoformat(timespec="seconds"), g.admin_user, aid))
    log.info("摘要 %s 寄送修改意見，操作者：%s", aid, g.admin_user)
    return redirect(url_for("admin_abstracts") + f"#a{aid}")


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
    return render_template("abstract_page.html", a=abstract_view(row), admin=True, can_mail=smtp_ready())


@app.get("/admin/abstracts/print")
def admin_abstracts_print():
    if (r := require_admin()):
        return r
    only = request.args.get("only") == "published"
    sql = "SELECT * FROM abstracts" + (" WHERE published=1" if only else "") + " ORDER BY id"
    items = sort_abstracts(abstract_view(x) for x in db().execute(sql))
    return render_template("abstracts_print.html", items=items)


@app.get("/admin/abstracts.csv")
def admin_abstracts_csv():
    if (r := require_admin()):
        return r
    rows = []
    items = sort_abstracts(abstract_view(x) for x in db().execute("SELECT * FROM abstracts"))
    mark_registered_authors(items)
    for a in items:
        rows.append([a["abs_no"], a["created_at"], a["type"], a["title"],
                     "、".join(f"{p['name']}{p['sup']}" + ("*" if p["attending"] else "") for p in a["authors"]),
                     "；".join(f"{i}. {t}" for i, t in enumerate(a["affiliations"], 1)),
                     "、".join(a["keywords"]), a["body"], a["contact_name"], a["contact_email"],
                     "是" if a["authorized"] else "否", "、".join(a["registered"]) or "無",
                     "是" if a["approved_at"] else "否", "是" if a["published"] else "否",
                     a["lookup_code"], a["updated_at"] or "", a["revision_sent_at"] or "", a["revision_note"] or ""])
    return csv_response(["摘要編號", "繳交時間", "類型", "標題", "作者（*為報告人）", "單位", "關鍵字", "摘要",
                         "聯絡人", "聯絡信箱", "已勾選授權與原創聲明", "已報名年會的作者", "審查通過", "已公開",
                         "摘要查詢碼", "最後修改時間", "修改意見寄出時間", "修改意見"], rows, "abstracts")


@app.get("/admin/file/<int:rid>/<kind>")
def admin_file(rid, kind):
    if (r := require_admin()):
        return r
    if f"{kind}_file" not in UPLOADS:
        abort(404)
    row = db().execute("SELECT * FROM registrations WHERE id=?", (rid,)).fetchone()
    if not row or not row[f"{kind}_file"]:
        abort(404)
    stored = UPLOAD_DIR / os.path.basename(row[f"{kind}_file"])
    ext = os.path.splitext(stored.name)[1]
    download = f"{row['reg_no']}-{UPLOADS[f"{kind}_file"][0]}{ext}"
    return send_file(stored, as_attachment=True, download_name=download)
