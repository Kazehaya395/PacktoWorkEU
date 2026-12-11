"""Offline Workday API detail outcome belongs to the corresponding public posting."""
import csv
import threading
from urllib.parse import urlsplit
import pytest
from packtoworkeu.tests.test_post_delivery_2026_10_24 import local_board, write_csv
from packtoworkeu.application import seed_manager
from packtoworkeu.db import database as db
from packtoworkeu.scanning import pipeline
from packtoworkeu.scanning.ats import ats_scanner as ats


def test_workday_wall_counts_as_attempted_posting_not_unattempted(local_board, tmp_path, monkeypatch):
    local_board['mode'] = 'workday'
    seed = tmp_path / 'ats.csv'; out = tmp_path / 'exports'; out.mkdir()
    scope = 'https://tenant.wd5.myworkdayjobs.com/Careers?country=DE#roles'
    write_csv(seed, [{'name':'Generic Workday', 'careers_url':scope, 'ats_type':'workday', 'type':'workday',
        'board_slug':'tenant/Careers', 'source_type':'direct_employer', 'target_country':'Global',
        'scope_policy':'seed_url', 'enabled':'true'}])
    monkeypatch.setattr(seed_manager, 'user_ats_path', lambda: seed)
    monkeypatch.setattr(seed_manager, 'user_career_path', lambda: seed)
    monkeypatch.setattr(seed_manager, 'ensure_user_seeds', lambda: pytest.fail('unexpected seed audit'))
    monkeypatch.setattr(pipeline.paths, 'ensure_scan_output_dir', lambda: out)
    monkeypatch.setattr(ats, 'urlopen', lambda *a, **k: pytest.fail('external request'))
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_WORKERS', '2')
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '10')
    original = ats._keepalive_request
    base = local_board['url'].split('/careers')[0]
    def local_transport(url, *args, **kwargs):
        p = urlsplit(url)
        return original(base+p.path+('?' + p.query if p.query else ''), *args, **kwargs)
    monkeypatch.setattr(ats, '_keepalive_request', local_transport)
    path = tmp_path / 'jobs.db'; db.initialize(path)
    summary = pipeline.run_scan(db_path=path, run_ats=True, run_career=False, only_ats=['Generic Workday'])
    with open(summary['artifacts']['ats']['scan_log'], encoding='utf-8-sig', newline='') as f:
        row = next(csv.DictReader(f))
    assert row['Status'] == 'partial' and int(row['Jobs Found']) == 2
    assert 'blocked access: 1 unresolved response(s)' in row['Error']
    assert 'JD coverage: observed=2; readable=1; thin=0; empty=0; failed=0; blocked=1; unattempted=0' in row['Diagnostics']


def test_coverage_alias_is_exact_scoped_and_does_not_duplicate_incidents():
    from packtoworkeu.scanning.detail_state import DetailRequestState
    state = DetailRequestState()
    scope = 'https://tenant.example/board'
    api = 'https://tenant.example/cxs/job/1'; job = 'https://tenant.example/jobs/1'
    state.link_coverage_source(scope, job, api)
    state.register(api, scope)
    state.observe(api, kind='blocked', reason='Cloudflare challenge page served instead of the job detail text')
    assert state.coverage(scope, [job, 'https://tenant.example/jobs/2'])['blocked'] == 1
    assert state.coverage(scope, [job, 'https://tenant.example/jobs/2'])['unattempted'] == 1
    assert len(state.scope_blocked(scope)) == 1
    assert state.coverage('https://tenant.example/other', [job])['unattempted'] == 1
    state.observe(job, 'Readable text ' * 30)
    assert state.coverage(scope, [job])['readable'] == 1


def test_coverage_alias_retains_rate_limit_classification():
    from packtoworkeu.scanning.detail_state import DetailRequestState
    state = DetailRequestState(); scope = 'scope'; api = 'api'; job = 'job'
    state.link_coverage_source(scope, job, api); state.register(api, scope)
    state.observe(api, kind='blocked', reason='HTTP 429 access blocked (human verification not confirmed)')
    assert state.coverage(scope, [job])['rate_limited'] == 1
    assert state.coverage(scope, [job])['blocked'] == 0
