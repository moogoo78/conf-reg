#!/bin/sh
# 讓掛載進來的 /data 可由 app 使用者寫入，再以非 root 身分啟動
set -e
mkdir -p /data/uploads
# PUID/PGID：讓 data/ 的擁有者與主機使用者相同，方便備份與清除
PUID="${PUID:-10001}"; PGID="${PGID:-10001}"
chown -R "$PUID:$PGID" /data
exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
