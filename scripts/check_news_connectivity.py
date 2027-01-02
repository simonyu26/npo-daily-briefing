"""規格 30 第 0 步：新聞來源唯讀探測；不輸出文章、內容及網址。"""
from collections import Counter
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import re
import json
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup

MAX_BYTES = 2 * 1024 * 1024
ARTICLE_SITEMAP_BYTES = 10 * 1024 * 1024
MAX_REQUESTS = 18
DAYS = 30
TERMS = ("非營利","公益","社福","環團","倡議","社會企業","基金會","公民團體","慈善","志工","非政府組織")
ENGLISH_TERMS = re.compile(
    r"(?<![a-z])(?:non[- ]?profits?|charit(?:y|ies|able)|philanthrop(?:y|ies|ic)|"
    r"fundraisings?|donors?|donations?|volunteers?|civil societ(?:y|ies)|ngos?|npos?)(?![a-z])",
    re.I)
TAIPEI = ZoneInfo("Asia/Taipei")
SOURCES = {
    "The NonProfit Times": {"hosts":{"thenonprofittimes.com","www.thenonprofittimes.com"},
        "entry":"https://thenonprofittimes.com/feed/","kind":"feed","home":"https://thenonprofittimes.com/"},
    "Civil Society": {"hosts":{"www.civilsociety.co.uk","civilsociety.co.uk"},
        "entry":"https://www.civilsociety.co.uk/news.html","kind":"civil"},
    "社企流": {"hosts":{"seinsights.asia","www.seinsights.asia"},
        "entry":"https://www.seinsights.asia/","kind":"discover","paths":["/feed","/sitemap.xml"]},
    "願景工程／陽光行動": {"hosts":{"sdgs.udn.com","vision.udn.com"},
        "entry":"https://sdgs.udn.com/sdgs/issue","kind":"discover",
        "secondary":"https://sdgs.udn.com/sdgs/index","old":"https://vision.udn.com/","paths":[]},
    "環境資訊中心":{"hosts":{"e-info.org.tw","www.e-info.org.tw"},
        "entry":"https://e-info.org.tw/","kind":"discover","paths":["/rss.xml","/sitemap.xml"]},
}
DATE_PATTERNS=(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b",
               r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日",
               r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}\b")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def allowed(url,hosts):
    try:
        u=urlsplit(url)
        return u.scheme=="https" and u.hostname in hosts and u.port in (None,443) and not (u.username or u.password or u.fragment)
    except (TypeError,ValueError):
        return False


class Probe:
    def __init__(self,opener=None,log=print,sleep=time.sleep,clock=time.monotonic):
        self.opener=opener or build_opener(NoRedirect()).open
        self.log,self.sleep,self.clock=log,sleep,clock
        self.last=None
        self.requests=0

    def get(self,url,hosts,label,*,redirect_only=False,max_bytes=MAX_BYTES):
        for _ in range(4):
            if self.requests>=MAX_REQUESTS or not allowed(url,hosts):
                return None
            if self.last is not None:
                self.sleep(max(0,1-(self.clock()-self.last)))
            self.last=self.clock()
            self.requests+=1
            status=None
            try:
                request=Request(url,headers={"User-Agent":"NPO-briefing read-only news probe","Accept":"application/rss+xml,application/atom+xml,text/html,application/xml"})
                try:
                    response=self.opener(request,timeout=15)
                except HTTPError as error:
                    response=error
                with response:
                    status=response.getcode()
                    if status in (301,302,303,307,308):
                        target=urljoin(url,response.headers.get("Location",""))
                        if redirect_only:
                            # Destination category, not raw URL.
                            h=urlsplit(target).hostname
                            dest="陽光行動" if h=="sdgs.udn.com" else "舊站" if h=="vision.udn.com" else "其他未跟隨"
                            self.log(f"{label} 轉址目的地={dest}")
                            return None
                        if not allowed(target,hosts):
                            return None
                        url=target
                        continue
                    if redirect_only or status!=200:
                        return None
                    raw=response.read(max_bytes+1)
                    if len(raw)>max_bytes:
                        self.log(f"{label} 檔案過大")
                        return None
                    return url,raw
            except Exception:
                return None
            finally:
                self.log(f"{label} HTTP {status if isinstance(status,int) else '無回應'}")
        return None


def taipei_date(value):
    return value.astimezone(TAIPEI).date() if value.tzinfo is not None else value.date()


def parse_date(value):
    if not isinstance(value,str):
        return None
    text=value.strip()
    try:
        return taipei_date(datetime.fromisoformat(text.replace("Z","+00:00")))
    except (ValueError,OverflowError):
        pass
    try:
        return taipei_date(parsedate_to_datetime(text))
    except (ValueError,TypeError,OverflowError):
        pass
    for pattern in DATE_PATTERNS:
        match=re.search(pattern,text)
        if not match:
            continue
        token=match.group()
        for fmt in ("%Y-%m-%d","%Y/%m/%d","%Y.%m.%d","%Y年%m月%d日","%d %b %Y","%d %B %Y"):
            try:
                return datetime.strptime(re.sub(r"\s+","",token) if "年" in fmt else token,fmt).date()
            except ValueError:
                continue
    return None


def related(title,summary=""):
    text=(title+" "+summary).casefold()
    return bool(ENGLISH_TERMS.search(text) or any(k in text for k in TERMS))


def localname(tag):
    return tag.rsplit("}",1)[-1].lower()


def field(node,*names):
    return next(("".join(c.itertext()).strip() for c in node if localname(c.tag) in names),"")


def stable_url(url,base,hosts):
    try:
        v=urlsplit(urljoin(base,url))
        clean=urlunsplit((v.scheme,v.netloc,v.path,v.query,""))
        return clean if allowed(clean,hosts) else ""
    except (ValueError,TypeError):
        return ""


def feed_items(raw,base,hosts,*,title_only=False):
    """RSS/Atom dates are publication dates, not sitemap lastmod."""
    try:
        root=ET.fromstring(raw)
    except ET.ParseError:
        return None
    if localname(root.tag) not in {"rss","feed","rdf"}:
        return None
    items={}
    for node in root.iter():
        if localname(node.tag) not in {"item","entry"}:
            continue
        link=field(node,"link")
        if not link:
            link=next((c.attrib.get("href","") for c in node if localname(c.tag)=="link" and c.attrib.get("rel","alternate")=="alternate"),"")
        url=stable_url(link,base,hosts) if link else ""
        if not url:
            continue
        title=field(node,"title")
        # updated is not a publication date: don't count it as a new paper/news.
        published=parse_date(field(node,"pubdate","published","date"))
        summary=BeautifulSoup(field(node,"description","summary"),"html.parser").get_text(" ",strip=True)
        items[url]=(published,related(title,"" if title_only else summary))
    return items


def sitemap_info(raw,base,hosts):
    try:
        root=ET.fromstring(raw)
    except ET.ParseError:
        return None
    kind=localname(root.tag)
    if kind not in {"sitemapindex","urlset"}:
        return None
    urls=[]
    for node in root:
        link=field(node,"loc")
        url=stable_url(link,base,hosts) if link else ""
        if url:
            urls.append((url,parse_date(field(node,"lastmod"))))
    return kind,list(dict.fromkeys(urls))


def discover(page,base,hosts):
    feeds=[];maps=[];terms=[]
    for node in page.find_all(["a","link"],href=True):
        raw=node["href"]
        url=stable_url(raw,base,hosts)
        if not url:
            continue
        label=node.get_text(" ",strip=True).casefold()
        mime=str(node.get("type","")).casefold()
        if "rss+xml" in mime or "atom+xml" in mime or re.search(r"(?:^|/)(?:feed|rss)(?:[./?]|$)",urlsplit(url).path,re.I) or re.search(r"\brss\b",label):
            feeds.append(url)
        if "sitemap" in urlsplit(url).path.casefold():
            maps.append(url)
        if re.search(r"terms of (?:use|service)|terms and conditions|使用條款|著作權|copyright",label):
            terms.append(url)
    return [list(dict.fromkeys(xs)) for xs in (feeds,maps,terms)]


def date_in(node):
    dates={value for t in node.find_all("time") if (value:=parse_date(t.get("datetime") or t.get_text(" ",strip=True)))}
    if dates:
        return next(iter(dates)) if len(dates)==1 else None
    text=node.get_text(" ",strip=True)
    dates=set()
    for pattern in DATE_PATTERNS:
        for tok in re.findall(pattern,text):
            value=parse_date(tok)
            if value:
                dates.add(value)
    return next(iter(dates)) if len(dates)==1 else None


def article_id(url,source):
    path=urlsplit(url).path
    pattern=r"/sdgs/story/[^/]+/(\d+)/?" if source=="udn" else r"/node/(\d+)/?"
    match=re.fullmatch(pattern,path)
    return int(match.group(1)) if match else None


def without_query(url):
    value=urlsplit(url)
    return urlunsplit((value.scheme,value.netloc,value.path.rstrip("/"),"",""))


def article_sitemap_number(url):
    path=urlsplit(url).path.lower()
    if not re.search(r"(?:^|[/_.-])articles?(?:[/_.-]|$)",path):
        return None
    match=re.search(r"(\d+)\.xml(?:\.gz)?$",path)
    return int(match.group(1)) if match else None


def listing_items(page,base,hosts,civil=False,source=""):
    items={}
    for node in page.find_all("a",href=True):
        url=stable_url(node["href"],base,hosts)
        title=node.get_text(" ",strip=True)
        if not url or url==base:
            continue
        if source in {"udn","einfo"}:
            if article_id(url,source) is None:
                continue
            url=without_query(url)
        elif source=="seinsights":
            if not re.fullmatch(r"/articles?/[^/]+/?",urlsplit(url).path,re.I):
                continue
            url=without_query(url)
        elif not title or len(title)<5:
            continue
        path=urlsplit(url).path
        if civil and not path.startswith("/news/"):
            continue
        if not civil and not source and not (node.find(["h2","h3","h4"]) or node.find_parent(["article","h2","h3","h4"]) or re.search(r"/(?:article|news|story|node|content)/",path,re.I)):
            continue
        publication=None
        for parent in [node,*list(node.parents)[:4]]:
            if parent.name in {"body","html","main","[document]"} or len(parent.find_all("article"))>1:
                break
            publication=date_in(parent)
            if publication or parent.name in {"article","li"}:
                break
        previous=items.get(url)
        # Prefer a dated instance to an undated duplicate.
        if source:
            # These sources need the actual publication metadata on the
            # article page, not a nearby list date; keep any title match.
            items[url]=(None,related(title) or bool(previous and previous[1]))
        elif previous is None or (not previous[0] and publication):
            items[url]=(publication,related(title))
    return items



def article_metadata(page):
    """Use only explicit publication metadata, never updated/lastmod."""
    pub=None
    title=page.find("h1")
    title=title.get_text(" ",strip=True) if title else ""
    description=""
    for meta in page.find_all("meta"):
        key=str(meta.get("property") or meta.get("name") or "").casefold()
        value=meta.get("content","")
        if key in {"article:published_time","datepublished","citation_publication_date","dc.date.issued"}:
            pub=pub or parse_date(value)
        elif key in {"og:title","twitter:title"}:
            title=title or value
        elif key in {"description","og:description"}:
            description=description or value
    def json_articles(obj):
        if isinstance(obj,list):
            for item in obj:
                yield from json_articles(item)
        elif isinstance(obj,dict):
            kinds=obj.get("@type",[])
            if isinstance(kinds,str):
                kinds=[kinds]
            if any(k in {"Article","NewsArticle","BlogPosting"} for k in kinds):
                yield obj
            yield from json_articles(obj.get("@graph",[]))
    for script in page.find_all("script",type="application/ld+json"):
        try:
            obj=json.loads(script.string or "")
            for article in json_articles(obj):
                pub=pub or parse_date(article.get("datePublished"))
                if not title and isinstance(article.get("headline"),str):
                    title=article["headline"]
        except (ValueError,TypeError,AttributeError):
            continue
    return (pub,related(title,description)) if title else None

def summary(items,today):
    start=today-timedelta(days=DAYS)
    counts=Counter()
    for when,topic in items.values():
        counts["total"]+=1
        counts["related_all"]+=int(topic)
        if when is None:
            counts["unknown"]+=1
        else:
            counts["dated"]+=1
            if start<=when<=today:
                counts["recent"]+=1
                counts["related_recent"]+=int(topic)
    # Explicit zero counts are useful even when every date is unknown.
    for key in ("total","dated","unknown","recent","related_all","related_recent"):
        counts[key]+=0
    return counts



def terms_indicator(raw):
    page=BeautifulSoup(raw,"html.parser")
    text=page.get_text(" ",strip=True)
    if any("creativecommons.org/licenses/" in a.get("href","") for a in page.find_all("a")):
        return "CC 標示需人工核對"
    if re.search(r"(?:all rights reserved|copyright|著作權|版權所有|without (?:prior )?(?:written )?permission|republication|redistribut)",text,re.I):
        return "權利限制文字需人工核對"
    return "條款頁內容需人工核對"

def check_source(name,cfg,probe,today):
    probe.requests=0
    hosts=cfg["hosts"]; kind=cfg["kind"]
    source={"願景工程／陽光行動":"udn","環境資訊中心":"einfo","社企流":"seinsights"}.get(name,"")
    records={};listing_candidates={};sitemap_candidates=[]
    feed_count=map_count=list_count=term_count=article_sample=0
    visited=set()

    def get(url,label,**kwargs):
        if url in visited:
            return None
        visited.add(url)
        return probe.get(url,hosts,name+" "+label,**kwargs)

    def merge(items):
        for url,value in items.items():
            if source in {"udn","einfo"}:
                if article_id(url,source) is None:
                    continue
                url=without_query(url)
            elif source=="seinsights":
                if not re.fullmatch(r"/articles?/[^/]+/?",urlsplit(url).path,re.I):
                    continue
                url=without_query(url)
            old=records.get(url)
            if old is None or (not old[0] and value[0]):
                records[url]=value

    def fetch_feed(url):
        nonlocal feed_count
        response=get(url,"feed")
        if not response:
            return
        items=feed_items(response[1],response[0],hosts,title_only=name in {"The NonProfit Times","Civil Society"})
        if items is None:
            probe.log(f"{name} feed 無法解析")
            return
        feed_count+=1
        merge(items)

    def fetch_map(url,article=False):
        nonlocal map_count
        response=get(url,"文章 sitemap",max_bytes=ARTICLE_SITEMAP_BYTES) if article else get(url,"sitemap")
        if not response:
            return None
        result=sitemap_info(response[1],response[0],hosts)
        if result is None:
            probe.log(f"{name} sitemap 無法解析")
            return None
        map_count+=1
        map_kind,rows=result
        probe.log(f"{name} sitemap URL 筆數={len(rows)}（lastmod 不計入新聞出版日）")
        return map_kind,rows

    def discover_html(url):
        nonlocal list_count,term_count
        response=get(url,"列表")
        if not response:
            return
        base,raw=response
        page=BeautifulSoup(raw,"html.parser")
        items=listing_items(page,base,hosts,civil=kind=="civil",source=source)
        if items:
            list_count+=1
            if source:
                for article,value in items.items():
                    old=listing_candidates.get(article)
                    listing_candidates[article]=(None,value[1] or bool(old and old[1]))
            else:
                merge(items)
        feeds,maps,terms=discover(page,base,hosts)
        if kind=="discover":
            for p in cfg.get("paths",[]):
                u=urljoin(base,p)
                (maps if "sitemap" in p else feeds).append(u)
            for feed in list(dict.fromkeys(feeds))[:4]:
                fetch_feed(feed)
            sitemap_candidates.extend(maps)
        for term in terms[:1]:
            data=get(term,"使用條款")
            if data:
                term_count+=1
                probe.log(f"{name} 條款："+terms_indicator(data[1]))

    def sample_articles(urls,limit):
        nonlocal article_sample
        successful=dated=0
        for url in list(dict.fromkeys(urls))[:limit]:
            article_sample+=1
            data=get(url,"文章樣本")
            # Even unreadable selected articles remain explicitly undated;
            # no date is invented from a listing or sitemap.
            fallback=listing_candidates.get(url,(None,False))
            meta=article_metadata(BeautifulSoup(data[1],"html.parser")) if data else None
            if data:
                successful+=1
                if meta is None:
                    probe.log(f"{name} 文章頁無法解析")
            if meta and meta[0]:
                dated+=1
            result=(meta[0],meta[1] or fallback[1]) if meta else fallback
            merge({url:result})
        if source=="seinsights" and successful and not dated:
            probe.log(f"{name} 文章頁無出版日期")
        if source:
            probe.log(f"{name} 抽樣 {article_sample} 篇；文章頁讀取成功={successful}；出版日期可解析={dated}（非一個月總篇數）")

    if kind=="feed":
        fetch_feed(cfg["entry"])
        # NPT terms from actual homepage links; no news collection from home.
        home=get(cfg["home"],"首頁")
        if home:
            _,_,terms=discover(BeautifulSoup(home[1],"html.parser"),home[0],hosts)
            for term in terms[:1]:
                data=get(term,"使用條款")
                if data:
                    term_count+=1
                    probe.log(f"{name} 條款："+terms_indicator(data[1]))
    else:
        if cfg.get("old"):
            probe.get(cfg["old"],hosts,name+" 舊入口",redirect_only=True)
        discover_html(cfg["entry"])
        if cfg.get("secondary"):
            discover_html(cfg["secondary"])
        if source=="udn":
            # Use only genuine Sunshine Action article routes, query-free.
            urls=sorted(listing_candidates,key=lambda u:article_id(u,"udn"),reverse=True)
            sample_articles(urls,8)
        elif source=="einfo":
            # Inspect index(es), then select exactly one highest-numbered
            # article sitemap. lastmod is never used to rank articles.
            maps=list(dict.fromkeys(sitemap_candidates))
            numbered=[u for u in maps if article_sitemap_number(u) is not None]
            for index_url in [u for u in maps if article_sitemap_number(u) is None][:2]:
                result=fetch_map(index_url)
                if result and result[0]=="sitemapindex":
                    numbered.extend(u for u,_ in result[1] if article_sitemap_number(u) is not None)
            urls=set()
            if numbered:
                newest=max(numbered,key=article_sitemap_number)
                result=fetch_map(newest,article=True)
                if result and result[0]=="urlset":
                    urls={without_query(u) for u,_ in result[1] if article_id(u,"einfo") is not None}
            else:
                probe.log(f"{name} 找不到有編號的文章 sitemap")
            sample_articles(sorted(urls,key=lambda u:article_id(u,"einfo"),reverse=True),8)
        elif source=="seinsights":
            for sitemap in list(dict.fromkeys(sitemap_candidates))[:2]:
                fetch_map(sitemap)
            sample_articles(list(listing_candidates),3)
    counts=summary(records,today)
    probe.log(f"{name} feed={feed_count}；列表={list_count}；sitemap={map_count}；發現條款頁={term_count}；文章頁抽樣={article_sample}；樣本={counts['total']}；日期可解析={counts['dated']}；日期不明={counts['unknown']}；近30天={counts['recent']}；全部樣本相關={counts['related_all']}；近30天相關={counts['related_recent']}（非人工確認；非一個月總篇數）")
    # International integration requires at least one recent, dated item.
    passed=counts["recent"]>0
    probe.log(f"{name} 本次：{'可驗證' if passed else '尚不可驗證'}")
    return passed


def run(probe,today=None):
    today=today or datetime.now(ZoneInfo("Asia/Taipei")).date()
    probe.log("台北日期："+today.isoformat())
    result={}
    for name,cfg in SOURCES.items():
        try:
            result[name]=check_source(name,cfg,probe,today)
        except Exception:
            result[name]=False
            probe.log(f"{name} 來源探測未完成")
    return result["The NonProfit Times"] and result["Civil Society"]


if __name__=="__main__":
    raise SystemExit(0 if run(Probe()) else 1)
