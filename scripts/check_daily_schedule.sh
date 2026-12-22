#!/usr/bin/env bash
# 不需要安裝套件或服務金鑰；在 workflow concurrency 鎖內核對最新 main。
set -euo pipefail

skip=false
if [[ "${GITHUB_EVENT_NAME:-}" == schedule ]]; then
  git fetch --quiet --no-tags origin main:refs/remotes/origin/main
  today="$(TZ=Asia/Taipei date +'%Y-%m-%d')"
  if git cat-file -e "refs/remotes/origin/main:archive/$today.html" 2>/dev/null; then
    echo '今日晨報已存在，略過'
    skip=true
  fi
fi
printf 'skip=%s\n' "$skip" >> "$GITHUB_OUTPUT"
