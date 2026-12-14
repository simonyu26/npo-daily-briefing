"""每月檢查到期日；不讀取、不輸出筆記庫 token。"""
import datetime as dt
import json
import os
import subprocess


def check(env=None, run=subprocess.run, today=None):
    env = os.environ if env is None else env
    today = today or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    raw = env.get('VAULT_TOKEN_EXPIRES', '')
    if not raw:
        return False
    expires = dt.date.fromisoformat(raw)
    if (expires - today).days > 14:
        return False
    title = f'筆記庫典藏 token 即將到期（{expires}）'
    repo = env['GITHUB_REPOSITORY']
    result = run(['gh', 'issue', 'list', '--repo', repo, '--state', 'open', '--search', f'"{title}" in:title', '--json', 'title', '--limit', '100'], check=True, capture_output=True, text=True)
    if any(issue['title'] == title for issue in json.loads(result.stdout)):
        return False
    run(['gh', 'issue', 'create', '--repo', repo, '--title', title, '--body', '請更新 VAULT_PR_TOKEN，並將新的到期日填入 VAULT_TOKEN_EXPIRES。不要將 token 貼在 issue。'], check=True, capture_output=True, text=True)
    return True


if __name__ == '__main__':
    check()
