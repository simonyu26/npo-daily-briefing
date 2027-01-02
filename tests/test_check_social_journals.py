import json
from io import BytesIO
from bs4 import BeautifulSoup
from scripts import check_social_journals as s


def soup(html):
    return BeautifulSoup(html,"html.parser")


def test_source_paths_and_no_external_redirect():
    code="TJS"
    start=s.TOAJ+"/journals/"+s.IDS[code]
    hosts={"toaj.stpi.niar.org.tw"}
    period=start+"/issues/1"
    article=period+"/articles/2"
    page=soup(f'<a href="{period}">第 78 期</a><a href="https://evil.invalid/issue">第99期</a>')
    assert s.period_links(page,start,hosts,code,"TOAJ")==[period]
    assert s.article_links(soup(f'<a href="{article}">假名</a>'),period,hosts,code,"TOAJ")==[article]
    assert not s.allowed("https://toaj.stpi.niar.org.tw@evil.invalid/x",hosts)
    assert not s.allowed("http://toaj.stpi.niar.org.tw/x",hosts)
    assert not s.allowed("https://toaj.stpi.niar.org.tw:444/x",hosts)


def test_explicit_public_endpoint_and_json_no_guess():
    code="TWS"; host="toaj.stpi.niar.org.tw"; base=s.TOAJ+"/journals/"+s.IDS[code]
    endpoint=s.TOAJ+"/api/journals/"+s.IDS[code]+"/issues"
    period=base+"/issues/a"
    page=soup(f'<div data-url="{endpoint}"></div><script>somePrivateCall()</script>')
    assert s.public_issue_endpoints(page,base,{host},code)==[endpoint]
    assert s.json_issue_links(json.dumps({"results":[{"url":period}]}),endpoint,{host},code)==[period]
    assert s.public_issue_endpoints(soup('<script>dynamic()</script>'),base,{host},code)==[]


def test_abstract_type_and_license():
    page=soup('<h1>假研究論文</h1><h2>摘要</h2><p>'+("這是一段假資料，用來驗證文章的中文摘要。"*4)+'</p><a href="/fake.pdf">PDF</a>')
    assert s.chinese_abstract(page)
    assert s.article_type(page,True)=="標題規則"
    assert s.article_type(soup("<h1>書評：假資料</h1>"),True)=="排除"
    assert s.article_type(soup("<div>研究論文</div>"),False)==""
    assert not s.chinese_abstract(soup('<div>摘要</div><p>English</p>'))
    assert s.license_status(soup('<p>版權所有</p>'))=="著作權說明待查"
    assert s.pdf_links(page,s.TOAJ,{"toaj.stpi.niar.org.tw"})==[s.TOAJ+"/fake.pdf"]


def test_positive_fixture_and_no_log_payload():
    code="TJS"; base=s.TOAJ+"/journals/"+s.IDS[code]; period=base+"/issues/1"; article=period+"/articles/2"
    data={base:f'<a href="{period}">第78期</a>',period:f'<a href="{article}">PRIVATE TITLE</a>',
        article:'<h1>PRIVATE TITLE</h1><h2>摘要</h2><p>'+("這是一段測試摘要內容，不是真實期刊。" *4)+'</p><a href="/file.pdf">PDF</a>',
        s.TOAJ+"/about":"<p>版權所有</p>"}
    class Fake:
        requests=0
        logs=[]
        def log(self,msg): self.logs.append(msg)
        def get(self,url,hosts,label,**kw): return (url,data[url].encode()) if url in data else None
    probe=Fake()
    result,_=s.inspect(code,"TOAJ",base,probe)
    assert result.passed() and result.qualified==1
    assert all("PRIVATE" not in l and "https://" not in l and "測試摘要" not in l for l in probe.logs)
    data[article]='<h1>假資料</h1><a href="/file.pdf">PDF</a>'
    assert not s.inspect(code,"TOAJ",base,probe)[0].passed()


def test_pdf_requires_both_html_sources(monkeypatch):
    results=[]
    def fake_inspect(code,candidate,start,probe):
        result=s.Result(periods=1,inspected=1,classified=1,pdfs=1,confirmed_without_abstract=1,pdf_url="https://fixture.invalid/f.pdf")
        if code=="TWS" and candidate=="TOAJ":
            result.inspected=0
            result.confirmed_without_abstract=0
        return result,{"fixture.invalid"}
    monkeypatch.setattr(s,"inspect",fake_inspect)
    class Fake:
        requests=0
        def log(self,msg): results.append(msg)
        def get(self,*args,**kwargs): raise AssertionError("PDF not authorized before both HTML inspections")
    assert not s.run(Fake())
    assert any("尚未證實" in l for l in results)


def test_transport_rejects_external_redirect():
    class Response:
        headers={"Location":"https://outside.invalid"}
        def getcode(self): return 302
        def __enter__(self): return self
        def __exit__(self,*a): pass
    calls=[]
    logs=[]
    def opener(request,timeout):
        calls.append(request.full_url)
        return Response()
    assert s.Probe(opener=opener,log=logs.append,sleep=lambda _:None).get(s.TOAJ,{"toaj.stpi.niar.org.tw"},"TJS TOAJ") is None
    assert calls==[s.TOAJ] and logs==["TJS TOAJ HTTP 302"]


def test_pdf_trial_after_both_sampled_html_missing(monkeypatch):
    logs=[]; downloads=[]
    def inspect(code,candidate,start,probe):
        r=s.Result(periods=1,inspected=1,classified=1,pdfs=1,confirmed_without_abstract=1,pdf_url="https://fixture.invalid/f.pdf")
        if code!="TWS":
            r.abstracts=1
            r.qualified=1
        return r,{"fixture.invalid"}
    monkeypatch.setattr(s,"inspect",inspect)
    monkeypatch.setattr(s,"pdf_trial",lambda payload:"抽得出" if payload==b"%PDF-fake" else "抽不出")
    class Fake:
        requests=0
        def log(self,msg): logs.append(msg)
        def get(self,url,hosts,label,**kw):
            downloads.append((url,kw))
            return url,b"%PDF-fake"
    assert s.run(Fake())
    assert len(downloads)==1 and downloads[0][1]=={"pdf":True}
    assert "TWS PDF 摘要：抽得出" in logs


def test_tws_real_article_route_category_and_chinese_abstract():
    base=s.OFFICIAL["TWS"]
    host={"www.ios.sinica.edu.tw"}
    href="/twSociologySingle.php?id=123&listId=45"
    article="https://www.ios.sinica.edu.tw"+href
    page=soup('<a href="/twSociologyAll.php">期刊</a><a href="/twSociology.php">全部</a>'
              '<a href="/twSociologyIntro.php">簡介</a><a href="/twSociologyBefore.php">舊刊</a>'
              '<a href="https://[bad">不合法</a><a href="/twSociologySingle.php?id=1">缺期次</a>'
              '<h3>研究論文</h3><a href="'+href+'">假文章標題</a>')
    assert s.article_links(page,base,host,"TWS","官網")==[article]
    assert s.period_category(page,base,article)=="分類"
    page=soup('<h1>台灣社會學</h1><h2>假文章標題</h2><div>中文摘要</div><p>'
              +("這是一段測試中文摘要，不是真實期刊內容。"*4)+'</p>'
              '<a href="/fake.pdf" title="研究論文">PDF</a>')
    assert s.chinese_abstract(page)
    assert s.article_type(page,True,"假文章標題")=="分類"
    assert not s.article_title(soup('<h1>台灣社會學</h1><p>期刊列表</p>'),"假文章標題")


def test_tws_period_listing_never_counts_as_article():
    base=s.OFFICIAL["TWS"]; period="https://www.ios.sinica.edu.tw/twSociology.php?id=1"
    data={base:f'<a href="{period}">第 45 期</a>',
          period:'<h2>研究論文</h2><a href="/test.pdf" title="研究論文">PDF</a>'}
    class Fake:
        requests=0
        log=lambda self,msg: None
        def get(self,url,*args,**kwargs):
            return (url,data[url].encode()) if url in data else None
    result,_=s.inspect("TWS","官網",base,Fake())
    assert result.periods and not result.inspected and not result.confirmed_without_abstract and not result.pdf_url


def test_bad_link_and_pdf_button_and_no_pdf():
    base=s.TOAJ+"/journals/"+s.IDS["TWS"]
    period=base+"/issues/a"
    art1=period+"/articles/1";art2=period+"/articles/2"
    contents={base:f'<a href="https://[bad">壞</a><a href="{period}">第 1 期</a>',
              period:f'<a href="{art1}">假標題甲</a><a href="{art2}">假標題乙</a>',
              art1:'<h1>假標題甲</h1><h2>中文摘要</h2><p>'+("假摘要測試用內容。"*10)+'</p><button>下載全文 PDF</button>',
              art2:'<h1>假標題乙</h1><h2>中文摘要</h2><p>'+("假摘要測試用內容。"*10)+'</p><meta name="citation_pdf_url" content="https://[bad">'}
    class Fake:
        requests=0
        logs=[]
        def log(self,msg): self.logs.append(msg)
        def get(self,url,*args,**kwargs):
            return (url,contents[url].encode()) if url in contents else None
    f=Fake();r,_=s.inspect("TWS","TOAJ",base,f)
    assert r.abstracts==2 and r.pdf_buttons==1 and r.no_pdf==1 and r.pdfs==0
    assert any("有按鈕、沒有公開連結=1" in line and "沒有 PDF=1" in line for line in f.logs)
    assert "bad" not in "\n".join(f.logs)


def test_failed_source_does_not_leak_or_interrupt(monkeypatch):
    logs=[];calls=[]
    def fake(code,candidate,start,probe):
        calls.append((code,candidate))
        if code=="TWS" and candidate=="TOAJ":
            raise ValueError("secret.hostname.invalid")
        return s.Result(periods=1,qualified=int(code!="TWS")),set()
    monkeypatch.setattr(s,"inspect",fake)
    class Fake:
        log=logs.append
    assert not s.run(Fake())
    assert len(calls)==6 and "TWS TOAJ 實測失敗" in logs
    assert logs[-1]=="實測完成，1 本未通過"
    assert not any("secret.hostname.invalid" in line for line in logs)


def test_tws_inspect_checks_article_not_navigation():
    base=s.OFFICIAL["TWS"];host="https://www.ios.sinica.edu.tw"
    period=host+"/twSociology.php?id=45"
    article=host+"/twSociologySingle.php?id=1&listId=45"
    documents={base:f'<a href="{period}">第 45 期</a>',
        period:'<a href="/twSociologyAll.php">導覽</a><a href="/twSociologyIntro.php">簡介</a>'
          '<a href="/twSociologyBefore.php">舊刊</a><a href="https://[bad">壞連結</a>'
          f'<h3>研究論文</h3><a href="{article}">假標題</a>',
        article:'<h1>台灣社會學</h1><h2>假標題</h2><p>中文摘要</p><p>'
          +("這是虛構假資料，不是真實期刊。"*5)+'</p><a href="/fake.pdf">PDF</a>'}
    # 摘要標籤在部分來源為 div，使用相同結構模擬。
    documents[article]=documents[article].replace("<p>中文摘要</p>","<div>中文摘要</div>")
    class Fake:
        requests=0
        calls=[]
        logs=[]
        def log(self,msg): self.logs.append(msg)
        def get(self,url,*args,**kwargs):
            self.calls.append(url)
            return (url,documents[url].encode()) if url in documents else None
    probe=Fake()
    result,_=s.inspect("TWS","官網",base,probe)
    assert result.passed() and result.inspected==result.abstracts==result.qualified==1
    assert not result.confirmed_without_abstract
    assert probe.calls==[base,period,article]
    assert all("假標題" not in line and "https://" not in line for line in probe.logs)
