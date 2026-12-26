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
    evidence = tmp_path / '.grounding' / (data['date'] + '.json')
    evidence.parent.mkdir(exist_ok=True)
    evidence.write_text(json.dumps({'report': data, 'history': history, 'library': library}))
    return artifact


def verify(artifact):
    evidence = next((artifact.parent / '.grounding').glob('*.json'))
    return main(['--evidence', str(evidence), str(artifact)])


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
    assert verify(artifact) == 0


def test_valid_original_and_translation(tmp_path, inputs):
    report, history, library = inputs
    checked = validate_report(report, history, library)
    bullet = checked['articles'][0]['bullets'][0]
    assert bullet['quote'] == report['articles'][0]['bullets'][0]['quote']
    assert bullet['quoteZh'] == '捐款人一起建立信任。'
    artifact = render(tmp_path, checked, history, library)
    assert '中譯：${escapeHtml(b.quoteZh)}' in artifact.read_text()
    assert verify(artifact) == 0


@pytest.mark.parametrize('field,value', [('url', 'https://news.test/old'), ('doi', 'https://doi.org/10.1234/old'), ('titleOrig', 'Old article')])
@pytest.mark.parametrize('reference', [False, True])
def test_duplicates_rejected(inputs, field, value, reference):
    report, history, library = inputs
    item = report['articles'][0]['refs'][0] if reference else report['articles'][0]
    item[field] = value
    with pytest.raises(ValueError, match='重複'):
        validate_report(report, history, library)


def test_five_articles(inputs):
    report, history, library = inputs
    report['articles'] *= 5
    with pytest.raises(ValueError, match='篇數'):
        validate_report(report, history, library)


def test_reference_exclusion_and_library(tmp_path, inputs):
    report, history, library = inputs
    report['articles'][0]['refs'] = [{'titleOrig': 'Invented paper'}, library[0]]
    checked = validate_report(report, history, library)
    assert checked['articles'][0]['refs'] == [library[0]]
    artifact = render(tmp_path, checked, history, library)
    assert '今日已排除 1 筆' in artifact.read_text()
    assert verify(artifact) == 0


def test_same_day_force_regenerate(tmp_path, monkeypatch, inputs):
    report, history, library = inputs
    monkeypatch.setenv('FORCE_REGENERATE', '1')
    history.append({'date_reported': report['date'], 'url': report['articles'][0]['url']})
    checked = validate_report(report, history, library)
    assert verify(render(tmp_path, checked, history, library)) == 0


def test_invalid_html_returns_nonzero(tmp_path):
    artifact = tmp_path / 'bad.html'
    artifact.write_text('')
    assert main(['--evidence', str(tmp_path / 'missing.json'), str(artifact)]) == 1


@pytest.mark.parametrize('existing', [False, True])
def test_failure_notification_fake_gh(existing):
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps([{'title': '晨報 2026-12-10 產生失敗'}] if existing else []))
    env = {'GITHUB_REPOSITORY': 'test/repo', 'GITHUB_RUN_ID': '123', 'STEP_RESULTS': json.dumps({'generate': {'outcome': 'success'}, 'validate': {'outcome': 'failure', 'outputs': {'private': '不應出現在通知'}}, 'skipped-step': {'outcome': 'skipped'}, 'cancelled-step': {'outcome': 'cancelled'}})}
    assert notify(env, run=fake_run, now=datetime.datetime(2026, 12, 10)) == (not existing)
    assert len(calls) == (1 if existing else 2)
    if not existing:
        assert 'https://github.com/test/repo/actions/runs/123' in calls[1][-1]
        assert '驗證發布閘門' in calls[1][-1]
        assert 'generate' not in calls[1][-1]
        assert '不應出現在通知' not in calls[1][-1]
        assert 'outcome' not in calls[1][-1]
        assert 'skipped-step' not in calls[1][-1]
        assert 'cancelled-step' not in calls[1][-1]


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


@pytest.mark.parametrize('mode', ['five', 'duplicate', 'broken'])
def test_cli_hard_failures(tmp_path, inputs, mode):
    report, history, library = inputs
    checked = validate_report(report, history, library)
    if mode == 'five':
        checked['articles'] *= 5
    elif mode == 'duplicate':
        checked['articles'][0]['url'] = history[0]['url']
    artifact = render(tmp_path, checked, history, library)
    if mode == 'broken':
        artifact.write_text(artifact.read_text().replace('const ARTICLES =', 'const BROKEN ='))
    assert verify(artifact) == 1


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
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'fake-actions-output'))
    monkeypatch.setattr(generator, 'get_available_models', lambda key: [])
    source = {'url': report['articles'][0]['url'], 'title': 'Test article', 'source': '假 RSS', 'summary': report['articles'][0]['full_text']}
    def fake_harvest(records, **kwargs):
        assert all(r['date_reported'] < report['date'] for r in records)
        return ([copy.deepcopy(source)],
                [{**source, 'url': source['url'] + '-tw', 'title': source['title'] + ' TW'}],
                [{**source, 'url': source['url'] + '-jp', 'title': source['title'] + ' JP'}])
    monkeypatch.setattr(generator, 'harvest_multi_sources', fake_harvest)
    budgets = []
    def fake_selection(key, candidates, *args, **kwargs):
        budgets.append(kwargs['retry_budget'])
        return {region: pool[0] for region, pool in candidates.items()}
    monkeypatch.setattr(generator, 'select_best_candidates_with_flash', fake_selection)
    monkeypatch.setattr(generator, 'fetch_article_full_text', lambda url, summary: (summary, '假 RSS 摘要'))
    monkeypatch.setattr(generator, 'fetch_academic_references_pair', lambda *args, **kwargs: ([], set(), set()))
    monkeypatch.setattr(generator, 'build_synthesis_prompt', lambda *args: '假提示')
    def fake_synthesis(*args, **kwargs):
        assert len(budgets) == 1
        assert isinstance(kwargs['retry_budget'], generator.GeminiRetryBudget)
        assert all(budget is budgets[0] for budget in budgets)
        assert budgets[0] is not kwargs['retry_budget']
        assert budgets[0].max_wait == 180 and budgets[0].delays == (20,)
        assert kwargs['retry_budget'].max_wait == 720
        assert all(budget.deadline is kwargs['retry_budget'].deadline for budget in budgets)
        model_report = copy.deepcopy(report)
        model_report['articles'] = [{**copy.deepcopy(report['articles'][0]), 'code':f'FOC-{i}', 'refs':[]} for i in range(1,4)]
        return json.dumps(model_report)
    monkeypatch.setattr(generator, 'call_gemini_synthesis', fake_synthesis)
    generator.main()
    artifact = tmp_path / 'index.html'
    assert verify(artifact) == 0
    assert artifact.read_text() == (tmp_path / 'archive' / f'{report["date"]}.html').read_text()
    assert_no_source_leak(artifact.read_text(), report)
    evidence = json.loads((tmp_path / '.grounding' / f'{report["date"]}.json').read_text())
    assert evidence['report']['articles'][0]['full_text'] == report['articles'][0]['full_text']
    assert evidence['history'] == history
    assert evidence['library'] == library
    final_history = json.loads((tmp_path / 'reported_history.json').read_text())
    assert not any(r.get('title_orig') == '先前同日版本' for r in final_history)
    assert history[0] in final_history


def assert_no_source_leak(rendered, report):
    source = report['articles'][0]['full_text']
    quote = report['articles'][0]['bullets'][0].get('quote') or ''
    from validate_report_grounding import normalize_quote
    for sentence in source.split('. '):
        normalized = normalize_quote(sentence)
        if normalized and normalized not in normalize_quote(quote):
            assert sentence not in rendered
    assert source not in rendered
    assert 'full_text' not in rendered
    assert 'grounding-evidence' not in rendered


def test_source_evidence_stays_runtime_only(tmp_path, inputs):
    report, history, library = inputs
    history[0]['internal_marker'] = '歷史核驗私有欄位'
    library.append({'titleOrig': '核驗文獻庫專用哨兵'})
    checked = validate_report(report, history, library)
    artifact = render(tmp_path, checked, history, library)
    rendered = artifact.read_text()
    assert_no_source_leak(rendered, report)
    assert 'Donors  build trust together.' in rendered
    assert '歷史核驗私有欄位' not in rendered
    assert '核驗文獻庫專用哨兵' not in rendered
    assert verify(artifact) == 0
    assert '.grounding/' in (ROOT / '.gitignore').read_text().splitlines()
    assert 'full_text' in checked['articles'][0]  # 投影不得破壞核驗資料。


def test_footer_only_replaces_final_body_close(tmp_path, inputs):
    report, history, library = inputs
    checked = validate_report(report, history, library)
    artifact = render(tmp_path, checked, history, library)
    template = tmp_path / 'template.html'
    template.write_text(template.read_text().replace('<head>', '<head><!-- 文字裡的 </body> 必須保留 -->', 1))
    artifact.write_text(generator.render_html_template(template, checked, history))
    rendered = artifact.read_text()
    assert '文字裡的 </body> 必須保留' in rendered
    assert rendered.count('<footer id="grounding-exclusions">') == 1
    assert rendered.rfind('grounding-exclusions') < rendered.rfind('</body>')
    assert verify(artifact) == 0


@pytest.mark.parametrize('mode', ['missing', 'invalid', 'mismatch', 'embedded'])
def test_gate_requires_valid_private_evidence(tmp_path, inputs, mode):
    report, history, library = inputs
    artifact = render(tmp_path, validate_report(report, history, library), history, library)
    evidence = next((tmp_path / '.grounding').glob('*.json'))
    if mode == 'missing':
        evidence.unlink()
    elif mode == 'invalid':
        evidence.write_text('{invalid')
    elif mode == 'mismatch':
        artifact.write_text(artifact.read_text().replace('Test article', 'Changed article'))
    else:
        artifact.write_text(artifact.read_text().replace('</body>', '<script id="grounding-evidence"></script></body>'))
    assert main(['--evidence', str(evidence), str(artifact)]) == 1


def test_missing_quote_counts_with_other_exclusions_and_is_idempotent(tmp_path, inputs):
    report, history, library = inputs
    report['exclusions'] = ['未找到合格延伸文獻']
    bullet = report['articles'][0]['bullets'][0]
    report['articles'][0]['bullets'] = [
        {**bullet, 'quote': NO_QUOTE, 'quoteZh': '不應保留'},
        {**bullet, 'quote': 'Invalid fixture quotation'},
        copy.deepcopy(bullet),
    ]
    checked = validate_report(report, history, library)
    reason = '引句無法在來源文字找到'
    assert checked['exclusions'] == ['未找到合格延伸文獻', reason, reason]
    assert validate_report(checked, history, library) == checked
    assert verify(render(tmp_path, checked, history, library)) == 0
