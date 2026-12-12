"""模型呼叫只注入假回應；共用 conftest 阻擋所有連網。"""
import io
import json
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
import generate_cloud_briefing as generator

DATA = json.loads((Path(__file__).parent / 'fixtures/gemini/responses.json').read_text())
DEFAULT = ['gemini-3.8-flash', 'gemini-flash-latest', 'gemini-3.5-flash']


@pytest.fixture(autouse=True)
def clean_routing(monkeypatch):
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)
    monkeypatch.setattr(generator, '_UNAVAILABLE_MODELS', set())


def response(text=None, finish='STOP', status=200, message='假的服務錯誤'):
    data = {'candidates': [{'finishReason': finish, 'content': {'parts': [{'text': text or json.dumps(DATA['report'])}]}}]}
    if status != 200:
        data = {'error': {'code': status, 'message': message, 'details': ['不得印出的詳細資料']}}
    return SimpleNamespace(status_code=status, text=json.dumps(data), json=lambda: data)


def install_post(monkeypatch, replies):
    calls = []
    def post(url, **kwargs):
        model = url.rsplit('/', 1)[1].split(':')[0]
        calls.append((model, url, json.loads(kwargs['data']), kwargs['headers']))
        result = replies(model, len(calls))
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(generator, 'requests', SimpleNamespace(post=post))
    return calls


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
def test_explicit_allowlist_only_actual_models(stage):
    assert generator.select_gemini_models(DATA['models'], stage) == DEFAULT
    assert generator.select_gemini_models(['models/gemini-flash-latest', 'lyria-3.5'], stage) == ['gemini-flash-latest']
    assert generator.select_gemini_models([], stage) == []
    assert generator.select_gemini_models(['gemini-pro-latest', 'nano-banana-pro'], stage) == []


def test_synthesis_override_deduplicates_and_preserves_order(monkeypatch):
    monkeypatch.setenv('GEMINI_SYNTHESIS_MODELS', ' models/gemini-3.1-pro-preview,gemini-pro-latest,gemini-flash-latest,gemini-pro-latest,missing-model ')
    assert generator.select_gemini_models(DATA['models']) == ['gemini-3.1-pro-preview', 'gemini-pro-latest', 'gemini-flash-latest']
    assert generator.select_gemini_models(DATA['models'], 'stage1') == DEFAULT


def test_max_tokens_rejected_even_with_valid_json_then_next_model(monkeypatch, capsys):
    calls = install_post(monkeypatch, lambda model, count: response(finish='MAX_TOKENS' if count == 1 else 'STOP'))
    result = generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert json.loads(result) == DATA['report']
    assert [call[0] for call in calls] == DEFAULT[:2]
    assert all(call[2]['generationConfig']['maxOutputTokens'] == 32768 for call in calls)
    assert all('?' not in call[1] for call in calls)
    assert 'MAX_TOKENS' in capsys.readouterr().out


def test_stage1_uses_all_three_defaults_and_handles_max_tokens(monkeypatch):
    calls = install_post(monkeypatch, lambda model, count: response('{"selected_index": 1}', 'MAX_TOKENS') if count < 3 else response('{"selected_index": 1}'))
    result = generator.select_best_candidate_with_flash('假憑證', DATA['candidates'], '假主題', [], '假地區', DATA['models'])
    assert result == DATA['candidates'][1]
    assert [call[0] for call in calls] == DEFAULT
    assert all(call[2]['generationConfig']['maxOutputTokens'] == 32768 for call in calls)


def test_404_cached_across_regions_and_synthesis(monkeypatch):
    def replies(model, count):
        if model == DEFAULT[0]:
            return response(status=404)
        if count <= 3:
            return response('{"selected_index": 1}')
        return response()
    calls = install_post(monkeypatch, replies)
    for region in ['假區一', '假區二']:
        assert generator.select_best_candidate_with_flash('假憑證', DATA['candidates'], '主題', [], region, DATA['models']) == DATA['candidates'][1]
    generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert [call[0] for call in calls] == [DEFAULT[0], DEFAULT[1], DEFAULT[1], DEFAULT[1]]
    with pytest.raises(generator.GeminiCallError, match='404'):
        generator._call_gemini_rest('假憑證', DEFAULT[0], '假提示')
    assert len(calls) == 4


def test_no_available_allowed_models_does_not_call_api(monkeypatch):
    calls = install_post(monkeypatch, lambda *args: pytest.fail('不得呼叫未列出的模型'))
    with pytest.raises(RuntimeError, match='NO_ALLOWED_MODELS'):
        generator.call_gemini_synthesis('假憑證', '假提示', ['lyria-3.5'])
    assert calls == []


def test_override_used_by_real_synthesis_loop(monkeypatch):
    monkeypatch.setenv('GEMINI_SYNTHESIS_MODELS', 'gemini-pro-latest,gemini-3.8-flash')
    calls = install_post(monkeypatch, lambda model, count: response(status=429) if count == 1 else response())
    generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert [call[0] for call in calls] == ['gemini-pro-latest', DEFAULT[0]]


def test_failure_logs_only_code_and_redacted_200_char_message(monkeypatch, capsys):
    credential = '假的敏感字串'
    detail = f'網址 https://api.test/path?key={credential}&private=不得印出的參數 {credential} ' + '長' * 400
    install_post(monkeypatch, lambda *args: response(status=429, message=detail))
    with pytest.raises(RuntimeError) as failure:
        generator.call_gemini_synthesis(credential, '假提示', DEFAULT[:1])
    output = capsys.readouterr().out + str(failure.value)
    for forbidden in [credential, 'private=', '?key=', '不得印出的參數', '不得印出的詳細資料']:
        assert forbidden not in output
    assert '429' in output and '額度不足' in output
    log = next(line for line in output.splitlines() if line.startswith('⚠️'))
    assert len(log.split('429: ', 1)[1]) <= 200


def test_network_exception_does_not_expose_url_or_key(monkeypatch, capsys):
    install_post(monkeypatch, lambda *args: RuntimeError('request https://api.test/?key=假的憑證&private=隱藏參數'))
    with pytest.raises(RuntimeError) as failure:
        generator.call_gemini_synthesis('假的憑證', '假提示', DEFAULT[:1])
    output = capsys.readouterr().out + str(failure.value)
    assert '假的憑證' not in output and 'private=' not in output
    assert 'REQUEST_ERROR' in output


def test_list_models_failure_is_safely_logged(monkeypatch, capsys):
    def fake_get(url, **kwargs):
        assert 'pageSize=1000' in url
        assert kwargs['headers']['x-goog-api-key'] == '假憑證'
        return 429, '', url, json.dumps({'error': {'message': '假憑證 https://api.test/?private=隱藏'}}).encode()
    monkeypatch.setattr(generator, '_http_get_bytes', fake_get)
    assert generator.get_available_models('假憑證') is None
    output = capsys.readouterr().out
    assert '額度不足' in output and '429' in output
    assert '假憑證' not in output and 'private=' not in output


def test_urllib_404_and_max_tokens_share_same_guards(monkeypatch):
    monkeypatch.setattr(generator, 'requests', None)
    calls = []
    def fake_open(request, **kwargs):
        calls.append(request)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 404, 'not found', {}, io.BytesIO(b'{"error":{"message":"gone"}}'))
        payload = json.dumps({'candidates': [{'finishReason': 'MAX_TOKENS'}]}).encode()
        stream = io.BytesIO(payload)
        return stream
    monkeypatch.setattr(generator.urllib.request, 'urlopen', fake_open)
    with pytest.raises(generator.GeminiCallError, match='404'):
        generator._call_gemini_rest('假憑證', DEFAULT[0], '假提示')
    with pytest.raises(generator.GeminiCallError, match='404'):
        generator._call_gemini_rest('假憑證', DEFAULT[0], '假提示')
    with pytest.raises(generator.GeminiCallError, match='MAX_TOKENS'):
        generator._call_gemini_rest('假憑證', DEFAULT[1], '假提示')
    assert len(calls) == 2
    assert all('?' not in request.full_url for request in calls)


def test_truncated_json_without_finish_reason_still_falls_back(monkeypatch, capsys):
    calls = install_post(monkeypatch, lambda model, count: response('{"articles":[{"titleZh":"未結束') if count == 1 else response())
    result = generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert json.loads(result) == DATA['report']
    assert [call[0] for call in calls] == DEFAULT[:2]
    output = capsys.readouterr().out
    assert 'INVALID_JSON' in output
    assert '未結束' not in output


def listed_model(name):
    return {'name': 'models/' + name, 'supportedGenerationMethods': ['generateContent']}


def test_allowed_model_on_second_page(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    calls = []
    def fake_get(url, **kwargs):
        params = parse_qs(urlsplit(url).query)
        assert params['pageSize'] == ['1000']
        calls.append(params)
        if len(calls) == 1:
            data = {'models': [listed_model('lyria-3.5')], 'nextPageToken': 'next/+?&token'}
        else:
            assert params['pageToken'] == ['next/+?&token']
            data = {'models': [listed_model(DEFAULT[0]), listed_model(DEFAULT[0]), listed_model(DEFAULT[1])]}
        return 200, '', url, json.dumps(data).encode()
    monkeypatch.setattr(generator, '_http_get_bytes', fake_get)
    available = generator.get_available_models('假憑證')
    assert generator.select_gemini_models(available) == DEFAULT[:2]
    assert len(calls) == 2
    posts = install_post(monkeypatch, lambda *args: response())
    generator.call_gemini_synthesis('假憑證', '假提示', available)
    assert posts[0][0] == DEFAULT[0]


def test_listing_stops_at_ten_pages_and_falls_back(monkeypatch):
    calls = []
    def fake_get(url, **kwargs):
        calls.append(url)
        return 200, '', url, json.dumps({'models': [], 'nextPageToken': str(len(calls))}).encode()
    monkeypatch.setattr(generator, '_http_get_bytes', fake_get)
    assert generator.get_available_models('假憑證') is None
    assert len(calls) == 10
    assert generator.select_gemini_models(None) == DEFAULT


@pytest.mark.parametrize('mode', ['http', 'exception', 'urllib', 'later-page'])
def test_failed_listing_directly_tries_allowlist_with_404_cache(monkeypatch, mode):
    gets = []
    def fake_get(url, **kwargs):
        gets.append(url)
        if mode == 'exception':
            raise OSError('假的連線中斷')
        if mode == 'urllib':
            raise urllib.error.HTTPError(url, 503, 'unavailable', {}, io.BytesIO(b'{"error":{"message":"unavailable"}}'))
        if mode == 'later-page' and len(gets) == 1:
            return 200, '', url, json.dumps({'models': [listed_model('lyria-3.5')], 'nextPageToken': 'next'}).encode()
        return 503, '', url, b'{"error":{"message":"unavailable"}}'
    monkeypatch.setattr(generator, '_http_get_bytes', fake_get)
    available = generator.get_available_models('假憑證')
    assert available is None
    assert generator.select_gemini_models(available, 'stage1') == DEFAULT
    posts = install_post(monkeypatch, lambda model, count: response(status=404) if model == DEFAULT[0] else response())
    # 已知清單失敗時不再重讀清單，直接按允許順序呼叫。
    before = len(gets)
    generator.call_gemini_synthesis('假憑證', '假提示', available)
    generator.call_gemini_synthesis('假憑證', '假提示', available)
    assert len(gets) == before
    assert [call[0] for call in posts] == [DEFAULT[0], DEFAULT[1], DEFAULT[1]]


def test_default_synthesis_lists_once_then_falls_back(monkeypatch):
    calls = []
    def failed_list(key):
        calls.append(key)
        return None
    monkeypatch.setattr(generator, 'get_available_models', failed_list)
    posts = install_post(monkeypatch, lambda *args: response())
    generator.call_gemini_synthesis('假憑證', '假提示')
    assert len(calls) == 1 and posts[0][0] == DEFAULT[0]


def test_successful_empty_listing_remains_no_allowed_models(monkeypatch):
    monkeypatch.setattr(generator, '_http_get_bytes', lambda url, **kwargs: (200, '', url, b'{"models":[]}'))
    available = generator.get_available_models('假憑證')
    assert available == []
    posts = install_post(monkeypatch, lambda *args: pytest.fail('成功的空清單不得盲試'))
    with pytest.raises(RuntimeError, match='NO_ALLOWED_MODELS'):
        generator.call_gemini_synthesis('假憑證', '假提示', available)
    assert not posts


def test_listing_failure_respects_override_and_cached_404_error_code(monkeypatch):
    monkeypatch.setenv('GEMINI_SYNTHESIS_MODELS', 'gemini-pro-latest,gemini-3.5-flash')
    assert generator.select_gemini_models(None) == ['gemini-pro-latest', DEFAULT[2]]
    generator._UNAVAILABLE_MODELS.update(['gemini-pro-latest', DEFAULT[2]])
    with pytest.raises(RuntimeError, match='NO_USABLE_MODELS'):
        generator.call_gemini_synthesis('假憑證', '假提示', None)


def test_urllib_fallback_keeps_tls_verification_enabled(monkeypatch):
    import ssl
    monkeypatch.setattr(generator, 'requests', None)
    contexts = []
    def fake_open(request, **kwargs):
        contexts.append(kwargs['context'])
        stream = io.BytesIO(json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': '{}'}]}}]}).encode())
        stream.getcode = lambda: 200
        stream.geturl = lambda: request.full_url
        stream.headers = {}
        return stream
    monkeypatch.setattr(generator.urllib.request, 'urlopen', fake_open)
    assert generator._call_gemini_rest('假憑證', DEFAULT[0], '假提示') == '{}'
    assert contexts[0].check_hostname is True
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED
    assert generator._http_get_bytes('https://api.test/models')[0] == 200
    assert contexts[1].check_hostname is True
    assert contexts[1].verify_mode == ssl.CERT_REQUIRED


def test_stage1_direct_fallback_also_skips_cached_404(monkeypatch):
    posts = install_post(monkeypatch, lambda model, count: response(status=404) if model == DEFAULT[0] else response('{"selected_index": 1}'))
    for region in ['假地區一', '假地區二']:
        selected = generator.select_best_candidate_with_flash('假憑證', DATA['candidates'], '假主題', [], region, None)
        assert selected == DATA['candidates'][1]
    assert [call[0] for call in posts] == [DEFAULT[0], DEFAULT[1], DEFAULT[1]]
