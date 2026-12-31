"""合成內容的保守離線檢查。只使用實際交給模型的來源，不把猜測當錯誤。"""
import re
import unicodedata

from validate_report_grounding import valid_quote

COUNTRY_REASON = "國名譯名不一致"
SHORT_TITLE_REASON = "短標題與主文不一致"
# 僅對這些易混淆組別作硬判；表外國家及語義不明的比較不推論。
COUNTRY_GROUPS = (
    ("Nigeria", "Niger"),
    ("Zambia", "Gambia"),
)
COUNTRIES = {
    "Nigeria": ("奈及利亞", ("尼日利亞", "尼日利亚", "奈及利亚"), r"Nigeria(?:n(?:s)?)?"),
    "Niger": ("尼日", ("尼日爾", "尼日尔"), r"Niger(?:ien(?:s)?)?"),
    "Zambia": ("尚比亞", ("贊比亞", "赞比亚", "尚比亚"), r"Zambia(?:n(?:s)?)?"),
    "Gambia": ("甘比亞", ("岡比亞", "冈比亚", "甘比亚"), r"Gambia(?:n(?:s)?)?"),
}
_NAME_MAP = {name: country for country, (canonical, aliases, _) in COUNTRIES.items()
             for name in (canonical, *aliases)}
_ZH_NAMES = re.compile("|".join(map(re.escape, sorted(_NAME_MAP, key=len, reverse=True))))
_EN_NAMES = {country: re.compile(r"(?<![A-Za-z0-9])(?:" + pattern + r")(?![A-Za-z0-9])", re.I)
             for country, (_, _, pattern) in COUNTRIES.items()}
# Niger 州、河、三角洲不是獨立國家；兩個語言的地名都排除。
_NIGER_GEOGRAPHY = re.compile(r"\b(?:Niger\s+(?:River|State|Delta)|River\s+Niger)\b|尼日(?:河|州|三角洲)", re.I)
_COMPARISON = re.compile(r"例如|譬如|假設|若以|相較|相比|比較|對照|對比|借鏡|可參考|不同於|延伸至|假如")
COUNTRY_PROMPT = "國名使用臺灣譯名：" + "、".join(
    f"{country}＝{canonical}" for country, (canonical, _, _) in COUNTRIES.items()
) + "。勿混淆不同國家，來源未確認的國名不要補寫。"


def _names(text):
    text = _NIGER_GEOGRAPHY.sub(" ", text or "")
    return ({_NAME_MAP[m.group()] for m in _ZH_NAMES.finditer(text)}
            | {country for country, pattern in _EN_NAMES.items() if pattern.search(text)})


def _canonicalize(text):
    # 只改中文產出中的無歧義別名；不碰原題、原文引句、來源摘要。
    return _ZH_NAMES.sub(lambda m: COUNTRIES[_NAME_MAP[m.group()]][0], text)


def _country_status(text, evidence, *, analysis=False, strict=False):
    if not isinstance(text, str):
        return False, False
    mentioned = {_NAME_MAP[m.group()] for m in _ZH_NAMES.finditer(_NIGER_GEOGRAPHY.sub(" ", text))}
    source = _names(evidence)
    wrong = uncertain = False
    for group in COUNTRY_GROUPS:
        actual = source.intersection(group)
        output = mentioned.intersection(group)
        if not output:
            continue
        if len(actual) > 1 and output != actual:
            uncertain = True
        if output <= actual:
            continue
        # 譯文或事實主張引用唯一已知國家，卻只寫另一國，才是明確錯配。
        # 來源缺證據、分析明示比較或句子同時指出兩國都只列待核對。
        if len(actual) == 1 and not output.intersection(actual) and not (
                analysis and _COMPARISON.search(text)):
            wrong = True
        else:
            uncertain = True
    if strict and len(source) == 1 and mentioned and not mentioned.intersection(source):
        wrong = True
    return wrong, uncertain


def _text(value):
    return value if isinstance(value, str) else ""


def _title_tokens(value):
    text = unicodedata.normalize("NFKC", _text(value)).casefold()
    # 中文連續兩字與英文完整詞，非語義模型；只作相符證據，不靠低重疊硬判。
    runs = re.findall(r"[\u3400-\u9fff]+", text)
    return ({run[i:i+2] for run in runs for i in range(len(run)-1)}
            | set(re.findall(r"[a-z0-9]{2,}", text)))


def title_alignment(short, title, summary, source_title, source_body, publisher):
    """明確指向媒體而非該篇事件才硬判；無共同詞的改寫不能當成證明。"""
    short = _text(short)
    if not short:
        return "ok"
    generic = {"公益", "組織", "非營", "營利", "治理", "研究", "社會", "政策", "改革",
               "案例", "消息", "新聞", "報導", "資源", "nonprofit", "news", "the"}
    tokens = _title_tokens(short)
    evidence = _title_tokens(" ".join(map(_text, (title, summary, source_title))))
    shared = (tokens & evidence) - generic
    if shared:
        return "ok"
    # 只採可辨識的來源名稱（中日文至少三字或英文完整名稱）。
    pub = unicodedata.normalize("NFKC", _text(publisher)).casefold()
    names = re.findall(r"[\u3400-\u9fff]{3,}", pub)
    english = re.findall(r"[a-z]+(?:\s+[a-z]+)*", pub)
    names += [name for name in english if len(name) >= 5]
    candidate = unicodedata.normalize("NFKC", short).casefold()
    own_title = unicodedata.normalize("NFKC", f"{_text(title)} {_text(source_title)}").casefold()
    # 來源名稱本身可能就是文章的主角。即使全文含媒體頁尾／署名，
    # 仍以標題及摘要是否有事件詞相符為準；全文有相同短標則不硬判。
    own_body = unicodedata.normalize("NFKC", _text(source_body)).casefold()
    if any(name in candidate and name not in own_title for name in names) and candidate not in own_body:
        return "mismatch"
    return "uncertain" if tokens and evidence and not tokens & evidence else "ok"


def audit_content(report, selected, ref_evidence):
    """回傳 (主文/文獻索引原因、待核對數)，同時正規化無歧義中文譯名。

    ref_evidence 每篇文獻是實際放進 prompt 的原題＋限長摘要。
    不信模型回傳的 titleOrig / abstractOrig / publisher。
    """
    rejected = {}
    uncertain = 0
    for i, (article, source, refs) in enumerate(zip(report["articles"], selected, ref_evidence)):
        main_title = _text(source.get("title"))
        main_body = _text(source.get("full_text") or source.get("summary"))
        main = main_title + "\n" + main_body
        combined = "\n".join([main, *refs])

        def check(obj, field, evidence, key, *, analysis=False, strict=False):
            nonlocal uncertain
            value = obj.get(field)
            if not isinstance(value, str):
                return
            value = obj[field] = _canonicalize(value)
            wrong, unclear = _country_status(value, evidence, analysis=analysis, strict=strict)
            if wrong:
                rejected[key] = COUNTRY_REASON
            uncertain += int(unclear)

        for field in ("titleZh", "shortTitle", "tldr"):
            check(article, field, main if field != "tldr" else combined, (i, None), strict=field != "tldr")
        for field in ("action", "consultant", "teachingQ"):
            check(article, field, combined, (i, None), analysis=True)
        for field in ("critiques", "concepts"):
            values = article.get(field)
            if isinstance(values, list):
                for j, value in enumerate(values):
                    holder = {"value": value}
                    check(holder, "value", combined, (i, None), analysis=True)
                    values[j] = holder["value"]
        for bullet in article.get("bullets", []):
            check(bullet, "text", combined, (i, None), analysis=True)
            if valid_quote(bullet.get("quote"), main_body):
                check(bullet, "quoteZh", _text(bullet.get("quote")), (i, None), strict=True)
        for r, (ref, evidence) in enumerate(zip(article.get("refs", []), refs)):
            for field in ("titleZh", "abstractZh"):
                check(ref, field, evidence, (i, r), strict=True)
            for field in ("point", "value", "deep"):
                check(ref, field, evidence + "\n" + main, (i, r), analysis=True)

        alignment = title_alignment(article.get("shortTitle"), article.get("titleZh"),
                                    article.get("tldr"), main_title, main_body, source.get("source"))
        if alignment == "mismatch":
            rejected.setdefault((i, None), SHORT_TITLE_REASON)
        elif alignment == "uncertain":
            # 無詞面證據不是語義錯配的證明，不另叫 Gemini；保守回退完整標題。
            uncertain += 1
            if (i, None) not in rejected:
                article["shortTitle"] = ""
    return rejected, uncertain
