# 植物分類學會研討會報名網站

一般網頁的報名系統：研討會首頁、線上報名表（含摘要與學生證上傳）、報名完成頁、管理頁（名單、檔案下載、CSV 匯出）。
以 Docker 執行，資料存在 SQLite，不需要另外架資料庫。

## 每一屆要改的東西

只改 `conference/` 資料夾：

- `conference/conference.yaml`：名稱、主題、日期、地點、截止日、費用、議程、繳費方式、主色。存檔後立即生效，不用重啟。
- `conference/files/`：放摘要範本（例如 `abstract-template.docx`），並在 yaml 的 `abstract.template_file` 填上檔名。

新的一屆建議：
1. 停止網站（`docker compose down`），備份並清空 `data/`（上一屆的報名資料）。`.env` 的 PUID/PGID 設成主機使用者時，可直接用檔案總管或 `rm` 刪除。
2. 改 `conference.yaml`，記得改 `reg_prefix`（報名編號前綴）。

截止日都以台灣時間當天 23:59:59 為準：
- 過了 `early_bird`，就自動改收一般價。
- 過了 `abstract`，就只能選「不發表」。
- 過了 `registration`，報名頁就會關閉。

## 本機試跑

```sh
cp .env.example .env
# 編輯 .env：填 SECRET_KEY（下行可產生）和 ADMIN_PASSWORD
python3 -c "import secrets;print(secrets.token_hex(32))"
docker compose up --build -d
```

- 網站：http://localhost:8080
- 管理頁：http://localhost:8080/admin（帳號 `ADMIN_USER`，密碼 `ADMIN_PASSWORD`）

## 正式上線

這個網站會收集姓名、Email、電話與學生證，**一定要用 HTTPS**。

1. 準備一台有 Docker 的主機，把網域（例如 `reg.example.org`）的 DNS 指到這台主機。
2. 在 `.env` 填 `DOMAIN=reg.example.org`、`COOKIE_SECURE=true`、`TRUSTED_PROXIES=1`，並設定強密碼的 `ADMIN_PASSWORD`。
3. 啟動（含自動申請 HTTPS 憑證的 Caddy）：
   ```sh
   docker compose --profile https up --build -d
   ```
4. 防火牆只需開 80、443。正式環境不要對外開放 8080，可從 `docker-compose.yml` 移除 `ports: 8080:8000`。

如果學校或主機已有 Nginx 等反向代理，可以不用 Caddy：把它轉到 `127.0.0.1:8080`，並設定上傳上限至少 25 MB。

### 寄確認信（選用）

在 `.env` 填 `SMTP_HOST`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM` 後，報名完成會寄確認信給報名者。另可填 `ADMIN_NOTIFY_EMAIL`，每筆新報名都通知主辦單位。
沒設定時不會寄信，完成頁也不會說有寄信。

## 資料與備份

- `data/registrations.sqlite3`：報名資料。
- `data/uploads/`：上傳的摘要與學生證，檔名為亂數。管理頁下載時，會自動改名成「報名編號-摘要.pdf」。

請定期備份整個 `data/` 資料夾。會後不再需要學生證時，可以從 `data/uploads/` 刪除。

## 上傳檢查

- 摘要：只收 PDF、DOCX。
- 學生證：只收 JPG、PNG、PDF。
- 會同時檢查副檔名與檔案內容。
- 單一檔案 10 MB 以內。

## 防灌表

全部自架，不經過 Google、Cloudflare 等第三方，報名者資料不會外流。

- **圖片驗證碼**：5 位數字，可按「換一張」，全形數字也能接受。每張只能用一次，15 分鐘內有效。答案只以雜湊存在伺服器端。
- **誘餌欄位**：一般人看不到的欄位，機器填了就直接拒絕。
- **填表時間**：開頁不到 3 秒就送出，會要求再送一次。
- **IP 次數限制**：同一 IP 每 10 分鐘最多送出 30 次，每小時最多成功報名 30 筆。超過會顯示「送出次數過多」。可用 `.env` 的 `RATE_LIMIT_POSTS_PER_10MIN`、`RATE_LIMIT_SUCCESS_PER_HOUR` 調整。學校或研究室共用同一個對外 IP 時，可以調高。

**重要：** 前面有 Caddy 或 Nginx 時，`.env` 要設 `TRUSTED_PROXIES=1`。否則所有人都會被當成同一個 IP，很快就會被次數限制擋住。網站直接對外時保持 `0`，以免 IP 被偽造。

看不到圖片的使用者（例如視障者），報名表上有寫請來信請主辦單位協助。

## 目前沒有的功能

- 線上刷卡或金流：採轉帳，繳費說明寫在 yaml 的 `payment_info`。
- 繳費狀態標記：需要時可在 CSV 裡自行記錄。
- 審稿系統：摘要從管理頁下載後，另行審查。
