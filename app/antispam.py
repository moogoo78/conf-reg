"""防灌表：圖片驗證碼、誘餌欄位、填表時間、IP 次數限制。全部自架，不經第三方服務。"""
import hashlib
import hmac
import io
import os
import secrets
import time

from captcha.image import ImageCaptcha

CAPTCHA_CHARS = "23456789"      # 只用數字，去掉容易混淆的 0、1
CAPTCHA_LEN = 5
CAPTCHA_TTL = 15 * 60           # 驗證碼 15 分鐘內有效
MIN_FILL_SECONDS = 3            # 少於 3 秒就送出，視為機器
HONEYPOT_FIELD = "website"      # 一般人看不到的欄位，機器常會填

POSTS_PER_10MIN = int(os.environ.get("RATE_LIMIT_POSTS_PER_10MIN", "30"))
SUCCESS_PER_HOUR = int(os.environ.get("RATE_LIMIT_SUCCESS_PER_HOUR", "30"))
CAPTCHAS_PER_10MIN = 120
MEMBER_LOOKUPS_PER_10MIN = 60   # 會員狀態查詢
LOOKUP_FAILS_PER_10MIN = 20     # 查詢報名：編號與姓名不符的次數
FORGOTS_PER_10MIN = 10          # 忘記報名編號：申請寄信的次數
ADMIN_FAILS_PER_10MIN = 10      # 管理頁：同一 IP 10 分鐘內最多登入失敗次數

SCHEMA = """
CREATE TABLE IF NOT EXISTS captchas (
  id TEXT PRIMARY KEY,
  answer_hash TEXT NOT NULL,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hits (
  ip TEXT NOT NULL,
  kind TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS hits_ip_kind_ts ON hits (ip, kind, ts);
"""

_image = ImageCaptcha(width=200, height=70)


def _hash(secret_key, captcha_id, answer):
    return hmac.new(secret_key.encode(), f"{captcha_id}:{answer}".encode(), hashlib.sha256).hexdigest()


def new_captcha(conn, secret_key):
    """產生一張驗證碼，回傳 (id, PNG 位元組)。答案只以雜湊存在伺服器端。"""
    now = time.time()
    code = "".join(secrets.choice(CAPTCHA_CHARS) for _ in range(CAPTCHA_LEN))
    cid = secrets.token_urlsafe(16)
    with conn:
        conn.execute("DELETE FROM captchas WHERE created < ?", (now - CAPTCHA_TTL,))
        conn.execute("INSERT INTO captchas (id, answer_hash, created) VALUES (?,?,?)",
                     (cid, _hash(secret_key, cid, code), now))
    buf = io.BytesIO()
    _image.write(code, buf, format="png")
    return cid, buf.getvalue()


def check_captcha(conn, secret_key, captcha_id, answer):
    """驗證並作廢這張驗證碼（每張只能用一次，答錯也作廢）。"""
    if not captcha_id:
        return False
    with conn:
        row = conn.execute("SELECT answer_hash, created FROM captchas WHERE id=?", (captcha_id,)).fetchone()
        conn.execute("DELETE FROM captchas WHERE id=?", (captcha_id,))
    if not row or row[1] < time.time() - CAPTCHA_TTL:
        return False
    answer = "".join(ch for ch in (answer or "") if not ch.isspace())
    answer = answer.translate(str.maketrans("０１２３４５６７８９", "0123456789"))  # 全形數字也接受
    return hmac.compare_digest(row[0], _hash(secret_key, captcha_id, answer))


def hit(conn, ip, kind):
    with conn:
        conn.execute("INSERT INTO hits (ip, kind, ts) VALUES (?,?,?)", (ip, kind, time.time()))


def over_limit(conn, ip, kind, limit, window):
    now = time.time()
    with conn:
        conn.execute("DELETE FROM hits WHERE ts < ?", (now - 3600,))
    n = conn.execute("SELECT COUNT(*) FROM hits WHERE ip=? AND kind=? AND ts>=?",
                     (ip, kind, now - window)).fetchone()[0]
    return n >= limit
