"""日本 RSS 離線驗收；兩個真實 feed 的 RSS 2.0 欄位結構以假資料重建。"""
import json
from pathlib import Path

import pytest
import generate_cloud_briefing as g

FIXTURES = Path(__file__).parent / "fixtures" / "japan_sources"
TARGET = "2026-12-26"
SOURCES = {
    "www.npo-homepage.go.jp": None,
    "www.npoweb.jp": "npoweb.xml",
    "www.jnpoc.ne.jp": "jnpoc.xml",
    "www.janic.org": "janic.xml",
}
BASE = "https://jp-fixture.invalid/"


def test_japan_source_configuration():
    config = json.loads(g.JAPAN_SOURCES_PATH.read_text())
    assert config["sources"] == [
        {"name": "日本內閣府 NPO 首頁公報", "url": "https://www.npo-homepage.go.jp/npo_news/feed/rdf"},
        {"name": "NPOweb（NPO法人セイエン）", "url": "https://www.npoweb.jp/feed/"},
        {"name": "日本NPOセンター", "url": "https://www.jnpoc.ne.jp/feed/"},
        {"name": "JANIC 國際協力NGOセンター", "url": "https://www.janic.org/feed/"},
    ]


@pytest.mark.parametrize("failed,mode", [(None,None),("www.jnpoc.ne.jp","502"),
    ("www.janic.org","502"),("www.jnpoc.ne.jp","timeout"),("www.janic.org","xml")])
def test_japan_feeds_isolate_failures_and_use_verified_pool(monkeypatch,capsys,failed,mode):
    from urllib.parse import urlsplit
    called, probes = [], []
    def get(url, **kwargs):
        host = urlsplit(url).hostname
        called.append(host)
        if host == failed:
            if mode == "502":
                return 502, "", url, b"private fixture body"
            if mode == "timeout":
                raise TimeoutError("private fixture body")
            if mode == "xml":
                return 200, "", url, b"<invalid"
        file = SOURCES.get(host)
        if file:
            return 200, "application/rss+xml", url, (FIXTURES/file).read_bytes()
        return 502, "", url, b""
    def probe(url):
        probes.append(url)
        if url.endswith("npo-non200"):
            return True, 204
        if url.endswith("janic-non200"):
            return True, 302
        return True, 200
    monkeypatch.setattr(g,"_http_get_bytes",get)
    monkeypatch.setattr(g,"probe_url",probe)
    monkeypatch.setattr(g,"score_candidate_relevance",lambda *args,**kwargs: 100)
    history=[{"url":BASE+"npo-historical/"},{"title_orig":"Fixture B historical!"}]
    intl,tw,jp=g.harvest_multi_sources(history,target_date=TARGET)
    assert not intl and not tw
    assert all(called.count(host)==1 for host in SOURCES)
    urls={a["url"] for a in jp}
    assert BASE+"npoweb-fresh" in urls
    assert (BASE+"npo-fresh" in urls)==(failed!="www.jnpoc.ne.jp")
    assert (BASE+"janic-fresh" in urls)==(failed!="www.janic.org")
    assert not any(url.endswith(("old","missing","historical","non200")) for url in urls)
    assert not any(url.endswith(("old","missing","historical")) for url in probes)
    if failed is None:
        assert len([x for x in jp if x["title"]=="Fixture shared article"])==1
        assert probes.count(BASE+"npo-fresh")+probes.count(BASE+"npo-fresh/")==1
        assert (len([x for x in jp if x["url"].endswith("shared")]))==1
    by_url={a["url"]:a["source"] for a in jp}
    assert by_url[BASE+"npoweb-fresh"]=="NPOweb（NPO法人セイエン）"
    if failed!="www.jnpoc.ne.jp":
        assert by_url[BASE+"npo-fresh"]=="日本NPOセンター"
    if failed!="www.janic.org":
        assert by_url[BASE+"janic-fresh"]=="JANIC 國際協力NGOセンター"
    log=capsys.readouterr().out
    assert "日本NPOセンター：讀取" in log and "JANIC 國際協力NGOセンター：進候選池" in log
    assert "NPOweb（NPO法人セイエン）：進候選池 1 篇" in log
    assert "Fixture " not in log and "https://" not in log and "private fixture body" not in log


@pytest.mark.parametrize("mixed",[False,True])
def test_japan_announcements_excluded_before_rank_and_probe(monkeypatch,capsys,mixed):
    fixture=json.loads((FIXTURES/"announcement_cases.json").read_text())
    config=json.loads(g.JAPAN_SOURCES_PATH.read_text())
    feeds=config["sources"]
    candidates=fixture if mixed else fixture[:-1]
    probes, scored=[],[]
    source_data=json.loads((FIXTURES.parent/"region_backfill/inputs.json").read_text())["pools"]
    def rss(url,source):
        if "ssir.org" in url:
            return source_data["intl"]
        if "rightplus.org" in url:
            return source_data["tw"]
        for index,feed in enumerate(feeds):
            if url==feed["url"]:
                return [{**item,"source":source} for item in candidates if item["source_index"]==index]
        return []
    def score(item,*args,**kwargs):
        scored.append(item["url"])
        return 100 if "notice" in item["url"] else 10
    def probe(url):
        probes.append(url)
        return True,200
    monkeypatch.setattr(g,"fetch_rss_feed",rss)
    monkeypatch.setattr(g,"score_candidate_relevance",score)
    monkeypatch.setattr(g,"probe_url",probe)
    # Fixture region_backfill published dates are still fresh on this target day.
    intl,tw,jp=g.harvest_multi_sources([],target_date=TARGET)
    assert not any("/notice-" in url for url in scored+probes)
    assert len(jp)==int(mixed)
    if mixed:
        assert jp[0]["url"]==fixture[-1]["url"]
        assert jp[0]["url"] in scored and jp[0]["url"] in probes
    slots={"intl":2,"tw":1,"jp":1}
    pools={"intl":intl,"tw":tw,"jp":jp}
    selected=g.fill_region_slots(slots,pools,{})
    jp_item=next(item for item in selected if item["slot_region"]=="jp")
    assert jp_item["source_region"]==("jp" if mixed else "intl")
    if not mixed:
        assert jp_item["url"]==intl[2]["url"]
    log=capsys.readouterr().out
    assert "日本區公告排除：8 篇" in log
    assert not any(item["title"] in log or item["url"] in log or item["summary"] in log for item in fixture)


@pytest.mark.parametrize("source",["日本NPOセンター","JANIC 國際協力NGOセンター"])
def test_new_japan_sources_receive_same_boost(source):
    fixture=json.loads((FIXTURES/"announcement_cases.json").read_text())[-1]
    baseline=g.score_candidate_relevance({**fixture,"source":"一般測試來源"},target_date=TARGET)
    assert g.score_candidate_relevance({**fixture,"source":source},target_date=TARGET)==baseline+4
    assert g.score_candidate_relevance({**fixture,"source":"NPOweb"},target_date=TARGET)==baseline+4
