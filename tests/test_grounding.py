import copy
import datetime
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import generate_cloud_briefing as generator
from validate_report_grounding import NO_QUOTE, check_html, main, validate_report
from scripts.notify_failure import notify

FIXTURES = Path(__file__).parent / 'fixtures'
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def inputs():
    return tuple(json.loads((FIXTURES / name).read_text()) for name in ['report.json', 'history.json', 'library.json'])


def render(tmp_path, data, history, library):
    # 真正模板只讀；產出與證據全部留在測試暫存目錄。
    template = tmp_path / 'template.html'
    template.write_text((ROOT / 'daily_template_v2.html').read_text())
    (tmp_path / 'verified_refs_library.json').write_text(json.dumps(library))
    artifact = tmp_path / 'index.html'
    artifact.write_text(generator.render_html_template(template, data, history))
    return artifact


@pytest.mark.parametrize('quote', [None, '', 'A fabricated quotation'])
def test_invalid_quotes(tmp_path, inputs, quote):
    report, history, library = inputs
    bullet = report['articles'][0]['bullets'][0]
    bullet['quote'] = quote
    if quote is None:
        report['articles'][0]['bullets'] = [copy.deepcopy(bullet) for _ in range(15)]
    # 真正執行原先存在兩層補值的函式。
    selected = {'url': 'https://news.test/a', 'title': 'Test article', 'source': '測試', 'full_text': report['articles'][0]['full_text']}
    generator.enforce_grounding_and_sanitize(report, [selected], [[]], report['date'])
    checked = validate_report(report, history, library)
    assert all(b['quote'] == NO_QUOTE for b in checked['articles'][0]['bullets'])
    assert 'quoteZh' not in checked['articles'][0]['bullets'][0]
    artifact = render(tmp_path, checked, history, library)
    assert NO_QUOTE in artifact.read_text()
    assert main([str(artifact)]) == 0


def test_valid_original_and_translation(tmp_path, inputs):
    report, history, library = inputs
    checked = validate_report(report, history, library)
    bullet = checked['articles'][0]['bullets'][0]
    assert bullet['quote'] == report['articles'][0]['bullets'][0]['quote']
    assert bullet['quoteZh'] == '捐款人一起建立信任。'
    artifact = render(tmp_path, checked, history, library)
    assert '中譯：${escapeHtml(b.quoteZh)}' in artifact.read_text()
    assert main([str(artifact)]) == 0


@pytest.mark.parametrize('field,value', [('url', 'https://news.test/old'), ('doi', 'https://doi.org/10.1234/old'), ('titleOrig', 'Old article')])
@pytest.mark.parametrize('reference', [False, True])
def test_duplicates_rejected(inputs, field, value, reference):
    report, history, library = inputs
    item = report['articles'][0]['refs'][0] if reference else report['articles'][0]
    item[field] = value
    with pytest.raises(ValueError, match='重複'):
        validate_report(report, history, library)


def test_four_articles(inputs):
    report, history, library = inputs
    report['articles'] *= 4
    with pytest.raises(ValueError, match='篇數'):
        validate_report(report, history, library)


def test_reference_exclusion_and_library(tmp_path, inputs):
    report, history, library = inputs
    report['articles'][0]['refs'] = [{'titleOrig': 'Invented paper'}, library[0]]
    checked = validate_report(report, history, library)
    assert checked['articles'][0]['refs'] == [library[0]]
    artifact = render(tmp_path, checked, history, library)
    assert '今日已排除 1 筆' in artifact.read_text()
    assert main([str(artifact)]) == 0


def test_same_day_force_regenerate(tmp_path, monkeypatch, inputs):
    report, history, library = inputs
    monkeypatch.setenv('FORCE_REGENERATE', '1')
    history.append({'date_reported': report['date'], 'url': report['articles'][0]['url']})
    checked = validate_report(report, history, library)
    assert main([str(render(tmp_path, checked, history, library))]) == 0


def test_invalid_html_returns_nonzero(tmp_path):
    artifact = tmp_path / 'bad.html'
    artifact.write_text('')
    assert main([str(artifact)]) == 1


@pytest.mark.parametrize('existing', [False, True])
def test_failure_notification_fake_gh(existing):
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps([{'title': '晨報 2026-12-10 產生失敗'}] if existing else []))
    env = {'GITHUB_REPOSITORY': 'test/repo', 'GITHUB_RUN_ID': '123', 'FAILED_STEPS': '驗證失敗'}
    assert notify(env, run=fake_run, now=datetime.datetime(2026, 12, 10)) == (not existing)
    assert len(calls) == (1 if existing else 2)
    if not existing:
        assert 'https://github.com/test/repo/actions/runs/123' in calls[1][-1]


def test_configuration_and_optional_contact(monkeypatch):
    monkeypatch.delenv('CONTACT_EMAIL', raising=False)
    spec = importlib.util.spec_from_file_location('without_contact', ROOT / 'generate_cloud_briefing.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.academic_url('https://api.test/works') == 'https://api.test/works'
    assert 'mailto:' not in module.ACADEMIC_API_HEADERS['User-Agent']
    assert all('1.5' not in model for model in module.MODEL_PRIORITY_STAGE1 + module.MODEL_PRIORITY_SYNTHESIS)
    workflow = (ROOT / '.github/workflows/daily_briefing.yml').read_text()
    assert workflow.index('python validate_report_grounding.py') < workflow.index('git commit')
    for value in ['concurrency: daily-briefing', '17 21 * * 0-4', 'issues: write', 'if: failure()', 'git pull --rebase origin main', 'for attempt in 1 2', 'TZ=Asia/Taipei date']:
        assert value in workflow


@pytest.mark.parametrize('mode', ['four', 'duplicate', 'broken'])
def test_cli_hard_failures(tmp_path, inputs, mode):
    report, history, library = inputs
    checked = validate_report(report, history, library)
    if mode == 'four':
        checked['articles'] *= 4
    elif mode == 'duplicate':
        checked['articles'][0]['url'] = history[0]['url']
    artifact = render(tmp_path, checked, history, library)
    if mode == 'broken':
        artifact.write_text(artifact.read_text().replace('const ARTICLES =', 'const BROKEN ='))
    assert main([str(artifact)]) == 1


def test_pipeline_fake_rss_gemini_and_history(tmp_path, monkeypatch, inputs):
    report, history, library = inputs
    (tmp_path / 'daily_template_v2.html').write_text((ROOT / 'daily_template_v2.html').read_text())
    (tmp_path / 'verified_refs_library.json').write_text(json.dumps(library))
    history.append({'date_reported': report['date'], 'url': report['articles'][0]['url'], 'title_orig': '先前同日版本'})
    (tmp_path / 'reported_history.json').write_text(json.dumps(history))
    monkeypatch.setattr(generator, '__file__', str(tmp_path / 'generate_cloud_briefing.py'))
    monkeypatch.setenv('GEMINI_API_KEY', '測試用假值')
    monkeypatch.setenv('TARGET_DATE', report['date'])
    monkeypatch.setenv('FORCE_REGENERATE', '1')
    monkeypatch.setattr(generator, 'get_available_models', lambda key: [])
    source = {'url': report['articles'][0]['url'], 'title': 'Test article', 'source': '假 RSS', 'summary': report['articles'][0]['full_text']}
    def fake_harvest(records, **kwargs):
        assert all(r['date_reported'] < report['date'] for r in records)
        return ([copy.deepcopy(source)], [copy.deepcopy(source)], [copy.deepcopy(source)])
    monkeypatch.setattr(generator, 'harvest_multi_sources', fake_harvest)
    monkeypatch.setattr(generator, 'select_best_candidate_with_flash', lambda key, candidates, *args, **kwargs: candidates[0])
    monkeypatch.setattr(generator, 'fetch_article_full_text', lambda url, summary: (summary, '假 RSS 摘要'))
    monkeypatch.setattr(generator, 'fetch_academic_references_pair', lambda *args, **kwargs: ([], set(), set()))
    monkeypatch.setattr(generator, 'build_synthesis_prompt', lambda *args: '假提示')
    monkeypatch.setattr(generator, 'call_gemini_synthesis', lambda *args, **kwargs: json.dumps(report))
    generator.main()
    artifact = tmp_path / 'index.html'
    assert main([str(artifact)]) == 0
    assert artifact.read_text() == (tmp_path / 'archive' / f'{report["date"]}.html').read_text()
    final_history = json.loads((tmp_path / 'reported_history.json').read_text())
    assert not any(r.get('title_orig') == '先前同日版本' for r in final_history)
    assert history[0] in final_history
