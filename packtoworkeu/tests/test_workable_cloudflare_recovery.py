"""Offline regressions for safe Workable/Cloudflare listing recovery."""
from __future__ import annotations

import io
import urllib.error

import pytest

from packtoworkeu.scanning.ats import ats_scanner as ascan


SCOPE = "https://apply.workable.com/acme/"
API = "https://apply.workable.com/api/v1/widget/accounts/acme?details=true"
WALL = (
    '<title>Just a moment...</title><h1>Verify you are human</h1>'
    '<div id="cf-challenge-running">'
    '<iframe src="https://challenges.cloudflare.com/local-fixture"></iframe>'
    '</div>'
)


def _scanner():
    scanner = ascan.ATSScanner(skip_preflight=True)
    scanner._tls.evidence_scope = SCOPE
    scanner._target_notes = []
    return scanner


def _target():
    return {
        "name": "Acme", "url": SCOPE, "board_slug": "acme",
        "ats_type": "workable", "source_type": "direct_employer",
        "industry": "Tech", "scope_policy": "global",
        "target_country": "Global",
    }


def test_workable_api_challenge_is_attributed_to_the_listing():
    scanner = _scanner()
    scanner._tls.listing_api_scope = SCOPE

    with pytest.raises(RuntimeError, match="job list") as exc:
        scanner._response_text(API, WALL, status=200)

    assert "Cloudflare challenge page served instead of the job list" in str(exc.value)
    blocked = scanner._detail_state.scope_blocked(SCOPE)
    assert len(blocked) == 1
    assert "job list" in blocked[0]["reason"]


def test_http_429_with_confirmed_cloudflare_wall_is_not_retried(monkeypatch):
    scanner = _scanner()
    scanner._tls.listing_api_scope = SCOPE
    calls = []

    def blocked(url, method, data, headers, timeout):
        calls.append(url)
        raise urllib.error.HTTPError(
            url, 429, "Too Many Requests", {}, io.BytesIO(WALL.encode("utf-8")))

    monkeypatch.setattr(ascan, "_keepalive_request", blocked)
    with pytest.raises(RuntimeError, match="Cloudflare challenge page served"):
        scanner._get_json(API)

    assert calls == [API]


def test_two_failed_workable_apis_trigger_one_normal_browser_fallback(monkeypatch):
    scanner = _scanner()
    api_calls = []
    browser_calls = []
    recovered = [{"Job Title": "Engineer", "Extraction Method": "browser_fallback"}]

    def failed_api(url):
        api_calls.append(url)
        raise RuntimeError("blocked by bot protection: Cloudflare challenge page")

    def browser(target):
        browser_calls.append(target["url"])
        return recovered

    monkeypatch.setattr(scanner, "_get_json", failed_api)
    monkeypatch.setattr(scanner, "browser_fallback", browser)

    assert scanner.scan_workable(_target()) == recovered
    assert api_calls == [
        API,
        "https://www.workable.com/api/accounts/acme?details=true",
    ]
    assert browser_calls == [SCOPE]
    assert any("normal browser" in note for note in scanner._target_notes)
    assert not scanner._detail_state.scope_blocked(SCOPE)


def test_unresolved_workable_429_does_not_send_extra_browser_request(monkeypatch):
    scanner = _scanner()
    calls = []

    def rate_limited(url):
        calls.append(url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b""))
        raise RuntimeError("alternate route unavailable")

    def unexpected_browser(_target):
        raise AssertionError("do not send another provider request after an unresolved 429")

    monkeypatch.setattr(scanner, "_get_json", rate_limited)
    monkeypatch.setattr(scanner, "browser_fallback", unexpected_browser)

    with pytest.raises(urllib.error.HTTPError) as exc:
        scanner.scan_workable(_target())

    assert exc.value.code == 429
    assert len(calls) == 2
    assert any("remains rate-limited" in note for note in scanner._target_notes)


def test_two_valid_empty_workable_payloads_do_not_launch_browser(monkeypatch):
    scanner = _scanner()
    calls = []

    def empty_api(url):
        calls.append(url)
        return {"jobs": []}

    def unexpected_browser(_target):
        raise AssertionError("valid empty API listings should not trigger browser fallback")

    monkeypatch.setattr(scanner, "_get_json", empty_api)
    monkeypatch.setattr(scanner, "browser_fallback", unexpected_browser)

    assert scanner.scan_workable(_target()) == []
    assert len(calls) == 2
