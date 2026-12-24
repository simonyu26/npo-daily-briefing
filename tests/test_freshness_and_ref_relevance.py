"""Offline regression tests for freshness and nonprofit domain gates."""
import copy
import json
from collections import defaultdict
from pathlib import Path

import pytest

import generate_cloud_briefing as g

FIXTURES = Path(__file__).parent / "fixtures"
DATA = json.loads((FIXTURES / "freshness/inputs.json").read_text())
BACKFILL = json.loads((FIXTURES / "region_backfill/inputs.json").read_text())
DAY = DATA["target_date"]


def test_freshness_boundaries_before_http_and_after_dedup(monkeypatch):
    articles = DATA["articles"]
    probes = []
    monkeypatch.setattr(g, "probe_url", lambda url: (probes.append(url) is None, 200))
    counts = defaultdict(int)
    accepted = g._select_verified_pool(
        [*articles, articles[0]], set(), set(), [],
        target_date=DAY, freshness_counts=counts,
    )
    expected = {articles[i]["url"] for i in (1, 4, 7)}
    assert {a["url"] for a in accepted} == expected
    assert set(probes) == expected and len(probes) == len(expected)
    assert dict(counts) == {"old": 3, "unknown_or_future": 3}

    # Historical candidates are removed before freshness is counted.
    counts.clear()
    assert g._select_verified_pool(
        [articles[0]], {articles[0]["url"]}, set(), [],
        target_date=DAY, freshness_counts=counts,
    ) == []
    assert not counts


def test_japan_old_pool_and_all_static_backups_excluded_then_intl_backfill(monkeypatch, capsys):
    pools = copy.deepcopy(BACKFILL["pools"])
    for article in pools["jp"]:
        article["pub_date"] = DATA["articles"][0]["pub_date"]
    probes = []

    def rss(url, source):
        if "ssir.org" in url:
            return pools["intl"]
        if "rightplus.org" in url:
            return pools["tw"]
        if "npoweb.jp" in url:
            return pools["jp"]
        return []

    monkeypatch.setattr(g, "fetch_rss_feed", rss)
    monkeypatch.setattr(g, "probe_url", lambda url: (probes.append(url) is None, 200))
    monkeypatch.setattr(g, "score_candidate_relevance", lambda a, *args, **kw: a["relevance_score"])
    intl, tw, jp = g.harvest_multi_sources([], target_date=DAY)
    assert jp == []
    # Neither old RSS entries nor any of the five fallback entries gets probed.
    assert set(probes) == {a["url"] for region in ("intl", "tw") for a in pools[region]}
    result = g.fill_region_slots(
        {"intl": 1, "tw": 1, "jp": 1}, {"intl": intl, "tw": tw, "jp": jp},
        {"intl": intl[0], "tw": tw[0], "jp": None},
    )
    assert len(result) == 3
    assert result[2]["slot_region"] == "jp"
    assert result[2]["source_region"] == "intl"
    assert result[2]["url"] == intl[1]["url"]
    output = capsys.readouterr().out
    assert "日本區新鮮度排除：過舊 7 篇；日期不明或未來 0 篇" in output
    assert "國際區新鮮度排除：過舊 0 篇" in output
    assert "台灣區新鮮度排除：過舊 0 篇" in output
    assert "日本區無新候選，由國際第 2 名補位" in output
    assert "https://" not in output and "Fixture nonprofit" not in output


def test_static_east_asia_fallback_even_when_no_rss(monkeypatch, capsys):
    monkeypatch.setattr(g, "fetch_rss_feed", lambda *args: [])
    def no_probe(url):
        pytest.fail("過舊的備援文章不應探測 HTTP")
    monkeypatch.setattr(g, "probe_url", no_probe)
    assert g.harvest_multi_sources([], target_date=DAY) == ([], [], [])
    assert "日本區新鮮度排除：過舊 5 篇" in capsys.readouterr().out


def test_atom_uses_published_not_updated(monkeypatch, capsys):
    xml = (FIXTURES / "freshness/feed.xml").read_bytes()
    monkeypatch.setattr(g, "_http_get_bytes", lambda *args, **kw: (200, {}, "", xml))
    items = g.fetch_rss_feed("https://feed.invalid/atom", "假 Atom")
    assert len(items) == 3
    assert items[0]["pub_date"].startswith("2026-09-15")
    assert items[1]["pub_date"] == ""
    monkeypatch.setattr(g, "probe_url", lambda url: (True, 200))
    selected = g._select_verified_pool(items, set(), set(), [], target_date=DAY)
    assert selected == [{**items[2], "relevance_score": g.score_candidate_relevance(items[2], [], target_date=DAY)}]
    assert "https://" not in capsys.readouterr().out


@pytest.fixture
def ref_selection(monkeypatch):
    for query in ("query_openalex_papers", "query_crossref_papers", "query_semantic_scholar_papers"):
        monkeypatch.setattr(g, query, lambda *args, **kw: [])
    monkeypatch.setattr(g, "enrich_ref_abstract", g._normalize_ref_item)
    # Medical candidate would otherwise be ranked first, even with a domain
    # term only in its journal. The gate must win over relevance scores.
    def score(item, *args, **kw):
        return (999, 999) if item["doi"] == DATA["references"][0]["doi"] else (100, 100)
    monkeypatch.setattr(g, "_compute_academic_scores", score)


@pytest.mark.parametrize("source", ["query_openalex_papers", "query_crossref_papers", "query_semantic_scholar_papers"])
def test_skip_medical_reference_for_philanthropy(source, ref_selection, monkeypatch, tmp_path, capsys):
    medical, philanthropy = DATA["references"][:2]
    refs = [medical, philanthropy]
    monkeypatch.setattr(g, source, lambda *args, **kw: refs)
    result = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    assert result["doi"] == philanthropy["doi"]
    log = capsys.readouterr().out
    assert "延伸文獻領域排除：1 篇" in log
    for item in refs:
        assert item["titleOrig"] not in log and item["abstract"] not in log
        assert item["doi"] not in log
    assert "https://" not in log


@pytest.mark.parametrize("index", [2, 3, 4])
def test_multilingual_reference_title_or_abstract_accepted(index, ref_selection, monkeypatch, tmp_path, capsys):
    ref = DATA["references"][index]
    monkeypatch.setattr(g, "query_openalex_papers", lambda *args, **kw: [ref])
    result = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    assert result["doi"] == ref["doi"]
    assert "延伸文獻領域排除：0 篇" in capsys.readouterr().out


def test_all_rejected_candidates_continue_to_verified_backup(ref_selection, monkeypatch, tmp_path, capsys):
    medical = DATA["references"][0]
    monkeypatch.setattr(g, "query_openalex_papers", lambda *args, **kw: [medical])
    result = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    assert g._is_nonprofit_reference(result)
    assert result["doi"] != medical["doi"]
    # Repeated query fallback does not count an identical rejection twice.
    assert "延伸文獻領域排除：1 篇" in capsys.readouterr().out



@pytest.mark.parametrize("index", [0, 1])
def test_curated_library_exempt_from_domain_but_still_deduplicated(index, ref_selection, tmp_path, capsys):
    ref = DATA["review_library"][index]
    other = DATA["review_library"][1 - index]
    assert not g._is_nonprofit_reference(ref)
    (tmp_path / "verified_refs_library.json").write_text(json.dumps([ref, other]))
    selected = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    assert selected["doi"] == ref["doi"]
    assert capsys.readouterr().out.strip() == "延伸文獻領域排除：0 篇"

    # Manually verified items continue to obey the historical DOI exclusion.
    selected = g.fetch_academic_reference("Fixture", "intl", [{"doi": ref["doi"]}], tmp_path)
    assert selected["doi"] == other["doi"]
    assert capsys.readouterr().out.strip() == "延伸文獻領域排除：0 篇"


@pytest.mark.parametrize("case", DATA["review_live"], ids=[
    "living-donor", "rett-foundation", "volunteer-foundations", "talent-philanthropy",
    "repeated-weak", "weak-across-fields", "japanese-weak", "journal-not-counted",
])
def test_live_reference_strong_or_two_distinct_weak_terms(case, ref_selection, monkeypatch, tmp_path, capsys):
    candidate = {key: value for key, value in case.items() if key != "expected"}
    fallback = DATA["references"][1]
    assert g._is_nonprofit_reference(candidate) is case["expected"]
    monkeypatch.setattr(g, "query_openalex_papers", lambda *args, **kw: [candidate, fallback])
    selected = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    assert selected["doi"] == (candidate if case["expected"] else fallback)["doi"]
    assert capsys.readouterr().out.strip() == f"延伸文獻領域排除：{0 if case['expected'] else 1} 篇"


def test_verified_static_backups_skip_domain_gate_but_still_deduplicate(ref_selection, monkeypatch, tmp_path, capsys):
    def must_not_check(item):
        pytest.fail("人工核驗的靜態備援不得經過領域檢查")
    monkeypatch.setattr(g, "_is_nonprofit_reference", must_not_check)
    first = g.fetch_academic_reference("Fixture", "intl", [], tmp_path)
    second = g.fetch_academic_reference("Fixture", "intl", [{"doi": first["doi"]}], tmp_path)
    assert first["doi"] and second["doi"] and first["doi"] != second["doi"]
    assert capsys.readouterr().out.strip().splitlines() == [
        "延伸文獻領域排除：0 篇", "  延伸文獻領域排除：0 篇",
    ]
