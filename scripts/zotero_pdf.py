"""開放 PDF 只在記憶體流動；公開結果限於固定字串。"""
from __future__ import annotations

import hashlib
import html
import http.client as http_client
import json
import re
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request

try:
    from .collect_cdj import canonical, Invalid
    from .openalex_client import client as openalex_client
except ImportError:
    from collect_cdj import canonical, Invalid
    from openalex_client import client as openalex_client

LIMIT = 20 * 1024 * 1024
REASONS = frozenset(('已附上', '已有 PDF', '無開放 PDF', '下載被拒（非 PDF）',
                     '轉址不安全', '檔案過大', '下載逾時', 'Zotero 空間不足', 'Zotero 上傳失敗'))


class PDFError(Exception):
    """內部只攜帶固定原因，不保留服務訊息。"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MemoryHTTP:
    """不持有認證、Cookie 或預設 Zotero 標頭的獨立連線。"""
    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, method, url, *, headers=None, body=None, timeout=30):
        request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
        try:
            return self.opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as response:
            # 包含轉址、413、412；呼叫端只檢查狀態，不讀錯誤本文。
            return response


def secure(url):
    try:
        value = urllib.parse.urlsplit(url)
        return value.scheme == 'https' and bool(value.hostname) and not value.username and not value.password and not any(ord(c) < 33 or ord(c) == 127 for c in url)
    except (ValueError, TypeError):
        return False


def is_cdj(item):
    return isinstance(item.get('code'), str) and re.fullmatch(
        r'CDJ-[1-9][0-9]{0,3}-[1-9][0-9]{0,2}', item['code']) is not None


def cdj_pdf_url(url):
    if not secure(url):
        return False
    try:
        canonical(url, 'FileLoad')
        return True
    except Invalid:
        return False


def filename(item):
    separator = r';|；|、|\n' if is_cdj(item) else r';|；|\n'
    author = re.split(separator, str(item.get('authors') or ''))[0].split(',')[0].strip()
    year = str(item.get('year') or '')
    title = str(item.get('titleOrig') or item.get('titleZh') or '')[:40]
    clean = lambda text: re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f]', '', text).strip().strip('.')
    parts = [clean(author + year), clean(title)]
    name = '_'.join(part for part in parts if part)
    return (name or clean(str(item.get('code') or 'REF'))) + '.pdf'


def json_response(response):
    # 只讀成功的 JSON；上限避免把異常服務回應整份留在記憶體。
    raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise PDFError('Zotero 上傳失敗')
    return json.loads(raw)


def locations(work):
    if work.get('open_access', {}).get('is_oa') is not True:
        return []
    best = work.get('best_oa_location')
    values = [{**best, 'is_oa': best.get('is_oa', True)}] if isinstance(best, dict) else []
    values += work.get('locations') or []
    result, seen = [], set()
    for location in values:
        if not isinstance(location, dict) or location.get('is_oa') is not True:
            continue
        url = location.get('pdf_url')
        if isinstance(url, str) and url and url not in seen:
            seen.add(url)
            result.append((url, str(location.get('license') or '')))
    return result


def download(http, url, deadline, clock, *, allowed=secure):
    redirects = 0
    while True:
        if not allowed(url):
            raise PDFError('轉址不安全')
        remaining = deadline - clock()
        if remaining <= 0:
            raise PDFError('下載逾時')
        try:
            with http.request('GET', url, timeout=min(30, remaining)) as response:
                if clock() >= deadline:
                    raise PDFError('下載逾時')
                if response.status in (301, 302, 303, 307, 308):
                    if redirects >= 5 or not response.headers.get('Location'):
                        raise PDFError('轉址不安全')
                    try:
                        url = urllib.parse.urljoin(url, response.headers['Location'])
                    except ValueError:
                        raise PDFError('轉址不安全') from None
                    redirects += 1
                    continue
                if response.status != 200:
                    raise PDFError('下載被拒（非 PDF）')
                data = bytearray()
                while True:
                    if clock() >= deadline:
                        raise PDFError('下載逾時')
                    # 不信 Content-Length；至多多讀一個 byte 即拒絕。
                    # read1 每次至多一次底層讀取，避免慢速串流讓 read 等滿區塊而跨過總期限。
                    sock = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
                    if sock is not None:
                        remaining = deadline - clock()
                        if remaining <= 0:
                            raise PDFError('下載逾時')
                        sock.settimeout(min(30, remaining))
                    read = getattr(response, 'read1', response.read)
                    chunk = read(min(65536, LIMIT + 1 - len(data)))
                    if clock() >= deadline:
                        raise PDFError('下載逾時')
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > LIMIT:
                        raise PDFError('檔案過大')
                    if len(data) >= 5 and not data.startswith(b'%PDF-'):
                        raise PDFError('下載被拒（非 PDF）')
                if not data.startswith(b'%PDF-'):
                    raise PDFError('下載被拒（非 PDF）')
                return bytes(data), url
        except (TimeoutError, OSError, http_client.HTTPException):
            raise PDFError('下載逾時') from None


def has_pdf(api, key):
    start = 0
    while True:
        values, _ = api.request('GET', '/items/' + key + '/children?' + urllib.parse.urlencode({'limit': 100, 'start': start}))
        if not isinstance(values, list):
            raise PDFError('Zotero 上傳失敗')
        for entry in values:
            data = entry.get('data', {})
            if data.get('contentType') == 'application/pdf' and (entry.get('links', {}).get('enclosure') is not None or data.get('md5')):
                return True
        if len(values) < 100:
            return False
        start += len(values)


def upload(api, http, clean_http, item, parent, pdf, source, license, walltime):
    name = filename(item)
    attachment = {'itemType': 'attachment', 'linkMode': 'imported_file', 'parentItem': parent,
                  'title': name, 'contentType': 'application/pdf', 'filename': name,
                  'note': '<p>來源：' + html.escape(source) + '</p><p>授權：' + html.escape(license) + '</p>'}
    # 每次建附件各用一個寫入 token；清理失敗後再試不沿用已刪附件的 token。
    token = uuid.uuid4().hex
    key, version = None, None
    try:
        result, response_headers = api.request('POST', '/items', [attachment], {'Zotero-Write-Token': token})
        entry = result.get('successful', {}).get('0')
        if not isinstance(entry, dict) or not re.fullmatch(r'[A-Z0-9]{8}', str(entry.get('key', ''))):
            raise PDFError('Zotero 上傳失敗')
        key = entry['key']
        version = entry.get('version') or entry.get('data', {}).get('version') or next((v for k, v in response_headers.items() if k.lower() == 'last-modified-version'), None)
        url = api.base + '/items/' + key + '/file'
        headers = {**api.headers, 'Content-Type': 'application/x-www-form-urlencoded', 'If-None-Match': '*'}
        form = {'md5': hashlib.md5(pdf).hexdigest(), 'filename': name, 'filesize': len(pdf), 'mtime': int(walltime() * 1000)}
        with http.request('POST', url, headers=headers, body=urllib.parse.urlencode(form).encode()) as response:
            if response.status == 413:
                raise PDFError('Zotero 空間不足')
            if response.status != 200:
                raise PDFError('Zotero 上傳失敗')
            authorization = json_response(response)
        if authorization.get('exists') == 1:
            return
        target = authorization['url']
        if not secure(target):
            raise PDFError('Zotero 上傳失敗')
        body = authorization['prefix'].encode() + pdf + authorization['suffix'].encode()
        # 絕不使用 JSONAPI 或含 Zotero 認證的連線；不跟隨儲存站轉址。
        with clean_http.request('POST', target, headers={'Content-Type': authorization['contentType']}, body=body) as response:
            if response.status != 201:
                raise PDFError('Zotero 上傳失敗')
        with http.request('POST', url, headers=headers, body=urllib.parse.urlencode({'upload': authorization['uploadKey']}).encode()) as response:
            if response.status != 204:
                raise PDFError('Zotero 上傳失敗')
    except Exception as error:
        reason = str(error) if isinstance(error, PDFError) and str(error) in REASONS else 'Zotero 上傳失敗'
        if key:
            try:
                if not str(version or '').isdigit():
                    raise PDFError('Zotero 上傳失敗')
                api.request('DELETE', '/items/' + key, headers={'If-Unmodified-Since-Version': str(version)})
            except Exception:
                reason = 'Zotero 上傳失敗'
        raise PDFError(reason) from None


def attach_pdf(api, item, key, contact_email='', *, http=None, clean_http=None, clock=time.monotonic, walltime=time.time):
    """所有失敗都消化成固定公開結果；不印例外，也不寫任何檔案。"""
    try:
        http = http or MemoryHTTP()
        clean_http = clean_http or MemoryHTTP()
        if has_pdf(api, key):
            return True, '已有 PDF'
        if is_cdj(item):
            direct = item.get('pdfUrl')
            if not direct:
                return False, '無開放 PDF'
            pdf, final_url = download(http, direct, clock() + 90, clock, allowed=cdj_pdf_url)
            upload(api, http, clean_http, item, key, pdf, final_url, '', walltime)
            return True, '已附上'
        doi = re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', str(item.get('doi') or '').strip(), flags=re.I)
        if not doi:
            return False, '無開放 PDF'
        headers = {'Accept': 'application/json', 'User-Agent': 'NPO-Briefing-Harvester/2.0' + (f' (mailto:{contact_email})' if contact_email else '')}
        endpoint = 'https://api.openalex.org/works/https://doi.org/' + urllib.parse.quote(doi, safe='/')
        def request_openalex(url, request_headers, timeout):
            with http.request('GET', url, headers=request_headers, timeout=timeout) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise PDFError('無開放 PDF')
                return response.status, response.headers, raw

        work = openalex_client.get(endpoint, headers=headers, timeout=30, request=request_openalex)
        try:
            candidates = locations(work) if work is not None else []
        except (TypeError, AttributeError, ValueError):
            return False, '無開放 PDF'
        if not candidates:
            return False, '無開放 PDF'
        deadline = clock() + 90
        reason = '無開放 PDF'
        for url, license in candidates:
            try:
                pdf, final_url = download(http, url, deadline, clock)
            except PDFError as error:
                reason = str(error)
                continue
            upload(api, http, clean_http, item, key, pdf, final_url, license, walltime)
            return True, '已附上'
        return False, reason
    except PDFError as error:
        return False, str(error) if str(error) in REASONS else 'Zotero 上傳失敗'
    except Exception:
        return False, 'Zotero 上傳失敗'
