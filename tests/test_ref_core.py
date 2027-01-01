"""規格 23 PR②；metadata 全部來自離線假資料，非 API 實測。"""
import copy
import json
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import generate_cloud_briefing as g
from scripts import paper_sources as p
from scripts.openalex_client import OpenAlexClient
from scripts import zotero_pdf

FIX = json.loads((Path(__file__).parent / "fixtures/ref_core/responses.json").read_text())
YEAR = 2026


class Clock:
    def __init__(self):
        self.now = 0
    def __call__(self):
        return self.now
    def sleep(self, seconds):
        self.now += seconds


def test_config_groups_issn_and_b_keywords():
    assert Counter(x["group"] for x in p.CONFIG["journals"]) == {"A": 7, "A2": 5, "B": 3}
    assert len(set(p.CORE_ISSNS)) == len(p.CORE_ISSNS)
    assert p.normalize_issn("09578765") == "0957-8765"
    with pytest.raises(ValueError):
        p.normalize_issn("0957-8766")
    assert p.core_group({"issns":["20408064"]}) == "A2"
    assert p.core_group({"journal":"Nonprofit Management and Leadership"}) == "A"
    assert p.core_group({"journal":"American Review of Public Administration"}) == "B"
    assert p.core_group({"journal":"Voluntas","issns":["0275-0740"]}) == "B"
    for term in p.CONFIG["bKeywords"]:
        assert p.b_keyword_match({"titleOrig":term.upper()})
    assert p.b_keyword_match({"abstract":"A PUBLIC‐PRIVATE partnership"})
    assert p.b_keyword_match({"titleOrig":"co production"})
    assert not p.b_keyword_match({"titleOrig":"mango and NGOish","journal":"nonprofit"})
    assert len(p.CONFIG["weekdayKeywords"]) == 7


@pytest.mark.parametrize("kind,key", [("openalex","oa"), ("crossref","cr"), ("semantic","s2")])
def test_queries_filter_year_and_check_metadata(monkeypatch, kind, key):
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        return copy.deepcopy(FIX[kind])
    def http(url, **kwargs):
        return 200, "application/json", url, json.dumps(get(url)).encode()
    monkeypatch.setattr(g.openalex_client, "get", get)
    monkeypatch.setattr(g, "_http_get_bytes", http)
    fn = {"openalex":g.query_openalex_papers, "crossref":g.query_crossref_papers,
          "semantic":g.query_semantic_scholar_papers}[kind]
    kwargs = {"core_only":True} if kind != "semantic" else {}
    refs = fn("Fixture nonprofit governance", set(), set(), target_year=YEAR, **kwargs)
    params = parse_qs(urlsplit(calls[0]).query)
    if kind == "openalex":
        assert "from_publication_date:2021-01-01" in params["filter"][0]
        assert "primary_location.source.issn:" in params["filter"][0]
    elif kind == "crossref":
        assert "from-pub-date:2021-01-01" in params["filter"][0]
        assert "issn:2040-8064" in params["filter"][0]
    else:
        assert params["year"] == ["2021-"]
    assert refs[1]["year"] is None  # not filled with current year or deposit creation year
    assert p.eligible_reference(refs[0], YEAR)
    assert not any(p.eligible_reference(ref, YEAR) for ref in refs[1:])


@pytest.fixture
def selection(monkeypatch):
    monkeypatch.setattr(g, "enrich_ref_abstract", g._normalize_ref_item)
    monkeypatch.setattr(g, "_compute_academic_scores", lambda item,*a,**kw: (100,100))
    for name in ("query_openalex_papers","query_crossref_papers","query_semantic_scholar_papers"):
        monkeypatch.setattr(g, name, lambda *a,**kw: [])


def test_core_then_broad_with_dedup_and_actual_shortfall(selection, monkeypatch, tmp_path):
    calls = []
    def search(*a, **kw):
        calls.append(kw.get("core_only",False))
        return [*FIX["excluded"], FIX["core"]] if kw.get("core_only",False) else [FIX["one"]]
    monkeypatch.setattr(g,"query_openalex_papers",search)
    two,_,_ = g.fetch_academic_references_pair({"title":"Fixture"}, "intl", [], tmp_path, target_year=YEAR)
    assert [r["doi"] for r in two] == [FIX["core"]["doi"], FIX["one"]["doi"]]
    assert calls == [True,True,False]
    one,_,_ = g.fetch_academic_references_pair({"title":"Fixture"}, "intl", [FIX["core"]], tmp_path, target_year=YEAR)
    assert [r["doi"] for r in one] == [FIX["one"]["doi"]]
    none,_,_ = g.fetch_academic_references_pair({"title":"Fixture"}, "intl", [FIX["core"],FIX["one"]], tmp_path, target_year=YEAR)
    assert none == []


def test_library_filters_year_publisher_and_no_domain_gate(selection,tmp_path):
    manual = {**FIX["core"],"titleOrig":"Fixture verified topic","abstract":""}
    (tmp_path/"verified_refs_library.json").write_text(json.dumps([*FIX["excluded"], manual]))
    assert not g._is_nonprofit_reference(manual)
    assert g.fetch_academic_reference("Fixture","intl",[],tmp_path,target_year=YEAR)["doi"] == manual["doi"]
    assert g.fetch_academic_references_pair({"title":"Fixture"},"intl",[manual],tmp_path,target_year=YEAR)[0] == []


def test_core_not_selected_without_topic_match(selection,monkeypatch,tmp_path):
    monkeypatch.setattr(g,"_compute_academic_scores",lambda item,*a,**kw: (100,0) if item==FIX["core"] else (100,100))
    monkeypatch.setattr(g,"query_openalex_papers",lambda *a,**kw:[FIX["core"]] if kw.get("core_only",False) else [FIX["one"]])
    assert g.fetch_academic_reference("Fixture","intl",[],tmp_path,target_year=YEAR)["doi"] == FIX["one"]["doi"]


def test_openalex_key_cache_throttle_and_retry(monkeypatch, capsys):
    monkeypatch.setenv("OPENALEX_API_KEY","fixture-private-marker")
    clock=Clock()
    client=OpenAlexClient(clock,clock.sleep,jitter=lambda:0)
    calls=[]
    responses=iter([(429,{"Retry-After":"2"},b"rate limit"),(200,{},b'{"results":[]}'),(200,{},b'{"results":[]}')])
    def request(url,headers,timeout):
        assert parse_qs(urlsplit(url).query)["api_key"] == ["fixture-private-marker"]
        calls.append(clock())
        return next(responses)
    base="https://api.openalex.org/works"
    assert client.get(base,request=request,log=print)=={"results":[]}
    assert client.get(base,request=request,log=print)=={"results":[]}
    assert client.get(base+"?per-page=2",request=request,log=print)=={"results":[]}
    assert calls==[0,2,2.75]
    log=capsys.readouterr().out
    assert "HTTP 429" in log and "HTTP 200" in log
    assert "fixture-private-marker" not in log and "https://" not in log


@pytest.mark.parametrize("responses", [
    [(429,{"Retry-After":"16"},b"rate limit")],
    [(429,{"Retry-After":"1"},b"daily limit")],
    [(429,{"Retry-After":"1"},b"rate limit"),(429,{},b"rate limit")],
])
def test_openalex_disables_for_run(monkeypatch,responses):
    monkeypatch.setenv("OPENALEX_API_KEY","fixture-key")
    clock=Clock()
    client=OpenAlexClient(clock,clock.sleep,jitter=lambda:0)
    values=iter(responses)
    def request(*args):return next(values)
    assert client.get("https://api.openalex.org/works",request=request) is None
    assert client.disabled
    assert client.get("https://api.openalex.org/works/fixture",request=lambda *a:pytest.fail("disabled")) is None


def test_openalex_no_key_or_short_budget_no_request(monkeypatch):
    clock=Clock()
    client=OpenAlexClient(clock,clock.sleep)
    monkeypatch.delenv("OPENALEX_API_KEY",raising=False)
    assert client.get("https://api.openalex.org/works",request=lambda *a:pytest.fail("no key")) is None
    monkeypatch.setenv("OPENALEX_API_KEY","fixture-key")
    assert client.get("https://api.openalex.org/works",request=lambda *a:pytest.fail("deadline"),budget=lambda n:0) is None
    assert client.get("https://other.invalid/works",request=lambda *a:pytest.fail("unexpected host")) is None
    assert clock()==0


def test_oa_secret_is_in_both_workflows_only():
    base=Path(__file__).resolve().parents[1]
    for name in ["daily_briefing.yml","archive_item.yml"]:
        assert "OPENALEX_API_KEY: ${{ secrets.OPENALEX_API_KEY }}" in (base/".github/workflows"/name).read_text()
    assert "STATIC_BACKUPS" not in (base/"generate_cloud_briefing.py").read_text()


def test_openalex_short_http_date_retry_and_failed_cache(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY","fixture-key")
    clock=Clock()
    client=OpenAlexClient(clock,clock.sleep,jitter=lambda:0,walltime=lambda:0)
    responses=iter([(429,{"retry-after":"Thu, 01 Jan 1970 00:00:03 GMT"},b"rate limit"),
                    (503,{},b"unavailable")])
    assert client.get("https://api.openalex.org/works",request=lambda *a:next(responses)) is None
    assert clock()==3
    assert client.get("https://api.openalex.org/works",request=lambda *a:pytest.fail("cached failure")) is None


def test_broad_s2_requires_identifiable_publisher(selection, monkeypatch, tmp_path):
    item={**FIX["one"],"_source":"s2"}
    monkeypatch.setattr(g,"query_semantic_scholar_papers",lambda *a,**kw:[item])
    metadata={"DOI":item["doi"],"type":"journal-article","ISSN":["1234-5679"],
              "container-title":["Fixture Journal"],"publisher":"Peer-Reviewed Academic Research Journals"}
    monkeypatch.setattr(g,"_http_get_bytes",lambda *a,**kw:(200,"application/json","",json.dumps({"message":metadata}).encode()))
    assert g.fetch_academic_references_pair({"title":"Fixture"},"intl",[],tmp_path,target_year=YEAR)[0] == []
    metadata["publisher"]="Fixture Publisher"
    assert g.fetch_academic_reference("Fixture","intl",[],tmp_path,target_year=YEAR)["doi"]==item["doi"]


def test_pm_audit_sources_aliases_and_counts():
    audit = json.loads((Path(__file__).parent / "fixtures/ref_core/pm_audit.json").read_text())
    assert p.CONFIG["metadataAudit"]["date"] == audit["date"]
    assert p.CONFIG["metadataAudit"]["counts"] == audit["counts"]
    assert len(audit["counts"]) == 15
    for journal in p.CONFIG["journals"]:
        row = audit["counts"][journal["id"]]
        assert journal["sourceId"] == row["sourceId"]
        assert set(journal["issns"]) == set(row["issns"])
        assert row["lastYearWorks"] > 0 and row["year2026WithAbstract"] > 0
        assert sum(row["types"].values()) == row["decemberWorks"]
        assert 0 <= row["withAbstract"] <= row["decemberWorks"]
        assert 0 <= row["firstOfMonth"] <= row["decemberWorks"]
        assert p.core_group({"sourceId": "https://openalex.org/" + row["sourceId"]}) == journal["group"]
    for alias, group in [("0094-0607","A"),("2194-6035","A"),("1461-667X","B"),("1470-1065","B"),("1552-3357","B")]:
        assert alias in p.CORE_ISSNS and p.core_group({"issns":[alias]}) == group


@pytest.mark.parametrize("typ", ["paratext","erratum","editorial","book-review","review"])
def test_audited_nonarticle_types_are_rejected(typ):
    item = {**FIX["core"], "type":typ, "isJournal":True}
    assert not p.eligible_reference(item,YEAR)
