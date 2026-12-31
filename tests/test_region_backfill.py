from one_sheet_helpers import copy_template
"""以離線候選、學術資料、模型與 DOM 假資料驗證區域補位。"""
import ast
import copy
import datetime
import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import generate_cloud_briefing as g
from scripts import notify_failure
from validate_report_grounding import identity, validate_report, main as verify

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / 'tests/fixtures/region_backfill/inputs.json').read_text())
SLOTS = {'intl': 1, 'tw': 1, 'jp': 1}
DAY = '2026-12-22'


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    fixture = copy.deepcopy(DATA)
    pools, history = fixture['pools'], fixture['history']
    copy_template(tmp_path)
    (tmp_path / 'reported_history.json').write_text(json.dumps(history))
    # Duplicate first candidate has higher score but must be discarded by identity.
    (tmp_path / 'verified_refs_library.json').write_text(json.dumps([fixture['old_ref'], *fixture['refs']]))
    monkeypatch.setattr(g, '__file__', str(tmp_path / 'generate_cloud_briefing.py'))
    monkeypatch.setenv('GEMINI_API_KEY', '假憑證')
    monkeypatch.setenv('TARGET_DATE', DAY)
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'outputs'))
    monkeypatch.delenv('GEMINI_SYNTHESIS_MODELS', raising=False)
    monkeypatch.setattr(g, 'get_available_models', lambda key: [g.MODEL_PRIORITY_SYNTHESIS[0]])
    probes, calls, lookup, queries = [], [], [], []

    def rss(url, source):
        if 'ssir.org' in url:
            return copy.deepcopy(pools['intl'])
        if 'rightplus.org' in url:
            return copy.deepcopy(pools['tw'])
        if 'npo-homepage.go.jp' in url:
            return copy.deepcopy(pools['jp'])
        return []

    def probe(url):
        probes.append(url)
        ok = any(item['url'] == url for entries in pools.values() for item in entries)
        return ok, 200 if ok else 404

    monkeypatch.setattr(g, 'fetch_rss_feed', rss)
    monkeypatch.setattr(g, 'probe_url', probe)
    monkeypatch.setattr(g, 'score_candidate_relevance', lambda item, *args, **kwargs: item.get('relevance_score', 0))
    monkeypatch.setattr(g, 'fetch_article_full_text', lambda url, summary, **kwargs: (summary, '假全文實證'))
    monkeypatch.setattr(g, '_compute_academic_scores', lambda item, *args, **kwargs: (100, 100))
    # Use the real curated/live selection and reference pair functions; fake API
    # returns even previously reported papers to exercise the stricter identity filter.
    def openalex(query, *args, **kwargs):
        queries.append(query)
        return copy.deepcopy([fixture['old_ref'], *fixture['refs']])
    monkeypatch.setattr(g, 'query_openalex_papers', openalex)
    monkeypatch.setattr(g, 'query_crossref_papers', lambda *args, **kwargs: [])
    monkeypatch.setattr(g, 'query_semantic_scholar_papers', lambda *args, **kwargs: [])
    monkeypatch.setattr(g, 'enrich_ref_abstract', g._normalize_ref_item)
    original_pair = g.fetch_academic_references_pair
    def pair(item, region, *args, **kwargs):
        lookup.append((item['url'], region))
        return original_pair(item, region, *args, **kwargs)
    monkeypatch.setattr(g, 'fetch_academic_references_pair', pair)

    def post(url, **kwargs):
        payload = json.loads(kwargs['data'])
        calls.append((url, payload))
        if payload['generationConfig']['temperature'] == 0.1:
            # Invalid selection deliberately exercises ranking fallback.
            result = {}
        else:
            result = copy.deepcopy(fixture['model_report'])
            result['articles'] = result['articles'][:len(lookup)]
        data = {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
            {'text': json.dumps(result)}]}}], 'usageMetadata': fixture['usage']}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: data)
    monkeypatch.setattr(g, 'requests', SimpleNamespace(post=post))
    return SimpleNamespace(root=tmp_path, fixture=fixture, pools=pools, history=history, probes=probes,
                           calls=calls, lookup=lookup, queries=queries)


def render_card(artifact, index):
    """Exercise the actual generated front and detail renderers without live APIs."""
    html = artifact.read_text()
    script = next(script for script in re.findall(r'<script>(.*?)</script>', html, re.S)
                  if '/* __BRIEFING_META_START__ */' in script)
    shim = """
const nodes={};
const location={pathname:'/index.html'};
const document={addEventListener(){}, getElementById(id){return nodes[id] ||= {
    innerHTML:'', querySelector(){return null;}, style:{setProperty(){}},
    classList:{toggle(){}}
};}};
"""
    actions = f"""
renderFront();
renderArticle(byCode.get(ARTICLES[{index}].code.toLowerCase()));
console.log(JSON.stringify(nodes));
"""
    return json.loads(subprocess.run(['node','-e',shim+script+actions],check=True,text=True,capture_output=True).stdout)


@pytest.mark.parametrize('missing,idx,zh', [('jp', 3, '日本'), ('tw', 2, '台灣')])
def test_missing_region_real_pipeline_renders_card_and_uses_intl_refs(pipeline, missing, idx, zh, capsys):
    pipeline.pools[missing] = []
    g.main()
    evidence_file = pipeline.root / '.grounding' / f'{DAY}.json'
    evidence = json.loads(evidence_file.read_text())
    report = evidence['report']
    assert len(report['articles']) == 4
    article = report['articles'][idx]
    assert article['url'] == pipeline.fixture['pools']['intl'][2]['url']
    assert article['region'] == '國際（補位）'
    assert article['focusLabel'] == f'FOCUS {idx + 1:02d} 國際（補位）'
    assert article['backfillNote'] == f'今日{zh}來源無新文章，由國際補位'
    assert article['doi'] == ''
    assert pipeline.lookup[idx] == (article['url'], 'intl')
    assert len(pipeline.lookup) == len(pipeline.queries) == 4
    if missing == 'jp':
        assert 'japan' not in pipeline.queries[idx].lower()
    assert len(pipeline.calls) == 2
    prompt = pipeline.calls[-1][1]['contents'][0]['parts'][0]['text']
    assert f'【焦點 {idx + 1:02d}・國際（補位）' in prompt
    assert ('【焦點 04・日本' if missing == 'jp' else '【焦點 03・台灣') not in prompt
    assert pipeline.probes.count(article['url']) == 1
    assert validate_report(report, evidence['history'], evidence['library']) == report
    artifact = pipeline.root / 'index.html'
    assert verify(['--evidence', str(evidence_file), str(artifact)]) == 0
    nodes = render_card(artifact, idx)
    assert '國際（補位）' in nodes['front']['innerHTML']
    assert '國際（補位）' in nodes['article']['innerHTML']
    assert f'<p class="backfill-note">{article["backfillNote"]}</p>' in nodes['article']['innerHTML']
    assert article['backfillNote'] in nodes['front']['innerHTML']
    data = json.loads((pipeline.root / 'data' / f'{DAY}.json').read_text())
    assert data['articles'][idx]['region'] == '國際（補位）'
    assert data['articles'][idx]['sourceRegion'] == 'intl' and data['articles'][idx]['isBackfill'] is True
    assert data['articles'][idx]['backfillNote'] == article['backfillNote']
    all_items = [item for art in report['articles'] for item in [art, *art['refs']]]
    used = set()
    prior = g.identity_set(pipeline.history)
    for item in all_items:
        assert not identity(item) & (prior | used)
        used.update(identity(item))
    assert all(len(art['refs']) == 2 for art in report['articles'])
    output = capsys.readouterr()
    assert f'{zh}區無新候選，由國際第 3 名補位' in output.out
    assert re.search(r'Gemini 合成 gemini-3\.8-flash 耗時：\d+\.\d+ 秒；candidatesTokenCount=4321；thoughtsTokenCount=123；finishReason=STOP', output.out)
    for stage in ('Stage-1', '全文擷取', '延伸文獻', '合成'):
        assert re.search(stage + r'耗時：\d+\.\d+ 秒', output.out)
    for private in ('PRIVATE_FIXTURE_FULL_TEXT_ONLY', 'PRIVATE_FIXTURE_ABSTRACT_ONLY', '測試焦點', '假憑證'):
        assert private not in output.out + output.err


def test_dec22_previously_reported_cabinet_article_cannot_return(pipeline):
    pipeline.pools['jp'] = [pipeline.fixture['old_jp']]
    # URL case/trailing slash and normalized title differ from the basic RSS filter.
    old_intl = {**pipeline.pools['intl'][0], 'url': 'https://news.invalid/intl/existing/',
                'title': 'Previously Reported Main!', 'relevance_score': 999}
    pipeline.pools['intl'].insert(0, old_intl)
    g.main()
    evidence_file = pipeline.root / '.grounding' / f'{DAY}.json'
    evidence = json.loads(evidence_file.read_text())
    articles = evidence['report']['articles']
    assert len(articles) == 4
    assert articles[3]['url'] == pipeline.pools['intl'][3]['url']
    assert all(art['url'] != pipeline.fixture['old_jp']['url'] for art in articles)
    assert all(art['url'] != old_intl['url'] for art in articles)
    assert old_intl['url'] not in pipeline.probes
    assert pipeline.fixture['old_jp']['url'] not in pipeline.probes
    assert pipeline.fixture['old_jp']['title'] not in pipeline.calls[0][1]['contents'][0]['parts'][0]['text']
    assert verify(['--evidence', str(evidence_file), str(pipeline.root / 'index.html')]) == 0


def test_all_regions_empty_stop_before_synthesis_and_notify(pipeline, capsys):
    for region in pipeline.pools:
        pipeline.pools[region] = []
    with pytest.raises(ValueError, match='所有區域無新候選'):
        g.main()
    assert pipeline.calls == pipeline.lookup == []
    assert not (pipeline.root / 'index.html').exists()
    assert '本次 Gemini 請求數：0' in capsys.readouterr().out
    workflow = yaml.safe_load((ROOT / '.github/workflows/daily_briefing.yml').read_text())
    notify = next(step for step in workflow['jobs']['build-and-publish']['steps'] if '通知晨報' in step['name'])
    assert notify['if'] == "failure() && steps.schedule_check.outputs.skip != 'true'"
    calls = []
    def fake_gh(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout='[]' if 'list' in command else '')
    notify_failure.notify({'GITHUB_REPOSITORY': 'fixture/repo', 'GITHUB_RUN_ID': '1',
                           'STEP_RESULTS': json.dumps({'generate': {'outcome': 'failure'}})},
                          run=fake_gh, now=datetime.datetime.fromisoformat(DAY + 'T08:00:00+08:00'))
    assert any('create' in call for call in calls)
    assert '生成今日晨報' in str(calls)


def test_fill_uses_distinct_identities_and_reserves_all_stage1_picks():
    pools = copy.deepcopy(DATA['pools'])
    first, second, third = pools['intl']
    pools['intl'] = [first, {**first, 'url': first['url'] + '/', 'title': 'Same URL'},
                     {**first, 'url': 'https://news.invalid/duplicate-title', 'title': first['title'].upper() + '!'},
                     second, third]
    pools['jp'] = []
    # Taiwan Stage-1 source shares identity with intl #2, which may not be borrowed.
    pools['tw'] = [second]
    result = g.fill_region_slots(SLOTS, pools, {'intl': first, 'tw': second, 'jp': None})
    assert [item['url'] for item in result] == [first['url'], second['url'], third['url']]
    assert result[-1]['source_region'] == 'intl' and result[-1]['slot_region'] == 'jp'


def test_four_slot_configuration_reserves_stage1_and_fills_two_intl():
    pools = copy.deepcopy(DATA['pools'])
    pools['jp'] = []
    selected = {'intl': pools['intl'][0], 'tw': pools['tw'][0], 'jp': None}
    result = g.fill_region_slots({'intl': 2, 'tw': 1, 'jp': 1}, pools, selected)
    assert [item['url'] for item in result] == [pools['intl'][0]['url'], pools['intl'][1]['url'],
                                             pools['tw'][0]['url'], pools['intl'][2]['url']]
    assert [item['slot_region'] for item in result] == ['intl', 'intl', 'tw', 'jp']
    assert result[-1]['source_region'] == 'intl'
    assert 'slot_region' not in pools['intl'][0]


def test_no_unverified_stage1_injection():
    pools = copy.deepcopy(DATA['pools'])
    pools['jp'] = []
    result = g.fill_region_slots(SLOTS, pools, {'intl': {'url':'https://fake.invalid/not-probed','title':'Unverified'},'tw':pools['tw'][0]})
    assert result[0]['url'] == pools['intl'][0]['url']
    assert result[2]['url'] == pools['intl'][1]['url']


def test_reference_filters_url_and_title_and_fails_if_exhausted(tmp_path, monkeypatch):
    ref = DATA['old_ref']
    next_ref = DATA['refs'][0]
    history = [{'url': ref['url'].rstrip('/'), 'title_orig': 'Other'},
               {'title_orig': next_ref['titleOrig'].upper() + '!'}]
    # API queries are stubbed so all real candidates are historical.
    monkeypatch.setattr(g, 'query_openalex_papers', lambda *args, **kwargs: [ref, next_ref])
    monkeypatch.setattr(g, 'query_crossref_papers', lambda *args, **kwargs: [])
    monkeypatch.setattr(g, 'query_semantic_scholar_papers', lambda *args, **kwargs: [])
    monkeypatch.setattr(g, 'enrich_ref_abstract', g._normalize_ref_item)
    backups = [{'doi': doi} for doi in ('10.1002/nml.21445','10.1177/0899764017691637','10.1177/0899764013503906')]
    with pytest.raises(ValueError, match='無可用的不重複延伸文獻'):
        g.fetch_academic_reference('Fixture', 'intl', history + backups, tmp_path)


def test_no_hardcoded_main_fallback_slugs_in_source():
    path = ROOT / 'generate_cloud_briefing.py'
    source = path.read_text()
    tree = ast.parse(source)
    backup = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                  and any(isinstance(target, ast.Name) and target.id == 'EAST_ASIA_FALLBACK_POOL' for target in node.targets))
    for slug in DATA['removed_fallback_slugs']:
        lines = [i for i, line in enumerate(source.splitlines(), 1) if slug in line]
        assert all(backup.lineno <= i <= backup.end_lineno for i in lines)
        assert slug not in (ROOT / 'daily_template_v2.html').read_text()


def test_synthesis_logs_every_attempt_without_printing_model_payload(monkeypatch, capsys):
    fixture = copy.deepcopy(DATA)
    requests = []
    def post(*args, **kwargs):
        requests.append(None)
        if len(requests) == 1:
            return SimpleNamespace(status_code=503, headers={}, text='{"error":{"message":"假服務暫時不可用"}}')
        body = {'usageMetadata': fixture['usage'], 'candidates': [
            {'finishReason': 'STOP', 'content': {'parts': [{'text': json.dumps(fixture['model_report'])}]}}]}
        return SimpleNamespace(status_code=200, headers={}, json=lambda: body)
    monkeypatch.setattr(g, 'requests', SimpleNamespace(post=post))
    monkeypatch.setattr(g, '_UNAVAILABLE_MODELS', set())
    monkeypatch.setattr(g, '_GEMINI_REQUEST_COUNT', 0)
    budget = g.GeminiRetryBudget(sleep=lambda seconds: None, jitter=lambda *args: 0)
    g.call_gemini_synthesis('假憑證', 'PRIVATE_FIXTURE_FULL_TEXT_ONLY',
                            available_models=[g.MODEL_PRIORITY_SYNTHESIS[0]], retry_budget=budget)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('Gemini 合成 ')]
    assert len(lines) == len(requests) == 2
    assert 'candidatesTokenCount=未提供；thoughtsTokenCount=未提供；finishReason=未提供' in lines[0]
    assert 'candidatesTokenCount=4321；thoughtsTokenCount=123；finishReason=STOP' in lines[1]
    assert all('PRIVATE_FIXTURE' not in line for line in lines)


@pytest.mark.parametrize('counts,expected,missing', [
    ((3,1,1),4,''),
    ((3,0,0),3,'日本區'),
    ((0,1,1),2,'國際區'),
    ((0,0,1),1,'國際區、台灣區'),
])
def test_actual_counts_publish_with_contiguous_codes(pipeline, counts, expected, missing, capsys):
    for region, count in zip(('intl','tw','jp'), counts):
        pipeline.pools[region] = pipeline.pools[region][:count]
    g.main()
    evidence_file = pipeline.root / '.grounding' / f'{DAY}.json'
    report = json.loads(evidence_file.read_text())['report']
    assert [art['code'] for art in report['articles']] == [f'FOC-{i}' for i in range(1,expected+1)]
    assert len(pipeline.calls) == 2
    if missing:
        assert report['shortfall'] == f'今日僅 {expected} 篇：{missing}無新文章，國際候選不足'
    else:
        assert 'shortfall' not in report
    if counts == (3,0,0):
        assert report['articles'][-1]['backfillNote'] == '今日台灣來源無新文章，由國際補位'
    artifact = pipeline.root / 'index.html'
    assert verify(['--evidence',str(evidence_file),str(artifact)]) == 0
    assert render_card(artifact,expected-1)['front']['innerHTML'].count('data-read="foc-') == expected
    history = json.loads((pipeline.root/'reported_history.json').read_text())
    mains = [r for r in history if r['date_reported']==DAY and '(延伸文獻)' not in r['day_topic']]
    assert len(mains)==expected and all(r.get('focusLabel') and r.get('region') for r in mains)
    headline = g.headline_article(report['articles'])
    assert g.recent_editions(pipeline.root,'2026-12-23')[0]['title'] == (headline['shortTitle'] or headline['titleZh'])
    if expected == 4:
        from scripts import archive_item
        for code in ('FOC-4','REF-4A','REF-4B'):
            assert archive_item.parse_request(f'典藏 {DAY} {code}',f'date: {DAY}\ncode: {code}\ntarget: both')[:2] == (DAY,code)
            item, is_main = archive_item.load_item(pipeline.root,DAY,code)
            assert item['code']==code and is_main==(code=='FOC-4')


def test_actual_reference_counts_and_empty_card(pipeline, monkeypatch):
    original_pair = g.fetch_academic_references_pair
    counts = [0, 1, 2, 2]
    def filtered(*args, **kwargs):
        pair, titles, dois = original_pair(*args, **kwargs)
        return pair[:counts[len(pipeline.lookup)-1]], titles, dois
    monkeypatch.setattr(g,'fetch_academic_references_pair',filtered)
    original_post = g.requests.post
    def post(url, **kwargs):
        response = original_post(url, **kwargs)
        if json.loads(kwargs['data'])['generationConfig']['temperature'] == 0.2:
            data = response.json()
            report = json.loads(data['candidates'][0]['content']['parts'][0]['text'])
            for art,count in zip(report['articles'],counts):
                art['refs'] = art['refs'][:count]
            data['candidates'][0]['content']['parts'][0]['text'] = json.dumps(report)
            response.json = lambda: data
        return response
    monkeypatch.setattr(g.requests,'post',post)
    g.main()
    evidence_file = pipeline.root / '.grounding' / f'{DAY}.json'
    report = json.loads(evidence_file.read_text())['report']
    assert [len(art['refs']) for art in report['articles']] == counts
    assert report['exclusions'].count('未找到合格延伸文獻') == 3
    artifact = pipeline.root/'index.html'
    card = render_card(artifact,0)['article']['innerHTML']
    assert '一起找到的論文' not in card and 'ref-1a' not in card
    assert verify(['--evidence',str(evidence_file),str(artifact)]) == 0


@pytest.mark.parametrize('count',[0,1,2])
def test_reference_pair_returns_only_actual_qualified_items(monkeypatch,tmp_path,count):
    refs = copy.deepcopy(DATA['refs'][:count])
    def fetch(*args, **kwargs):
        if not refs:
            raise g.NoQualifiedReference('無可用的不重複延伸文獻')
        return refs.pop(0)
    monkeypatch.setattr(g,'fetch_academic_reference',fetch)
    actual,_,_ = g.fetch_academic_references_pair(DATA['pools']['intl'][0],'intl',[],tmp_path)
    assert len(actual)==count
    monkeypatch.setattr(g,'fetch_academic_reference',lambda *args,**kwargs: (_ for _ in ()).throw(ValueError('程式錯誤')))
    with pytest.raises(ValueError,match='程式錯誤'):
        g.fetch_academic_references_pair(DATA['pools']['intl'][0],'intl',[],tmp_path)


def test_cross_region_duplicate_uses_own_remaining_before_international():
    pools = copy.deepcopy(DATA['pools'])
    shared = pools['intl'][0]
    own = pools['tw'][0]
    pools['tw'] = [shared,own]
    selected = {'intl':pools['intl'][:2], 'tw':shared, 'jp':pools['jp'][0]}
    result = g.fill_region_slots(g.REGION_SLOTS,pools,selected)
    assert result[2]['url']==own['url'] and result[2]['source_region']=='tw'


@pytest.mark.parametrize('missing', [None, 'tw', 'jp'])
def test_synthesis_prompt_tags_follow_real_source(missing):
    pools = copy.deepcopy(DATA['pools'])
    if missing:
        pools[missing] = []
    selected = g.fill_region_slots(g.REGION_SLOTS, pools, {})
    prompt = g.build_synthesis_prompt(DAY, '星期二', '測試', selected, [[] for _ in selected])
    schema = json.loads(prompt.split('僅輸出有效 JSON（無多餘文字）：\n', 1)[1])
    tags = {
        'intl': (['strategy', 'innovation', 'global'], 'strategy'),
        'tw': (['taiwan', 'policy', 'advocacy'], 'taiwan'),
        'jp': (['japan', 'philanthropy', 'co-creation'], 'japan'),
    }
    assert len(schema['articles']) == 4
    for item,article in zip(selected,schema['articles']):
        expected,suggested = tags[item['source_region']]
        assert article['tags'] == expected
        assert article['suggestedTags'][0]['tag'] == suggested
        if item['source_region'] != item['slot_region']:
            assert article['region'] == '國際（補位）'
            assert not {'taiwan','japan'} & set(article['tags'])


def test_one_international_article_shortfall_is_not_empty(pipeline):
    pipeline.pools['intl'] = pipeline.pools['intl'][:1]
    g.main()
    report = json.loads((pipeline.root/'.grounding'/f'{DAY}.json').read_text())['report']
    assert len(report['articles']) == 3
    assert report['shortfall'] == '今日僅 3 篇：國際區新文章不足，國際候選不足'
