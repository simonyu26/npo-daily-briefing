"""規格 27、25 PR 6：只使用虛構資料；不連外。"""
import copy
import json
from pathlib import Path

import pytest

from scripts import cdj_reading as reading, collect_cdj as cdj
from scripts.public_archive_data import archive_report
from validate_report_grounding import validate_report, main as gate
from test_grounding import render, verify
from test_region_backfill import pipeline
from test_one_sheet import fixture_report, fake_editions
from test_archive_picks import ORIGIN, click_add, opened_requests
from one_sheet_helpers import ROOT, render_report


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def fixture_period(n, amount=3):
    period = json.loads((ROOT / "tests/fixtures/archive/cdj/189.json").read_text())
    period.update(issueNumber=n, gno=n * 10, articleCount=amount, lastSequence=amount)
    base = period["articles"][0]
    period["articles"] = [
        {**base, "code": f"CDJ-{n}-{i}", "order": amount-i+1,
         "url": f"https://cdj.sfaa.gov.tw/Journal/Content?gno={n*100+i}",
         "titleZh": f"假季刊研究 {n}-{i}：組織治理與財務規劃",
         "authors": "假甲、假乙、假丙、假丁"}
        for i in range(amount, 0, -1)]
    return period


def store(root, periods, config=None):
    path = root / "data/journals/cdj"
    path.mkdir(parents=True, exist_ok=True)
    for old in path.glob("*.json"):
        old.unlink()
    state = {"version":1,"periods":{}}
    for period in periods:
        n = period["issueNumber"]
        ids = [str(cdj.article_id(a)) for a in period["articles"]]
        codes = {i:int(a["code"].split("-")[-1]) for i,a in zip(ids,period["articles"])}
        state["periods"][str(n)] = {"gno":period["gno"],"stable":0,"lastSequence":period["lastSequence"],
                                    "codes":codes,"lastSet":ids}
        write_json(path / f"{n}.json", period)
    write_json(path / "state.json", state)
    write_json(path / "index.json", {"issues":[cdj.metadata(p) for p in sorted(periods, key=lambda p:p["issueNumber"],reverse=True)]})
    write_json(root / "config/cdj_exclusions.json", config or {"issues":[],"articles":[],"aliases":[]})


def codes(items):
    return [a["code"] for a in items]


def test_rounds_new_issue_and_same_day(tmp_path, capsys):
    p = fixture_period(189)
    store(tmp_path, [p])
    history = []
    first = reading.select_reading(tmp_path, history, "2027-01-01")
    assert codes(first) == ["CDJ-189-3","CDJ-189-2"]  # order，不是代碼序號
    assert first[0]["issuePubDate"] == "2025-03-31"
    assert first[0]["pubDate"] == "2025-03-25"
    assert set(first[0]) == set(reading.FIELDS)
    history += reading.history_entries(first, "2027-01-01")
    assert reading.select_reading(tmp_path, history, "2027-01-01") == first
    second = reading.select_reading(tmp_path, history, "2027-01-02")
    assert codes(second) == ["CDJ-189-1","CDJ-189-3"]
    history += reading.history_entries(second, "2027-01-02")
    store(tmp_path,[p,fixture_period(190,1)])
    third = reading.select_reading(tmp_path,history,"2027-01-03")
    assert codes(third) == ["CDJ-190-1","CDJ-189-2"]
    history += reading.history_entries(third,"2027-01-03")
    assert codes(reading.select_reading(tmp_path,history,"2027-01-04")) == ["CDJ-190-1","CDJ-189-1"]
    output = capsys.readouterr().out
    assert not any(x in output for x in ("假季刊研究","假摘要","https://"))


def test_excluded_missing_corrupt_and_sparse(tmp_path):
    p = fixture_period(189, 4)
    p["articles"][0]["abstractZh"] = ""
    p["articles"][1]["isEditorial"] = True
    config={"issues":[],"articles":[{"issueNumber":189,"gno":18902}],"aliases":[]}
    store(tmp_path,[p],config)
    picked=reading.select_reading(tmp_path,[],"2027-01-01")
    assert codes(picked)==["CDJ-189-1"]
    reading.validate_reading(picked,tmp_path)
    with pytest.raises(ValueError):
        reading.validate_reading(picked*2,tmp_path)
    with pytest.raises(ValueError):
        reading.validate_reading([{**picked[0],"titleZh":"偽造"}],tmp_path)
    (tmp_path/"data/journals/cdj/189.json").write_text("{壞檔")
    assert reading.select_reading(tmp_path,[],"2027-01-01")==[]
    (tmp_path/"data/journals/cdj/189.json").unlink()
    assert reading.select_reading(tmp_path,[],"2027-01-01")==[]


def test_excerpt():
    assert reading.excerpt("原摘要。")=="原摘要。"
    assert reading.excerpt("甲"*100+"。"+"乙"*150)=="甲"*100+"。"
    assert reading.excerpt("甲"*20+"。"+"乙"*150+"，"+"丙"*40)=="甲"*20+"。"+"乙"*150+"，……"
    assert reading.excerpt("甲"*220)=="甲"*200+"……"


def test_public_and_gate(tmp_path):
    fixture = ROOT / "tests/fixtures"
    report, history, library = [json.loads((fixture/name).read_text()) for name in ("report.json","history.json","library.json")]
    store(tmp_path,[fixture_period(189)])
    report=validate_report(report,history,library)
    report["cdjReading"] = reading.select_reading(tmp_path,history,report["date"])
    assert archive_report(report)["cdjReading"]==report["cdjReading"]
    artifact=render(tmp_path,report,history,library)
    assert verify(artifact)==0
    raw=artifact.read_text()
    artifact.write_text(raw.replace("const CDJ_READING = [","const CDJ_READING = [{}",1))
    assert verify(artifact)==1
    bad=copy.deepcopy(report); bad["cdjReading"][0]["authors"]="假造作者"
    artifact=render(tmp_path,bad,history,library)
    assert verify(artifact)==1
    del report["cdjReading"]
    artifact=render(tmp_path,report,history,library)
    assert verify(artifact)==0


def test_full_grid_matrix(page,tmp_path):
    # 依規格測全部組合、全部斷點。真實資料完全不載入。
    fake_editions(tmp_path)
    store(tmp_path,[fixture_period(189)])
    items=reading.select_reading(tmp_path,[],"2027-01-01")
    for briefs in (0,2,3):
        for papers in (0,1,2):
            for count in (0,1,2):
                report=fixture_report(briefs+1,papers,0 if papers==2 and count==1 else 4)
                report["cdjReading"]=items[:count]
                artifact=render_report(tmp_path,report)
                page.goto(artifact.as_uri())
                assert page.locator(".cdj-item").count()==count
                for width in (1280,1000,999,721,720,390,320):
                    page.set_viewport_size({"width":width,"height":900})
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    if count and width>=1000:
                        box=page.locator(".cdj-reading").bounding_box()
                        lead=page.locator(".lead").bounding_box()
                        if papers>=2:
                            assert box["y"]>=lead["y"]+lead["height"]
                        else:
                            assert box["x"]>lead["x"]
                        if papers==1:
                            past=page.locator(".editions").bounding_box()
                            assert abs(past["x"]-box["x"])<1 and past["y"]>=box["y"]+box["height"]


def test_escaping_keyboard_mixed_archive(page,tmp_path):
    store(tmp_path,[fixture_period(189)])
    report=fixture_report(3,1,4)
    items=reading.select_reading(tmp_path,[],"2027-01-01")
    report["cdjReading"]=[{**items[0],"titleZh":"假研究 <script>","pdfUrl":"javascript:alert(1)"},
                          {**items[1],"authors":"","pdfUrl":""},None,7]
    artifact=render_report(tmp_path,report)
    page.unroute("**/*")
    page.route("**/*",lambda route:route.fulfill(status=200,content_type="text/html",body=artifact.read_text())
               if route.request.url==ORIGIN+"/index.html" else route.abort())
    page.goto(ORIGIN+"/index.html")
    assert page.locator(".cdj-item").count()==2
    assert page.locator(".cdj-item h3").first.inner_text()=="假研究 <script>"
    assert not page.locator(".cdj-item a[href^='javascript:']").count()
    assert page.locator(".cdj-authors").count()==1
    assert page.locator(".cdj-authors").inner_text()=="假甲、假乙、假丙 等 4 人"
    summary=page.locator(".cdj-item summary").first
    assert not page.locator(".cdj-item details").first.get_attribute("open")
    summary.focus(); page.keyboard.press("Space")
    assert page.locator(".cdj-item details").first.evaluate("e=>e.open")
    code=items[0]["code"].lower()
    assert page.locator(f"[data-archive={code}]").inner_text()=="典藏這篇季刊"
    click_add(page,"foc-1")
    click_add(page,code)
    page.reload()
    assert page.locator(f"[data-archive={code}]").inner_text()=="✓ 已選入"
    page.locator("#picks-toggle").click()
    page.locator("#picks-send").click()
    assert [r[:2] for r in opened_requests(page)[2]]==[(report["date"],"FOC-1"),(items[0]["issuePubDate"],items[0]["code"])]


def test_generator_records_only_published_and_no_extra_gemini(pipeline):
    import generate_cloud_briefing as generator
    from test_region_backfill import DAY
    store(pipeline.root,[fixture_period(189)])
    generator.main()
    evidence_path=pipeline.root/".grounding"/f"{DAY}.json"
    evidence=json.loads(evidence_path.read_text())
    report=evidence["report"]
    assert len(report["cdjReading"])==2
    assert len(pipeline.calls)==2
    output=json.loads((pipeline.root/"data"/f"{DAY}.json").read_text())
    assert output["cdjReading"]==report["cdjReading"]
    history=json.loads((pipeline.root/"reported_history.json").read_text())
    assert [row for row in history if row.get("kind")==reading.KIND] == reading.history_entries(report["cdjReading"],DAY)
    assert gate(["--evidence",str(evidence_path),str(pipeline.root/"index.html")])==0


@pytest.mark.parametrize("papers,width",[(1,1280),(2,390),(2,1280)])
def test_review_spacing_and_single_card(page,tmp_path,papers,width):
    store(tmp_path,[fixture_period(189)])
    report=fixture_report(3,papers,4)
    items=reading.select_reading(tmp_path,[],"2027-01-02")
    report["cdjReading"]=items if width<1000 or papers==1 else items[:1]
    artifact=render_report(tmp_path,report)
    page.set_viewport_size({"width":width,"height":900})
    page.goto(artifact.as_uri())
    cards=page.locator(".cdj-item")
    if cards.count()==2:
        assert cards.first.evaluate("(e)=>getComputedStyle(e).paddingBottom")=="20px"
        assert cards.last.evaluate("(e)=>getComputedStyle(e).paddingTop")=="20px"
    else:
        grid=page.locator(".cdj-items").bounding_box()
        card=cards.first.bounding_box()
        assert abs(card["x"]-grid["x"])<1
        assert abs(card["width"]-(grid["width"]-24)/2)<1
    assert cards.first.locator("h3").evaluate("(e)=>getComputedStyle(e).marginTop")=="8px"
    actions=cards.first.locator(".cdj-actions")
    assert actions.evaluate("(e)=>getComputedStyle(e).marginTop")=="12px"
    assert actions.evaluate("(e)=>getComputedStyle(e).gap")=="8px"
    summary=cards.first.locator("summary")
    summary.focus()
    assert summary.evaluate("(e)=>getComputedStyle(e).outlineOffset")=="-2px"
    assert summary.evaluate("""(e)=>{const sample=document.createElement('span');sample.style.color='var(--muted)';e.append(sample);const expected=getComputedStyle(sample).color;sample.remove();return getComputedStyle(e,'::before').color===expected;}""")


def test_title_protected_breaks_and_escaping(page,tmp_path):
    artifact=render_report(tmp_path,fixture_report(3,1,4))
    page.goto(artifact.as_uri())
    assert page.evaluate("""() => {
      const terms=["永續","兒少","青銀","反思","共融","共學","共榮","培力","長照","脫貧","在地","賦能","賦權","失智","職涯","偏鄉","少子女","新住民","原住民","非營利","新北市","——"];
      const source='推動現況與永續目標展望 <script>&"'+terms.join('、')+'，服務工作者';
      const e=document.createElement('div');
      e.innerHTML=titleMarkup(source);
      if(e.textContent!==source || e.querySelector('script') || !e.querySelector('wbr')) return false;
      let offset=0;
      for(const node of e.childNodes) {
        if(node.nodeName==='WBR') {
          if(source[offset]==='者') return false;
          for(const term of terms) {
            for(let start=source.indexOf(term);start!==-1;start=source.indexOf(term,start+1)) {
              if(start<offset && offset<start+term.length) return false;
            }
          }
        } else offset+=node.textContent.length;
      }
      return true;
    }""")
