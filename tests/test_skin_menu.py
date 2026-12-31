"""規格 25 PR 5：所有頁面／過刊皆由離線假晨報產生。"""
import json
import re

import pytest

import generate_cloud_briefing as g
from one_sheet_helpers import ROOT, render_report, copy_template
from test_one_sheet import fixture_report, fake_editions, assert_layout

KEY = "npo-daily-briefing:skin:v1"
LONG_TOPIC = "財務管理與永續商業模式"


def edition_fixture(tmp_path):
    fake_editions(tmp_path)
    for day, topic in ((21, "週五｜" + LONG_TOPIC), (20, "週四｜公益治理 <測試>"), (19, None), (18, 123)):
        path = tmp_path / "data" / f"2026-12-{day}.json"
        report = json.loads(path.read_text())
        report["topic"] = topic
        path.write_text(json.dumps(report), encoding="utf-8")
    return render_report(tmp_path, fixture_report(3, 2, 6))


def load_mock(page, artifact, *, body_script=True):
    html = artifact.read_text()
    if not body_script:
        html = re.sub(r"(<body>.*?)<script>.*?</script>", r"\1", html, flags=re.S)
    page.route("https://briefing.invalid/**", lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html))
    page.goto("https://briefing.invalid/index.html")


def skin(page):
    return page.locator("html").get_attribute("data-skin")


def test_skin_source_and_three_identical_variable_names(tmp_path):
    template = copy_template(tmp_path)
    html = g.render_html_template(template, fixture_report(), [])
    start, end = "/* __SKIN_JS_START__ */", "/* __SKIN_JS_END__ */"
    source = (ROOT / "assets/skin.js").read_text()
    assert html.count(start) == html.count(end) == 1
    assert html.index(start) < html.index(end) < html.index("<style>")
    assert html.split(start)[1].split(end)[0] == "\n" + source + "\n"
    css = html.split("<style>")[1].split("</style>")[0]
    groups = [re.search(r':root\[data-skin="' + variant + r'"\]\s*\{([^}]+)\}', css).group(1) for variant in ("sea","sky","space")]
    names = [set(re.findall(r"(--[a-z-]+):", block)) for block in groups]
    assert names[0] == names[1] == names[2]
    assert "--muted:#4f4a46" in groups[1] and "--sea:#fffdf8" in groups[1]
    assert "prefers-color-scheme" not in css
    template.write_text(template.read_text().replace(start, ""))
    with pytest.raises(ValueError, match="標記"):
        g.render_html_template(template, fixture_report(), [])


def test_past_topic_retains_missing_and_bad_values(page, tmp_path):
    artifact = edition_fixture(tmp_path)
    items = g.recent_editions(tmp_path, "2026-12-26")
    assert [item["topic"] for item in items] == ["週五｜" + LONG_TOPIC, "週四｜公益治理 <測試>", "", ""]
    page.goto(artifact.as_uri())
    topics = page.locator(".edition-topic")
    assert topics.all_inner_texts() == [LONG_TOPIC, "公益治理 <測試>"]
    assert page.locator(".edition-link").count() == 4
    assert not page.locator(".edition-topic 測試").count()


@pytest.mark.parametrize("width",[1280,1000,721,720,390,320])
@pytest.mark.parametrize("choice",["sea","sky","space"])
def test_explicit_skins_layout_and_contrast(page,tmp_path,width,choice):
    artifact=edition_fixture(tmp_path)
    page.set_viewport_size({"width":width,"height":800})
    # Deliberately choose the opposite system theme.
    page.emulate_media(color_scheme="light" if choice == "space" else "dark")
    page.goto(artifact.as_uri())
    select=page.get_by_role("combobox",name="背景")
    select.select_option(choice)
    assert skin(page) == choice
    assert select.bounding_box()["height"] >= 44
    assert page.locator(".header-pattern").is_visible() == (width>720)
    if width<=720:
        a,b=select.bounding_box(),page.locator("#picks-toggle").bounding_box()
        assert abs(a["width"]-b["width"])<1 and abs(a["y"]-b["y"])<1
    assert_layout(page)
    assert page.evaluate("""() => {
      const s=getComputedStyle(document.documentElement);
      const linear=x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4;
      const lum=k=>s.getPropertyValue(k).trim().slice(1).match(/../g).map(x=>linear(parseInt(x,16)/255)).reduce((a,b,i)=>a+b*[.2126,.7152,.0722][i],0);
      return [['--ink','--card'],['--ink','--sky'],['--ink','--tag'],['--muted','--card'],['--muted','--sky'],['--muted','--page'],['--note','--card'],['--plum','--card'],['--plum','--plum-light'],['--on-plum','--plum'],['--area-ink','--area']].every(([a,b])=>(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05)>=4.5);
    }""")
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == ("dark" if choice=="space" else "light")
    page.locator(".lead [data-read]").click()
    assert_layout(page)
    page.locator("#article [data-archive]").click()
    assert page.locator("#tag-modal").is_visible()
    assert_layout(page)
    assert page.locator("#modal-custom-tags").evaluate("(e) => getComputedStyle(e).color") == page.locator("#tag-modal").evaluate("(e) => getComputedStyle(e).color")


def test_persistence_auto_storage_and_print(page,tmp_path):
    artifact=edition_fixture(tmp_path)
    page.emulate_media(color_scheme="light")
    load_mock(page,artifact)
    assert skin(page)=="sea"
    select=page.locator("#skin-select")
    select.select_option("sky")
    page.reload()
    assert skin(page)=="sky" and select.input_value()=="sky"
    page.goto("https://briefing.invalid/archive/2026-12-26.html")
    assert skin(page)=="sky"
    other=page.context.new_page()
    load_mock(other,artifact)
    other.locator("#skin-select").select_option("space")
    page.wait_for_function("document.documentElement.dataset.skin==='space'")
    assert select.input_value()=="space"
    page.emulate_media(media="print")
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme")=="light"
    assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--ink').trim()")=="#2f2a26"
    assert not select.is_visible() and not page.locator("#picks-toggle").is_visible()
    assert not page.locator("button:visible, .btn:visible").count()
    page.emulate_media(media="screen",color_scheme="dark")
    select.select_option("auto")
    assert skin(page)=="space" and page.evaluate(f"localStorage.getItem('{KEY}')") is None
    page.emulate_media(color_scheme="light")
    page.wait_for_function("document.documentElement.dataset.skin==='sea'")
    other.evaluate("localStorage.clear()")
    page.wait_for_function("document.getElementById('skin-select').value==='auto'")
    page.evaluate(f"localStorage.setItem('{KEY}', 'invalid')")
    page.reload()
    assert skin(page)=="sea" and select.input_value()=="auto"


def test_early_apply_and_unavailable_storage(page,tmp_path):
    artifact=edition_fixture(tmp_path)
    page.emulate_media(color_scheme="dark")
    load_mock(page,artifact,body_script=False)
    assert skin(page)=="space" and page.locator("#front").inner_html()==""
    page.unroute("https://briefing.invalid/**")
    page.add_init_script("Object.defineProperty(window,'localStorage',{get(){throw new Error('blocked')}})")
    load_mock(page,artifact)
    assert skin(page)=="space"
    page.locator("#skin-select").select_option("sky")
    assert skin(page)=="sky"
    assert page.locator(".lead").is_visible()


def test_eight_references_print_without_changing_screen_state(page, tmp_path):
    artifact = render_report(tmp_path, fixture_report(4, 3, 8))
    page.goto(artifact.as_uri())
    assert page.locator("#skin-select").get_attribute("autocomplete") == "off"
    assert page.locator(".ref:visible").count() == 6
    assert page.locator(".ref[hidden]").count() == 2
    page.emulate_media(media="print")
    assert page.locator(".ref:visible").count() == 8
    assert page.locator(".ref[hidden]").count() == 2
    assert page.locator(".section-label").first.evaluate(
        "(e) => getComputedStyle(e, '::before').printColorAdjust"
    ) == "exact"
    page.emulate_media(media="screen")
    assert page.locator(".ref:visible").count() == 6
