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


def parse_article(html, period, item):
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
    if not editorial:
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
    return {**item, "pubDate": pub, "abstractZh": abstract, "pdfUrl": pdf,
            "isEditorial": editorial, "tags": tags(period["theme"])}


def load_config(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        require(set(data) == {"issues", "articles", "aliases"}, "排除設定不符")
        require(all(isinstance(data[k], list) for k in data), "排除設定不符")
        issues = set(data["issues"])
        require(len(issues) == len(data["issues"]) and all(positive(i) and i <= 9999 for i in issues),
                "排除設定不符")
        articles = set()
        aliases = {}
        for entry in data["articles"]:
            require(set(entry) == {"issueNumber", "gno"} and all(positive(v) for v in entry.values())
                    and entry["issueNumber"] <= 9999, "排除設定不符")
            pair = (entry["issueNumber"], entry["gno"])
            require(pair not in articles, "排除設定不符")
            articles.add(pair)
        for entry in data["aliases"]:
            require(set(entry) == {"issueNumber", "fromGno", "toGno"} and all(positive(v) for v in entry.values())
                    and entry["issueNumber"] <= 9999, "排除設定不符")
            group = aliases.setdefault(entry["issueNumber"], {})
            old, new = entry["fromGno"], entry["toGno"]
            require(old not in group and new not in group.values() and old != new, "別名衝突")
            group[old] = new
        for group in aliases.values():
            require(not set(group) & set(group.values()), "別名衝突")
        return issues, articles, aliases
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
    require(set(state) == {"version", "periods"} and state["version"] == 1, "狀態不符")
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
            order = [a["order"] for a in f["articles"]]
            require(order == sorted(set(order)) and all(positive(v) for v in order), "期別檔不符")
            require(all(a["code"] == f"CDJ-{n}-{registry[str(i)]}" for a, i in zip(f["articles"], ids)),
                    "期別檔不符")
    require(set(map(str, files)) <= set(state["periods"]), "期別檔不符")


def load_store(root):
    try:
        if not (root / "state.json").exists():
            require(not root.exists() or not list(root.glob("*.json")), "狀態缺漏")
            return None, {"version": 1, "periods": {}}, {}
        state = read_json(root / "state.json")
        index = read_json(root / "index.json") if (root / "index.json").exists() else None
        files = {number(p.stem): read_json(p) for p in root.glob("*.json")
                 if p.stem not in ("index", "state")}
        validate_store(index, state, files)
        return index, state, files
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise Invalid("資料檔不符") from None


def excluded(n, ident, config):
    _, exclusions, aliases = config
    group = aliases.get(n, {})
    return (n, ident) in exclusions or any((n, old) in exclusions and new == ident
                                         or (n, new) in exclusions and old == ident
                                         for old, new in group.items())


def apply_exclusions(files, config):
    for n in list(files):
        if n in config[0]:
            del files[n]
        else:
            f = files[n]
            f["articles"] = [a for a in f["articles"] if not excluded(n, article_id(a), config)]
            f["articleCount"] = len(f["articles"])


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
    for old, target in config[2].get(n, {}).items():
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
        if (old and old["titleZh"] == item["titleZh"] and old["authors"] == item["authors"]
                and old["pubDate"] and old["pdfUrl"] and (old["abstractZh"] or old["isEditorial"])):
            article = {**old, **item, "tags": tags(period["theme"])}
        else:
            article = parse_article(fetch(item["url"]), period, item)
        article["code"] = f"CDJ-{n}-{registry[k]}"
        if article["pubDate"]:
            dates.add(article["pubDate"])
        articles.append(article)
    # An excluded article may have been the only dated one. The previously
    # confirmed issue date remains authoritative; never invent a new date.
    known = previous["pubDate"] if previous else new.get("pubDate", "")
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


def run(root, config_path, fetch, today, log=print):
    config = load_config(config_path)
    index, state, files = load_store(root)
    periods = state["periods"]
    for key, entry in periods.items():
        for old, target in entry.get("aliases", {}).items():
            require(config[2].get(int(key), {}).get(int(old)) == target, "已確認別名不得移除")
    apply_exclusions(files, config)
    try:
        listing = parse_list(fetch(START))
    except Invalid as exc:
        log(f"季刊列表：{exc}")
        if isinstance(exc, Deadline):
            log("時間到，請再手動執行")
        if index is not None:
            index["issues"] = [metadata(files[n]) for n in sorted(files, reverse=True)]
            save(root, index, state, files)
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
    # Old, still-unstable complete issues remain eligible even if they roll
    # off the first list page. Never browse another Search page.
    listed = {p["issueNumber"] for p in listing}
    for n, f in sorted(files.items(), reverse=True):
        if n not in listed and periods[str(n)]["stable"] < 2:
            listing.append({k: f[k] for k in ("issueNumber", "gno", "theme", "publicationMonth")})
    failures = 0
    for p in listing:
        n = p["issueNumber"]
        entry = periods[str(n)]
        if n in config[0]:
            continue
        if entry["gno"] != p["gno"]:
            failures += 1
            log(f"季刊第 {n} 期：期別身分變更")
            continue
        # A manually confirmed alias or removed exclusion can require a fresh
        # snapshot even for a stable issue; existing exclusions do not.
        needs_alias = any(str(old) in entry["codes"] for old in config[2].get(n, {}))
        expected_visible = {int(i) for i in entry["lastSet"] if not excluded(n, int(i), config)}
        visible = {article_id(a) for a in files.get(n, {}).get("articles", [])}
        if entry["stable"] == 2 and n in files and visible == expected_visible and not needs_alias:
            continue
        try:
            f, new = collect_period(fetch, p, entry, files.get(n), config, today)
            files[n], periods[str(n)] = f, new
            log(f"季刊第 {n} 期：完成；筆數 {f['articleCount']}")
        except Deadline:
            log(f"季刊第 {n} 期：軟截止")
            log("時間到，請再手動執行")
            break
        except Invalid as exc:
            failures += 1
            log(f"季刊第 {n} 期：{exc}")
    pending = sum(n not in config[0] and (n not in files or periods[str(n)]["stable"] < 2)
                  for n in map(int, periods))
    index = {"checkedAt": today, "issues": [metadata(files[n]) for n in sorted(files, reverse=True)],
             "pendingCount": pending}
    save(root, index, state, files)
    log(f"季刊檢查：已存期數 {len(files)}；待完成 {pending}；失敗 {failures}")
    return failures == 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("data/journals/cdj"))
    parser.add_argument("--config", type=Path, default=Path("config/cdj_exclusions.json"))
    args = parser.parse_args()
    try:
        success = run(args.root, args.config, Fetcher().get,
                      dt.datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat())
        # A safely staged partial result is published, then the independent
        # workflow is marked failed so PM sees the fixed diagnostic.
        return 0 if success else 2
    except (Invalid, OSError, ValueError, TypeError, KeyError, AttributeError):
        print("季刊收集：資料或設定異常，停止發布")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
