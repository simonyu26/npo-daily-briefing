"""Shared source-only metadata normalization for REF and future PAP records."""
import html
import json
import re
import unicodedata
from html.parser import HTMLParser
from functools import lru_cache

try:
    from langdetect import DetectorFactory, detect_langs
    DetectorFactory.seed = 0
except Exception:
    detect_langs = None

_ABBREVIATION = re.compile(r"\b(?:e\.g\.|i\.e\.|et al\.|etc\.|vs\.|fig\.|dr\.|mr\.|mrs\.|prof\.|no\.|[A-Z]\.)$", re.I)
_END = re.compile(r'[.!?。！？](?:[”’"\'）)\]]*)$')
_BREAK = re.compile(r'[.!?。！？](?:[”’"\'）)\]]*)(?=\s|$|[\u3400-\u9fff])')
_MARKER = re.compile(r'(?i)(?<!\w)(abstract|résumé|resumen|resumo|zusammenfassung|riassunto|摘要)\s*[:：]\s*')
_GENERIC_AUTHORS = {
    "editorial", "editorial team", "editorial staff", "senior contributors",
    "peer-reviewed scholar", "peer reviewed scholar", "staff writer", "anonymous",
    "unknown", "n/a", "在地特約研究員", "編輯部", "作者不詳",
}

def normalize_authors(value):
    """Accept names or explicit organization bylines only, no guessed author/email."""
    if isinstance(value, str):
        raw = re.split(r'[,，;；\n]|\s+/\s+', value)
    elif isinstance(value, (list, tuple)):
        raw = value
    else:
        return ""
    names = []
    more = False
    for item in raw:
        if not isinstance(item, str):
            continue
        name = " ".join(html.unescape(item).split()).strip()
        if not name:
            continue
        key = unicodedata.normalize("NFKC", name).casefold()
        if key in ("et al.", "et al", "等"):
            more = True
            continue
        if key.endswith(" 等"):
            name = name[:-2].strip()
            key = key[:-2].strip()
            more = True
        if key in _GENERIC_AUTHORS or "@" in name or re.search(r'https?://|mailto:', name, re.I):
            continue
        if not any(c.isalpha() for c in name):
            continue
        if name not in names:
            names.append(name)
    if not names:
        return ""
    return ", ".join(names[:3]) + (" 等" if len(names) > 3 or more else "")

@lru_cache(maxsize=2048)
def _lang(text):
    if not detect_langs:
        return None
    # Traditional Chinese can be misclassified as Korean by the statistical
    # model. Require a Han-dominant passage with Chinese function characters
    # and no Japanese kana or Korean Hangul; otherwise keep the model's
    # conservative uncertainty rule.
    han = re.findall(r"[㐀-鿿]", text)
    letters = sum(c.isalpha() for c in text)
    if (len(han) >= 8 and 2 * len(han) >= letters
            and not re.search(r"[぀-ヿ가-힯ᄀ-ᇿ]", text)
            and len(set(han) & set("的與与為为於于並并這这個个們们將将對对了該该")) >= 2):
        return "zh"
    try:
        langs = detect_langs(text)
        if sum(x.prob for x in langs if x.lang in ("zh-cn", "zh-tw")) >= 0.90:
            return "zh"
        if not langs or langs[0].prob < 0.90:
            return None
        lang = langs[0].lang
        return "zh" if lang in ("zh-cn", "zh-tw") else lang
    except Exception:
        return None

def _sentences(text):
    """Return complete sentence chunks and an unclosed tail, preserving punctuation."""
    chunks = []
    start = 0
    for match in _BREAK.finditer(text):
        end = match.end()
        candidate = text[start:end]
        if match.group().startswith(".") and _ABBREVIATION.search(candidate.strip()):
            # Abbreviations/initials inside a sentence are not a valid truncation point.
            if text[end:].strip():
                continue
        value = candidate.strip()
        if value:
            chunks.append(value)
        start = end
    return chunks, text[start:].strip()

def truncate_abstract(text, limit):
    """Return only complete source sentences, without invented punctuation or ellipsis."""
    if not text or limit < 1:
        return ""
    if len(text) <= limit:
        return text
    end = 0
    for match in _BREAK.finditer(text):
        candidate = text[:match.end()]
        if len(candidate) > limit:
            break
        if match.group().startswith(".") and _ABBREVIATION.search(candidate.strip()):
            continue
        end = match.end()
    return text[:end].rstrip()

def normalize_abstract(raw):
    """Return program-derived abstract, status and original language; never translate."""
    original = raw.strip() if isinstance(raw, str) else ""
    if not original:
        return {"abstract": "", "abstractStatus": "unavailable", "abstractLang": ""}
    # Explicit section labels plus paragraph boundaries. Long single-paragraph
    # multilingual sources are classified sentence by sentence as well.
    parts = _MARKER.split(original)
    segments = [(None, parts[0])]
    for i in range(1, len(parts), 2):
        marker = parts[i].casefold()
        segments.append(("en" if marker == "abstract" else "zh" if marker == "摘要" else "other", parts[i+1]))
    en, zh = [], []
    languages, partial = set(), False
    for explicit, segment in segments:
        for para in re.split(r'\n\s*\n|\n', segment):
            para = para.strip()
            if not para:
                continue
            whole_lang = _lang(para)
            chunks, tail = _sentences(para)
            if explicit == "other":
                languages.add("other")
                continue
            if tail:
                tail_lang = _lang(tail) or whole_lang
                if tail_lang in ("en", "zh") or tail_lang is None:
                    partial = True
                languages.add(tail_lang or "unknown")
            good = {"en": [], "zh": []}
            for sentence in chunks:
                lang = _lang(sentence)
                words = sentence.split()
                if lang == "en" and len(words) >= 36:
                    windows = [_lang(" ".join(words[i:i+18])) for i in range(0, len(words)-17, 18)]
                    if any(value not in (None, "en") for value in windows):
                        partial = True
                        languages.add("unknown")
                        continue
                # A very short sentence is often indeterminate. Use its
                # paragraph's language only if it is independently confident
                # and there is no explicit conflicting language marker.
                if lang is None and len(sentence.split()) < 6:
                    lang = whole_lang
                if explicit in ("en", "zh") and lang != explicit:
                    partial = True
                    languages.add(lang or "unknown")
                    continue
                if lang in good:
                    good[lang].append(sentence)
                elif lang is None:
                    partial = True
                languages.add(lang or "unknown")
            for lang, dest in (("en", en), ("zh", zh)):
                if good[lang]:
                    # Preserve a wholly selected paragraph exactly (including
                    # punctuation and internal spacing); mixed sections retain
                    # only their verified complete sentences.
                    dest.append(para if not tail and len(good[lang]) == len(chunks)
                                else " ".join(good[lang]))
    if en:
        return {"abstract": "\n\n".join(en), "abstractStatus": "partial" if partial else "complete", "abstractLang": "en"}
    if zh and languages <= {"zh"}:
        return {"abstract": original if not partial and len(segments)==1 else "\n\n".join(zh),
                "abstractStatus": "partial" if partial else "complete", "abstractLang": "zh"}
    return {"abstract": "", "abstractStatus": "partial", "abstractLang": ""}

class _JATSParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
    def handle_starttag(self, tag, attrs):
        local = tag.split(":")[-1]
        if local in ("abstract", "p", "sec", "title", "br"):
            self.parts.append("\n\n")
        if local in ("abstract", "p"):
            lang = dict(attrs).get("xml:lang") or dict(attrs).get("lang")
            if lang:
                prefix = lang.lower().split("-")[0]
                self.parts.append({"en":"Abstract: ", "zh":"摘要: "}.get(prefix,"Résumé: "))
    def handle_endtag(self, tag):
        if tag.split(":")[-1] in ("abstract", "p", "sec", "title"):
            self.parts.append("\n\n")
    def handle_data(self, text):
        self.parts.append(text)

def jats_text(raw):
    if not isinstance(raw, str) or not raw.strip():
        return ""
    parser = _JATSParser()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        return ""
    text = "".join(parser.parts)
    text = re.sub(r"(?im)^\s*(?:abstract|summary)\s*$", "", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()

class _BylineParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = []
        self.structured = []
        self.json_parts = None
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and (attrs.get("name") or attrs.get("property") or "").casefold() in ("author", "article:author", "citation_author"):
            self.meta.append(attrs.get("content", ""))
        if tag == "script" and attrs.get("type", "").casefold() == "application/ld+json":
            self.json_parts = []
    def handle_data(self, data):
        if self.json_parts is not None:
            self.json_parts.append(data)
    def handle_endtag(self, tag):
        if tag != "script" or self.json_parts is None:
            return
        try:
            raw = json.loads("".join(self.json_parts))
            self._articles(raw)
        except (ValueError, TypeError, RecursionError):
            pass
        self.json_parts = None
    def _articles(self, raw):
        if isinstance(raw, list):
            for item in raw:
                self._articles(item)
        elif isinstance(raw, dict):
            types = raw.get("@type", [])
            types = [types] if isinstance(types, str) else types
            if isinstance(types, list) and any(t in {"Article","NewsArticle","BlogPosting","Report","ScholarlyArticle","AnalysisNewsArticle"} for t in types if isinstance(t,str)):
                authors = raw.get("author", [])
                for author in authors if isinstance(authors,list) else [authors]:
                    if isinstance(author, dict):
                        self.structured.append(author.get("name"))
                    elif isinstance(author,str):
                        self.structured.append(author)
            if "@graph" in raw:
                self._articles(raw["@graph"])

def article_authors(html_source):
    """Already-fetched HTML only; no request or publisher-as-author inference."""
    parser = _BylineParser()
    try:
        parser.feed(html_source)
        parser.close()
    except Exception:
        return ""
    return normalize_authors(parser.structured) or normalize_authors(parser.meta)
