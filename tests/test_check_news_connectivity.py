from datetime import date
from bs4 import BeautifulSoup
from scripts import check_news_connectivity as n


TODAY=date(2027,1,1)


def test_rss_atom_dates_and_no_last_modified():
    base="https://fixture.invalid/feed"
    rss=b'''<rss><channel><item><title>Fictional</title><link>https://fixture.invalid/news/a</link><pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item><item><title>Undated</title><link>https://fixture.invalid/news/b</link></item><item><title>Other host</title><link>https://evil.invalid/news/c</link><pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>'''
    assert n.summary(n.feed_items(rss,base,{"fixture.invalid"}),TODAY)=={"total":2,"dated":1,"recent":1,"related":0,"unknown":1}
    atom=b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Example</title><link href="https://fixture.invalid/article/1"/><updated>2026-12-31</updated></entry></feed>'''
    assert n.summary(n.feed_items(atom,base,{"fixture.invalid"}),TODAY)["unknown"]==1


def test_civil_list_scope_and_date():
    doc=BeautifulSoup('''<article><h3><a href="/news/fake.html">Fictional article</a></h3><time>17 Dec 2026</time></article><article><h3><a href="/campaign/other">Excluded unrelated link</a></h3><time>20 Dec 2026</time></article><article><a href="/news/unknown">Hidden date article</a></article>''',"html.parser")
    items=n.listing_items(doc,"https://www.civilsociety.co.uk/news.html",{"www.civilsociety.co.uk"},civil=True)
    assert len(items)==2 and items["https://www.civilsociety.co.uk/news/fake.html"][0]==date(2026,12,17)
    assert n.summary(items,TODAY)["recent"]==1


def test_dates_and_related():
    assert n.parse_date("2026年12月31日")==date(2026,12,31)
    assert n.parse_date("31 December 2026")==date(2026,12,31)
    assert n.parse_date("2026/12/31")==date(2026,12,31)
    assert n.parse_date("2026-12") is None
    assert n.related("測試非營利資料")
    assert not n.related("ongoing")


def test_discovery_and_sitemap_not_publication():
    base="https://fixture.invalid/"
    doc=BeautifulSoup('<link rel="alternate" type="application/rss+xml" href="/feed.xml"><a href="/sitemap.xml">Sitemap</a><a href="/terms">Terms of use</a><a href="https://evil.invalid/rss">RSS</a>',"html.parser")
    assert n.discover(doc,base,{"fixture.invalid"})==[[base+"feed.xml"],[base+"sitemap.xml"],[base+"terms"]]
    sitemap=b'<urlset><url><loc>https://fixture.invalid/news/a</loc><lastmod>2026-12-31</lastmod></url></urlset>'
    kind,rows=n.sitemap_info(sitemap,base,{"fixture.invalid"})
    assert kind=="urlset" and rows==[(base+"news/a",date(2026,12,31))]
    doc=BeautifulSoup('<h1>Fake article</h1><meta property="article:modified_time" content="2026-12-30">',"html.parser")
    assert n.article_metadata(doc)[0] is None
    doc=BeautifulSoup('<script type="application/ld+json">{"@type":"NewsArticle","headline":"假公益文章","datePublished":"2026-12-31"}</script>',"html.parser")
    assert n.article_metadata(doc)==(date(2026,12,31),True)


def test_old_redirect_only_no_external_request_or_url_in_log():
    class Response:
        headers={"Location":"https://sdgs.udn.com/sdgs/issue"}
        def getcode(self): return 301
        def __enter__(self): return self
        def __exit__(self,*a): pass
    calls=[];logs=[]
    def opener(request,timeout):
        calls.append(request.full_url)
        return Response()
    n.Probe(opener=opener,log=logs.append,sleep=lambda _:None).get("https://vision.udn.com/",{"vision.udn.com","sdgs.udn.com"},"舊入口",redirect_only=True)
    assert calls==["https://vision.udn.com/"]
    assert any("陽光行動" in row for row in logs)
    assert all("https://" not in row for row in logs)
    assert not n.allowed("https://vision.udn.com@evil.invalid/",{"vision.udn.com"})


def test_source_summary_and_term_status_no_payload():
    name="The NonProfit Times";cfg=n.SOURCES[name];base=cfg["home"];logs=[]
    rss=b'<rss><channel><item><title>SECRET TITLE</title><link>https://thenonprofittimes.com/news/a</link><pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>'
    class Fake:
        requests=0
        def log(self,msg): logs.append(msg)
        def get(self,url,hosts,label,**kw):
            if url==cfg["entry"]: return url,rss
            if url==base: return url,b'<a href="/terms">Terms of use</a>'
            if url==base+"terms": return url,b'PRIVATE TERMS'
            return None
    assert n.check_source(name,cfg,Fake(),TODAY)
    assert any("近30天=1" in line and "發現條款頁=1" in line for line in logs)
    assert all("SECRET TITLE" not in line and "https://" not in line and "PRIVATE TERMS" not in line for line in logs)


def test_five_sources_independent_and_international_gate(monkeypatch):
    called=[]
    def check(name,cfg,probe,today):
        called.append(name)
        if name=="社企流":
            raise ValueError("secret payload")
        return name!="Civil Society"
    monkeypatch.setattr(n,"check_source",check)
    logs=[]
    class Fake:
        def log(self,msg): logs.append(msg)
    assert not n.run(Fake(),TODAY)
    assert called==list(n.SOURCES)
    assert all("secret" not in row for row in logs)


def test_terms_indicator_only_category():
    result=n.terms_indicator(b"<p>Copyright SECRET TEXT. All rights reserved.</p>")
    assert result=="權利限制文字需人工核對" and "SECRET" not in result
