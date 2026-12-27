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
LOOKUP_FAILS_PER_10MIN = 20     # 報名/繳費查詢：查詢碼與姓名不符的次數
FORGOTS_PER_10MIN = 10          # 補發查詢碼：申請寄信的次數
EMAIL_CODES_PER_10MIN = 30      # Email 驗證碼：同一 IP 申請寄信的次數（學校常共用 IP）
EMAIL_CODES_PER_ADDRESS = 5     # Email 驗證碼：同一信箱每小時最多寄幾封
EMAIL_CODE_TTL = 15 * 60        # Email 驗證碼 15 分鐘內有效
EMAIL_CODE_TRIES = 5            # 每組驗證碼最多可輸入幾次
EMAIL_VERIFIED_TTL = 12 * 3600  # 驗證成功後，同一個瀏覽器 12 小時內不用再驗證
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
CREATE TABLE IF NOT EXISTS email_codes (
  id TEXT PRIMARY KEY,          -- 瀏覽器與信箱的雜湊
  answer_hash TEXT NOT NULL,
  created REAL NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0,
  verified_at REAL
);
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


def _email_id(secret_key, browser, email):
    return _hash(secret_key, browser, email.casefold())


def new_email_code(conn, secret_key, browser, email):
    """產生寄到信箱的 6 位數驗證碼；重新申請時，舊的那組作廢。"""
    now, code, eid = time.time(), f"{secrets.randbelow(10 ** 6):06d}", _email_id(secret_key, browser, email)
    with conn:
        conn.execute("DELETE FROM email_codes WHERE COALESCE(verified_at, created) < ?", (now - EMAIL_VERIFIED_TTL,))
        conn.execute("INSERT OR REPLACE INTO email_codes (id, answer_hash, created) VALUES (?,?,?)",
                     (eid, _hash(secret_key, eid, code), now))
    return code


def check_email_code(conn, secret_key, browser, email, answer):
    eid = _email_id(secret_key, browser, email)
    with conn:
        # 先記次數再比對，同時送出多次也不能超過上限
        cur = conn.execute("UPDATE email_codes SET tries=tries+1 WHERE id=? AND tries<? AND created>=?",
                           (eid, EMAIL_CODE_TRIES, time.time() - EMAIL_CODE_TTL))
        if not cur.rowcount:
            return False
        row = conn.execute("SELECT answer_hash FROM email_codes WHERE id=?", (eid,)).fetchone()
        if not hmac.compare_digest(row[0], _hash(secret_key, eid, answer)):
            return False
        conn.execute("UPDATE email_codes SET verified_at=? WHERE id=?", (time.time(), eid))
    return True


def email_verified(conn, secret_key, browser, email):
    return bool(conn.execute("SELECT 1 FROM email_codes WHERE id=? AND verified_at>=?",
                             (_email_id(secret_key, browser, email), time.time() - EMAIL_VERIFIED_TTL)).fetchone())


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
