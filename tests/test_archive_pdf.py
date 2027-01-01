"""所有服務與時鐘皆為假實作；PDF bytes 從不寫檔。"""
import builtins
import copy
import http.client
import io
import json
from pathlib import Path
import urllib.error
import urllib.parse

import pytest

from scripts import archive_item as a
from scripts import zotero_pdf as p
from scripts.openalex_client import OpenAlexClient
from test_archive import setup, body, fake_issue, git

FIX = json.loads((Path(__file__).parent / 'fixtures/archive/pdf/responses.json').read_text())


@pytest.fixture(autouse=True)
def fake_openalex_key(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "fixture-key")
    fake_clock = Clock()
    monkeypatch.setattr(p, "openalex_client", OpenAlexClient(clock=fake_clock, sleep=fake_clock.advance))


class Clock:
    now = 0
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += seconds


class Response:
    def __init__(self, content=b'', status=200, headers=None, tick=None):
        self.status, self.headers = status, headers or {}
        self.content = io.BytesIO(content)
        self.tick, self.count, self.closed = tick, 0, False
    def read(self, size=-1):
        if self.tick:
            self.tick()
        value = self.content.read(size)
        self.count += len(value)
        return value
    read1 = read
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.closed = True


class API:
    base = 'https://api.zotero.org/users/0'
    headers = {'Zotero-API-Key': 'fixture-key', 'Zotero-API-Version': '3'}
    def __init__(self, children=None, fail=None):
        self.log, self.children, self.fail = [], children or [], fail
    def request(self, method, path, data=None, headers=None):
        self.log.append((method, path, data, headers))
        if self.fail == method:
            raise ValueError('https://private.invalid/secret.pdf 10.1234/fake')
        if method == 'GET':
            return self.children, {}
        if method == 'POST':
            return copy.deepcopy(FIX['created']), {}
        return None, {}


class HTTP:
    def __init__(self, work=None, downloads=None, b=200, c=201, d=204, exists=False, fail=None):
        self.work = copy.deepcopy(FIX['work'] if work is None else work)
        self.downloads = downloads or {}
        self.b, self.c, self.d, self.exists, self.fail = b, c, d, exists, fail
        self.log = []
    def request(self, method, url, **kwargs):
        self.log.append((method, url, kwargs))
        if self.fail:
            raise ValueError('https://private.invalid/secret.pdf 10.1234/fake')
        if 'api.openalex.org' in url:
            return Response(json.dumps(self.work).encode())
        if method == 'GET':
            value = self.downloads.get(url)
            if isinstance(value, Exception):
                raise value
            return value or Response(FIX['pdf'].encode())
        if 'storage.invalid' in url:
            return Response(status=self.c)
        form = urllib.parse.parse_qs(kwargs['body'].decode())
        if 'upload' in form:
            return Response(status=self.d)
        return Response(json.dumps({'exists': 1} if self.exists else FIX['authorization']).encode(), self.b)


def attach(api=None, http=None, clean=None, clock=None, item=None):
    return p.attach_pdf(api or API(), item or FIX['item'], 'PARENT01', 'contact@fixture.invalid',
                        http=http or HTTP(), clean_http=clean or HTTP(), clock=clock or Clock(), walltime=lambda: 1234)


def test_full_upload_and_clean_storage_connection():
    api, http, clean = API(), HTTP(), HTTP()
    assert attach(api, http, clean) == (True, '已附上')
    assert '/children?' in api.log[0][1]
    attachment = api.log[1][2][0]
    assert attachment['parentItem'] == 'PARENT01'
    assert attachment['itemType'] == 'attachment' and attachment['linkMode'] == 'imported_file'
    assert attachment['contentType'] == 'application/pdf'
    assert 'cc-by' in attachment['note'] and 'publisher.invalid' in attachment['note']
    assert len(api.log[1][3]['Zotero-Write-Token']) == 32
    assert len(clean.log) == 1
    headers = clean.log[0][2]['headers']
    assert headers == {'Content-Type': FIX['authorization']['contentType']}
    assert not any(key.lower().startswith('zotero') for key in headers)
    assert 'fixture-key' not in str(clean.log)
    assert clean.log[0][2]['body'] == b'fixture-prefix' + FIX['pdf'].encode() + b'fixture-suffix'
    forms = [urllib.parse.parse_qs(row[2]['body'].decode()) for row in http.log if row[0] == 'POST']
    assert forms[0]['filesize'] == [str(len(FIX['pdf'].encode()))]
    assert forms[0]['mtime'] == ['1234000'] and 'md5' in forms[0]
    assert forms[1] == {'upload': ['fixture-upload']}
    assert all(row[2]['headers']['If-None-Match'] == '*' for row in http.log if row[0] == 'POST')
    assert http.log[0][1] == 'https://api.openalex.org/works/https://doi.org/10.1234/fake?api_key=fixture-key'
    assert 'contact@fixture.invalid' in http.log[0][2]['headers']['User-Agent']


def test_exists_never_posts_to_storage():
    api, http, clean = API(), HTTP(exists=True), HTTP()
    assert attach(api, http, clean) == (True, '已附上')
    assert clean.log == []
    assert len([x for x in http.log if x[0] == 'POST']) == 1


@pytest.mark.parametrize('work,item', [({'open_access': {'is_oa': False}}, None),
                                     ({'open_access': {'is_oa': True}}, None),
                                     (None, {**FIX['item'], 'doi': ''})])
def test_no_open_pdf_never_downloads(work, item):
    http, clean = HTTP(work=work), HTTP()
    assert attach(http=http, clean=clean, item=item) == (False, '無開放 PDF')
    assert all('api.openalex.org' in row[1] for row in http.log)
    assert clean.log == []


def single_location():
    work = copy.deepcopy(FIX['work'])
    work['locations'] = []
    return work


def test_html_rejected_and_response_closed():
    response = Response(b'<html>not a PDF</html>')
    assert attach(http=HTTP(single_location(), {FIX['work']['best_oa_location']['pdf_url']: response})) == (False, '下載被拒（非 PDF）')
    assert response.closed


@pytest.mark.parametrize('target', ['http://publisher.invalid/paper', 'ftp://publisher.invalid/paper', '//user:pass@publisher.invalid/paper'])
def test_unsafe_redirect_never_followed(target):
    url = FIX['work']['best_oa_location']['pdf_url']
    http = HTTP(single_location(), {url: Response(status=302, headers={'Location': target})})
    assert attach(http=http) == (False, '轉址不安全')
    assert len(http.log) == 2


@pytest.mark.parametrize('count,reason', [(5, '已附上'), (6, '轉址不安全')])
def test_redirect_limit(count, reason):
    start = FIX['work']['best_oa_location']['pdf_url']
    urls = [start] + [f'https://publisher.invalid/{i}' for i in range(count)]
    responses = {url: Response(status=302, headers={'Location': urls[i + 1]}) for i, url in enumerate(urls[:-1])}
    http = HTTP(single_location(), responses)
    assert attach(http=http)[1] == reason
    assert len([x for x in http.log if x[0] == 'GET' and 'openalex' not in x[1]]) <= 6


def test_stream_over_twenty_mb_without_content_length_stops_immediately():
    response = Response(b'%PDF-' + b'x' * p.LIMIT)
    http = HTTP(single_location(), {FIX['work']['best_oa_location']['pdf_url']: response})
    assert attach(http=http) == (False, '檔案過大')
    assert response.count == p.LIMIT + 1
    assert response.closed


def test_fake_clock_enforces_total_ninety_seconds():
    clock = Clock()
    response = Response(b'%PDF-' + b'x' * 200000, tick=lambda: clock.advance(45))
    http = HTTP(downloads={FIX['work']['best_oa_location']['pdf_url']: response})
    assert attach(http=http, clock=clock) == (False, '下載逾時')
    assert response.count < 200000 and response.closed
    assert clock.now == 90
    assert len([row for row in http.log if row[0] == 'GET' and 'openalex' not in row[1]]) == 1
    assert all(row[2]['timeout'] <= 30 for row in http.log if row[0] == 'GET' and 'openalex' not in row[1])


def test_timeout_fixed_reason():
    http = HTTP(single_location(), {FIX['work']['best_oa_location']['pdf_url']: TimeoutError('private')})
    assert attach(http=http) == (False, '下載逾時')


def test_connection_reset_while_reading_tries_next_location():
    def interrupted():
        raise ConnectionResetError('https://private.invalid/secret.pdf')
    response = Response(tick=interrupted)
    url = FIX['work']['best_oa_location']['pdf_url']
    next_url = FIX['work']['locations'][0]['pdf_url']
    http, api = HTTP(downloads={url: response}), API()
    assert attach(api, http) == (True, '已附上')
    assert response.closed
    assert [row[1] for row in http.log if row[0] == 'GET'][1:] == [url, next_url]
    assert next_url in api.log[1][2][0]['note']


def test_incomplete_read_with_no_fallback_is_download_timeout():
    def interrupted():
        raise http.client.IncompleteRead(b'%PDF-fixture')
    response = Response(tick=interrupted)
    url = FIX['work']['best_oa_location']['pdf_url']
    api, clean = API(), HTTP()
    assert attach(api, HTTP(single_location(), {url: response}), clean) == (False, '下載逾時')
    assert response.closed
    assert [row[0] for row in api.log] == ['GET']
    assert clean.log == []


@pytest.mark.parametrize('failure', [urllib.error.URLError('private'), TimeoutError('private'),
                                     ConnectionResetError('private'), http.client.IncompleteRead(b'private'),
                                     b'not JSON', b'\xff'])
def test_openalex_failure_is_no_open_pdf(failure, monkeypatch, capsys):
    api, http, clean = API(), HTTP(), HTTP()
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url))
        assert method == 'GET' and 'api.openalex.org' in url
        if isinstance(failure, Exception):
            raise failure
        return Response(failure)
    monkeypatch.setattr(http, 'request', request)
    assert attach(api, http, clean) == (False, '無開放 PDF')
    assert len(calls) == 1
    assert [row[0] for row in api.log] == ['GET']
    assert clean.log == []
    captured = capsys.readouterr()
    assert captured.out == captured.err == ''


@pytest.mark.parametrize('extra', [{'links': {'enclosure': {'href': 'https://private.invalid/file'}}}, {'data': {'md5': 'fixture-md5'}}])
def test_real_pdf_child_prevents_any_download(extra):
    child = {'data': {'itemType': 'attachment', 'contentType': 'application/pdf'}, 'links': {}}
    child['data'].update(extra.get('data', {})); child['links'].update(extra.get('links', {}))
    api, http, clean = API([child]), HTTP(), HTTP()
    assert attach(api, http, clean) == (True, '已有 PDF')
    assert len(api.log) == 1 and http.log == clean.log == []


def test_empty_attachment_is_not_a_file():
    api = API([{'data': {'itemType': 'attachment', 'contentType': 'application/pdf', 'md5': ''}}])
    assert attach(api=api) == (True, '已附上')
    assert len(api.log) == 2


def test_fallback_location_records_actual_license():
    http = HTTP(downloads={FIX['work']['best_oa_location']['pdf_url']: Response(b'<html>denied</html>')})
    api = API()
    assert attach(api, http) == (True, '已附上')
    note = api.log[1][2][0]['note']
    assert 'cc-by-nc' in note and 'repository.invalid' in note


@pytest.mark.parametrize('kwargs,reason', [({'b': 413}, 'Zotero 空間不足'), ({'b': 412}, 'Zotero 上傳失敗'),
                                        ({'c': 500}, 'Zotero 上傳失敗'), ({'d': 500}, 'Zotero 上傳失敗')])
def test_upload_failure_deletes_empty_attachment(kwargs, reason):
    api = API()
    assert attach(api, HTTP(**kwargs), HTTP(**kwargs)) == (False, reason)
    assert api.log[-1] == ('DELETE', '/items/PDF12345', None, {'If-Unmodified-Since-Version': '7'})


def test_cleanup_failure_uses_only_upload_failure():
    assert attach(API(fail='DELETE'), HTTP(b=413)) == (False, 'Zotero 上傳失敗')


@pytest.mark.parametrize('item,expected', [({'authors': 'Testing, Author; Next, Person', 'year': 2025, 'titleOrig': 'Title'}, 'Testing2025_Title.pdf'),
                                        ({'authors': '虛構作者', 'year': 2025, 'titleZh': '虛構標題'}, '虛構作者2025_虛構標題.pdf'),
                                        ({'code': 'REF-3A', 'titleOrig': '\\/:*?"<>|\x00'}, 'REF-3A.pdf')])
def test_filename(item, expected):
    assert p.filename(item) == expected


def test_pdf_flow_never_opens_or_writes_files(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('不應碰檔案系統')
    monkeypatch.setattr(builtins, 'open', forbidden)
    monkeypatch.setattr(Path, 'open', forbidden)
    monkeypatch.setattr(Path, 'write_bytes', forbidden)
    monkeypatch.setattr(Path, 'write_text', forbidden)
    assert attach() == (True, '已附上')


def test_clean_real_transport_builds_new_opener_without_zotero_headers(monkeypatch):
    calls, openers = [], []
    class Opener:
        def open(self, request, timeout):
            calls.append(request)
            return Response(status=201)
    def build(*handlers):
        assert any(isinstance(h, p.NoRedirect) for h in handlers)
        value = Opener(); openers.append(value); return value
    monkeypatch.setattr(p.urllib.request, 'build_opener', build)
    first, clean = p.MemoryHTTP(), p.MemoryHTTP()
    clean.request('POST', 'https://storage.invalid/file', headers={'Content-Type': 'application/pdf'}, body=b'%PDF-')
    assert first.opener is not clean.opener and len(openers) == 2
    assert not any(k.lower().startswith('zotero') for k in calls[0].headers)


def test_best_location_without_redundant_oa_flag_still_used():
    work = single_location()
    del work['best_oa_location']['is_oa']
    assert attach(http=HTTP(work)) == (True, '已附上')


def test_archive_runs_pdf_before_vault_and_reused_key_checks_children(setup):
    s = setup
    api, http = API(), HTTP()
    order = []
    def pdf(item, key):
        order.append('pdf')
        return p.attach_pdf(api, item, key, http=http, clean_http=HTTP())
    s.zotero.attach_pdf = pdf
    original = s.factory
    def factory():
        vault = original()
        add = vault.add
        def checked(*args):
            assert order == ['pdf']
            return add(*args)
        vault.add = checked
        return vault
    result = a.archive('典藏 2026-12-10 REF-1A', body(code='REF-1A'), s.data.parent, [], factory, lambda: s.zotero)
    assert result == '已加入 PR #1；Zotero 已建立（PDF：已附上）'
    note = next((s.worker / a.FOLDER).glob('*REF-1A*'))
    assert a.frontmatter(note.read_text())['zotero_pdf'] is True
    assert git(s.worker, 'status', '--porcelain') == ''
    api.log.clear(); http.log.clear()
    api.children = [{'data': {'itemType': 'attachment', 'contentType': 'application/pdf', 'md5': 'fixture'}}]
    assert 'Zotero 已存在，沿用原項目（PDF：已有 PDF）' == s.archive(code='REF-1A', target='zotero')
    assert len(api.log) == 1 and http.log == []


@pytest.mark.parametrize('mode', ['not_oa', 'html', 'unsafe', 'redirects', 'large', 'timeout', 'b413', 'b412', 'c', 'd', 'cleanup', 'exception', 'create'])
def test_every_failure_has_only_fixed_public_message_and_clean_vault(setup, monkeypatch, capsys, mode):
    s = setup
    work = single_location()
    url = work['best_oa_location']['pdf_url']
    downloads, kwargs = {}, {}
    api = API(fail='POST' if mode == 'create' else 'DELETE' if mode == 'cleanup' else None)
    if mode == 'not_oa':
        work['open_access']['is_oa'] = False
    if mode == 'html':
        downloads[url] = Response(b'<html>secret.pdf 10.1234/fake</html>')
    if mode == 'unsafe':
        downloads[url] = Response(status=302, headers={'Location': 'http://private.invalid/secret.pdf'})
    if mode == 'redirects':
        downloads[url] = Response(status=302, headers={'Location': url})
        # 每次回傳獨立轉址回應；Response 可重入且不讀本文。
    if mode == 'large':
        downloads[url] = Response(b'%PDF-' + b'x' * p.LIMIT)
    if mode == 'timeout':
        downloads[url] = TimeoutError('http://private.invalid/secret.pdf 10.1234/fake')
    if mode in ('b413', 'cleanup'):
        kwargs['b'] = 413
    if mode == 'b412':
        kwargs['b'] = 412
    if mode == 'c':
        kwargs['c'] = 403
    if mode == 'd':
        kwargs['d'] = 500
    if mode == 'exception':
        kwargs['fail'] = True
    s.zotero.attach_pdf = lambda item, key: p.attach_pdf(api, item, key, http=HTTP(work, downloads, **kwargs), clean_http=HTTP(**kwargs))
    monkeypatch.chdir(s.data.parent)
    issue = fake_issue(1, 'REF-1A')
    message = a.process_issue(issue, {'EXCLUDED_ITEMS': '[]'}, s.factory, lambda: s.zotero)
    expected = '無開放 PDF' if mode in ('not_oa', 'exception') else '下載被拒（非 PDF）' if mode == 'html' else '轉址不安全' if mode in ('unsafe', 'redirects') else '檔案過大' if mode == 'large' else '下載逾時' if mode == 'timeout' else 'Zotero 空間不足' if mode == 'b413' else 'Zotero 上傳失敗'
    s.api.reply(1, message)
    assert message == '已加入 PR #1；Zotero 已建立（PDF：' + expected + '）'
    captured = capsys.readouterr()
    public = str(s.api.messages) + captured.out + captured.err
    for secret in ('http', 'secret.pdf', '10.1234/fake', 'Fictional', '%PDF-', 'Traceback'):
        assert secret not in public
    note = next((s.worker / a.FOLDER).glob('*REF-1A*'))
    assert a.frontmatter(note.read_text())['zotero_pdf'] is False
    assert git(s.worker, 'status', '--porcelain') == ''
    assert not list(s.worker.rglob('*.pdf'))


def test_no_key_and_news_never_attempt_pdf(setup):
    s = setup
    called = []
    def forbidden(*args):
        called.append(args)
        raise AssertionError('不應處理 PDF')
    s.zotero.attach_pdf = forbidden
    assert s.archive() == '已加入 PR #1；Zotero 已建立'
    assert s.archive(target='zotero') == 'Zotero 已存在，沿用原項目'
    s.zotero.fail = True
    assert 'Zotero 暫時無法建立' in s.archive(code='REF-1A')
    note = next((s.worker / a.FOLDER).glob('*REF-1A*'))
    assert a.frontmatter(note.read_text())['zotero_pdf'] is False
    assert called == []


def test_contact_email_workflow_secret_only():
    text = (Path(__file__).resolve().parents[1] / '.github/workflows/archive_item.yml').read_text()
    assert 'CONTACT_EMAIL: ${{ secrets.CONTACT_EMAIL }}' in text
    assert 'artifact' not in text.lower()


def test_empty_attachment_retry_gets_fresh_write_token():
    api = API(fail='DELETE')
    assert attach(api, HTTP(b=413)) == (False, 'Zotero 上傳失敗')
    api.fail = None
    assert attach(api) == (True, '已附上')
    tokens = [row[3]['Zotero-Write-Token'] for row in api.log if row[0] == 'POST']
    assert len(tokens) == 2 and tokens[0] != tokens[1]


def test_child_matching_does_not_require_extra_metadata():
    assert attach(API([{'data': {'contentType': 'application/pdf'}, 'links': {'enclosure': {}}}])) == (True, '已有 PDF')


def test_runtime_gets_contact_email_from_workflow_environment(monkeypatch, tmp_path):
    # 驗證轉接，不讀或印任何真實 secret。
    import shutil
    root = tmp_path / 'source'
    (root / 'data').mkdir(parents=True)
    shutil.copy(Path(__file__).parent / 'fixtures/archive/report.json', root / 'data/2026-12-10.json')
    monkeypatch.chdir(root)
    seen = []
    class Fake:
        def __init__(self, key, user_id, collection, contact_email):
            seen.append(contact_email)
        def find(self, item):
            return 'PARENT01'
        def attach_pdf(self, item, key):
            return False, '無開放 PDF'
    monkeypatch.setattr(a, 'Zotero', Fake)
    issue = fake_issue(1, 'REF-1A')
    issue['body'] = body(code='REF-1A', target='zotero')
    result = a.process_issue(issue, {'EXCLUDED_ITEMS': '[]', 'CONTACT_EMAIL': 'contact@fixture.invalid'})
    assert result == 'Zotero 已存在，沿用原項目（PDF：無開放 PDF）'
    assert seen == ['contact@fixture.invalid']


def test_missing_openalex_key_is_no_pdf_without_http(monkeypatch, capsys):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    http = HTTP()
    assert attach(http=http) == (False, "無開放 PDF")
    assert not http.log
    assert not capsys.readouterr().out
