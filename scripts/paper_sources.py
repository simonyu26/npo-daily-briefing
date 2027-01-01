"""規格 23 的可共用來源設定與延伸文獻篩選；不連網。"""
import json
import re
import unicodedata
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config/paper_sources.json"


def normalize_issn(value):
    s = str(value).upper().replace("-", "").strip()
    if not re.fullmatch(r"[0-9]{7}[0-9X]", s):
        raise ValueError("ISSN 格式錯誤")
    if sum((8-i)*(10 if c == "X" else int(c)) for i,c in enumerate(s)) % 11:
        raise ValueError("ISSN 校驗碼錯誤")
    return s[:4]+"-"+s[4:]


def norm(value):
    return re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", str(value or "")).casefold().replace("&", " and ")).strip()


def load_config():
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    seen = set()
    ids = set()
    source_ids = set()
    for journal in cfg["journals"]:
        aliases = {normalize_issn(i) for i in journal["issns"]}
        if journal["group"] not in {"A", "A2", "B"} or journal["id"] in ids or seen & aliases or normalize_issn(journal["issnL"]) not in aliases:
            raise ValueError("核心期刊設定重複或無效")
        source_id = journal.get("sourceId")
        if source_id and (not re.fullmatch(r"S[0-9]+", source_id) or source_id in source_ids):
            raise ValueError("OpenAlex 來源設定重複或無效")
        if source_id:
            source_ids.add(source_id)
        ids.add(journal["id"])
        seen |= aliases
    return cfg


CONFIG = load_config()
CORE_ISSNS = tuple(sorted({i for j in CONFIG["journals"] for i in j["issns"]}))


def core_group(item):
    raw_issns = item.get("issns") or []
    if isinstance(raw_issns, str):
        raw_issns = [raw_issns]
    issns = set()
    for value in raw_issns:
        try:
            issns.add(normalize_issn(value))
        except ValueError:
            continue
    name = norm(item.get("journal"))
    source_id = str(item.get("sourceId") or "").removeprefix("https://openalex.org/")
    for j in CONFIG["journals"]:
        if issns.intersection(j["issns"]) or (j["sourceId"] and source_id == j["sourceId"]):
            return j["group"]
    # Only use a recorded journal name when the source has no ISSN metadata,
    # as for the curated library or a Semantic Scholar venue.
    if not issns:
        for j in CONFIG["journals"]:
            if name in {norm(j["displayName"]), *(norm(a) for a in j["aliases"])}:
                return j["group"]
    return None


def b_keyword_match(item):
    text = norm((item.get("titleOrig") or "")+" "+(item.get("abstract") or ""))
    return any(re.search(r"(?<!\w)"+re.escape(norm(term))+r"(?!\w)", text) for term in CONFIG["bKeywords"])


def eligible_reference(item, target_year, *, curated=False):
    year = item.get("year")
    if isinstance(year,bool) or not re.fullmatch(r"\d{4}", str(year or "")):
        return False
    if not target_year-5 <= int(year) <= target_year:
        return False
    journal = norm(item.get("journal"))
    publisher = norm(item.get("publisher"))
    if any(norm(x) in journal for x in CONFIG["excludedJournals"]) or any(norm(x) in publisher for x in CONFIG["excludedPublishers"]):
        return False
    if not journal or journal in {"academic journal","ssci scopus academic journal"}:
        return False
    title = norm(item.get("titleOrig"))
    if any(title == norm(x) or title.startswith(norm(x)+" ") for x in CONFIG["excludeTitlePrefixes"]):
        return False
    if item.get("type") in CONFIG["excludedTypes"]:
        return False
    if curated:
        return True
    # API metadata must identify a journal article, not a repository/preprint.
    # Core journal match is strong evidence; non-core live results require journal metadata.
    return item.get("isJournal") is True
