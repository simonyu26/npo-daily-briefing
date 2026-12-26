import json
from pathlib import Path
import subprocess

import pytest

from scripts import archive_item as a
from test_archive import setup, body, fake_issue, queue_env, git

FIX = Path(__file__).parent / 'fixtures' / 'archive'


def batch_issue(*blocks, number=10, title=None, separator='\n\n'):
    return fake_issue(number, title=title or f'典藏 批次 {len(blocks)} 則',
                      content=separator.join(blocks))


def run(s, monkeypatch, issue, *, env=None, factory=None, clock=None):
    monkeypatch.chdir(s.data.parent)
    return a.process_issue(issue, env or queue_env(10), factory or s.factory,
                           lambda: s.zotero, **({'clock': clock} if clock else {}))


def extend(s, code, url, date='2026-12-10'):
    report = json.loads((s.data / '2026-12-10.json').read_text())
    report['date'] = date
    article = {**report['articles'][0], 'code': code, 'url': url, 'refs': []}
    article.pop('doi', None)
    if date == '2026-12-10':
        report['articles'].append(article)
    else:
        report['articles'] = [article]
    (s.data / f'{date}.json').write_text(json.dumps(report))


def pushes(s):
    return [c for c in s.commands if c[1] == 'push' and c[-1] == 'HEAD:refs/heads/' + a.BRANCH]


def test_shared_contract_and_limits():
    fixture = json.loads((FIX / 'batch_contract.json').read_text())
    for case in fixture['cases']:
        blocks = a.parse_batch(case['title'], case['body'])
        assert [list(a.parse_batch_block(b)) for b in blocks] == case['requests']
    for title in fixture['invalid_titles']:
        with pytest.raises(a.ArchiveError):
            a.parse_batch(title, body())
    content = '\r\n \r\n\r\n'.join([body()] * 20)
    assert len(a.parse_batch('典藏 批次 20 則', content)) == 20
    with pytest.raises(a.ArchiveError):
        a.parse_batch('典藏 批次 20 則', content + '\n\n' + body())


def test_cross_date_mixed_once_push_and_redaction(setup, monkeypatch):
    s = setup
    extend(s, 'FOC-1', 'https://news.invalid/next', '2026-12-11')
    calls = []
    def factory():
        calls.append(1)
        return s.factory()
    issue = batch_issue(body(code='REF-1A', target='zotero') + '\ntags: private-tag',
                        body(), body(date='2026-12-11'), separator='\r\n \r\n\r\n')
    msg = run(s, monkeypatch, issue, factory=factory)
    assert msg.splitlines()[-1] == '共 3 則：成功 3、略過 0、失敗 0'
    assert 'REF-1A（2026-12-10）：Zotero 已建立（PDF：無開放 PDF）' in msg
    assert 'FOC-1（2026-12-11）：已加入 PR #1' in msg
    assert calls == [1] and len(pushes(s)) == 1 and s.api.prs == [1]
    assert s.zotero.created == 3
    assert 'private-tag' not in msg and 'https://' not in msg and '10.1234' not in msg


@pytest.mark.parametrize('title', ['典藏 批次 0 則', '典藏 批次 21 則', '典藏 批次 01 則',
                                   '典藏 批次 2 則', '典藏 批次 １ 則', '典藏 批次 1 則 '])
def test_invalid_whole_never_uses_factories(setup, monkeypatch, title):
    s = setup
    def forbidden():
        pytest.fail('整張不合法不得呼叫')
    msg = run(s, monkeypatch, batch_issue(body(), title=title), factory=forbidden)
    assert msg == '格式不符，未處理' and not s.zotero.items and not s.commands


def test_missing_exclusions_no_work(setup, monkeypatch):
    s = setup
    env = queue_env(10)
    env.pop('EXCLUDED_ITEMS')
    assert run(s, monkeypatch, batch_issue(body()), env=env) == '排除清單尚未設定，未處理'
    assert not s.commands and not s.zotero.items


def test_bad_and_excluded_and_duplicate_blocks(setup, monkeypatch):
    s = setup
    env = queue_env(10)
    env['EXCLUDED_ITEMS'] = json.dumps([{'doi': '10.1234/fake'}])
    msg = run(s, monkeypatch, batch_issue(
        body() + '\ntags: PRIVATE-BAD', body(code='REF-1A'), body(), body()), env=env)
    assert msg.splitlines() == [
        '第 1 則：格式不符，未處理',
        'REF-1A（2026-12-10）：已排除，未處理',
        'FOC-1（2026-12-10）：已加入 PR #1；Zotero 已建立',
        'FOC-1（2026-12-10）：重複，略過',
        '共 4 則：成功 1、略過 2、失敗 1',
        '可整張重送，已完成的不會重複']
    assert len(pushes(s)) == 1 and s.zotero.created == 1


@pytest.mark.parametrize('first_target,success,skip', [('both', 1, 1), ('zotero', 2, 0)])
def test_same_url_different_codes_and_targets(setup, monkeypatch, first_target, success, skip):
    s = setup
    extend(s, 'FOC-2', 'https://news.invalid/workforce')
    msg = run(s, monkeypatch, batch_issue(body(target=first_target), body(code='FOC-2')))
    assert f'共 2 則：成功 {success}、略過 {skip}、失敗 0' in msg
    assert s.zotero.created == 1 and len(pushes(s)) == 1


def test_vault_unavailable_only_both_skip_zotero(setup, monkeypatch):
    s = setup
    calls = []
    def bad_vault():
        calls.append(1)
        raise RuntimeError('PRIVATE')
    extend(s, 'FOC-2', 'https://news.invalid/third')
    msg = run(s, monkeypatch, batch_issue(body(), body(code='REF-1A', target='zotero'), body(code='FOC-2')),
              factory=bad_vault)
    assert calls == [1] and s.zotero.created == 1 and not s.commands
    assert msg.count('筆記庫連線失敗，未處理') == 2
    assert '成功 1、略過 0、失敗 2' in msg and 'PRIVATE' not in msg


def test_second_add_failure_rolls_back_then_third_succeeds(setup, monkeypatch):
    s = setup
    extend(s, 'FOC-2', 'https://news.invalid/third')
    vault = s.factory()
    add = vault.add
    def fail_after_write(date, item, *args):
        if item['code'] == 'REF-1A':
            (vault.root / a.FOLDER / 'fake-untracked.md').write_text('假未追蹤檔')
            moc = vault.root / vault.moc
            moc.write_text(moc.read_text() + '\n假修改')
            raise RuntimeError('PRIVATE')
        return add(date, item, *args)
    vault.add = fail_after_write
    msg = run(s, monkeypatch, batch_issue(body(), body(code='REF-1A'), body(code='FOC-2')), factory=lambda: vault)
    assert '成功 2、略過 0、失敗 1' in msg and '筆記庫未寫入，請重送；Zotero 已建立' in msg
    assert 'PRIVATE' not in msg and len(pushes(s)) == 1
    assert not (s.worker / a.FOLDER / 'fake-untracked.md').exists()
    assert '假修改' not in (s.worker / vault.moc).read_text()
    assert git(s.worker, 'rev-list', '--count', 'origin/main..HEAD').strip() == '2'


def test_failed_rollback_never_pushes_even_previous_staged(setup, monkeypatch):
    s = setup
    vault = s.factory()
    add = vault.add
    def fail(date, item, *args):
        if item['code'] == 'REF-1A':
            raise RuntimeError('PRIVATE')
        return add(date, item, *args)
    vault.add = fail
    vault.rollback = lambda *args: (_ for _ in ()).throw(RuntimeError('PRIVATE'))
    extend(s, 'FOC-2', 'https://news.invalid/third')
    msg = run(s, monkeypatch, batch_issue(body(), body(code='REF-1A'), body(code='FOC-2', target='zotero')),
              factory=lambda: vault)
    assert not pushes(s) and '成功 1、略過 0、失敗 2' in msg and 'PRIVATE' not in msg


@pytest.mark.parametrize('mode', ['reject', 'timeout_after_push'])
def test_push_failure_or_ambiguous_success(setup, monkeypatch, mode):
    s = setup
    vault = s.factory()
    original_run = vault.run
    def injected(args, **kwargs):
        if args[1] == 'push' and args[-1] == 'HEAD:refs/heads/' + a.BRANCH:
            if mode == 'timeout_after_push':
                original_run(args, **kwargs)
                raise subprocess.TimeoutExpired(args, 120)
            s.commands.append(args)
            return subprocess.CompletedProcess(args, 1, b'', b'PRIVATE')
        return original_run(args, **kwargs)
    vault.run = injected
    issue = batch_issue(body(), body(code='REF-1A', target='zotero'))
    msg = run(s, monkeypatch, issue, factory=lambda: vault)
    if mode == 'timeout_after_push':
        assert '成功 2、略過 0、失敗 0' in msg and len(pushes(s)) == 1
    else:
        assert '成功 1、略過 0、失敗 1' in msg and len(pushes(s)) == 2
        assert '筆記庫未寫入，請重送；Zotero 已建立' in msg
        assert 'PRIVATE' not in msg
        # The next job uses a fresh temporary clone, never the failed workspace.
        git(s.worker, 'switch', 'main')
        msg = run(s, monkeypatch, issue)
        assert '成功 2、略過 0、失敗 0' in msg and s.zotero.created == 2


@pytest.mark.parametrize('existing', [True, False])
def test_pr_save_failure_differs_by_existing_pr(setup, monkeypatch, existing):
    s = setup
    if existing:
        s.archive()
    original = s.api.save_pr
    def unavailable(*args):
        raise RuntimeError('PRIVATE')
    s.api.save_pr = unavailable
    issue = batch_issue(body(code='REF-1A'))
    msg = run(s, monkeypatch, issue)
    if existing:
        assert '筆記已推送，PR 說明未更新' in msg and '成功 1、略過 0、失敗 0' in msg
    else:
        assert '筆記庫未寫入，請重送' in msg and '成功 0、略過 0、失敗 1' in msg
        s.api.save_pr = original
        msg = run(s, monkeypatch, issue)
        assert '成功 1、略過 0、失敗 0' in msg and s.zotero.created == 1
    assert 'PRIVATE' not in msg


def test_no_new_notes_does_not_push_or_update_pr(setup, monkeypatch):
    s = setup
    s.archive()
    before = len(pushes(s))
    msg = run(s, monkeypatch, batch_issue(body(), body(code='REF-1A', target='zotero')))
    assert '成功 1、略過 1、失敗 0' in msg and len(pushes(s)) == before


def test_soft_deadline_flush_and_leave_next_issue_open(setup, monkeypatch):
    s = setup
    now = [0]
    real_create = s.zotero.create
    def create(*args):
        result = real_create(*args)
        now[0] = a.SOFT_DEADLINE
        return result
    s.zotero.create = create
    s.api.issues = [batch_issue(body(), body(code='REF-1A'), number=1), fake_issue(2)]
    monkeypatch.chdir(s.data.parent)
    monkeypatch.setattr(a, 'GitHub', lambda *args: s.api)
    assert a.main(queue_env(1), s.factory, lambda: s.zotero, clock=lambda: now[0]) == 0
    assert s.api.closed == [1]
    assert s.api.issues[1]['state'] == 'open'
    assert len(pushes(s)) == 1
    assert '第 2 則：時間不足，未處理，請重送' in s.api.messages[0][1]


def test_git_timeout_per_command(setup):
    s = setup
    vault = s.factory()
    original = vault.run
    def verify(args, **kwargs):
        assert kwargs['timeout'] == 120
        return original(args, **kwargs)
    vault.run = verify
    vault.prepare()
    assert vault.checkpoint()


def test_competing_head_is_never_overwritten_or_retried(setup, monkeypatch):
    s = setup
    s.archive()
    vault = s.factory()
    original = vault.add
    def add(*args):
        result = original(*args)
        git(s.seed, 'fetch', 'origin', a.BRANCH)
        git(s.seed, 'switch', '-C', 'competing', 'origin/' + a.BRANCH)
        git(s.seed, 'commit', '--allow-empty', '-m', '競爭者寫入')
        git(s.seed, 'push', 'origin', 'HEAD:refs/heads/' + a.BRANCH)
        return result
    vault.add = add
    before = len(pushes(s))
    msg = run(s, monkeypatch, batch_issue(body(code='REF-1A')), factory=lambda: vault)
    assert len(pushes(s)) == before + 1
    assert '筆記庫未寫入，請重送；Zotero 已建立' in msg
    assert git(s.seed, 'rev-parse', 'HEAD').strip() == vault.remote_head()


def test_orphan_not_deleted_when_no_new_notes(setup, monkeypatch):
    s = setup
    s.archive()
    s.api.pr = None
    report = json.loads((s.data / '2026-12-10.json').read_text())
    report['articles'][0]['url'] = 'https://news.invalid/existing'
    (s.data / '2026-12-10.json').write_text(json.dumps(report))
    before = len([c for c in s.commands if c[1] == 'push'])
    msg = run(s, monkeypatch, batch_issue(body()))
    assert '成功 0、略過 1、失敗 0' in msg
    assert len([c for c in s.commands if c[1] == 'push']) == before


def test_note_published_zotero_failed_retry_only_zotero(setup, monkeypatch):
    s = setup
    s.zotero.fail = True
    msg = run(s, monkeypatch, batch_issue(body()))
    assert msg.splitlines() == [
        'FOC-1（2026-12-10）：已加入 PR #1；Zotero 未建立，請改選只存 Zotero 重送',
        '共 1 則：成功 0、略過 0、失敗 1',
    ]
    assert len(pushes(s)) == 1 and s.zotero.created == 0
    before = git(s.worker, 'rev-parse', 'HEAD')
    s.zotero.fail = False
    def forbidden():
        pytest.fail('只存 Zotero 不得建立筆記庫 client')
    msg = run(s, monkeypatch, batch_issue(body(target='zotero')), factory=forbidden)
    assert msg.splitlines() == [
        'FOC-1（2026-12-10）：Zotero 已建立',
        '共 1 則：成功 1、略過 0、失敗 0',
    ]
    assert s.zotero.created == 1 and len(pushes(s)) == 1
    assert git(s.worker, 'rev-parse', 'HEAD') == before


def test_mixed_note_and_zotero_failures_keep_batch_retry_tip(setup, monkeypatch):
    s = setup
    s.zotero.fail = True
    vault = s.factory()
    original = vault.add
    def add(date, item, *args):
        if item['code'] == 'REF-1A':
            raise RuntimeError('PRIVATE')
        return original(date, item, *args)
    vault.add = add
    msg = run(s, monkeypatch, batch_issue(body(), body(code='REF-1A')), factory=lambda: vault)
    assert msg.splitlines() == [
        'FOC-1（2026-12-10）：已加入 PR #1；Zotero 未建立，請改選只存 Zotero 重送',
        'REF-1A（2026-12-10）：筆記庫未寫入，請重送；Zotero 暫時無法建立',
        '共 2 則：成功 0、略過 0、失敗 2',
        '可整張重送，已完成的不會重複',
    ]
    assert len(pushes(s)) == 1 and s.zotero.created == 0


def test_push_and_zotero_both_failed_retry_full_request(setup, monkeypatch):
    s = setup
    s.zotero.fail = True
    vault = s.factory()
    original = vault.run
    def reject(args, **kwargs):
        if args[1] == 'push' and args[-1] == 'HEAD:refs/heads/' + a.BRANCH:
            s.commands.append(args)
            return subprocess.CompletedProcess(args, 1, b'', b'PRIVATE')
        return original(args, **kwargs)
    vault.run = reject
    msg = run(s, monkeypatch, batch_issue(body()), factory=lambda: vault)
    assert msg.splitlines() == [
        'FOC-1（2026-12-10）：筆記庫未寫入，請重送；Zotero 暫時無法建立',
        '共 1 則：成功 0、略過 0、失敗 1',
        '可整張重送，已完成的不會重複',
    ]
    assert not s.api.prs and s.zotero.created == 0


def test_existing_pr_metadata_failure_still_requires_zotero_only_retry(setup, monkeypatch):
    s = setup
    s.archive()
    s.zotero.fail = True
    def unavailable(*args):
        raise RuntimeError('PRIVATE')
    s.api.save_pr = unavailable
    msg = run(s, monkeypatch, batch_issue(body(code='REF-1A')))
    assert msg.splitlines() == [
        'REF-1A（2026-12-10）：筆記已推送，PR 說明未更新；Zotero 未建立，請改選只存 Zotero 重送',
        '共 1 則：成功 0、略過 0、失敗 1',
    ]
