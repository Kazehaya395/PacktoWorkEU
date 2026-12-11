"""Offline regressions based on 20261209T170216; no provider requests."""
import urllib.error
import pytest
from packtoworkeu.application.scan_scope import _retry_reason
from packtoworkeu.scanning.common import completion_status
from packtoworkeu.scanning.ats import ats_scanner as ats


def scanner():
    s = ats.ATSScanner(skip_preflight=True)
    s._tls.evidence_scope = 'https://tenant.myworkdayjobs.com/careers'
    return s


def target(**changes):
    row = dict(name='Fixture', url='https://jobs.ashbyhq.com/choco?utm_source',
               board_slug='Choco', ats_type='ashby', source_type='direct_employer',
               target_country='Global', scope_policy='global', industry='Tech')
    row.update(changes)
    return row


def error(url, code=404):
    return urllib.error.HTTPError(url, code, 'Not Found', {}, None)


def test_ashby_404_tries_exact_saved_url_spelling_once():
    s = scanner(); calls=[]
    def get(url):
        calls.append(url)
        if len(calls)==1: raise error(url)
        return {'jobs': []}
    s._get_json=get
    assert s.scan_ashby(target()) == []
    assert '/Choco?' in calls[0] and '/choco?' in calls[1] and len(calls)==2
    assert any('verified empty' in n for n in s._target_notes)


@pytest.mark.parametrize('url,slug,code', [
    ('https://jobs.ashbyhq.com/choco', 'different', 404),
    ('https://example.org/choco', 'Choco', 404),
    ('https://jobs.ashbyhq.com/Choco', 'Choco', 404),
    ('https://jobs.ashbyhq.com/choco', 'Choco', 429),
])
def test_ashby_never_guesses_different_identity_or_retries_throttling(url,slug,code):
    s=scanner(); calls=[]
    def get(u):
        calls.append(u); raise error(u, code)
    s._get_json=get
    with pytest.raises(urllib.error.HTTPError):
        s.scan_ashby(target(url=url, board_slug=slug))
    assert len(calls)==1


def test_workable_both_valid_empty_arrays_are_verified_empty():
    s=scanner(); calls=[]
    def get(u): calls.append(u); return {'jobs':[]}
    s._get_json=get
    assert s.scan_workable(target(url='https://apply.workable.com/pitch-software/',board_slug='pitch-software',ats_type='workable')) == []
    assert len(calls)==2 and completion_status(0, diagnostics=s._target_notes)=='empty'


def test_workable_one_empty_and_one_failure_is_not_verified_empty():
    s=scanner(); calls=[]
    def get(u):
        calls.append(u)
        if len(calls)==1: return {'jobs':[]}
        raise error(u)
    s._get_json=get; s.browser_fallback=lambda _t: []
    assert s.scan_workable(target(url='https://apply.workable.com/pitch-software/',board_slug='pitch-software',ats_type='workable')) == []
    assert not any('verified empty:' in n for n in s._target_notes)
    assert completion_status(0, diagnostics=s._target_notes) != 'empty'


def guidance(diag):
    return _retry_reason(dict(status='partial', provider='workday', diagnostics=diag))


def test_final_ssl_eof_is_not_misreported_as_final_429():
    r=guidance('listing incomplete: Workday observed=500; total=592 | listing incomplete: Workday listing request failed after retained pages (URLError: EOF occurred in violation of protocol) | transport: throttled_429=2')
    assert 'network/transport interruption' in r and '2 requests throttled' in r
    assert 'stopped on HTTP 429' not in r


def test_duplicate_census_does_not_claim_429_stopped_listing():
    r=guidance('listing incomplete: Workday observed=752; total=754 | Workday listing duplicates excluded: 2; raw observations=754 | transport: throttled_429=13')
    assert '752/754 observed' in r and 'duplicate' in r and '13 requests throttled' in r
    assert 'stopped on HTTP 429' not in r


def test_final_429_is_not_hidden_by_duplicate_note():
    r=guidance('listing incomplete: Workday observed=478; total=943 | listing incomplete: Workday listing request failed after retained pages (HTTPError: HTTP Error 429: Too Many Requests) | Workday listing duplicates excluded: 2; raw observations=480 | transport: throttled_429=20')
    assert 'stopped on HTTP 429' in r


def test_repeated_page_keeps_partial_even_when_total_matches():
    diag='listing incomplete: Workday observed=322; total=322 | Workday listing duplicates excluded: 1; raw observations=323 | transport: throttled_429=13'
    assert completion_status(322, diagnostics=diag) == 'partial'
    assert 'duplicate' in guidance(diag)


def test_count_only_census_does_not_hide_terminal_429_error():
    text = _retry_reason(dict(status='partial', provider='workday', error='HTTP Error 429: Too Many Requests',
                              diagnostics='listing incomplete: Workday observed=20; total=100 | transport: throttled_429=2'))
    assert 'stopped on HTTP 429' in text
