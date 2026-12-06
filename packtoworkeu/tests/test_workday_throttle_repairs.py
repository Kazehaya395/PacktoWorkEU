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


def test_workday_tenant_subdomains_share_two_request_gate(monkeypatch):
    monkeypatch.delenv("PACKTOWORKEU_HOST_CONCURRENCY", raising=False)
    monkeypatch.setattr(ascan, "_HOST_GATES", {})
    one = ascan._host_gate("one.wd3.myworkdayjobs.com")
    two = ascan._host_gate("two.myworkdayjobs.com:443")

    assert one is two
    # Deterministically verify the provider-wide default capacity is two.
    assert one.acquire(blocking=False)
    assert one.acquire(blocking=False)
    assert not one.acquire(blocking=False)
    one.release()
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
