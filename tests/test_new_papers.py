"""Offline fake OA/Crossref data, generation, gate and archive contract."""
import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import generate_cloud_briefing as g
from scripts import new_papers as p, archive_item as archive
from scripts.public_archive_data import archive_report
from validate_report_grounding import validate_report, main as verify
from test_region_backfill import pipeline, DAY
from test_archive import FakeZotero
from test_grounding import render

TEXT = ("This fictional investigation studies the ways that community organizations cooperate and develop practical approaches to public service. "
        "The research compares several forms of accountability and describes how participants build effective partnerships with local residents. "
        "The authors report that 12 organizations participated and 25% used a formal approach.")
DATE = "2026-12-22"
JOURNALS = {j["id"]: j for j in p.CONFIG["journals"]}


def work(label, journal="voluntas", when="2026-12-20", abstract=TEXT, **kw):
    index = {}
    for i, word in enumerate(abstract.split()):
        index.setdefault(word, []).append(i)
    return {"title": "Fictional study " + label, "doi": "https://doi.org/10.5555/" + label,
            "type": "article", "publication_date": when,
            "primary_location": {"source": {"id": "https://openalex.org/" + JOURNALS[journal]["sourceId"]}},
            "authorships": [{"author": {"display_name": f"Fake Author {i}"}} for i in range(4)],
            "abstract_inverted_index": index, **kw}


def select(works, *, blocked=(), cr=None, missing=False):
    calls, logs = [], []
    def oa(url):
        calls.append(url)
        filters = parse_qs(urlparse(url).query)["filter"][0]
        if missing:
            return None
        return {"results": [w for w in works if w["primary_location"]["source"]["id"].split("/")[-1] in filters], "meta": {}}
    result = p.fetch_candidates(DATE, blocked, get_oa=oa, get_cr=lambda doi: (cr or {}).get(doi),
        reconstruct=g._openalex_abstract_source, log=logs.append)
    return result, calls, logs


def model(code, **kw):
    return {"code": code, "titleZh": "假研究", "summaryZh": "研究比較社區組織，涵蓋12個組織，25%採取正式做法。",
            "tags": ["strategy", "governance"], "point": "台灣組織可參考。", **kw}


def test_source_query_and_ranking():
    works = [work("a", abstract=TEXT+" Board leadership transparency matter."),
             work("b", when="2026-12-21", abstract=TEXT+" Board leadership matter."),
             work("c", "vsr", abstract=TEXT),
             work("d", "par", abstract=TEXT+" A nonprofit board uses transparency for accountability.")]
    selected, calls, logs = select(works)
    assert len(calls) == 2 and all("from_publication_date%3A2026-11-22" in c for c in calls)
    assert [v["doi"] for v in selected] == ["10.5555/a","10.5555/d"]
    assert selected[0]["authors"] == "Fake Author 0, Fake Author 1, Fake Author 2 等"
    assert not any("Fictional" in x or "10.5555" in x for x in logs)
    assert len(select(works[:2])[0]) == 2
    assert [v["group"] for v in select([works[2]])[0]] == ["A2"]
    assert select([])[0] == []


@pytest.mark.parametrize("row", [
    work("old", when="2026-11-21"),work("future", when="2026-12-23"),work("partial", when="2026-12"),
    work("nodate", when=""),work("badtype", type="review"),work("editorial", title="Editorial: Fictional"),
    work("book", title="Fictional title, 2026, 200 pages"),work("short", abstract="Short abstract."),
    work("nonenglish", abstract="這是沒有英文摘要的測試資料。"),
    work("empty", abstract=""),work("no-doi", doi=""),work("fake-month-start", when="2026-12-01"),
    work("b-unrelated", "par"),
])
def test_exclusions(row):
    assert select([row])[0] == []


def test_crossref_and_duplicate():
    row=work("cr", when="2026-12-01", abstract="")
    data={"10.5555/cr":{"published-online":{"date-parts":[[2026,12,1]]},"abstract":"<jats:p>"+TEXT+"</jats:p>"}}
    assert len(select([row], cr=data)[0]) == 1
    data["10.5555/cr"]["published-online"]={"date-parts":[[2026,12]]}
    assert select([row], cr=data)[0] == []
    assert select([work("dupe")], blocked=[{"title_orig":"FICTIONAL study, DUPE!"}])[0] == []
    assert select([work("dupe")], blocked=[{"doi":"https://doi.org/10.5555/dupe"}])[0] == []
    assert select([work("a")], missing=True)[0] == []


def test_keywords_whole_word_plural():
    assert p.word_match("charities and non-profit NGOs", "charity")
    assert p.word_match("charities and non-profit NGOs", "non-profit")
    assert p.word_match("charities and non-profit NGOs", "NGO")
    assert not p.word_match("we maintain taxonomy and grants", "ai")
    assert not p.word_match("we maintain taxonomy and grants", "tax")
    assert p.word_match("we maintain taxonomy and grants", "grant")


def test_model_validation():
    selected, *_ = select([work("a"),work("b")])
    assert p.model_papers([model("PAP-1"), model("PAP-3")],selected,print)==[]
    assert p.model_papers([model("PAP-1"), model("PAP-1")],selected,print)==[]
    assert p.model_papers([model("PAP-1", summaryZh="虛構 12%")],selected,print)==[]
    assert p.model_papers([model("PAP-1", summaryZh=""),model("PAP-2")],selected,print)[0]["code"]=="PAP-2"
    result=p.model_papers([model("PAP-1",authors="fake",doi="10.1234/fake",group="B")],selected,print)[0]
    assert result["doi"]==selected[0]["doi"] and result["group"]=="A" and result["authors"]==selected[0]["authors"]


def test_gate_public_archive(tmp_path):
    fixture=Path(__file__).parent/"fixtures"
    report, history, library=[json.loads((fixture/f).read_text()) for f in ("report.json","history.json","library.json")]
    selected, *_=select([work("a"),work("b")])
    papers=p.model_papers([model("PAP-1"),model("PAP-2")],selected,print)
    report["papers"]=papers
    history.append({"date_reported":"2025-01-01","doi":papers[0]["doi"]})
    checked=validate_report(report,history,library)
    assert checked["papers"]==papers[1:]
    artifact=render(tmp_path,checked,history,library)
    evidence=next((tmp_path/".grounding").glob("*.json"))
    assert verify(["--evidence",str(evidence),str(artifact)])==0
    artifact.write_text(artifact.read_text().replace('const PAPERS = [','const PAPERS = [{}',1))
    assert verify(["--evidence",str(evidence),str(artifact)])==1
    (tmp_path/"data").mkdir()
    (tmp_path/"data"/(checked["date"]+".json")).write_text(json.dumps(archive_report(checked)))
    item,main=archive.load_item(tmp_path,checked["date"],"PAP-2")
    assert not main and item["summaryZh"]==papers[1]["summaryZh"] and item["group"]=="A"
    z=FakeZotero()
    key,pdf,ok,_=archive.archive_zotero(item,main,[],[],lambda:z)
    assert ok and key and z.items[0]["doi"]==item["doi"]
    md=archive.markdown(item,main,checked["date"],key,pdf)
    assert item["summaryZh"] in md and "對台灣的意義："+item["point"] in md


@pytest.mark.parametrize("num,invalid", [(0,False),(1,False),(2,False),(2,True)])
def test_pipeline(pipeline, monkeypatch, num, invalid):
    works=[work("a"),work("b","vsr")][:num]
    def fake_oa(url, **kwargs):
        filters=parse_qs(urlparse(url).query)["filter"][0]
        return {"results":[w for w in works if w["primary_location"]["source"]["id"].split("/")[-1] in filters],"meta":{}}
    monkeypatch.setattr(g.openalex_client,"get",fake_oa)
    pipeline.fixture["model_report"]["papers"]=[model(f"PAP-{i+1}") for i in range(num)]
    if invalid:
        pipeline.fixture["model_report"]["papers"][0]["summaryZh"]="不存在的 999"
    g.main()
    evidence_path=pipeline.root/".grounding"/f"{DAY}.json"
    evidence=json.loads(evidence_path.read_text())
    papers=evidence["report"]["papers"]
    assert len(pipeline.calls)==2 and len(papers)==num-int(invalid)
    history=json.loads((pipeline.root/"reported_history.json").read_text())
    assert {r["doi"] for r in history if r.get("kind")=="paper"}=={r["doi"] for r in papers}
    public=json.loads((pipeline.root/"data"/f"{DAY}.json").read_text())
    assert len(public["papers"])==len(papers)
    assert verify(["--evidence",str(evidence_path),str(pipeline.root/"index.html")])==0


def test_missing_key_and_429_do_not_leak(monkeypatch):
    from scripts.openalex_client import OpenAlexClient
    requests, logs = [], []
    client=OpenAlexClient()
    def transport(url,*args):
        requests.append(url)
        return 429, {}, b"daily quota"
    def oa(url):
        return client.get(url,request=transport,log=logs.append)
    def run():
        return p.fetch_candidates(DATE, [], get_oa=oa, get_cr=lambda _:None,
                reconstruct=g._openalex_abstract_source, log=logs.append)
    monkeypatch.delenv("OPENALEX_API_KEY",raising=False)
    assert run()==[] and requests==[]
    monkeypatch.setenv("OPENALEX_API_KEY","fixture-secret")
    assert run()==[] and len(requests)==1
    assert not any("fixture-secret" in row or "https://" in row for row in logs)
