"""Regression tests for Run 20261129T213329 fixes (Track 1),
career-scanner & helper audit fixes (Track 2), and bundled seed fixes (Track 4).
"""
import json
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from packtoworkeu.application import seed_manager as sm
from packtoworkeu.core import ats_detection, session_details
from packtoworkeu.scanning.career import (
    career_scanner as cs,
    http_schedule,
    ikea_published,
    italian_paged,
    large_boards,
    posting_fields,
    primary_capture,
    published_detail,
    successfactors_tiles,
)
from packtoworkeu.scanning.common import ScanCancelled


def _make_scanner(detail_scan=True):
    s = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True, detail_scan=detail_scan)
    return s


# ── Track 1: Run 20261129T213329 fixes ──────────────────────────────────────

def test_ascii_request_url_encodes_non_ascii_iri_idempotently():
    iri = "https://www.careers.jnj.com/en/jobs/r-046818/品質保証スペシャリスト/?q=東京&x=a%20b"
    encoded = cs._ascii_request_url(iri)
    assert encoded.isascii()
    assert "%20" in encoded and "%2520" not in encoded
    assert cs._ascii_request_url(encoded) == encoded
    ascii_url = "https://example.com/jobs/123?a=1&b=2"
    assert cs._ascii_request_url(ascii_url) == ascii_url


def test_http_schedule_slot_released_before_html_parse(monkeypatch):
    s = _make_scanner()
    url = "https://example.test/jobs/slot-release-1"
    s._tls.detail_scope = "https://example.test/jobs"
    html = (
        "<html><head><script type='application/ld+json; charset=utf-8'>"
        + json.dumps({
            "@type": "JobPosting",
            "title": "Backend Engineer",
            "description": "<p>" + ("We build distributed systems in Europe with full visa sponsorship. " * 8) + "</p>",
            "jobLocation": {"@type": "Place", "address": {"addressLocality": "Berlin", "addressCountry": "DE"}},
        })
        + "</script><style>body{color:red}</style><svg><path d='M0 0'/></svg></head>"
        "<body><h1>Backend Engineer</h1></body></html>"
    )

    class _Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def geturl(self): return url
        def read(self, n=None): return html.encode("utf-8")

    monkeypatch.setattr(cs, "_jd_cache", lambda: SimpleNamespace(get=lambda *a: None, put=lambda *a: None))
    monkeypatch.setattr(cs.urllib.request, "urlopen", lambda req, timeout=None, context=None: _Resp())
    observed_active_in_parse = []
    orig_remember = s._remember_detail_html

    def spy_remember(*a, **kw):
        observed_active_in_parse.append(s._http_schedule.active)
        return orig_remember(*a, **kw)

    monkeypatch.setattr(s, "_remember_detail_html", spy_remember)
    desc, loc, _ = s._fetch_jd_text(url, allow_browser=False)
    assert len(desc) >= 200
    assert "Berlin" in loc
    assert observed_active_in_parse == [0], "HttpSchedule.slot must be released before HTML parsing"


def test_resolve_deferred_scope_defers_loc_only_on_global_detail_scan(monkeypatch):
    s = _make_scanner(detail_scan=True)
    calls = []
    monkeypatch.setattr(s, "_detail_location_from_url", lambda u, **kw: calls.append(u) or ("Berlin, Germany", "detail"))
    r_loc = {"Canonical Job ID": "1", "Job URL": "https://example.test/job/1", "Job Location": "Unknown", "_loc_pending": True}
    r_scope = {"Canonical Job ID": "2", "Job URL": "https://example.test/job/2", "Job Location": "Unknown", "_scope_pending": True}
    jobs = {"1": r_loc, "2": r_scope}
    s._resolve_deferred_scope({"target_country": "Global", "scope_policy": "global"}, jobs, [], {"quarantined": 0, "rejected_scope": 0}, [])
    assert "_loc_pending" not in r_loc
    assert calls == ["https://example.test/job/2"]


def test_enrich_support_from_detail_enriches_captured_jds_before_max_fetch_slice(monkeypatch):
    s = _make_scanner(detail_scan=True)
    captured_url = "https://example.test/job/captured"
    uncaptured_url = "https://example.test/job/uncaptured"
    jd = (
        "We are hiring a Senior Software Engineer with at least 5 years of experience in Python and cloud architecture. "
        "We provide full visa sponsorship and relocation support for international candidates joining our European engineering team."
    )
    s.store_captured_jd(captured_url, jd)
    r_uncap = {"Job Title": "Engineer", "Job URL": uncaptured_url, "Job Location": "Unknown", "Location Source": "none"}
    r_cap = {"Job Title": "Senior Engineer", "Job URL": captured_url, "Job Location": "Paris, France", "Location Source": "detail"}
    fetched = []
    monkeypatch.setattr(s, "_fetch_jd_text", lambda u, **kw: fetched.append(u) or ("", "", ""))
    # max_fetch=1 would previously slice out r_cap because r_uncap has weaker location priority
    changed = s._enrich_support_from_detail([r_uncap, r_cap], max_fetch=1, use_browser=False)
    assert changed >= 1
    assert r_cap.get("_jd_complete") is True
    assert r_cap.get("Experience Min Years") in (5, 5.0, "5")
    assert fetched == [uncaptured_url]


@pytest.mark.parametrize("title", [
    "Spa Therapist",
    "Front Desk Supervisor",
    "Carpenter",
    "Porter",
    "Receiving Clerk",
    "Line haul Supervisor",
    "Night Auditor",
    "Banquet Server",
    "Trainer",
])
def test_hospitality_and_ops_titles_not_quarantined_as_locations(title):
    s = _make_scanner()
    assert s.is_valid_job_title(title, "Hilton", f"https://jobs.hilton.com/job/12345/{title.lower().replace(' ', '-')}")


@pytest.mark.parametrize("place", ["Amsterdam", "Antwerpen", "Milano, Italia", "United Kingdom"])
def test_pure_locations_still_rejected_as_titles(place):
    s = _make_scanner()
    assert not s.is_valid_job_title(place, "Acme", "https://example.test/jobs/12345")


def test_custom_domain_avature_sniff_and_pagination(monkeypatch):
    seed = "https://jobs.totalenergies.com/en_US/careers/SearchJobs/?listFilterMode=1&jobRecordsPerPage=20"
    prov, slug, note = cs.sniff_provider("", seed)
    assert prov == "avature"
    assert slug == "jobs.totalenergies.com"

    page1 = (
        '<article class="article--result">'
        '<h3 class="article__header__text__title"><a href="/en_US/careers/JobDetail/Process-Engineer/101">Process Engineer</a></h3>'
        '<span class="list-item-location">Paris, France</span></article>'
        '<a href="/en_US/careers/SearchJobs/?listFilterMode=1&amp;jobRecordsPerPage=20&amp;jobOffset=20" class="paginationNextLink">Next</a>'
    )
    page2 = (
        '<article class="article--result">'
        '<h3 class="article__header__text__title"><a href="/en_US/careers/JobDetail/Data-Analyst/102">Data Analyst</a></h3>'
        '<span class="list-item-location">Brussels, Belgium</span></article>'
    )
    s = _make_scanner()
    monkeypatch.setattr(s, "_http_fetch_with_retry", lambda u, h, **kw: page2 if "jobOffset=20" in u else page1)
    jobs, diag = s._fetch_avature_jobs({"careers_url": seed})
    assert len(jobs) == 2
    assert {j["job_title"] for j in jobs} == {"Process Engineer", "Data Analyst"}
    assert "2 page(s)" in diag


def test_browser_detail_uses_bounded_spa_wait_for_function():
    s = _make_scanner()
    waited = []
    body_para = (
        "Join our aerospace and cybersecurity engineering team in Madrid to design resilient satellite ground systems. "
        "You will architect zero-trust network topologies, lead penetration testing assessments, automate compliance pipelines, "
        "and mentor junior security engineers across our European offices. Requirements include a degree in computer science, "
        "five years of hands-on Linux hardening experience, and strong English communication skills. "
    ) * 4
    html = (
        "<html><head><title>Security Engineer</title></head><body><main>"
        "<h1>Security Engineer</h1>"
        "<p>Location: Madrid, Spain</p>"
        f"<p>{body_para}</p>"
        "</main></body></html>"
    )

    class _FakePage:
        url = "https://gmv.csod.com/ux/ats/careersite/1/home/requisition/123"
        def goto(self, u, **kw): return SimpleNamespace(status=200, headers={})
        def wait_for_function(self, expr, timeout=0): waited.append((expr, timeout))
        def wait_for_timeout(self, ms): waited.append(("sleep", ms))
        def content(self): return html
        def title(self): return "Security Engineer"
        def evaluate(self, *a, **kw): return {"title": "Security Engineer", "text": html, "url": self.url}

    url = "https://gmv.csod.com/ux/ats/careersite/1/home/requisition/123"
    s._detail_state.register(url, "https://gmv.csod.com/ux/ats/careersite/1/home")
    res = s._fetch_jd_text_browser(url, browser_page=_FakePage())
    assert waited and waited[0][0] != "sleep" and waited[0][1] <= 4500
    assert res and len(res[0]) >= 200


# ── Track 2: Initial audit fixes ────────────────────────────────────────────

def test_cross_employer_guards_for_pam_and_digitalrecruiters():
    s = _make_scanner()
    jobs, diag = s._fetch_pam_jobs({"careers_url": "https://careers.oniverse.it/en-US/home", "board_slug": "region:Lazio"})
    assert jobs == [] and "not gruppopam.it" in diag

    jobs2, diag2 = s._fetch_digitalrecruiters_jobs({
        "careers_url": "https://recruiting.cisalfagroup.com/jobs.php",
        "board_slug": "lavoraconnoi.decathlon-careers.it",
    })
    assert jobs2 == [] and "does not match" in diag2


def test_fp_guard_6_hedged_runs_after_job_function_guard():
    text = "We do sponsor visas, however availability depends on role eligibility."
    visa, _ = cs.apply_support_fp_guards(cs.VERDICT_YES, cs.VERDICT_UNKNOWN, text, title="Global Mobility Manager")
    assert visa == cs.VERDICT_UNKNOWN
    visa_ok, _ = cs.apply_support_fp_guards(cs.VERDICT_YES, cs.VERDICT_UNKNOWN, text, title="Backend Engineer")
    assert visa_ok == cs._VERDICT_POSSIBLE


def test_scan_cancelled_propagates_out_of_fetch_provider_jobs(monkeypatch):
    s = _make_scanner()
    monkeypatch.setattr(s, "_fetch_oracle_jobs", lambda row: (_ for _ in ()).throw(ScanCancelled("stopped")))
    with pytest.raises(ScanCancelled):
        s._fetch_provider_jobs({"provider": "oracle", "careers_url": "https://x.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"})


def test_sentinel_zero_slug_rejected_by_adapters():
    s = _make_scanner()
    jobs, diag = s._fetch_pam_jobs({"careers_url": "https://lavoraconnoi.gruppopam.it/negozi", "board_slug": "0"})
    assert jobs == [] and "skipped" in diag
    jobs2, diag2 = s._fetch_smartrecruiters_jobs({"careers_url": "https://example.test/careers", "board_slug": "0"})
    assert jobs2 == [] and "skipped" in diag2


def test_eightfold_domain_and_small_page_size_pagination(monkeypatch):
    s = _make_scanner()
    seen_urls = []
    def fake_fetch(url, headers):
        seen_urls.append(url)
        if "start=0" in url:
            return json.dumps({"count": 15, "positions": [
                {"id": str(i), "name": f"Role {i}", "location": "Dublin, Ireland"} for i in range(10)
            ]})
        return json.dumps({"count": 15, "positions": [
            {"id": str(i), "name": f"Role {i}", "location": "Dublin, Ireland"} for i in range(10, 15)
        ]})
    monkeypatch.setattr(s, "_http_fetch_with_retry", fake_fetch)
    jobs, diag = s._fetch_eightfold_jobs({
        "careers_url": "https://paypal.eightfold.ai/careers",
        "board_slug": "paypal.eightfold.ai",
    })
    assert len(jobs) == 15
    assert "domain=paypal.com" in seen_urls[0]
    assert any("start=10" in u for u in seen_urls)
    assert "listing incomplete" not in diag


def test_exp_scan_numbers_does_not_turn_cpp_into_plus():
    hit_cpp = cs._exp_scan_numbers("Requirements: 3 years of experience with C++ systems.")
    assert hit_cpp is not None and hit_cpp[3] is False  # plus flag
    hit_plus = cs._exp_scan_numbers("Requirements: 3+ years of experience with Python.")
    assert hit_plus is not None and hit_plus[3] is True


def test_parse_detail_html_preserves_first_location_and_charset_ld_json():
    s = _make_scanner()
    html = (
        '<script type="application/ld+json; charset=utf-8">'
        + json.dumps({
            "@graph": [
                {"@type": "JobPosting", "description": "<p>" + ("Full posting description text. " * 15) + "</p>",
                 "jobLocation": {"@type": "Place", "address": {"addressLocality": "Munich", "addressCountry": "DE"}}},
                {"@type": "JobPosting", "title": "Related Posting"},
            ]
        })
        + "</script>"
    )
    desc, loc, _ = s._parse_detail_html(html)
    assert "Full posting description" in desc
    assert "Munich" in loc


def test_http_fetch_with_retry_listing_does_not_pollute_detail_outcomes(monkeypatch):
    s = _make_scanner()
    def raise_403(req, timeout=None, context=None):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
    monkeypatch.setattr(cs.urllib.request, "urlopen", raise_403)
    with pytest.raises(urllib.error.HTTPError):
        s._http_fetch_with_retry("https://api.example.test/v1/list", {})
    assert "https://api.example.test/v1/list" not in s._detail_state.outcomes


def test_career_helper_fixes():
    # 1. successfactors_tiles empty query uses '?' before startrow
    seen_sf = []
    first_html = (
        '<script>j2w.SearchResults.init({apiEndpoint: "tile-search-results", searchQuery: "", '
        'jobRecordsFound: parseInt("2"), jobRecordsPerPage: parseInt("1")});</script>'
        '<ul id="job-tile-list" data-per-page="1" data-record-returned="1">'
        '<li class="job-tile job-id-101" data-row-index="1" data-url="/job/Role-One/101/"><a class="jobTitle-link" href="/job/Role-One/101/">Role One</a><div id="job-101-desktop-section-location-value">Berlin</div></li>'
        '</ul>'
    )
    second_html = (
        '<ul id="job-tile-list">'
        '<li class="job-tile job-id-102" data-row-index="2" data-url="/job/Role-Two/102/"><a class="jobTitle-link" href="/job/Role-Two/102/">Role Two</a><div id="job-102-desktop-section-location-value">Munich</div></li>'
        '</ul>'
    )
    def sf_fetch(u):
        seen_sf.append(u)
        return second_html
    sf_jobs, _ = successfactors_tiles.listing("https://jobs.barillagroup.com/search", first_html, sf_fetch, lambda: None)
    assert seen_sf and "?startrow=" in seen_sf[0] and "&startrow=" not in seen_sf[0]
    # 2. posting_fields joblisting_jobcard_ guard
    html_card = '<div class="joblisting_jobcard_1"><a href="/job/1">Role</a><span>Milan</span></div>'
    assert isinstance(posting_fields.listing_locations(html_card, "https://example.test/jobs"), dict)
    # 3. published_detail malformed JSON / non-dict
    assert published_detail.capture(
        "https://www.fivetran.com/careers/job?gh_jid=123",
        "https://www.fivetran.com/careers/job?gh_jid=123",
        "<html></html>",
        lambda u: "not json at all",
    ) is None
    # 4. http_schedule wait_cooldown=True with deadline=None
    sched = http_schedule.HttpSchedule(total=3, per_host=2)
    sched.cooldowns["example.test"] = time.monotonic() + 0.05
    with sched.slot("https://example.test/job/1", wait_cooldown=True, deadline=None) as ok:
        assert ok is True
    # 5. ikea_published total==0
    ikea_html = (
        '<section id="search-results" data-organization-ids="22908" data-keywords="" data-location="" '
        'data-facet-term="" data-refined-keywords="[]" data-ajax-url="/en/search-jobs/results" '
        'data-total-job-results="0" data-total-results="0" data-current-page="1" '
        'data-records-per-page="15" data-total-pages="0"></section>'
    )
    jobs, diag = ikea_published.listing(ikea_published.SEED, ikea_html, lambda u: "", lambda: None)
    assert jobs == [] and "verified empty" in diag
    # 6. large_boards & italian_paged whitespace location_hint + charset ld+json
    assert not bool(large_boards.proven_detail("https://jobs.ikea.com/en/job/1", "https://jobs.ikea.com/en/job/1", "<html></html>"))
    assert italian_paged.unicredit_detail("https://careers.unicredit.eu/en/job/999", "https://careers.unicredit.eu/en/job/999", "<html></html>") is None
    # 7. primary_capture & session_details strip scripts/styles and accept charset ld+json
    ld_html = (
        '<html><head><script type="application/ld+json; charset=UTF-8">'
        + json.dumps({
            "@type": "JobPosting",
            "title": "Data Engineer",
            "description": "<p>" + ("Design reliable data pipelines across European cloud regions. " * 10) + "</p>",
            "jobLocation": {"@type": "Place", "address": {"addressLocality": "Amsterdam", "addressCountry": "NL"}},
        })
        + "</script><script>var huge = '" + ("x" * 10000) + "';</script></head><body><h1>Data Engineer</h1></body></html>"
    )
    parsed = session_details.parse_detail(ld_html, "https://example.test/job/1", "https://example.test/job/1", _make_scanner())
    assert parsed.status == "readable" and "Design reliable data pipelines" in parsed.text
    assert primary_capture.PrimaryDocument is not None


def test_ats_detection_eu_and_oracle_and_seed_manager_validation():
    assert ats_detection.detect_ats_from_links(["https://job-boards.eu.greenhouse.io/brainrocketltd"]) == ("greenhouse", "brainrocketltd")
    assert ats_detection.detect_ats_from_links(["https://jobs.eu.lever.co/acme"]) == ("lever", "acme")
    assert ats_detection.detect_ats_from_links(["https://ejgk.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs"]) == ("oracle", "ejgk")
    for u in (
        "https://paypal.eightfold.ai/careers",
        "https://acme.successfactors.eu/career",
        "https://ejgk.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/jobs",
        "https://job-boards.eu.greenhouse.io/brainrocketltd",
    ):
        assert sm.auto_detect_provider(u) in sm.SUPPORTED_ATS_TYPES
    assert sm.validate_file(sm.bundled_ats_path()) == (True, [])
    assert sm.validate_file(sm.bundled_career_path()) == (True, [])
