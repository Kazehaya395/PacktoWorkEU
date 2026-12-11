"""ATS network circuit and guidance; all providers are simulated offline."""
import csv
import threading
import urllib.error

import pytest
from packtoworkeu.application.scan_scope import _retry_reason
from packtoworkeu.scanning.ats import ats_scanner as ats


def target(n, provider=None):
    return dict(name=f'Fixture {n}', url=f'https://host{n}.example/jobs',
                ats_type=provider or ('workday' if n % 2 else 'ashby'),
                source_type='direct_employer', target_country='Global', industry='Tech', scope_policy='global')


def outcome(n, error='Temporary failure in name resolution', **extra):
    return dict(target=target(n), error=error, diagnostics='', **extra)


def test_outage_needs_independent_hosts_and_providers_and_ignores_429():
    gate = ats._ATSOutageEvidence()
    for n in range(8):
        item = outcome(n, 'HTTP Error 429: Too Many Requests')
        assert not gate.observe(item)
    for n in range(3):
        item = outcome(n)
        item['target']['url'] = 'https://same.example/jobs'
        assert not gate.observe(item)
    gate = ats._ATSOutageEvidence()
    for n in range(3):
        item = outcome(n)
        item['target']['ats_type'] = 'workday'
        assert not gate.observe(item)


def test_partial_listing_terminal_dns_counts_but_not_historical_dns():
    gate = ats._ATSOutageEvidence()
    for n in range(3):
        o = outcome(n, '')
        o['diagnostics'] = ('listing incomplete: Workday listing request failed '
                            '(Temporary failure in name resolution) | transport: throttled_429=2')
        gate.observe(o)
    assert gate.tripped
    assert not ats._ATSOutageEvidence().observe(outcome(1, 'HTTP 429'))


@pytest.mark.parametrize('workers', [1, 3])
def test_circuit_defers_unstarted_and_skips_second_pass(tmp_path, monkeypatch, workers):
    targets = [target(i) for i in range(12)]
    s = ats.ATSScanner(output_file=str(tmp_path / 'jobs.csv'))
    monkeypatch.setattr(s, 'read_seed_file', lambda: targets)
    monkeypatch.setattr(ats, 'recommended_workers', lambda kind: workers)
    calls = []
    lock = threading.Lock()
    barrier = threading.Barrier(workers)
    def scan(t):
        with lock:
            calls.append(t['name'])
            count = len(calls)
        if workers > 1 and count <= workers:
            barrier.wait(timeout=5)
        raise urllib.error.URLError('Temporary failure in name resolution')
    monkeypatch.setattr(s, 'scan_target', scan)
    s.run()
    # At most workers-1 new requests can start before the third failure returns.
    assert 3 <= len(calls) <= 3 + workers - 1
    assert len(calls) == len(set(calls))  # no automatic second pass
    with open(tmp_path / 'jobs_scan_log.csv', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    with open(tmp_path / 'jobs_errors.csv', encoding='utf-8-sig', newline='') as f:
        errors = list(csv.DictReader(f))
    assert len(rows) == len(calls) and all(r['Status'] == 'error' for r in rows)
    assert len(errors) == len(calls)
    assert len(rows) < len(targets)  # unstarted targets have no fabricated outcome


def test_guidance_prefers_terminal_dns_and_preserves_prior_throttle():
    text = _retry_reason(dict(status='partial', error='', provider='workday',
        diagnostics='listing incomplete: Workday observed=10; total=20 | '
        'listing incomplete: Workday listing request failed (Temporary failure in name resolution) | '
        'transport: throttled_429=2'))
    assert 'network/DNS interruption' in text and 'Earlier responses' in text
    assert 'did not clear the 429' not in text


def test_zero_throttle_is_not_429_and_generic_429_is_not_workday():
    text = _retry_reason(dict(status='error', error='HTTP Error 503', diagnostics='transport: throttled_429=0'))
    assert '429 rate limit' not in text
    text = _retry_reason(dict(status='error', error='HTTP Error 429', provider='ashby'))
    assert 'rate-limit' in text and 'Workday' not in text


def test_isolated_dns_recovers_on_deferred_pass(tmp_path, monkeypatch):
    s = ats.ATSScanner(output_file=str(tmp_path / 'jobs.csv'))
    t = target(0)
    monkeypatch.setattr(s, 'read_seed_file', lambda: [t])
    monkeypatch.setattr(ats, 'recommended_workers', lambda kind: 1)
    calls = []
    def scan(_):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError('Temporary failure in name resolution')
        return []
    monkeypatch.setattr(s, 'scan_target', scan)
    s.run()
    assert len(calls) == 2
    with open(tmp_path / 'jobs_scan_log.csv', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    assert rows[-1]['Status'] == 'unverified_empty'


def test_cancellation_before_targets_does_not_fabricate_outcomes(tmp_path, monkeypatch):
    cancelled = threading.Event(); cancelled.set()
    s = ats.ATSScanner(output_file=str(tmp_path / 'jobs.csv'), cancel_event=cancelled)
    monkeypatch.setattr(s, 'read_seed_file', lambda: [target(i) for i in range(8)])
    monkeypatch.setattr(ats, 'recommended_workers', lambda kind: 1)
    monkeypatch.setattr(s, 'scan_target', lambda t: pytest.fail('cancelled target started'))
    s.run()
    with open(tmp_path / 'jobs_scan_log.csv', encoding='utf-8-sig', newline='') as f:
        assert list(csv.DictReader(f)) == []


def test_partial_workday_pages_are_retained_on_outage(tmp_path, monkeypatch):
    s = ats.ATSScanner(output_file=str(tmp_path / 'jobs.csv'))
    monkeypatch.setattr(s, 'read_seed_file', lambda: [target(i) for i in range(8)])
    monkeypatch.setattr(ats, 'recommended_workers', lambda kind: 1)
    calls = []
    def scan(t):
        calls.append(t['name'])
        s._note('listing incomplete: Workday listing request failed (Temporary failure in name resolution)')
        row = s.make_row(t, 'Engineer', t['url']+'/1', 'Berlin', 'Berlin', 'Full-time', '', 'workday_api')
        row['Record Status'] = 'accepted'
        return [row]
    monkeypatch.setattr(s, 'scan_target', scan)
    s.run()
    with open(tmp_path / 'jobs_scan_log.csv', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    with open(tmp_path / 'jobs.csv', encoding='utf-8-sig', newline='') as f:
        jobs = list(csv.DictReader(f))
    assert len(calls) == 3 and len(jobs) == 3
    assert all(r['Status'] == 'partial' and int(r['Jobs Found']) == 1 for r in rows)


def test_deferred_and_partial_targets_are_retryable_but_resume_excludes_partial(tmp_path):
    from packtoworkeu.application.scan_scope import retry_plan, remaining_targets, save_plan
    from packtoworkeu.db import database as db
    path = str(tmp_path / 'scope.db')
    db.initialize(path)
    items = [dict(name=f'T{i}', careers_url=f'https://host{i}.example/jobs', target_country='Global') for i in range(3)]
    plan = dict(version=1, method='full', ats=items, career=[])
    db.start_scan_run(path, 'outage', 'full', 3, 0)
    save_plan(path, 'outage', plan)
    db.record_scan_log_rows(path, 'outage', 'ats', [
        dict(seed_name='T0', company='T0', seed_url=items[0]['careers_url'], target_country='Global',
             status='error', error='Temporary failure in name resolution'),
        dict(seed_name='T1', company='T1', seed_url=items[1]['careers_url'], target_country='Global',
             status='partial', diagnostics='listing incomplete: Workday listing request failed (Temporary failure in name resolution)', jobs_found=1)])
    db.finish_scan_run(path, 'outage', status='partial')
    assert [x['name'] for x in retry_plan(path, 'outage')['ats']] == ['T0', 'T1', 'T2']
    assert [x['name'] for x in remaining_targets(path, 'outage', plan)['ats']] == ['T0', 'T2']
