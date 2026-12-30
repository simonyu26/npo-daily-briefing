"""週報停止頁與每日晨報入口：僅以離線假資料驗證。"""
from bs4 import BeautifulSoup

from one_sheet_helpers import ROOT
from test_one_sheet import render_fixture


def test_weekly_retirement_notice_preserves_links():
    page = BeautifulSoup((ROOT / "weekly.html").read_text(), "html.parser")
    assert page.h1.get_text() == "週報已停止更新，請看每日晨報與過刊"
    assert [(a["href"], a.get_text()) for a in page.select("a")] == [
        ("index.html", "每日晨報與過刊"),
        ("archive/weekly-2026-w45.html", "2026 年第 45 週，留作紀錄"),
    ]


def test_generated_homepage_does_not_link_weekly(tmp_path):
    html = render_fixture(tmp_path).read_text()
    assert "weekly.html" not in html
    assert "weekly-2026-w45" not in html
