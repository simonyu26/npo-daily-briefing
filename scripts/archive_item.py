"""規格 14：只典藏指定公開條目；對外訊息不包含私人筆記庫路徑。"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from zoneinfo import ZoneInfo
import urllib.error
import urllib.parse
import urllib.request

import yaml

try:
    from .zotero_pdf import attach_pdf, REASONS as PDF_REASONS
    from . import collect_cdj as cdj
except ImportError:
    from zotero_pdf import attach_pdf, REASONS as PDF_REASONS
    import collect_cdj as cdj

SOURCE_REPO = 'simonyu26/npo-daily-briefing'
VAULT_REPO = 'simonyu26/Obsidian-Vault'
BRANCH = 'briefing/pending'
FOLDER = '01_NPO知識庫與每日情報'
CATALOG = '## 📚 已典藏之 NPO 情報與學術文獻目錄'
SOFT_DEADLINE = 15 * 60
GIT_TIMEOUT = 120
CDJ_CODE = r'CDJ-[1-9][0-9]{0,3}-[1-9][0-9]{0,2}'
CODE = rf'(?:{CDJ_CODE}|(?!CDJ-)[A-Z]{{2,4}}-[0-9][A-Z]?)'
CDJ_JOURNAL = '社區發展季刊'

def read_exact(path):
    return path.read_bytes().decode('utf-8')


class ArchiveError(Exception):
    """只使用可公開的固定訊息；不回傳 HTTP / git 原始錯誤。"""


class Excluded(ArchiveError):
    pass


def parse_custom_tags(raw):
    # Only ASCII spaces surrounding comma-separated tokens are permitted.
    parts = raw.split(',')
    tags = [part.strip(' ') for part in parts]
    if len(tags) > 10 or any(len(tag) > 40 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', tag)
                             for tag in tags):
        raise ArchiveError('標籤格式不符，未處理')
    return list(dict.fromkeys(tags))


def parse_request(title, body):
    pattern = rf'date: ([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\ncode: ({CODE})\ntarget: (both|zotero)'
    normalized = body.replace('\r\n', '\n')
    # Preserve the legacy three-line form (including its outer whitespace).
    match = re.fullmatch(pattern, normalized.strip())
    extra_tags = []
    if not match:
        # Unlike str.strip(), removing only outer LF does not hide invalid
        # tabs, Unicode spaces or other control characters in the tag line.
        lines = normalized.strip('\n').split('\n')
        match = re.fullmatch(pattern, '\n'.join(lines[:3]))
        if not match or len(lines) < 4 or not lines[3].startswith('tags:'):
            raise ArchiveError('格式不符，未處理')
        if len(lines) != 4:
            raise ArchiveError('標籤格式不符，未處理')
        extra_tags = parse_custom_tags(lines[3][len('tags:'):])
    date, code, target = match.groups()
    try:
        dt.date.fromisoformat(date)
    except ValueError:
        raise ArchiveError('格式不符，未處理') from None
    if title != f'典藏 {date} {code}':
        raise ArchiveError('格式不符，未處理')
    return date, code, target, extra_tags



def parse_batch(title, body):
    match = re.fullmatch(r'典藏 批次 ([1-9][0-9]?) 則', title)
    if not match or not 1 <= int(match[1]) <= 20:
        raise ArchiveError('格式不符，未處理')
    blocks, current = [], []
    for line in body.replace('\r\n', '\n').split('\n'):
        if line.strip(' ') == '':
            if current:
                blocks.append('\n'.join(current))
                current = []
        else:
            current.append(line)
    if current:
        blocks.append('\n'.join(current))
    if len(blocks) != int(match[1]):
        raise ArchiveError('格式不符，未處理')
    return blocks


def parse_batch_block(block):
    # Reuse the exact single-item grammar, including custom-tag validation.
    lines = block.split('\n')
    if len(lines) < 3:
        raise ArchiveError('格式不符，未處理')
    date = re.fullmatch(r'date: ([0-9]{4}-[0-9]{2}-[0-9]{2})', lines[0])
    code = re.fullmatch(rf'code: ({CODE})', lines[1])
    if not date or not code:
        raise ArchiveError('格式不符，未處理')
    return parse_request(f'典藏 {date[1]} {code[1]}', block)


def standard_tags(item, parent=None):
    # Match the template's rule: own tags, parent tags, then the defaults.
    for source in (item, parent or {}):
        raw = source.get('tags')
        if isinstance(raw, list):
            tags = list(dict.fromkeys(tag for tag in raw if isinstance(tag, str) and tag))
            if tags:
                return tags
    return ['strategy', 'innovation']


def is_cdj(item):
    return isinstance(item.get('code'), str) and re.fullmatch(CDJ_CODE, item['code']) is not None


def taipei_today(now=None):
    tz = ZoneInfo('Asia/Taipei')
    return (dt.datetime.now(tz) if now is None else now.astimezone(tz)).date().isoformat()


def collection_date(request_date, item, today):
    return today if is_cdj(item) else request_date


def load_cdj_item(root, date, code):
    """Read only the published, unexcluded article matching the permanent code."""
    try:
        n = int(code.split('-')[1])
        config = cdj.load_config(Path(root) / 'config' / 'cdj_exclusions.json')
    except (ValueError, cdj.Invalid):
        raise ArchiveError('排除清單格式不符，未處理') from None
    if n in config.issues:
        raise Excluded('已排除，未處理')
    try:
        issue = cdj.read_json(Path(root) / 'data' / 'journals' / 'cdj' / f'{n}.json')
        if (type(issue['issueNumber']) is not int or issue['issueNumber'] != n
                or cdj.iso_date(issue['pubDate']) != date
                or issue['publicationMonth'] != date[:7]
                or not isinstance(issue['articles'], list)):
            raise ValueError
        matches = [article for article in issue['articles'] if article.get('code') == code]
        if len(matches) != 1:
            raise ValueError
        article = matches[0]
        url, ident, _ = cdj.canonical(article['url'], 'Content')
        if cdj.excluded(n, ident, config):
            raise Excluded('已排除，未處理')
        aliases = config.aliases.get(n, {})
        related = [old if new == ident else new for old, new in aliases.items() if ident in (old, new)]
        urls = [url, *(cdj.url_for('Content', other) for other in related)]
        # All bibliographic fields and tags are taken from the trusted period file,
        # never from the request. Unknown author/abstract remain empty.
        for name in ('titleZh', 'authors', 'pubDate', 'abstractZh', 'pdfUrl'):
            if type(article[name]) is not str:
                raise ValueError
        if not article['titleZh'].strip() or not isinstance(article['tags'], list) or any(
                not isinstance(tag, str) or not tag.strip() for tag in article['tags']):
            raise ValueError
        pub = cdj.iso_date(article['pubDate']) if article['pubDate'] else date
        if pub[:7] != date[:7]:
            raise ValueError
        # A newly applied bibliography-only override also suppresses stale abstracts.
        abstract = '' if article.get('bibliographyOnly') is True or cdj.bibliography_only(n, ident, config) else article['abstractZh']
        tags = list(dict.fromkeys(article['tags']))
        return {'code': code, 'titleZh': article['titleZh'], 'authors': article['authors'],
                'abstractZh': abstract, 'url': url, 'pdfUrl': article['pdfUrl'],
                'issueNumber': n, 'issuePubDate': date, 'publicationMonth': date[:7],
                'pubDate': pub, 'year': int(date[:4]), 'journal': CDJ_JOURNAL,
                'tags': tags, '_cdjUrls': urls}, False
    except (OSError, ValueError, KeyError, TypeError, AttributeError, cdj.Invalid):
        raise ArchiveError('格式不符，未處理') from None


def load_item(root, date, code):
    if re.fullmatch(CDJ_CODE, code):
        return load_cdj_item(root, date, code)
    if not re.fullmatch(CODE, code):
        raise ArchiveError('格式不符，未處理')
    try:
        report = json.loads((Path(root) / 'data' / f'{date}.json').read_text(encoding='utf-8'))
        matches = [(item, main, article) for article in report['articles']
                   for item, main in [(article, True), *((ref, False) for ref in article.get('refs', []))]
                   if item.get('code') == code]
        matches.extend((paper, False, None) for paper in report.get('papers', []) if paper.get('code') == code)
        if report.get('date') != date or len(matches) != 1:
            raise ValueError
        item, main, parent = matches[0]
        return {**item, 'tags': standard_tags(item, parent if not main else None)}, main
    except (OSError, ValueError, KeyError, TypeError):
        raise ArchiveError('格式不符，未處理') from None


def doi(value):
    return re.sub(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', '', str(value or '').strip(), flags=re.I).casefold()


def same_item(a, b):
    if is_cdj(a):
        # Permanent code and explicitly confirmed URL aliases only, no title guessing.
        if is_cdj(b) and a['code'] == b['code']:
            return True
        if b.get('url') and b['url'] in a.get('_cdjUrls', [a.get('url')]):
            return True
    return bool((a.get('url') and a['url'] == b.get('url')) or
                (doi(a.get('doi')) and doi(a.get('doi')) == doi(b.get('doi'))))


def exclusions(raw):
    if not raw:
        raise ArchiveError('排除清單尚未設定，未處理')
    try:
        entries = json.loads(raw or '[]')
        if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            raise ValueError
        return entries
    except (ValueError, TypeError):
        raise ArchiveError('排除清單格式不符，未處理') from None


def is_excluded(item, entries):
    return any(same_item(item, e) or (item.get('zotero_key') and item['zotero_key'] == e.get('zotero_key')) for e in entries)


def short_title(item):
    raw = item.get('shortTitle') or re.split(r'[：:、，,—]', re.sub(r'^【[^】]+】\s*', '', item.get('titleZh', '')))[0]
    clean = re.sub(r'[\\/*?:"<>|\[\]#\x00-\x1f]', '', raw)
    return re.sub(r'\s+', ' ', clean).strip()[:14].strip('. ') or 'briefing'


def filename(date, item):
    if is_cdj(item):
        prefix = f"{date}_{item['code']}_"
        title = re.sub(r'[\\/*?:"<>|\[\]#\x00-\x1f\x7f-\x9f]', '', item['titleZh'])
        title = re.sub(r'\s+', ' ', title).strip()[:60].strip('. ') or 'cdj'
        limit = 220 - len((prefix + '.md').encode('utf-8'))
        title = title.encode('utf-8')[:limit].decode('utf-8', errors='ignore').rstrip('. ') or 'cdj'
        return prefix + title + '.md'
    return f"{date}_{item['code']}_{short_title(item)}.md"


def scalar(value):
    return json.dumps(str(value or ''), ensure_ascii=False)


def publication_date(item):
    """Only use a valid source date or year; never manufacture precision."""
    value = item.get('publicationMonth') if is_cdj(item) else item.get('pubDate')
    if isinstance(value, str) and re.fullmatch(r'[0-9]{4}(?:-[0-9]{2}(?:-[0-9]{2})?)?', value):
        try:
            parts = [int(part) for part in value.split('-')]
            dt.date(*(parts + [1] * (3 - len(parts))))
            return value
        except ValueError:
            pass
    value = item.get('year')
    if type(value) in (int, str) and re.fullmatch(r'[0-9]{4}', str(value)) and int(value) > 0:
        return str(value)
    return None


def md_label(value):
    # Preserve displayed text while preventing Markdown / HTML control syntax.
    return re.sub(r'([\\`*_[\]{}!|#~()])', r'\\\1', html.escape(str(value), quote=False))


def cdj_markdown(item, date, key, zotero_pdf):
    title, authors = item['titleZh'], item['authors']
    display_title = md_label(' '.join(title.split()))
    display_authors = md_label(' '.join(authors.split()))
    published = item['publicationMonth']
    issue = item['issueNumber']
    abstract = item['abstractZh']
    source_checked = '只讀到摘要，全文未讀' if abstract.strip() else '只有書目'
    fields = {'type': 'npo-daily-briefing', 'title': title, 'original_title': title,
              'code': item['code'], 'authors': authors, 'publisher': CDJ_JOURNAL,
              'date': date, 'url': item['url'], 'doi': ''}
    tags = item['tags']
    lines = ['---', *(f'{name}: {scalar(value)}' for name, value in fields.items()),
             f'year: {published[:4]}', f'issue: {issue}',
             'zotero_key: ' + (scalar(key) if key else 'null'),
             'zotero_pdf: ' + str(bool(zotero_pdf)).lower(),
             'published: ' + scalar(published), 'source_checked: ' + scalar(source_checked),
             'tags:' if tags else 'tags: []', *(f'  - {scalar(tag)}' for tag in tags),
             'status: inbox', '---', '', f'# 📌 {display_title}', '',
             f'- **📖 原文文獻名稱**：*{display_title}*',
             f'- **👤 作者／機構**：{display_authors}（*{CDJ_JOURNAL}*，{published}，第 {issue} 期）',
             f'- **🔗 原始文本連結**：[開啟原始文本]({item["url"]})',
             '- **🕸️ 概念雙向連結**：' + ' ｜ '.join(
                 '[[%s]]' % tag for tag in tags if not re.search(r'[\[\]|#\r\n]', tag)),
             '', '> [!info] 1. 核心事實摘要與實證引句',
             *('> ' + md_label(line) for line in (abstract if abstract.strip() else '只有書目').splitlines()),
             f'> 出處：{CDJ_JOURNAL}第 {issue} 期，衛生福利部社會及家庭署',
             '', '> [!warning] 2. 批判性觀點與台日東亞反思', '> （由 Simon 填寫）',
             '', '> [!tip] 3. 顧問實務洞察與行動處方', '> （由 Simon 填寫）',
             '', '> [!question] 4. 課堂備課與研討提問', '> （由 Simon 填寫）',
             '', '---', '> [!note] 💡 5 分鐘知識產出工作區（Zettelkasten 反思區）',
             '> - **這篇與我目前哪個研究／機構專案產生連結？**：',
             '> - **用自己的話重寫一個最核心的洞見**：',
             '> - **本週可立即實驗或轉化為簡報／文章的題目**：', '']
    return '\n'.join(lines)


def markdown(item, main, date, key, zotero_pdf=False):
    """沿用網頁 buildZettelkastenMarkdown 四個 callout 與反思區。"""
    if is_cdj(item):
        return cdj_markdown(item, date, key, zotero_pdf)
    title = item.get('titleZh') or item['code']
    original = item.get('titleOrig') or title
    authors = item.get('authors') or ''
    publisher = item.get('publisher') or item.get('journal') or ''
    tags = item.get('tags') or ['strategy', 'innovation']
    concepts = item.get('concepts') or []
    published = publication_date(item)
    year = int(published[:4]) if published else 'null'
    details = ', '.join(part for part in (f'*{publisher}*' if publisher else '', published) if part)
    author_detail = f'（{details}）' if details else ''
    fields = {'type': 'npo-daily-briefing', 'title': title, 'original_title': original,
              'code': item['code'], 'authors': authors, 'publisher': publisher, 'date': date,
              'url': item.get('url'), 'doi': item.get('doi')}
    lines = ['---', *(f'{name}: {scalar(value)}' for name, value in fields.items()),
             f'year: {year}', 'zotero_key: ' + (scalar(key) if key else 'null'),
             'zotero_pdf: ' + str(bool(zotero_pdf)).lower(), 'published: ' + (scalar(published) if published else 'null'), 'source_checked: "未核對"', 'tags:',
             *(f'  - {scalar(tag)}' for tag in tags)]
    if concepts:
        lines += ['concepts:', *(f'  - {scalar(c)}' for c in concepts)]
    links = ' ｜ '.join(dict.fromkeys(f'[[{c}]]' for c in [*concepts, *tags] if c))
    lines += ['status: inbox', '---', '', f'# 📌 {title}', '',
              f'- **📖 原文文獻名稱**：*{original}*',
              *([f'- **👤 作者／機構**：{authors}{author_detail}'] if authors else ([f'- **來源**：{details}'] if details else [])),
              f'- **🔗 原始文本連結**：[開啟原始文本]({item.get("url", "")})' + (f' ｜ DOI: `{item["doi"]}`' if item.get('doi') else ''),
              f'- **🕸️ 概念雙向連結**：{links}', '']
    if item.get('tldr'):
        lines += ['> [!abstract] ⚡ 30 秒決策者摘要 (TL;DR)', '> ' + item['tldr'], '']
    lines += ['> [!info] 1. 核心事實摘要與實證引句']
    if main:
        for bullet in item.get('bullets', []):
            lines.append('> - ' + str(bullet.get('text', '')).replace('\n', '\n> '))
            if bullet.get('quote'):
                lines.append('>   > 「' + str(bullet['quote']).replace('\n', '\n>   > ') + '」')
    else:
        lines.append('> - ' + str(item.get('summaryZh', '') if item['code'].startswith('PAP-') else item.get('point', '')))
    critical = item.get('critiques', []) if main else ([('對台灣的意義：' + item['point'])] if item['code'].startswith('PAP-') and item.get('point') else [item.get('value', '')])
    lines += ['', '> [!warning] 2. 批判性觀點與台日東亞反思',
              *(f'> - {p}' for p in critical if p), '', '> [!tip] 3. 顧問實務洞察與行動處方',
              '> ' + str((item.get('consultant') if main else item.get('deep')) or '（建議結合組織治理與合規實務進行內部檢視）')]
    if item.get('action'):
        lines.append('> - **🎯 下週可以做的一件事**：' + item['action'])
    question = item.get('teachingQ') if main else f'請結合《{original}》探討其對台灣與亞洲 NPO 策略與使命創新之實務啟示。'
    lines += ['', '> [!question] 4. 課堂備課與研討提問', '> ' + str(question or '')]
    if item.get('abstractZh') or item.get('abstractOrig'):
        lines += ['', '## 📄 論文實證摘要 (Abstract)']
        for name, label in [('abstractZh', '中文摘要'), ('abstractOrig', 'Original Abstract')]:
            if item.get(name):
                lines.append(f'- **{label}**：{item[name]}')
    lines += ['', '---', '> [!note] 💡 5 分鐘知識產出工作區（Zettelkasten 反思區）',
              '> - **這篇與我目前哪個研究／機構專案產生連結？**：', '> - **用自己的話重寫一個最核心的洞見**：',
              '> - **本週可立即實驗或轉化為簡報／文章的題目**：', '']
    return '\n'.join(lines)


def is_catalog_heading(line):
    return bool(re.fullmatch(re.escape(CATALOG) + r'(?:（[^\r\n]*）)?', line))


def catalog_position(text):
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if is_catalog_heading(line.rstrip('\r\n'))]
    if len(starts) != 1:
        raise ArchiveError('總導覽格式不符，未處理')
    start = starts[0] + 1
    end = next((i for i in range(start, len(lines)) if re.match(r'^#{1,2} ', lines[i])), len(lines))
    entries = [i for i in range(start, end) if lines[i].lstrip().startswith('- ')]
    at = entries[-1] + 1 if entries else start
    return lines, at


def append_catalog(text, entry):
    if '\n' in entry or '\r' in entry:
        raise ArchiveError('目錄條目必須為單行，未處理')
    lines, at = catalog_position(text)
    newline = '\r\n' if '\r\n' in text else '\n'
    if at and not lines[at - 1].endswith(('\n', '\r')):
        raise ArchiveError('總導覽缺少換行，未處理')
    lines.insert(at, entry + newline)
    return ''.join(lines)


def catalog_additions(before, after):
    old, at = catalog_position(before)
    new = after.splitlines(keepends=True)
    size = len(new) - len(old)
    extra = new[at:at + size]
    if size < 0 or new[:at] != old[:at] or new[at + size:] != old[at:] or any(not line.startswith('- ') for line in extra):
        raise ArchiveError('總導覽包含非追加變更，未處理')
    return [line.rstrip('\r\n') for line in extra]


def safe_path(root, relative):
    rel = PurePosixPath(relative)
    if rel.is_absolute() or '..' in rel.parts or any(part in ('00_閱讀書摘', '02_宗教基本法研讀', '03_教學工作室', '.obsidian') for part in rel.parts) or len(rel.parts) < 2 or rel.parts[0] != FOLDER or not relative.endswith('.md'):
        raise ArchiveError('寫入範圍不符，未處理')
    root = Path(root).resolve()
    path = root.joinpath(*rel.parts)
    if path.is_symlink() or not path.resolve().is_relative_to(root) or any(root.joinpath(*rel.parts[:i]).is_symlink() for i in range(1, len(rel.parts))):
        raise ArchiveError('寫入範圍不符，未處理')
    return path


def frontmatter(text):
    match = re.match(r'\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)', text, re.S)
    if not match:
        return {}
    try:
        value = yaml.safe_load(match.group(1))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, yaml.YAMLError):
        raise ArchiveError('既有筆記欄位無法核對，未處理') from None


class JSONAPI:
    def __init__(self, base, token, headers=None):
        self.base, self.token, self.headers = base, token, headers or {}

    def request(self, method, path, data=None, headers=None):
        body = None if data is None else json.dumps(data, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(self.base + path, data=body, method=method,
                    headers={'Content-Type': 'application/json', **self.headers, **(headers or {})})
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                raw = response.read()
                return (json.loads(raw) if raw else None), dict(response.headers)
        except (OSError, ValueError):
            raise ArchiveError('服務暫時無法使用') from None


class GitHub:
    def __init__(self, token, repo):
        if not token:
            raise ArchiveError('典藏連線尚未設定')
        self.repo = repo
        self.api = JSONAPI('https://api.github.com', token, {'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'})

    def request(self, method, path, data=None):
        return self.api.request(method, '/repos/' + self.repo + path, data)[0]

    def pending(self):
        prs = self.request('GET', '/pulls?' + urllib.parse.urlencode({'state': 'open', 'base': 'main', 'head': 'simonyu26:' + BRANCH}))
        return next((p for p in prs if p['head']['ref'] == BRANCH and p['base']['ref'] == 'main'), None)

    def save_pr(self, number, title, body):
        payload = {'title': title, 'body': body}
        if number:
            return self.request('PATCH', f'/pulls/{int(number)}', payload)['number']
        return self.request('POST', '/pulls', {**payload, 'head': BRANCH, 'base': 'main'})['number']

    def reply(self, number, message):
        # Callers pass only public status strings, never exception text or paths.
        self.request('POST', f'/issues/{int(number)}/comments', {'body': message})
        self.request('PATCH', f'/issues/{int(number)}', {'state': 'closed'})

    def open_archive_issues(self):
        """由舊到新讀取所有待典藏 issue，API 篩選之外仍逐則檢查。"""
        result = []
        page = 1
        while True:
            query = urllib.parse.urlencode({'state': 'open', 'creator': 'simonyu26', 'labels': '典藏',
                                           'sort': 'created', 'direction': 'asc', 'per_page': 100, 'page': page})
            issues = self.request('GET', '/issues?' + query)
            if not isinstance(issues, list):
                raise ArchiveError('暫時無法讀取待典藏清單')
            result.extend(issue for issue in issues if eligible_issue(issue))
            if len(issues) < 100:
                return result
            page += 1

    def issue(self, number):
        return self.request('GET', f'/issues/{int(number)}')


def eligible_issue(issue):
    return (isinstance(issue, dict) and issue.get('state') == 'open' and 'pull_request' not in issue
            and isinstance(issue.get('user'), dict) and issue['user'].get('login') == 'simonyu26'
            and any(isinstance(label, dict) and label.get('name') == '典藏' for label in issue.get('labels', []))
            and type(issue.get('number')) is int and issue['number'] > 0)


class Zotero:
    def __init__(self, key, user_id, collection='', contact_email=''):
        if not key or not re.fullmatch(r'[0-9]+', user_id or ''):
            raise ArchiveError('Zotero 尚未設定')
        self.collection = collection
        self.contact_email = contact_email
        self.api = JSONAPI('https://api.zotero.org/users/' + user_id, key, {'Zotero-API-Key': key, 'Zotero-API-Version': '3'})

    def attach_pdf(self, item, key):
        return attach_pdf(self.api, item, key, self.contact_email)

    def find(self, item):
        for query in dict.fromkeys(q for q in [doi(item.get('doi')), item.get('url'), *(item.get('_cdjUrls', []) if is_cdj(item) else [])] if q):
            start = 0
            while True:
                page, headers = self.api.request('GET', '/items?' + urllib.parse.urlencode({'q': query, 'qmode': 'everything', 'limit': 100, 'start': start}))
                for record in page:
                    value = record.get('data', record)
                    if same_item(item, {'doi': value.get('DOI') or (re.search(r'^DOI: (.+)$', value.get('extra', ''), re.M).group(1) if re.search(r'^DOI: (.+)$', value.get('extra', ''), re.M) else ''), 'url': value.get('url')}):
                        return record['key']
                start += len(page)
                total = next((int(v) for k, v in headers.items() if k.lower() == 'total-results'), None)
                if not page or (total is not None and start >= total) or (total is None and len(page) < 100):
                    break
        return None

    def create(self, item, main):
        value = {'itemType': 'webpage' if main else 'journalArticle', 'title': item.get('titleOrig') or item.get('titleZh') or item['code'],
                 'url': item.get('url', ''), 'date': str(item.get('year') or item.get('pubDate') or ''),
                 'creators': [{'creatorType': 'author', 'name': author.strip()} for author in re.split(r';|；|\n', str(item.get('authors') or '')) if author.strip()],
                 'tags': [{'tag': str(t)} for t in item.get('tags', [])]}
        if main:
            value['websiteTitle'] = item.get('publisher') or item.get('journal') or ''
            if doi(item.get('doi')):
                value['extra'] = 'DOI: ' + doi(item.get('doi'))
        else:
            value.update(DOI=doi(item.get('doi')), publicationTitle=item.get('journal') or item.get('publisher') or '')
        if is_cdj(item):
            value.update(date=item['pubDate'], publicationTitle=CDJ_JOURNAL, issue=str(item['issueNumber']),
                         creators=[{'creatorType': 'author', 'name': author.strip()}
                                   for author in re.split(r';|；|、|\n', item['authors']) if author.strip()])
        if self.collection:
            value['collections'] = [self.collection]
        write_token = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:32]
        result, _ = self.api.request('POST', '/items', [value], {'Zotero-Write-Token': write_token})
        success = result.get('successful', {}).get('0')
        unchanged = result.get('unchanged', {}).get('0')
        key = success.get('key') if isinstance(success, dict) else unchanged
        if not key:
            raise ArchiveError('Zotero 暫時無法建立')
        return key


def check_branch(branch):
    if branch != BRANCH or not branch.startswith('briefing/'):
        raise ArchiveError('推送目標不符，未處理')


class GitVault:
    def __init__(self, root, github, run=subprocess.run, env=None):
        self.root, self.github, self.run = Path(root), github, run
        self.env = {**os.environ, **(env or {}), 'GIT_TERMINAL_PROMPT': '0', 'GIT_EDITOR': 'true'}
        self.pr, self.lease = None, None
        self.moc = None

    def git(self, *args, allow_failure=False):
        try:
            result = self.run(['git', *args], cwd=self.root, env=self.env,
                              capture_output=True, timeout=GIT_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ArchiveError('筆記庫版本更新失敗，未處理') from None
        if isinstance(result.stdout, bytes):
            result.stdout = result.stdout.decode('utf-8')
        if result.returncode and not allow_failure:
            raise ArchiveError('筆記庫版本更新失敗，未處理')
        return result

    def find_moc(self):
        folder = self.root / FOLDER
        matches = []
        for path in folder.rglob('*.md'):
            relative = path.relative_to(self.root).as_posix()
            safe_path(self.root, relative)
            if any(is_catalog_heading(line) for line in read_exact(path).splitlines()):
                matches.append(relative)
        if len(matches) != 1:
            raise ArchiveError('找不到唯一總導覽，未處理')
        return matches[0]

    def prepare(self, defer_orphan=False):
        self.git('config', 'core.quotepath', 'false')
        self.git('config', 'user.name', 'github-actions[bot]')
        self.git('config', 'user.email', 'github-actions[bot]@users.noreply.github.com')
        if self.git('status', '--porcelain').stdout:
            raise ArchiveError('筆記庫工作目錄非空，未處理')
        self.git('fetch', 'origin', 'main')
        self.pr = self.github.pending()
        exists = bool(self.git('ls-remote', '--heads', 'origin', BRANCH).stdout.strip())
        if self.pr:
            if not exists:
                raise ArchiveError('典藏分支無法核對，未處理')
            self.git('fetch', 'origin', BRANCH)
            self.lease = self.git('rev-parse', 'origin/' + BRANCH).stdout.strip()
            self.git('switch', '-C', BRANCH, 'origin/' + BRANCH)
            self.moc = self.find_moc()
            self.rebase()
        else:
            if exists:
                check_branch(BRANCH)
                if defer_orphan:
                    # A batch with no new notes must not write to the remote.
                    # Replace the orphan only at publish, guarded by its observed lease.
                    self.git('fetch', 'origin', BRANCH)
                    self.lease = self.git('rev-parse', 'origin/' + BRANCH).stdout.strip()
                else:
                    self.git('push', 'origin', '--delete', BRANCH)
            self.git('switch', '-C', BRANCH, 'origin/main')
        self.git('config', 'user.name', 'github-actions[bot]')
        self.git('config', 'user.email', 'github-actions[bot]@users.noreply.github.com')
        self.moc = self.find_moc()
        self.verify_pending()

    def rebase(self):
        result = self.git('rebase', 'origin/main', allow_failure=True)
        for _ in range(1000):
            if not result.returncode:
                return
            conflicts = self.git('diff', '--name-only', '--diff-filter=U', '-z').stdout.split('\0')
            conflicts = [p for p in conflicts if p]
            try:
                if conflicts != [self.moc]:
                    raise ArchiveError('典藏分支衝突需人工確認，未處理')
                safe_path(self.root, self.moc)
                base = self.git('show', ':1:' + self.moc).stdout
                current = self.git('show', ':2:' + self.moc).stdout
                incoming = self.git('show', ':3:' + self.moc).stdout
                for entry in catalog_additions(base, incoming):
                    if entry not in current.splitlines():
                        current = append_catalog(current, entry)
                safe_path(self.root, self.moc).write_text(current, encoding='utf-8', newline='')
                self.git('add', '--', self.moc)
                result = self.git('rebase', '--continue', allow_failure=True)
            except ArchiveError:
                self.git('rebase', '--abort', allow_failure=True)
                raise
        self.git('rebase', '--abort', allow_failure=True)
        raise ArchiveError('典藏分支提交過多，未處理')

    def known(self):
        values = []
        for path in (self.root / FOLDER).rglob('*.md'):
            safe_path(self.root, path.relative_to(self.root).as_posix())
            values.append(frontmatter(read_exact(path)))
        return values

    def verify_pending(self):
        changes = self.git('diff', '--name-status', '--no-renames', 'origin/main...HEAD').stdout.splitlines()
        for line in changes:
            status, name = line.split('\t', 1)
            safe_path(self.root, name)
            if name == self.moc and status == 'M':
                catalog_additions(self.git('show', 'origin/main:' + name).stdout, read_exact(safe_path(self.root, name)))
            elif status != 'A' or name == self.moc or not re.fullmatch(rf'[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}_{CODE}_.+\.md', Path(name).name):
                raise ArchiveError('典藏分支含非新增筆記變更，未處理')
        return changes

    def add(self, date, item, main, key, zotero_pdf=False):
        relative = FOLDER + '/' + filename(date, item)
        path = safe_path(self.root, relative)
        if path.exists():
            raise ArchiveError('筆記名稱重複，未覆寫')
        moc_path = safe_path(self.root, self.moc)
        before = read_exact(moc_path)
        # Existing catalog entries vary; keep their prefix style and never rewrite them.
        lines, at = catalog_position(before)
        prefix = '- '
        if at and re.match(r'^- (?:\[[ x]\] )?', lines[at - 1]):
            prefix = re.match(r'^- (?:\[[ x]\] )?', lines[at - 1]).group()
        label = re.sub(r'\s+', ' ', str(item.get('titleZh') or item['code'])).replace(']]', '')
        if is_cdj(item):
            label = re.sub(r'[\[\]|]', '', label)
        prior = lines[at - 1] if at else ''
        uri = re.search(r'\]\((obsidian://open\?[^)]+)\)', prior)
        tags = ', '.join('`' + html.escape(re.sub(r'\s+', ' ', str(tag))).replace('`', '') + '`' for tag in item.get('tags', []))
        if uri:
            vault_name = urllib.parse.parse_qs(urllib.parse.urlsplit(uri.group(1)).query).get('vault', [''])[0]
            query = {'file': relative.removesuffix('.md')}
            if vault_name:
                query = {'vault': vault_name, **query}
            target = 'obsidian://open?' + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
            label = html.escape(label).replace('[', r'\[').replace(']', r'\]')
            publisher = html.escape(re.sub(r'\s+', ' ', str(item.get('publisher') or item.get('journal') or '')))
            published = publication_date(item)
            publication = f' ({published})' if published else ''
            entry = f'- **[{item["code"]}]** [{label}]({target}) <br/>  <small>🏛️ {publisher}{publication} ｜ 🏷️ {tags} ｜ Zotero: `{html.escape(key or "")}`</small>'
        else:
            if is_cdj(item):
                label = html.escape(label, quote=False)
            published = publication_date(item)
            publication = f'（{published}）' if published else ''
            entry = f'{prefix}[[{path.stem}|{label}]]{publication} <small>🏷️ {tags}</small>'
        after = append_catalog(before, entry)
        catalog_additions(before, after)
        path.write_text(markdown(item, main, date, key, zotero_pdf), encoding='utf-8')
        moc_path.write_text(after, encoding='utf-8', newline='')
        self.git('add', '--', relative, self.moc)
        staged = self.git('diff', '--cached', '--name-only', '-z').stdout.split('\0')
        if set(p for p in staged if p) != {relative, self.moc}:
            raise ArchiveError('寫入範圍不符，未推送')
        self.git('commit', '-m', f'典藏晨報 {date} {item["code"]}')
        self.verify_pending()
        return relative

    def checkpoint(self):
        if self.git('status', '--porcelain').stdout:
            raise ArchiveError('筆記庫工作目錄非空，未處理')
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def rollback(self, head):
        # Only this issue's isolated temporary clone, never the real vault.
        if not re.fullmatch(r'[0-9a-f]{40,64}', head):
            raise ArchiveError('筆記庫版本更新失敗，未處理')
        self.git('reset', '--hard', head)
        self.git('clean', '-fd', '--', FOLDER)
        if self.checkpoint() != head:
            raise ArchiveError('筆記庫版本更新失敗，未處理')
        self.verify_pending()

    def publication_data(self):
        check_branch(BRANCH)
        self.verify_pending()
        lease = f'--force-with-lease=refs/heads/{BRANCH}:{self.lease}' if self.lease else '--force-with-lease=refs/heads/' + BRANCH + ':'
        names = self.git('diff', '--name-only', '--diff-filter=A', 'origin/main...HEAD', '--', FOLDER).stdout.splitlines()
        dates = sorted(re.match(r'([0-9]{4}-[0-9]{2}-[0-9]{2})_', Path(name).name).group(1) for name in names if re.match(r'[0-9]{4}-[0-9]{2}-[0-9]{2}_', Path(name).name))
        if len(dates) != len(names) or not names:
            raise ArchiveError('典藏清單無法核對')
        body = '\n'.join(f'- {Path(name).name[:10]}：`{name}`' for name in names)
        return lease, f'晨報典藏（{dates[0]}起）', body

    def publish(self):
        lease, title, body = self.publication_data()
        self.git('push', lease, 'origin', 'HEAD:refs/heads/' + BRANCH)
        return self.github.save_pr(self.pr['number'] if self.pr else None, title, body)

    def remote_head(self):
        lines = self.git('ls-remote', '--heads', 'origin', 'refs/heads/' + BRANCH).stdout.splitlines()
        if not lines:
            return ''
        if len(lines) != 1:
            raise ArchiveError('典藏分支無法核對，未處理')
        sha, ref = lines[0].split('\t', 1)
        if ref != 'refs/heads/' + BRANCH or not re.fullmatch(r'[0-9a-f]{40,64}', sha):
            raise ArchiveError('典藏分支無法核對，未處理')
        return sha

    def publish_batch(self):
        lease, title, body = self.publication_data()
        head = self.checkpoint()
        if self.pr is None and self.github.pending():
            # An orphan may have acquired a PR after preparation. Do not replace it.
            return False, '筆記庫未寫入，請重送'
        # Never relax the lease or retry against a competing head. An ambiguous
        # timeout is success only if the remote already equals this commit.
        pushed = False
        for _ in range(2):
            try:
                self.git('push', lease, 'origin', 'HEAD:refs/heads/' + BRANCH)
                pushed = True
                break
            except ArchiveError:
                observed = self.remote_head()
                if observed == head:
                    pushed = True
                    break
                if observed != (self.lease or ''):
                    break
        if not pushed:
            return False, '筆記庫未寫入，請重送'
        try:
            number = self.github.save_pr(self.pr['number'] if self.pr else None, title, body)
            return True, f'已加入 PR #{int(number)}'
        except Exception:
            if self.pr:
                return True, '筆記已推送，PR 說明未更新'
            return False, '筆記庫未寫入，請重送'


def archive(title, body, root, entries, vault_factory, zotero_factory):
    return _archive_parsed(parse_request(title, body), root, entries, vault_factory, zotero_factory)


def prepared_item(request, root):
    date, code, target, extra_tags = request
    item, main = load_item(root, date, code)
    new_tags = [tag for tag in extra_tags if tag not in item['tags']]
    return {**item, 'tags': [*item['tags'], *new_tags]}, main, new_tags


def archive_zotero(item, main, new_tags, entries, zotero_factory):
    zotero_ok, reused, key = False, False, None
    try:
        zotero = zotero_factory()
        key = zotero.find(item)
        if key and is_excluded({**item, 'zotero_key': key}, entries):
            return None, False, False, '已排除，未處理'
        reused = bool(key)
        key = key or zotero.create(item, main)
        zotero_ok = bool(key)
    except (ArchiveError, OSError, ValueError, TypeError, KeyError):
        # Key-only exclusions cannot be checked if Zotero is unavailable: fail closed.
        if any(e.get('zotero_key') and not e.get('url') and not e.get('doi') for e in entries):
            return None, False, False, '排除清單無法完整核對，未處理'
    pdf_ok, pdf_reason = False, '無開放 PDF'
    if zotero_ok and key and not main:
        try:
            pdf_ok, pdf_reason = zotero.attach_pdf(item, key)
            if type(pdf_ok) is not bool or pdf_reason not in PDF_REASONS:
                pdf_ok, pdf_reason = False, 'Zotero 上傳失敗'
        except Exception:
            pdf_ok, pdf_reason = False, 'Zotero 上傳失敗'
    messages = []
    if zotero_ok:
        message = 'Zotero 已存在，沿用原項目' if reused else 'Zotero 已建立'
        if not main:
            message += '（PDF：' + pdf_reason + '）'
        messages.append(message)
        if reused and new_tags:
            messages.append('既有 Zotero 標籤未變更')
    else:
        messages.append('Zotero 暫時無法建立')
    return key, pdf_ok, zotero_ok, '；'.join(messages)


def _archive_parsed(request, root, entries, vault_factory, zotero_factory):
    today = taipei_today()
    date, code, target, extra_tags = request
    try:
        item, main, new_tags = prepared_item(request, root)
    except Excluded:
        return '已排除，未處理'
    if is_excluded(item, entries):
        return '已排除，未處理'
    vault = None
    if target == 'both':
        vault = vault_factory()
        vault.prepare()
        if any(same_item(item, old) for old in vault.known()):
            return '已典藏過，未重複加入'
    key, pdf_ok, zotero_ok, message = archive_zotero(item, main, new_tags, entries, zotero_factory)
    if message in ('已排除，未處理', '排除清單無法完整核對，未處理'):
        return message
    if vault:
        vault.add(collection_date(date, item, today), item, main, key, pdf_ok)
        number = vault.publish()
        return f'已加入 PR #{int(number)}；{message}'
    return message


@dataclass
class BatchResult:
    prefix: str
    status: str = '失敗'
    message: str = '典藏暫時無法完成'
    staged: bool = False
    zotero_ok: bool = False
    retry_zotero_only: bool = False

    def text(self):
        return f'{self.prefix}：{self.message}'


def archive_batch(blocks, root, entries, vault_factory, zotero_factory, deadline, clock):
    today = taipei_today()
    results = []
    seen = set()
    vault = None
    vault_unavailable = False
    vault_unsafe = False
    for index, block in enumerate(blocks, 1):
        result = BatchResult(f'第 {index} 則')
        results.append(result)
        if clock() >= deadline:
            result.message = '時間不足，未處理，請重送'
            continue
        try:
            request = parse_batch_block(block)
        except ArchiveError:
            result.message = '格式不符，未處理'
            continue
        date, code, target, _ = request
        result.prefix = f'{code}（{date}）'
        if (date, code) in seen:
            result.status, result.message = '略過', '重複，略過'
            continue
        seen.add((date, code))
        try:
            item, main, new_tags = prepared_item(request, root)
        except Excluded:
            result.status, result.message = '略過', '已排除，未處理'
            continue
        except ArchiveError as error:
            result.message = str(error)
            continue
        except Exception:
            continue
        try:
            if is_excluded(item, entries):
                result.status, result.message = '略過', '已排除，未處理'
                continue
            if target == 'both':
                if vault_unavailable or vault_unsafe:
                    result.message = '筆記庫連線失敗，未處理'
                    continue
                if vault is None:
                    try:
                        vault = vault_factory()
                        vault.prepare(defer_orphan=True)
                    except Exception:
                        vault_unavailable = True
                        result.message = '筆記庫連線失敗，未處理'
                        continue
                if any(same_item(item, old) for old in vault.known()):
                    result.status, result.message = '略過', '已典藏過，未重複加入'
                    continue
                head = vault.checkpoint()
            key, pdf_ok, zotero_ok, message = archive_zotero(item, main, new_tags, entries, zotero_factory)
            result.message, result.zotero_ok = message, zotero_ok
            if message == '已排除，未處理':
                result.status = '略過'
                continue
            if message == '排除清單無法完整核對，未處理':
                continue
            if target == 'zotero':
                result.status = '成功' if zotero_ok else '失敗'
                continue
            try:
                vault.add(collection_date(date, item, today), item, main, key, pdf_ok)
                result.staged = True
            except Exception:
                result.message = '筆記庫未寫入，請重送；' + message
                try:
                    vault.rollback(head)
                except Exception:
                    vault_unsafe = True
        except Exception:
            result.message = '典藏暫時無法完成'
    staged = [result for result in results if result.staged]
    if staged:
        note_ok, note_message = False, '筆記庫未寫入，請重送'
        if not vault_unsafe:
            try:
                note_ok, note_message = vault.publish_batch()
            except Exception:
                pass
        for result in staged:
            result.retry_zotero_only = note_ok and not result.zotero_ok
            if result.retry_zotero_only:
                # A normal both retry will now skip the existing note before
                # reaching Zotero. Only a Zotero-only request can fill the gap.
                result.message = note_message + '；Zotero 未建立，請改選只存 Zotero 重送'
            else:
                result.message = note_message + '；' + result.message
            result.status = '成功' if note_ok and result.zotero_ok else '失敗'
    counts = {status: sum(r.status == status for r in results) for status in ('成功', '略過', '失敗')}
    lines = [r.text() for r in results]
    lines.append(f"共 {len(results)} 則：成功 {counts['成功']}、略過 {counts['略過']}、失敗 {counts['失敗']}")
    if any(r.status == '失敗' and not r.retry_zotero_only for r in results):
        lines.append('可整張重送，已完成的不會重複')
    return '\n'.join(lines)


def process_issue(issue, env, vault_factory=None, zotero_factory=None, deadline=None, clock=time.monotonic):
    """每則都先嚴格解析，再套用既有判重、排除與寫入防護。"""
    try:
        # Validate the complete request before any vault clone or Zotero call.
        title = issue.get('title', '')
        body = issue.get('body') or ''
        batch = title.startswith('典藏 批次')
        request = parse_batch(title, body) if batch else parse_request(title, body)
        entries = exclusions(env.get('EXCLUDED_ITEMS', ''))
        with tempfile.TemporaryDirectory(prefix='briefing-archive-') as temporary:
            def create_vault():
                token = env.get('VAULT_PR_TOKEN')
                if not token:
                    raise ArchiveError('筆記庫連線尚未設定')
                import base64
                authorization = base64.b64encode(('x-access-token:' + token).encode()).decode()
                git_env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_COUNT': '1',
                           'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader',
                           'GIT_CONFIG_VALUE_0': 'AUTHORIZATION: basic ' + authorization}
                target = Path(temporary) / 'vault'
                result = subprocess.run(['git', 'clone', 'https://github.com/' + VAULT_REPO + '.git', str(target)], env=git_env, capture_output=True, text=True, timeout=GIT_TIMEOUT)
                if result.returncode:
                    raise ArchiveError('筆記庫連線失敗，未處理')
                return GitVault(target, GitHub(token, VAULT_REPO), env=git_env)
            factories = (vault_factory or create_vault, zotero_factory or (lambda: Zotero(
                env.get('ZOTERO_API_KEY'), env.get('ZOTERO_USER_ID'),
                env.get('ZOTERO_COLLECTION_KEY', ''), env.get('CONTACT_EMAIL', ''))))
            if batch:
                message = archive_batch(request, Path.cwd(), entries, *factories,
                                        deadline if deadline is not None else clock() + SOFT_DEADLINE, clock)
            else:
                message = _archive_parsed(request, Path.cwd(), entries, *factories)
    except ArchiveError as error:
        message = str(error)
    except Exception:
        # Never leak API response bodies, exclusions, tokens or private paths to public logs/issues.
        message = '典藏暫時無法完成，請稍後另開一則典藏 issue'
    return message


def main(env=None, vault_factory=None, zotero_factory=None, clock=time.monotonic):
    deadline = clock() + SOFT_DEADLINE
    env = os.environ if env is None else env
    # Workflow 是第一層防護；手動呼叫與每筆 API 結果也必須檢查。
    if env.get('ISSUE_AUTHOR') != 'simonyu26' or '典藏' not in json.loads(env.get('ISSUE_LABELS', '[]')) or env.get('GITHUB_REPOSITORY') != SOURCE_REPO:
        return
    source = GitHub(env.get('GH_TOKEN'), SOURCE_REPO)
    try:
        pending = source.open_archive_issues()
        number = int(env['ISSUE_NUMBER'])
        if not any(issue.get('number') == number for issue in pending):
            trigger = source.issue(number)
            if eligible_issue(trigger):
                pending.append(trigger)
    except Exception:
        # 清單沒讀完整時不關閉 issue，留待下一次執行補掃；不印 API 內容。
        print('待典藏清單讀取失敗，尚未處理的 issue 保持開啟')
        return 1
    seen = set()
    failed = False
    for issue in sorted((item for item in pending if eligible_issue(item)),
                        key=lambda item: (item.get('created_at', ''), item['number'])):
        if clock() >= deadline:
            break
        number = issue['number']
        if number in seen:
            continue
        seen.add(number)
        message = process_issue(issue, env, vault_factory, zotero_factory, deadline, clock)
        try:
            source.reply(number, message)
        except Exception:
            # 單筆回報失敗不阻擋其餘待處理項；維持安全的公開訊息。
            print(f'典藏 issue #{number} 回報失敗，將於後續執行重新核對')
            failed = True
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
