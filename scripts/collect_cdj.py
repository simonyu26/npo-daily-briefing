"""社區發展季刊：獨立收集器。只讀 HTML，公開 log 不含來源內容。"""
import argparse
import copy
import datetime as dt
import http.client
import json
import os
import re
import signal
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Comment, NavigableString

HOST = "cdj.sfaa.gov.tw"
BASE = f"https://{HOST}/Journal/"
START = BASE + "Search"
MAX_HTML = 2 * 1024 * 1024
MAX_PAGES = 100
TIMEOUT = 30
SOFT_LIMIT = 20 * 60
STABILITY_INTERVAL_DAYS = 6
LIST_STRUCTURE = "列表結構不符"
PERIOD_STRUCTURE = "期別頁面結構不符"
ARTICLE_STRUCTURE = "單篇頁面結構不符"
# Only fixed codes are allowed in persistent diagnostics and public summaries.
TEMPORARY_REASONS = frozenset({"連線失敗", "軟截止"})
MANUAL_REASONS = frozenset({
    PERIOD_STRUCTURE, ARTICLE_STRUCTURE, "頁面結構不符", "出版年月不符",
    "期別標記不符", "期別身分變更", "分頁順序不符", "分頁筆數不符",
    "分頁標記缺漏", "分頁標記不符", "分頁連結不符", "分頁不完整",
    "分頁異常", "連結格式不符", "重複篇目", "篇目不明減少",
    "篇目標記不符", "出版日標記不符", "出版日需人工確認",
    "摘要結構不符", "PDF 連結不符", "序號超過上限",
    "別名衝突", "別名無既有代碼", "其他期別異常",
})
LIST_REASONS = frozenset({
    LIST_STRUCTURE, "列表不是第一頁", "列表筆數不符", "出版年月不符",
    "分頁異常", "連結格式不符", "頁面結構不符",
}) | TEMPORARY_REASONS

INDEX_FIELDS = ("issueNumber", "gno", "pubDate", "publicationMonth", "theme",
                "articleCount", "fetchedAt", "lastSequence")


class Invalid(Exception):
    """固定、無來源內容的安全停止原因。"""


class Deadline(Invalid):
    pass


def require(condition, reason="頁面結構不符"):
    if not condition:
        raise Invalid(reason)


def positive(value):
    return type(value) is int and value > 0


def number(text, reason="頁面結構不符"):
    require(bool(re.fullmatch(r"[1-9][0-9]*", text)), reason)
    return int(text)


def url_for(kind, key=None, page=1):
    if kind == "Search":
        return START
    query = {"no" if kind == "FileLoad" else "gno": key}
    if kind == "Period" and page != 1:
        query["page"] = page
    return BASE + kind + "?" + urllib.parse.urlencode(query)


def canonical(raw, kind, base=BASE):
    """只接受固定 HTTPS 主機、路徑、唯一數字參數；拒絕跳站與 PDF 抓取。"""
    try:
        u = urllib.parse.urlsplit(urllib.parse.urljoin(base, raw))
        require(u.scheme == "https" and u.netloc.lower() == HOST
                and u.path == "/Journal/" + kind and not u.fragment, "連結格式不符")
        pairs = urllib.parse.parse_qsl(u.query, keep_blank_values=True, strict_parsing=True)
        params = dict(pairs)
        require(len(params) == len(pairs), "連結格式不符")
        if kind == "Search":
            require(not params, "連結格式不符")
            return START, None, 1
        key = "no" if kind == "FileLoad" else "gno"
        require(set(params) == {key} or kind == "Period" and set(params) == {key, "page"},
                "連結格式不符")
        ident = number(params[key])
        page = number(params.get("page", "1"))
        require(page <= MAX_PAGES, "分頁異常")
        return url_for(kind, ident, page), ident, page
    except (ValueError, KeyError, TypeError):
        raise Invalid("連結格式不符") from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@contextmanager
def request_timeout(seconds):
    """Wall-clock cap for the real Linux runner, including all response reads."""
    def timeout(_signum, _frame):
        raise TimeoutError
    previous = signal.signal(signal.SIGALRM, timeout)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class Fetcher:
    def __init__(self, opener=None, clock=time.monotonic, sleep=time.sleep, log=print):
        self.real_network = opener is None
        self.opener = opener or urllib.request.build_opener(NoRedirect()).open
        self.clock, self.sleep, self.log = clock, sleep, log
        self.deadline = clock() + SOFT_LIMIT
        self.last_request = None

    def _remaining(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise Deadline("軟截止")
        return remaining

    def _attempt(self, url, kind):
        original = canonical(url, kind)
        for _ in range(6):
            if self.last_request is not None:
                wait = max(0, 1 - (self.clock() - self.last_request))
                if wait >= self._remaining():
                    raise Deadline("軟截止")
                self.sleep(wait)
            timeout = min(TIMEOUT, self._remaining())
            self.last_request = self.clock()
            request = urllib.request.Request(url, headers={
                "User-Agent": "NPO-Daily-Briefing CDJ weekly collector",
                "Accept": "text/html",
            })
            with request_timeout(timeout) if self.real_network else nullcontext():
                try:
                    response = self.opener(request, timeout=timeout)
                except urllib.error.HTTPError as exc:
                    response = exc
                with response as resp:
                    status = resp.getcode()
                    self.log(f"季刊 HTML：HTTP {status}")
                    if status in (301, 302, 303, 307, 308):
                        target = canonical(resp.headers.get("Location", ""), kind, url)
                        require(target == original, "轉址身分不符")
                        url = target[0]
                        continue
                    require(status == 200, "HTTP 失敗")
                    require(resp.headers.get_content_type() == "text/html", "非 HTML 回應")
                    chunks = []
                    size = 0
                    # read1 returns promptly per chunk, so the soft deadline is checked
                    # even if a server trickles data for longer than the socket timeout.
                    while True:
                        self._remaining()
                        chunk = resp.read1(min(65536, MAX_HTML + 1 - size))
                        if not chunk:
                            break
                        size += len(chunk)
                        require(size <= MAX_HTML, "HTML 超過上限")
                        chunks.append(chunk)
                    return b"".join(chunks)
        raise Invalid("轉址過多")

    def get(self, url):
        kind = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
        require(kind in ("Search", "Period", "Content"), "非 HTML 連結")
        url = canonical(url, kind)[0]
        for _ in range(2):
            try:
                return self._attempt(url, kind)
            except Deadline:
                raise
            except (Invalid, OSError, http.client.HTTPException):
                pass
        raise Invalid("連線失敗")


def soup(html):
    return BeautifulSoup(html, "html.parser", from_encoding="utf-8")


def one(root, selector, reason):
    nodes = root.select(selector)
    require(len(nodes) == 1, reason)
    return nodes[0]


def text(node):
    return node.get_text(strip=True)


def rows(root, headers, reason):
    table = one(root, ".mainArea > table", reason)
    trs = table.select("tr")
    require(len(trs) >= 2, reason)
    cells = [tr.find_all(["td", "th"], recursive=False) for tr in trs]
    require([text(cell) for cell in cells[0]] == headers, reason)
    require(all(len(row) == len(headers) for row in cells[1:]), reason)
    return cells[1:]


def month(value):
    m = re.fullmatch(r"([0-9]{4})年\s*([0-9]{1,2})月", value)
    require(m, "出版年月不符")
    try:
        return dt.date(int(m[1]), int(m[2]), 1).isoformat()[:7]
    except ValueError:
        raise Invalid("出版年月不符") from None


def parse_list(html):
    doc = soup(html)
    require(text(one(doc, ".mainArea > .titleH2", LIST_STRUCTURE)) == "各期社區發展季刊查詢", LIST_STRUCTURE)
    require(text(one(doc, ".cd-pagination li.active", LIST_STRUCTURE)) == "1", "列表不是第一頁")
    result = []
    for i, row in enumerate(rows(doc, ["項次", "篇名", "作者", "期數/中心議題", "出版年月"], LIST_STRUCTURE), 1):
        require(number(text(row[0]), LIST_STRUCTURE) == i, LIST_STRUCTURE)
        link = one(row[1], "a[href]", LIST_STRUCTURE)
        _, gno, page = canonical(link["href"], "Period")
        match = re.fullmatch(r"第\s*([1-9][0-9]{0,3})\s*期", text(row[3]))
        require(match and page == 1 and text(link), LIST_STRUCTURE)
        result.append({"issueNumber": int(match[1]), "gno": gno,
                       "theme": text(link), "publicationMonth": month(text(row[4]))})
    require(len(result) == 10, "列表筆數不符")
    require(len({p["gno"] for p in result}) == len(result)
            and len({p["issueNumber"] for p in result}) == len(result), LIST_STRUCTURE)
    require(result == sorted(result, key=lambda p: p["issueNumber"], reverse=True), LIST_STRUCTURE)
    return result


def check_heading(value, period):
    match = re.fullmatch(r"第\s*([1-9][0-9]*)\s*期\s*(.*?)\s*[（(]([0-9]{4}年\s*[0-9]{1,2}月)[）)]", value)
    require(match and int(match[1]) == period["issueNumber"]
            and month(match[3]) == period["publicationMonth"]
            and re.sub(r"\s+", "", match[2]) == re.sub(r"\s+", "", period["theme"]),
            "期別標記不符")


def parse_period(html, period, page):
    doc = soup(html)
    heading = one(doc, ".mainArea > .period-title", PERIOD_STRUCTURE)
    check_heading(text(heading), period)
    data = []
    for order, row in enumerate(rows(doc, ["項次", "篇名", "作者", "更新日期", "點閱數"], PERIOD_STRUCTURE),
                                (page - 1) * 10 + 1):
        require(number(text(row[0]), PERIOD_STRUCTURE) == order, "分頁順序不符")
        link = one(row[1], "a[href]", PERIOD_STRUCTURE)
        url, ident, _ = canonical(link["href"], "Content")
        require(text(link), PERIOD_STRUCTURE)
        data.append((ident, {"order": order, "titleZh": text(link),
                             "authors": text(row[2]), "url": url}))
    require(1 <= len(data) <= 10, "分頁筆數不符")
    pager = doc.select(".cd-pagination")
    if not pager:
        require(page == 1 and len(data) < 10, "分頁標記缺漏")
        return data, 1
    require(len(pager) == 1 and text(one(pager[0], "li.active", PERIOD_STRUCTURE)) == str(page), "分頁標記不符")
    observed = {page}
    next_page = None
    next_markers = 0
    for li in pager[0].select("li"):
        label = text(li)
        if "active" in li.get("class", []):
            continue
        if label == "下一頁":
            next_markers += 1
        a = li.select_one("a[href]")
        if not a:
            require("disabled" in li.get("class", []), "分頁標記缺漏")
            continue
        _, gno, target = canonical(a["href"], "Period")
        require(gno == period["gno"] and target != page, "分頁連結不符")
        if label.isdigit():
            require(number(label) == target, "分頁標記不符")
        if label == "下一頁":
            require(target == page + 1, "分頁連結不符")
            next_page = target
        observed.add(target)
    last = max(observed)
    require(next_markers == 1 and ((next_page is None and page == last) or
            (next_page == page + 1 and len(data) == 10 and last > page)),
            "分頁不完整")
    return data, last


def meta(doc, name):
    values = [n.get("content", "").strip() for n in doc.select(f'meta[name="{name}"]')]
    require(len(values) <= 1, ARTICLE_STRUCTURE)
    return values[0] if values else ""


def tags(theme):
    prefix = re.split(r"——|：", theme, maxsplit=1)[0]
    tag = "".join(c for c in prefix if not c.isspace() and not unicodedata.category(c).startswith("P"))
    return ["社區發展季刊"] + ([tag] if tag and tag != "社區發展季刊" else [])


def parse_article(html, period, item, *, bibliography_only=False):
    doc = soup(html)
    check_heading(text(one(doc, ".mainArea > .titleH2", ARTICLE_STRUCTURE)), period)
    editor = one(doc, ".intercontentBox > .textEditor", ARTICLE_STRUCTURE)
    # Match whitespace-insensitively but retain the catalog title verbatim.
    title = re.sub(r"\s+", "", item["titleZh"])
    require(re.sub(r"\s+", "", text(one(editor, ".titleArea > h3", ARTICLE_STRUCTURE))) == title,
            "篇目標記不符")
    require(re.sub(r"\s+", "", meta(doc, "citation_title")) == title, "篇目標記不符")
    require(meta(doc, "citation_issue") == f"第{period['issueNumber']}期", "期別標記不符")
    pub = meta(doc, "citation_publication_date")
    if pub:
        match = re.fullmatch(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})", pub)
        require(match, "出版日標記不符")
        try:
            pub = dt.date(int(match[1]), int(match[3]), int(match[4])).isoformat()
        except ValueError:
            raise Invalid("出版日標記不符") from None
    editorial = item["titleZh"] == "社論"
    abstract = ""
    if not editorial and not bibliography_only:
        # The site places the abstract in this isolated editor, apart from
        # the file download and web-update date. Never use description metadata.
        # Reject bare text instead of silently discarding all or part of an
        # abstract. Whitespace and HTML comments do not carry visible text.
        require(not any(isinstance(node, NavigableString) and not isinstance(node, Comment)
                        and node.strip() for node in editor.children), "摘要結構不符")
        blocks = [n for n in editor.find_all(recursive=False) if "titleArea" not in n.get("class", [])]
        require(all(n.name == "p" for n in blocks), "摘要結構不符")
        require(not any(p.select("img, table, iframe, h1, h2, h3, h4") for p in blocks),
                "摘要結構不符")
        for block in blocks:
            for br in block.select("br"):
                br.replace_with("\n")
        abstract = "\n".join(p.get_text().strip() for p in blocks if p.get_text().strip())
        require(len(abstract) <= 4000, "摘要結構不符")
    links = doc.select(".intercontentBox .file_download a[href]")
    require(len(links) <= 1, "PDF 連結不符")
    pdf = canonical(links[0]["href"], "FileLoad")[0] if links else ""
    cited_pdf = meta(doc, "citation_pdf_url")
    if cited_pdf:
        require(canonical(cited_pdf, "FileLoad")[0] == pdf, "PDF 連結不符")
    article = {**item, "pubDate": pub, "abstractZh": abstract, "pdfUrl": pdf,
               "isEditorial": editorial, "tags": tags(period["theme"])}
    if bibliography_only:
        article["bibliographyOnly"] = True  # UI: 只有書目, not a verified abstract.
    return article


@dataclass
class Config:
    issues: set
    articles: set
    aliases: dict
    bibliography_only: set
    publication_dates: dict


def iso_date(value):
    require(type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value),
            "排除設定不符")
    try:
        require(dt.date.fromisoformat(value).isoformat() == value, "排除設定不符")
    except ValueError:
        raise Invalid("排除設定不符") from None
    return value


def config_pairs(entries):
    require(isinstance(entries, list), "排除設定不符")
    pairs = set()
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {"issueNumber", "gno"}
                and all(positive(v) for v in entry.values())
                and entry["issueNumber"] <= 9999, "排除設定不符")
        pair = (entry["issueNumber"], entry["gno"])
        require(pair not in pairs, "排除設定不符")
        pairs.add(pair)
    return pairs


def load_config(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        required = {"issues", "articles", "aliases"}
        optional = {"bibliographyOnly", "issuePublicationDates"}
        require(isinstance(data, dict) and required <= set(data) <= required | optional,
                "排除設定不符")
        require(all(isinstance(data[k], list) for k in required), "排除設定不符")
        issues = set(data["issues"])
        require(len(issues) == len(data["issues"]) and all(positive(i) and i <= 9999 for i in issues),
                "排除設定不符")
        articles = config_pairs(data["articles"])
        bibliography = config_pairs(data.get("bibliographyOnly", []))
        overrides = data.get("issuePublicationDates", {})
        require(isinstance(overrides, dict), "排除設定不符")
        dates = {}
        for key, value in overrides.items():
            n = number(key, "排除設定不符")
            require(n <= 9999, "排除設定不符")
            dates[n] = iso_date(value)
        aliases = {}
        for entry in data["aliases"]:
            require(isinstance(entry, dict) and set(entry) == {"issueNumber", "fromGno", "toGno"}
                    and all(positive(v) for v in entry.values())
                    and entry["issueNumber"] <= 9999, "排除設定不符")
            group = aliases.setdefault(entry["issueNumber"], {})
            old, new = entry["fromGno"], entry["toGno"]
            require(old not in group and new not in group.values() and old != new, "別名衝突")
            group[old] = new
        for group in aliases.values():
            require(not set(group) & set(group.values()), "別名衝突")
        return Config(issues, articles, aliases, bibliography, dates)
    except (OSError, ValueError, TypeError, AttributeError):
        raise Invalid("排除設定不符") from None


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metadata(period):
    return {k: period[k] for k in INDEX_FIELDS}


def article_id(article):
    return canonical(article["url"], "Content")[1]


def validate_store(index, state, files):
    """Check identity consistency before any write, including tombstones."""
    require({"version", "periods"} <= set(state) <= {"version", "periods", "failures"}
            and state["version"] == 1, "狀態不符")
    failures = state.get("failures", {})
    require(isinstance(failures, dict) and set(failures) <= set(state["periods"]), "狀態不符")
    for failure in failures.values():
        require(isinstance(failure, dict) and set(failure) == {"category", "reason"},
                "狀態不符")
        require(failure["category"] in ("manual", "temporary") and
                failure["reason"] in (MANUAL_REASONS if failure["category"] == "manual"
                                      else TEMPORARY_REASONS), "狀態不符")
    require(index is None or index["issues"] == [metadata(files[n]) for n in sorted(files, reverse=True)],
            "索引不符")
    require(index is not None or not files, "索引不符")
    for number_, entry in state["periods"].items():
        n = number(number_)
        require(n <= 9999 and positive(entry["gno"]) and type(entry["stable"]) is int
                and 0 <= entry["stable"] <= 2 and type(entry["lastSequence"]) is int
                and 0 <= entry["lastSequence"] <= 999, "狀態不符")
        last_stable_at = entry.get("lastStableAt")
        if last_stable_at is not None:
            require(type(last_stable_at) is str
                    and dt.date.fromisoformat(last_stable_at).isoformat() == last_stable_at
                    and entry["stable"] > 0, "穩定日期不符")
        registry = entry["codes"]
        applied = entry.get("aliases", {})
        require(all(positive(v) and str(v) in registry and k not in registry
                    for k, v in applied.items()), "別名狀態不符")
        require(all(str(number(k)) == k and positive(v) and v <= entry["lastSequence"]
                    for k, v in registry.items()), "狀態不符")
        require(len(set(registry.values())) == len(registry)
                and max(registry.values(), default=0) == entry["lastSequence"]
                and len(entry["lastSet"]) == len(set(entry["lastSet"]))
                and set(entry["lastSet"]) <= set(registry), "狀態不符")
        if n in files:
            f = files[n]
            require(f["issueNumber"] == n and f["gno"] == entry["gno"]
                    and f["lastSequence"] == entry["lastSequence"]
                    and f["articleCount"] == len(f["articles"]), "期別檔不符")
            ids = [article_id(a) for a in f["articles"]]
            require(len(ids) == len(set(ids)) and set(map(str, ids)) <= set(entry["lastSet"]),
                    "期別檔不符")
            require(all("bibliographyOnly" not in a or
                        a["bibliographyOnly"] is True and a["abstractZh"] == ""
                        for a in f["articles"]), "期別檔不符")
            order = [a["order"] for a in f["articles"]]
            require(order == sorted(set(order)) and all(positive(v) for v in order), "期別檔不符")
            require(all(a["code"] == f"CDJ-{n}-{registry[str(i)]}" for a, i in zip(f["articles"], ids)),
                    "期別檔不符")
    require(set(map(str, files)) <= set(state["periods"]), "期別檔不符")


def load_store(root):
    try:
        if not (root / "state.json").exists():
            require(not root.exists() or not list(root.glob("*.json")), "狀態缺漏")
            return None, {"version": 1, "periods": {}, "failures": {}}, {}
        state = read_json(root / "state.json")
        index = read_json(root / "index.json") if (root / "index.json").exists() else None
        files = {number(p.stem): read_json(p) for p in root.glob("*.json")
                 if p.stem not in ("index", "state")}
        validate_store(index, state, files)
        state.setdefault("failures", {})  # Migrate existing version-1 stores.
        return index, state, files
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Invalid("資料檔不符") from None


def matches_article(n, ident, pairs, config):
    group = config.aliases.get(n, {})
    return (n, ident) in pairs or any((n, old) in pairs and new == ident
                                     or (n, new) in pairs and old == ident
                                     for old, new in group.items())


def excluded(n, ident, config):
    return matches_article(n, ident, config.articles, config)


def bibliography_only(n, ident, config):
    return matches_article(n, ident, config.bibliography_only, config)


def apply_exclusions(files, config):
    for n in list(files):
        if n in config.issues:
            del files[n]
        else:
            f = files[n]
            f["articles"] = [a for a in f["articles"] if not excluded(n, article_id(a), config)]
            f["articleCount"] = len(f["articles"])
            # A newly approved bibliography-only decision must not expose a
            # previously cached abstract, even if the source cannot be reached.
            for article in f["articles"]:
                if bibliography_only(n, article_id(article), config):
                    article["abstractZh"] = ""
                    article["bibliographyOnly"] = True


def collect_period(fetch, period, entry, previous, config, today):
    n = period["issueNumber"]
    require(entry["gno"] == period["gno"], "期別身分變更")
    catalog = []
    last = 1
    for page in range(1, MAX_PAGES + 1):
        data, observed_last = parse_period(fetch(url_for("Period", period["gno"], page)), period, page)
        require(observed_last >= last, "分頁不完整")
        last = observed_last
        catalog.extend(data)
        if page == last:
            break
    require(len({ident for ident, _ in catalog}) == len(catalog), "重複篇目")
    new = copy.deepcopy(entry)
    registry = new["codes"]
    applied = new.setdefault("aliases", {})
    previous_set = set(map(int, new["lastSet"]))
    ids = {ident for ident, _ in catalog}
    # Aliases are explicit and only move an existing code to an unassigned ID.
    # An already applied alias is idempotent. A conflicting pair fails closed.
    for old, target in config.aliases.get(n, {}).items():
        if str(old) in registry:
            if target in ids:
                require(old not in ids and str(target) not in registry, "別名衝突")
                registry[str(target)] = registry.pop(str(old))
                applied[str(old)] = target
                if old in previous_set:
                    previous_set.remove(old)
                    previous_set.add(target)
        elif str(target) in registry:
            require(old not in ids, "別名衝突")
        else:
            raise Invalid("別名無既有代碼")
    require(all(excluded(n, ident, config) for ident in previous_set - ids), "篇目不明減少")
    cached = {article_id(a): a for a in previous["articles"]} if previous else {}
    articles = []
    dates = set()
    for ident, item in catalog:
        k = str(ident)
        if k not in registry:
            require(new["lastSequence"] < 999, "序號超過上限")
            new["lastSequence"] += 1
            registry[k] = new["lastSequence"]
        if excluded(n, ident, config):
            continue
        old = cached.get(ident)
        only = bibliography_only(n, ident, config)
        if (old and old["titleZh"] == item["titleZh"] and old["authors"] == item["authors"]
                and bool(old.get("bibliographyOnly")) == only
                and old["pubDate"] and old["pdfUrl"]
                and (old["abstractZh"] or old["isEditorial"] or only)):
            article = {**old, **item, "tags": tags(period["theme"])}
        else:
            article = parse_article(fetch(item["url"]), period, item, bibliography_only=only)
        article["code"] = f"CDJ-{n}-{registry[k]}"
        if article["pubDate"]:
            dates.add(article["pubDate"])
        articles.append(article)
    # An excluded article may have been the only dated one. The previously
    # confirmed issue date remains authoritative; never invent a new date.
    known = previous["pubDate"] if previous else new.get("pubDate", "")
    override = config.publication_dates.get(n)
    if override:
        # The explicit issue date is not a rewrite of any individual citation.
        # An override only resolves disagreement within the verified month.
        require(override[:7] == period["publicationMonth"] and
                all(value[:7] == period["publicationMonth"] for value in dates)
                and (not known or known == override), "出版日需人工確認")
        date = override
    else:
        if known:
            dates.add(known)
        require(len(dates) == 1, "出版日需人工確認")
        date = dates.pop()
        require(date[:7] == period["publicationMonth"], "出版日需人工確認")
    new["pubDate"] = date
    new["lastSet"] = sorted(map(str, ids), key=int)
    if not entry["watch"]:
        new["stable"] = 2
        new["lastStableAt"] = today
    elif ids != previous_set or not entry["stable"] or not entry.get("lastStableAt"):
        # A changed set starts a new observation window, even on the same day.
        new["stable"] = 1
        new["lastStableAt"] = today
    elif (dt.date.fromisoformat(today) - dt.date.fromisoformat(entry["lastStableAt"])).days >= STABILITY_INTERVAL_DAYS:
        new["stable"] = min(2, entry["stable"] + 1)
        new["lastStableAt"] = today
    # Re-runs within six days still refresh content; they do not advance or
    # move the observation date. Failed snapshots never reach this point.
    return {**period, "pubDate": date, "articleCount": len(articles), "fetchedAt": today,
            "lastSequence": new["lastSequence"], "articles": articles}, new


def save(root, index, state, files):
    validate_store(index, state, files)
    root.mkdir(parents=True, exist_ok=True)
    docs = {"state.json": state, **{f"{n}.json": f for n, f in files.items()}}
    if index is not None:
        docs["index.json"] = index
    # Stage all serialized files before replacing any. The workflow publishes
    # only after the collector returns success and only as a single Git commit.
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        staging = Path(tmp)
        for name, doc in docs.items():
            (staging / name).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for name in docs:
            os.replace(staging / name, root / name)
        for path in root.glob("*.json"):
            if path.name not in docs:
                path.unlink()


def issue_failure(reason):
    if reason in TEMPORARY_REASONS:
        return {"category": "temporary", "reason": reason}
    return {"category": "manual", "reason": reason if reason in MANUAL_REASONS else "其他期別異常"}


def report_summary(summary, files, state, pending, completed, overall=None):
    """Only print fixed codes, issue numbers and counts; never source values."""
    failures = state["failures"]
    manual = sum(v["category"] == "manual" for v in failures.values())
    temporary = sum(v["category"] == "temporary" for v in failures.values())
    lines = ["## 社區發展季刊資料收集",
             f"- 本次完成：{completed} 期；已存：{len(files)} 期；待完成：{pending} 期",
             f"- 待人工處理：{manual} 期；暫時未完成：{temporary} 期"]
    if overall:
        lines.append(f"- 整體失敗：{overall}")
    if failures:
        lines.extend(["", "| 期數 | 分類 | 固定原因 |", "| --- | --- | --- |"])
        for n in sorted(failures, key=int, reverse=True):
            status = failures[n]
            category = "待人工處理" if status["category"] == "manual" else "暫時未完成"
            lines.append(f"| {n} | {category} | {status['reason']} |")
    summary("\n".join(lines) + "\n")


def pending_count(periods, files, failures, config):
    return sum(n not in config.issues and (n not in files or
               periods[str(n)]["stable"] < 2 or str(n) in failures)
               for n in map(int, periods))


def run(root, config_path, fetch, today, log=print, summary=lambda _: None):
    config = load_config(config_path)
    index, state, files = load_store(root)
    periods, failures = state["periods"], state["failures"]
    for key, entry in periods.items():
        for old, target in entry.get("aliases", {}).items():
            require(config.aliases.get(int(key), {}).get(int(old)) == target, "已確認別名不得移除")
    apply_exclusions(files, config)
    for n in config.issues:
        failures.pop(str(n), None)
    try:
        listing = parse_list(fetch(START))
    except Invalid as exc:
        reason = str(exc) if str(exc) in LIST_REASONS else "列表結構不符"
        log(f"季刊列表：{reason}")
        if isinstance(exc, Deadline):
            log("時間到，請再手動執行")
        pending = pending_count(periods, files, failures, config)
        if index is not None:
            index["issues"] = [metadata(files[n]) for n in sorted(files, reverse=True)]
            index["pendingCount"] = pending
            save(root, index, state, files)
        report_summary(summary, files, state, pending, 0, reason)
        return False
    old_max = max(map(int, periods), default=0)
    for p in listing:
        key = str(p["issueNumber"])
        if key not in periods:
            watch = p["issueNumber"] == listing[0]["issueNumber"] or (
                old_max > 0 and p["issueNumber"] > old_max)
            periods[key] = {"gno": p["gno"], "watch": watch, "stable": 0,
                            "lastSet": [], "codes": {}, "lastSequence": 0, "aliases": {},
                            "lastStableAt": None}
    listed = {p["issueNumber"] for p in listing}
    for n, f in sorted(files.items(), reverse=True):
        if n not in listed and (periods[str(n)]["stable"] < 2 or str(n) in failures):
            listing.append({k: f[k] for k in ("issueNumber", "gno", "theme", "publicationMonth")})
    completed = retained = attempted = 0
    for p in listing:
        n = p["issueNumber"]
        key = str(n)
        entry = periods[key]
        if n in config.issues:
            continue
        attempted += 1
        if entry["gno"] != p["gno"]:
            failures[key] = issue_failure("期別身分變更")
            log(f"季刊第 {n} 期：期別身分變更")
            continue
        needs_alias = any(str(old) in entry["codes"] for old in config.aliases.get(n, {}))
        expected_visible = {int(i) for i in entry["lastSet"] if not excluded(n, int(i), config)}
        previous = files.get(n, {})
        visible = {article_id(a) for a in previous.get("articles", [])}
        needs_bibliography = any(bool(a.get("bibliographyOnly")) !=
                                 bibliography_only(n, article_id(a), config)
                                 for a in previous.get("articles", []))
        override = config.publication_dates.get(n)
        if override is not None and override[:7] != p["publicationMonth"]:
            failures[key] = issue_failure("出版日需人工確認")
            log(f"季刊第 {n} 期：出版日需人工確認")
            continue
        needs_date = (override is not None and override != previous.get("pubDate")) or (
            override is None and any(a["pubDate"] and a["pubDate"] != previous.get("pubDate")
                                     for a in previous.get("articles", [])))
        if (entry["stable"] == 2 and n in files and visible == expected_visible
                and not needs_alias and not needs_bibliography and not needs_date and key not in failures):
            retained += 1
            continue
        try:
            f, new = collect_period(fetch, p, entry, files.get(n), config, today)
            files[n], periods[key] = f, new
            failures.pop(key, None)
            completed += 1
            log(f"季刊第 {n} 期：完成；筆數 {f['articleCount']}")
        except Deadline:
            failures[key] = issue_failure("軟截止")
            log(f"季刊第 {n} 期：軟截止")
            log("時間到，請再手動執行")
            break
        except Invalid as exc:
            failure = issue_failure(str(exc))
            failures[key] = failure
            log(f"季刊第 {n} 期：{failure['reason']}")
    pending = pending_count(periods, files, failures, config)
    index = {"checkedAt": today, "issues": [metadata(files[n]) for n in sorted(files, reverse=True)],
             "pendingCount": pending}
    save(root, index, state, files)
    manual = sum(v["category"] == "manual" for v in failures.values())
    temporary = sum(v["category"] == "temporary" for v in failures.values())
    log(f"季刊檢查：已存期數 {len(files)}；待完成 {pending}；待人工 {manual}；暫時未完成 {temporary}")
    # No usable result at all is an overall failure; a complete old snapshot
    # can survive an interrupted refresh. If every listed nonexcluded period
    # was attempted but nothing could succeed or be retained, flag systemic failure.
    overall = "無完整期別" if not files and attempted else None
    eligible = sum(p["issueNumber"] not in config.issues for p in listing)
    if eligible and attempted == eligible and completed + retained == 0:
        overall = "全部期別未完成"
    report_summary(summary, files, state, pending, completed, overall)
    return overall is None


def write_summary(message):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("data/journals/cdj"))
    parser.add_argument("--config", type=Path, default=Path("config/cdj_exclusions.json"))
    args = parser.parse_args()
    try:
        success = run(args.root, args.config, Fetcher().get,
                      dt.datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat(),
                      summary=write_summary)
        # 2 is an overall source failure with a safely staged result (e.g.
        # removals); publish it before failing the independent workflow.
        # 1 means invalid state/config/output and must never publish.
        return 0 if success else 2
    except (Invalid, OSError, ValueError, TypeError, KeyError, AttributeError):
        print("季刊收集：資料或設定異常，停止發布")
        try:
            write_summary("## 社區發展季刊資料收集\n- 整體失敗：資料或設定異常，停止發布\n")
        except OSError:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
