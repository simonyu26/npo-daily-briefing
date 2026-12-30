"""只使用虛構 fixture；驗證合成模型切換以及最終發布閘門一致。"""
import copy
import json
from pathlib import Path

import pytest
import generate_cloud_briefing as generator
from validate_report_grounding import validate_report

FIXTURES = Path(__file__).parent / 'fixtures'
CASES = json.loads((FIXTURES / 'content_quality/cases.json').read_text())
REPORT = json.loads((FIXTURES / 'report.json').read_text())


@pytest.mark.parametrize('case', CASES['short_titles'])
def test_short_title_never_splits_words_or_numbers(case):
    report = copy.deepcopy(REPORT)
    article = report['articles'][0]
    article.update(shortTitle=case['short'], titleZh=case['long'])
    source = {'title': '測試來源', 'url': 'https://example.invalid/article', 'source': '假來源'}
    generator.enforce_grounding_and_sanitize(report, [source], [[]], report['date'])
    assert article['shortTitle'] == case['expected']


@pytest.mark.parametrize('text', CASES['invalid_bullets'])
def test_content_heading_quality_in_both_checks(text):
    report = copy.deepcopy(REPORT)
    article = report['articles'][0]
    article.update(code='FOC-1', refs=[])
    article['bullets'][0]['text'] = text
    assert generator._validate_synthesis_schema(report, [0]) == (False, '論點小標缺少實質內容')
    with pytest.raises(ValueError, match='論點小標缺少實質內容'):
        validate_report(report, [], [])


@pytest.mark.parametrize('field', ['point', 'value', 'deep'])
@pytest.mark.parametrize('text', CASES['invalid_analyses'])
def test_internal_code_only_rejected_in_reference_analysis(field, text):
    report = copy.deepcopy(REPORT)
    article = report['articles'][0]
    article['code'] = 'FOC-1'
    ref = article['refs'][0]
    ref['code'] = 'REF-1A'
    ref[field] = text
    assert generator._validate_synthesis_schema(report, [1]) == (False, '文獻評析包含內部代號')
    with pytest.raises(ValueError, match='文獻評析包含內部代號'):
        validate_report(report, [], [])
    ref[field] = '與「測試主文」的實務關聯。'
    assert generator._validate_synthesis_schema(report, [1]) == (True, 'OK')
    assert validate_report(report, [], [])['articles'][0]['refs'][0]['code'] == 'REF-1A'


@pytest.mark.parametrize('problem', ['heading', 'reference'])
def test_quality_failure_uses_existing_model_route(monkeypatch, capsys, problem):
    good = copy.deepcopy(REPORT)
    art = good['articles'][0]
    art['code'] = 'FOC-1'
    art['refs'][0]['code'] = 'REF-1A'
    bad = copy.deepcopy(good)
    if problem == 'heading':
        bad['articles'][0]['bullets'][0]['text'] = '【論點 1】不得印出的假資料'
    else:
        bad['articles'][0]['refs'][0]['deep'] = 'FOC-9 不得印出的假資料'
    calls = []
    def fake_call(key, model, prompt, budget, **kwargs):
        calls.append(model)
        return json.dumps(bad if len(calls) == 1 else good)
    monkeypatch.setattr(generator, '_call_gemini_with_retries', fake_call)
    monkeypatch.setattr(generator, '_UNAVAILABLE_MODELS', set())
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)
    models = ['gemini-3.8-flash', 'gemini-flash-latest']
    assert json.loads(generator.call_gemini_synthesis('假值', '假提示', models, ref_counts=[1])) == good
    assert calls == models
    log = capsys.readouterr().out
    assert 'INVALID_SCHEMA' in log
    assert '不得印出的假資料' not in log


def test_prompt_has_substantive_heading_and_reader_facing_reference_instruction():
    source = {'source_region': 'intl', 'slot_region': 'intl', 'source': '假來源',
              'url': 'https://example.invalid/a', 'title': '假文章'}
    prompt = generator.build_synthesis_prompt('2026-12-28', '星期一', '測試', [source], [[]])
    assert '【資源配置與服務成效】' in prompt
    assert '"text": "【論點 1】' not in prompt
    assert '不可用 FOC 或 REF 內部代號稱呼' in prompt

def test_known_codes_are_replaced_before_model_fallback(monkeypatch):
    report = copy.deepcopy(REPORT)
    art = report['articles'][0]
    art.update(code='FOC-1', shortTitle='公益組織治理')
    art['refs'][0].update(code='REF-1A', titleZh='虛構文獻研究', point='FOC-1 與 REF-1A',
                          value='foc-1', deep='ＲＥＦ－１Ａ')
    calls = []
    def fake_call(key, model, prompt, budget, **kwargs):
        calls.append(model)
        return json.dumps(report)
    monkeypatch.setattr(generator, '_call_gemini_with_retries', fake_call)
    monkeypatch.setattr(generator, '_UNAVAILABLE_MODELS', set())
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)
    result = json.loads(generator.call_gemini_synthesis('假值', '假提示', ['gemini-3.8-flash','gemini-flash-latest'], ref_counts=[1]))
    assert len(calls) == 1
    ref = result['articles'][0]['refs'][0]
    assert ref['point'] == '「公益組織治理」 與 「虛構文獻研究」'
    assert ref['value'] == '「公益組織治理」'
    assert ref['deep'] == '「虛構文獻研究」'
    assert validate_report(result, [], [])['articles'][0]['refs'][0]['code'] == 'REF-1A'
