"""Specification 25 PR 1, using only offline fake report and browser."""
import json
import re

import pytest

import generate_cloud_briefing as g
from one_sheet_helpers import ROOT, render_report, copy_template

FIXTURE = ROOT / "tests/fixtures/one_sheet/report.json"


def fixture_report(articles=4, papers=3, refs=8):
    report = json.loads(FIXTURE.read_text())
    report["articles"] = report["articles"][:articles]
    report["papers"] = report["papers"][:papers]
    for article in report["articles"]:
        article["refs"] = article["refs"][:refs]
        refs -= len(article["refs"])
    return report


def fake_editions(directory):
    data, archive = directory / "data", directory / "archive"
    data.mkdir(parents=True, exist_ok=True)
    archive.mkdir(parents=True, exist_ok=True)
    for day in range(15, 25):
        date = f"2026-12-{day}"
        fixture = fixture_report(2, 0, 0)
        fixture["date"] = date
        (data / f"{date}.json").write_text(json.dumps(fixture), encoding="utf-8")
        (archive / f"{date}.html").write_text("<html>假過刊</html>")
    (data / "2026-12-24.json").write_text("{壞檔")
    (archive / "2026-12-23.html").unlink()
    (data / "2026-12-22.json").write_text("[]")
    (data / "2026-12-25.json").write_text(json.dumps({"date":"2026-12-25","articles":[]}))
    (archive / "2026-12-25.html").touch()


def render_fixture(tmp_path, articles=4, papers=3, refs=8, past=True):
    if past:
        fake_editions(tmp_path)
    return render_report(tmp_path, fixture_report(articles, papers, refs))


def test_headline_valid_dates_tie_and_editions(tmp_path):
    report = fixture_report()
    assert g.headline_article(report["articles"])["code"] == "FOC-2"
    for item, value in zip(report["articles"], ("2026-02-30", None, "2026-2-01", "2026-01-01")):
        item["pubDate"] = value
    assert g.headline_article(report["articles"])["code"] == "FOC-4"
    fake_editions(tmp_path)
    editions = g.recent_editions(tmp_path, "2026-12-21")
    assert [item["date"] for item in editions] == [f"2026-12-{day}" for day in (20,19,18,17)]
    editions = g.recent_editions(tmp_path, "2026-12-26")
    assert [item["date"] for item in editions] == [f"2026-12-{day}" for day in (21,20,19,18)]
    assert all(set(item) == {"date","weekday","title","url","topic"} for item in editions)
    assert all(item["title"] == "社區參與如何重新分配決策權" and item["url"] == f'archive/{item["date"]}.html' for item in editions)


@pytest.mark.parametrize("suffix", ["js","css"])
def test_exact_inline_asset_and_missing_or_duplicate_markers(tmp_path, suffix):
    template = copy_template(tmp_path)
    path = tmp_path / "assets" / f"archive-common.{suffix}"
    original = path.read_text()
    start, end = f"/* __ARCHIVE_COMMON_{suffix.upper()}_START__ */", f"/* __ARCHIVE_COMMON_{suffix.upper()}_END__ */"
    output = g.render_html_template(template,fixture_report(),[])
    assert output.split(start)[1].split(end)[0] == "\n"+original+"\n"
    raw = template.read_text()
    for modified in (raw.replace(start,""),raw.replace(end,end+end),raw.replace(start,"").replace(end,end+start)):
        template.write_text(modified)
        with pytest.raises(ValueError,match="標記"):
            g.render_html_template(template,fixture_report(),[])


@pytest.mark.parametrize("suffix", ["js","css"])
@pytest.mark.parametrize("reserved", ["</script", "</body>", "<title>", "const ARTICLES =", "</style"])
def test_asset_reserved_markers_rejected(tmp_path,suffix,reserved):
    template = copy_template(tmp_path)
    path = tmp_path / "assets" / f"archive-common.{suffix}"
    path.write_text(path.read_text() + f"\n/* {reserved} */")
    with pytest.raises(ValueError,match="保留字"):
        g.render_html_template(template,fixture_report(),[])


def assert_layout(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    wrong = page.evaluate("""() => Array.from(document.querySelectorAll('a,button,summary,input')).filter(e=>e.getClientRects().length).filter(e=>{
      const r=e.getBoundingClientRect();return r.width<43.99||r.height<43.99||
      r.left<-.5||r.right>innerWidth+.5;
    }).map(e=>[e.textContent,e.getBoundingClientRect().width,e.getBoundingClientRect().height])""")
    assert not wrong, wrong
    assert page.evaluate("""() => Array.from(document.querySelectorAll('h1,h2,h3,p,a,button,summary,span,strong,li,time,input')).filter(e=>e.getClientRects().length).every(e=>{
      const size=parseFloat(getComputedStyle(e).fontSize);
      return [12,13,14,16,20,24,34].includes(size) ||
        (size===18 && innerWidth<=720 && e.matches('#article .deck,#article .point-body,#article .abstract-zh'));
    })""")
    assert page.evaluate("""() => Array.from(document.querySelectorAll('h1,h2,h3,p,a,button,summary,span,strong,li,time')).filter(e=>e.getClientRects().length).every(e=>e.scrollWidth<=e.clientWidth+1||getComputedStyle(e).display==='inline')""")


@pytest.mark.parametrize("scheme",["light","dark"])
@pytest.mark.parametrize("width",[1280,1000,999,800,721,720,390,320])
def test_responsive_front_article_dialog(page,tmp_path,width,scheme):
    file=render_fixture(tmp_path)
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.set_viewport_size({"width":width,"height":800})
    page.emulate_media(color_scheme=scheme)
    page.goto(file.as_uri())
    assert page.locator(".lead [data-read]").get_attribute("data-read")=="foc-2"
    assert page.locator("#front > section").evaluate_all("(es)=>es.map(e=>e.classList[0])")==["lead","papers","briefs","refs","editions"]
    assert page.locator("#front .ref:visible").count()==6
    assert page.locator(".header-pattern").is_visible()==(width>720)
    assert_layout(page)
    assert page.evaluate("""() => {
      const s=getComputedStyle(document.documentElement);
      const linear=x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4;
      const lum=k=>s.getPropertyValue(k).trim().slice(1).match(/../g).map(x=>linear(parseInt(x,16)/255)).reduce((a,b,i)=>a+b*[.2126,.7152,.0722][i],0);
      return [['--ink','--card'],['--ink','--sky'],['--ink','--tag'],['--muted','--card'],['--muted','--sky'],['--muted','--page'],['--note','--card'],['--plum','--card'],['--plum','--plum-light'],['--on-plum','--plum'],['--area-ink','--area']].every(([a,b])=>(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05)>=4.5);
    }""")
    page.locator(".lead [data-read]").click()
    assert_layout(page)
    page.locator("#article [data-archive]").click()
    assert page.locator("#tag-modal").is_visible()
    assert_layout(page)
    page.keyboard.press("Escape")
    assert not errors
    assert not page.locator("canvas,script[src],link[rel=stylesheet]").count()


@pytest.mark.parametrize("counts,expected",[((1,0,0,False),["lead"]),((2,1,0,True),["lead","papers","briefs","editions"]),((4,0,6,True),["lead","briefs","refs","editions"]),((4,3,8,True),["lead","papers","briefs","refs","editions"])])
def test_varied_counts_and_past_position(page,tmp_path,counts,expected):
    file=render_fixture(tmp_path,*counts)
    page.goto(file.as_uri())
    assert page.locator("#front > section").evaluate_all("(es)=>es.map(e=>e.classList[0])")==expected
    assert not page.locator("h2:empty").count()
    assert not page.locator("[data-archive^=pap-]").count()
    if "editions" in expected:
        past=page.locator(".editions").bounding_box()
        lead=page.locator(".lead").bounding_box()
        assert (past["x"]>lead["x"])==(counts[0]==4)
    if counts[0]==1:
        assert page.locator(".lead").bounding_box()["width"]==page.locator("#front").bounding_box()["width"]-50
    assert_layout(page)


def test_navigation_keyboard_scroll_hash_past_and_expansion(page,tmp_path):
    file=render_fixture(tmp_path)
    page.set_viewport_size({"width":390,"height":640})
    page.goto(file.as_uri())
    assert page.locator(".lead .title-link").get_attribute("href")=="#foc-2"
    assert "國際（補位）" in page.locator(".briefs").inner_text()
    assert "今日日本來源無新文章，由國際補位" in page.locator(".briefs").inner_text()
    assert page.locator("#grounding-shortfall").inner_text()=="今日測試少篇說明"
    assert "今日已排除 1 筆" in page.locator("#grounding-exclusions").inner_text()
    assert page.locator(".editions a").first.get_attribute("href")=="archive/2026-12-21.html"
    page.locator(".more-refs").click()
    assert page.locator(".ref:visible").count()==8
    assert page.evaluate("document.activeElement.id")=="front-title-ref-4a"
    trigger=page.locator("#front-title-ref-2a")
    trigger.scroll_into_view_if_needed()
    trigger.focus()
    before=page.evaluate("scrollY")
    trigger.press("Enter")
    assert page.url.endswith("#ref-2a") and page.evaluate("document.activeElement.id")=="article-title"
    fold=page.locator("#article summary").first
    fold.focus()
    fold.press("Enter")
    assert page.locator("#article details").first.get_attribute("open") is not None
    page.locator("#article .next").press("Enter")
    page.locator("#article .next").press("Enter")
    page.locator("#article [data-back]").first.press("Enter")
    page.wait_for_function("!document.getElementById('front').hidden")
    assert abs(page.evaluate("scrollY")-before)<=2
    assert page.evaluate("document.activeElement.id")=="front-title-ref-2a"
    trigger.click()
    page.go_back()
    assert page.locator("#front").is_visible()
    page.goto(file.as_uri()+"#foc-1")
    assert page.locator("#article").is_visible()
    page.locator("#article [data-back]").first.click()
    assert page.url==file.as_uri() and page.locator("#front").is_visible()
    page.goto(file.as_uri()+"#not-a-code")
    assert page.locator("#front").is_visible()
    snapshot=tmp_path/"archive"/"2026-12-26.html"
    snapshot.write_bytes(file.read_bytes())
    page.goto(snapshot.as_uri())
    assert page.locator(".editions a").first.get_attribute("href")=="2026-12-21.html"


def test_safe_long_titles_and_optional_details(page,tmp_path):
    report=fixture_report()
    item=report["articles"][1]
    title='跨語系非營利組織的經驗 "' + '<!--<script> </script> <script> ' + "非常長的標題"*14
    item["shortTitle"]=item["titleZh"]=title
    item["url"]="javascript:alert(1)"
    artifact=render_report(tmp_path,report)
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.set_viewport_size({"width":320,"height":640})
    page.goto(artifact.as_uri())
    assert page.locator(".lead .title-link").inner_text()==title
    assert page.locator(".lead h3").evaluate("(e)=>getComputedStyle(e).fontSize")=="24px"
    assert_layout(page)
    page.locator(".lead .title-link").click()
    assert page.locator("#article-title").inner_text()==title
    assert not page.locator("#article .article-top a").count()
    assert page.locator(".quote[lang=en]").count()==1
    assert "中譯：這是關於社區參與的虛構引文。" in page.locator("#article").inner_text()
    page.goto(artifact.as_uri()+"#pap-1")
    assert page.locator(".abstracts > section").count()==1 and not page.locator("#article details").count()
    assert not page.locator("#article [data-archive]").count()
    assert not page.get_by_text("作者不詳").count()
    page.goto(artifact.as_uri()+"#ref-1a")
    assert page.locator(".abstracts h2").inner_text()=="AI 依標題整理，原文未附公開摘要"
    assert not errors


def test_public_provenance_and_missing_papers(tmp_path):
    from scripts.public_archive_data import archive_report
    report=fixture_report()
    del report["papers"]
    public=archive_report(report)
    assert [(a["sourceRegion"],a["isBackfill"]) for a in public["articles"]]==[("intl",False),("tw",False),("jp",False),("intl",True)]
    output=render_report(tmp_path,report).read_text()
    assert "const PAPERS = [];" in output
    assert 'const ARTICLES = [' in output


def test_styles_are_tokenized():
    template=(ROOT/"daily_template_v2.html").read_text()
    css=template.split("<style>",1)[1].split("</style>",1)[0]
    components=css.split("* {box-sizing",1)[1]+(ROOT/"assets/archive-common.css").read_text()
    assert not re.search(r"(?<![\w-])#[0-9a-f]{3,8}\b",components,re.I)
    assert not re.search(r"(?:rgb|hsl)a?\(",components,re.I)
    assert "box-shadow" not in components and not re.search(r"(?m)^\s*order\s*:",components)


def test_archive_target_persists_after_reload(page,tmp_path):
    file=render_fixture(tmp_path,1,0,0,False)
    page.goto(file.as_uri())
    page.locator(".lead [data-archive]").click()
    page.locator("[data-target=zotero]").click()
    page.locator("#archive-confirm").click()
    page.reload()
    page.locator(".lead [data-archive]").click()
    assert page.locator("[data-target=zotero]").get_attribute("aria-pressed")=="true"
    assert page.locator("[data-target=both]").get_attribute("aria-pressed")=="false"


def test_review_front_dates_academic_mark_and_title_breaks(page,tmp_path):
    report=fixture_report(3,3,4)
    report["date"]="2026-12-25"
    report["articles"][0]["pubDate"]="2025-12-22"
    editions=[{"date":"2026-12-24","weekday":"星期四","title":"假過刊","url":"archive/2026-12-24.html"},
              {"date":"2025-12-24","weekday":"星期三","title":"去年假過刊","url":"archive/2025-12-24.html"}]
    (tmp_path/"data").mkdir()
    (tmp_path/"archive").mkdir()
    for edition in editions:
        past=fixture_report(1,0,0)
        past.update(date=edition["date"],weekday=edition["weekday"])
        (tmp_path/"data"/f'{edition["date"]}.json').write_text(json.dumps(past),encoding="utf-8")
        (tmp_path/edition["url"]).write_text("<html>假過刊</html>")
    file=render_report(tmp_path,report)
    page.set_viewport_size({"width":1280,"height":800})
    page.goto(file.as_uri())
    assert page.locator("#masthead-date").inner_text()=="2026 年 12 月 25 日 星期五"
    assert page.locator("#masthead-date").get_attribute("datetime")=="2026-12-25"
    assert page.locator(".lead .meta time").inner_text()=="12/24"
    assert page.locator(".brief .meta time").first.inner_text()=="2025/12/22"
    assert page.locator(".editions time").all_inner_texts()==["12/24（四）","2025/12/24（三）"]
    assert page.locator(".academic-mark span").all_inner_texts()==["學","術"]
    assert page.locator(".academic-mark").evaluate("(e)=>getComputedStyle(e).writingMode")=="horizontal-tb"
    assert abs(page.locator(".academic-mark").bounding_box()["height"]-page.locator(".academic-body").bounding_box()["height"])<1
    assert page.locator(".academic-mark span").first.bounding_box()["y"]<page.locator(".academic-mark span").last.bounding_box()["y"]
    assert page.locator(".ref .publication").first.inner_text().replace("\u00a0"," ")=="Fixture Journal 2025"
    assert page.evaluate("""() => {
      const e=document.createElement("div");
      e.innerHTML=titleMarkup("測試（括號）「引號」『書名』【標籤】〈標題〉《標題》(測試)，。！？：；");
      return Array.from(e.querySelectorAll("wbr")).every(w=>!/[（「『【〈《(]$/.test(w.previousSibling.textContent)&&!/^[）」』】〉》)，。、：；？！]/.test(w.nextSibling.textContent));
    }""")


@pytest.mark.parametrize("width",[1280,390,320])
def test_review_article_buttons_folds_and_abstracts(page,tmp_path,width):
    file=render_fixture(tmp_path)
    page.set_viewport_size({"width":width,"height":800})
    page.goto(file.as_uri())
    assert not page.locator(".lead [data-archive]").evaluate("(e)=>e.classList.contains('primary')")
    page.locator(".lead [data-read]").click()
    assert page.locator("#article-title").evaluate("(e)=>getComputedStyle(e).outlineStyle")=="none"
    archive=page.locator(".article-actions [data-archive]")
    assert not archive.evaluate("(e)=>e.classList.contains('primary')")
    next_button=page.locator(".article-actions .next")
    assert archive.inner_text()=="典藏"
    assert not next_button.evaluate("(e)=>e.classList.contains('primary')||e.classList.contains('secondary')")
    a,b=archive.bounding_box(),next_button.bounding_box()
    assert abs(a["y"]-b["y"])<1 and 0<=b["x"]-a["x"]-a["width"]<=9
    assert page.locator("#article .fold-count").all_inner_texts()==["4 段","2 篇"]
    page.goto(file.as_uri()+"#ref-1b")
    quote=page.locator(".abstracts .quote")
    assert quote.evaluate("(e)=>getComputedStyle(e).fontSize")=="16px"
    assert quote.evaluate("(e)=>getComputedStyle(e).borderLeftWidth")=="2px"
    assert page.locator("#article .fold-count").all_inner_texts()==["3 段","1 篇"]
    page.goto(file.as_uri()+"#ref-1a")
    assert abs(page.locator(".abstracts").bounding_box()["width"]-page.locator("#article-title").bounding_box()["width"])<1
    page.goto(file.as_uri()+"#ref-4b")
    assert page.locator(".article-actions .next").inner_text()=="看完，回頭版"
    page.goto(file.as_uri()+"#pap-1")
    assert not page.locator(".article-actions [data-archive]").count()
    assert page.locator(".article-actions .next").count()==1


@pytest.mark.parametrize("invalid",["公益","A"*41])
def test_review_short_dialog_error_is_not_under_sticky_actions(page,tmp_path,invalid):
    file=render_fixture(tmp_path,3,3,4)
    page.set_viewport_size({"width":320,"height":420})
    page.goto(file.as_uri())
    page.locator(".lead [data-archive]").click()
    page.locator("#modal-custom-tags").fill(invalid)
    page.locator("#archive-confirm").click()
    assert page.evaluate("document.activeElement.id")=="modal-custom-tags"
    assert page.locator("#modal-tag-error").inner_text()
    assert page.locator("#tag-modal").evaluate("(e)=>parseFloat(getComputedStyle(e).scrollPaddingBottom)")>=136
    dialog=page.locator("#tag-modal").bounding_box()
    actions=page.locator(".dialog-actions").bounding_box()
    for selector in ["#modal-tag-error","#modal-custom-tags"]:
        box=page.locator(selector).bounding_box()
        assert dialog["y"]<=box["y"] and box["y"]+box["height"]<=actions["y"], (selector,box,actions)


def reading_fixture(tmp_path):
    """Long but wholly fictional paragraphs for line wrapping and screenshot QA."""
    report = fixture_report()
    article = report["articles"][1]
    article["tldr"] = "虛構社區合作計畫以定期討論、公開決策與跨組織協作建立參與機制；團隊以居民的回饋調整服務流程，並觀察制度設計是否能支持長期合作。"
    for i, point in enumerate(article["bullets"], 1):
        point["text"] += "這是一項匿名的教學示例，並非真實個案。團隊記錄各階段的決策與回饋，確認參與者能理解下一步的安排，並持續檢視流程是否符合原先共同設定的目標。"
        point["quote"] = ("This fictional observation illustrates how community members can participate in decisions. "
                          "The example team records feedback, discusses alternatives, and reviews the process at each stage.")
        point["quoteZh"] = "這段虛構引句的中譯示例，用來檢查長文換行與閱讀間距。"
    ref = article["refs"][1]
    ref["abstractZh"] = "這是一篇虛構的研究摘要，描述社區組織如何以透明流程支持共同決策。匿名觀察資料只用於測試版面；研究示例說明跨部門合作、資訊共享與回饋如何配合。"
    ref["abstractOrig"] = (
        "This fictional study examines the relationship between shared decision making, transparent information, "
        "and community participation. It describes an imaginary framework for small organizations that plan "
        "services with residents, record feedback, and review implementation at regular intervals. "
        "The simulated results illustrate how a longer English abstract wraps within the reading column. "
        "The text is synthetic and not a report of real research, people, or organizations. "
        "The discussion emphasizes the importance of distinguishing observed findings from interpretation. "
        "Additional sentences provide enough content to test wrapping, spacing, and the reading width on a phone."
    )
    return render_report(tmp_path, report)


def style_number(page, selector, prop):
    return page.locator(selector).first.evaluate(f"(e)=>parseFloat(getComputedStyle(e).{prop})")


def gap_between(first, second):
    a,b=first.bounding_box(),second.bounding_box()
    return b["y"]-a["y"]-a["height"]


def assert_reading_column(page, width, content):
    card=page.locator("#article").bounding_box()
    reading=page.locator(".article-reading").bounding_box()
    inset=style_number(page,"#article","paddingLeft")+style_number(page,"#article","borderLeftWidth")
    expected_width=min(760, card["width"]-2*inset)
    assert card["width"]==min(1216,width-(32 if width<=720 else 64))
    assert reading["width"]==pytest.approx(expected_width,abs=0.1)
    assert reading["x"]==pytest.approx(card["x"]+(card["width"]-reading["width"])/2,abs=0.1)
    for selector in [".article-top","#article-title",content,".related",".article-actions"]:
        box=page.locator(selector).bounding_box()
        assert box["x"]==pytest.approx(reading["x"],abs=0.1)
        assert box["width"]==pytest.approx(reading["width"],abs=0.1)
    for quote in page.locator("#article .quote").all():
        box=quote.bounding_box()
        assert box["x"]==pytest.approx(reading["x"],abs=0.1)
        assert box["width"]==pytest.approx(reading["width"] if width<=720 else min(640,reading["width"]),abs=0.1)
        assert quote.evaluate("(e)=>parseFloat(getComputedStyle(e).paddingLeft)")==16
        assert quote.evaluate("(e)=>parseFloat(getComputedStyle(e).borderLeftWidth)")==2


def assert_folds(page):
    for summary in page.locator("#article details > summary").all():
        summary.click()
    assert page.locator("#article details[open]").count()==2
    first,second=page.locator("#article details").all()
    assert first.bounding_box()["x"]==pytest.approx(second.bounding_box()["x"],abs=0.1)
    assert first.bounding_box()["width"]==pytest.approx(second.bounding_box()["width"],abs=0.1)
    assert gap_between(first,second)==pytest.approx(0,abs=0.1)
    for selector in ["#article summary", "#article details > div", "#article details p",
                     "#article .related-link", "#article .related-link span"]:
        assert style_number(page,selector,"fontSize")==16
        assert style_number(page,selector,"lineHeight")==pytest.approx(25.6,abs=0.1)
    assert style_number(page,"#article .fold-count","fontSize")==14
    assert_layout(page)


@pytest.mark.parametrize("width",[1280,721,720,390,320])
def test_single_column_large_type_reading(page,tmp_path,width):
    file=reading_fixture(tmp_path)
    mobile=width<=720
    page.set_viewport_size({"width":width,"height":800})
    page.goto(file.as_uri())
    assert style_number(page,"#front .lead .deck","fontSize")==16
    assert style_number(page,"#front .brief .deck","fontSize")==14
    assert style_number(page,"#front .paper .deck","fontSize")==14
    page.locator("#front .lead [data-read]").click()

    assert_reading_column(page,width,".article-flow")
    for selector, size, lineheight in [
        ("#article-title",24 if mobile else 34,1.4),
        ("#article .deck",18 if mobile else 20,1.9),
        (".article-flow .point-body",18 if mobile else 20,1.9),
        (".article-flow h2",20 if mobile else 24,1.5),
        (".orig-title",16,1.6), (".article-flow .quote",16,1.6),
    ]:
        assert style_number(page,selector,"fontSize")==size
        assert style_number(page,selector,"lineHeight")==pytest.approx(size*lineheight,abs=0.1)
    flow=page.locator(".article-flow")
    assert flow.evaluate("(e)=>getComputedStyle(e).columnCount")=="auto"
    assert flow.evaluate("(e)=>getComputedStyle(e).columnRuleStyle")=="none"
    points=flow.locator("li").all()
    for point in points:
        assert point.locator("h2").count()==1
        assert gap_between(point.locator("h2"),point.locator(".point-body"))==pytest.approx(8,abs=0.1)
        assert gap_between(point.locator(".point-body"),point.locator(".quote").first)==pytest.approx(12,abs=0.1)
    for a,b in zip(points,points[1:]):
        assert gap_between(a.locator(".quote").last,b.locator("h2"))==pytest.approx(32 if mobile else 40,abs=0.1)
    assert_folds(page)

    page.goto(file.as_uri()+"#ref-2b")
    assert_reading_column(page,width,".abstracts")
    chinese,english=page.locator(".abstracts > section").all()
    assert chinese.locator("h2").inner_text()=="中文摘要"
    assert english.locator("h2").inner_text()=="Abstract"
    assert chinese.bounding_box()["x"]==pytest.approx(english.bounding_box()["x"],abs=0.1)
    assert chinese.bounding_box()["width"]==pytest.approx(english.bounding_box()["width"],abs=0.1)
    assert gap_between(chinese,english)>=0
    assert style_number(page,".abstracts h2","fontSize")==20
    abstract_size=18 if mobile else 20
    assert style_number(page,".abstract-zh","fontSize")==abstract_size
    assert style_number(page,".abstract-zh","lineHeight")==pytest.approx(abstract_size*1.9,abs=0.1)
    assert style_number(page,".abstracts .quote","fontSize")==16
    assert style_number(page,".abstracts .quote","lineHeight")==pytest.approx(25.6,abs=0.1)
    abstract=page.locator(".abstracts").bounding_box()
    heading=chinese.locator("h2").bounding_box()
    assert heading["y"]-abstract["y"]-style_number(page,".abstracts","borderTopWidth")==pytest.approx(24 if mobile else 32,abs=0.1)
    assert_folds(page)

    # Same typography applies to the new-paper view, with no accidental
    # paper-archiving control or empty fold from the previous version.
    page.goto(file.as_uri()+"#pap-1")
    assert style_number(page,".abstract-zh","fontSize")==abstract_size
    assert not page.locator("#article [data-archive]").count()
    assert_layout(page)
