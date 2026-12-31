"""#27 A/B: 假來源、假模型、原本的模型路由與發布流程。"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import generate_cloud_briefing as g
from one_sheet_helpers import copy_template
from scripts.synthesis_quality import COUNTRY_REASON, audit_content
from validate_report_grounding import main as verify

DATA = json.loads((Path(__file__).parent / "fixtures/content_quality/consistency.json").read_text())
DAY = "2026-12-30"
MODELS = ["gemini-3.8-flash", "gemini-flash-latest"]


@pytest.mark.parametrize("case", DATA["country_cases"])
def test_country_names_and_boundaries(case):
    report = {"articles": [{"titleZh": case["zh"], "refs": [], "bullets": []}]}
    rejected, uncertain = audit_content(report, [{"title": case["source"]}], [[]])
    assert bool(rejected) is case["wrong"]
    if case.get("uncertain"):
        assert uncertain > 0
    assert report["articles"][0]["titleZh"] == case.get("canonical", case["zh"])


def test_reference_scope_and_quote_scope():
    report = copy.deepcopy(DATA["model_report"])
    selected = copy.deepcopy(DATA["selected"])
    refs = copy.deepcopy(DATA["references"])
    # 主文對照配對文獻，不應把正確的尼日認成國名錯配。
    art = report["articles"][0]
    art["critiques"] = ["尼日的研究指出協作有用。"]
    assert g._audit_synthesis(report, selected, refs)[0] == {}
    # 引句有唯一國名時，不能借用同篇 REF 的國名替代。
    art["bullets"][0]["quoteZh"] = "尼日領導者建立信任。"
    rejected, _ = g._audit_synthesis(report, selected, refs)
    assert rejected == {(0, None): COUNTRY_REASON}
    # 不能以模型自填的 titleOrig / abstractOrig 規避來源證據。
    art["bullets"][0]["quoteZh"] = "奈及利亞領導者建立信任。"
    ref = art["refs"][0]
    ref.update(titleZh="奈及利亞非營利協作", titleOrig="Nigeria Fake",
               abstractOrig="Nigeria Fake", abstractZh="奈及利亞非營利協作。")
    assert g._audit_synthesis(report, selected, refs)[0] == {(0, 0): COUNTRY_REASON}


def test_country_comparison_is_not_automatically_a_translation_error():
    report = copy.deepcopy(DATA["model_report"])
    report["articles"][0]["consultant"] = "可參考其他國家，例如甘比亞與尼日。"
    rejected, uncertain = g._audit_synthesis(report, DATA["selected"], DATA["references"])
    assert not rejected
    assert uncertain > 0


@pytest.mark.parametrize("candidate", [
    "這個完全沒有任何自然斷點而且實在太長的中文標題不能直接截斷",
    "TransparencyInternational",
    "【公益合作】跨區服務", "公益合作🙂", "2026/12/28 公益合作",
    "公益合作……", "公益合作...",
])
def test_invalid_short_title_returns_empty_when_no_safe_title(candidate):
    long_title = "這個沒有自然斷點的完整標題需要前端自然換行才讀得懂"
    assert g._safe_short_title(candidate, long_title) == ""


def test_short_title_limit_and_old_word_boundary():
    assert g._safe_short_title("公益合作　跨區服務") == "公益合作 跨區服務"
    assert g._safe_short_title("五年 1,500 萬美元：T") == "五年 1,500 萬美元"
    assert g._safe_short_title("一二三四五六七八九十一二三四五六七八九十")
    assert not g._safe_short_title("一二三四五六七八九十一二三四五六七八九十一")
    assert g._safe_short_title("", "公益合作與區域服務") == ""


def test_publisher_wrong_event_and_uncertain_paraphrase():
    report = copy.deepcopy(DATA["model_report"])
    report["articles"][1]["shortTitle"] = "多多益善聚焦人權保障與社區自主權"
    report["articles"][1]["tldr"] = "保障社區兒童的人權，荷蘭生日箱回應貧窮。"
    rejected, _ = g._audit_synthesis(report, DATA["selected"], DATA["references"])
    assert not rejected
    assert report["articles"][1]["shortTitle"] == ""
    report["articles"][1]["shortTitle"] = "讓孩子有個快樂生辰"
    rejected, uncertain = g._audit_synthesis(report, DATA["selected"], DATA["references"])
    assert not rejected
    assert uncertain > 0
    assert report["articles"][1]["shortTitle"] == ""


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    selected = copy.deepcopy(DATA["selected"])
    refs = copy.deepcopy(DATA["references"])
    model = copy.deepcopy(DATA["model_report"])
    copy_template(tmp_path)
    (tmp_path / "reported_history.json").write_text("[]")
    (tmp_path / "verified_refs_library.json").write_text("[]")
    monkeypatch.setattr(g, "__file__", str(tmp_path / "generate_cloud_briefing.py"))
    monkeypatch.setenv("GEMINI_API_KEY", "假值")
    monkeypatch.setenv("TARGET_DATE", DAY)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.delenv("GEMINI_SYNTHESIS_MODELS", raising=False)
    monkeypatch.setattr(g, "get_available_models", lambda _: MODELS)
    monkeypatch.setattr(g, "harvest_multi_sources", lambda *a, **kw: (copy.deepcopy(selected), [], []))
    monkeypatch.setattr(g, "fetch_article_full_text", lambda url, summary, **kw: (summary, "假來源"))
    monkeypatch.setattr(g, "fetch_academic_references_pair",
                        lambda item, *a, **kw: (copy.deepcopy(refs[0 if item["url"] == selected[0]["url"] else 1]), set(), set()))
    monkeypatch.setattr(g.time, "sleep", lambda _: None)
    monkeypatch.setattr(g.random, "uniform", lambda *a: 0)
    calls = []
    def install(responder):
        def post(url, **kw):
            payload = json.loads(kw["data"])
            if payload["generationConfig"]["temperature"] == 0.1:
                value = {"intl": [0,1], "reasons": {"intl": "假理由"}}
                calls.append("stage1")
            else:
                model_name = url.rsplit("/", 1)[1].split(":")[0]
                calls.append(model_name)
                value = responder(model_name)
                if isinstance(value, Exception):
                    raise value
            data = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(value)}]}}]}
            return SimpleNamespace(status_code=200, headers={}, json=lambda: data)
        monkeypatch.setattr(g, "requests", SimpleNamespace(post=post))
    return SimpleNamespace(root=tmp_path, model=model, install=install, calls=calls, selected=selected, refs=refs)


def _published(pipeline):
    evidence = pipeline.root / ".grounding" / f"{DAY}.json"
    assert verify(["--evidence", str(evidence), str(pipeline.root / "index.html")]) == 0
    return json.loads(evidence.read_text())["report"], json.loads((pipeline.root / "reported_history.json").read_text())


def test_clean_first_response_keeps_two_requests(pipeline):
    pipeline.model["articles"][0]["titleZh"] = "尼日利亞非營利領導與信任"
    pipeline.install(lambda _: pipeline.model)
    g.main()
    report, _ = _published(pipeline)
    assert pipeline.calls == ["stage1", MODELS[0]]
    assert report["articles"][0]["titleZh"] == "奈及利亞非營利領導與信任"


def test_first_model_mismatch_second_model_correct(pipeline):
    bad = copy.deepcopy(pipeline.model)
    bad["articles"][0]["titleZh"] = "尼日非營利領導"
    pipeline.install(lambda model: bad if model == MODELS[0] else pipeline.model)
    g.main()
    report, _ = _published(pipeline)
    assert pipeline.calls == ["stage1", *MODELS]
    assert len(report["articles"]) == 2
    assert COUNTRY_REASON not in report["exclusions"]


def test_ref_only_removed_after_later_timeouts(pipeline, capsys):
    pipeline.model["articles"][0]["refs"][0]["abstractZh"] = "奈及利亞非營利協作"
    pipeline.install(lambda model: pipeline.model if model == MODELS[0] else TimeoutError("不公開的假例外"))
    g.main()
    report, history = _published(pipeline)
    assert pipeline.calls == ["stage1", MODELS[0], MODELS[1], MODELS[1]]
    assert len(report["articles"]) == 2
    assert report["articles"][0]["refs"][0]["code"] == "REF-1A"
    assert report["articles"][0]["refs"][0]["doi"] == pipeline.refs[0][1]["doi"]
    assert not any(r["doi"] == pipeline.refs[0][0]["doi"] for r in history)
    assert COUNTRY_REASON in report["exclusions"]
    log = capsys.readouterr().out
    assert COUNTRY_REASON in log and "TIMEOUT" in log
    assert "不公開的假例外" not in log and "Nigerian nonprofit leaders build trust" not in log


def test_main_removed_contiguous_codes_and_history(pipeline):
    pipeline.model["articles"][0]["titleZh"] = "尼日非營利領導"
    pipeline.install(lambda _: pipeline.model)
    g.main()
    report, history = _published(pipeline)
    assert [a["code"] for a in report["articles"]] == ["FOC-1"]
    assert report["articles"][0]["focusLabel"].startswith("FOCUS 01 ")
    assert [r["url"] for r in history] == [pipeline.selected[1]["url"]]
    assert report["shortfall"].startswith("今日僅 1 篇：")
    assert COUNTRY_REASON in report["exclusions"]


def test_wrong_publisher_short_title_cleared_without_retries(pipeline):
    pipeline.model["articles"][1]["shortTitle"] = "多多益善聚焦人權保障與社區自主權"
    pipeline.model["articles"][1]["tldr"] = "荷蘭生日箱保障社區兒童。"
    pipeline.install(lambda _: pipeline.model)
    g.main()
    report, history = _published(pipeline)
    assert len(report["articles"]) == 2 and len(history) == 4
    assert report["articles"][1]["shortTitle"] == ""
    assert pipeline.calls == ["stage1", MODELS[0]]


def test_all_wrong_stops_without_publishing(pipeline):
    pipeline.model["articles"][0]["titleZh"] = "尼日非營利領導"
    pipeline.selected[1]["summary"] = "Nigeria nonprofit governance. Birthday boxes support children."
    pipeline.model["articles"][1]["titleZh"] = "尼日兒童治理"
    pipeline.install(lambda _: pipeline.model)
    with pytest.raises(g.GeminiSynthesisError):
        g.main()
    assert not (pipeline.root / "index.html").exists()
    assert json.loads((pipeline.root / "reported_history.json").read_text()) == []


def test_fallback_does_not_start_request_when_deadline_prevents_it(monkeypatch):
    report = copy.deepcopy(DATA["model_report"])
    report["articles"][0]["titleZh"] = "尼日非營利領導"
    monkeypatch.setattr(g, "_UNAVAILABLE_MODELS", set())
    monkeypatch.delenv("GEMINI_SYNTHESIS_MODELS", raising=False)
    clock = [0]
    budget = g.GeminiRetryBudget(deadline=g.GeminiDeadline(clock=lambda: clock[0], max_seconds=200))
    calls = []
    def fake_call(key, model, prompt, **kwargs):
        calls.append(model)
        clock[0] = 130
        return json.dumps(report)
    monkeypatch.setattr(g, "_call_gemini_rest", fake_call)
    result = g.call_gemini_synthesis("假值", "假提示", MODELS, retry_budget=budget, ref_counts=[2,0],
                                     selected_items=DATA["selected"], ref_pairs=DATA["references"])
    assert calls == MODELS[:1]
    assert g._audit_synthesis(json.loads(result), DATA["selected"], DATA["references"])[0] == {(0,None): COUNTRY_REASON}


def test_prompt_explicit_country_and_weekly_title_rules():
    selected = [dict(x, source_region="intl", slot_region="intl") for x in DATA["selected"]]
    prompt = g.build_synthesis_prompt(DAY, "星期三", "假主題", selected, DATA["references"])
    assert "Nigeria＝奈及利亞" in prompt and "Niger＝尼日" in prompt
    assert "上限 20 字" in prompt and "週報／雙週報／電子報" in prompt


def test_format_invalid_title_no_additional_model_request(pipeline):
    pipeline.model["articles"][1]["shortTitle"] = "荷蘭生日箱回應兒童貧窮🙂"
    pipeline.model["articles"][1]["titleZh"] = "荷蘭生日箱如何支持兒童並逐步回應社區長期貧窮的問題"
    pipeline.install(lambda _: pipeline.model)
    g.main()
    report, _ = _published(pipeline)
    assert pipeline.calls == ["stage1", MODELS[0]]
    assert report["articles"][1]["shortTitle"] == ""


def test_synthesis_fallback_respects_expired_clock(monkeypatch):
    bad = copy.deepcopy(DATA["model_report"])
    bad["articles"][0]["titleZh"] = "尼日非營利領導"
    clock = [0]
    budget = g.GeminiRetryBudget(deadline=g.GeminiDeadline(clock=lambda: clock[0], max_seconds=200))
    monkeypatch.setattr(g, "_UNAVAILABLE_MODELS", set())
    monkeypatch.delenv("GEMINI_SYNTHESIS_MODELS", raising=False)
    def fake(key, model, prompt, retry_budget, **kwargs):
        if model == MODELS[0]:
            return json.dumps(bad)
        clock[0] = 201
        raise TimeoutError()
    monkeypatch.setattr(g, "_call_gemini_with_retries", fake)
    with pytest.raises(g.GeminiSynthesisError):
        g.call_gemini_synthesis("假值", "假提示", MODELS, retry_budget=budget, ref_counts=[2,0],
                                selected_items=DATA["selected"], ref_pairs=DATA["references"])

@pytest.mark.parametrize("zh", ["印尼日前宣布合作", "印尼日惹公益組織", "突尼日前提出改革"])
def test_niger_not_part_of_indonesia_or_tunisia(zh):
    report = {"articles": [{"titleZh": zh, "refs": [], "bullets": []}]}
    rejected, _ = audit_content(report, [{"title": "Nigeria nonprofit governance."}], [[]])
    assert not rejected
    assert report["articles"][0]["titleZh"] == zh
