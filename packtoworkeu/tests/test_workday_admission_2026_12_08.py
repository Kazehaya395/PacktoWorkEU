"""Offline tests of Workday pacing, shared cooldown and Retry-After."""
import threading
import urllib.error
from types import SimpleNamespace
import pytest
from packtoworkeu.scanning.ats import ats_scanner as ats
from packtoworkeu.scanning.career import career_scanner as career

@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    monkeypatch.setattr(ats, '_HOST_GATES', {})
    monkeypatch.setattr(ats, '_WORKDAY_COOLDOWN_UNTIL', 0.0)
    monkeypatch.setattr(ats, '_WORKDAY_NEXT_START', 0.0)
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_MIN_INTERVAL_SEC', '0')


def scanner():
    return SimpleNamespace(_tls=threading.local(), cancel_event=None, pause_event=None)


def error(url, after='30'):
    return urllib.error.HTTPError(url, 429, 'limited', {'Retry-After': after}, None)


def test_pacing_is_shared_across_tenants_and_waits_outside_gate(monkeypatch):
    now = [100.0]; sleeps = []
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_MIN_INTERVAL_SEC', '0.5')
    monkeypatch.setattr(ats.time, 'monotonic', lambda: now[0])
    def sleep(seconds, *args, **kwargs):
        sleeps.append(seconds); now[0] += seconds; return True
    monkeypatch.setattr(ats, 'sleep_interruptible', sleep)
    for host in ('one', 'two'):
        with ats._workday_request_slot(scanner(), f'https://{host}.myworkdayjobs.com/jobs'):
            pass
    assert sleeps == [0.5]


def test_queued_worker_rechecks_cooldown_after_gate_wait(monkeypatch):
    entered = threading.Event(); waiting = threading.Event(); release = threading.Event()
    seen_cooldown = threading.Event(); failures = []
    monkeypatch.setenv('PACKTOWORKEU_HOST_CONCURRENCY', '1')
    def fake_wait(self, url):
        if threading.current_thread().name == 'queued':
            waiting.set()
            if ats._workday_cooldown_remaining() > 0:
                seen_cooldown.set()
                self._tls.workday_waited_until = ats._WORKDAY_COOLDOWN_UNTIL
    monkeypatch.setattr(ats.ATSScanner, '_wait_for_workday_cooldown', fake_wait)
    def first():
        try:
            with ats._workday_request_slot(scanner(), 'https://one.myworkdayjobs.com/jobs'):
                entered.set(); release.wait(3)
                raise error('https://one.myworkdayjobs.com/jobs')
        except urllib.error.HTTPError:
            pass
        except BaseException as exc: failures.append(exc)
    def second():
        try:
            with ats._workday_request_slot(scanner(), 'https://two.myworkdayjobs.com/jobs'):
                assert seen_cooldown.is_set()
        except BaseException as exc: failures.append(exc)
    a = threading.Thread(target=first); a.start(); assert entered.wait(2)
    b = threading.Thread(target=second, name='queued'); b.start(); assert waiting.wait(2)
    release.set(); a.join(3); b.join(3)
    assert not a.is_alive() and not b.is_alive() and not failures
    assert seen_cooldown.is_set()


@pytest.mark.parametrize('header_form', ['seconds', 'http-date'])
def test_career_long_retry_after_never_retries_early(monkeypatch, header_form):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime
    after = ('3600' if header_form == 'seconds' else
             format_datetime(datetime.now(timezone.utc) + timedelta(hours=1), usegmt=True))
    url = 'https://acme.myworkdayjobs.com/wday/cxs/acme/jobs/jobs'
    attempts = []
    def reject(req, **kwargs):
        attempts.append(req.full_url)
        raise error(url, after)
    monkeypatch.setattr(career.urllib.request, 'urlopen', reject)
    s = career.CareerPortalScanner(input_csv='unused', skip_preflight=True)
    with pytest.raises(urllib.error.HTTPError):
        s._http_fetch_with_retry(url, {})
    assert attempts == [url]
    assert ats._workday_cooldown_remaining() > 3590


def test_career_listing_retains_prior_page_on_long_retry_after(monkeypatch):
    import json
    s = career.CareerPortalScanner(input_csv='unused', skip_preflight=True)
    calls = []
    def fetch(url, headers, **kwargs):
        calls.append(kwargs['post_body']['offset'])
        if len(calls) == 1:
            return json.dumps({'total': 21, 'jobPostings': [
                {'title': f'Engineer {i}', 'externalPath': f'/job/{i}', 'locationsText': 'Berlin'}
                for i in range(20)]})
        raise error(url, '3600')
    monkeypatch.setattr(s, '_http_fetch_with_retry', fetch)
    jobs, diagnostic = s._fetch_workday_jobs({'careers_url': 'https://acme.myworkdayjobs.com/careers',
                                              'board_slug': 'acme.myworkdayjobs.com|acme|careers'})
    assert calls == [0, 20]
    assert len(jobs) == 20 and 'listing incomplete' in diagnostic


def test_long_shared_cooldown_defers_waiter_without_sleep(monkeypatch):
    import time
    s = ats.ATSScanner(skip_preflight=True)
    monkeypatch.setattr(ats, '_WORKDAY_COOLDOWN_UNTIL', time.monotonic() + 600)
    monkeypatch.setattr(ats, 'sleep_interruptible', lambda *a, **k: pytest.fail('should defer'))
    with pytest.raises(urllib.error.HTTPError) as exc:
        s._wait_for_workday_cooldown('https://other.myworkdayjobs.com/jobs')
    assert exc.value.code == 429 and int(exc.value.headers['Retry-After']) > 120


def test_career_short_page_advances_by_raw_count(monkeypatch):
    import json
    s = career.CareerPortalScanner(input_csv='unused', skip_preflight=True)
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    offsets = []
    def fetch(url, headers, **kwargs):
        offset = kwargs['post_body']['offset']; offsets.append(offset)
        pages = {0: [{'title': 'Engineer A', 'externalPath': '/job/A'}],
                 1: [{'title': 'Engineer B', 'externalPath': '/job/B'}]}
        return json.dumps({'total': 2, 'jobPostings': pages.get(offset, [])})
    monkeypatch.setattr(s, '_http_fetch_with_retry', fetch)
    jobs, diagnostic = s._fetch_workday_jobs({'careers_url': 'https://acme.myworkdayjobs.com/careers',
                                              'board_slug': 'acme.myworkdayjobs.com|acme|careers'})
    assert offsets == [0, 1] and len(jobs) == 2 and 'listing incomplete' not in diagnostic


def test_workday_detail_defers_shared_cooldown_without_network(monkeypatch):
    import time
    s = career.CareerPortalScanner(input_csv='unused', skip_preflight=True)
    monkeypatch.setattr(ats, '_WORKDAY_COOLDOWN_UNTIL', time.monotonic() + 60)
    monkeypatch.setattr(career.urllib.request, 'urlopen', lambda *a, **k: pytest.fail('unexpected request'))
    with pytest.raises(urllib.error.HTTPError) as exc:
        s._cxs_fetch('https://acme.myworkdayjobs.com/wday/cxs/acme/careers/job/1')
    assert exc.value.code == 429
