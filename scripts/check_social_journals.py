"""規格 29 第 0 步：唯讀、有限請求，不記文章、網址或內容。"""
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO, StringIO
from contextlib import redirect_stdout, redirect_stderr
import json
import re
import time
from urllib.parse import urljoin, urlsplit, parse_qs
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

TOAJ = "https://toaj.stpi.niar.org.tw"
IDS = {"TJS": "4b1141f97ce46933017ce469b62b0026",
       "TWS": "4b1141f97ce46933017ce469b62a0020",
       "TJA": "4b1141f97ce46933017ce469b61e0001"}
OFFICIAL = {
    "TJS": "https://www.tjs.org.tw/page.php?menu_id=7",
    "TWS": "https://www.ios.sinica.edu.tw/twSociologyAll.php",
    "TJA": "https://www.ioe.sinica.edu.tw/Common/SinglePage?filter=C5D06266-89E9-469F-BC2A-E2D1993EBB1A&SiteID=6d0e3b6b-4623-45b4-ba6e-395e3b79eae0",
}
MAX_HTML = 2 * 1024 * 1024
MAX_PDF = 20 * 1024 * 1024
PERIOD = re.compile(r"(?:第\s*\d+(?:\s*卷\s*第\s*\d+|\s*\(\d+\))?\s*期|Vol\.?\s*\d+\s*(?:No\.?\s*\d+)?|\d{4}[\s/-]+\d{1,2}.*期)", re.I)
EXCLUDED = re.compile(r"^(?:主編的話|編輯室|導論|導言|書評|影評|回應|評述|評介|評[《〈]|文獻評論)", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def allowed(url, hosts):
    try:
        u = urlsplit(url)
        return u.scheme == "https" and u.hostname in hosts and u.port in (None, 443) and not (u.username or u.password or u.fragment)
    except (TypeError, ValueError):
        return False


class Probe:
    def __init__(self, opener=None, log=print, sleep=time.sleep, clock=time.monotonic):
        self.opener = opener or build_opener(NoRedirect()).open
        self.log, self.sleep, self.clock = log, sleep, clock
        self.last = None
        self.requests = 0

    def get(self, url, hosts, label, *, pdf=False):
        if not allowed(url, hosts):
            return None
        for _ in range(4):
            if self.requests >= 30 or not allowed(url, hosts):
                return None
            if self.last is not None:
                self.sleep(max(0, 1 - (self.clock() - self.last)))
            self.last = self.clock()
            self.requests += 1
            status = None
            try:
                req = Request(url, headers={"User-Agent":"NPO-briefing read-only connectivity check", "Accept":"application/pdf" if pdf else "text/html,application/json"})
                try:
                    response = self.opener(req, timeout=15)
                except HTTPError as error:
                    response = error
                with response:
                    status = response.getcode()
                    if status in (301,302,303,307,308):
                        url = safe_join(url, response.headers.get("Location", ""))
                        continue
                    if status != 200:
                        return None
                    limit = MAX_PDF if pdf else MAX_HTML
                    payload = response.read(limit + 1)
                    if len(payload) > limit:
                        return None
                    if pdf and not payload.startswith(b"%PDF-"):
                        return None
                    return (url, payload)
            except Exception:
                return None
            finally:
                self.log(f"{label} HTTP {status if isinstance(status,int) else '無回應'}")
        return None


def safe_join(base, raw):
    try:
        return urljoin(base, raw)
    except (TypeError, ValueError):
        return ""


def links(soup, base, hosts):
    out = {}
    for anchor in soup.find_all("a", href=True):
        href = safe_join(base, anchor["href"])
        if allowed(href, hosts):
            out[href] = anchor.get_text(" ", strip=True)
    return out


def period_links(page, base, hosts, code, candidate):
    out = []
    for url, label in links(page, base, hosts).items():
        path = urlsplit(url).path
        if candidate == "TOAJ":
            if re.fullmatch(r"/journals/"+IDS[code]+r"/issues/[^/]+/?", path):
                out.append(url)
        elif PERIOD.search(label) and url != base:
            out.append(url)
    return out


def public_issue_endpoints(page, base, hosts, code):
    # Only explicit public GET endpoint attributes/links for the actual journal.
    # Never execute scripts or guess hidden API routes.
    out = []
    for node in page.find_all(True):
        for key in ("href", "data-url", "data-api", "data-endpoint"):
            raw = node.get(key)
            if not isinstance(raw,str):
                continue
            url = safe_join(base, raw)
            if allowed(url,hosts) and IDS[code] in url and re.search(r"/api/|/issues(?:[/?]|$)",url,re.I):
                if url not in out and "/articles/" not in url:
                    out.append(url)
    return out[:3]


def json_issue_links(raw, base, hosts, code):
    try:
        obj = json.loads(raw)
    except (ValueError,TypeError,UnicodeError):
        return []
    out = []
    def walk(value):
        if isinstance(value,str):
            url=safe_join(base,value)
            if allowed(url,hosts) and re.fullmatch(r"/journals/"+IDS[code]+r"/issues/[^/]+/?",urlsplit(url).path):
                out.append(url)
        elif isinstance(value,dict):
            for v in value.values():
                walk(v)
        elif isinstance(value,list):
            for v in value:
                walk(v)
    walk(obj)
    return list(dict.fromkeys(out))


def article_links(page, base, hosts, code, candidate):
    out = []
    for url, label in links(page,base,hosts).items():
        path=urlsplit(url).path
        if candidate=="TOAJ":
            if re.fullmatch(r"/journals/"+IDS[code]+r"/issues/[^/]+/articles/[^/]+/?", path):
                out.append(url)
        elif code=="TJS" and "blog_id=" in url:
            out.append(url)
        elif code=="TWS":
            params=parse_qs(urlsplit(url).query)
            if path.rsplit("/",1)[-1].lower()=="twsociologysingle.php" and params.get("id") and params.get("listId"):
                out.append(url)
        elif code=="TJA" and label and not PERIOD.search(label) and re.search(r"(?:article|publication|detail)",path,re.I) and not path.lower().endswith(".pdf"):
            out.append(url)
    return out


def chinese_abstract(page):
    for meta in page.find_all("meta"):
        if str(meta.get("name","")).casefold() in {"citation_abstract","dc.description.abstract","dcterms.abstract"}:
            if len(re.findall(r"[\u3400-\u9fff]",meta.get("content","")))>=30:
                return True
    for node in page.find_all(["h2","h3","h4","dt","strong","b","label","div","span","p","td"]):
        text=node.get_text(" ",strip=True)
        if not re.fullmatch(r"(?:中\s*文\s*)?摘\s*要(?:\s*Abstract)?[：:]?",text,re.I):
            continue
        nearby = node.find_next_sibling()
        if nearby and len(re.findall(r"[\u3400-\u9fff]",nearby.get_text(" ",strip=True)))>=30:
            return True
    for node in page.select("[class*=abstract], [id*=abstract]"):
        if len(re.findall(r"[\u3400-\u9fff]",node.get_text(" ",strip=True)))>=30:
            return True
    return False


CATEGORIES={"研究論文","研究紀要","Research Article","Research Note"}


def article_title(page, listed_title="", strict=False):
    meta=page.find("meta",attrs={"name":"citation_title"})
    if meta and str(meta.get("content","")).strip():
        return str(meta["content"]).strip()
    # Official pages may have a generic site h1. Prefer the matching
    # article heading, or a title in article-specific markup.
    normalize=lambda value: re.sub(r"\s+","",value).casefold()
    if listed_title and not PERIOD.search(listed_title):
        for node in page.find_all(["h1","h2","h3","h4","strong","div","span","p","td"]):
            if normalize(node.get_text(" ",strip=True))==normalize(listed_title):
                return listed_title
    for node in page.select("article h1, article h2, .article-title, [itemprop=headline]"):
        if node.get_text(" ",strip=True):
            return node.get_text(" ",strip=True)
    heading=page.find("h1")
    if heading and not (strict and listed_title):
        title=heading.get_text(" ",strip=True)
        if title and not PERIOD.search(title) and title not in {"台灣社會學","台灣社會學刊","台灣人類學刊","TOAJ","首頁"}:
            return title
    return ""


def category(value):
    value=str(value).strip()
    if EXCLUDED.search(value):
        return "排除"
    if value in CATEGORIES:
        return "分類"
    return ""


def period_category(page, base, url):
    for anchor in page.find_all("a",href=True):
        if safe_join(base,anchor["href"])!=url:
            continue
        own=category(anchor.get("title",""))
        if own:
            return own
        # Locate the category heading preceding this article, but do
        # not cross into another category group or treat the whole page as one.
        for heading in anchor.find_all_previous(["h2","h3","h4","h5","strong","b","th","td","div","p"]):
            kind=category(heading.get_text(" ",strip=True))
            if kind:
                return kind
        return ""
    return ""


def article_type(page, abstract, listed_title="", period_kind="", strict=False):
    title=article_title(page,listed_title,strict)
    if not title:
        return ""
    if EXCLUDED.search(title):
        return "排除"
    for meta in page.find_all("meta"):
        if str(meta.get("name","")).casefold() in {"dc.type","citation_article_type"}:
            kind=category(meta.get("content",""))
            if kind:
                return kind
    for anchor in page.find_all("a",href=True):
        if re.search(r"\.pdf(?:$|[?#])|\bPDF\b|全文下載",str(anchor["href"])+" "+anchor.get_text(" ",strip=True),re.I):
            kind=category(anchor.get("title",""))
            if kind:
                return kind
    if period_kind:
        return period_kind
    return "標題規則" if abstract else ""


def pdf_button(page):
    for node in page.select("button, input[type=button], input[type=submit], [role=button], a"):
        text=" ".join(str(node.get(k,"")) for k in ("title","aria-label","value"))+" "+node.get_text(" ",strip=True)
        if re.search(r"PDF|全文下載|下載全文",text,re.I):
            return True
    return False


def pdf_links(page, base, hosts):
    out=[]
    for url,label in links(page,base,hosts).items():
        if url!=base and (re.search(r"\.pdf(?:$|\?)",url,re.I) or re.search(r"\bPDF\b|全文下載",label,re.I)):
            out.append(url)
    meta=page.find("meta",attrs={"name":"citation_pdf_url"})
    if meta:
        url=safe_join(base,meta.get("content",""))
        if allowed(url,hosts) and url not in out:
            out.append(url)
    return out


def license_status(page):
    # A marker is evidence to check, never automatic authorization.
    for node in page.find_all("a",href=True):
        if "creativecommons.org/licenses/" in node["href"]:
            return "CC 標示待查"
    text=page.get_text(" ",strip=True)
    if re.search(r"版權所有|著作權|copyright|all rights reserved",text,re.I):
        return "著作權說明待查"
    if re.search(r"免費下載|開放取用|open access",text,re.I):
        return "開放取用待查"
    return "未找到授權說明"


@dataclass
class Result:
    periods:int=0
    inspected:int=0
    abstracts:int=0
    classified:int=0
    pdfs:int=0
    pdf_buttons:int=0
    no_pdf:int=0
    confirmed_without_abstract:int=0
    api:int=0
    qualified:int=0
    pdf_url:str=""
    license:str="未找到授權說明"

    def passed(self):
        return bool(self.periods and self.qualified)


def inspect(code,candidate,start,probe):
    host=urlsplit(start).hostname
    hosts={host}
    if candidate=="官網" and code=="TJS":
        hosts.update({"tjs.org.tw","www.tjs.org.tw"})
    result=Result()
    probe.requests=0
    label=f"{code} {candidate}"
    initial=probe.get(start,hosts,label+" 首頁")
    if not initial:
        return result,hosts
    base,raw=initial
    page=BeautifulSoup(raw,"html.parser")
    result.license=license_status(page)
    periods=period_links(page,base,hosts,code,candidate)
    if candidate=="TOAJ":
        about=probe.get(TOAJ+"/about",hosts,label+" 授權頁")
        if about:
            result.license=license_status(BeautifulSoup(about[1],"html.parser"))
        if not periods:
            for endpoint in public_issue_endpoints(page,base,hosts,code):
                response=probe.get(endpoint,hosts,label+" 公開期次端點")
                if response:
                    found=json_issue_links(response[1],response[0],hosts,code)
                    if found:
                        result.api+=1
                        periods.extend(found)
    result.periods=len(set(periods))
    for period in list(dict.fromkeys(periods))[:2]:
        response=probe.get(period,hosts,label+" 期次")
        if not response:
            continue
        period_page=BeautifulSoup(response[1],"html.parser")
        urls=article_links(period_page,response[0],hosts,code,candidate)
        listed=links(period_page,response[0],hosts)
        for article in urls[:4]:
            data=probe.get(article,hosts,label+" 文章")
            if not data:
                continue
            article_page=BeautifulSoup(data[1],"html.parser")
            strict=candidate=="官網" and code=="TWS"
            title=article_title(article_page,listed.get(article,""),strict)
            if not title:
                continue
            summary=chinese_abstract(article_page)
            period_kind=period_category(period_page,response[0],article) if candidate=="官網" and code=="TWS" else ""
            kind=article_type(article_page,summary,listed.get(article,""),period_kind,strict)
            if not kind:
                continue
            result.inspected+=1
            result.abstracts+=int(summary)
            result.classified+=1
            if kind=="排除":
                continue
            if not summary:
                result.confirmed_without_abstract+=1
            pdfs=pdf_links(article_page,data[0],hosts)
            if pdfs:
                result.pdfs+=1
                if not summary:
                    result.pdf_url=result.pdf_url or pdfs[0]
                if summary:
                    result.qualified+=1
            elif candidate=="TOAJ" and pdf_button(article_page):
                result.pdf_buttons+=1
            else:
                result.no_pdf+=1
    probe.log(f"{label} 期次={result.periods}；公開端點成功={result.api}；文章頁={result.inspected}；中文摘要={result.abstracts}；類型可辨={result.classified}；PDF連結={result.pdfs}；有按鈕、沒有公開連結={result.pdf_buttons}；沒有 PDF={result.no_pdf}；確認無摘要={result.confirmed_without_abstract}；同篇四項={result.qualified}；授權={result.license}（需人工核對）")
    return result,hosts


def pdf_trial(payload):
    try:
        from pypdf import PdfReader
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            text="\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(payload)).pages[:2])
        if not text.strip():
            return "抽不出"
        match=re.search(r"摘\s*要[：:\s]*(.*?)關\s*鍵\s*[詞字]",text,re.S)
        if not match:
            return "抽不出"
        value=match.group(1).strip()
        if "\ufffd" in value or len(re.findall(r"[\u3400-\u9fff]",value))<len(value)*.35:
            return "亂碼"
        if not 50<=len(value)<=2500:
            return "抽不出"
        return "抽得出"
    except Exception:
        return "抽不出"


def run(probe):
    probe.log("台北日期："+datetime.now(ZoneInfo("Asia/Taipei")).date().isoformat())
    passed=[]
    def safe_inspect(code,candidate,start):
        try:
            return inspect(code,candidate,start,probe)
        except Exception:
            probe.log(f"{code} {candidate} 實測失敗")
            return Result(),set()
    for code in IDS:
        a,ah=safe_inspect(code,"TOAJ",TOAJ+"/journals/"+IDS[code])
        b,bh=safe_inspect(code,"官網",OFFICIAL[code])
        pdf_ok=False
        # Both HTML sources must actually have been inspected without a Chinese
        # abstract. Unreachable or unknown HTML isn't proof of absence.
        if code=="TWS" and a.confirmed_without_abstract and b.confirmed_without_abstract and not a.abstracts and not b.abstracts:
            url,hosts=(a.pdf_url,ah) if a.pdf_url else (b.pdf_url,bh)
            if url:
                probe.requests=0
                try:
                    response=probe.get(url,hosts,"TWS PDF 抽取試驗",pdf=True)
                    outcome=pdf_trial(response[1]) if response else "抽不出"
                except Exception:
                    outcome="抽不出"
                pdf_ok=outcome=="抽得出"
                probe.log("TWS PDF 摘要："+outcome)
        if code=="TWS" and not pdf_ok and not (a.abstracts or b.abstracts):
            probe.log("TWS PDF 退路未通過或 HTML 缺摘要尚未證實")
        ok=a.passed() or b.passed() or (pdf_ok and any(x.periods and x.classified and x.pdfs for x in (a,b)))
        passed.append(ok)
        probe.log(f"{code} 本次四項：{'可驗證' if ok else '尚不可驗證'}")
    probe.log(f"實測完成，{len(passed)-sum(passed)} 本未通過")
    return all(passed)


if __name__=="__main__":
    raise SystemExit(0 if run(Probe()) else 1)
