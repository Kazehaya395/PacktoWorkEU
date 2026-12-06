"""Offline regression tests for Run 20261201T125701 Tracks A, B, C, and D."""
from __future__ import annotations

import http.client
import io
import json
import threading
import urllib.error

import pytest

from packtoworkeu.core import session_details as sd
from packtoworkeu.scanning.career import career_scanner as cs
from packtoworkeu.scanning.career import published_detail


class _FakeResp:
    def __init__(self, body: str, url: str = "https://fixture.invalid/job/1", status: int = 200):
        self._data = body.encode("utf-8")
        self._url = url
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_scanner():
    s = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    s._tls.detail_scope = "https://fixture.invalid/jobs"
    return s


# ── Track A: provider success resets breaker + 1-shot transient HTTP retry + fast parsing ──

def test_track_a_oracle_jd_resets_host_failure_counter_on_success(monkeypatch):
    s = _make_scanner()
    u1 = "https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1009/job/101"
    u2 = "https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1009/job/102"
    u3 = "https://efet.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1009/job/103"
    for u in (u1, u2, u3):
        s._detail_state.register(u, s._tls.detail_scope)

    good_desc = "Manage European hospitality operations and guest satisfaction across teams. " * 6
    calls = {"n": 0}

    def fake_cxs(api_url):
        calls["n"] += 1
        if "Id=101" in api_url:
            raise urllib.error.URLError("transient 1")
        if "Id=102" in api_url:
            return json.dumps({"items": [{"Id": "102", "PrimaryLocation": "London, UK", "ExternalDescriptionStr": good_desc}]})
        raise urllib.error.URLError("transient 2")

    monkeypatch.setattr(s, "_cxs_fetch", fake_cxs)
    # Failure 1 -> count = 1
    s._oracle_jd(u1, s._oracle_detail_route(u1))
    assert s._detail_host_failures.get("efet.fa.us2.oraclecloud.com") == 1
    # Success on u2 MUST reset failure counter to 0!
    desc, loc, _ = s._oracle_jd(u2, s._oracle_detail_route(u2))
    assert len(desc) >= 200 and loc == "London, UK"
    assert "efet.fa.us2.oraclecloud.com" not in s._detail_host_failures
    # Scattered second failure later must NOT trip the circuit breaker (count = 1, not 2)
    s._oracle_jd(u3, s._oracle_detail_route(u3))
    assert not s._detail_host_unavailable(u3)


def test_track_a_workday_and_workable_reset_host_failures(monkeypatch):
    s = _make_scanner()
    wd_url = "https://acme.wd3.myworkdayjobs.com/en-US/Careers/job/Berlin/Senior-Engineer_R1"
    s._detail_state.register(wd_url, s._tls.detail_scope)
    s._detail_host_failures["acme.wd3.myworkdayjobs.com"] = 1
    body = "Build distributed backend systems in Berlin with full visa sponsorship. " * 6
    monkeypatch.setattr(s, "_cxs_fetch", lambda u: json.dumps({"jobPostingInfo": {"title": "Senior Engineer", "location": "Berlin", "jobDescription": f"<p>{body}</p>"}}))
    desc, loc, _ = s._workday_jd(wd_url)
    assert len(desc) >= 200 and loc == "Berlin"
    assert "acme.wd3.myworkdayjobs.com" not in s._detail_host_failures

    wk_url = "https://apply.workable.com/acme/j/ABC12345/"
    s._detail_state.register(wk_url, s._tls.detail_scope)
    s._detail_host_failures["apply.workable.com"] = 1
    monkeypatch.setattr(cs.urllib.request, "urlopen", lambda req, **kw: _FakeResp(json.dumps({"title": "Engineer", "description": body, "location": {"city": "Amsterdam", "country": "Netherlands"}}), wk_url))
    desc2, loc2, _ = s._workable_jd(wk_url)
    assert len(desc2) >= 200 and "Amsterdam" in loc2
    assert "apply.workable.com" not in s._detail_host_failures


def test_track_a_transient_http_retry_recovers_once_and_never_retries_404(monkeypatch):
    s = _make_scanner()
    monkeypatch.setattr(cs.time, "sleep", lambda _sec: None)

    u_ok = "https://fixture.invalid/job/retry-ok"
    s._detail_state.register(u_ok, s._tls.detail_scope)
    attempts = {"ok": 0, "404": 0}

    def fake_open(req, **kw):
        if "retry-ok" in req.full_url:
            attempts["ok"] += 1
            if attempts["ok"] == 1:
                raise http.client.IncompleteRead(b"partial")
            return _FakeResp("<html><body><main><h1>Engineer</h1><p>" + ("Great role " * 150) + "</p></main></body></html>", u_ok)
        attempts["404"] += 1
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b"not found"))

    monkeypatch.setattr(cs.urllib.request, "urlopen", fake_open)
    _, raw = s._fetch_jd_wire_only(u_ok)
    assert raw is not None and attempts["ok"] == 2

    u_404 = "https://fixture.invalid/job/gone-404"
    s._detail_state.register(u_404, s._tls.detail_scope)
    _, raw_404 = s._fetch_jd_wire_only(u_404)
    assert raw_404 is None and attempts["404"] == 1


def test_track_a_labelled_location_strips_scripts_and_preserves_visible_labels():
    html = (
        "<html><head><script>window.__DATA__ = {'location: FakeScriptCity': 1};</script></head>"
        "<body><span>Location</span><span>Salzburg - Vienna</span>"
        "<p>Location: Berlin, Germany</p></body></html>"
    )
    cands = cs.extract_labelled_location(html)
    assert any("Salzburg" in c for c in cands)
    assert not any("FakeScriptCity" in c for c in cands)


def test_track_a_session_details_fast_specific_fragment_and_hiring_org():
    s = _make_scanner()
    preview = "Short summary about this platform engineering position in Munich. " * 4  # ~264 chars
    full_body = "Detailed platform engineering responsibilities, Kubernetes, Python, and EU Blue Card visa sponsorship provided. " * 6
    html = (
        '<html><head><script type="application/ld+json">'
        + json.dumps({"@type": "JobPosting", "title": "Platform Engineer", "description": preview,
                      "hiringOrganization": {"name": "Acme GmbH"},
                      "jobLocation": {"@type": "Place", "address": {"addressLocality": "Munich", "addressCountry": "DE"}}})
        + "</script></head><body>"
        + "<nav>Site navigation</nav>"
        + f'<section class="job-description"><p>{full_body}</p></section>'
        + "<footer>Employer marketing footer</footer></body></html>"
    )
    res = sd.parse_detail(html, "https://fixture.invalid/job/1", "https://fixture.invalid/job/1", s)
    assert res.status == "readable"
    assert res.hiring_org == "Acme GmbH"
    assert "EU Blue Card visa sponsorship" in res.text
    assert "Employer marketing footer" not in res.text


# ── Track B: CSOD API, Bolt RSC Flight, Talent Arabia semantic job-details, browser cap ──

def test_track_b_csod_jd_fetches_structured_api_and_caches_token(monkeypatch):
    s = _make_scanner()
    u1 = "https://gmv.csod.com/ux/ats/careersite/4/home/requisition/5213?lang=en-US"
    u2 = "https://gmv.csod.com/ux/ats/careersite/4/home/requisition/5214?lang=en-US"
    for u in (u1, u2):
        s._detail_state.register(u, s._tls.detail_scope)

    shell = (
        '<html><body><script>if(!csod.context) csod.context={"corp":"gmv","cultureID":1,'
        '"token":"guest-jwt-1"};</script></body></html>'
    )
    desc_html = (
        "<html><head><style>body{color:red}</style></head><body><p>"
        + ("Join GMV Aerospace engineering team building satellite navigation systems in Europe. " * 5)
        + "</p></body></html>"
    )
    seen_urls = []

    def fake_open(req, **kw):
        seen_urls.append((req.full_url, req.headers.get("Authorization")))
        if "/ux/ats/careersite/" in req.full_url:
            return _FakeResp(shell, req.full_url)
        assert req.headers.get("Authorization") == "Bearer guest-jwt-1"
        return _FakeResp(json.dumps({
            "status": 200,
            "data": {
                "displayTitle": "Space Engineer",
                "externalDescription": desc_html,
                "primaryLocation": {"city": "Lisbon", "state": "Lisbon", "country": "PT"},
                "additionalLocations": [{"city": "Madrid", "state": "Madrid", "country": "ES"}],
            },
        }), req.full_url)

    monkeypatch.setattr(cs.urllib.request, "urlopen", fake_open)
    d1, l1, _ = s._csod_jd(u1)
    d2, l2, _ = s._csod_jd(u2)
    assert len(d1) >= 200 and "satellite navigation" in d1 and "color:red" not in d1
    assert "Lisbon, Lisbon, PT" in l1 and "Madrid, Madrid, ES" in l1
    assert len(d2) >= 200
    # Shell fetched ONCE for token, then 2 API calls (3 total, not 4!)
    shell_fetches = [u for u, _ in seen_urls if "/ux/ats/careersite/" in u]
    assert len(shell_fetches) == 1


def test_track_b_bolt_rsc_flight_extraction_and_identity_guard():
    pid = "9b174ed7-41bf-4bdb-b443-a329d869de15"
    url = f"https://bolt.eu/en/careers/positions/{pid}"
    jd_html = "<p><strong>About Bolt</strong></p><p>" + ("Build urban mobility software with relocation support in Europe. " * 6) + "</p>"
    jd_bytes = len(jd_html.encode("utf-8"))
    chunk1 = f'0:["$","$Lc",null,{{"urlParts":["","en","careers","positions","{pid}",""]}}]\n'
    chunk2 = f'1f7:T{jd_bytes:x},' + jd_html
    chunk3 = (
        'e:["$","section",null,{"data-testid":"position-page","children":['
        '["$","span",null,{"data-testid":"sidebar-location","children":"Tallinn, Estonia"}],'
        '["$","div",null,{"dangerouslySetInnerHTML":{"__html":"$1f7"}}]]}]'
    )
    html = (
        "<html><body>"
        f"<script>self.__next_f.push([1,{json.dumps(chunk1)}])</script>"
        f"<script>self.__next_f.push([1,{json.dumps(chunk2)}])</script>"
        f"<script>self.__next_f.push([1,{json.dumps(chunk3)}])</script>"
        "</body></html>"
    )
    res = published_detail.capture(url, url + "/", html, lambda u: "")
    assert res is not None
    text, loc, org = res
    assert len(text) >= 200 and "urban mobility software" in text
    assert loc == "Tallinn, Estonia" and org == "Bolt"

    # Mismatched UUID must NOT be accepted
    wrong_url = "https://bolt.eu/en/careers/positions/00000000-0000-0000-0000-000000000000"
    assert published_detail.capture(wrong_url, wrong_url, html, lambda u: "") is None


def test_track_b_semantic_job_details_container_beats_short_meta_description():
    s = _make_scanner()
    html = (
        '<html><head><meta name="description" content="Talent Arabia recruitment agency boilerplate blurb that is short."></head>'
        '<body><div class="blog_details">'
        '<div class="job-details"><p>Description</p><ul>'
        '<li>Bachelor degree in Information Technology or equivalent engineering background.</li>'
        '<li>8+ years of experience in project and program management across enterprise systems.</li>'
        '<li>Strong analytical, planning, communication and security governance capabilities.</li>'
        '</ul></div>'
        '<div class="job-details"><p>Additional Info</p><ul><li>Effective time management and leadership.</li></ul></div>'
        '</div></body></html>'
    )
    desc, _, _ = s._parse_detail_html(html)
    assert len(desc) >= 300 and "enterprise systems" in desc and "Additional Info" in desc
    proven = sd.parse_detail(html, "https://talent-arabia.com/job-listings/detail/TA-233", "https://talent-arabia.com/job-listings/detail/TA-233", s)
    assert proven.status == "readable" and "enterprise systems" in proven.text


def test_track_b_global_browser_cap_default_raised_and_env_honored(monkeypatch):
    s = _make_scanner()
    url = "https://fixture.invalid/job/b1"
    s._detail_state.register(url, s._tls.detail_scope)
    monkeypatch.delenv("PACKTOWORKEU_JD_BROWSER_MAX", raising=False)
    s._jd_browser_used = 45
    assert s._detail_can_browser(url)  # old 40 cap would have starved this!
    s._jd_browser_used = 400
    assert not s._detail_can_browser(url)
    monkeypatch.setenv("PACKTOWORKEU_JD_BROWSER_MAX", "2")
    s._jd_browser_used = 2
    assert not s._detail_can_browser(url)


# ── Track C: Avature <div class="article article--result"> + directory facet filtering ──

def test_track_c_avature_div_result_cards_and_jobcountry_location(monkeypatch):
    s = _make_scanner()
    seed = "https://jobs.totalenergies.com/en_US/careers/SearchJobs/?jobRecordsPerPage=20"
    p1 = (
        '<html><body>'
        '<div class="article article--result" id="article--1"><div class="article__header">'
        '<div class="article__header__text"><h3 class="article__header__text__title">'
        '<a class="link" href="https://jobs.totalenergies.com/en_US/careers/JobDetail/Commodity-Buyer/86801">Commodity Buyer</a>'
        '</h3><ul class="list article__header__text__subtitle">'
        '<li class="list-item list-item-jobCountry">France</li></ul></div></div></div>'
        '<a class="paginationNextLink" href="https://jobs.totalenergies.com/en_US/careers/SearchJobs/?jobOffset=20">Next</a>'
        '</body></html>'
    )
    p2 = (
        '<html><body>'
        '<div class="article article--result" id="article--2"><div class="article__header">'
        '<div class="article__header__text"><h3 class="article__header__text__title">'
        '<a class="link" href="https://jobs.totalenergies.com/en_US/careers/JobDetail/Data-Engineer/86802">Data Engineer</a>'
        '</h3><ul class="list article__header__text__subtitle">'
        '<li class="list-item list-item-jobCountry">Belgium</li></ul></div></div></div>'
        '</body></html>'
    )
    monkeypatch.setattr(s, "_http_fetch_with_retry", lambda u, h, **kw: p2 if "jobOffset=20" in u else p1)
    jobs, diag = s._fetch_avature_jobs({"careers_url": seed})
    assert len(jobs) == 2
    assert jobs[0]["job_title"] == "Commodity Buyer" and jobs[0]["location_hint"] == "France"
    assert jobs[1]["job_title"] == "Data Engineer" and jobs[1]["location_hint"] == "Belgium"
    assert "2 in 2 page(s)" in diag


@pytest.mark.parametrize("url,expected", [
    ("https://worldwiders.com/jobs/sweden", True),
    ("https://worldwiders.com/jobs/director-2", True),
    ("https://worldwiders.com/jobs/information-technology-cybersecurity", True),
    ("https://worldwiders.com/job/performance-testing-expert-6094167", False),
    ("https://visasponsor.jobs/jobs/australia-country", True),
    ("https://visasponsor.jobs/jobs/health-and-care-industry", True),
    ("https://visasponsor.jobs/job/registered-nurse-theatre-sydney-nsw", False),
    ("https://example.com/jobs/germany", True),
    ("https://example.com/jobs/senior-software-engineer", False),
])
def test_track_c_category_facet_url_filtering(url, expected):
    assert cs.is_category_facet_url(url) is expected


# ── Track D: optional browser_fallback wait cap yields False instead of blocking 20 min ──

def test_track_d_optional_browser_sem_wait_caps_wait_without_raising():
    s = _make_scanner()
    # Hold the single browser semaphore slot from another thread
    s._browser_sem = threading.Semaphore(1)
    assert s._browser_sem.acquire(blocking=False)
    try:
        with s._browser_sem_wait("Jobs in Vienna", required=False, max_wait_sec=0.05) as ok:
            assert ok is False
        with pytest.raises(cs._BrowserBusy):
            with s._browser_sem_wait("Listing Co", required=True, max_wait_sec=0.05):
                pass
    finally:
        s._browser_sem.release()
