"""規格 23 PR③：只以來源資料選擇新論文，模型只負責中文欄位。"""
from collections import Counter
from datetime import date, timedelta
import re
import unicodedata
from urllib.parse import urlencode

from scripts.paper_sources import CONFIG, norm
from scripts.source_metadata import normalize_abstract, normalize_authors, jats_text, truncate_abstract

PAPER_MAX_AGE_DAYS = 30
MAX_PAGES = 5
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s<>]+", re.I)
WORD = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
NUMBER = re.compile(r"\d+(?:[,.]\d+)*(?:\s*[%％])?")
GROUP_ORDER = {"A": 0, "A2": 1, "B": 2}


def doi_value(value):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", str(value or "").strip(), flags=re.I).casefold()


def keys(item):
    title = norm(item.get("titleOrig") or item.get("title_orig") or item.get("title"))
    doi = doi_value(item.get("doi"))
    if not doi and re.match(r"https?://(?:dx\.)?doi\.org/", str(item.get("url") or ""), re.I):
        doi = doi_value(item["url"])
    return {(k, v) for k, v in (("title", title), ("doi", doi)) if v}


def word_match(text, keyword):
    # Normalize hyphens and punctuation without matching substrings of other words.
    words = norm(keyword).split()
    if not words:
        return False
    last = words[-1]
    endings = [last, last + "s", last + "es"]
    if last.endswith("y"):
        endings.append(last[:-1] + "ies")
    pattern = r"(?<!\w)" + (r"\s+".join(map(re.escape, words[:-1])) + r"\s+" if len(words) > 1 else "")
    return bool(re.search(pattern + "(?:" + "|".join(map(re.escape, endings)) + r")(?!\w)", norm(text)))


def journal_for(work):
    source = (work.get("primary_location") or {}).get("source") or {}
    sid = str(source.get("id") or "").removeprefix("https://openalex.org/")
    issns = set(source.get("issn") or [])
    for journal in CONFIG["journals"]:
        if sid == journal["sourceId"] or issns.intersection(journal["issns"]):
            return journal
    return None


def rejected_title(title):
    value = norm(title)
    if any(value == norm(p) or value.startswith(norm(p) + " ") for p in CONFIG["excludeTitlePrefixes"]):
        return True
    # Bibliographic book-review format: publication year plus pages/price/ISBN.
    return bool(re.search(r"\b(?:19|20)\d{2}\b", title) and
                re.search(r"\b(?:pp?\.?\s*\d+|\d+\s+pages?|ISBN\b)|[£$€]\s*\d+", title, re.I))


def full_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def crossref_publication_dates(message):
    out = set()
    for name in ("published", "published-online", "published-print", "issued"):
        field = message.get(name) or {}
        parts = field.get("date-parts") or []
        for part in parts:
            if len(part) != 3 or any(type(v) is not int for v in part):
                continue
            try:
                out.add(date(*part))
            except ValueError:
                pass
    return out


def complete_english(raw, incomplete=False):
    normalized = normalize_abstract(raw)
    if (incomplete or normalized["abstractStatus"] != "complete" or
            normalized["abstractLang"] != "en" or len(WORD.findall(normalized["abstract"])) < 40):
        return ""
    return normalized["abstract"]


def fetch_candidates(today, blocked, *, get_oa, get_cr, reconstruct, log):
    """Two journal-group queries, optional pagination. No result on OA failure."""
    target = date.fromisoformat(today)
    from_date = target - timedelta(days=PAPER_MAX_AGE_DAYS)
    all_works = []
    for groups in ({"A", "A2"}, {"B"}):
        sources = "|".join(j["sourceId"] for j in CONFIG["journals"] if j["group"] in groups)
        filters = f"primary_location.source.id:{sources},type:article,from_publication_date:{from_date},to_publication_date:{target}"
        cursor = "*"
        seen_cursors = set()
        for _ in range(MAX_PAGES):
            if cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            endpoint = "https://api.openalex.org/works?" + urlencode({
                "filter": filters, "per_page": 100, "cursor": cursor,
                "select": "id,doi,title,type,publication_date,primary_location,authorships,abstract_inverted_index",
            })
            result = get_oa(endpoint)
            if not isinstance(result, dict) or not isinstance(result.get("results"), list):
                log("新論文不足：OpenAlex 查詢未完成")
                return []
            all_works.extend(result["results"])
            cursor = (result.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        else:
            if cursor:
                log("新論文來源達分頁上限")
    blocked_keys = set().union(*(keys(item) for item in blocked))
    counts, rejects = Counter(), Counter()
    candidates = []
    for work in all_works:
        try:
            journal = journal_for(work)
            if not journal:
                rejects["來源"] += 1
                continue
            counts[journal["id"]] += 1
            title = work.get("title") or ""
            doi = doi_value(work.get("doi"))
            pub = full_date(work.get("publication_date"))
            if work.get("type") != "article" or not isinstance(title, str) or not title.strip() or rejected_title(title):
                rejects["類型"] += 1
                continue
            if not DOI_RE.fullmatch(doi) or not pub or not from_date <= pub <= target:
                rejects["日期或 DOI"] += 1
                continue
            raw, incomplete = reconstruct(work.get("abstract_inverted_index"))
            abstract = complete_english(raw, incomplete)
            ident = keys({"titleOrig": title, "doi": doi})
            if ident & blocked_keys:
                rejects["重複"] += 1
                continue
            # OpenAlex may substitute the first day of the month for a partial date.
            if pub.day == 1 or not abstract:
                cr = get_cr(doi) or {}
                if pub.day == 1 and pub not in crossref_publication_dates(cr):
                    rejects["日期精度"] += 1
                    continue
                if not abstract:
                    abstract = complete_english(jats_text(cr.get("abstract", "")))
            if not abstract:
                rejects["摘要"] += 1
                continue
            search = title + " " + abstract
            if journal["group"] == "B" and not any(word_match(search, k) for k in CONFIG["bKeywords"]):
                rejects["B 組主題"] += 1
                continue
            names = [(a.get("author") or {}).get("display_name") for a in work.get("authorships") or [] if isinstance(a, dict)]
            candidate = {"titleOrig": title.strip(), "abstractOrig": abstract, "abstractStatus": "complete",
                         "abstractLang": "en", "journal": journal["displayName"], "pubDate": pub.isoformat(),
                         "authors": normalize_authors(names), "doi": doi, "url": "https://doi.org/" + doi,
                         "group": journal["group"], "_journalId": journal["id"],
                         "_score": sum(word_match(search, k) for k in CONFIG["weekdayKeywords"].get(str(target.weekday()), []))}
            candidates.append(candidate)
        except (AttributeError, TypeError, ValueError, KeyError):
            rejects["來源格式"] += 1
    for journal in CONFIG["journals"]:
        log(f"新論文候選 {journal['id']}：{counts[journal['id']]}")
    log("新論文排除計數：" + "、".join(f"{k} {v}" for k, v in sorted(rejects.items())))
    candidates.sort(key=lambda c: (-c["_score"], GROUP_ORDER[c["group"]], -date.fromisoformat(c["pubDate"]).toordinal(), c["doi"]))
    distinct = []
    for item in candidates:
        ident = keys(item)
        if ident & blocked_keys:
            continue
        blocked_keys.update(ident)
        distinct.append(item)
    chosen = distinct[:1]
    if chosen:
        other = next((p for p in distinct[1:] if p["_journalId"] != chosen[0]["_journalId"]), None)
        if other is not None:
            chosen.append(other)
        elif len(distinct) > 1:
            chosen.append(distinct[1])
    log(f"新論文主題相符：{sum(p['_score'] > 0 for p in distinct)}；選入：{len(chosen)}")
    if len(chosen) < 2:
        log("新論文不足")
    return [{**{k: v for k, v in p.items() if not k.startswith("_")}, "code": f"PAP-{i}"}
            for i, p in enumerate(chosen, 1)]


def prompt_material(papers):
    return "\n".join(f"【{p['code']}】\n原文標題：{p['titleOrig']}\n英文摘要：{truncate_abstract(p['abstractOrig'], 1800)}"
                     for p in papers)


def numeric_tokens(value):
    # Percentages must match as percentages, not merely an unrelated integer.
    return {re.sub(r"[\s,]", "", m.group()).replace("％", "%") for m in NUMBER.finditer(unicodedata.normalize("NFKC", value))}


def model_papers(raw, selected, log):
    if not isinstance(raw, list):
        return []
    codes = [p.get("code") if isinstance(p, dict) else None for p in raw]
    by_code = {p["code"]: p for p in selected}
    if any(not isinstance(c, str) or c not in by_code for c in codes) or len(set(codes)) != len(codes):
        log("新論文整區排除：代碼無效")
        return []
    models = dict(zip(codes, raw))
    result = []
    for p in selected:
        m = models.get(p["code"], {})
        title, summary, tags, point = (m.get(k) for k in ("titleZh", "summaryZh", "tags", "point"))
        if (not isinstance(title, str) or not title.strip() or len(title) > 40 or
                not isinstance(summary, str) or not summary.strip() or len(summary) > 120 or
                not isinstance(tags, list) or not 2 <= len(tags) <= 3 or
                any(not isinstance(t, str) or not t.strip() for t in tags) or len({t.strip() for t in tags}) != len(tags) or
                not isinstance(point, str) or not numeric_tokens(summary) <= numeric_tokens(p["abstractOrig"])):
            log("新論文單篇排除：內容或數字不符")
            continue
        if len(title) > 24 or len(summary) > 60:
            log("新論文單篇超過建議字數")
        result.append({**p, "titleZh": title.strip(), "summaryZh": summary.strip(), "tags": tags, "point": point.strip()})
    return result
