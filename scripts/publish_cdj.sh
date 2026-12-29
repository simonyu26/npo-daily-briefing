#!/usr/bin/env bash
# One atomic data-only commit. Do not print diffs, filenames or remote details.
set -euo pipefail
fail() { echo "季刊發布：資料或設定有變更，安全停止"; exit 1; }
base=$(git rev-parse HEAD)
if [ -d data/journals/cdj ]; then
  git add -A -- data/journals/cdj/ >/dev/null 2>&1 || fail
fi
# Reject any other staged changes, even when manually invoked.
git diff --cached --quiet -- . ':(exclude)data/journals/cdj/' || fail
if git diff --cached --quiet; then
  echo "季刊發布：無變更"
  exit 0
fi
git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
  commit -m '更新社區發展季刊資料' >/dev/null 2>&1 || fail
for attempt in 1 2; do
  git fetch origin main >/dev/null 2>&1 || fail
  git diff --quiet "$base" origin/main -- config/cdj_exclusions.json data/journals/cdj/ scripts/collect_cdj.py scripts/publish_cdj.sh || fail
  git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' \
    pull --rebase origin main >/dev/null 2>&1 || { git rebase --abort >/dev/null 2>&1 || true; fail; }
  # Catch an update between fetch and pull. Only unrelated main changes may
  # be incorporated; never publish stale data after an exclusion update.
  git diff --quiet "$base" HEAD^ -- config/cdj_exclusions.json data/journals/cdj/ scripts/collect_cdj.py scripts/publish_cdj.sh || fail
  if git push origin HEAD:main >/dev/null 2>&1; then
    echo "季刊發布：成功"
    exit 0
  fi
done
fail
