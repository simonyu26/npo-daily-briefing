"""規格 26 B：僅匿名期刊／假 HTTP、Zotero 與暫存筆記庫。"""
import copy
import datetime as dt
import json
from pathlib import Path
import shutil

import pytest

from scripts import archive_item as a, zotero_pdf as p
from test_archive import setup, body, git, FakeZotero
from test_archive_batch import batch_issue, run, pushes
from test_archive_pdf import API, HTTP, Response, attach, FIX as PDF_FIX

FIX = Path(__file__).parent / "fixtures/archive/cdj"
DAY = "2025-03-31"
TODAY = "2026-12-30"
CODE = "CDJ-189-1"


@pytest.fixture
def cdj_root(tmp_path):
    root = tmp_path / "source"
    install(root)
    return root


def install(root):
    period = root / "data/journals/cdj"
    period.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "189.json", period / "189.json")
    config = root / "config"
    config.mkdir(exist_ok=True)
    shutil.copy(FIX / "config.json", config / "cdj_exclusions.json")
    return period / "189.json"


def update(path, fn):
    data=json.loads(path.read_text())
    fn(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def request(code=CODE, date=DAY, target="both"):
    return f"典藏 {date} {code}", body(date, code, target)


@pytest.mark.parametrize("code",["CDJ-1-1","CDJ-9999-999", CODE, "FOC-1", "REF-1A"])
def test_strict_code_both_parsers(code):
    title, block=request(code)
    assert a.parse_request(title,block)==a.parse_batch_block(block)==(DAY, code, "both", [])


@pytest.mark.parametrize("code",["CDJ-0-1","CDJ-01-1","CDJ-189-0","CDJ-189-01","CDJ-10000-1","CDJ-189-1000",
                                    "CDJ-1","CDJ-189-1A","CDJ-../1-1","CDJ-189-1/","cdj-189-1"])
def test_bad_codes_both_parsers(code):
    title, block=request(code)
    for parse in (lambda:a.parse_request(title,block),lambda:a.parse_batch_block(block)):
        with pytest.raises(a.ArchiveError,match="格式不符"):
            parse()


def test_load_and_bibliography(cdj_root):
    item, main=a.load_item(cdj_root,DAY,CODE)
    assert not main and item["pubDate"]=="2025-03-25" and a.publication_date(item)=="2025-03"
    assert item["tags"]==["社區發展季刊","假社區發展"]
    no, main=a.load_item(cdj_root,DAY,"CDJ-189-2")
    assert not main and no["authors"]==no["abstractZh"]=="" and no["pubDate"]==DAY
    text=a.markdown(no,main,TODAY,None)
    fields=a.frontmatter(text)
    assert fields["authors"]=="" and fields["source_checked"]=="只有書目" and "Editorial" not in text
    assert text.count("（由 Simon 填寫）")==3


@pytest.mark.parametrize("mutation",["date","issue","duplicate","missing","withdrawn","invalid_config","wrong_month"])
def test_invalid_or_missing_data_fails_before_services(cdj_root,mutation):
    path=cdj_root/"data/journals/cdj/189.json"
    date=DAY
    if mutation=="date":
        date="2025-03-25"
    elif mutation=="issue":
        update(path,lambda d:d.update(issueNumber=190))
    elif mutation=="duplicate":
        update(path,lambda d:d["articles"].append(copy.deepcopy(d["articles"][0])))
    elif mutation=="missing":
        path.unlink()
    elif mutation=="withdrawn":
        update(path,lambda d:d["articles"].pop(0))
    elif mutation=="invalid_config":
        (cdj_root/"config/cdj_exclusions.json").write_text("{}")
    elif mutation=="wrong_month":
        update(path,lambda d:d.update(publicationMonth="2025-04"))
    title,block=request(date=date)
    def never(): pytest.fail("不得呼叫任何典藏服務")
    with pytest.raises(a.ArchiveError):
        a.archive(title,block,cdj_root,[],never,never)


@pytest.mark.parametrize("change",[
    {"issues":[189]},
    {"articles":[{"issueNumber":189,"gno":10001}]},
    {"articles":[{"issueNumber":189,"gno":9999}],"aliases":[{"issueNumber":189,"fromGno":9999,"toGno":10001}]},
])
def test_exclusions_before_services_and_stale_period(cdj_root, change):
    update(cdj_root/"config/cdj_exclusions.json",lambda d:d.update(change))
    def never(): pytest.fail("排除不得呼叫服務")
    title,block=request()
    assert a.archive(title,block,cdj_root,[],never,never)=="已排除，未處理"
    msg=a.archive_batch([block],cdj_root,[],never,never,100,lambda:0)
    assert msg.endswith("共 1 則：成功 0、略過 1、失敗 0")


def test_taipei_midnight_and_note_fields(cdj_root):
    assert a.taipei_today(dt.datetime(2026,12,29,15,59,tzinfo=dt.timezone.utc))=="2026-12-29"
    assert a.taipei_today(dt.datetime(2026,12,29,16,0,tzinfo=dt.timezone.utc))==TODAY
    item,main=a.load_item(cdj_root,DAY,CODE)
    text=a.markdown(item,main,TODAY,"FAKEKEY",True)
    fields=a.frontmatter(text)
    assert fields=={"type":"npo-daily-briefing","title":item["titleZh"],"original_title":item["titleZh"],
                    "code":CODE,"authors":item["authors"],"publisher":"社區發展季刊","date":TODAY,
                    "url":item["url"],"doi":"","year":2025,"issue":189,"zotero_key":"FAKEKEY",
                    "zotero_pdf":True,"published":"2025-03","source_checked":"只讀到摘要，全文未讀",
                    "tags":item["tags"],"status":"inbox"}
    assert "> 假摘要第一段。\n> 假摘要第二段。" in text
    assert "社區發展季刊第 189 期，衛生福利部社會及家庭署" in text
    assert text.count("（由 Simon 填寫）")==3
    assert "strategy" not in text and "innovation" not in text
    long={**item,"titleZh":"測試：<|[]>"+"甲"*70}
    name=a.filename(TODAY,long)
    assert len(name.encode("utf-8"))<=220 and len(name.removesuffix(".md").split("_",2)[2])<=60
    assert all(c not in name for c in ":<>|[]") and name.startswith(f"{TODAY}_{CODE}_")
    assert "資源配置" in a.filename(TODAY,item)


def test_only_cdj_rolling_pr_and_repeat(setup,monkeypatch):
    s=setup
    install(s.data.parent)
    monkeypatch.setattr(a,"taipei_today",lambda:TODAY)
    text=s.archive(DAY,CODE)
    assert text.startswith("已加入 PR #1；Zotero 已建立（PDF：")
    assert s.api.pr["title"]==f"晨報典藏（{TODAY}起）"
    paths=git(s.worker,"diff","--name-only","origin/main...HEAD").splitlines()
    assert len(paths)==2
    note=next(s.worker/p for p in paths if CODE in p)
    assert note.name.startswith(f"{TODAY}_{CODE}_") and a.frontmatter(note.read_text())["published"]=="2025-03"
    assert s.archive(DAY,CODE)=="已典藏過，未重複加入"
    assert s.zotero.created==1 and s.api.prs==[1]
    text=s.archive(DAY,"CDJ-189-2")
    assert "已加入 PR #1" in text and s.api.prs==[1]
    assert len(git(s.worker,"diff","--name-only","origin/main...HEAD").splitlines())==3


def test_mixed_batch_once_date_and_only_zotero(setup,monkeypatch):
    s=setup
    install(s.data.parent)
    days=iter([TODAY])  # More than one clock read would fail the test.
    monkeypatch.setattr(a,"taipei_today",lambda:next(days))
    msg=run(s,monkeypatch,batch_issue(body(),body(DAY,CODE)+"\ntags: custom-tag",body(DAY,"CDJ-189-2"),body(code="REF-1A",target="zotero")))
    assert msg.endswith("共 4 則：成功 4、略過 0、失敗 0")
    paths=git(s.worker,"diff","--name-only","origin/main...HEAD").splitlines()
    names=[Path(path).name for path in paths]
    assert sum(name.startswith(f"{TODAY}_CDJ-") for name in names)==2
    assert sum(name.startswith("2026-12-10_FOC-") for name in names)==1
    assert len(pushes(s))==1 and s.zotero.created==4
    assert "https://" not in msg and "虛構研究" not in msg and "custom-tag" not in msg
    monkeypatch.setattr(a,"taipei_today",lambda:TODAY)
    assert s.archive(DAY,"CDJ-189-3","zotero").startswith("Zotero 已建立")
    assert s.zotero.created==5 and len(pushes(s))==1


def test_alias_dedup_existing_note_and_zotero(cdj_root):
    update(cdj_root/"config/cdj_exclusions.json",lambda d:d.update(aliases=[
        {"issueNumber":189,"fromGno":9999,"toGno":10001}]))
    item,_=a.load_item(cdj_root,DAY,CODE)
    old="https://cdj.sfaa.gov.tw/Journal/Content?gno=9999"
    assert a.same_item(item,{"url":old})
    assert a.same_item(item,{"url":"https://example.invalid","code":CODE})
    assert not a.same_item(item,{"url":"https://example.invalid","code":"CDJ-190-1"})
    calls=[]
    z=a.Zotero("fake","0")
    def api(method,path,*args):
        calls.append(path)
        return ([{"key":"OLDKEY","data":{"url":old}}] if "9999" in path else []),{}
    z.api.request=api
    assert z.find(item)=="OLDKEY" and len(calls)==2


@pytest.mark.parametrize("code", [CODE, "CDJ-189-2"])
def test_zotero_metadata(cdj_root,code):
    item,main=a.load_item(cdj_root,DAY,code)
    calls=[]
    z=a.Zotero("fake","0")
    def api(method,path,values,headers):
        calls.append(values[0])
        return {"successful":{"0":{"key":"FAKEKEY"}}},{}
    z.api.request=api
    assert z.create(item,main)=="FAKEKEY"
    value=calls[0]
    assert value["itemType"]=="journalArticle" and value["publicationTitle"]=="社區發展季刊"
    assert value["issue"]=="189" and value["DOI"]==""
    assert value["date"]==("2025-03-25" if code==CODE else DAY)
    assert [x["name"] for x in value["creators"]]==(["假作者甲","假作者乙"] if code==CODE else [])


@pytest.mark.parametrize("mode,expected",[
    ("success",(True,"已附上")),("absent",(False,"無開放 PDF")),
    ("host",(False,"轉址不安全")),("redirect",(False,"轉址不安全")),
    ("path",(False,"轉址不安全")),("port",(False,"轉址不安全")),
    ("auth",(False,"轉址不安全")),("invalid",(False,"下載被拒（非 PDF）")),
    ("timeout",(False,"下載逾時")),("upload",(False,"Zotero 空間不足"))
])
def test_direct_pdf_no_openalex(cdj_root,mode,expected):
    item,_=a.load_item(cdj_root,DAY,CODE)
    url=item["pdfUrl"]
    downloads={}
    if mode=="absent":
        item["pdfUrl"]=""
    elif mode=="host":
        item["pdfUrl"]="https://outside.invalid/Journal/FileLoad?no=20001"
    elif mode=="redirect":
        downloads[url]=Response(status=302,headers={"Location":"https://outside.invalid/Journal/FileLoad?no=20001"})
    elif mode=="path":
        item["pdfUrl"]="https://cdj.sfaa.gov.tw/Journal/Content?gno=20001"
    elif mode=="port":
        item["pdfUrl"]=url.replace(".gov.tw/",".gov.tw:443/")
    elif mode=="auth":
        item["pdfUrl"]=url.replace("https://","https://fake@")
    elif mode=="invalid":
        downloads[url]=Response(b"not PDF")
    elif mode=="timeout":
        downloads[url]=TimeoutError("fake")
    api,http,clean=API(),HTTP(downloads=downloads,b=413 if mode=="upload" else 200),HTTP()
    assert attach(api,http,clean,item=item)==expected
    assert all("openalex" not in row[1] and "outside.invalid" not in row[1] for row in http.log)
    if mode=="success":
        assert http.log[0][1]==url
        assert api.log[1][2][0]["filename"].startswith("假作者甲2025_")
        assert len(clean.log)==1


def test_cdj_pdf_already_present_or_safe_redirect(cdj_root):
    item,_=a.load_item(cdj_root,DAY,CODE)
    url=item["pdfUrl"]
    # Same host and allowed FileLoad path; the next location is checked again.
    second=url.replace("20001","20011")
    api,http=API(),HTTP(downloads={url:Response(status=302,headers={"Location":"/Journal/FileLoad?no=20011"})})
    assert attach(api,http,HTTP(),item=item)==(True,"已附上")
    assert [row[1] for row in http.log if row[0]=="GET"]==[url,second]
    # Confirming an already uploaded PDF does not initiate a download.
    existing={"data":{"itemType":"attachment","linkMode":"imported_file","contentType":"application/pdf","md5":"a"*32}}
    http=HTTP()
    assert attach(API(children=[existing]),http,HTTP(),item=item)==(True,"已有 PDF")
    assert not http.log


def test_cdj_pdf_limit_and_no_disk(cdj_root,monkeypatch):
    item,_=a.load_item(cdj_root,DAY,CODE)
    monkeypatch.setattr(p,"LIMIT",20)
    http=HTTP(downloads={item["pdfUrl"]:Response(b"%PDF-"+b"x"*20)})
    assert attach(API(),http,HTTP(),item=item)==(False,"檔案過大")
    assert not list(cdj_root.rglob("*.pdf"))
