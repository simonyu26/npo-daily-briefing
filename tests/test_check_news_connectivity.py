from datetime import date
from bs4 import BeautifulSoup
from scripts import check_news_connectivity as n


TODAY=date(2027,1,1)


def test_rss_atom_dates_and_no_last_modified():
    base="https://fixture.invalid/feed"
    rss=b'''<rss><channel><item><title>Fictional</title><link>https://fixture.invalid/news/a</link><pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item><item><title>Undated</title><link>https://fixture.invalid/news/b</link></item><item><title>Other host</title><link>https://evil.invalid/news/c</link><pubDate>Thu, 31 Dec 2026 09:00:00 GMT</pubDate></item></channel></rss>'''
    assert n.summary(n.feed_items(rss,base,{"fixture.invalid"}),TODAY)=={"total":2,"dated":1,"recent":1,"related_all":0,"related_recent":0,"unknown":1}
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


def test_english_variations_and_title_only_international_feed():
    for term in ("Nonprofit","Nonprofits","non-profit","non-profits","Charity","Charities","Charitable",
                 "Philanthropy","Philanthropic","Philanthropies","Fundraising","Donor","Donors",
                 "Donation","Donations","Volunteer","Volunteers","Civil Society","Civil Societies",
                 "NGO","NGOs","NPO","NPOs"):
        assert n.related(f"Fictional {term} story"),term
    assert not n.related("ongoing and non-NGOish")
    base="https://fixture.invalid/"
    rss=b'<rss><channel><item><title>Unrelated title</title><description>Published by The NonProfit Times</description><link>https://fixture.invalid/article/1</link></item><item><title>NGOs in action</title><link>https://fixture.invalid/article/2</link><pubDate>31 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>'
    counts=n.summary(n.feed_items(rss,base,{"fixture.invalid"},title_only=True),TODAY)
    assert counts["related_all"]==counts["related_recent"]==1
    assert counts["unknown"]==1
    assert n.summary(n.feed_items(rss,base,{"fixture.invalid"}),TODAY)["related_all"]==2


def test_unknown_date_related_count_and_taipei_conversion():
    assert n.parse_date("2026-12-31T16:10:00Z")==date(2027,1,1)
    assert n.parse_date("Thu, 31 Dec 2026 16:10:00 GMT")==date(2027,1,1)
    assert n.parse_date("2027-01-01T00:00:00+09:00")==date(2026,12,31)
    counts=n.summary({"a":(None,True),"b":(date(2026,12,31),True),"c":(date(2026,10,1),True)},TODAY)
    assert counts["related_all"]==3 and counts["related_recent"]==1 and counts["unknown"]==1


class FixtureProbe:
    def __init__(self,pages):
        self.pages=pages
        self.requests=0
        self.calls=[]
        self.logs=[]
    def get(self,url,hosts,label,**kwargs):
        self.calls.append((url,kwargs))
        value=self.pages.get(url)
        return (url,value.encode() if isinstance(value,str) else value) if value is not None else None
    def log(self,msg):
        self.logs.append(msg)


def news_page(title="假公益標題",date_value="2026-12-31T20:00:00Z"):
    return f'<h1>{title}</h1><meta property="article:published_time" content="{date_value}">'


def test_udn_dedup_and_newest_eight():
    name="願景工程／陽光行動";cfg=n.SOURCES[name];base="https://sdgs.udn.com"
    ids=[2,190,14,31,9,29,30,6,99,100,3]
    pages={cfg["entry"]:"".join(f'<a href="/sdgs/story/123/{i}?from=list">假公益標題</a>' for i in ids),
           cfg["secondary"]:'<a href="/sdgs/story/123/190?from=other#part">重複公益標題</a><a href="/sdgs/story/123/notarticle">假公益導覽</a><a href="/sdgs/issue/123">假公益分類</a>'}
    expected=[base+f"/sdgs/story/123/{i}" for i in sorted(ids,reverse=True)[:8]]
    pages.update({url:news_page() for url in expected})
    probe=FixtureProbe(pages)
    assert n.check_source(name,cfg,probe,TODAY)
    assert [url for url,_ in probe.calls if "/story/" in url]==expected
    assert any("抽樣 8 篇" in line for line in probe.logs)
    assert any("樣本=8" in line and "全部樣本相關=8" in line and "近30天相關=8" in line for line in probe.logs)
    assert all("假公益標題" not in line and "https://" not in line for line in probe.logs)


def test_einfo_newest_article_sitemap_and_id_not_lastmod():
    name="環境資訊中心";cfg=n.SOURCES[name];base="https://e-info.org.tw"
    index=base+"/sitemap.xml";latest=base+"/sitemap-article-12.xml"
    map_urls=[base+"/sitemap-article-2.xml",latest,base+"/sitemap-article-1.xml",base+"/sitemap-taxonomy-99.xml"]
    pages={cfg["entry"]:'<a href="/sitemap.xml">Sitemap</a>',
           index:"<sitemapindex>"+"".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in map_urls)+"</sitemapindex>"}
    ids=[5,22,3,2,68,600,31,90,77,15]
    pages[latest]="<urlset>"+"".join(f"<url><loc>{base}/node/{i}</loc><lastmod>{'2026-12-31' if i<20 else '2010-01-01'}</lastmod></url>" for i in ids)+"</urlset>"
    expected=[base+f"/node/{i}" for i in sorted(ids,reverse=True)[:8]]
    pages.update({url:news_page() for url in expected})
    probe=FixtureProbe(pages)
    assert n.check_source(name,cfg,probe,TODAY)
    assert [url for url,_ in probe.calls if "/sitemap-article" in url]==[latest]
    assert (latest,{"max_bytes":10*1024*1024}) in probe.calls
    assert [url for url,_ in probe.calls if "/node/" in url]==expected
    assert any("抽樣 8 篇" in line for line in probe.logs)
    assert any("樣本=8" in line and "日期可解析=8" in line for line in probe.logs)


def test_seinsights_three_articles_no_publication_date():
    name="社企流";cfg=n.SOURCES[name];base="https://www.seinsights.asia"
    pages={cfg["entry"]:'<h2><a href="/about">假導覽</a></h2>'+''.join(f'<h2><a href="/article/{i}">假公益標題</a></h2>' for i in range(1,6))}
    for i in range(1,6):
        pages[base+f"/article/{i}"]='<h1>假公益文章</h1><p>2026-12-31 內文日期不可當出版日期</p>'
    probe=FixtureProbe(pages)
    assert not n.check_source(name,cfg,probe,TODAY)
    assert [url for url,_ in probe.calls if "/article/" in url]==[base+f"/article/{i}" for i in range(1,4)]
    assert f"{name} 文章頁無出版日期" in probe.logs
    assert any("日期不明=3" in line and "全部樣本相關=3" in line and "近30天相關=0" in line for line in probe.logs)


def test_oversize_distinct_from_parse_error():
    class Response:
        headers={}
        def getcode(self): return 200
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def read(self,size): return b"x"*size
    logs=[]
    probe=n.Probe(opener=lambda *a,**kw:Response(),log=logs.append,sleep=lambda _:None)
    assert probe.get("https://fixture.invalid/a",{"fixture.invalid"},"文章 sitemap",max_bytes=10)==None
    assert "文章 sitemap 檔案過大" in logs
    name="環境資訊中心";cfg=n.SOURCES[name];base="https://e-info.org.tw"
    fixture=FixtureProbe({cfg["entry"]:'<h1>假內容</h1>',base+"/sitemap.xml":"broken xml"})
    assert not n.check_source(name,cfg,fixture,TODAY)
    assert f"{name} sitemap 無法解析" in fixture.logs
    assert not any("broken xml" in line for line in fixture.logs)
