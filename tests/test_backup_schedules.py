"""用暫存 Git 倉庫與假日期驗證排程，不呼叫套件安裝、Gemini 或真的 gh。"""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import yaml

import generate_cloud_briefing as generator
from scripts.gemini_status import DAILY_QUOTA_NOTICE
from scripts import notify_failure

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / 'fixtures/schedule'
DATA = json.loads((Path(__file__).parent / 'fixtures/gemini/responses.json').read_text())
WORKFLOW = ROOT / '.github/workflows/daily_briefing.yml'


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, capture_output=True, check=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    remote, seed, worker = [tmp_path / name for name in ('remote.git', 'seed', 'worker')]
    git(tmp_path, 'init', '--bare', '--initial-branch=main', str(remote))
    seed.mkdir()
    git(seed, 'init', '--initial-branch=main')
    git(seed, 'config', 'user.name', '假排程測試')
    git(seed, 'config', 'user.email', 'fixture@example.invalid')
    (seed / 'README').write_text('假 main')
    git(seed, 'add', '.')
    git(seed, 'commit', '-m', '假基準')
    git(seed, 'remote', 'add', 'origin', str(remote))
    git(seed, 'push', 'origin', 'main')
    git(tmp_path, 'clone', str(remote), str(worker))
    bin_path = tmp_path / 'bin'
    bin_path.mkdir()
    shutil.copy(FIX / 'bin/date', bin_path / 'date')
    (bin_path / 'date').chmod(0o755)
    return SimpleNamespace(remote=remote, seed=seed, worker=worker, bin=bin_path, output=tmp_path / 'output')


def publish_today(repo):
    (repo.seed / 'archive').mkdir()
    shutil.copy(FIX / 'archived.html', repo.seed / 'archive/2026-12-21.html')
    git(repo.seed, 'add', '.')
    git(repo.seed, 'commit', '-m', '發布假今日晨報')
    git(repo.seed, 'push', 'origin', 'main')


def run_check(repo, event='schedule'):
    result = subprocess.run(['bash', str(ROOT / 'scripts/check_daily_schedule.sh')], cwd=repo.worker,
                            env={**os.environ, 'GITHUB_EVENT_NAME': event, 'GITHUB_OUTPUT': str(repo.output),
                                 'PATH': str(repo.bin) + os.pathsep + os.environ['PATH']}, capture_output=True, text=True)
    return result, repo.output.read_text() if repo.output.exists() else ''


def test_schedule_refreshes_main_after_checkout_and_skips_existing_archive(repo):
    publish_today(repo)
    assert not (repo.worker / 'archive/2026-12-21.html').exists()
    result, output = run_check(repo)
    assert result.returncode == 0
    assert result.stdout == '今日晨報已存在，略過\n'
    assert output == 'skip=true\n'
    assert git(repo.worker, 'status', '--porcelain') == ''


def test_schedule_without_archive_continues(repo):
    result, output = run_check(repo)
    assert result.returncode == 0 and output == 'skip=false\n'
    assert '略過' not in result.stdout


@pytest.mark.parametrize('exists', [False, True])
def test_dispatch_always_continues_even_if_archive_exists_and_remote_unavailable(repo, exists):
    if exists:
        publish_today(repo)
        git(repo.worker, 'pull', '--ff-only')
    git(repo.worker, 'remote', 'set-url', 'origin', str(repo.worker / '不存在的本機遠端'))
    result, output = run_check(repo, 'workflow_dispatch')
    assert result.returncode == 0 and output == 'skip=false\n'
    assert result.stdout == ''


def test_uncommitted_checkout_archive_does_not_count_as_main(repo):
    (repo.worker / 'archive').mkdir()
    shutil.copy(FIX / 'archived.html', repo.worker / 'archive/2026-12-21.html')
    result, output = run_check(repo)
    assert result.returncode == 0 and output == 'skip=false\n'


def test_main_fetch_failure_is_not_misreported_as_skip(repo):
    git(repo.worker, 'remote', 'set-url', 'origin', str(repo.worker / '不存在的本機遠端'))
    result, output = run_check(repo)
    assert result.returncode != 0 and output != 'skip=true\n'
    assert '今日晨報已存在' not in result.stdout


def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def test_every_post_check_step_is_guarded_including_failure_notification():
    data = workflow()
    assert data['concurrency'] == 'daily-briefing'
    steps = data['jobs']['build-and-publish']['steps']
    assert steps[0]['id'] == 'checkout' and steps[1]['id'] == 'schedule_check'
    assert steps[1]['run'] == 'bash scripts/check_daily_schedule.sh'
    rest = steps[2:]
    assert {step.get('id') for step in rest if step.get('id')} == {'python', 'dependencies', 'generate', 'validate', 'publish'}
    for step in rest:
        if step.get('id'):
            assert step['if'] == "steps.schedule_check.outputs.skip != 'true'"
        else:
            assert step['if'] == "failure() && steps.schedule_check.outputs.skip != 'true'"
    generate = next(step for step in rest if step.get('id') == 'generate')
    assert generate['env']['FORCE_REGENERATE'] == "${{ github.event.inputs.force_regenerate == 'true' && '1' || '' }}"
    assert generate['env']['TARGET_DATE'] == '${{ github.event.inputs.target_date }}'


def test_all_three_crons_are_taipei_weekdays_only():
    entries = workflow().get('on', workflow().get(True))['schedule']
    assert [entry['cron'] for entry in entries] == ['17 21 * * 0-4', '17 23 * * 0-4', '17 1 * * 1-5']
    week = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)  # UTC 週日
    actual = []
    for entry in entries:
        minute, hour, day, month, weekdays = entry['cron'].split()
        assert day == month == '*'
        low, high = map(int, weekdays.split('-'))
        local = []
        for offset in range(7):
            instant = week + dt.timedelta(days=offset, hours=int(hour), minutes=int(minute))
            if low <= (instant.weekday() + 1) % 7 <= high:
                local.append(instant.astimezone(ZoneInfo('Asia/Taipei')))
        assert {instant.weekday() for instant in local} == set(range(5))
        actual.append({instant.strftime('%H:%M') for instant in local})
    assert actual == [{'05:17'}, {'07:17'}, {'09:17'}]


def test_stage1_accepts_fenced_json_and_preserves_schema_validation(monkeypatch):
    calls = []
    def reply(*args, **kwargs):
        calls.append(args)
        return '```json\n' + json.dumps(DATA['selection']) + '\n```'
    monkeypatch.setattr(generator, '_call_gemini_with_retries', reply)
    pools = {key: DATA['candidates'] for key in ['intl', 'tw', 'jp']}
    selected = generator.select_best_candidates_with_flash('假值', pools, '假主題', [], generator.MODEL_PRIORITY_STAGE1)
    assert selected == {key: [DATA["candidates"][i] for i in DATA["selection"][key]] if key == "intl" else DATA["candidates"][DATA["selection"][key]] for key in pools}
    assert len(calls) == 1


def test_outer_handler_prints_traceback_only_for_non_gemini_errors(monkeypatch, capsys):
    monkeypatch.delenv('GITHUB_OUTPUT', raising=False)
    def fail(*args):
        raise ValueError('假資料處理失敗')
    monkeypatch.setattr(generator, '_generate_briefing', fail)
    with pytest.raises(ValueError):
        generator.main()
    captured = capsys.readouterr()
    assert 'Traceback' in captured.err and '假資料處理失敗' in captured.err
    assert captured.out.splitlines()[-1] == '本次 Gemini 請求數：0'
    def gemini_fail(*args):
        raise generator.GeminiSynthesisError('假合成失敗')
    monkeypatch.setattr(generator, '_generate_briefing', gemini_fail)
    with pytest.raises(generator.GeminiSynthesisError):
        generator.main()
    assert 'Traceback' not in capsys.readouterr().err


def test_daily_quota_reset_notice_in_log_and_issue(monkeypatch, capsys):
    assert DAILY_QUOTA_NOTICE == '每日額度用完，太平洋時間午夜重置（台北 15:00 或 16:00）'
    monkeypatch.setattr(generator, '_DAILY_QUOTA_EXHAUSTED', False)
    error = generator.gemini_http_error(429, json.dumps({'error': {'message': 'quota PerDay'}}))
    print(error)
    assert DAILY_QUOTA_NOTICE in capsys.readouterr().out
    bodies = []
    def run(command, **kwargs):
        if 'list' in command:
            return SimpleNamespace(stdout='[]')
        bodies.append(command[command.index('--body') + 1])
        return SimpleNamespace(stdout='')
    notify_failure.notify({'GEMINI_DAILY_QUOTA_EXHAUSTED': 'true', 'GITHUB_REPOSITORY': 'fixture/repo', 'GITHUB_RUN_ID': '1'}, run=run,
                          now=dt.datetime(2026, 12, 21, tzinfo=ZoneInfo('Asia/Taipei')))
    assert DAILY_QUOTA_NOTICE in bodies[0]
