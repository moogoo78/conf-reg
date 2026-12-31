# AGENTS.md

給接手這個專案的 AI（與人）看的工作說明。功能、設定、部署與備份的細節都在 [README.md](README.md)，**動手前先讀完它**；這裡只寫 README 沒有的事。

## 專案概況

台灣植物分類學會 2027 年會的報名網站：報名、只繳會費、繳交摘要、管理頁。
Flask + SQLite + Jinja2，前端是原生 JS 與 CSS，沒有前端建置步驟。正式網址是 tsps.naturedb.org。

## 規則

- **這個 repo 是公開的。** 不要提交 `.env`、`data/`、報名者個資、客戶往來內容或任何密碼，也不要寫進 commit 訊息、issue 或 PR。
- 一律用 Docker 執行，不要在主機上直接安裝套件。新增 Python 套件時寫進 `app/requirements.txt` 並固定版本。
- 介面文字、註解、文件與 commit 訊息都用繁體中文（台灣用語）。
- 每屆會變的內容（日期、費用、議程、匯款資訊）放在 `conference/`，不要寫死在程式裡。費用、帳號、截止日等數值以主辦單位提供的為準，不要自行推測。
- 防灌表與信箱驗證刻意全部自架，不要改用 reCAPTCHA 等第三方服務。
- 改了行為或設定，要同步更新 README；新增環境變數時也要更新 `.env.example`。
- 使用者要求時才 commit、push 或部署。同時有其他人或 AI 在改時，各自開分支。

## 程式在哪裡

| 路徑 | 內容 |
| --- | --- |
| `app/app.py` | 主程式：路由、資料庫結構、寄信、管理頁。以 `# ---------- 標題 ----------` 分段 |
| `app/antispam.py` | 圖片驗證碼、信箱驗證碼、IP 次數限制與各項上限 |
| `app/templates/` | 頁面；`_` 開頭的是共用片段。`register.html` 由報名與只繳會費共用 |
| `app/static/` | CSS 與各表單的 JS |
| `conference/` | 每屆的設定、頁面與圖片，以唯讀方式掛載進容器 |
| `compose.island.yml`、`deploy/island/` | 正式主機 island 的設定 |

## 容易踩到的地方

- **報名與只繳會費共用** `registration_form(kind)` 和 `registrations` 資料表，用 `kind`（`conference`／`dues`）區分。改其中一種時，兩種都要測。
- **新增資料庫欄位**：加到 `app.py` 的 `NEW_COLUMNS`，啟動時會自動補到舊資料庫。正式環境可能已有資料，只改 `SCHEMA` 不會影響既有資料表。
- **摘要字數規則有兩份**：`app.py` 的 `FULLWIDTH_RE`／`count_abstract` 與 `static/abstract.js`，要一起改。
- **斜體標記規則也有兩份**：`app.py` 的 `ITALIC_RE` 與 `static/abstract.js` 的 `ITALIC`／`spans()`，要一起改。範本顯示標題、摘要、關鍵字時用 `italic` 過濾器，純文字的地方用 `plain`。
- **CSS 與 JS 的網址會自動加版本號**（`?v=內容雜湊`），避免更新後瀏覽器仍用舊檔。範本一律用 `url_for('static', filename=...)`，不要直接寫 `/static/...`。
- **上傳總量上限**由 `UPLOADS` 的欄位數計算。增加上傳欄位時，`Caddyfile` 與 `deploy/island/conf-reg.caddy` 的 `max_size` 也要檢查。
- **gunicorn 有 2 個 worker**：跨請求的狀態要存在 SQLite 或 session，不能放在全域變數。`next_no()` 要在寫入交易內呼叫，編號才不會重複。
- **所有 POST 表單**都要呼叫 `check_csrf()`；管理頁路由都要經過 `require_admin()`。
- **程式與 `conference/` 的生效時間不同**：程式包在映像檔裡，要重新 build；`conference/` 是掛載的，存檔（或在伺服器 `git pull`）立即生效。兩者的格式要一起改時，部署中間會有短暫不相容。
- **啟動初始化**：`init_storage()` 以 `data/.init.lock` 檔案鎖讓各 worker 輪流執行，避免 `database is locked`；啟動時要改資料庫的程式都放在這個鎖裡面。

## 開發與檢查

```sh
cp .env.example .env      # 填 SECRET_KEY、ADMIN_PASSWORD；SMTP 留空就不會寄信
docker compose up --build -d
curl -f --retry 10 --retry-delay 1 --retry-all-errors http://localhost:8080/healthz
docker compose logs app
```

GitHub Actions 只會確認能 build、啟動和開啟主要頁面，**沒有功能測試**，改完仍要實際操作：

1. 開啟首頁、`/register`、`/dues`、`/abstract`、`/abstracts`、`/registration/lookup`、`/admin`，確認正常且 log 沒有錯誤。
2. 改到表單時，實際送出一筆，再到管理頁確認資料與 CSV 匯出。也要試一次填錯的情況。
3. 改到版面時，用手機寬度再看一次。

測試只用假資料，並在本機進行，不要在正式站送出測試報名。SMTP 留空時不會驗證信箱；改到寄信或信箱驗證時，要用測試信箱另外驗證。

## 部署

步驟見 README「目前部署：island」。平常由 GitHub Actions 手動觸發 `deploy/island/deploy.sh`，備份與版本檢查都由腳本處理；Actions 紀錄是公開的，腳本不要印出 log 或個資。部署（包括觸發 workflow）前要取得使用者同意，手動部署時並注意：

- island 的 Caddy 由 tbia-specimen-annotation 專案共用，設定改錯會影響其他網站。
- `data/` 一律視為含有真實個資：不要複製到開發機，也不要刪除或直接修改。
- 在 `git pull` **之前**先備份 `data/`（`conference/` 一拉下來就生效）。資料庫是 WAL 模式，要先停止容器再複製，或用 SQLite 的 backup 功能；備份放在 `~/conf-reg` 以外，避免誤提交到公開的 repo。
- 部署前先在伺服器執行 `git log -1` 和 `git status`，確認目前的版本，不要假設它與 `main` 相同。

## 上線前要確認

以下無法從 repo 判斷是否完成，請向使用者確認：

- 正式站的 SMTP 已設定，並實際收到驗證信。
- 會員名冊已匯入。
- `.env` 的 `TESTER_USER`、`TESTER_PASSWORD` 已刪除，測試資料已清除。
- `data/` 有定期備份。
- `conference.yaml` 裡標「暫定」「待確認」或方括號的內容已定案（目前 3/7 紅皮書工作坊的名稱仍是暫定）。
