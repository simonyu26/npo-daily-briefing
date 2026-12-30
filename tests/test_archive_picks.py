"""規格 25 PR2：僅假資料、離線 Playwright 路由與 Node，不連 GitHub。"""
import copy
import json
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import archive_item as a
from test_one_sheet import fixture_report
from one_sheet_helpers import ROOT, render_report

KEY = "npo-daily-briefing:picks:v1"
PENDING = "npo-daily-briefing:pending:v1"
ORIGIN = "https://briefing.invalid"
DATE = "2026-12-25"


def fake_report(date=DATE):
    report = fixture_report()
    report["date"] = date
    return report


def route_pages(context, tmp_path, reports):
    pages = {}
    for path, report in reports.items():
        artifact = render_report(tmp_path / path.replace("/", "_"), report)
        pages[path] = artifact.read_text()
    for page in context.pages:
        page.unroute("**/*")
    context.route("**/*", lambda route: route.fulfill(
        status=200, content_type="text/html", body=pages[urlsplit(route.request.url).path])
        if route.request.url.startswith(ORIGIN+"/") and urlsplit(route.request.url).path in pages else route.abort())


def click_add(page, code="foc-1", *, target=None, custom=None, suggestion=None):
    page.locator(f'#front [data-archive="{code}"]').click()
    if target:
        page.locator(f'[data-target="{target}"]').click()
    if suggestion:
        page.locator(f'[data-tag="{suggestion}"]').click()
    if custom is not None:
        page.locator("#modal-custom-tags").fill(custom)
    page.locator("#archive-confirm").click()
    page.wait_for_function("!document.getElementById('tag-modal').open")


def opened_requests(page):
    url = page.evaluate("opened.at(-1)[0]")
    q = parse_qs(urlsplit(url).query)
    assert q["labels"] == ["典藏"]
    blocks = a.parse_batch(q["title"][0], q["body"][0])
    return url, q, [a.parse_batch_block(b) for b in blocks]


def pick(date, code="FOC-1", title="假標題", extra_tags=None, **changes):
    return {"date":date,"code":code,"title":title,"target":"both","extraTags":extra_tags or [],
            "tags":["公益"],"suggestions":["research"],"rev":"fake-"+date,**changes}


def seed(page, rows):
    page.evaluate("(rows)=>{localStorage.setItem(PICKS_KEY,JSON.stringify(rows));refreshArchiveButtons()}",rows)


def test_contract_shared_with_backend():
    fixture = json.loads((ROOT / "tests/fixtures/archive/batch_contract.json").read_text())
    source = (ROOT / "assets/archive-common.js").read_text()
    for case in fixture["cases"]:
        records = [dict(zip(("date","code","target","extraTags"), req)) for req in case["requests"]]
        result = subprocess.run(["node","-e",source+"\nconsole.log(buildArchiveBatchIssueUrl("+json.dumps(records)+"))"],
                                check=True, capture_output=True, text=True)
        q = parse_qs(urlsplit(result.stdout.strip()).query)
        assert q["title"][0] == case["title"]
        assert [list(a.parse_batch_block(b)) for b in a.parse_batch(q["title"][0],q["body"][0])] == case["requests"]
        expected = case["body"].replace("\r\n","\n").replace("donor-trust, donor-trust, mission","donor-trust, mission")
        assert q["body"][0] == expected


def test_add_edit_submit_and_reopen(page, tmp_path):
    route_pages(page.context,tmp_path,{"/index.html":fake_report()})
    page.goto(ORIGIN+"/index.html")
    click_add(page,target="zotero",custom="Donor Trust，cash-transfer、",suggestion="research")
    assert not page.evaluate("opened")
    assert page.locator('#front [data-archive=foc-1]').inner_text()=="✓ 已選入"
    page.locator('#front [data-archive=foc-1]').click()
    assert page.locator("#tag-modal-title").inner_text()=="修改典藏"
    assert page.locator('[data-tag=research]').get_attribute("aria-pressed")=="true"
    assert page.locator("#modal-custom-tags").input_value()=="donor-trust, cash-transfer"
    page.locator("#archive-cancel").click()
    page.locator("#picks-toggle").click()
    assert page.locator(".pick-row").count()==1
    page.locator("#picks-send").click()
    assert page.locator("#tag-modal-title").inner_text()=="在 GitHub 按下 Submit 了嗎？"
    url,q,requests=opened_requests(page)
    assert requests==[(DATE,"FOC-1","zotero",["research","donor-trust","cash-transfer"])]
    assert q["body"][0]==f"date: {DATE}\ncode: FOC-1\ntarget: zotero\ntags: research, donor-trust, cash-transfer"
    assert page.locator(".retry-github").get_attribute("href")==url
    assert page.evaluate("opened.at(-1).slice(1)")==["_blank","noopener"]
    page.locator("#picks-not-yet").click()
    assert page.locator(".pick-row").count()==1
    page.locator("#picks-send").click()
    page.reload()
    page.locator("#picks-toggle").click()
    assert page.locator("#picks-submitted").is_visible()
    page.locator("#picks-submitted").click()
    assert page.locator("#picks-toggle").inner_text()=="典藏清單 0"
    assert page.locator('#front [data-archive=foc-1]').inner_text()=="已送出"
    assert "已典藏" not in page.locator("body").inner_text()
    page.locator('#front [data-archive=foc-1]').click()
    assert page.locator("#tag-modal-title").inner_text()=="再次典藏"


def test_cross_date_storage_events_and_content_replacement(page,tmp_path):
    context=page.context
    old=fake_report("2026-12-24"); new=fake_report(DATE); replacement=copy.deepcopy(new)
    replacement["articles"][0]["titleZh"]="新的假文章"
    route_pages(context,tmp_path,{"/index.html":new,"/archive/2026-12-24.html":old,"/replaced.html":replacement})
    page.goto(ORIGIN+"/index.html")
    other=context.new_page()
    other.add_init_script("window.opened=[]; window.open=(...a)=>opened.push(a)")
    other.goto(ORIGIN+"/archive/2026-12-24.html")
    click_add(page,target="zotero")
    click_add(other,target="both")
    page.wait_for_function("document.querySelector('#picks-toggle').textContent==='典藏清單 2'")
    page.goto(ORIGIN+"/replaced.html")
    page.locator("#picks-toggle").click()
    assert page.locator(".pick-row").count()==2
    assert page.locator(".pick-warning").count()==1
    assert DATE in page.locator(".pick-row").first.inner_text()
    page.locator("#picks-send").click()
    assert opened_requests(page)[2]==[("2026-12-24","FOC-1","both",[])]
    page.locator("#picks-not-yet").click()
    page.locator(".pick-row").first.locator(".pick-edit").click()
    assert page.locator("#modal-item-title").inner_text()=="新的假文章"
    page.locator("#archive-confirm").click()
    assert page.locator(".pick-warning").count()==0
    assert page.evaluate("document.activeElement.classList.contains('pick-edit')")
    page.locator("#picks-send").click()
    assert [r[:2] for r in opened_requests(page)[2]]==[(DATE,"FOC-1"),("2026-12-24","FOC-1")]
    # Change one after send from other tab; confirmation must keep it.
    other.locator('#front [data-archive=foc-1]').click()
    other.locator("#modal-custom-tags").fill("new-tag")
    other.locator("#archive-confirm").click()
    page.locator("#picks-submitted").click()
    assert page.locator(".pick-row").count()==1
    assert "new-tag" in page.locator(".pick-row").inner_text()
    other.close()


def test_corrupt_entries_cdj_and_storage_failure(page,tmp_path):
    route_pages(page.context,tmp_path,{"/index.html":fake_report()})
    page.goto(ORIGIN+"/index.html")
    records=[pick("2026-12-24","CDJ-195-11",title="<script>假名稱</script>"),
             pick("2026-02-30"),pick("2026-12-24","CDJ-195-01"),
             pick("2026-12-24","CDJ-0-1"),pick(DATE,"FOC-2",target="unsafe"),
             pick(DATE,"FOC-3",extra_tags=["中文"]),pick(DATE,"FOC-4")]
    seed(page,records)
    page.reload()
    page.locator("#picks-toggle").click()
    assert page.locator(".pick-row").count()==2
    assert page.locator(".pick-row script").count()==0
    assert "<script>假名稱</script>" in page.locator(".pick-row").first.inner_text()
    assert "公益" in page.locator(".pick-row").first.inner_text()
    page.locator("#picks-close").click()
    page.evaluate("localStorage.setItem(PICKS_KEY,'{oops');refreshArchiveButtons()")
    assert page.locator("#picks-toggle").inner_text()=="典藏清單 0"
    page.evaluate("()=>{Storage.prototype.setItem=()=>{throw Error('quota')}}")
    click_add(page)
    assert page.locator("#picks-toggle").inner_text()=="典藏清單 1"
    page.locator("#picks-toggle").click()
    assert "這台裝置無法記住清單" in page.locator("#tag-modal").inner_text()


def test_limit_length_and_focus(page,tmp_path):
    route_pages(page.context,tmp_path,{"/index.html":fake_report()})
    page.goto(ORIGIN+"/index.html")
    rows=[pick(f"2026-12-{i:02d}",extra_tags=[f"tag{j}"+"a"*35 for j in range(10)]) for i in range(1,21)]
    seed(page,rows)
    page.locator('#front [data-archive=foc-1]').click()
    page.locator("#archive-confirm").click()
    assert "清單已滿" in page.locator("#modal-tag-error").inner_text()
    page.locator("#archive-cancel").click()
    page.locator("#picks-toggle").click()
    assert page.locator(".pick-row").count()==20
    label=page.locator("#picks-send").inner_text()
    assert label.startswith("先送前 ")
    page.locator("#picks-send").click()
    url,_,requests=opened_requests(page)
    k=len(requests)
    assert 0<k<20 and len(url)<=6000
    assert page.evaluate("buildArchiveBatchIssueUrl(readPicks().slice(0,"+str(k+1)+")).length")>6000
    page.locator("#picks-submitted").click()
    assert page.locator(".pick-row").count()==20-k
    page.locator(".pick-row").first.locator(".pick-edit").click()
    page.keyboard.press("Escape")
    assert page.evaluate("document.activeElement.classList.contains('pick-edit')")
    page.locator(".pick-row").first.locator(".pick-remove").click()
    assert page.evaluate("document.activeElement.classList.contains('pick-edit')")
    page.locator("#picks-close").click()
    assert page.evaluate("document.activeElement.id")=="picks-toggle"


def test_twenty_short_items_send_and_composing_enter(page,tmp_path):
    route_pages(page.context,tmp_path,{"/index.html":fake_report()})
    page.goto(ORIGIN+"/index.html")
    opener=page.locator('#front [data-archive=foc-1]')
    opener.click()
    assert page.evaluate("document.activeElement.id")=="tag-modal-title"
    field=page.locator("#modal-custom-tags")
    field.fill("two　 words")
    field.evaluate("(e)=>e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true}))")
    assert page.locator("#tag-modal").evaluate("(e)=>e.open")
    field.press("Enter")
    page.wait_for_function("!document.getElementById('tag-modal').open")
    assert opener.evaluate("(e)=>e===document.activeElement")
    assert page.evaluate("readPicks()[0].extraTags")==["two-words"]
    seed(page,[pick(f"2026-12-{i:02d}") for i in range(1,21)])
    page.locator("#picks-toggle").click()
    page.locator("#picks-send").click()
    assert len(opened_requests(page)[2])==20
    page.keyboard.press("Escape")
    assert len(page.evaluate("readPicks()"))==20
    page.locator("#picks-toggle").click()
    assert page.locator("#picks-submitted").is_visible()


def test_papers_non_objects_and_related_links(page,tmp_path):
    report=fake_report();report["papers"] += [None,"bad",7,[]]
    route_pages(page.context,tmp_path,{"/index.html":report})
    errors=[];page.on("pageerror",lambda error:errors.append(str(error)))
    page.goto(ORIGIN+"/index.html")
    assert page.locator(".paper").count()==3 and not page.locator(".paper [data-archive]").count()
    page.goto(ORIGIN+"/index.html#foc-1")
    assert page.locator(".related-link").first.evaluate("(e)=>getComputedStyle(e).textDecorationLine")=="underline"
    assert not errors


def test_marked_item_clears_when_original_title_returns_and_cross_date_untouched(page,tmp_path):
    original=fake_report()
    replacement=copy.deepcopy(original)
    replacement["articles"][0]["titleZh"]="替代的假題名"
    route_pages(page.context,tmp_path,{"/index.html":original,"/archive/date.html":replacement,
                                     "/different.html":fake_report("2026-12-24")})
    page.goto(ORIGIN+"/index.html")
    click_add(page)
    page.goto(ORIGIN+"/archive/date.html")
    assert page.evaluate("readPicks()[0].changed") is True
    page.goto(ORIGIN+"/different.html")
    assert page.evaluate("readPicks()[0].changed") is True
    page.goto(ORIGIN+"/index.html")
    assert page.evaluate("readPicks()[0].changed") is False
    page.locator("#picks-toggle").click()
    assert page.locator(".pick-warning").count()==0
    page.locator(".pick-remove").click()
    page.wait_for_function("!document.getElementById('tag-modal').open")
    assert page.evaluate("document.activeElement.matches('#masthead h1')")


def test_pending_confirmation_keeps_newer_batch_from_another_tab(page,tmp_path):
    route_pages(page.context,tmp_path,{"/index.html":fake_report()})
    page.goto(ORIGIN+"/index.html")
    click_add(page)
    page.locator("#picks-toggle").click()
    page.locator("#picks-send").click()
    other=page.context.new_page();other.add_init_script("window.opened=[];window.open=(...a)=>opened.push(a)")
    other.goto(ORIGIN+"/index.html")
    other.locator("#picks-toggle").click()
    other.locator("#picks-not-yet").click()
    other.locator("#picks-close").click()
    click_add(other,"foc-2")
    other.locator("#picks-toggle").click()
    other.locator("#picks-send").click()
    page.locator("#picks-submitted").click()
    assert page.evaluate("readPending().length")==2
    assert page.evaluate("readPicks().map(p=>p.code)")==["FOC-2"]
    other.close()


def test_dialog_copy_and_confirmation_title_widths(page, tmp_path):
    originals = fake_report()
    replacement = copy.deepcopy(originals)
    replacement["articles"][0]["titleZh"] = "內容更新的假標題"
    route_pages(page.context, tmp_path, {"/index.html": originals, "/replaced.html": replacement})
    page.goto(ORIGIN+"/index.html")
    page.locator('#front [data-archive=foc-1]').click()
    assert page.locator("#archive-cancel").inner_text() == "取消"
    field = page.locator("#modal-custom-tags")
    for raw, expected in [
        ("公益", "標籤「公益」不能用，請改成小寫英文、數字或連字號。"),
        ("a,,b", "標籤不可為空，請填寫後再試一次。"),
        (",".join(f"tag{i}" for i in range(11)), "最多新增 10 個標籤，請減少後再試一次。"),
    ]:
        field.fill(raw)
        page.locator("#archive-confirm").click()
        assert page.locator("#modal-tag-error").inner_text() == expected
    field.fill("")
    page.evaluate("archivePending.pick.date='invalid'")
    page.locator("#archive-confirm").click()
    assert page.locator("#modal-tag-error").inner_text() == "典藏格式不符，請確認後再試一次。"
    page.locator("#archive-cancel").click()
    click_add(page)
    page.locator("#picks-toggle").click()
    assert page.locator("#picks-close").inner_text() == "關閉"
    page.locator("#picks-send").click()
    title = page.locator("#tag-modal-title")
    for width in (360, 375, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert title.evaluate("(e)=>getComputedStyle(e).letterSpacing") in ("0px", "normal")
        assert title.evaluate("(e)=>{let r=document.createRange();r.selectNodeContents(e);return r.getClientRects().length}") == 1
    page.locator("#picks-not-yet").click()
    page.locator("#picks-close").click()
    page.goto(ORIGIN+"/replaced.html")
    page.locator("#picks-toggle").click()
    assert "請先按「修改」確認內容，才能送出。" in page.locator("#tag-modal").inner_text()
    assert "其他項目仍可送出" not in page.locator("#tag-modal").inner_text()
    assert page.locator("#picks-send").is_disabled()
    page.locator("#picks-close").click()
    click_add(page, "foc-2")
    page.locator("#picks-toggle").click()
    assert "內容已更換的項目須重新確認，其他項目仍可送出。" in page.locator("#tag-modal").inner_text()
    assert page.locator("#picks-send").is_enabled()
