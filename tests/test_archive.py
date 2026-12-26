import copy
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import urllib.parse

import pytest
import yaml

from scripts import archive_item as a
from scripts.public_archive_data import archive_report
from scripts.check_vault_token import check

FIX = Path(__file__).parent / 'fixtures' / 'archive'
ROOT = Path(__file__).resolve().parents[1]


def body(date='2026-12-10', code='FOC-1', target='both'):
    return f'date: {date}\ncode: {code}\ntarget: {target}'


class FakeGitHub:
    def __init__(self):
        self.pr = None
        self.prs = []
        self.messages = []
        self.issues = []
        self.closed = []

    def pending(self):
        return self.pr

    def save_pr(self, number, title, content):
        if not number:
            number = len(self.prs) + 1
            self.prs.append(number)
        self.pr = {'number': number, 'title': title, 'body': content}
        return number

    def open_archive_issues(self):
        return [issue for issue in self.issues if issue.get('state') == 'open']

    def issue(self, number):
        return next((issue for issue in self.issues if issue['number'] == number), {})

    def reply(self, number, message):
        self.messages.append((number, message))
        self.closed.append(number)
        for issue in self.issues:
            if issue['number'] == number:
                issue['state'] = 'closed'


class FakeZotero:
    def __init__(self):
        self.items = []
        self.created = 0
        self.fail = False

    def attach_pdf(self, item, key):
        return False, '無開放 PDF'

    def find(self, item):
        if self.fail:
            raise a.ArchiveError('Zotero 暫時無法建立')
        return next((value['zotero_key'] for value in self.items if a.same_item(item, value)), None)

    def create(self, item, main):
        self.created += 1
        key = f'FAKE{self.created}'
        self.items.append({**item, 'zotero_key': key})
        return key


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True).stdout.decode()


@pytest.fixture
def setup(tmp_path):
    data = tmp_path / 'source' / 'data'
    data.mkdir(parents=True)
    shutil.copy(FIX / 'report.json', data / '2026-12-10.json')
    seed, remote, worker = [tmp_path / p for p in ('seed', 'remote.git', 'worker')]
    shutil.copytree(FIX / 'vault', seed)
    git(tmp_path, 'init', '--bare', '--initial-branch=main', str(remote))
    git(seed, 'init', '--initial-branch=main')
    git(seed, 'config', 'user.name', '測試機器人')
    git(seed, 'config', 'user.email', 'test@example.invalid')
    git(seed, 'add', '.')
    git(seed, 'commit', '-m', '假筆記庫')
    git(seed, 'remote', 'add', 'origin', str(remote))
    git(seed, 'push', 'origin', 'main')
    git(tmp_path, 'clone', str(remote), str(worker))
    api, zotero, commands = FakeGitHub(), FakeZotero(), []

    def run(args, **kwargs):
        commands.append(args)
        return subprocess.run(args, **kwargs)

    def factory():
        return a.GitVault(worker, api, run=run)

    def archive(date='2026-12-10', code='FOC-1', target='both', entries=None):
        return a.archive(f'典藏 {date} {code}', body(date, code, target), data.parent, entries or [], factory, lambda: zotero)

    return SimpleNamespace(data=data, seed=seed, remote=remote, worker=worker, api=api, zotero=zotero,
                           archive=archive, commands=commands, factory=factory)


def test_normal_only_two_changes_and_rollup(setup):
    s = setup
    before = (s.seed / a.FOLDER / '總導覽.md').read_bytes()
    assert s.archive() == '已加入 PR #1；Zotero 已建立'
    files = git(s.worker, '-c', 'core.quotepath=false', 'diff', '--name-only', 'origin/main...HEAD').splitlines()
    assert set(files) == {a.FOLDER + '/2026-12-10_FOC-1_人才市場.md', a.FOLDER + '/總導覽.md'}
    text = (s.worker / a.FOLDER / '2026-12-10_FOC-1_人才市場.md').read_text()
    fields = a.frontmatter(text)
    assert fields['published'] == json.loads((FIX / 'report.json').read_text())['articles'][0]['pubDate']
    assert fields['date'] == '2026-12-10' and fields['source_checked'] == '未核對'
    assert fields['zotero_key'] == 'FAKE1' and 'notion_url' not in fields
    assert all(f'[!{kind}]' in text for kind in ('info', 'warning', 'tip', 'question'))
    additions = a.catalog_additions(before.decode(), (s.worker / a.FOLDER / '總導覽.md').read_text())
    assert 'Notion' not in additions[0] and 'vault=Fake%20Vault' in additions[0]
    assert len(additions) == 1 and '2026-12-10_FOC-1_人才市場' in urllib.parse.unquote(additions[0])
    assert git(s.worker, 'show', 'HEAD:' + a.FOLDER + '/既有筆記.md') == (FIX / 'vault' / a.FOLDER / '既有筆記.md').read_text()
    assert '2026-12-10' in s.api.pr['body'] and '.md' in s.api.pr['body']  # private PR only
    pushes = [args for args in s.commands if args[1] == 'push']
    assert pushes and all(args[-1] == 'HEAD:refs/heads/briefing/pending' for args in pushes)


def test_same_pr_rebase_preserves_main_catalog_then_squash_restarts(setup):
    s = setup
    s.archive()
    moc = s.seed / a.FOLDER / '總導覽.md'
    moc.write_text(a.append_catalog(moc.read_text(), '- [[人工新增|main 新增]]（2026-12-11）'))
    git(s.seed, 'add', '.')
    git(s.seed, 'commit', '-m', 'main 新增總導覽條目')
    git(s.seed, 'push', 'origin', 'main')
    report = json.loads((s.data / '2026-12-10.json').read_text())
    report['date'] = '2026-12-11'
    report['articles'][0]['url'] = 'https://news.invalid/day-two'
    (s.data / '2026-12-11.json').write_text(json.dumps(report))
    assert 'PR #1' in s.archive('2026-12-11')
    assert len(s.api.prs) == 1
    assert any(cmd[1:3] == ['rebase', 'origin/main'] for cmd in s.commands)
    current = (s.worker / a.FOLDER / '總導覽.md').read_text()
    assert '人工新增' in current and '2026-12-10_FOC-1' in current and '2026-12-11_FOC-1' in current
    git(s.worker, 'merge-base', '--is-ancestor', 'origin/main', 'HEAD')
    git(s.seed, 'fetch', 'origin', a.BRANCH)
    git(s.seed, 'merge', '--squash', 'origin/' + a.BRANCH)
    git(s.seed, 'commit', '-m', '模擬 squash 合併')
    git(s.seed, 'push', 'origin', 'main')
    s.api.pr = None
    report['date'] = '2026-12-12'
    report['articles'][0]['url'] = 'https://news.invalid/day-three'
    (s.data / '2026-12-12.json').write_text(json.dumps(report))
    assert 'PR #2' in s.archive('2026-12-12')
    assert len(s.api.prs) == 2
    assert git(s.worker, 'rev-list', '--count', 'origin/main..HEAD').strip() == '1'
    assert '2026-12-10_FOC-1' not in s.api.pr['body']
    assert any(cmd[1:] == ['push', 'origin', '--delete', a.BRANCH] for cmd in s.commands)


@pytest.mark.parametrize('field,value', [('url', 'https://news.invalid/existing'), ('doi', '10.1234/existing')])
def test_duplicate_in_main_no_zotero_or_write(setup, field, value):
    s = setup
    report = json.loads((s.data / '2026-12-10.json').read_text())
    report['articles'][0][field] = value
    (s.data / '2026-12-10.json').write_text(json.dumps(report))
    assert s.archive() == '已典藏過，未重複加入'
    assert s.zotero.created == 0 and s.api.pr is None
    assert not git(s.worker, 'status', '--porcelain')


def test_duplicate_in_pending_skips_entire_item(setup):
    s = setup
    s.archive()
    assert s.archive() == '已典藏過，未重複加入'
    assert s.zotero.created == 1
    assert git(s.worker, 'rev-list', '--count', 'origin/main..HEAD').strip() == '1'


@pytest.mark.parametrize('target', ['both', 'zotero'])
@pytest.mark.parametrize('entry', [{'url': 'https://news.invalid/workforce'}, {'doi': '10.1234/fake'}, {'zotero_key': 'EXCLUDE'}])
def test_exclusions_skip_notes_and_zotero(setup, target, entry):
    s = setup
    code = 'REF-1A' if 'doi' in entry else 'FOC-1'
    if 'zotero_key' in entry:
        s.zotero.items = [{'url': 'https://news.invalid/workforce', 'zotero_key': 'EXCLUDE'}]
    assert s.archive(code=code, target=target, entries=[entry]) == '已排除，未處理'
    assert s.zotero.created == 0 and s.api.pr is None


def test_zotero_reuse_and_failure_does_not_block_pr(setup):
    s = setup
    s.zotero.items = [{'doi': '10.1234/fake', 'zotero_key': 'ALREADY'}]
    assert '沿用' in s.archive(code='REF-1A')
    assert s.zotero.created == 0
    note = next((s.worker / a.FOLDER).glob('*REF-1A*'))
    assert a.frontmatter(note.read_text())['zotero_key'] == 'ALREADY'
    s.zotero.fail = True
    assert s.archive() == '已加入 PR #1；Zotero 暫時無法建立'


@pytest.mark.parametrize('bad', ['00_閱讀書摘/a.md', '02_宗教基本法研讀/a.md', '03_教學工作室/a.md', '.obsidian/a.md', a.FOLDER + '/.obsidian/a.md', a.FOLDER + '/../a.md'])
def test_write_scope_rejects_forbidden(tmp_path, bad):
    with pytest.raises(a.ArchiveError):
        a.safe_path(tmp_path, bad)


@pytest.mark.parametrize('title,content', [
    ('典藏 2026-12-10 FOC-1', body() + '\nextra: hello'),
    ('典藏 2026-12-10 FOC-1', body().replace('FOC-1', '$(touch hacked)')),
    ('典藏 2026-12-10 FOC-1', body().replace('FOC-1', '`touch hacked`')),
    ('典藏 2026-12-10 FOC-1', body().replace('both', 'obsidian')),
    ('典藏 2026-02-30 FOC-1', body('2026-02-30')),
    ('典藏 2026-12-11 FOC-1', body()),
])
def test_strict_request_rejects_before_factories(tmp_path, title, content):
    def forbidden():
        pytest.fail('格式不符不得進入寫入／API')
    with pytest.raises(a.ArchiveError, match='格式不符'):
        a.archive(title, content, tmp_path, [], forbidden, forbidden)
    assert not list(tmp_path.iterdir())


def test_missing_date_or_code_is_rejected(tmp_path):
    with pytest.raises(a.ArchiveError):
        a.load_item(tmp_path, '2026-12-10', 'FOC-1')
    (tmp_path / 'data').mkdir()
    shutil.copy(FIX / 'report.json', tmp_path / 'data' / '2026-12-10.json')
    with pytest.raises(a.ArchiveError):
        a.load_item(tmp_path, '2026-12-10', 'FOC-9')


def test_public_issue_status_never_contains_private_path(setup, monkeypatch, capsys):
    s = setup
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    monkeypatch.setattr(a, '_archive_parsed', lambda *args: '已加入 PR #1；Zotero 已建立')
    env = {'GITHUB_REPOSITORY': a.SOURCE_REPO, 'GH_TOKEN': 'fake-test', 'ISSUE_NUMBER': '5',
           'ISSUE_AUTHOR': 'simonyu26', 'ISSUE_LABELS': '["典藏"]', 'ISSUE_TITLE': '典藏 2026-12-10 FOC-1', 'ISSUE_BODY': body(), 'EXCLUDED_ITEMS': '[]'}
    s.api.issues = [fake_issue(5, title=env['ISSUE_TITLE'], content=env['ISSUE_BODY'])]
    a.main(env)
    assert s.api.messages == [(5, '已加入 PR #1；Zotero 已建立')]
    env['ISSUE_BODY'] = body() + '\nextra: secret'
    s.api.issues = [fake_issue(5, title=env['ISSUE_TITLE'], content=env['ISSUE_BODY'])]
    a.main(env)
    assert s.api.messages[-1][1] == '格式不符，未處理'
    env['EXCLUDED_ITEMS'] = 'private-invalid-data'
    s.api.issues = [fake_issue(5, title=env['ISSUE_TITLE'], content=env['ISSUE_BODY'])]
    a.main(env)
    assert 'private-invalid-data' not in capsys.readouterr().out
    assert all('.md' not in msg and a.FOLDER not in msg and '/' not in msg for _, msg in s.api.messages)


def test_workflow_gates_and_env_not_shell_interpolation():
    text = (ROOT / '.github/workflows/archive_item.yml').read_text()
    assert "github.event.issue.user.login == 'simonyu26' && contains(github.event.issue.labels.*.name, '典藏')" in text
    workflow = yaml.safe_load(text)
    assert workflow['permissions'] == {'issues': 'write', 'contents': 'read'}
    assert workflow['jobs']['archive']['concurrency'] == {'group': 'archive-item', 'cancel-in-progress': False}
    for step in workflow['jobs']['archive']['steps']:
        assert 'github.event.issue.title' not in step.get('run', '')
        assert 'github.event.issue.body' not in step.get('run', '')
    for branch in ['main', 'briefing/other', 'refs/heads/main', '--all']:
        with pytest.raises(a.ArchiveError):
            a.check_branch(branch)


def test_catalog_crlf_and_scope_preservation():
    text = (FIX / 'vault' / a.FOLDER / '總導覽.md').read_text().replace('\n', '\r\n')
    updated = a.append_catalog(text, '- [[新增]]')
    assert updated.replace('- [[新增]]\r\n', '') == text
    assert a.catalog_additions(text, updated) == ['- [[新增]]']
    with pytest.raises(a.ArchiveError):
        a.catalog_additions(text, updated.replace('不可改動此行', '被改過'))


def test_public_data_uses_only_visible_fields():
    report = json.loads((FIX / 'report.json').read_text())
    report['full_text'] = 'DO NOT PUBLISH'
    report['articles'][0]['full_text'] = 'DO NOT PUBLISH'
    report['articles'][0]['private_raw'] = 'DO NOT PUBLISH'
    report['articles'][0]['refs'][0]['full_text'] = 'DO NOT PUBLISH'
    report['articles'][0]['bullets'][0]['source'] = 'DO NOT PUBLISH'
    serialized = json.dumps(archive_report(report))
    assert 'full_text' not in serialized and 'DO NOT PUBLISH' not in serialized
    assert 'A fictional quotation.' in serialized
    generator = (ROOT / 'generate_cloud_briefing.py').read_text()
    assert 'json.dumps(archive_report(report_data)' in generator
    assert generator.index('enforce_grounding_and_sanitize(\n        report_data') < generator.index('data_path.write_text')
    assert 'reported_history.json data/' in (ROOT / '.github/workflows/daily_briefing.yml').read_text()


def test_zotero_api_search_everything_exact_identity_and_paging():
    zotero = a.Zotero('fake-key', '123')
    calls = []
    def request(method, path, data=None, headers=None):
        calls.append((method, path, data, headers))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        assert query['qmode'] == ['everything']
        if query['start'] == ['0']:
            return ([{'key': 'BAD', 'data': {'DOI': '10.1234/fake-other', 'url': 'https://wrong.invalid'}}] * 100, {'Total-Results': '101'})
        return ([{'key': 'MATCH', 'data': {'DOI': '10.1234/fake'}}], {'Total-Results': '101'})
    zotero.api.request = request
    assert zotero.find({'doi': 'https://doi.org/10.1234/fake'}) == 'MATCH'
    assert len(calls) == 2 and 'start=100' in calls[-1][1]


@pytest.mark.parametrize('main,kind', [(True, 'webpage'), (False, 'journalArticle')])
def test_zotero_api_creation_payload_and_write_token(main, kind):
    zotero = a.Zotero('fake-key', '123', 'COLLECT')
    captured = []
    zotero.api.request = lambda *args: (captured.append(args) or {'successful': {'0': {'key': 'CREATED'}}}, {})
    item = json.loads((FIX / 'report.json').read_text())['articles'][0]['refs'][0]
    assert zotero.create(item, main) == 'CREATED'
    method, path, data, headers = captured[0]
    assert method == 'POST' and path == '/items'
    assert data[0]['itemType'] == kind
    assert data[0]['title'] == item['titleOrig'] and data[0]['date'] == '2025'
    assert data[0]['collections'] == ['COLLECT']
    assert len(headers['Zotero-Write-Token']) == 32
    assert data[0].get('DOI') == '10.1234/fake' if not main else data[0]['extra'] == 'DOI: 10.1234/fake'
    assert data[0]['creators'] == [{'creatorType': 'author', 'name': 'Test Author'}]


def test_zotero_url_exact_match_not_partial_or_title():
    zotero = a.Zotero('fake-key', '123')
    zotero.api.request = lambda *args: ([{'key': 'WRONG', 'data': {'url': 'https://news.invalid/a/extra'}}, {'key': 'RIGHT', 'data': {'url': 'https://news.invalid/a'}}], {})
    assert zotero.find({'url': 'https://news.invalid/a'}) == 'RIGHT'


def test_github_api_uses_private_pr_body_and_safe_issue_reply():
    github = a.GitHub('fake-token', a.VAULT_REPO)
    calls = []
    def request(method, path, data=None):
        calls.append((method, path, data))
        if method == 'GET':
            return [{'number': 3, 'head': {'ref': a.BRANCH}, 'base': {'ref': 'main'}}], {}
        return {'number': 3}, {}
    github.api.request = request
    assert github.pending()['number'] == 3
    assert github.save_pr(3, '測試', 'private-file-list') == 3
    github.reply(8, '已加入 PR #3')
    assert calls[-2][2] == {'body': '已加入 PR #3'}
    assert calls[-1][2] == {'state': 'closed'}


@pytest.mark.parametrize('author,labels', [('stranger', '["典藏"]'), ('simonyu26', '[]')])
def test_unauthorized_issue_never_constructs_clients(monkeypatch, author, labels):
    monkeypatch.setattr(a, 'GitHub', lambda *args: pytest.fail('未授權不得取得 API'))
    a.main({'ISSUE_AUTHOR': author, 'ISSUE_LABELS': labels, 'GITHUB_REPOSITORY': a.SOURCE_REPO})


@pytest.mark.parametrize('days,existing,expected', [(14, False, True), (15, False, False), (0, False, True), (10, True, False)])
def test_token_expiry_fake_gh_only(days, existing, expected):
    today = dt.date(2026, 12, 1)
    expires = today + dt.timedelta(days=days)
    title = f'筆記庫典藏 token 即將到期（{expires}）'
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps([{'title': title}] if existing else []))
    assert check({'GITHUB_REPOSITORY': a.SOURCE_REPO, 'VAULT_TOKEN_EXPIRES': str(expires)}, fake_run, today) is expected
    assert any('create' in args for args in calls) == expected


def test_template_issue_buttons_execute_javascript_without_network():
    text = (ROOT / 'daily_template_v2.html').read_text()
    assert all(value not in text for value in ('127.0.0.1', '8765', 'publishToGitHub', 'API_BASE', '僅 Notion'))
    assert '📥 典藏（筆記庫＋Zotero）' in text and '僅 Zotero' in text
    assert 'obs-modal-dl-btn' in text and 'obs-modal-copy-btn' in text
    begin = text.index('function buildArchiveIssueUrl(')
    end = text.index('function triggerSave(', begin)
    # Node executes the actual template function; tests have no browser/network dependencies.
    program = text[begin:end] + "\nconsole.log(JSON.stringify(['both','zotero'].map(t=>buildArchiveIssueUrl('2026-12-10','REF-1A',t))));"
    result = subprocess.run(['node', '-e', program], check=True, capture_output=True, text=True)
    for target, url in zip(['both', 'zotero'], json.loads(result.stdout)):
        parsed = urllib.parse.urlparse(url)
        assert parsed.netloc == 'github.com' and parsed.path == '/simonyu26/npo-daily-briefing/issues/new'
        query = urllib.parse.parse_qs(parsed.query)
        assert query == {'labels': ['典藏'], 'title': ['典藏 2026-12-10 REF-1A'], 'body': [body(code='REF-1A', target=target)]}
        assert a.parse_request(query['title'][0], query['body'][0]) == ('2026-12-10', 'REF-1A', target, [])


def test_unsafe_existing_pending_change_cannot_push(setup):
    s = setup
    s.archive()
    existing = s.worker / a.FOLDER / '既有筆記.md'
    existing.write_text('不能覆寫既有筆記')
    git(s.worker, 'add', '.')
    git(s.worker, 'commit', '-m', '模擬不允許的既有檔變更')
    pushes = len([c for c in s.commands if c[1] == 'push'])
    with pytest.raises(a.ArchiveError):
        s.factory().publish()
    assert len([c for c in s.commands if c[1] == 'push']) == pushes


def test_lease_rejects_concurrent_remote_change(setup):
    s = setup
    s.archive()
    vault = s.factory()
    vault.prepare()
    item = json.loads((s.data / '2026-12-10.json').read_text())['articles'][0]
    item.update(code='FOC-2', url='https://news.invalid/concurrent')
    vault.add('2026-12-10', item, True, None)
    # Another writer moves the bot branch after prepare; the expected-head lease must reject.
    git(s.seed, 'fetch', 'origin', a.BRANCH)
    git(s.seed, 'switch', '-C', 'competing', 'origin/' + a.BRANCH)
    git(s.seed, 'commit', '--allow-empty', '-m', '模擬另一個寫入者')
    git(s.seed, 'push', 'origin', 'HEAD:refs/heads/' + a.BRANCH)
    with pytest.raises(a.ArchiveError):
        vault.publish()


def test_exclusions_require_explicit_secret_and_do_not_log(capsys):
    for raw in ['', None, 'not-a-private-json', '{}']:
        with pytest.raises(a.ArchiveError):
            a.exclusions(raw)
    assert a.exclusions('[]') == []
    assert capsys.readouterr().out == ''
    text = (ROOT / '.github/workflows/archive_item.yml').read_text()
    assert '${{ secrets.EXCLUDED_ITEMS }}' in text and 'vars.EXCLUDED_ITEMS' not in text


def test_zotero_only_does_not_need_or_write_vault(setup):
    s = setup
    assert s.archive(target='zotero') == 'Zotero 已建立'
    assert s.api.pr is None and s.commands == []
    assert s.archive(target='zotero') == 'Zotero 已存在，沿用原項目'
    assert s.zotero.created == 1


def test_key_only_exclusion_fails_closed_when_zotero_is_down(setup):
    s = setup
    s.zotero.fail = True
    assert s.archive(entries=[{'zotero_key': 'UNKNOWN'}]) == '排除清單無法完整核對，未處理'
    assert s.api.pr is None and not any(c[1] == 'push' for c in s.commands)


def test_preview_archive_button_still_uses_supported_cloud_target():
    text = (ROOT / 'daily_template_v2.html').read_text()
    begin = text.index('function openObsidianModalFromKey(')
    end = text.index('function openObsidianModalWithPayload(', begin)
    program = '''const window={__SAVE_REGISTRY:{fake:{itemObj:{code:'FOC-1'},isMain:true}}};
function makePayload(item,main,target){return {code:item.code,target};}
function openObsidianModalWithPayload(value){console.log(JSON.stringify(value));}
''' + text[begin:end] + "\nopenObsidianModalFromKey('fake');"
    result = subprocess.run(['node', '-e', program], check=True, capture_output=True, text=True)
    assert json.loads(result.stdout) == {'code': 'FOC-1', 'target': 'both'}


def test_catalog_never_inserts_multiple_physical_lines():
    text = (FIX / 'vault' / a.FOLDER / '總導覽.md').read_text()
    with pytest.raises(a.ArchiveError):
        a.append_catalog(text, '- [[one]]\n- [[two]]')


def test_symbolic_link_and_parent_link_cannot_write_outside_scope(tmp_path):
    folder = tmp_path / a.FOLDER
    folder.mkdir()
    protected = tmp_path / '.obsidian'
    protected.mkdir()
    file = protected / 'private.md'
    file.write_text('不可變動')
    (folder / 'link.md').symlink_to(file)
    (folder / 'linked-directory').symlink_to(protected, target_is_directory=True)
    for relative in (a.FOLDER + '/link.md', a.FOLDER + '/linked-directory/private.md'):
        with pytest.raises(a.ArchiveError):
            a.safe_path(tmp_path, relative)
    assert file.read_text() == '不可變動'


def test_filename_cleans_paths_and_limits_short_title_to_fourteen_characters():
    item = {'code': 'FOC-1', 'shortTitle': '很長的測試標題' * 5 + '/\\:*?"<>|\n'}
    name = a.filename('2026-12-11', item)
    assert name.startswith('2026-12-11_FOC-1_') and name.endswith('.md')
    assert len(name.removeprefix('2026-12-11_FOC-1_').removesuffix('.md')) <= 14
    assert not any(c in name for c in '/\\:*?"<>|\n')


def fake_issue(number, code='FOC-1', title=None, content=None, **changes):
    return {'number': number, 'state': 'open', 'user': {'login': 'simonyu26'},
            'labels': [{'name': '典藏'}], 'created_at': '2026-12-10T10:00:00Z',
            'title': title if title is not None else '典藏 2026-12-10 ' + code,
            'body': body(code=code) if content is None else content, **changes}


def queue_env(number):
    return {'GITHUB_REPOSITORY': a.SOURCE_REPO, 'GH_TOKEN': 'fake-test', 'ISSUE_NUMBER': str(number),
            'ISSUE_AUTHOR': 'simonyu26', 'ISSUE_LABELS': '["典藏"]', 'EXCLUDED_ITEMS': '[]'}


def test_three_open_archive_issues_are_drained_once_in_oldest_order(setup, monkeypatch):
    s = setup
    report = json.loads((s.data / '2026-12-10.json').read_text())
    report['articles'].append({**report['articles'][0], 'code': 'FOC-2', 'shortTitle': '第三則',
                               'titleZh': '虛構第三則', 'url': 'https://news.invalid/third', 'refs': []})
    (s.data / '2026-12-10.json').write_text(json.dumps(report))
    old = fake_issue(11, created_at='2026-12-10T10:00:00Z')
    middle = fake_issue(22, 'REF-1A', created_at='2026-12-10T11:00:00Z')
    last = fake_issue(33, 'FOC-2', created_at='2026-12-10T12:00:00Z')
    s.api.issues = [last, old, middle, middle]  # API 重複資料也只處理一次。
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(33), s.factory, lambda: s.zotero) == 0
    assert s.api.closed == [11, 22, 33]
    assert all(issue['state'] == 'closed' for issue in s.api.issues)
    assert s.api.prs == [1]
    names = git(s.worker, '-c', 'core.quotepath=false', 'diff', '--name-only', 'origin/main...HEAD').splitlines()
    notes = [name for name in names if not name.endswith('/總導覽.md')]
    assert len(notes) == len(set(notes)) == 3
    assert len(a.catalog_additions((FIX / 'vault' / a.FOLDER / '總導覽.md').read_text(),
                                  (s.worker / a.FOLDER / '總導覽.md').read_text())) == 3
    assert s.zotero.created == 3
    assert all('已加入 PR #1' in message for _, message in s.api.messages)
    pushes = [cmd for cmd in s.commands if cmd[1] == 'push']
    assert len(pushes) == 3
    assert all(cmd[-1] == 'HEAD:refs/heads/briefing/pending' for cmd in pushes)
    # 後來才執行的等待工作：觸發 issue 已關閉，不得再典藏或再留言。
    assert a.main(queue_env(33), s.factory, lambda: s.zotero) == 0
    assert s.api.closed == [11, 22, 33] and s.api.prs == [1] and s.zotero.created == 3


def test_batch_filters_every_issue_and_strictly_parses_each_one(setup, monkeypatch):
    s = setup
    s.api.issues = [fake_issue(1, user={'login': 'stranger'}), fake_issue(2, labels=[]),
                    fake_issue(3, state='closed'), fake_issue(4, pull_request={}),
                    fake_issue(5, content=body() + '\nextra: $(do-not-execute)'), fake_issue(6)]
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(6), s.factory, lambda: s.zotero) == 0
    assert s.api.closed == [5, 6]
    assert s.api.messages[0] == (5, '格式不符，未處理')
    assert s.api.prs == [1] and s.zotero.created == 1
    assert all(a.FOLDER not in message and '.md' not in message for _, message in s.api.messages)


def test_api_issue_pagination_sorted_query_and_current_trigger():
    github = a.GitHub('fake-test', a.SOURCE_REPO)
    calls = []
    def request(method, path, data=None):
        calls.append(path)
        if path.startswith('/issues?'):
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            assert params['state'] == ['open'] and params['creator'] == ['simonyu26']
            assert params['labels'] == ['典藏'] and params['sort'] == ['created'] and params['direction'] == ['asc']
            assert params['per_page'] == ['100']
            if params['page'] == ['1']:
                return [fake_issue(number) for number in range(1, 101)]
            return [fake_issue(101), fake_issue(102, user={'login': 'stranger'})]
        assert path == '/issues/105'
        return fake_issue(105)
    github.request = request
    assert len(github.open_archive_issues()) == 101
    assert github.issue(105)['number'] == 105
    assert len(calls) == 3


def test_trigger_not_in_list_is_included_and_reply_failure_does_not_drop_others(setup, monkeypatch):
    s = setup
    s.api.issues = [fake_issue(1), fake_issue(2)]
    monkeypatch.setattr(s.api, 'open_archive_issues', lambda: [s.api.issues[1]])
    original = s.api.reply
    def reply(number, message):
        if number == 1:
            raise a.ArchiveError('假回報失敗')
        original(number, message)
    monkeypatch.setattr(s.api, 'reply', reply)
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(1), s.factory, lambda: s.zotero) == 1
    assert s.api.closed == [2]
    assert s.api.issues[0]['state'] == 'open'
    assert s.api.messages[0][1] == '已典藏過，未重複加入'
    assert s.api.prs == [1]


def test_failed_pending_list_leaves_issues_open(setup, monkeypatch, capsys):
    s = setup
    s.api.issues = [fake_issue(1)]
    def unavailable():
        raise a.ArchiveError('不應公開的服務回應')
    monkeypatch.setattr(s.api, 'open_archive_issues', unavailable)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(1), s.factory, lambda: s.zotero) == 1
    assert s.api.closed == [] and not s.api.messages
    assert s.api.issues[0]['state'] == 'open'
    assert '不應公開的服務回應' not in capsys.readouterr().out


def test_closed_trigger_still_drains_other_open_issues(setup, monkeypatch):
    s = setup
    s.api.issues = [fake_issue(1, state='closed'), fake_issue(2)]
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(1), s.factory, lambda: s.zotero) == 0
    assert s.api.closed == [2] and s.api.prs == [1]
    assert s.zotero.created == 1


@pytest.mark.parametrize('source,expected', [
    ({'pubDate': '2026-12-08', 'year': 2025}, '2026-12-08'),
    ({'pubDate': '2020-02'}, '2020-02'),
    ({'pubDate': '2022'}, '2022'),
    ({'year': 2022}, '2022'),
    ({'year': '2022'}, '2022'),
    ({'pubDate': '2023-02-29', 'year': 2021}, '2021'),
    ({'pubDate': '2022-13', 'year': True}, None),
    ({'pubDate': '0000', 'year': 2022.0}, None),
    ({}, None),
])
@pytest.mark.parametrize('main', [True, False])
def test_source_publication_date_and_note_fields(source, expected, main):
    item = {'code': 'FOC-1' if main else 'REF-1A', 'titleZh': '假標題',
            'authors': '假作者', 'publisher': '假出版者', **source}
    text = a.markdown(item, main, '2026-12-10', None)
    fields = a.frontmatter(text)
    assert fields['date'] == '2026-12-10'
    assert fields['published'] == expected
    assert fields['year'] == (int(expected[:4]) if expected else None)
    author_line = next(line for line in text.splitlines() if '作者／機構' in line)
    assert author_line.endswith(f'（*假出版者*, {expected}）' if expected else '（*假出版者*）')
    assert '2026-12-10' not in author_line


@pytest.mark.parametrize('fields,published', [
    ({'pubDate': '2022-01-31'}, '2022-01-31'),
    ({'year': 2022}, '2022'),
    ({}, None),
])
@pytest.mark.parametrize('uri', [True, False])
def test_catalog_displays_publication_not_collection_date(setup, fields, published, uri):
    s = setup
    if not uri:
        moc = s.seed / a.FOLDER / '總導覽.md'
        content = moc.read_text()
        lines, at = a.catalog_position(content)
        lines[at-1] = '- [[既有筆記]]（2020）\n'
        moc.write_text(''.join(lines))
        git(s.seed, 'add', '.')
        git(s.seed, 'commit', '-m', '假 WikiLink 目錄')
        git(s.seed, 'push', 'origin', 'main')
    report = json.loads((s.data / '2026-12-10.json').read_text())
    ref = report['articles'][0]['refs'][0]
    ref.pop('pubDate', None)
    ref.pop('year', None)
    ref.update(fields)
    (s.data / '2026-12-10.json').write_text(json.dumps(report))
    assert 'PR #1' in s.archive(code='REF-1A')
    before = (s.seed / a.FOLDER / '總導覽.md').read_text()
    after = (s.worker / a.FOLDER / '總導覽.md').read_text()
    entry, = a.catalog_additions(before, after)
    suffix = entry.split('<small>', 1)[1]
    if uri:
        assert (f'({published})' in suffix) if published else (' ()' not in suffix)
        assert '(2026-12-10)' not in suffix
    else:
        assert (f'（{published}） <small>' in entry) if published else (']] <small>' in entry)
        assert '（2026-12-10）' not in entry
    assert next((s.worker / a.FOLDER).glob('2026-12-10_REF-1A_*.md'))
