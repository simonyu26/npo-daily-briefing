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
    assert config == [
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
