"""Offline browser helpers; no external page, real GitHub or Gemini."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import generate_cloud_briefing as generator

ROOT = Path(__file__).resolve().parents[1]


def copy_template(directory, name="daily_template_v2.html"):
    directory.mkdir(parents=True, exist_ok=True)
    template = directory / name
    shutil.copyfile(ROOT / "daily_template_v2.html", template)
    shutil.copytree(ROOT / "assets", directory / "assets", dirs_exist_ok=True)
    return template


def render_report(directory, report, history=None):
    template = copy_template(directory)
    artifact = directory / "index.html"
    artifact.write_text(generator.render_html_template(template, report, history or []), encoding="utf-8")
    return artifact


@pytest.fixture(scope="session")
def browser():
    api = pytest.importorskip("playwright.sync_api", reason="未安裝 Playwright")
    with api.sync_playwright() as playwright:
        chromium = shutil.which("chromium") or shutil.which("chromium-browser")
        managed = playwright.chromium.executable_path
        path = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or (managed if Path(managed).is_file() else chromium)
        if not path or not Path(path).is_file() or subprocess.run([path, "--version"], capture_output=True).returncode != 0:
            pytest.skip("未安裝 Chromium，瀏覽器測試略過")
        instance = playwright.chromium.launch(executable_path=path, headless=True, args=["--no-sandbox"])
        yield instance
        instance.close()


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width":1280,"height":800})
    p = context.new_page()
    p.route("**/*", lambda route: route.continue_() if route.request.url.startswith(("file:", "data:")) else route.abort())
    p.add_init_script("window.opened = []; window.open = (...args) => { window.opened.push(args); };")
    yield p
    context.close()
