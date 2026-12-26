"""全流程只用 tests/ 的來源、書目、AI 假回應與假 sleep。"""
import copy
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import generate_cloud_briefing as generator
from scripts.gemini_status import DAILY_QUOTA_NOTICE
from scripts.notify_failure import notify

ROOT = Path(__file__).parent.parent
DATA = json.loads((Path(__file__).parent / 'fixtures/gemini/responses.json').read_text())
DEFAULT = generator.MODEL_PRIORITY_STAGE1


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch):
    monkeypatch.setattr(generator, '_UNAVAILABLE_MODELS', set())
    monkeypatch.setattr(generator, '_GEMINI_REQUEST_COUNT', 0)
    monkeypatch.setattr(generator, '_DAILY_QUOTA_EXHAUSTED', False)
    monkeypatch.setattr(generator.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(generator.random, 'uniform', lambda *args: 0)
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    report = json.loads((Path(__file__).parent / 'fixtures/report.json').read_text())
    article = report['articles'][0]
    report['articles'] = [{**copy.deepcopy(article), 'titleOrig': 'Test article ' + key, 'titleZh': '測試主文 ' + key, 'url': article['url'] + '-' + key} for key in ['intl', 'intl2', 'tw', 'jp']]
    for i, art in enumerate(report['articles'], 1):
        art.update(code=f'FOC-{i}', refs=[])
    history = json.loads((Path(__file__).parent / 'fixtures/history.json').read_text())
    library = json.loads((Path(__file__).parent / 'fixtures/library.json').read_text())
    (tmp_path / 'daily_template_v2.html').write_text((ROOT / 'daily_template_v2.html').read_text())
    (tmp_path / 'verified_refs_library.json').write_text(json.dumps(library))
    (tmp_path / 'reported_history.json').write_text(json.dumps(history))
    monkeypatch.setattr(generator, '__file__', str(tmp_path / 'generate_cloud_briefing.py'))
    monkeypatch.setenv('GEMINI_API_KEY', '測試用假值')
    monkeypatch.setenv('TARGET_DATE', report['date'])
    monkeypatch.setenv('FORCE_REGENERATE', '1')
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'outputs'))
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)
    monkeypatch.setattr(generator, 'get_available_models', lambda key: list(DEFAULT))
    pools = {key: [dict(url=article['url'] + '-' + str(index), title='虛構候選-' + key + '-' + str(index), source='假 RSS', summary=article['full_text']) for index in range(2)]
             for key, article in zip(['intl', 'tw', 'jp'], [report['articles'][i] for i in (0, 2, 3)])}
    monkeypatch.setattr(generator, 'harvest_multi_sources', lambda *args, **kwargs: tuple(copy.deepcopy(pools[key]) for key in ['intl', 'tw', 'jp']))
    monkeypatch.setattr(generator, 'fetch_article_full_text', lambda url, summary: (summary, '假摘要'))
    monkeypatch.setattr(generator, 'fetch_academic_references_pair', lambda *args, **kwargs: ([], set(), set()))
    monkeypatch.setattr(generator, 'build_synthesis_prompt', lambda *args: '假合成提示')
    waits = []
    monkeypatch.setattr(generator.time, 'sleep', waits.append)
    monkeypatch.setattr(generator.random, 'uniform', lambda *args: 0)
    calls = []
    def install(replies):
        def post(url, **kwargs):
            payload = json.loads(kwargs['data'])
            stage = 'stage1' if payload['generationConfig']['temperature'] == 0.1 else 'synthesis'
            calls.append((stage, url.rsplit('/', 1)[1].split(':')[0], payload))
            value = replies(stage, len([call for call in calls if call[0] == stage]))
            if isinstance(value, Exception):
                raise value
            if isinstance(value, int):
                data = {'error': {'code': value, 'message': '假的 PerDay 每日額度不足' if value == 429 else '假的 high demand'}}
                return SimpleNamespace(status_code=value, text=json.dumps(data), headers={})
            data = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(value)}]}}]}
            return SimpleNamespace(status_code=200, text=json.dumps(data), headers={}, json=lambda: data)
        monkeypatch.setattr(generator, 'requests', SimpleNamespace(post=post))
    return SimpleNamespace(report=report, pools=pools, calls=calls, waits=waits, install=install, root=tmp_path,
        outputs=lambda: dict(line.split('=', 1) for line in (tmp_path / 'outputs').read_text().splitlines()))


@pytest.mark.parametrize('stage1_mode', ['normal', 'bad-format', 'daily-quota'])
def test_normal_and_stage1_fallback_keep_two_requests(pipeline, stage1_mode, monkeypatch, capsys):
    selection = DATA['selection'] if stage1_mode == 'normal' else {'intl': True, 'tw': 0, 'jp': 1} if stage1_mode == 'bad-format' else 429
    pipeline.install(lambda stage, count: selection if stage == 'stage1' else pipeline.report)
    selected = []
    original = generator.select_best_candidates_with_flash
    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        selected.append(copy.deepcopy(result))
        return result
    monkeypatch.setattr(generator, 'select_best_candidates_with_flash', capture)
    generator.main()
    assert [(stage, model) for stage, model, _ in pipeline.calls] == [('stage1', DEFAULT[0]), ('synthesis', DEFAULT[0])]
    assert len(selected) == 1
    assert pipeline.waits == []
    assert all(payload['generationConfig']['responseMimeType'] == 'application/json' for _, _, payload in pipeline.calls)
    prompt = pipeline.calls[0][2]['contents'][0]['parts'][0]['text']
    assert all('"' + region + '"' in prompt for region in ['intl', 'tw', 'jp'])
    assert (pipeline.root / 'index.html').exists()
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == '本次 Gemini 請求數：2'
    assert pipeline.outputs()['gemini_request_count'] == '2'
    assert pipeline.outputs()['gemini_daily_quota_exhausted'] == str(stage1_mode == 'daily-quota').lower()
    if stage1_mode == 'daily-quota':
        assert DAILY_QUOTA_NOTICE in output
    if stage1_mode != 'normal':
        assert all(selected[0][region] == (pipeline.pools[region][:2] if region == 'intl' else pipeline.pools[region][0]) for region in selected[0])
    else:
        assert all(selected[0][region] == ([pipeline.pools[region][i] for i in DATA['selection'][region]] if region == 'intl' else pipeline.pools[region][DATA['selection'][region]]) for region in selected[0])


def test_synthesis_keeps_three_retries_and_total_counter(pipeline, capsys):
    pipeline.install(lambda stage, count: DATA['selection'] if stage == 'stage1' else 503 if count <= 3 else pipeline.report)
    generator.main()
    assert [stage for stage, _, _ in pipeline.calls] == ['stage1'] + ['synthesis'] * 4
    assert [model for _, model, _ in pipeline.calls] == [DEFAULT[0]] * 5
    assert pipeline.waits == [20, 60, 120]
    assert capsys.readouterr().out.splitlines()[-1] == '本次 Gemini 請求數：5'


def test_daily_quota_failure_logs_outputs_and_issue_body(pipeline, capsys):
    pipeline.install(lambda *args: 429)
    with pytest.raises(generator.GeminiSynthesisError):
        generator.main()
    output = capsys.readouterr().out
    assert DAILY_QUOTA_NOTICE in output
    assert output.splitlines()[-1] == '本次 Gemini 請求數：4'
    assert pipeline.waits == []
    assert pipeline.outputs()['gemini_daily_quota_exhausted'] == 'true'
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout='[]')
    env = {'GITHUB_REPOSITORY': 'test/repo', 'GITHUB_RUN_ID': '123', 'GEMINI_DAILY_QUOTA_EXHAUSTED': pipeline.outputs()['gemini_daily_quota_exhausted'],
           'STEP_RESULTS': json.dumps({'generate': {'outcome': 'failure', 'outputs': {'private': '不得公開的假內容'}}})}
    assert notify(env, fake_run, now=datetime.datetime(2026, 12, 14))
    assert DAILY_QUOTA_NOTICE in calls[-1][-1]
    assert '不得公開的假內容' not in calls[-1][-1]


@pytest.mark.parametrize('already_noted', [False, True])
def test_existing_failure_issue_gets_quota_notice_without_duplicate(already_noted):
    calls = []
    body = '先前失敗通知' + ('\n' + DAILY_QUOTA_NOTICE if already_noted else '')
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps([{'number': 99, 'title': '晨報 2026-12-14 產生失敗', 'body': body}]))
    env = {'GITHUB_REPOSITORY': 'test/repo', 'GITHUB_RUN_ID': '123', 'GEMINI_DAILY_QUOTA_EXHAUSTED': 'true'}
    assert not notify(env, fake_run, now=datetime.datetime(2026, 12, 14))
    assert len(calls) == (1 if already_noted else 2)
    if not already_noted:
        assert calls[-1][:4] == ['gh', 'issue', 'edit', '99']
        assert calls[-1][-1].count(DAILY_QUOTA_NOTICE) == 1
        assert calls[-1][-1].startswith(body)


def test_main_clock_starts_before_generation_and_error_summary_is_last(monkeypatch, capsys):
    clock = [0]
    monkeypatch.setattr(generator.time, 'monotonic', lambda: clock[0])
    monkeypatch.delenv('GITHUB_OUTPUT', raising=False)
    def generate(deadline):
        clock[0] = 1490
        deadline.ensure_attempt(25)
    monkeypatch.setattr(generator, '_generate_briefing', generate)
    with pytest.raises(generator.GeminiDeadlineExceeded):
        generator.main()
    assert capsys.readouterr().out.splitlines()[-1] == '本次 Gemini 請求數：0'


def test_cli_without_credential_exits_nonzero_and_ends_with_count():
    env = dict(os.environ)
    for name in ['GEMINI_API_KEY', 'CONTACT_EMAIL', 'GITHUB_OUTPUT']:
        env.pop(name, None)
    result = subprocess.run([sys.executable, str(ROOT / 'generate_cloud_briefing.py')], env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-1] == '本次 Gemini 請求數：0'


def test_notification_workflow_passes_only_quota_flag():
    import yaml
    workflow = yaml.safe_load((ROOT / '.github/workflows/daily_briefing.yml').read_text())
    step = next(step for step in workflow['jobs']['build-and-publish']['steps'] if step.get('if', '').startswith('failure()'))
    assert step['env']['GEMINI_DAILY_QUOTA_EXHAUSTED'] == '${{ steps.generate.outputs.gemini_daily_quota_exhausted }}'


@pytest.mark.parametrize('invalid', [
    None, [], {'intl': 0},
    {'intl': [0,0], 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': [0,2], 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': [0], 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': [0,True], 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': [0,1], 'tw': True, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': [0,1], 'tw': 0, 'jp': 0, 'reasons': {'intl': '理由','tw':'理由','jp':' '}},
    {'intl': -1, 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': 2, 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': '1', 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': True, 'tw': 0, 'jp': 0, 'reasons': DATA['selection']['reasons']},
    {'intl': 1, 'tw': 0, 'jp': 0, 'reasons': {'intl': '理由'}},
    {'intl': 1, 'tw': 0, 'jp': 0, 'reasons': {'intl': ' ', 'tw': '理由', 'jp': '理由'}},
])
def test_invalid_stage1_json_falls_back_all_regions_without_model_switch(monkeypatch, invalid):
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        data = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(invalid)}]}}]}
        return SimpleNamespace(status_code=200, json=lambda: data)
    monkeypatch.setattr(generator, 'requests', SimpleNamespace(post=post))
    pools = {region: DATA['candidates'] for region in ['intl', 'tw', 'jp']}
    selected = generator.select_best_candidates_with_flash('假值', pools, '主題', [], DEFAULT)
    assert selected == {region: candidates[:2] if region == "intl" else candidates[0] for region, candidates in pools.items()}
    assert len(calls) == generator._GEMINI_REQUEST_COUNT == 1


def test_incomplete_pools_select_only_nonempty_regions(monkeypatch):
    calls = []
    def reply(*args, **kwargs):
        calls.append(args)
        return json.dumps({'intl':[1, 0], 'jp':1, 'reasons':{'intl':'理由','jp':'理由'}})
    monkeypatch.setattr(generator, '_call_gemini_with_retries', reply)
    result = generator.select_best_candidates_with_flash('假值', {'intl': DATA['candidates'], 'tw': [], 'jp': DATA['candidates']}, '主題', [], DEFAULT)
    assert result == {'intl': DATA['candidates'][::-1], 'tw':None, 'jp':DATA['candidates'][1]}
    assert len(calls) == 1
    assert generator.select_best_candidates_with_flash('假值', {}, '主題', [], DEFAULT) == {'intl': [], 'tw': None, 'jp': None}
    assert len(calls) == 1


def test_stage1_temporary_429_uses_one_retry_then_falls_back(monkeypatch):
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=429, headers={}, text=json.dumps({'error': {'message': 'temporary quota'}}))
    monkeypatch.setattr(generator, 'requests', SimpleNamespace(post=post))
    pools = {region: DATA['candidates'] for region in ['intl', 'tw', 'jp']}
    result = generator.select_best_candidates_with_flash('假值', pools, '主題', [], DEFAULT)
    assert result == {region: candidates[:2] if region == "intl" else candidates[0] for region, candidates in pools.items()}
    assert len(calls) == generator._GEMINI_REQUEST_COUNT == 2
    assert all(DEFAULT[0] in url for url in calls)
    assert generator._DAILY_QUOTA_EXHAUSTED is False


@pytest.mark.parametrize('raw', ['{"intl":', 'prefix ' + json.dumps(DATA['selection'])])
def test_stage1_rejects_truncated_or_unframed_invalid_json(monkeypatch, raw):
    calls = []
    def post(url, **kwargs):
        calls.append(url)
        data = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': raw}]}}]}
        return SimpleNamespace(status_code=200, json=lambda: data)
    monkeypatch.setattr(generator, 'requests', SimpleNamespace(post=post))
    pools = {region: DATA['candidates'] for region in ['intl', 'tw', 'jp']}
    assert generator.select_best_candidates_with_flash('假值', pools, '主題', [], DEFAULT) == {region: candidates[:2] if region == "intl" else candidates[0] for region, candidates in pools.items()}
    assert len(calls) == 1 and generator._GEMINI_REQUEST_COUNT == 1


def test_stage1_single_intl_candidate_is_valid(monkeypatch):
    calls = []
    def reply(*args, **kwargs):
        calls.append(args)
        return json.dumps({'intl':[0], 'reasons':{'intl':'理由'}})
    monkeypatch.setattr(generator, '_call_gemini_with_retries', reply)
    result = generator.select_best_candidates_with_flash('假值', {'intl': DATA['candidates'][:1]}, '主題', [], DEFAULT)
    assert result == {'intl':DATA['candidates'][:1], 'tw':None, 'jp':None}
    assert len(calls)==1
