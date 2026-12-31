"""No network or Gemini: shared REF/PAP candidate metadata."""
import copy
import json
from pathlib import Path

import pytest

import generate_cloud_briefing as g
from scripts import source_metadata as sm
from scripts.archive_item import markdown
from scripts.public_archive_data import archive_report

FIX = Path(__file__).parent / "fixtures"
D = json.loads((FIX / "source_metadata/cases.json").read_text())


@pytest.mark.parametrize("other", ["french", "spanish"])
@pytest.mark.parametrize("separator", [" ", "\n\n"])
def test_multilingual_selects_only_complete_english(other, separator):
    result = sm.normalize_abstract(D["english"] + separator + D[other])
    assert result == {"abstract": D["english"], "abstractStatus": "complete", "abstractLang": "en"}


def test_jats_language_paragraphs_chinese_and_unsupported(monkeypatch):
    jats = f'<jats:abstract xml:lang="en"><jats:p>{D["english"]}</jats:p></jats:abstract><jats:abstract xml:lang="fr"><jats:p>{D["french"]}</jats:p></jats:abstract>'
    assert sm.normalize_abstract(g.clean_jats_abstract(jats))["abstract"] == D["english"]
    assert sm.normalize_abstract(D["chinese"]) == {
        "abstract": D["chinese"], "abstractStatus": "complete", "abstractLang": "zh"}
    assert sm.normalize_abstract(D["spanish"]) == {"abstract": "", "abstractStatus": "partial", "abstractLang": ""}
    assert sm.normalize_abstract("")["abstractStatus"] == "unavailable"
    monkeypatch.setattr(sm, "detect_langs", None)
    sm._lang.cache_clear()
    try:
        assert sm.normalize_abstract(D["english"])["abstractStatus"] == "partial"
    finally:
        sm._lang.cache_clear()


def test_partial_end_and_prompt_limit_not_public_limit():
    raw = D["english"] + " " + D["partial"]
    assert sm.normalize_abstract(raw) == {"abstract": D["english"], "abstractStatus": "partial", "abstractLang": "en"}
    text = "This study uses e.g. evidence from nonprofit organizations and finds that 3.14 percent of donors contributed. A second sentence examines the role of governance."
    first = text.split(" A second")[0]
    assert sm.truncate_abstract(text, len(first) + 5) == first
    assert sm.truncate_abstract(text, 25) == ""
    full = " ".join([D["english"]] * 12)
    ref = g._normalize_ref_item({**D["reference"], "abstract": full})
    assert ref["abstract"] == full and len(full) > 1600
    assert len(sm.truncate_abstract(full, 1600)) <= 1600
    assert sm.truncate_abstract(full, 1600).endswith(".")
    assert "…" not in sm.truncate_abstract(full, 1600)
    block = g._format_ref_block(ref, "REF-1A")
    assert full not in block and sm.truncate_abstract(full, 1600) in block


def index(text):
    result = {}
    for i, word in enumerate(text.split()):
        result.setdefault(word, []).append(i)
    return result


@pytest.mark.parametrize("source", ["openalex", "crossref", "semantic"])
def test_all_api_sources_normalize_authors_and_abstract(source, monkeypatch):
    raw = D["english"] + "\n\n" + D["french"]
    ref = D["reference"]
    authors = D["authors"]
    if source == "openalex":
        result = {"results": [{"title": ref["titleOrig"], "doi": ref["doi"], "authorships": [
            {"author": {"display_name": name}} for name in authors], "publication_year": 2026,
            "abstract_inverted_index": index(raw)}]}
        query = g.query_openalex_papers
    elif source == "crossref":
        result = {"message": {"items": [{"title": [ref["titleOrig"]], "DOI": ref["doi"],
            "author": [{"name": name} for name in authors],
            "abstract": f'<jats:abstract><jats:p>{D["english"]}</jats:p><jats:p>{D["french"]}</jats:p></jats:abstract>',
            "issued": {"date-parts": [[2026]]}}]}}
        query = g.query_crossref_papers
    else:
        result = {"data": [{"title": ref["titleOrig"], "externalIds": {"DOI": ref["doi"]},
            "authors": [{"name": name} for name in authors], "year": 2026, "abstract": raw}]}
        query = g.query_semantic_scholar_papers
    monkeypatch.setattr(g, "_http_get_bytes", lambda *a, **k: (200, "", "", json.dumps(result).encode()))
    monkeypatch.setattr(g.openalex_client, "get", lambda *a, **k: result)
    item = query("fixture", set(), set())[0]
    assert item["abstract"] == D["english"]
    assert item["abstractStatus"] == "complete" and item["abstractLang"] == "en"
    assert item["authors"] == "Fake Author One, Editorial Research Institute, Fake Author Three 等"


@pytest.mark.parametrize("endpoint", ["crossref", "openalex", "semanticscholar"])
def test_doi_enrichment_uses_shared_rules(endpoint, monkeypatch):
    whole = D["english"] + "\n\n" + D["spanish"]
    def fake(url, **kwargs):
        if endpoint not in url:
            return 404, "", "", b"{}"
        data = {"message": {"abstract": whole}} if endpoint == "crossref" else (
            {"abstract_inverted_index": index(whole)} if endpoint == "openalex" else {"abstract": whole})
        return 200, "", "", json.dumps(data).encode()
    monkeypatch.setattr(g, "_http_get_bytes", fake)
    monkeypatch.setattr(g.openalex_client, "get", lambda *a, **k: {"abstract_inverted_index": index(whole)} if endpoint == "openalex" else None)
    item = g.enrich_ref_abstract(D["reference"])
    assert item["abstract"] == D["english"]
    assert item["abstractStatus"] == "complete" and item["authors"] == ""


def test_rss_atom_and_already_fetched_structured_byline(monkeypatch):
    for name, expected in [("rss.xml", "Fake Source Author"), ("atom.xml", "Fake Atom Author")]:
        raw = (FIX / "source_metadata" / name).read_bytes()
        monkeypatch.setattr(g, "_http_get_bytes", lambda *a, **k: (200, "", "", raw))
        items = g.fetch_rss_feed("https://example.invalid/feed", "假來源")
        assert items[0]["authors"] == expected
        if name == "rss.xml":
            assert items[1]["authors"] == ""
    raw = (FIX / "source_metadata/byline.html").read_bytes()
    calls = []
    def fetch(*args, **kwargs):
        calls.append(1)
        return 200, "text/html", "", raw
    monkeypatch.setattr(g, "_http_get_bytes", fetch)
    selected = {"authors": "Fake RSS Author"}
    g.fetch_article_full_text("https://example.invalid/a", metadata=selected)
    assert selected["authors"] == "Fake Structured Author, Fixture Research Institute"
    assert len(calls) == 1


def test_curated_static_known_source_authors():
    assert sm.normalize_authors("Editorial / Senior Contributors") == ""
    assert sm.normalize_authors("在地特約研究員 / 編輯部") == ""
    assert sm.normalize_authors("Fake Editorial Scholar") == "Fake Editorial Scholar"
    assert sm.normalize_authors(["Fixture Foundation", "fake@example.invalid"]) == "Fixture Foundation"
    assert g._normalize_ref_item({**D["reference"], "authors": "Peer-Reviewed Scholar"})["authors"] == ""
    assert g._normalize_ref_item({**D["reference"], "authors": D["authors"]})["authors"].endswith(" 等")


def test_program_owned_metadata_and_public_fields():
    report = json.loads((FIX / "report.json").read_text())
    report = copy.deepcopy(report)
    article = report["articles"][0]
    article.update(authors="Model Invented Author", relevance="高")
    article["refs"][0].update(authors="Model Invented Scholar", abstractZh="", abstractOrig="Model Invented Abstract", relevance="高")
    selected = D["article"]
    ref = {**D["reference"], "abstract": D["english"], "authors": "Peer-Reviewed Scholar"}
    g.enforce_grounding_and_sanitize(report, [selected], [[ref]], report["date"])
    assert article["authors"] == "" and "relevance" not in article
    assert article["verify"] == article["groundingNote"] == "RSS 摘要實證"
    actual = article["refs"][0]
    assert actual["authors"] == "" and actual["abstractOrig"] == D["english"]
    assert actual["abstractZh"] == "" and "relevance" not in actual
    assert archive_report(report)["articles"][0]["refs"][0]["abstractStatus"] == "complete"
    prompt = g.build_synthesis_prompt(report["date"], "星期二", "測試", [selected], [[ref]])
    for key in ('"relevance"', '"verify"', '"groundingNote"', "Editorial / Senior Contributors", "Peer-Reviewed Scholar"):
        assert key not in prompt
    assert "作者由程式填" in prompt
    note = markdown(actual, False, report["date"], None)
    assert 'authors: ""' in note and "作者／機構" not in note and "Editorial" not in note


def test_openalex_gap_never_constructs_missing_source_words(monkeypatch):
    words = D["english"].split()
    missing = len(words) - 3
    broken = {word: [i for i, actual in enumerate(words) if actual == word and i != missing] for word in words}
    assert g.reconstruct_openalex_abstract(broken) == " ".join(words[:missing])
    result = {"results": [{"title": D["reference"]["titleOrig"], "doi": D["reference"]["doi"],
                           "publication_year": 2026, "abstract_inverted_index": broken}]}
    monkeypatch.setattr(g, "_http_get_bytes", lambda *a, **k: (200, "", "", json.dumps(result).encode()))
    monkeypatch.setattr(g.openalex_client, "get", lambda *a, **k: result)
    chosen = g.query_openalex_papers("fixture", set(), set())[0]
    assert chosen["abstractStatus"] == "partial"
    assert chosen["abstract"] == D["english"].split(" We analyze")[0]


@pytest.mark.parametrize("source", ["openalex", "crossref", "semantic"])
def test_missing_or_null_source_authors_do_not_drop_reference(source, monkeypatch):
    ref = D["reference"]
    if source == "openalex":
        result = {"results": [{"title": ref["titleOrig"], "doi": ref["doi"],
                               "authorships": [None, {"author": {"display_name": None}}]}]}
        query = g.query_openalex_papers
    elif source == "crossref":
        result = {"message": {"items": [{"title": [ref["titleOrig"]], "DOI": ref["doi"],
                                        "author": [None, {"given": None, "family": None, "name": None}]}]}}
        query = g.query_crossref_papers
    else:
        result = {"data": [{"title": ref["titleOrig"], "externalIds": {"DOI": ref["doi"]},
                            "authors": [None, {"name": None}]}]}
        query = g.query_semantic_scholar_papers
    monkeypatch.setattr(g, "_http_get_bytes", lambda *a, **k: (200, "", "", json.dumps(result).encode()))
    monkeypatch.setattr(g.openalex_client, "get", lambda *a, **k: result)
    assert query("fixture", set(), set())[0]["authors"] == ""
