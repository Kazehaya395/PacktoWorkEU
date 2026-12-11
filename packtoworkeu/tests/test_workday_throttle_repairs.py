"""Bounded, offline regressions for Workday throttling and HTTP retries.

All provider responses are fixtures. These tests never make a network call or
try to bypass a rate limit/access challenge.
"""
from concurrent.futures import ThreadPoolExecutor as _RealThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import threading
import urllib.error

import pytest

from packtoworkeu.scanning.ats import ats_scanner as ascan


SCOPE = "https://acme.wd3.myworkdayjobs.com/careers"


@pytest.fixture(autouse=True)
def _reset_workday_cooldown(monkeypatch):
    monkeypatch.setattr(ascan, "_WORKDAY_COOLDOWN_UNTIL", 0.0)
    monkeypatch.setattr(ascan, "_WORKDAY_NEXT_START", 0.0)
    monkeypatch.setenv("PACKTOWORKEU_WORKDAY_MIN_INTERVAL_SEC", "0")


def _scanner():
    scanner = ascan.ATSScanner(skip_preflight=True)
    scanner._tls.evidence_scope = SCOPE
    return scanner


def _http_error(url, code=429, headers=None):
    return urllib.error.HTTPError(url, code, "Too Many Requests", headers or {}, None)


def test_retry_after_parser_accepts_delta_seconds_and_http_date():
    url = "https://api.example.test/jobs"
    now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    delta = _http_error(url, headers={"Retry-After": "9"})
    http_date = _http_error(url, headers={
        "retry-after": format_datetime(now + timedelta(seconds=11), usegmt=True)
    })
    invalid = _http_error(url, headers={"Retry-After": "tomorrow"})

    assert ascan.ATSScanner._retry_after_seconds(delta, now=now) == 9
    assert ascan.ATSScanner._retry_after_seconds(http_date, now=now) == 11
    assert ascan.ATSScanner._retry_after_seconds(invalid, now=now) is None


def test_post_json_retries_429_honors_retry_after_and_replays_same_body(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_RETRIES", 3)
    monkeypatch.setattr(ascan, "HTTP_BACKOFF_BASE_SEC", 0.5)
    monkeypatch.setattr(ascan, "HTTP_RETRY_AFTER_MAX_SEC", 120.0)
    sleeps, calls = [], []
    monkeypatch.setattr(ascan.time, "sleep", sleeps.append)
    monkeypatch.setattr(ascan, "sleep_interruptible",
                        lambda seconds, *a, **k: (sleeps.append(seconds) or True))

    def fake_request(url, method, data, headers, timeout):
        calls.append((url, method, data, headers, timeout))
        if len(calls) == 1:
            raise _http_error(url, headers={"Retry-After": "4"})
        return 200, b'{"total": 0, "jobPostings": []}'

    monkeypatch.setattr(ascan, "_keepalive_request", fake_request)
    scanner = _scanner()
    payload = {"appliedFacets": {}, "limit": 20, "offset": 40}

    result = scanner._post_json("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs", payload)

    assert result == {"total": 0, "jobPostings": []}
    assert len(calls) == 2
    assert all(call[1] == "POST" for call in calls)
    assert [call[2] for call in calls] == [b'{"appliedFacets": {}, "limit": 20, "offset": 40}'] * 2
    assert sleeps == [4]
    summary = scanner._detail_state.transport_summary(SCOPE)
    assert "retries=1" in summary and "throttled_429=1" in summary
    assert "backoff=4.0s" in summary


def test_unparseable_retry_after_uses_exponential_fallback(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_BACKOFF_BASE_SEC", 0.75)
    sleeps, calls = [], []
    monkeypatch.setattr(ascan.time, "sleep", sleeps.append)

    def fake_request(url, method, data, headers, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise _http_error(url, headers={"Retry-After": "not-a-date"})
        return 200, b'{"ok": true}'

    monkeypatch.setattr(ascan, "_keepalive_request", fake_request)
    assert _scanner()._get_json("https://api.example.test/jobs") == {"ok": True}
    assert len(calls) == 2
    assert sleeps == [0.75]


def test_workday_bare_429_uses_slower_bounded_backoff(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_RETRIES", 3)
    monkeypatch.setattr(ascan, "WORKDAY_429_BACKOFF_BASE_SEC", 12.0)
    monkeypatch.setattr(ascan, "HTTP_BACKOFF_BASE_SEC", 0.75)
    sleeps, calls = [], []
    monkeypatch.setattr(ascan.time, "sleep", sleeps.append)
    monkeypatch.setattr(ascan, "sleep_interruptible",
                        lambda seconds, *a, **k: (sleeps.append(seconds) or True))

    def rate_limited(url, method, data, headers, timeout):
        calls.append(url)
        raise _http_error(url)  # Provider sent no Retry-After header.

    monkeypatch.setattr(ascan, "_keepalive_request", rate_limited)
    scanner = _scanner()
    with pytest.raises(urllib.error.HTTPError) as exc:
        scanner._post_json("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs",
                           {"offset": 20})

    assert exc.value.code == 429
    assert len(calls) == 3
    assert sleeps == [12.0, 24.0]
    summary = scanner._detail_state.transport_summary(SCOPE)
    assert "retries=2" in summary and "throttled_429=2" in summary
    assert "backoff=36.0s" in summary


def test_workday_listing_429_is_not_reported_as_a_description_failure():
    scanner = _scanner()
    url = "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs"
    exc = _http_error(url)

    assert scanner._is_listing_response(url)
    reason = scanner._response_failure(url, exc)
    assert "HTTP 429 access blocked" in reason
    assert not scanner._detail_state.scope_blocked(SCOPE)


def test_workday_cooldown_probe_uses_one_http_attempt(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_RETRIES", 3)
    scanner = _scanner()
    scanner._tls.http_attempt_limit = 1
    calls = []
    monkeypatch.setattr(ascan.time, "sleep", lambda _seconds: None)

    def rate_limited(url, method, data, headers, timeout):
        calls.append(url)
        raise _http_error(url)

    monkeypatch.setattr(ascan, "_keepalive_request", rate_limited)
    with pytest.raises(urllib.error.HTTPError):
        scanner._post_json(
            "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs",
            {"offset": 40})

    assert len(calls) == 1


def test_workday_429_sets_shared_cooldown_for_other_tenant_hosts(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_RETRIES", 1)
    calls = []

    def rate_limited(url, method, data, headers, timeout):
        calls.append(url)
        raise _http_error(url, headers={"Retry-After": "7"})

    monkeypatch.setattr(ascan, "_keepalive_request", rate_limited)
    scanner = _scanner()
    with pytest.raises(urllib.error.HTTPError):
        scanner._post_json("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs", {"offset": 20})

    assert len(calls) == 1
    assert ascan._workday_cooldown_remaining() >= 6.9
    assert ascan._is_workday_host("other.myworkdayjobs.com:443")


def test_sibling_workday_tenant_waits_for_shared_cooldown(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(ascan.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(ascan, "_WORKDAY_COOLDOWN_UNTIL", 103.0)
    sleeps = []

    def fake_sleep(seconds, cancel_event=None, pause_event=None, step=0.05):
        sleeps.append(seconds)
        clock[0] += seconds
        return True

    monkeypatch.setattr(ascan, "sleep_interruptible", fake_sleep)
    scanner = _scanner()
    scanner._tls.workday_waited_until = 0.0
    scanner._wait_for_workday_cooldown("https://other.myworkdayjobs.com/wday/cxs/other/jobs")

    assert sleeps == [3.0]
    assert scanner._tls.workday_waited_until == 103.0


def _workday_target():
    return {
        "name": "Acme", "url": SCOPE, "board_slug": "acme/careers",
        "ats_type": "workday", "source_type": "direct_employer",
        "industry": "Tech", "scope_policy": "global",
        "target_country": "Global",
    }


def test_workday_listing_429_retries_same_page_after_provider_cooldown(monkeypatch):
    scanner = _scanner()
    waits, calls = [], []
    scanner._wait_for_workday_cooldown = lambda url: waits.append(url)
    postings = [{
        "title": "Engineer", "externalPath": "/job/Remote/Engineer_R1",
        "locationsText": "Remote", "bulletFields": [],
    }]

    def post(url, body):
        calls.append((url, dict(body)))
        if len(calls) == 1:
            raise _http_error(url, headers={"Retry-After": "0"})
        return {"total": 1, "jobPostings": postings}

    scanner._post_json = post
    scanner._get_json = lambda url: {"jobPostingInfo": {
        "jobDescription": "Build and maintain reliable systems.", "location": "Remote"}}
    rows = scanner.scan_workday(_workday_target())

    assert len(rows) == 1
    assert len(calls) == 2
    assert calls[0][1] == calls[1][1] == {
        "appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    assert waits == [calls[0][0]]


def test_late_workday_access_wall_keeps_prior_pages_as_partial(monkeypatch):
    monkeypatch.setenv("PACKTOWORKEU_WORKDAY_DETAILS", "0")
    scanner = _scanner()
    calls = []
    jobs = [{
        "title": f"Engineer {i}",
        "externalPath": f"/job/Remote/Engineer_R{i}",
        "locationsText": "Remote", "bulletFields": [],
    } for i in range(20)]

    def post(_url, body):
        calls.append(dict(body))
        if body["offset"] == 0:
            return {"total": 25, "jobPostings": jobs}
        raise RuntimeError(
            "blocked by bot protection: Cloudflare challenge page served "
            "instead of the job list")

    scanner._post_json = post
    rows = scanner.scan_workday(_workday_target())

    assert len(rows) == 20
    assert [call["offset"] for call in calls] == [0, 20]
    assert any("listing incomplete: Workday observed=20; total=25" in note
               for note in scanner._target_notes)
    assert any("after retained pages" in note for note in scanner._target_notes)


def test_persistent_workday_listing_429_stops_after_two_same_page_cooldown_retries(monkeypatch):
    scanner = _scanner()
    calls, waits = [], []
    scanner._wait_for_workday_cooldown = lambda _url: waits.append(
        ascan._workday_cooldown_remaining())

    def post(url, body):
        calls.append((url, dict(body)))
        raise _http_error(url, headers={"Retry-After": "0"})

    scanner._post_json = post
    with pytest.raises(urllib.error.HTTPError) as exc:
        scanner.scan_workday(_workday_target())

    assert exc.value.code == 429
    assert len(calls) == 3
    assert len(waits) == 2
    assert 59.0 <= waits[0] <= 60.1
    assert 119.0 <= waits[1] <= 120.1
    assert calls[0][1] == calls[1][1] == calls[2][1]
    assert any("persisted after 2 cooldown retries for this page" in note
               for note in scanner._target_notes)


def test_workday_cooldown_retry_budget_is_bounded_across_listing_pages(monkeypatch):
    monkeypatch.setenv("PACKTOWORKEU_WORKDAY_DETAILS", "0")
    scanner = _scanner()
    calls, waits = [], []
    scanner._wait_for_workday_cooldown = lambda _url: waits.append(
        ascan._workday_cooldown_remaining())
    pages = {
        offset: [{
            "title": f"Engineer {offset + i}",
            "externalPath": f"/job/Remote/Engineer_R{offset + i}",
            "locationsText": "Remote", "bulletFields": [],
        } for i in range(20)]
        for offset in (0, 20, 40)
    }
    seen_offsets = {}

    def post(url, body):
        offset = body["offset"]
        calls.append(offset)
        seen_offsets[offset] = seen_offsets.get(offset, 0) + 1
        if offset in (20, 40) and seen_offsets[offset] == 1:
            raise _http_error(url, headers={"Retry-After": "0"})
        return {"total": 60, "jobPostings": pages[offset]}

    scanner._post_json = post
    rows = scanner.scan_workday(_workday_target())

    assert len(rows) == 60
    assert calls == [0, 20, 20, 40, 40]
    assert 59.0 <= waits[0] <= 60.1
    assert 119.0 <= waits[1] <= 120.1
    assert any("Workday listing complete: observed=60; total=60" in note
               for note in scanner._target_notes)


def test_long_retry_after_defers_retry_without_violating_provider_delay(monkeypatch):
    monkeypatch.setattr(ascan, "HTTP_RETRIES", 3)
    monkeypatch.setattr(ascan, "HTTP_RETRY_AFTER_MAX_SEC", 30.0)
    sleeps, calls = [], []
    monkeypatch.setattr(ascan.time, "sleep", sleeps.append)

    def rate_limited(url, method, data, headers, timeout):
        calls.append(url)
        raise _http_error(url, headers={"Retry-After": "3600"})

    monkeypatch.setattr(ascan, "_keepalive_request", rate_limited)
    scanner = _scanner()
    with pytest.raises(urllib.error.HTTPError) as exc:
        scanner._post_json("https://api.example.test/jobs", {"offset": 0})

    assert exc.value.code == 429
    assert len(calls) == 1
    assert sleeps == []
    summary = scanner._detail_state.transport_summary(SCOPE)
    assert "retry_after_deferred=1" in summary
    assert "throttled_429=1" in summary
    assert "retries=" not in summary


def test_workday_tenant_subdomains_share_one_request_gate(monkeypatch):
    monkeypatch.delenv("PACKTOWORKEU_HOST_CONCURRENCY", raising=False)
    monkeypatch.setattr(ascan, "_HOST_GATES", {})
    one = ascan._host_gate("one.wd3.myworkdayjobs.com")
    two = ascan._host_gate("two.myworkdayjobs.com:443")

    assert one is two
    # The conservative default serializes requests across tenant hosts.
    assert one.acquire(blocking=False)
    assert not one.acquire(blocking=False)
    one.release()


@pytest.mark.parametrize("setting,expected", [
    (None, 2), ("8", 4), ("1", 1), ("invalid", 2),
])
def test_workday_detail_pool_defaults_to_two_and_caps_overrides(
        monkeypatch, setting, expected):
    import concurrent.futures

    target = {
        "name": "Acme", "url": SCOPE, "board_slug": "acme/careers",
        "ats_type": "workday", "source_type": "direct_employer",
        "industry": "Tech", "scope_policy": "global",
        "target_country": "Global",
    }
    postings = [{
        "title": f"Engineer {i}", "externalPath": f"/job/Remote/Engineer_{i}_R{i}",
        "locationsText": "Remote", "bulletFields": [],
    } for i in range(4)]
    if setting is None:
        monkeypatch.delenv("PACKTOWORKEU_WORKDAY_WORKERS", raising=False)
    else:
        monkeypatch.setenv("PACKTOWORKEU_WORKDAY_WORKERS", setting)
    monkeypatch.setenv("PACKTOWORKEU_WORKDAY_DETAILS", "4")
    seen_workers = []

    def recording_executor(*args, **kwargs):
        seen_workers.append(kwargs.get("max_workers", args[0] if args else None))
        return _RealThreadPoolExecutor(*args, **kwargs)

    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", recording_executor)
    scanner = _scanner()
    scanner._post_json = lambda url, body: {
        "total": len(postings), "jobPostings": postings,
    }
    scanner._get_json = lambda url: {"jobPostingInfo": {
        "jobDescription": "A normal role description.", "location": "Remote",
    }}

    assert len(scanner.scan_workday(target)) == len(postings)
    assert seen_workers == ([] if expected == 1 else [expected])


def test_recovery_budget_survives_distributed_rate_limits(monkeypatch):
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    scanner = _scanner()
    scanner._wait_for_workday_cooldown = lambda url: None
    calls = {}
    def post(url, body):
        offset = body['offset']
        calls[offset] = calls.get(offset, 0) + 1
        if calls[offset] == 1 and offset in (20, 40, 60, 80):
            raise _http_error(url, headers={'Retry-After': '0'})
        return {'total': 100, 'jobPostings': [
            {'title': f'Engineer {i}', 'externalPath': f'/job/Place/Engineer_R{i}',
             'locationsText': 'Remote', 'bulletFields': []}
            for i in range(offset, min(offset + 20, 100))]}
    scanner._post_json = post
    rows = scanner.scan_workday(_workday_target())
    assert len(rows) == 100
    assert all(calls[i] == 2 for i in (20, 40, 60, 80))
    assert any('Workday listing complete: observed=100; total=100' in x for x in scanner._target_notes)


def test_short_nonterminal_page_continues_by_raw_offset(monkeypatch):
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    scanner = _scanner(); offsets = []
    def post(url, body):
        offset = body['offset']; offsets.append(offset)
        return {'total': 3, 'jobPostings': [
            {'title': f'Engineer {i}', 'externalPath': f'/job/Place/Engineer_R{i}',
             'locationsText': 'Remote', 'bulletFields': []}
            for i in ([0] if offset == 0 else [1, 2])]}
    scanner._post_json = post
    assert len(scanner.scan_workday(_workday_target())) == 3
    assert offsets == [0, 1]
    assert any('Workday listing complete: observed=3; total=3' in x for x in scanner._target_notes)


def test_missing_listing_identity_does_not_certify_complete(monkeypatch):
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    scanner = _scanner()
    scanner._post_json = lambda url, body: {'total': 1, 'jobPostings': [
        {'title': 'Engineer', 'externalPath': '', 'locationsText': 'Remote', 'bulletFields': []}]}
    scanner.scan_workday(_workday_target())
    assert not any('Workday listing complete:' in x for x in scanner._target_notes)
    assert any('listing incomplete' in x for x in scanner._target_notes)


def test_24_target_simulated_listing_recovery_and_census(monkeypatch):
    """Synthetic listing workload only; no real transport, gate, or provider."""
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    monkeypatch.setattr(ascan, '_extend_workday_cooldown', lambda seconds: None)
    totals = [320, 560, 120] + [120] * 21
    def scan(item):
        number, total = item
        scanner = _scanner()
        scanner._wait_for_workday_cooldown = lambda url: None
        counts = {}
        def post(url, body):
            offset = body['offset']; counts[offset] = counts.get(offset, 0) + 1
            if offset in (20, 40, 60, 80) and counts[offset] == 1:
                raise _http_error(url, headers={'Retry-After': '0'})
            return {'total': total, 'jobPostings': [
                {'title': f'Engineer {i}', 'externalPath': f'/job/Place/Engineer_R{i}',
                 'locationsText': 'Remote', 'bulletFields': []}
                for i in range(offset, min(offset + 20, total))]}
        scanner._post_json = post
        target = dict(_workday_target(), name=f'Company {number}')
        rows = scanner.scan_workday(target)
        return len(rows), counts, scanner._target_notes
    # Separate scanner instances emulate concurrent targets; transport and
    # sleeping are mocked, so this is NOT an admission/pacing throughput test.
    with _RealThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(scan, enumerate(totals)))
    for total, (count, calls, notes) in zip(totals, results):
        assert count == total
        assert all(calls[i] == 2 for i in (20, 40, 60, 80))
        assert any(f'Workday listing complete: observed={total}; total={total}' in n for n in notes)
