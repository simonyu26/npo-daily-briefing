"""以 gh 建立每日唯一的失敗通知；可注入假指令測試。"""
import datetime
import json
import os
import subprocess


def notify(env=None, run=subprocess.run, now=None):
    env = os.environ if env is None else env
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    title = f'晨報 {now:%Y-%m-%d} 產生失敗'
    repo = env['GITHUB_REPOSITORY']
    result = run(['gh', 'issue', 'list', '--repo', repo, '--state', 'open', '--search', f'"{title}" in:title', '--limit', '100', '--json', 'title'], check=True, capture_output=True, text=True)
    if any(issue['title'] == title for issue in json.loads(result.stdout)):
        return False
    url = f'{env.get("GITHUB_SERVER_URL", "https://github.com")}/{repo}/actions/runs/{env["GITHUB_RUN_ID"]}'
    body = f'失敗步驟：{env.get("FAILED_STEPS", "請查閱執行紀錄")}\n\n執行連結：{url}'
    run(['gh', 'issue', 'create', '--repo', repo, '--title', title, '--body', body], check=True)
    return True


if __name__ == '__main__':
    notify()
