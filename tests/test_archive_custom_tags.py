"""Offline tests for issue #25; the report, Git vault and API are all fixtures/fakes."""
import html
import json
import re
import subprocess
import urllib.parse

import pytest

from scripts import archive_item as a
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


def run_template(report, actions):
    """Execute the real renderer, Modal and issue URL functions in Node, without a browser or network."""
    template = (ROOT / 'daily_template_v2.html').read_text()
    def section(start, end):
        pos = template.index(start)
        return template[pos:template.index(end, pos)]
    shim = '''
const nodes = {}, opened = [];
let checked = [];
const document = {
    activeElement: null,
    getElementById(id) {
        if (!nodes[id]) {
            const classes = new Set();
            nodes[id] = {id,innerHTML:"",textContent:"",value:"",style:{},isConnected:true,
                focus:()=>{document.activeElement=nodes[id];},
                classList:{add:x=>classes.add(x),remove:x=>classes.delete(x),contains:x=>classes.has(x)},
                addEventListener:(event, fn)=>{nodes[id][event]=()=>fn({currentTarget:nodes[id]});}};
        }
        return nodes[id];
    },
    querySelectorAll:()=>checked.map(value=>({value}))
};
const window = {__SAVE_REGISTRY:{},open:url=>opened.push(url)};
function openObsidianModalWithPayload(itemPayload) { window.__OBS_MODAL_DATA={itemPayload}; }
const report = ''' + json.dumps(report) + ''';
let activeMeta = {date:report.date}, ARTICLES=report.articles, curArtIdx=0;
'''
    program = shim + '\n'.join([
        section('function escapeHtml(', 'function getWeekdayIdFromDate('),
        section('function archiveBaseTags(', 'function openObsidianModalWithPayload('),
        section('function splitHeadingAndBody(', 'function renderServerlessFallback('),
        section('function buildArchiveIssueUrl(', 'function renderAll() {'),
        section('function renderAll() {', 'function hitTest('),
        section('document.getElementById("obs-modal-sync-btn").addEventListener("click", event => {', '\n\n  window.addEventListener'),
        'renderAll();',
        actions,
    ])
    result = subprocess.run(['node', '-e', program], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize('code,own,parent,expected', [
    ('FOC-1', None, ['governance', 'governance'], ['governance']),
    ('REF-1A', None, ['governance'], ['governance']),
    ('REF-1A', ['ref-tag', 'ref-tag'], ['governance'], ['ref-tag']),
    ('REF-1A', [], [], ['strategy', 'innovation']),
    ('FOC-1', None, [], ['strategy', 'innovation']),
])
def test_same_fixture_modal_base_tags_equal_actual_note(setup, code, own, parent, expected):
    s = setup
    path = s.data / f'{DATE}.json'
    report = json.loads(path.read_text())
    report['articles'][0]['tags'] = parent
    if own is not None:
        report['articles'][0]['refs'][0]['tags'] = own
    path.write_text(json.dumps(report))
    result = run_template(report, f'''
handleSaveClick("reg_{code}", "both", "status");
confirmTagModal(false);
console.log(JSON.stringify({{base:nodes["modal-base-tags"].innerHTML, url:opened[0]}}));
''')
    displayed = [html.unescape(value) for value in re.findall(r'<span class="tag-chip"[^>]*>(.*?)</span>', result['base'])]
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(result['url']).query)
    assert query['body'][0] == body(code=code)
    a.archive(query['title'][0], query['body'][0], s.data.parent, [], s.factory, lambda: s.zotero)
    assert displayed == a.frontmatter(note_and_moc(s)[0])['tags'] == s.zotero.items[0]['tags'] == expected


def test_modal_all_entries_cancel_confirm_and_fixed_report_date(setup):
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    report['articles'][0]['suggestedTags'] = [{'tag': 'research', 'reason': 'fake reason'}]
    result = run_template(report, '''
const inspect = () => nodes["tag-modal"].classList.contains("show");
const input = () => nodes["modal-custom-tags"];
handleSaveClick("reg_FOC-1", "both", "status");
const suggested = nodes["modal-sug-list"].innerHTML;
const before = inspect() && opened.length===0;
closeTagModal(); confirmTagModal(true);
const canceled = !inspect() && opened.length===0;
handleSaveClick("reg_FOC-1", "both", "status");
checked=["research"]; input().value="governance, research, teaching";
activeMeta.date="2026-12-11";
confirmTagModal(true); confirmTagModal(true);
activeMeta.date=report.date;
checked=[]; handleSaveClick("reg_REF-1A", "zotero", "status");
input().value="governance";
confirmTagModal(true);
openObsidianModalFromKey("reg_REF-1A");
nodes["obs-modal-sync-btn"].click();
const preview=inspect() && opened.length===2;
input().value="new-tag"; confirmTagModal(false);
console.log(JSON.stringify({before,canceled,preview,suggested,opened}));
''')
    assert result['before'] and result['canceled'] and result['preview']
    assert 'type="checkbox"' in result['suggested'] and ' checked' not in result['suggested']
    actual = []
    for url in result['opened']:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        actual.append(a.parse_request(q['title'][0], q['body'][0]))
    assert actual == [
        (DATE, 'FOC-1', 'both', ['research', 'teaching']),
        (DATE, 'REF-1A', 'zotero', []),
        (DATE, 'REF-1A', 'both', []),
    ]


def test_invalid_frontend_keeps_input_and_modal_open(setup):
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    result = run_template(report, '''
const results=[];
for (const value of ["A","two words","a,","a,,b","a\\t","a,　b","a\\n","a--b","公益","x".repeat(41),
    Array.from({length:11},(_,i)=>"tag"+i).join(",")]) {
    handleSaveClick("reg_FOC-1","both","status");
    const el=nodes["modal-custom-tags"]; el.value=value;
    confirmTagModal(true);
    results.push(nodes["tag-modal"].classList.contains("show") && el.value===value &&
        !!nodes["modal-tag-error"].textContent && opened.length===0);
    closeTagModal();
}
handleSaveClick("reg_FOC-1","both","status");
nodes["modal-custom-tags"].value=Array(11).fill("same-tag").join(",");
confirmTagModal(true);
console.log(JSON.stringify({results,opened}));
''')
    assert all(result['results'])
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(result['opened'][0]).query)
    assert a.parse_request(q['title'][0], q['body'][0])[-1] == ['same-tag']

def test_modal_accessible_focus_and_local_invalid_tag(setup):
    assert 'document.addEventListener("keydown", handleTagModalKeydown)' in (ROOT / "daily_template_v2.html").read_text()
    report = json.loads((setup.data / f'{DATE}.json').read_text())
    result = run_template(report, '''
const opener = document.getElementById("opener");
opener.focus();
handleSaveClick("reg_FOC-1", "both", "status", opener);
const entered = document.activeElement.id === "tag-modal-title";
const value = "<img src=x onerror=alert(1)>";
nodes["modal-custom-tags"].value = value;
confirmTagModal(true);
const error = nodes["modal-tag-error"].textContent;
const open = nodes["tag-modal"].classList.contains("show");
document.getElementById("body-after-blank-click").focus();
let prevented=false, stopped=false;
handleTagModalKeydown({key:"Escape",preventDefault(){prevented=true;},stopPropagation(){stopped=true;}});
console.log(JSON.stringify({entered,open,error,opened,prevented,stopped,
    restored:document.activeElement===opener && !nodes["tag-modal"].classList.contains("show")}));
''')
    assert result['entered'] and result['open'] and result['restored']
    assert result['prevented'] and result['stopped'] and not result['opened']
    assert '<img src=x onerror=alert(1)>' in result['error']
