# 研討會報名網站

年會網站：研討會首頁與議程、線上報名（含學生證、入會申請書上傳與住宿需求）、只繳會費（含代理出席委託）、線上繳交摘要（直接填寫，不上傳檔案）、公開的摘要頁、管理頁（報名名單、摘要審閱與公開、列印摘要集、CSV 匯出）。手機也能瀏覽。
以 Docker 執行，資料存在 SQLite，不需要另外架資料庫。

## 每一屆要改的東西

只改 `conference/` 資料夾：

- `conference/conference.yaml`：名稱、主題、日期、地點、主協辦單位、截止日、費用、住宿、匯款帳號、議程、主色、摘要類型與字數。存檔後立即生效，不用重啟。
  住宿說明（`lodging.note`）可用 `**文字**` 標成粗體。
- `conference/transport.md`：首頁的交通資訊（Markdown）。
- `conference/pages/`：活動頁面（Markdown，第一行為標題）。在 yaml 的議程項目第三格填檔名（不含 `.md`），議程就會出現連結。
- `conference/files/`：主視覺、LOGO、地圖等圖片，Markdown 裡以 `/media/檔名` 引用；圖片以外的檔案不會公開。也可放摘要範本，並在 yaml 的 `abstract.template_file` 填上檔名。主視覺請先縮到寬約 2000 px。

新的一屆建議：
1. 停止網站（`docker compose down`），備份並清空 `data/`（上一屆的報名資料）。`.env` 的 PUID/PGID 設成主機使用者時，可直接用檔案總管或 `rm` 刪除。
2. 改 `conference.yaml`，記得改 `reg_prefix`（所有編號的前綴）。報名是 `TSPS2027-0001`，只繳會費是 `TSPS2027-F0001`（`dues_prefix`），摘要依類型編號，例如 `TSPS2027-K1`、`TSPS2027-P01`（`abstract.numbering`）。

截止日都以台灣時間當天 23:59:59 為準：
- 過了 `abstract`，摘要繳交頁就會關閉（已公開的摘要仍可瀏覽）。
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

如果學校或主機已有 Nginx 等反向代理，可以不用 Caddy：把它轉到 `127.0.0.1:8080`，並設定上傳上限至少 45 MB。

### 寄信（正式上線必須設定）

在 `.env` 填 `SMTP_HOST`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM` 後，報名與會費表單會要求驗證信箱（寄 6 位數驗證碼），送出後寄確認信（含所有填寫資料與查詢碼）；「補發報名查詢碼」、摘要的確認信（含摘要查詢碼）、修改意見與「審查通過」通知也靠它寄送。另可填 `ADMIN_NOTIFY_EMAIL`，每筆新報名都通知主辦單位。
**沒設定時不會驗證信箱，也不會寄信**：完成頁只顯示查詢碼（摘要也是），「補發報名查詢碼」表單會隱藏，改請報名者來信；管理頁會顯示提醒。

## 管理帳號

- 主帳號：`.env` 的 `ADMIN_USER`、`ADMIN_PASSWORD`。
- 測試專用帳號（選填）：`TESTER_USER`、`TESTER_PASSWORD`，給需求方測試用，權限與主帳號相同，管理頁上方會標示「測試帳號」。
  正式上線前，把這兩行從 `.env` 刪掉並重啟（`docker compose ... up -d`）即停用；之後要再開，填回去即可。

## 會員狀態與繳費

- **會員名冊**：在管理頁 `/admin/members` 匯入 CSV，需有「姓名」與「會員狀態」（有效、無效、名譽會員、已退會）兩欄；舊用詞「榮譽」會自動改成「名譽會員」。**開放報名前要先匯入**；沒有名冊時無法查詢，四種身分別都能選。
- **聯絡資料**：電子郵件與手機必填；沒有手機者可改填市話。
- **身分別限制**：報名表依姓名查詢會員狀態。有效、無效、名譽會員只能選會員價；已退會、查無資料只能選非會員價。送出時伺服器會再查一次，並把狀態記在報名資料上。查無資料者必須上傳入會申請書；同名者會看到「請確認是否重複報名」，但仍可報名。
- **只繳會費**：`/dues`，欄位與線上報名相近，通訊地址必填，須上傳委託書，代理出席會員可留空。編號自成一組，查詢、繳費回報和管理頁與報名共用，但不計入報名人數。
- **費用**：yaml 的 `fees` 以 `items` 列出明細，應繳金額是各項加總。
- **回報繳費**：報名者在 `/registration/lookup` 輸入姓名與查詢碼（隨機產生，寫在確認信裡，管理頁也看得到），可查看狀態並填寫繳費時間、末五碼與金額；確認前可以修改。
- **確認繳費**：管理頁 `/admin` 可依狀態篩選，按「確認已繳費」後，報名者就會看到「確認已繳費，報名成功」；按錯可「取消確認」。

## 摘要

- **繳交**：`/abstract`，不需先報名年會。欄位：類型（yaml 的 `abstract.types`）、標題、作者與單位（可多位，勾選「報告人」者姓名加底線）、摘要、關鍵字（最多 5 個）、聯絡人，並須勾選原創聲明與授權。
- **學名斜體**：標題、摘要與關鍵字以 `*學名*` 標示斜體。標題與摘要可選取文字後按「斜體」按鈕（或 Ctrl+I／⌘I，再按一次取消）；從 Word 貼上時，原有的斜體會自動加上星號。網頁、預覽與摘要集顯示為斜體；信件與瀏覽器標題去掉星號，搜尋時忽略星號；CSV 保留星號，供排版時辨識。星號要成對、在同一行內且緊貼文字才算，`p < 0.05*` 之類會照原樣顯示。
- **字數**：含中文字時計算全形字與全形標點，夾雜的英文單字各算 1 字，上限 `limit_zh`；全英文時以 words 計，上限 `limit_en`。標題用同樣的算法，上限是 `title_limit_zh`、`title_limit_en`。表單上會即時顯示字數與排版預覽。
- **排版**：依「演講與海報展示注意事項」：標題置中粗體，作者後上標單位編號，單位依出現順序編號。
- **審閱與公開**：管理頁 `/admin/abstracts` 可預覽每篇、按「公開」。只有公開的摘要會出現在 `/abstracts`；沒有任何公開的摘要時，選單、首頁與頁尾不顯示「摘要」與「瀏覽摘要」連結。聯絡人信箱永遠不會公開。
- **審查通過**：按「審查通過」會寄通知信給聯絡人；寄送失敗或尚未設定 SMTP 時會標示「通知信未寄出」，可補寄。與「公開」分開操作。清單也會以姓名比對，標示是否有作者報名年會。
- **摘要集**：管理頁的「列印全部／列印已公開」會開出 A4 版面（上下 2.54 cm、左右 3.18 cm，標題 16 pt 粗體、其餘 12 pt，標楷體與 Times New Roman，每篇一頁；列印的電腦要裝有標楷體），用瀏覽器「列印 → 另存為 PDF」即可。
- **修改**：繳交後會顯示並寄出摘要編號與摘要查詢碼；投稿者在 `/abstract/edit` 輸入這兩項即可修改，到 `abstract` 截止日為止。摘要類型與聯絡人不能改；送出後直接覆蓋，不留舊版本，並寄修改確認信。審查通過或公開後就不能修改，除非管理員先「取消通過」與「取消公開」。忘記查詢碼時，管理頁查得到。
- **修改意見**：在管理頁點「寄送修改意見」，填寫後會連同編號、查詢碼與修改網址寄給聯絡人；只保留最近一次的內容。需要先設定 SMTP。
- **搜尋**：`/abstracts` 可搜尋作者姓名、標題、摘要與關鍵字（多個詞以空白分隔，須全部符合），也可依摘要類型篩選。

## 目前部署：island（tsps.naturedb.org）

island 上已經有 tbia-specimen-annotation 的 Caddy 佔用 80/443，所以不使用本專案的 Caddy，而是接到它那邊：

- 程式在 `~/conf-reg`，以 `docker compose -f docker-compose.yml -f compose.island.yml up --build -d` 啟動。`compose.island.yml` 讓容器加入 `tbia-specimen-annotation_default` 網路（別名 `confreg`），不對外開埠。
- 站台設定在 `/etc/caddy/sites/conf-reg.caddy`，倉庫裡的副本是 `deploy/island/conf-reg.caddy`。修改後執行：
  `docker exec tbia-specimen-annotation-web-1 caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`
- `.env`：`COOKIE_SECURE=true`、`TRUSTED_PROXIES=1`、`DOMAIN=tsps.naturedb.org`。
- Cloudflare 橘色或灰色雲朵都可以。橘色時，Caddy 以 `CF-Connecting-IP` 當訪客 IP（只採信來自 Cloudflare 網段的連線，網段列在站台設定裡）。
- 更新：平常用下面的「用 GitHub Actions 部署」。要手動更新時，先備份 `data/`，再在伺服器 `git pull`；改到程式時再執行上面的啟動指令。只改 `conference.yaml` 不用重啟；改了 `.env` 要執行同一組 compose 檔的 `up -d` 重建容器，`restart` 不會重新讀取。舊資料庫缺少的欄位會在啟動時自動補上。

### 用 GitHub Actions 部署

`.github/workflows/ci.yml`：

- **檢查**：每個 PR 與 push 到 `main` 時自動執行，會 build、啟動並開啟主要頁面。
- **部署**：手動觸發。在 GitHub 的 Actions 選「檢查與部署」→ Run workflow，分支選 `main`。檢查通過後，以 SSH 執行伺服器上的 `deploy/island/deploy.sh`：試 build → 備份 `data/` → 更新程式並重新啟動 → 確認正常。啟動失敗時會自動退回原版本。

部署腳本的行為：

- 備份放在 `~/conf-reg-backups/deploy-日期-時間/`，保留最近 10 份，**內含個資**。備份與網站在同一台主機，不能取代定期的異地備份。
- 伺服器上有未提交的修改、分支不是 `main`，或版本比要部署的新時，會停止而不更新。
- 退回原版本時不會還原資料庫。
- 不會套用 `conf-reg.caddy` 的修改（與其他網站共用），要照上面的步驟手動更新。
- repo 是公開的，Actions 紀錄任何人都看得到，所以不會印出容器 log。失敗原因要到伺服器查看。

第一次使用前的設定：

1. 在伺服器先手動更新一次，讓 `~/conf-reg/deploy/island/deploy.sh` 存在。
2. 在自己的電腦產生部署專用的金鑰：`ssh-keygen -t ed25519 -N "" -C conf-reg-deploy -f conf-reg-deploy`
3. 在伺服器的 `~/.ssh/authorized_keys` 加一行，限定這把金鑰只能執行部署腳本（路徑與公鑰換成實際的內容）：
   `restrict,command="/home/使用者/conf-reg/deploy/island/deploy.sh" ssh-ed25519 AAAA... conf-reg-deploy`
4. 在 GitHub 的 Settings → Environments 建立 `production`，Deployment branches 限定 `main`，並加入 Environment secrets：

   | 名稱 | 內容 |
   | --- | --- |
   | `DEPLOY_SSH_KEY` | 私鑰 `conf-reg-deploy` 的完整內容 |
   | `DEPLOY_HOST` | 伺服器的位址（Cloudflare 橘色雲朵時不能填網域，要填主機實際的位址） |
   | `DEPLOY_USER` | 伺服器的使用者名稱（要能執行 docker） |
   | `DEPLOY_PORT` | SSH 埠，22 可省略 |
   | `DEPLOY_KNOWN_HOSTS` | `ssh-keyscan -p 埠 位址` 的輸出；請先與伺服器的主機金鑰核對 |

5. 設好後刪除自己電腦上的私鑰檔。

GitHub 的主機必須能連到伺服器的 SSH。如果 SSH 只開放特定 IP 或 VPN，這個方式不能直接使用。不要改用裝在 island 上的 self-hosted runner：公開 repo 的 PR 可能藉此在主機上執行程式。

## 資料與備份

- `data/registrations.sqlite3`：報名與摘要資料。
- `data/uploads/`：上傳的學生證、入會申請書與委託書，檔名為亂數。管理頁下載時，會自動改名成「報名編號-學生證.jpg」之類。

請定期備份整個 `data/` 資料夾。會後不再需要這些檔案時，可以從 `data/uploads/` 刪除。

## 上傳檢查

- 學生證、代理出席委託書：只收 JPG、PNG、PDF。入會申請書另收 Word 檔。
- 會同時檢查副檔名與檔案內容。
- 單一檔案 10 MB 以內。

## 防灌表

全部自架，不經過 Google、Cloudflare 等第三方，報名者資料不會外流。

- **圖片驗證碼**：5 位數字，可按「換一張」，全形數字也能接受。每張只能用一次，15 分鐘內有效。答案只以雜湊存在伺服器端。
- **誘餌欄位**：一般人看不到的欄位，機器填了就直接拒絕。
- **填表時間**：開頁不到 3 秒就送出，會要求再送一次。
- **IP 次數限制**：同一 IP 每 10 分鐘最多送出 30 次，每小時最多成功送出 30 筆（報名與摘要分開計算）。超過會顯示「送出次數過多」。可用 `.env` 的 `RATE_LIMIT_POSTS_PER_10MIN`、`RATE_LIMIT_SUCCESS_PER_HOUR` 調整。學校或研究室共用同一個對外 IP 時，可以調高。
- **查詢限制**：同一 IP 每 10 分鐘最多查詢會員狀態 60 次；查詢報名失敗 20 次就暫停；補發查詢碼最多申請 10 次，同一信箱每小時最多寄 3 封。
- **信箱驗證**：驗證碼 15 分鐘內有效，每組最多輸入 5 次；同一 IP 每 10 分鐘最多寄 30 封，同一信箱每小時最多 5 封。驗證後同一個瀏覽器 12 小時內不用再驗證。
- **管理頁登入限制**：同一 IP 每 10 分鐘登入失敗 10 次，就暫停登入，最多 10 分鐘後恢復。

**重要：** 前面有 Caddy 或 Nginx 時，`.env` 要設 `TRUSTED_PROXIES=1`。否則所有人都會被當成同一個 IP，很快就會被次數限制擋住。網站直接對外時保持 `0`，以免 IP 被偽造。

看不到圖片的使用者（例如視障者），報名表與摘要表上都有寫請來信請主辦單位協助。

## 目前沒有的功能

- 線上刷卡或金流：採轉帳，繳費說明寫在 yaml 的 `payment_info`。
- 審稿系統：沒有評分或審稿人分派；審閱後在管理頁按「公開」即可。
- 會員專區、入會、捐款與點數。
