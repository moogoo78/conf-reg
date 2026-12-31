#!/usr/bin/env bash
# 在 island 上更新 conf-reg：備份 data/ → 更新程式 → 重新 build → 確認正常，失敗就退回原版本。
# 由 GitHub Actions 經 SSH 呼叫（authorized_keys 的 command= 限定只能執行這支），也可手動執行：
#   ~/conf-reg/deploy/island/deploy.sh <commit 的完整 SHA>
# 注意：輸出會出現在公開的 Actions 紀錄，不要在這裡印出容器 log、.env 或任何個資。
set -euo pipefail
umask 022   # 程式與 conference/ 要讓容器內的使用者讀得到

APP_DIR="${APP_DIR:-$HOME/conf-reg}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/conf-reg-backups}"
KEEP_BACKUPS="${KEEP_BACKUPS:-10}"

say() { echo "==> $*"; }
die() { echo "錯誤：$*" >&2; exit 1; }
compose() { docker compose -f docker-compose.yml -f compose.island.yml "$@"; }
start() { compose up --build -d --wait --wait-timeout 120 >/dev/null 2>&1; }

backup() (   # 用子 shell，讓較嚴的權限只影響備份
  umask 077
  dir="$BACKUP_DIR/deploy-$(date +%Y%m%d-%H%M%S)"
  # 由 backup || die 呼叫時 set -e 不會生效，所以每一步都要自己檢查
  mkdir -p "$dir" || return 1
  # 資料庫是 WAL 模式，不能直接複製檔案，用 SQLite 的 backup 功能。先備份資料庫再備份上傳檔，檔案才不會少
  compose exec -T app python - > "$dir/registrations.sqlite3" <<'PY' || return 1
import os, shutil, sqlite3, sys, tempfile
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "backup.sqlite3")
    src, dst = sqlite3.connect("file:/data/registrations.sqlite3?mode=ro", uri=True), sqlite3.connect(path)
    src.backup(dst)
    if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        sys.exit("備份檔檢查失敗")
    dst.close()
    with open(path, "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer)
PY
  compose exec -T app tar -C /data -czf - uploads > "$dir/uploads.tar.gz" || return 1
  [ -s "$dir/registrations.sqlite3" ] && [ -s "$dir/uploads.tar.gz" ] || return 1
  # 只清理這支腳本自己建立的備份
  find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name 'deploy-*' | sort | head -n "-$KEEP_BACKUPS" | xargs -r rm -rf --
)

rollback() {
  local old="$1"
  say "部署失敗，退回 ${old:0:7}"
  git reset -q --keep "$old" || die "無法退回原版本，請立即到伺服器處理"
  start || die "退回後仍無法啟動，請立即到伺服器處理"
  die "已退回 ${old:0:7}，網站以原版本運作。原因請在伺服器用 docker compose logs 查看"
}

main() {
  local sha="${SSH_ORIGINAL_COMMAND:-${1:-}}"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "請指定 commit 的完整 SHA"

  cd "$APP_DIR"
  exec 9>"$HOME/.conf-reg-deploy.lock"
  flock -n 9 || die "另一次部署正在進行"

  [ "$(git symbolic-ref --short -q HEAD)" = main ] || die "伺服器上的分支不是 main"
  [ -z "$(git status --porcelain --untracked-files=no)" ] || die "伺服器上有未提交的修改，請先到伺服器處理"
  git fetch -q origin main
  git merge-base --is-ancestor "$sha" origin/main || die "這個 commit 不在 main 上"
  local old
  old="$(git rev-parse HEAD)"
  git merge-base --is-ancestor "$old" "$sha" || die "伺服器的版本比指定的 commit 新，或兩者已分歧"
  say "目前 ${old:0:7}，更新到 ${sha:0:7}"

  # conference/ 一更新就生效，所以先確認 build 得起來，再動到網站
  say "試 build"
  git archive "$sha" | docker build -q - >/dev/null 2>&1 || die "build 失敗，網站沒有變動"

  say "備份 data/"
  backup || die "備份失敗，網站沒有變動"

  say "更新並重新啟動"
  if ! git merge -q --ff-only "$sha" || ! start; then
    rollback "$old"
  fi

  if ! git diff --quiet "$old" "$sha" -- deploy/island/conf-reg.caddy; then
    say "注意：conf-reg.caddy 有修改，不會自動套用，請依 README 手動更新並 reload"
  fi
  say "完成：$(git rev-parse --short HEAD)"
}

# 包成函式，執行途中 git 更新這個檔案才不會影響正在跑的內容
main "$@"; exit
