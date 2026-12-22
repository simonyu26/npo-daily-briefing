"""以 gh 建立每日唯一的失敗通知；可注入假指令測試。"""
import datetime
import json
import os
import subprocess
try:
    from .gemini_status import DAILY_QUOTA_NOTICE
except ImportError:  # python scripts/notify_failure.py
    from gemini_status import DAILY_QUOTA_NOTICE


def notify(env=None, run=subprocess.run, now=None):
    env = os.environ if env is None else env
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    title = f'晨報 {now:%Y-%m-%d} 產生失敗'
    repo = env['GITHUB_REPOSITORY']
    result = run(['gh', 'issue', 'list', '--repo', repo, '--state', 'open', '--search', f'"{title}" in:title', '--limit', '100', '--json', 'number,title,body'], check=True, capture_output=True, text=True)
    url = f'{env.get("GITHUB_SERVER_URL", "https://github.com")}/{repo}/actions/runs/{env["GITHUB_RUN_ID"]}'
    quota = env.get('GEMINI_DAILY_QUOTA_EXHAUSTED') == 'true'
    for issue in json.loads(result.stdout):
        if issue['title'] != title:
            continue
        if quota and DAILY_QUOTA_NOTICE not in (issue.get('body') or ''):
            body = (issue.get('body') or '') + f'\n\n{DAILY_QUOTA_NOTICE}\n本次執行：{url}'
            run(['gh', 'issue', 'edit', str(issue['number']), '--repo', repo, '--body', body], check=True)
        return False
    try:
        steps = json.loads(env.get('STEP_RESULTS', '{}'))
        failed = [name for name, step in steps.items() if isinstance(step, dict) and step.get('outcome') == 'failure']
    except (ValueError, AttributeError):
        failed = []
    labels = {'schedule_check': '檢查今日晨報是否已在 main', 'checkout': '檢出程式碼庫', 'python': '設定 Python 環境', 'dependencies': '安裝必要依賴套件',
              'generate': '生成今日晨報', 'validate': '驗證發布閘門', 'publish': '提交並發布至 GitHub Pages'}
    names = '、'.join(labels.get(name, name) for name in failed) or '請查閱執行紀錄'
    body = f'失敗步驟：{names}\n\n執行連結：{url}'
    if quota:
        body += f'\n\n{DAILY_QUOTA_NOTICE}'
    run(['gh', 'issue', 'create', '--repo', repo, '--title', title, '--body', body], check=True)
    return True


if __name__ == '__main__':
    notify()
