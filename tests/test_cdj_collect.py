import datetime as dt
import io
import json
import subprocess
import sys
from email.message import Message
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_cdj as cdj

FIX = Path(__file__).parent / "fixtures" / "cdj_collect"
ROOT = Path(__file__).resolve().parents[1]
PUBLISH = ROOT / "scripts/publish_cdj.sh"


def render(name, **values):
    return (FIX / f"{name}.html").read_text().format(**values).encode()


class Site:
    def __init__(self):
        self.numbers = list(range(91, 101))
        self.ids = {n: [n * 100 + i for i in range(1, 35 if n == 100 else 3)] for n in self.numbers}
        self.calls = []
        self.failed = set()
        self.missing_dates = set()
        self.bad_dates = {}
        self.no_summary = set()
        self.no_pdf = set()
        self.logs = []
        self.patch = {}

    @staticmethod
    def gno(n):
        return n * 17 + 7

    @staticmethod
    def period(n):
        return {"n": n, "theme": "假議題：假副標" if n % 2 else "假 議題——假副標",
                "month": "2027年01月"}

    def title(self, ident):
        return "社論" if ident % 100 == 1 else f"假篇目 {ident}"

    def get(self, url):
        self.calls.append(url)
        assert "FileLoad" not in url and "gemini" not in url and "Search?" not in url
        if url in self.failed:
            raise cdj.Invalid("連線失敗")
        if url in self.patch:
            return self.patch[url]
        if url == cdj.START:
            return render("list", rows="".join(
                f'<tr><td>{i}</td><td><a href="Period?gno={self.gno(n)}">{self.period(n)["theme"]}</a></td><td></td><td>第{n}期</td><td>{self.period(n)["month"]}</td></tr>'
                for i, n in enumerate(reversed(self.numbers), 1)))
        kind = url.split("?")[0].split("/")[-1]
        _, ident, page = cdj.canonical(url, kind)
        if kind == "Period":
            n = next(n for n in self.ids if self.gno(n) == ident)
            ids = self.ids[n]
            last = (len(ids) + 9) // 10
            rows = "".join(
                f'<tr><td>{i}</td><td><a href="Content?gno={k}">{self.title(k)}</a></td><td>假甲、假乙</td><td>2025/01/02</td><td>1</td></tr>'
                for i, k in enumerate(ids, 1) if (page - 1) * 10 < i <= page * 10)
            pager = '<ul class="cd-pagination">' + "".join(
                f'<li class="active">{j}</li>' if page == j else
                f'<li><a href="/Journal/Period?page={j}&amp;gno={ident}">{j}</a></li>'
                for j in range(1, last + 1))
            pager += (f'<li class="button"><a href="/Journal/Period?page={page+1}&amp;gno={ident}">下一頁</a></li>'
                      if page < last else '<li class="disabled button">下一頁</li>') + "</ul>"
            return render("period", rows=rows, pager=pager, **self.period(n))
        assert kind == "Content"
        n = next(n for n, ids in self.ids.items() if ident in ids)
        pdf_url = f"https://{cdj.HOST}/Journal/FileLoad?no={ident}"
        pdf = "" if ident in self.no_pdf else f'<div class="file_download"><a href="/Journal/FileLoad?no={ident}">假 PDF</a></div>'
        return render("article", title=self.title(ident), **self.period(n),
                      pub_meta="" if ident in self.missing_dates else
                      f'<meta name="citation_publication_date" content="{self.bad_dates.get(ident, "2027/01/31")}">',
                      pdf_meta="" if not pdf else f'<meta name="citation_pdf_url" content="{pdf_url}">',
                      pdf=pdf,
                      body="" if ident in self.no_summary else "<p>匿名摘要，不可印入 log。</p>")

    def add_issue(self, n):
        self.numbers = self.numbers[1:] + [n]
        self.ids[n] = [n * 100 + 1, n * 100 + 2]


@pytest.fixture
def setup(tmp_path):
    site, root, config = Site(), tmp_path / "data", tmp_path / "config.json"
    config.write_text('{"issues":[],"articles":[],"aliases":[]}')
    return site, root, config


def run(setup, day="2026-12-27"):
    site, root, config = setup
    success = cdj.run(root, config, site.get, day, site.logs.append)
    return success, *cdj.load_store(root)


def test_backfill_and_stability(setup):
    site, root, _ = setup
    site.missing_dates.add(10002)
    site.no_summary.add(10003)
    site.no_pdf.add(10004)
    ok, idx, state, files = run(setup)
    assert ok and len(files) == 10 and idx["pendingCount"] == 1
    assert [i["issueNumber"] for i in idx["issues"]] == list(range(100, 90, -1))
    f = files[100]
    assert f["articleCount"] == 34 and f["lastSequence"] == 34
    assert f["pubDate"] == "2027-01-31" and f["articles"][1]["pubDate"] == ""
    assert f["articles"][0]["isEditorial"] and f["articles"][0]["abstractZh"] == ""
    assert f["articles"][2]["abstractZh"] == "" and f["articles"][3]["pdfUrl"] == ""
    assert f["articles"][1]["authors"] == "假甲、假乙"
    assert f["articles"][1]["tags"] == ["社區發展季刊", "假議題"]
    assert files[99]["articles"][1]["tags"] == f["articles"][1]["tags"]
    assert f["articles"][33]["code"] == "CDJ-100-34"
    assert not any(x in "\n".join(site.logs) for x in ("假篇目", "匿名摘要", "假甲", cdj.HOST))
    site.calls.clear()
    site.ids[100][0], site.ids[100][1] = site.ids[100][1], site.ids[100][0]
    ok, idx, state, files = run(setup, "2027-01-04")
    assert ok and idx["pendingCount"] == 0
    assert files[100]["articles"][0]["order"] == 1
    assert files[100]["articles"][0]["code"] == "CDJ-100-2"
    assert state["periods"]["100"]["stable"] == 2
    site.calls.clear()
    ok, idx, _, _ = run(setup, "2027-01-11")
    assert ok and idx["checkedAt"] == "2027-01-11" and site.calls == [cdj.START]
    site.add_issue(101)
    ok, idx, _, files = run(setup, "2027-01-18")
    assert ok and len(files) == 11 and idx["issues"][0]["issueNumber"] == 101


def test_addition_and_previous_unstable(setup):
    site, _, _ = setup
    run(setup)
    site.ids[100].insert(0, 10099)
    site.add_issue(101)
    ok, idx, state, files = run(setup)
    assert ok and idx["pendingCount"] == 2 and state["periods"]["100"]["stable"] == 1
    assert files[100]["articles"][0]["code"] == "CDJ-100-35"
    ok, idx, _, files = run(setup, "2027-01-03")
    assert ok and idx["pendingCount"] == 0 and files[100]["lastSequence"] == 35


def test_same_day_rerun_refreshes_without_advancing_stability(setup):
    site, _, _ = setup
    run(setup)
    # Same identity set reordered: still refresh catalog metadata/order.
    site.ids[100][0], site.ids[100][1] = site.ids[100][1], site.ids[100][0]
    ok, idx, state, files = run(setup)
    assert ok and idx["pendingCount"] == 1
    assert state["periods"]["100"]["stable"] == 1
    assert state["periods"]["100"]["lastStableAt"] == "2026-12-27"
    assert files[100]["articles"][0]["code"] == "CDJ-100-2"


def test_stability_counts_only_observations_at_least_six_days_apart(setup):
    site, _, _ = setup
    run(setup)
    ok, idx, state, files = run(setup, "2027-01-01")  # five days
    assert ok and idx["pendingCount"] == 1
    assert files[100]["fetchedAt"] == "2027-01-01"
    assert state["periods"]["100"]["lastStableAt"] == "2026-12-27"
    ok, idx, state, _ = run(setup, "2027-01-02")  # six days
    assert ok and idx["pendingCount"] == 0
    assert state["periods"]["100"]["stable"] == 2
    assert state["periods"]["100"]["lastStableAt"] == "2027-01-02"
    site.calls.clear()
    assert run(setup, "2027-01-09")[0]
    assert site.calls == [cdj.START]


def test_stability_window_restarts_on_new_article(setup):
    site, _, _ = setup
    run(setup)
    run(setup)
    site.ids[100].append(10099)
    ok, idx, state, files = run(setup, "2027-01-02")
    assert ok and idx["pendingCount"] == 1 and files[100]["lastSequence"] == 35
    assert state["periods"]["100"]["stable"] == 1
    assert state["periods"]["100"]["lastStableAt"] == "2027-01-02"
    assert run(setup, "2027-01-07")[2]["periods"]["100"]["stable"] == 1
    assert run(setup, "2027-01-08")[2]["periods"]["100"]["stable"] == 2


@pytest.mark.parametrize("body", ["匿名裸文字", "<p>匿名摘要第一段</p>匿名摘要第二段"])
def test_bare_abstract_text_stops_issue_and_preserves_prior_snapshot(setup, body):
    site, _, _ = setup
    _, _, original_state, original_files = run(setup)
    # A newly discovered article cannot use cached content: a structural
    # failure in it must stop the entire issue, preserving the last complete copy.
    site.ids[100].append(10099)
    url = cdj.url_for("Content", 10099)
    site.patch[url] = site.get(url).replace(
        "<p>匿名摘要，不可印入 log。</p>".encode(), body.encode())
    ok, idx, state, files = run(setup, "2027-01-03")
    assert ok and idx["pendingCount"] == 1
    assert state["failures"]["100"] == {"category": "manual", "reason": "摘要結構不符"}
    assert files[100] == original_files[100]
    assert state["periods"]["100"] == original_state["periods"]["100"]
    assert "季刊第 100 期：摘要結構不符" in site.logs
    assert not any(x in "\n".join(site.logs) for x in ("匿名裸文字", "匿名摘要第一段", "匿名摘要第二段"))


def test_title_whitespace_unpadded_date_and_br(setup):
    site, _, _ = setup
    url = cdj.url_for("Content", 10002)
    site.patch[url] = (site.get(url)
                       .replace("假篇目 10002".encode(), "假篇目  10002".encode())
                       .replace(b"2027/01/31", b"2027/1/31")
                       .replace("<p>匿名摘要，不可印入 log。</p>".encode(),
                                b"<!-- comment --><p>word<br>next <b>inline</b>.</p><p>second</p>"))
    ok, _, _, files = run(setup)
    assert ok
    article = files[100]["articles"][1]
    assert article["titleZh"] == "假篇目 10002"
    assert article["pubDate"] == "2027-01-31"
    assert article["abstractZh"] == "word\nnext inline.\nsecond"


@pytest.mark.parametrize("failure, reason", [
    (b"<html>not a listing</html>", "列表結構不符"),
    ("short", "列表筆數不符"),
])
def test_list_failure_logs_fixed_reason(setup, failure, reason):
    site, _, _ = setup
    run(setup)
    if failure == "short":
        site.numbers.pop(0)
        failure = site.get(cdj.START)
    site.patch[cdj.START] = failure
    ok, idx, _, _ = run(setup, "2027-01-03")
    assert not ok and idx["checkedAt"] == "2026-12-27"
    assert f"季刊列表：{reason}" in site.logs
    assert "not a listing" not in "\n".join(site.logs)


@pytest.mark.parametrize("defect", ["disappear", "same_count", "duplicate", "page", "http", "date"])
def test_failed_period_does_not_overwrite(setup, defect):
    site, _, _ = setup
    _, _, state, files = run(setup)
    old = files[100]
    if defect == "disappear":
        site.ids[100].pop()
    elif defect == "same_count":
        site.ids[100][-1] = 10099
    elif defect == "duplicate":
        site.ids[100][-1] = site.ids[100][0]
    elif defect == "page":
        site.patch[cdj.url_for("Period", site.gno(100), 2)] = site.get(cdj.url_for("Period", site.gno(100), 1))
    elif defect == "http":
        site.failed.add(cdj.url_for("Period", site.gno(100), 2))
    else:
        site.ids[100].append(10099)
        site.bad_dates[10099] = "2027/01/30"
    site.add_issue(101)
    ok, idx, new_state, new_files = run(setup)
    assert ok and idx["issues"][0]["issueNumber"] == 101
    assert new_state["failures"]["100"]["category"] == ("temporary" if defect == "http" else "manual")
    assert new_files[100] == old and new_state["periods"]["100"] == state["periods"]["100"]


def test_initial_failure_resume_and_deadline(setup):
    site, _, _ = setup
    site.failed.add(cdj.url_for("Period", site.gno(99)))
    ok, idx, state, files = run(setup)
    assert ok and len(files) == 9 and idx["pendingCount"] == 2
    assert state["failures"] == {"99": {"category": "temporary", "reason": "連線失敗"}}
    site.failed.clear()
    site.calls.clear()
    ok, idx, state, files = run(setup, "2027-01-03")
    assert ok and len(files) == 10 and not state["failures"]
    assert not any("gno=" + str(site.gno(98)) in u for u in site.calls)

    def stop(url):
        if url == cdj.START:
            return site.get(url)
        raise cdj.Deadline("軟截止")
    site.add_issue(101)
    _, root, config = setup
    assert cdj.run(root, config, stop, "2027-01-04", site.logs.append)
    idx, _, files = cdj.load_store(root)
    assert len(files) == 10 and idx["pendingCount"] == 1
    assert "時間到，請再手動執行" in site.logs


def test_exclusions_without_site_and_tombstone(setup):
    site, root, config = setup
    run(setup)
    run(setup, "2027-01-03")
    config.write_text(json.dumps({"issues": [99], "articles": [{"issueNumber": 100, "gno": 10002}], "aliases": []}))
    site.failed.add(cdj.START)
    ok, idx, state, files = run(setup, "2027-01-08")
    assert not ok and idx["checkedAt"] == "2027-01-03"
    assert "季刊列表：連線失敗" in site.logs
    assert 99 not in files and not (root / "99.json").exists()
    assert files[100]["articleCount"] == 33 and files[100]["lastSequence"] == 34
    assert state["periods"]["100"]["codes"]["10002"] == 2
    assert "10002" in state["periods"]["100"]["lastSet"]
    assert all(cdj.article_id(a) != 10002 for a in files[100]["articles"])


def test_alias_preserves_code_and_cannot_reuse_removed(setup):
    site, _, config = setup
    run(setup)
    site.ids[100][1] = 10098
    config.write_text(json.dumps({"issues": [], "articles": [], "aliases": [
        {"issueNumber": 100, "fromGno": 10002, "toGno": 10098}]}))
    ok, idx, state, files = run(setup)
    assert ok and files[100]["articles"][1]["code"] == "CDJ-100-2"
    config.write_text(json.dumps({"issues": [], "articles": [{"issueNumber": 100, "gno": 10003}],
                                  "aliases": [{"issueNumber": 100, "fromGno": 10002, "toGno": 10098}]}))
    site.ids[100].remove(10003)
    site.ids[100].append(10099)
    # Editing the alias in a same-day re-run has not counted as a new weekly observation.
    assert state["periods"]["100"]["stable"] == 1
    ok, _, state, files = run(setup)
    assert ok and files[100]["articles"][-1]["code"] == "CDJ-100-35"
    assert state["periods"]["100"]["codes"]["10003"] == 3


@pytest.mark.parametrize("config", ["{}", "invalid", '{"issues":[],"articles":[],"aliases":[{"issueNumber":100,"fromGno":1,"toGno":2},{"issueNumber":100,"fromGno":2,"toGno":1}]}'])
def test_config_fails_closed(setup, config):
    site, root, path = setup
    run(setup)
    before = {p.name: p.read_bytes() for p in root.glob("*.json")}
    path.write_text(config)
    site.calls.clear()
    with pytest.raises(cdj.Invalid):
        run(setup)
    assert not site.calls and before == {p.name: p.read_bytes() for p in root.glob("*.json")}


def test_unreliable_publication_date_rejected(setup):
    site, _, _ = setup
    site.missing_dates.update(site.ids[100])
    ok, idx, _, files = run(setup)
    assert ok and 100 not in files and len(files) == 9
    assert not (setup[1] / "100.json").exists()
    assert 100 not in {i["issueNumber"] for i in idx["issues"]}


@pytest.mark.parametrize("url", [
    "http://cdj.sfaa.gov.tw/Journal/Content?gno=1",
    "https://cdj.sfaa.gov.tw.evil.test/Journal/Content?gno=1",
    "https://cdj.sfaa.gov.tw/Journal/Content?gno=1&gno=2",
    "https://cdj.sfaa.gov.tw/Journal/Content?gno=0",
    "https://cdj.sfaa.gov.tw:443/Journal/Content?gno=1",
    "https://cdj.sfaa.gov.tw/Journal/FileLoad?no=1",
])
def test_bad_urls(url):
    with pytest.raises(cdj.Invalid):
        cdj.canonical(url, "Content")


class Response(io.BytesIO):
    def __init__(self, code=200, body=b"<html/>", location=None):
        super().__init__(body)
        self.code = code
        self.headers = Message()
        self.headers["Content-Type"] = "text/html"
        if location:
            self.headers["Location"] = location

    def getcode(self):
        return self.code


def test_fetch_retry_throttle_redirect_deadline():
    clock = [0.0]
    calls = []
    replies = [Response(502), Response(200), Response(302, location=cdj.START), Response(200)]
    def opener(req, timeout):
        calls.append((clock[0], timeout, req.full_url))
        return replies.pop(0)
    def sleep(seconds):
        clock[0] += seconds
    f = cdj.Fetcher(opener, lambda: clock[0], sleep, lambda x: None)
    assert f.get(cdj.START)
    assert f.get(cdj.START)
    assert [c[0] for c in calls] == [0, 1, 2, 3]
    assert [c[1] for c in calls] == [30] * 4
    clock[0] = cdj.SOFT_LIMIT
    with pytest.raises(cdj.Deadline):
        f.get(cdj.START)
    with pytest.raises(cdj.Invalid):
        f.get(cdj.url_for("FileLoad", 1))
    assert len(calls) == 4


def test_fetch_never_follows_external_redirect():
    calls = []
    def opener(req, timeout):
        calls.append(req.full_url)
        return Response(302, location="https://example.test/Journal/Search")
    f = cdj.Fetcher(opener, lambda: 0, lambda x: None, lambda x: None)
    with pytest.raises(cdj.Invalid):
        f.get(cdj.START)
    assert calls == [cdj.START, cdj.START]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True, capture_output=True).stdout.strip()


@pytest.mark.parametrize("race", ["daily", "config", "journal"])
def test_publish_local_only(tmp_path, race):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    a, b = tmp_path / "a", tmp_path / "b"
    git(tmp_path, "clone", str(remote), str(a))
    git(a, "config", "user.name", "Test")
    git(a, "config", "user.email", "test@example.invalid")
    for p in ("config", "data/journals/cdj"):
        (a / p).mkdir(parents=True)
    (a / "config/cdj_exclusions.json").write_text("{}")
    (a / "data/journals/cdj/index.json").write_text("{}")
    (a / "index.html").write_text("base")
    git(a, "add", ".")
    git(a, "commit", "-m", "base")
    git(a, "push", "origin", "main")
    git(tmp_path, "clone", str(remote), str(b))
    git(b, "config", "user.name", "Test")
    git(b, "config", "user.email", "test@example.invalid")
    changed = {"daily": "index.html", "config": "config/cdj_exclusions.json",
               "journal": "data/journals/cdj/index.json"}[race]
    (b / changed).write_text("race")
    git(b, "add", ".")
    git(b, "commit", "-m", "race")
    git(b, "push", "origin", "main")
    (a / "data/journals/cdj/index.json").write_text("new journal")
    (a / "index.html").write_text("local untracked change")
    # A dirty tracked unrelated worktree would block rebase; CI uses a clean
    # checkout apart from the staged journal data. Revert the local edit.
    git(a, "restore", "index.html")
    result = subprocess.run(["bash", str(PUBLISH)], cwd=a, capture_output=True, text=True)
    git(b, "fetch", "origin", "main")
    if race == "daily":
        assert result.returncode == 0
        assert git(b, "show", "origin/main:index.html") == "race"
        assert git(b, "show", "origin/main:data/journals/cdj/index.json") == "new journal"
    else:
        assert result.returncode != 0 and git(b, "rev-parse", "origin/main") == git(b, "rev-parse", "HEAD")
    assert "index.json" not in result.stdout and "race" not in result.stdout


def set_config(path, **updates):
    data = {"issues": [], "articles": [], "aliases": []}
    data.update(updates)
    path.write_text(json.dumps(data))


def simulated_backfill(site):
    # Reproduce the two reported shapes and date disagreement with completely
    # synthetic article keys, titles, abstracts and PDF keys.
    site.numbers = list(range(187, 197))
    site.ids = {n: [n * 1000 + i for i in range(1, (31 if n == 194 else 30 if n == 189 else 3))]
                for n in site.numbers}
    original_period = site.period

    def period(n):
        value = original_period(n)
        if n == 194:
            value["month"] = "2026年06月"
        if n == 189:
            value["month"] = "2025年03月"
        return value

    site.period = period
    site.title = lambda ident: f"假篇目 {ident}"
    for ident in site.ids[194]:
        site.bad_dates[ident] = "2026/06/30"
    for ident in site.ids[189]:
        site.bad_dates[ident] = "2025/03/31"
    site.bad_dates[site.ids[189][1]] = "2025/03/25"
    # No real article text: use anonymous repeated paragraphs and headings.
    variants = [
        "<h1>假章節</h1>" * 7 + ("<p>" + "匿名文字" * 60 + "</p>") * 24
        + "<ul><li>假清單</li></ul>" * 9,
        "<p>匿名文字</p>" * 6 + "<h3>假小節</h3>" * 4,
    ]
    for ident, body in zip((site.ids[194][0], site.ids[194][9]), variants):
        url = cdj.url_for("Content", ident)
        site.patch[url] = site.get(url).replace("<p>匿名摘要，不可印入 log。</p>".encode(), body.encode())


def test_manual_backfill_reproduces_both_periods_and_recovers(setup):
    site, root, config = setup
    simulated_backfill(site)
    summaries = []
    assert cdj.run(root, config, site.get, "2026-12-29", site.logs.append, summaries.append)
    index, state, files = cdj.load_store(root)
    assert len(files) == 8 and index["pendingCount"] == 3
    assert set(state["failures"]) == {"194", "189"}
    assert state["failures"]["194"] == {"category": "manual", "reason": "摘要結構不符"}
    assert state["failures"]["189"] == {"category": "manual", "reason": "出版日需人工確認"}
    for n in (194, 189):
        assert not (root / f"{n}.json").exists()
        assert n not in {i["issueNumber"] for i in index["issues"]}
        assert state["periods"][str(n)]["stable"] == 0
        assert state["periods"][str(n)]["codes"] == {}
    assert "| 194 | 待人工處理 | 摘要結構不符 |" in summaries[-1]
    assert "| 189 | 待人工處理 | 出版日需人工確認 |" in summaries[-1]
    assert "待人工處理：2 期" in summaries[-1]

    first, tenth = site.ids[194][0], site.ids[194][9]
    set_config(config, bibliographyOnly=[{"issueNumber": 194, "gno": key} for key in (first, tenth)],
               issuePublicationDates={"189": "2025-03-31"})
    assert cdj.run(root, config, site.get, "2026-12-29", site.logs.append, summaries.append)
    index, state, files = cdj.load_store(root)
    assert len(files) == 10 and index["pendingCount"] == 1 and state["failures"] == {}
    assert files[194]["articleCount"] == 30
    for i in (0, 9):
        a = files[194]["articles"][i]
        assert a["code"] == f"CDJ-194-{i+1}"
        assert a["bibliographyOnly"] is True and a["abstractZh"] == "" and a["pdfUrl"]
        assert a["pubDate"] == "2026-06-30" and a["order"] == i + 1
    assert sum(a.get("bibliographyOnly", False) for a in files[194]["articles"]) == 2
    assert files[194]["articles"][1]["abstractZh"]
    assert files[189]["articleCount"] == 29 and files[189]["pubDate"] == "2025-03-31"
    assert files[189]["articles"][1]["pubDate"] == "2025-03-25"
    assert all(a["pubDate"] == "2025-03-31" for i, a in enumerate(files[189]["articles"]) if i != 1)
    assert "待人工處理：0 期" in summaries[-1]
    assert not any(x in "\n".join(site.logs + summaries) for x in ("假篇目", "匿名文字", "匿名摘要", cdj.HOST))


def test_bibliography_exception_key_not_order_and_still_validates_metadata(setup):
    site, _, config = setup
    site.ids[100][1], site.ids[100][2] = site.ids[100][2], site.ids[100][1]
    target = 10002
    url = cdj.url_for("Content", target)
    site.patch[url] = site.get(url).replace("<p>匿名摘要，不可印入 log。</p>".encode(), b"<h3>fake</h3>")
    set_config(config, bibliographyOnly=[{"issueNumber": 100, "gno": target}])
    ok, _, _, files = run(setup)
    assert ok and files[100]["articles"][2]["bibliographyOnly"]
    assert not files[100]["articles"][1].get("bibliographyOnly")
    # The exception only skips the abstract, not metadata or another article.
    site.patch[url] = site.patch[url].replace(b"2027/01/31", b"2027/02/31")
    site.no_pdf.add(target)
    # Direct parse proves the metadata still fails even when the cached
    # bibliography snapshot would be reused by the collector.
    period = cdj.parse_list(site.get(cdj.START))[0]
    item = files[100]["articles"][2]
    with pytest.raises(cdj.Invalid, match="出版日標記不符"):
        cdj.parse_article(site.patch[url], period, item, bibliography_only=True)
    other_url = cdj.url_for("Content", 9902)
    # A gno from a different issue cannot authorize its unknown structure.
    site.patch[other_url] = site.get(other_url).replace("<p>匿名摘要，不可印入 log。</p>".encode(), b"<h3>fake</h3>")
    _, root, _ = setup
    new_root = root.parent / "new"
    assert cdj.run(new_root, config, site.get, "2026-12-29")
    _, state, files = cdj.load_store(new_root)
    assert 99 not in files and state["failures"]["99"]["reason"] == "摘要結構不符"


@pytest.mark.parametrize("override", ["2025-2-28", "2025-02-29", "2025-03-31T00:00:00", 20250331, None])
def test_invalid_manual_dates_fail_before_fetch(setup, override):
    site, _, config = setup
    set_config(config, issuePublicationDates={"189": override})
    with pytest.raises(cdj.Invalid):
        run(setup)
    assert not site.calls


def test_override_wrong_month_or_unlisted_issue_remains_strict(setup):
    site, root, config = setup
    site.bad_dates[10002] = "2027/01/30"
    site.bad_dates[9902] = "2027/01/30"
    set_config(config, issuePublicationDates={"100": "2027-02-01"})
    ok, index, state, files = run(setup)
    assert ok and not {100, 99} & files.keys()
    assert all(state["failures"][str(n)]["reason"] == "出版日需人工確認" for n in (100, 99))
    assert not (root / "100.json").exists() and not (root / "99.json").exists()
    set_config(config, issuePublicationDates={"100": "2027-01-31"})
    ok, _, state, files = run(setup)
    assert ok and 100 in files and 99 not in files
    assert files[100]["articles"][1]["pubDate"] == "2027-01-30"
    assert files[100]["pubDate"] == "2027-01-31"
    assert set(state["failures"]) == {"99"}
    # Reject a silent change of the already confirmed issue day.
    set_config(config, issuePublicationDates={"100": "2027-01-30"})
    ok, _, state, new_files = run(setup, "2027-01-03")
    assert ok and state["failures"]["100"]["reason"] == "出版日需人工確認"
    assert new_files[100] == files[100]


def test_override_cannot_mask_wrong_month_source_date(setup):
    site, _, config = setup
    site.bad_dates[10002] = "2027/02/01"
    set_config(config, issuePublicationDates={"100": "2027-01-31"})
    ok, _, state, files = run(setup)
    assert ok and 100 not in files and state["failures"]["100"]["reason"] == "出版日需人工確認"


def test_failure_state_migration_partial_summary_and_recovery(setup):
    site, root, config = setup
    run(setup)
    # Existing version-1 state has no failures field.
    state_file = root / "state.json"
    old = json.loads(state_file.read_text())
    old.pop("failures")
    state_file.write_text(json.dumps(old))
    assert cdj.load_store(root)[1]["failures"] == {}
    site.failed.add(cdj.url_for("Period", site.gno(100), 2))
    site.add_issue(101)
    summaries = []
    assert cdj.run(root, config, site.get, "2027-01-03", site.logs.append, summaries.append)
    _, state, _ = cdj.load_store(root)
    assert state["failures"]["100"] == {"category": "temporary", "reason": "連線失敗"}
    assert state["periods"]["100"] == old["periods"]["100"]
    assert "| 100 | 暫時未完成 | 連線失敗 |" in summaries[-1]
    assert "暫時未完成：1 期" in summaries[-1]
    site.failed.clear()
    assert cdj.run(root, config, site.get, "2027-01-04", site.logs.append, summaries.append)
    assert not cdj.load_store(root)[1]["failures"]


@pytest.mark.parametrize("mode", ["list_http", "list_structure", "all_http", "all_parse"])
def test_overall_failure_remains_nonzero_cli_and_summary(setup, monkeypatch, tmp_path, mode):
    site, root, config = setup
    if mode == "list_http":
        site.failed.add(cdj.START)
    elif mode == "list_structure":
        site.patch[cdj.START] = b"<p>fake broken list</p>"
    elif mode == "all_http":
        site.failed.update(cdj.url_for("Period", site.gno(n)) for n in site.numbers)
    else:
        site.patch.update({cdj.url_for("Period", site.gno(n)): b"<p>fake broken period</p>"
                           for n in site.numbers})
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(cdj, "Fetcher", lambda: site)
    monkeypatch.setattr(sys, "argv", ["collect_cdj.py", "--root", str(root), "--config", str(config)])
    assert cdj.main() == 2  # Workflow publishes safely staged removals, then fails.
    assert "整體失敗" in summary.read_text()
    assert "fake broken" not in summary.read_text()
    assert not list(root.glob("[0-9]*.json"))
    if mode.startswith("all"):
        assert len(cdj.load_store(root)[1]["failures"]) == 10


def test_partial_cli_success_and_corrupt_state_stops(setup, monkeypatch, tmp_path):
    site, root, config = setup
    site.failed.add(cdj.url_for("Period", site.gno(99)))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(cdj, "Fetcher", lambda: site)
    monkeypatch.setattr(sys, "argv", ["collect_cdj.py", "--root", str(root), "--config", str(config)])
    assert cdj.main() == 0
    assert "| 99 | 暫時未完成 | 連線失敗 |" in summary.read_text()
    assert "整體失敗" not in summary.read_text()
    assert not (root / "99.json").exists()
    state_path = root / "state.json"
    state = json.loads(state_path.read_text())
    state["failures"]["99"]["reason"] = "不允許的假摘要"
    state_path.write_text(json.dumps(state))
    site.calls.clear()
    assert cdj.main() == 1 and not site.calls
    assert "不允許的假摘要" not in summary.read_text()
