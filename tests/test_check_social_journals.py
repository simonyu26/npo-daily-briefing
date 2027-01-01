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
        result=s.Result(periods=1,inspected=1,classified=1,pdfs=1,pdf_url="https://fixture.invalid/f.pdf")
        if code=="TWS" and candidate=="TOAJ":
            result.inspected=0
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
        r=s.Result(periods=1,inspected=1,classified=1,pdfs=1,pdf_url="https://fixture.invalid/f.pdf")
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
