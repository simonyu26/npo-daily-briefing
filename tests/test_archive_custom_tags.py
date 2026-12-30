"""Offline tests for issue #25; the report, Git vault and API are all fixtures/fakes."""
import html
import json
import re
import subprocess
import urllib.parse

import pytest

from scripts import archive_item as a
from one_sheet_helpers import render_report
from test_archive import ROOT, body, fake_issue, git, queue_env, setup


DATE = '2026-12-10'
TITLE = f'典藏 {DATE} FOC-1'


def request(tags, code='FOC-1', target='both'):
    return body(code=code, target=target) + '\ntags: ' + tags


@pytest.mark.parametrize('raw,expected', [
    ('a, b ,a, c-2', ['a', 'b', 'c-2']),
    ('x' * 40, ['x' * 40]),
    (','.join(['a'] * 10), ['a']),
])
def test_optional_tags_crlf_order_and_boundaries(raw, expected):
    assert a.parse_request(TITLE, body()) == (DATE, 'FOC-1', 'both', [])
    assert a.parse_request(TITLE, request(raw).replace('\n', '\r\n')) == (DATE, 'FOC-1', 'both', expected)


@pytest.mark.parametrize('raw', [
    '', ' ', 'A', 'two words', '公益', 'tag_one', 'a\t', 'a,\tb', 'a,　b',
    'a,', 'a,,b', ',a', 'x' * 41, ','.join(['a'] * 11),
    '-a', 'a-', 'a--b', 'a/b', 'a\nb', 'a\ntags: b', 'a\nextra: b',
    'a\x00', 'a\r',
])
@pytest.mark.parametrize('target', ['both', 'zotero'])
def test_invalid_tags_rejected_before_any_client_or_write(raw, target, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    def forbidden():
        pytest.fail('invalid tags must not construct a client')
    issue = fake_issue(1, content=request(raw, target=target))
    assert a.process_issue(issue, {'EXCLUDED_ITEMS': '[]'}, forbidden, forbidden) == '標籤格式不符，未處理'
    assert not list(tmp_path.iterdir())
    assert capsys.readouterr().out == ''


def archive(s, tags, code='FOC-1', target='both', zotero=None):
    return a.archive(f'典藏 {DATE} {code}', request(tags, code, target), s.data.parent, [],
                     s.factory, lambda: zotero or s.zotero)


def note_and_moc(s):
    folder = s.worker / a.FOLDER
    notes = list(folder.glob(f'{DATE}_*.md'))
    assert len(notes) == 1
    return notes[0].read_text(), (folder / '總導覽.md').read_text()


@pytest.mark.parametrize('code', ['FOC-1', 'REF-1A'])
@pytest.mark.parametrize('wiki', [False, True])
def test_new_item_tags_in_all_four_outputs(setup, code, wiki):
    s = setup
    catalog = s.seed / a.FOLDER / '總導覽.md'
    if wiki:
        catalog.write_text(re.sub(r'^- \*\*\[OLD-1\].*$', '- [[既有筆記]]（2026-12-01）',
                                  catalog.read_text(), flags=re.M))
        git(s.seed, 'add', '.')
        git(s.seed, 'commit', '-m', 'fake wiki format')
        git(s.seed, 'push', 'origin', 'main')
    before = catalog.read_text()
    report = s.data / f'{DATE}.json'
    original = report.read_bytes()
    zotero = a.Zotero('fake-key', '123')
    captured = []
    zotero.find = lambda item: None
    zotero.attach_pdf = lambda *args: (False, '無開放 PDF')
    zotero.api.request = lambda *args: (captured.append(args) or {'successful': {'0': {'key': 'FAKE1'}}}, {})
    tags = ['governance', 'teaching', 'npo-2']
    assert 'Zotero 已建立' in archive(s, 'teaching, governance, npo-2, teaching', code, zotero=zotero)
    note, moc = note_and_moc(s)
    assert a.frontmatter(note)['tags'] == tags
    assert all(note.count(f'[[{tag}]]') == 1 for tag in tags)
    additions = a.catalog_additions(before, moc)
    assert len(additions) == 1
    assert all(additions[0].count(f'`{tag}`') == 1 for tag in tags)
    assert ('obsidian://open' in additions[0]) is not wiki
    assert len(captured) == 1 and captured[0][:2] == ('POST', '/items')
    assert captured[0][2][0]['tags'] == [{'tag': tag} for tag in tags]
    assert report.read_bytes() == original


@pytest.mark.parametrize('target', ['both', 'zotero'])
def test_existing_zotero_not_modified(setup, target):
    s = setup
    item, _ = a.load_item(s.data.parent, DATE, 'FOC-1')
    s.zotero.items = [{**item, 'tags': ['existing-tag'], 'zotero_key': 'EXISTING'}]
    old = json.dumps(s.zotero.items)
    result = archive(s, 'new-tag', target=target)
    assert result.endswith('Zotero 已存在，沿用原項目；既有 Zotero 標籤未變更')
    assert json.dumps(s.zotero.items) == old and s.zotero.created == 0
    if target == 'both':
        note, moc = note_and_moc(s)
        assert a.frontmatter(note)['tags'] == ['governance', 'new-tag']
        assert '`new-tag`' in moc
        head = git(s.worker, 'rev-parse', 'HEAD')
        assert archive(s, 'another-tag') == '已典藏過，未重複加入'
        assert git(s.worker, 'rev-parse', 'HEAD') == head
        assert note_and_moc(s) == (note, moc)
    else:
        assert not s.commands and not s.api.prs
    assert json.dumps(s.zotero.items) == old
    assert archive(s, 'governance', target='zotero') == 'Zotero 已存在，沿用原項目'


def test_zotero_only_new_item_and_invalid_queue_does_not_block_next(setup, monkeypatch, capsys):
    s = setup
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    s.api.issues = [
        fake_issue(1, content=request('PRIVATE-invalid')),
        fake_issue(2, content=request('research, governance, research', target='zotero')),
    ]
    a.main(queue_env(1), s.factory, lambda: s.zotero)
    assert s.api.messages == [(1, '標籤格式不符，未處理'), (2, 'Zotero 已建立')]
    assert s.zotero.items[0]['tags'] == ['governance', 'research']
    assert len(s.zotero.items) == 1 and not s.commands
    assert 'PRIVATE-invalid' not in capsys.readouterr().out


def open_report(page, tmp_path, report):
    artifact = render_report(tmp_path, report)
    page.goto(artifact.as_uri())


def opened_requests(page):
    result = []
    for url, target, features in page.evaluate('opened'):
        assert target == '_blank' and features == 'noopener'
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        result.extend(a.parse_batch_block(block) for block in a.parse_batch(query['title'][0], query['body'][0]))
    return result


@pytest.mark.parametrize('code,own,parent,expected', [
    ('FOC-1', None, ['governance', 'governance'], ['governance']),
    ('REF-1A', None, ['governance'], ['governance']),
    ('REF-1A', ['ref-tag', 'ref-tag'], ['governance'], ['ref-tag']),
    ('REF-1A', [], [], ['strategy', 'innovation']),
    ('FOC-1', None, [], ['strategy', 'innovation']),
])
def test_same_fixture_modal_base_tags_equal_actual_note(setup, tmp_path, page, code, own, parent, expected):
    s = setup
    path = s.data / f'{DATE}.json'
    report = json.loads(path.read_text())
    report['articles'][0]['tags'] = parent
    if own is not None:
        report['articles'][0]['refs'][0]['tags'] = own
    path.write_text(json.dumps(report))
    open_report(page,tmp_path/'generated',report)
    page.locator(f'#front [data-archive="{code.lower()}"]').click()
    displayed = page.locator('#modal-base-tags .tag-chip').all_text_contents()
    page.locator('#archive-confirm').click()
    page.locator('#picks-toggle').click()
    page.locator('#picks-send').click()
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(page.evaluate('opened[0][0]')).query)
    assert query['title'][0] == '典藏 批次 1 則'
    block, = a.parse_batch(query['title'][0], query['body'][0])
    assert block == body(code=code)
    assert a.parse_batch_block(block) == (DATE,code,'both',[])
    a.archive(f'典藏 {DATE} {code}', block, s.data.parent, [], s.factory, lambda: s.zotero)
    assert displayed == a.frontmatter(note_and_moc(s)[0])['tags'] == s.zotero.items[0]['tags'] == expected


def test_modal_all_entries_cancel_confirm_and_fixed_report_date(setup, tmp_path, page):
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    report['articles'][0]['suggestedTags'] = [{'tag':'research','reason':'fake reason'}, {'tag':'BAD','reason':'invalid'}]
    open_report(page,tmp_path/'generated',report)
    main = page.locator('#front [data-archive=foc-1]')
    main.click()
    assert page.locator('#tag-modal').evaluate('(e)=>e.open') and not page.evaluate('opened')
    assert page.locator('[data-tag=research]').get_attribute('aria-pressed') == 'false'
    assert not page.locator('[data-tag=BAD]').count()
    assert 'fake reason' not in page.locator('#tag-modal').inner_text()
    page.locator('#archive-cancel').click()
    assert not page.locator('#tag-modal').evaluate('(e)=>e.open') and not page.evaluate('opened')
    main.click()
    page.locator('[data-tag=research]').click()
    page.locator('#modal-custom-tags').fill('governance, research, teaching')
    page.evaluate("BRIEFING_META.date='2026-12-11'")
    page.locator('#archive-confirm').click()
    page.evaluate("confirmTagModal(); BRIEFING_META.date='2026-12-10'")
    page.locator('#front [data-archive=ref-1a]').click()
    page.locator('[data-target=zotero]').click()
    page.locator('#modal-custom-tags').fill('governance')
    page.locator('#archive-confirm').click()
    page.locator('#picks-toggle').click()
    page.locator('#picks-send').click()
    page.locator('#picks-submitted').click()
    page.locator('#front [data-read=ref-1a]').click()
    page.locator('#article [data-archive=ref-1a]').click()
    assert page.locator('#tag-modal').evaluate('(e)=>e.open')
    assert page.locator('[data-target=zotero]').get_attribute('aria-pressed') == 'true'
    page.locator('[data-target=both]').click()
    page.locator('#archive-confirm').click()
    page.locator('[data-picks-toggle]').click()
    page.locator('#picks-send').click()
    assert opened_requests(page) == [
        (DATE,'FOC-1','both',['research','teaching']),
        (DATE,'REF-1A','zotero',[]),
        (DATE,'REF-1A','both',[]),
    ]


def test_invalid_frontend_keeps_input_and_modal_open(setup, tmp_path, page):
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    open_report(page,tmp_path/'generated',report)
    values = ["a,,b","a\t","a\n","a--b","公益","x"*41,
              ",".join(f"tag{i}" for i in range(11))]
    for raw, expected in [('A','a'),('two words','two-words'),('a,','a'),('a,　b','a, b')]:
        assert page.evaluate("(v)=>collectExtraTags([],[],v).normalized",raw)==expected
    for value in values:
        assert page.evaluate("(v)=>!!collectExtraTags([],[],v).error",value)
        if "\n" in value:
            # Native one-line input strips LF; pure validator still rejects it.
            continue
        page.locator('#front [data-archive=foc-1]').click()
        entry = page.locator('#modal-custom-tags')
        entry.fill(value)
        page.locator('#archive-confirm').click()
        assert page.locator('#tag-modal').evaluate('(e)=>e.open') and entry.input_value()==value
        assert page.locator('#modal-tag-error').inner_text() and not page.evaluate('opened')
        page.locator('#archive-cancel').click()
    page.locator('#front [data-archive=foc-1]').click()
    page.locator('#modal-custom-tags').fill(','.join(['same-tag']*11))
    page.locator('#archive-confirm').click()
    page.locator('#picks-toggle').click()
    page.locator('#picks-send').click()
    assert opened_requests(page)[0][-1] == ['same-tag']


def test_modal_accessible_focus_and_local_invalid_tag(setup, tmp_path, page):
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    open_report(page,tmp_path/'generated',report)
    opener = page.locator('#front [data-archive=foc-1]')
    opener.focus()
    opener.press('Enter')
    assert page.evaluate("document.activeElement.id") == 'tag-modal-title'
    value = '<img src=x onerror=alert(1)>'
    page.locator('#modal-custom-tags').fill(value)
    page.locator('#archive-confirm').click()
    assert page.locator('#tag-modal').evaluate('(e)=>e.open') and not page.evaluate('opened')
    assert value in page.locator('#modal-tag-error').inner_text()
    assert page.locator('#modal-tag-error img').count()==0
    page.keyboard.press('Escape')
    page.wait_for_function("!document.getElementById('tag-modal').open")
    page.wait_for_function("document.activeElement.dataset.archive==='foc-1'")
