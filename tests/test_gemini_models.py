"""模型呼叫只注入假回應；共用 conftest 阻擋所有連網。"""
import io

class FakeHTTPBody(io.BytesIO):
    def getcode(self):
        return 200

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
    monkeypatch.setattr(generator, '_GEMINI_REQUEST_COUNT', 0)
    monkeypatch.setattr(generator, '_DAILY_QUOTA_EXHAUSTED', False)
    waits = []
    monkeypatch.setattr(generator.time, 'sleep', waits.append)
    monkeypatch.setattr(generator.random, 'uniform', lambda low, high: 0)
    return waits


def response(text=None, finish='STOP', status=200, message='假的服務錯誤', headers=None, details=None):
    data = {'candidates': [{'finishReason': finish, 'content': {'parts': [{'text': text or json.dumps(DATA['report'])}]}}]}
    if status != 200:
        data = {'error': {'code': status, 'message': message, 'details': details if details is not None else ['不得印出的詳細資料']}}
    return SimpleNamespace(status_code=status, text=json.dumps(data), json=lambda: data, headers=headers or {})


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


def test_stage1_max_tokens_falls_back_without_another_model(monkeypatch):
    calls = install_post(monkeypatch, lambda *args: response(json.dumps(DATA['selection']), 'MAX_TOKENS'))
    assert run_retry_stage('stage1') == fallback_selection()
    assert [call[0] for call in calls] == DEFAULT[:1]
    assert calls[0][2]['generationConfig']['maxOutputTokens'] == 32768


def test_404_cached_from_stage1_to_synthesis(monkeypatch):
    calls = install_post(monkeypatch, lambda model, count: response(status=404) if model == DEFAULT[0] else response())
    assert run_retry_stage('stage1') == fallback_selection()
    generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert [call[0] for call in calls] == DEFAULT[:2]
    with pytest.raises(generator.GeminiCallError, match='404'):
        generator._call_gemini_rest('假憑證', DEFAULT[0], '假提示')
    assert len(calls) == 2 and generator._GEMINI_REQUEST_COUNT == 2



def test_no_available_allowed_models_does_not_call_api(monkeypatch):
    calls = install_post(monkeypatch, lambda *args: pytest.fail('不得呼叫未列出的模型'))
    with pytest.raises(RuntimeError, match='NO_ALLOWED_MODELS'):
        generator.call_gemini_synthesis('假憑證', '假提示', ['lyria-3.5'])
    assert calls == []


def test_override_used_by_real_synthesis_loop(monkeypatch):
    monkeypatch.setenv('GEMINI_SYNTHESIS_MODELS', 'gemini-pro-latest,gemini-3.8-flash')
    calls = install_post(monkeypatch, lambda model, count: response(status=429) if model == 'gemini-pro-latest' else response())
    generator.call_gemini_synthesis('假憑證', '假提示', DATA['models'])
    assert [call[0] for call in calls] == ['gemini-pro-latest'] * 4 + [DEFAULT[0]]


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
            raise urllib.error.HTTPError(request.full_url, 404, 'not found', {}, FakeHTTPBody(b'{"error":{"message":"gone"}}'))
        payload = json.dumps({'candidates': [{'finishReason': 'MAX_TOKENS'}]}).encode()
        stream = FakeHTTPBody(payload)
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
            raise urllib.error.HTTPError(url, 503, 'unavailable', {}, FakeHTTPBody(b'{"error":{"message":"unavailable"}}'))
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
        stream = FakeHTTPBody(json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': '{}'}]}}]}).encode())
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


def test_stage1_direct_fallback_skips_cached_404(monkeypatch):
    generator._UNAVAILABLE_MODELS.add(DEFAULT[0])
    calls = install_post(monkeypatch, lambda *args: retry_success('stage1'))
    assert run_retry_stage('stage1', models=None) == selected_articles()
    assert [call[0] for call in calls] == [DEFAULT[1]]


def pools():
    return {region: DATA['candidates'] for region in ['intl', 'tw', 'jp']}


def fallback_selection():
    return {region: candidates[:2] if region == "intl" else candidates[0] for region, candidates in pools().items()}


def selected_articles():
    return {region: [candidates[i] for i in DATA["selection"][region]] if region == "intl" else candidates[DATA["selection"][region]] for region, candidates in pools().items()}


def retry_success(stage):
    return response(json.dumps(DATA['selection'])) if stage == 'stage1' else response()


def run_retry_stage(stage, budget=None, models=DATA['models']):
    if stage == 'stage1':
        return generator.select_best_candidates_with_flash(
            '假憑證', pools(), '假主題', [], models, retry_budget=budget)
    return generator.call_gemini_synthesis('假憑證', '假提示', models, retry_budget=budget)


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
@pytest.mark.parametrize('failure', [503, 429, 'timeout', 'requests-timeout', 'urllib-timeout'])
def test_transient_errors_then_success_same_model(monkeypatch, clean_routing, capsys, stage, failure):
    def jitter(low, high):
        assert (low, high) == (0, 5)
        return 2.5
    monkeypatch.setattr(generator.random, 'uniform', jitter)
    def replies(model, count):
        if count > (1 if stage == "stage1" or "timeout" in str(failure) else 2):
            return retry_success(stage)
        if failure == 'timeout':
            return TimeoutError('假的連線逾時')
        if failure == 'requests-timeout':
            return generator.RequestsTimeout('假的請求逾時 https://api.test/?key=假憑證')
        if failure == 'urllib-timeout':
            return urllib.error.URLError(TimeoutError('假的連線逾時'))
        return response(status=failure)
    calls = install_post(monkeypatch, replies)
    result = run_retry_stage(stage)
    assert [call[0] for call in calls] == [DEFAULT[0]] * (2 if stage == 'stage1' or 'timeout' in str(failure) else 3)
    assert clean_routing == ([22.5] if stage == 'stage1' or 'timeout' in str(failure) else [22.5, 62.5])
    if failure == 429:
        assert '額度不足' in capsys.readouterr().out
    if stage == 'stage1':
        assert result == selected_articles()
    else:
        assert json.loads(result) == DATA['report']


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
def test_503_exhausts_stage_retries_before_next_model(monkeypatch, clean_routing, stage):
    calls = install_post(monkeypatch, lambda model, count: response(status=503) if model == DEFAULT[0] else retry_success(stage))
    run_retry_stage(stage)
    assert [call[0] for call in calls] == ([DEFAULT[0]] * 2 if stage == 'stage1' else [DEFAULT[0]] * 4 + [DEFAULT[1]])
    assert clean_routing == ([20] if stage == 'stage1' else [20, 60, 120])


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
@pytest.mark.parametrize('failure', [404, 400, 'MAX_TOKENS'])
def test_permanent_failures_do_not_retry_or_wait(monkeypatch, clean_routing, stage, failure):
    def replies(model, count):
        if count == 1:
            return response(finish=failure) if failure == 'MAX_TOKENS' else response(status=failure)
        return retry_success(stage)
    calls = install_post(monkeypatch, replies)
    run_retry_stage(stage)
    assert [call[0] for call in calls] == (DEFAULT[:1] if stage == 'stage1' else DEFAULT[:2])
    assert clean_routing == []


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
def test_retry_after_and_jitter_with_180_second_cap(monkeypatch, clean_routing, stage):
    monkeypatch.setattr(generator.random, 'uniform', lambda *args: 5)
    headers = ['90', '999', '1']
    retries = 1 if stage == 'stage1' else 3
    calls = install_post(monkeypatch, lambda model, count: response(status=503, headers={'Retry-After': headers[count - 1]}) if count <= retries else retry_success(stage))
    run_retry_stage(stage)
    assert len(calls) == retries + 1
    assert clean_routing == ([95] if stage == 'stage1' else [95, 180, 125])


@pytest.mark.parametrize('header,expected', [
    ('Tue, 15 Dec 2026 10:01:30 GMT', 90),
    ('Tue, 15 Dec 2026 09:59:00 GMT', 20),
    ('invalid', 20), ('-10', 20), ('NaN', 20)
])
def test_retry_after_http_date_and_invalid_values(monkeypatch, clean_routing, header, expected):
    now = generator.datetime.datetime(2026, 12, 15, 10, tzinfo=generator.datetime.timezone.utc)
    budget = generator.GeminiRetryBudget(now=lambda: now)
    install_post(monkeypatch, lambda model, count: response(status=429, headers={'Retry-After': header}) if count == 1 else response())
    run_retry_stage('synthesis', budget)
    assert clean_routing == [expected]


@pytest.mark.parametrize('failure', [503, 429, 'TIMEOUT'])
def test_all_models_error_lists_each_final_status_and_attempts(monkeypatch, clean_routing, failure):
    calls = install_post(monkeypatch, lambda *args: TimeoutError('假的逾時') if failure == 'TIMEOUT' else response(status=failure))
    with pytest.raises(RuntimeError) as error:
        run_retry_stage('synthesis')
    attempts = 2 if failure == "TIMEOUT" else 4
    assert len(calls) == attempts * 3
    assert clean_routing == [20, 60, 120][:attempts-1] * 3
    for model in DEFAULT:
        assert f'{model}:{failure}×{attempts}' in str(error.value)


def test_stage1_fallback_logs_all_last_statuses(monkeypatch, capsys):
    install_post(monkeypatch, lambda *args: response(status=503))
    assert run_retry_stage('stage1') == fallback_selection()
    log = capsys.readouterr().out
    assert f'{DEFAULT[0]}:503×2' in log
    assert f'{DEFAULT[1]}:未嘗試' in log
    assert f'{DEFAULT[2]}:未嘗試' in log


class FakeClock:
    def __init__(self):
        self.elapsed = 0
        self.waits = []

    def __call__(self):
        return self.elapsed

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.elapsed += seconds


def test_single_stage1_exhaustion_preserves_synthesis_retries(monkeypatch):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock)
    selection = generator.GeminiRetryBudget(stage='stage1', deadline=deadline, sleep=clock.sleep)
    synthesis = generator.GeminiRetryBudget(deadline=deadline, sleep=clock.sleep)
    calls = install_post(monkeypatch, lambda *args: response(status=503, headers={'Retry-After': '180'}))
    assert run_retry_stage('stage1', selection) == fallback_selection()
    assert selection.waited == 180 and clock.waits == [180]
    assert [call[0] for call in calls] == [DEFAULT[0]] * 2
    assert synthesis.waited == 0
    posts = install_post(monkeypatch, lambda *args: response(status=503))
    with pytest.raises(RuntimeError) as error:
        run_retry_stage('synthesis', synthesis)
    assert [call[0] for call in posts] == [model for model in DEFAULT for _ in range(4)]
    assert synthesis.waited == 600 and clock.waits[1:] == [20, 60, 120] * 3
    assert all(f'{model}:503×4' in str(error.value) for model in DEFAULT)



def test_budget_does_not_shorten_retry_after_or_overrun(monkeypatch, clean_routing):
    budget = generator.GeminiRetryBudget(max_wait=179)
    calls = install_post(monkeypatch, lambda model, count: response(status=503, headers={'Retry-After': '180'}) if model == DEFAULT[0] else response())
    run_retry_stage('synthesis', budget)
    assert [call[0] for call in calls] == DEFAULT[:2]
    assert clean_routing == [] and budget.waited == 0


def test_urllib_retry_after_uses_same_policy(monkeypatch, clean_routing):
    monkeypatch.setattr(generator, 'requests', None)
    calls = []
    def fake_open(request, **kwargs):
        calls.append(request)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 503, 'unavailable',
                {'Retry-After': '80'}, FakeHTTPBody(b'{"error":{"message":"fake high demand"}}'))
        return FakeHTTPBody(json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(DATA['report'])}]}}]}).encode())
    monkeypatch.setattr(generator.urllib.request, 'urlopen', fake_open)
    assert json.loads(run_retry_stage('synthesis')) == DATA['report']
    assert len(calls) == 2 and clean_routing == [80]


def test_failure_summary_includes_stage1_cached_404(monkeypatch):
    calls = install_post(monkeypatch, lambda model, count: response(status=404) if model == DEFAULT[0] else retry_success('stage1'))
    deadline = generator.GeminiDeadline()
    run_retry_stage('stage1', generator.GeminiRetryBudget(stage='stage1', deadline=deadline))
    install_post(monkeypatch, lambda *args: response(status=503))
    with pytest.raises(RuntimeError) as error:
        run_retry_stage('synthesis', generator.GeminiRetryBudget(deadline=deadline))
    assert str(error.value).count(DEFAULT[0] + ':404×1') == 1
    assert len([call for call in calls if call[0] == DEFAULT[0]]) == 1



def test_timeout_error_is_safely_logged(monkeypatch, capsys):
    install_post(monkeypatch, lambda *args: TimeoutError('https://api.test/?key=假憑證&private=隱藏'))
    with pytest.raises(RuntimeError) as error:
        run_retry_stage('synthesis', models=DEFAULT[:1])
    log = capsys.readouterr().out + str(error.value)
    assert 'TIMEOUT×2' in log and '連線逾時' in log
    assert '假憑證' not in log and 'private=' not in log


def test_generate_workflow_has_30_minute_timeout():
    import yaml
    path = Path(__file__).parent.parent / '.github/workflows/daily_briefing.yml'
    workflow = yaml.safe_load(path.read_text())
    steps = workflow['jobs']['build-and-publish']['steps']
    generate = next(step for step in steps if step.get('id') == 'generate')
    assert generate['timeout-minutes'] == 30


def test_synthesis_budget_includes_jitter_and_retry_after(monkeypatch, clean_routing):
    monkeypatch.setattr(generator.random, 'uniform', lambda *args: 5)
    install_post(monkeypatch, lambda *args: response(status=503, headers={'Retry-After': '180'}))
    budget = generator.GeminiRetryBudget()
    with pytest.raises(RuntimeError):
        run_retry_stage('synthesis', budget)
    assert clean_routing == [180] * 4
    assert sum(clean_routing) == budget.waited == 720


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
def test_deadline_rejects_initial_attempt_without_enough_request_time(monkeypatch, stage):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock)
    budget = generator.GeminiRetryBudget(stage=stage, deadline=deadline, sleep=clock.sleep)
    clock.elapsed = 1480
    calls = install_post(monkeypatch, lambda *args: pytest.fail('到期前無法預留請求時間，不得呼叫'))
    with pytest.raises(generator.GeminiDeadlineExceeded, match='各模型最後狀態') as error:
        run_retry_stage(stage, budget)
    assert all(f'{model}:未嘗試' in str(error.value) for model in DEFAULT)
    assert calls == [] and clock.waits == [] and budget.waited == 0


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
def test_deadline_reserves_wait_plus_request_and_aborts_whole_phase(monkeypatch, stage):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock)
    budget = generator.GeminiRetryBudget(stage=stage, deadline=deadline, sleep=clock.sleep)
    def replies(model, count):
        clock.elapsed = 1470 if stage == 'stage1' else 1365
        return response(status=503)
    calls = install_post(monkeypatch, replies)
    with pytest.raises(generator.GeminiDeadlineExceeded, match='25 分鐘截止') as error:
        run_retry_stage(stage, budget)
    assert f'{DEFAULT[0]}:503×1' in str(error.value)
    assert all(f'{model}:未嘗試' in str(error.value) for model in DEFAULT[1:])
    assert len(calls) == 1 and clock.waits == [] and budget.waited == 0


def test_deadline_counts_http_elapsed_time_and_sleep(monkeypatch):
    clock = FakeClock()
    budget = generator.GeminiRetryBudget(deadline=generator.GeminiDeadline(clock=clock), sleep=clock.sleep)
    def replies(model, count):
        clock.elapsed += 120  # 每次請求真的經過 120 秒，但測試不等待。
        return response(status=503)
    calls = install_post(monkeypatch, replies)
    with pytest.raises(generator.GeminiDeadlineExceeded) as error:
        run_retry_stage('synthesis', budget)
    assert len(calls) == 9 and clock.elapsed == 1480
    assert budget.waited == 400 and sum(clock.waits) == 400
    for model, attempts in zip(DEFAULT, [4, 4, 1]):
        assert f'{model}:503×{attempts}' in str(error.value)


def test_deadline_rechecked_after_sleep_overshoot(monkeypatch):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock, max_seconds=180)
    def oversleep(seconds):
        clock.sleep(seconds + 50)
    budget = generator.GeminiRetryBudget(stage='stage1', deadline=deadline, sleep=oversleep)
    calls = install_post(monkeypatch, lambda *args: response(status=503))
    with pytest.raises(generator.GeminiDeadlineExceeded) as error:
        run_retry_stage('stage1', budget)
    assert len(calls) == 1 and f'{DEFAULT[0]}:503×1' in str(error.value)


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
@pytest.mark.parametrize('message', ['Quota exceeded per day', 'Quota exceeded PerDay', 'x' * 250 + ' PerDay'])
def test_daily_quota_never_retries_even_with_retry_hints(monkeypatch, clean_routing, stage, message):
    calls = install_post(monkeypatch, lambda model, count: response(status=429, message=message,
        headers={'Retry-After': '60'}, details=[{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '27s'}]) if model == DEFAULT[0] else retry_success(stage))
    run_retry_stage(stage)
    assert [call[0] for call in calls] == (DEFAULT[:1] if stage == 'stage1' else DEFAULT[:2])
    assert clean_routing == []


@pytest.mark.parametrize('stage', ['stage1', 'synthesis'])
@pytest.mark.parametrize('delay,header,expected', [('27s', None, 27), ('27.5s', '10', 27.5), ('27s', '90', 90), ('999s', None, 180)])
def test_retry_info_and_header_use_larger_delay(monkeypatch, clean_routing, stage, delay, header, expected):
    calls = install_post(monkeypatch, lambda model, count: response(status=429,
        headers={'Retry-After': header} if header else {},
        details=[{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': delay}]) if count == 1 else retry_success(stage))
    run_retry_stage(stage)
    assert len(calls) == 2 and clean_routing == [expected]


@pytest.mark.parametrize('value', ['-5s', 'invalid', 'NaNs', None])
def test_invalid_retry_info_uses_normal_delay(monkeypatch, clean_routing, value):
    install_post(monkeypatch, lambda model, count: response(status=429,
        details=[None, {'@type': 'other', 'retryDelay': '180s'},
                 {'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': value}]) if count == 1 else response())
    run_retry_stage('synthesis')
    assert clean_routing == [20]


def test_urllib_429_retry_info_and_daily_quota(monkeypatch, clean_routing):
    monkeypatch.setattr(generator, 'requests', None)
    calls = []
    def fake_open(request, **kwargs):
        calls.append(request)
        if len(calls) <= 2:
            message = 'per day quota' if len(calls) == 1 else 'temporary quota'
            data = {'error': {'message': message, 'details': [{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '27s'}]}}
            raise urllib.error.HTTPError(request.full_url, 429, 'quota', {}, FakeHTTPBody(json.dumps(data).encode()))
        return FakeHTTPBody(json.dumps({'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(DATA['report'])}]}}]}).encode())
    monkeypatch.setattr(generator.urllib.request, 'urlopen', fake_open)
    run_retry_stage('synthesis')
    assert clean_routing == [27]
    assert [r.full_url.rsplit('/', 1)[1].split(':')[0] for r in calls] == [DEFAULT[0], DEFAULT[1], DEFAULT[1]]


def test_stage1_and_synthesis_share_wall_clock_not_wait_budget(monkeypatch):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock)
    selection = generator.GeminiRetryBudget(stage='stage1', deadline=deadline, sleep=clock.sleep)
    synthesis = generator.GeminiRetryBudget(deadline=deadline, sleep=clock.sleep)
    clock.elapsed = 1310
    def replies(model, count):
        clock.elapsed += 25
        return response(status=503) if count == 1 else retry_success('stage1')
    calls = install_post(monkeypatch, replies)
    assert run_retry_stage('stage1', selection) == selected_articles()
    assert clock.elapsed == 1380 and selection.waited == 20 and synthesis.waited == 0
    clock.elapsed += 1
    with pytest.raises(generator.GeminiDeadlineExceeded) as error:
        run_retry_stage('synthesis', synthesis)
    assert len(calls) == 2 and f'{DEFAULT[0]}:200×2' in str(error.value)


def test_deadline_failure_not_hidden_by_exhausted_wait_budget(monkeypatch):
    clock = FakeClock()
    deadline = generator.GeminiDeadline(clock=clock)
    budget = generator.GeminiRetryBudget(deadline=deadline, max_wait=0, sleep=clock.sleep)
    clock.elapsed = 1370
    calls = install_post(monkeypatch, lambda *args: response(status=503))
    with pytest.raises(generator.GeminiDeadlineExceeded) as error:
        run_retry_stage('synthesis', budget)
    assert len(calls) == 1 and f'{DEFAULT[0]}:503×1' in str(error.value)
    assert clock.waits == [] and budget.waited == 0


@pytest.mark.parametrize('invalid', ['missing_article','invented_ref','missing_ref','wrong_ref_code','wrong_article_code'])
def test_dynamic_synthesis_rejects_wrong_input_shape_and_switches_model(monkeypatch, invalid):
    import copy
    valid = copy.deepcopy(DATA['report'])
    valid['articles'].append(copy.deepcopy(valid['articles'][-1]))
    for idx,art in enumerate(valid['articles'],1):
        art['code']=f'FOC-{idx}'
        art['refs']=[{**art['refs'][0],'code':f'REF-{idx}{letter}'} for letter in 'AB'[:(idx-1)%3]]
    counts=[len(a['refs']) for a in valid['articles']]
    bad=copy.deepcopy(valid)
    if invalid=='missing_article':
        bad['articles'].pop()
    elif invalid=='invented_ref':
        bad['articles'][0]['refs']=copy.deepcopy(bad['articles'][1]['refs'])
    elif invalid=='missing_ref':
        bad['articles'][2]['refs'].pop()
    elif invalid=='wrong_ref_code':
        bad['articles'][2]['refs'][0]['code']='REF-2A'
    else:
        bad['articles'][0]['code']='FOC-2'
    calls=install_post(monkeypatch,lambda model,n: response(json.dumps(bad if n==1 else valid)))
    result=generator.call_gemini_synthesis('假值','假提示',DEFAULT,ref_counts=counts)
    assert [c[0] for c in calls]==DEFAULT[:2] and json.loads(result)==valid


def test_mixed_timeout_and_http_failure_does_not_reset_timeout_count(monkeypatch, clean_routing, capsys):
    sequence=[TimeoutError('fake private'),response(status=503),TimeoutError('fake private'),response()]
    calls=install_post(monkeypatch,lambda model,n:sequence[n-1])
    run_retry_stage('synthesis')
    assert [c[0] for c in calls]==[DEFAULT[0]]*3+[DEFAULT[1]]
    assert clean_routing==[20,60]
    log=capsys.readouterr().out
    assert log.count('status=none；TIMEOUT')==2 and 'status=503' in log and 'status=200' in log
    assert 'fake private' not in log


def test_model_metadata_and_thinking_without_extra_requests(monkeypatch):
    monkeypatch.setattr(generator,'_MODEL_METADATA',{
        DEFAULT[0]:{'outputTokenLimit':100000},
        DEFAULT[1]:{'outputTokenLimit':40000,'baseModelId':'models/gemini-2.5-flash'},
    })
    assert generator.synthesis_token_limit(DEFAULT[0]) == 65536
    assert generator.synthesis_token_limit(DEFAULT[1]) == 40000
    assert generator.synthesis_token_limit(DEFAULT[2]) == 32768
    calls=install_post(monkeypatch,lambda model,n:response(status=400) if n==1 else response())
    run_retry_stage('synthesis')
    assert calls[0][2]['generationConfig']['thinkingConfig']=={'thinkingLevel':'LOW'}
    assert calls[1][2]['generationConfig']['thinkingConfig']=={'thinkingBudget':2048}
    assert [c[2]['generationConfig']['maxOutputTokens'] for c in calls]==[65536,40000]
    monkeypatch.setattr(generator,'_MODEL_METADATA',{})
    assert generator.synthesis_thinking_config(DEFAULT[1]) is None


def test_research_timeout_reserves_synthesis_window():
    clock=FakeClock()
    deadline=generator.GeminiDeadline(clock=clock)
    clock.elapsed=1370
    with generator.research_deadline(deadline):
        assert generator.research_timeout(25)==10
        clock.elapsed=1380
        with pytest.raises(generator.ResearchTimeExhausted):
            generator.research_timeout(25)
    assert generator.research_timeout(25)==25
