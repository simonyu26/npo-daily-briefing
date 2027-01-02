"""晨報離線發布閘門；只使用產出時保存的來源文字。"""
import argparse
import copy
import html
import json
import re
import unicodedata
from pathlib import Path

from scripts.cdj_reading import validate_reading

NO_QUOTE = '（無原文引句）'


def normalize_quote(value):
    text = unicodedata.normalize('NFKC', str(value or ''))
    text = text.translate(str.maketrans({c: '"' for c in '“”「」『』〝〞'} | {c: "'" for c in '‘’ʼ'}))
    text = re.sub(r'\s+', ' ', text).strip()
    while text and unicodedata.category(text[0]).startswith('P'):
        text = text[1:].lstrip()
    while text and unicodedata.category(text[-1]).startswith('P'):
        text = text[:-1].rstrip()
    return text


def valid_quote(quote, source):
    q = normalize_quote(quote)
    return bool(q and q != normalize_quote(NO_QUOTE) and q in normalize_quote(source))


def identity(item):
    result = set()
    for field, aliases in [('url', ['url']), ('doi', ['doi']), ('title', ['titleOrig', 'title_orig'])]:
        for alias in aliases:
            value = str(item.get(alias) or '').strip()
            if not value:
                continue
            if field == 'doi':
                value = re.sub(r'^(https?://(dx\.)?doi.org/|doi:\s*)', '', value, flags=re.I)
            elif field == 'url':
                value = value.rstrip('/')
                if re.match(r'https?://(dx\.)?doi.org/', value, re.I):
                    result.add(('doi', re.sub(r'^https?://(dx\.)?doi.org/', '', value, flags=re.I).casefold()))
            else:
                value = normalize_quote(value)
            result.add((field, value.casefold()))
    return result


def validate_article_quality(article):
    """Model-facing checks also enforced by the offline publication gate.

    Fixed error messages deliberately omit any model-produced content.
    """
    for bullet in article.get('bullets', []):
        text = bullet.get('text')
        match = re.match(r'^\s*【([^】]*)】', text) if isinstance(text, str) else None
        heading = unicodedata.normalize('NFKC', match.group(1)).strip() if match else ''
        heading = heading.rstrip(' ：:、，,；;。！？!?—-').strip()
        if not heading or re.fullmatch(r'(?:論[點点]|重[點点]|小標題|小标题)\s*[0-9一二三四五六七八九十]*', heading):
            raise ValueError('論點小標缺少實質內容')
    for ref in article.get('refs', []):
        for field in ('point', 'value', 'deep'):
            value = ref.get(field)
            if isinstance(value, str) and re.search(r'(?i)(?:FOC|REF)-[0-9]+[A-Z]?', unicodedata.normalize('NFKC', value)):
                raise ValueError('文獻評析包含內部代號')


def validate_report(report, history, library):
    data = copy.deepcopy(report)
    articles = data['articles']
    if not articles or len(articles) > 4:
        raise ValueError('主文章篇數必須為 1～4 篇')
    prior = set()
    for record in history:
        if record.get('date_reported', '') < data['date']:
            prior.update(identity(record))
    # 先檢查所有輸入；不能用單筆排除繞過跨日重複。
    for article in articles:
        for item in [article, *article.get('refs', [])]:
            if identity(item) & prior:
                raise ValueError('主文章或延伸文獻與今天以前的歷史重複')
    for article in articles:
        validate_article_quality(article)
    excluded = list(data.get("exclusions", []))
    missing_quotes = 0
    quote_reason = '引句無法在來源文字找到'
    for article in articles:
        for bullet in article.get('bullets', []):
            if not valid_quote(bullet.get('quote'), article.get('full_text', '')):
                missing_quotes += 1
                bullet['quote'] = NO_QUOTE
                bullet.pop('quoteZh', None)
        refs = []
        for ref in article.get('refs', []):
            has_doi = re.match(r'^10\.\d{4,9}/\S+$', re.sub(r'^https?://doi.org/', '', str(ref.get('doi') or ''), flags=re.I))
            in_library = any(identity(ref) & identity(entry) for entry in library)
            if has_doi or in_library:
                refs.append(ref)
            else:
                excluded.append('延伸文獻無 DOI 且不在已驗證文獻庫')
        article['refs'] = refs
    # Count all missing quotes, including model-supplied placeholders. A second
    # validation of the already-normalized report must not count them again.
    excluded.extend([quote_reason] * max(0, missing_quotes - excluded.count(quote_reason)))
    # Older reports may omit the PAP field; maintain backward compatibility.
    if 'papers' in data:
        from scripts.new_papers import DOI_RE, keys, model_papers
        blocked = set()
        for record in history:
            if record.get('date_reported', '') < data['date']:
                blocked.update(keys(record))
        for article in articles:
            for item in [article, *article.get('refs', [])]:
                blocked.update(keys(item))
        eligible = []
        codes = set()
        raw_papers = data.get('papers')
        for paper in raw_papers if isinstance(raw_papers, list) else []:
            if not isinstance(paper, dict):
                excluded.append('新論文資料格式不符')
                continue
            code = paper.get('code')
            ident = keys(paper)
            if (len(eligible) >= 2 or code not in ('PAP-1', 'PAP-2') or code in codes or
                not DOI_RE.fullmatch(str(paper.get('doi') or '')) or not ident or ident & blocked or
                not isinstance(paper.get('abstractOrig'), str) or not paper['abstractOrig'].strip()):
                excluded.append('新論文識別資料無效或重複')
                continue
            if not model_papers([paper], [paper], lambda _: None):
                excluded.append('新論文內容或數字不符')
                continue
            eligible.append(paper)
            blocked.update(ident)
            codes.add(code)
        data['papers'] = eligible
    data['exclusions'] = excluded
    return data


def public_report(report):
    """公開資料只保留報告欄位，遞迴移除核驗專用來源全文。"""
    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items() if key != 'full_text'}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value
    return clean(report)


def footer(data):
    reasons = '；'.join(data.get('exclusions', []))
    shortfall = f'<div id="grounding-shortfall">{html.escape(data["shortfall"])}</div>' if data.get("shortfall") else ""
    return shortfall + f'<footer id="grounding-exclusions">今日已排除 {len(data.get("exclusions", []))} 筆{html.escape("：" + reasons) if reasons else ""}</footer>'


def check_html(rendered):
    if not rendered or not re.search(r'<html\b', rendered, re.I) or '</html>' not in rendered.lower() or not re.search(r'const\s+ARTICLES\s*=', rendered):
        raise ValueError('HTML 產生失敗或缺少文章資料')


def main(argv=None):
    parser = argparse.ArgumentParser(description='晨報發布前離線驗證')
    parser.add_argument('--evidence', type=Path, required=True)
    parser.add_argument('artifact', type=Path)
    args = parser.parse_args(argv)
    try:
        rendered = args.artifact.read_text(encoding='utf-8')
        check_html(rendered)
        evidence = json.loads(args.evidence.read_text(encoding='utf-8'))
        checked = validate_report(evidence['report'], evidence['history'], evidence['library'])
        if checked != evidence['report']:
            raise ValueError('HTML 尚未套用單筆排除結果')
        assignment = re.search(r'const\s+ARTICLES\s*=\s*', rendered)
        displayed, _ = json.JSONDecoder().raw_decode(rendered[assignment.end():])
        if displayed != public_report(checked)['articles']:
            raise ValueError('HTML 文章與驗證資料不一致')
        assignment = re.search(r'const\s+CDJ_READING\s*=\s*', rendered)
        if 'cdjReading' in checked:
            validate_reading(checked['cdjReading'], args.evidence.parent.parent)
            if not assignment:
                raise ValueError('HTML 缺少季刊選讀')
        if assignment:
            displayed, _ = json.JSONDecoder().raw_decode(rendered[assignment.end():])
            if displayed != checked.get('cdjReading', []):
                raise ValueError('HTML 季刊選讀與驗證資料不一致')
        pap_assignment = re.search(r'const\s+PAPERS\s*=\s*', rendered)
        if 'papers' in checked:
            if not pap_assignment:
                raise ValueError('HTML 缺少新論文資料')
            displayed_papers, _ = json.JSONDecoder().raw_decode(rendered[pap_assignment.end():])
            if displayed_papers != public_report(checked)['papers']:
                raise ValueError('HTML 新論文與驗證資料不一致')
        if 'grounding-evidence' in rendered:
            raise ValueError('HTML 不得包含核驗證據')
        if footer(checked) not in rendered:
            raise ValueError('HTML 缺少排除摘要')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f'發布驗證失敗：{exc}')
        return 1
    print('發布驗證通過')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
