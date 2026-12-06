"""Offline regression tests for Run 20261201T190532 Tracks E, F, and G.

Track E: Assisted Ingestion queue admission for confirmed Cloudflare/Human
         verification walls (iframe Turnstile / exhausted observation budget /
         >=2 detail walls) and Doctolib DataDome detection, without false-queuing
         superseded static probes, bare 403/429s, or in-flight automatic checks.
Track F: Dynamic hardware-aware HTTP concurrency for 2-CPU/healthy-RAM vs
         RAM-starved hosts, HttpSchedule per_host=3 when http>=6, skipping
         redundant P35 loc_only scope_http on seed_url portals when detail_scan
         is enabled, and session_details.parse_detail fast paths.
Track G: CSOD JSON listing adapter (_fetch_csod_jobs) and Tyomarkkinatori
         public vacancy JSON detail adapter (_tyomarkkinatori_jd).
"""
from __future__ import annotations

import csv
import json
import threading
from types import SimpleNamespace

import pytest

from packtoworkeu.core import blocked_portals as bp
from packtoworkeu.core import saved_details, session_details as sd
from packtoworkeu.scanning import common
from packtoworkeu.scanning.career import career_scanner as cs
from packtoworkeu.scanning.response_evidence import challenge_reason, is_confirmed_wall


# ── Track E: Assisted Ingestion queue admission ──────────────────────────────

def _write_csv(path, fieldnames, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def test_track_e_queues_confirmed_listing_and_detail_walls_without_false_positives(tmp_path):
    err_cols = ["Run ID", "Timestamp", "Seed Name", "Phase", "Error Type", "Message", "Seed URL"]
    log_cols = ["Run ID", "Seed Name", "Company", "Source Type", "Target Country", "Status",
                "Provider", "Jobs Found", "Error", "Diagnostics", "Seed URL"]

    coolblue_msg = (
        "blocked access: 1 unresolved response(s); Human verification challenge page served "
        "instead of the job list; no listing could be read at https://www.coolblue.nl/en/vacancies/search"
    )
    manychat_msg = (
        "RuntimeError: listing access blocked: verification unresolved: observation budget exhausted; "
        "Cloudflare challenge page served instead of the job list; no listing could be read; "
        "verification pending (human action not inferred)"
    )
    englishjobs_msg = (
        "blocked access: 5 unresolved response(s); Cloudflare challenge page served instead of the "
        "job detail text; no job description could be read at https://englishjobs.de/clickout_alt/abc"
    )
    vwds_diag = (
        "static: access blocked (HTTP 403); browser fallback will report what it sees | "
        "blocked access: 1 unresolved response(s); Cloudflare challenge page served instead of the job list; "
        "no listing could be read at https://www.vwds.pt/careers/ | "
        "response evidence: url=https://www.vwds.pt/careers/; kind=blocked; transport=static listing; "
        "reason=Cloudflare challenge page served instead of the job list; no listing could be read"
    )
    denmark_msg = (
        "blocked access: 1 unresolved response(s); Human verification challenge page served instead of "
        "the job detail text; no job description could be read at https://jelber.dk/jobs/senior"
    )
    estonia_diag = (
        "descriptions deferred: 2 detail response(s) refused without verification evidence "
        "(HTTP 403 access blocked (human verification not confirmed) at https://cv.ee/vacancy/1)"
    )

    errs = tmp_path / "career_errors.csv"
    log = tmp_path / "career_scan_log.csv"
    _write_csv(errs, err_cols, [
        {"Seed Name": "Coolblue", "Message": coolblue_msg, "Seed URL": "https://www.coolblue.nl/en/vacancies/search"},
        {"Seed Name": "Manychat", "Message": manychat_msg, "Seed URL": "https://careers.manychat.com/positions"},
        {"Seed Name": "English Jobs DE", "Message": englishjobs_msg, "Seed URL": "https://englishjobs.de/jobs/visa-sponsorship"},
        {"Seed Name": "VWDS", "Message": "blocked access: 1 unresolved response(s); Cloudflare challenge page served instead of the job list; no listing could be read at https://www.vwds.pt/careers/", "Seed URL": "https://www.vwds.pt/careers/"},
        {"Seed Name": "Work in Denmark", "Message": denmark_msg, "Seed URL": "https://workindenmark.jobnet.dk/find-job"},
    ])
    _write_csv(log, log_cols, [
        {"Seed Name": "Coolblue", "Company": "Coolblue", "Status": "error", "Jobs Found": "0",
         "Error": coolblue_msg, "Diagnostics": coolblue_msg, "Seed URL": "https://www.coolblue.nl/en/vacancies/search"},
        {"Seed Name": "Manychat", "Company": "Manychat", "Status": "error", "Jobs Found": "0",
         "Error": manychat_msg, "Diagnostics": manychat_msg, "Seed URL": "https://careers.manychat.com/positions"},
        {"Seed Name": "English Jobs DE", "Company": "English Jobs DE", "Status": "partial", "Jobs Found": "17",
         "Error": englishjobs_msg, "Diagnostics": englishjobs_msg, "Seed URL": "https://englishjobs.de/jobs/visa-sponsorship"},
        {"Seed Name": "VWDS", "Company": "VWDS", "Status": "partial", "Jobs Found": "16",
         "Error": "", "Diagnostics": vwds_diag, "Seed URL": "https://www.vwds.pt/careers/"},
        {"Seed Name": "Work in Denmark", "Company": "Work in Denmark", "Status": "partial", "Jobs Found": "258",
         "Error": denmark_msg, "Diagnostics": denmark_msg, "Seed URL": "https://workindenmark.jobnet.dk/find-job"},
        {"Seed Name": "Work in Estonia", "Company": "Work in Estonia", "Status": "partial", "Jobs Found": "29",
         "Error": "", "Diagnostics": estonia_diag, "Seed URL": "https://workinestonia.com/job/"},
    ])

    queued = bp.blocked_portals_from_summary(
        {"artifacts": {"career": {"errors": str(errs), "scan_log": str(log)}}},
        include_detail_issues=True,
    )
    by_name = {row["seed_name"]: row["access_scope"] for row in queued}
    assert by_name == {
        "Coolblue": "listing",
        "Manychat": "listing",
        "English Jobs DE": "details",
    }


def test_track_e_doctolib_human_verification_prompt_is_confirmed_wall():
    html = (
        "<html><body><p>We need to verify that you are human... "
        "If you encounter difficulties, disable your VPN and update your browser or application. "
        "Code for support: a632eb1f18bd635a</p></body></html>"
    )
    reason = challenge_reason(html, status=403, subject="detail")
    assert is_confirmed_wall(reason)
    assert "Human verification challenge page served instead of the job detail text" in reason


# ── Track F: Dynamic hardware HTTP scaling + P35 seed_url skip + fast parse ──

def test_track_f_dynamic_http_scaling_across_cpu_and_ram_tiers(monkeypatch):
    gib = 1024 ** 3
    monkeypatch.delenv("PACKTOWORKEU_MAX_WORKERS", raising=False)
    monkeypatch.delenv("PACKTOWORKEU_HTTP_WORKERS", raising=False)
    common.set_high_performance(False)

    # RAM-starved 2-CPU host stays strictly capped at 3
    monkeypatch.setattr(common, "host_workers_limits", lambda: (2, 4 * gib, 1.5 * gib))
    assert common.recommended_workers("browser") == 1
    assert common.recommended_workers("company") == 2
    assert common.recommended_workers("http") == 3

    # 2-CPU host with healthy RAM (4.5 GiB free) keeps browser=1, company=2, scales HTTP to 6
    monkeypatch.setattr(common, "host_workers_limits", lambda: (2, 8 * gib, 4.5 * gib))
    assert common.recommended_workers("browser") == 1
    assert common.recommended_workers("company") == 2
    assert common.recommended_workers("http") == 6

    # 2-CPU host with 16 GiB RAM (10 GiB free) in Turbo scales HTTP up to 8 while browser stays 1
    monkeypatch.setattr(common, "host_workers_limits", lambda: (2, 16 * gib, 10 * gib))
    common.set_high_performance(True)
    try:
        assert common.recommended_workers("browser") == 1
        assert common.recommended_workers("company") == 2
        assert common.recommended_workers("http") == 8
    finally:
        common.set_high_performance(False)


def test_track_f_http_schedule_per_host_scales_with_http_pool(monkeypatch):
    monkeypatch.setattr(cs, "recommended_workers", lambda kind="browser", requested=None: 6 if kind == "http" else 1)
    sc = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    assert sc._http_schedule.total == 6
    assert sc._http_schedule.per_host == 3

    monkeypatch.setattr(cs, "recommended_workers", lambda kind="browser", requested=None: 3 if kind == "http" else 1)
    sc_low = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    assert sc_low._http_schedule.total == 3
    assert sc_low._http_schedule.per_host == 2


def test_track_f_seed_url_skips_redundant_p35_loc_only_scope_http(monkeypatch):
    sc = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    sc.detail_scan = True
    called = []
    monkeypatch.setattr(sc, "_detail_location_from_url", lambda url, allow_browser=False: called.append(url))

    jobs = {
        "k1": {"Job URL": "https://www.workinaustria.com/en/employees/jobs/jobdetail/1/dev",
               "Job Location": "", "_loc_pending": True},
    }
    diags = []
    sc._resolve_deferred_scope(
        {"name": "Work in Austria", "scope_policy": "seed_url", "target_country": "Austria"},
        jobs,
        [],
        {"quarantined": 0, "rejected_scope": 0},
        diags,
    )
    assert called == []
    assert "_loc_pending" not in jobs["k1"]


def test_track_f_session_details_skips_dom_rescan_on_full_jsonld_and_no_h1():
    sc = SimpleNamespace(config=cs.ProductionScannerConfig, _ISO3_TO_COUNTRY={})
    long_desc = "Detailed responsibilities for building distributed services in Python and Go. " * 25
    assert len(long_desc) >= 1200
    html = (
        '<html><body><script type="application/ld+json">'
        + json.dumps({"@type": "JobPosting", "title": "Staff Engineer", "description": long_desc,
                      "url": "https://example.test/jobs/1"})
        + '</script><div class="job-description">' + ("Longer noisy copy " * 140) + "</div></body></html>"
    )
    res = sd.parse_detail(html, "https://example.test/jobs/1", "https://example.test/jobs/1", sc)
    assert res.status == "readable"
    assert res.method == "jobposting_jsonld"

    # Without JSON-LD, specific container, or <h1>, fast-path returns empty without scanning full DOM.
    no_h1_html = "<html><body><div><p>" + ("Generic marketing prose " * 80) + "</p></div></body></html>"
    res2 = sd.parse_detail(no_h1_html, "https://example.test/jobs/2", "https://example.test/jobs/2", sc)
    assert res2.status == "empty"


# ── Track G: CSOD listing API & Tyomarkkinatori detail API ───────────────────

class _FakeResp:
    def __init__(self, body: str, status: int = 200):
        self._data = body.encode("utf-8")
        self.status = status

    def read(self, n=-1):
        return self._data if n < 0 else self._data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_track_g_csod_listing_api_paginates_and_caches_token(monkeypatch):
    sc = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    shell = (
        '<script>csod.context = {"corp":"gmv","cultureID":1,"cultureName":"en-US",'
        '"endpoints":{"cloud":"https://eu-fra.api.csod.com/"},"token":"jwt-test-token"};</script>'
    )
    page1 = {
        "data": {
            "totalCount": 2,
            "requisitions": [
                {"requisitionId": 5213, "displayJobTitle": "Systems Engineer",
                 "locations": [{"city": "Lisbon", "state": "Lisbon", "country": "PT"}]},
                {"requisitionId": 5214, "displayJobTitle": "Backend Developer",
                 "locations": [{"city": "Madrid", "state": "Madrid", "country": "ES"}]},
            ],
        }
    }

    def fake_urlopen(req, timeout=None, context=None):
        u = req.full_url
        if "gmv.csod.com/ux/ats/careersite/4/home" in u:
            return _FakeResp(shell)
        if "eu-fra.api.csod.com/rec-job-search/external/jobs" in u:
            assert req.get_header("Authorization") == "Bearer jwt-test-token"
            return _FakeResp(json.dumps(page1))
        raise AssertionError(f"Unexpected URL: {u}")

    monkeypatch.setattr(cs.urllib.request, "urlopen", fake_urlopen)
    jobs, diag = sc._fetch_csod_jobs({
        "name": "GMV",
        "careers_url": "https://gmv.csod.com/ux/ats/careersite/4/home?c=gmv&lang=en-US",
        "provider": "auto",
    })
    assert len(jobs) == 2
    assert diag == "csod API: 2 of 2"
    assert jobs[0]["url"] == "https://gmv.csod.com/ux/ats/careersite/4/home/requisition/5213?c=gmv&lang=en-US"
    assert jobs[0]["location"] == "Lisbon, Lisbon, PT"
    assert sc._csod_tokens[("gmv.csod.com", "4")] == ("jwt-test-token", 1)


def test_track_g_tyomarkkinatori_jd_extracts_multilingual_text_and_capture_proof(monkeypatch):
    sc = cs.CareerPortalScanner(input_csv="__unused__.csv", skip_preflight=True)
    vid = "d3a2964d-f812-4fc9-b604-359499c157b7"
    url = f"https://tyomarkkinatori.fi/en/personal-customers/vacancies/{vid}"
    payload = {
        "owner": {"company": {"en": "ICEYE Oy"}, "officeName": "ICEYE Oy, Espoo"},
        "location": {"postOffice": ""},
        "position": {
            "jobDescription": {
                "en": "Build internal software tools for satellite operations in Finland. " * 12,
                "fi": "Suomenkielinen kuvaus.",
            }
        },
    }

    def fake_urlopen(req, timeout=None, context=None):
        assert req.full_url == f"https://tyomarkkinatori.fi/api/jobposting-new/v1/public/jobpostings/{vid}"
        return _FakeResp(json.dumps(payload))

    monkeypatch.setattr(cs.urllib.request, "urlopen", fake_urlopen)
    desc, loc, org = sc._tyomarkkinatori_jd(url)
    assert "Build internal software tools" in desc
    assert loc == "Espoo, Finland"
    assert org == "ICEYE Oy"
    assert sc.get_captured_jd(url) == desc
    assert saved_details.capture_proof(sc, url, desc)


# ---------------------------------------------------------------------------
# Assisted Ingestion & Shared Posting Admission — chrome/search/FAQ/hidden nav
# ---------------------------------------------------------------------------

def test_nonposting_url_and_title_reject_multilingual_search_faq_language_and_country_links():
    from packtoworkeu.core import job_identity as ji

    noise_cases = [
        ("https://www.coolblue.nl/vacatures/zoeken", "Dutch (NL)"),
        ("https://www.coolblue.be/nl/vacatures/zoeken", "Vacancies in Belgium"),
        ("https://www.coolblue.de/jobs/suchen", "Vacancies in Germany"),
        ("https://www.coolblue.nl/en/vacancies/frequently-asked-questions", "To frequently asked questions"),
        ("https://www.coolblue.be/nl/vacatures/veelgestelde-vragen", "Veelgestelde vragen"),
        ("https://www.coolblue.de/jobs/haeufig-gestellte-fragen", "Häufig gestellte Fragen"),
        ("https://example.eu/fr/emplois/rechercher", "Offres en France"),
        ("https://example.eu/en/vacancies/relocation", "Relocation guide"),
        ("https://example.eu/en/vacancies/about-example", "About Example"),
        ("https://example.eu/jobs/search", "English (EN)"),
    ]
    for url, title in noise_cases:
        assert ji.nonposting_url(url), f"Expected nonposting_url to reject {url}"
        assert not ji.posting_candidate(url, title), f"Expected posting_candidate to reject {url} / {title}"

    # Multilingual nonposting title checks even on neutral URLs
    for title in ("Dutch (NL)", "Deutsch (DE)", "Vacancies in Belgium", "Vacancies in Germany",
                  "To frequently asked questions", "Stellenangebote in Deutschland"):
        assert ji.nonposting_title(title), f"Expected nonposting_title to reject {title!r}"

    # Genuine postings must remain admitted (including location mentions inside real role titles)
    valid_cases = [
        ("https://www.coolblue.nl/en/vacancies/data-analyst-supply-chain", "Data Analyst Supply Chain"),
        ("https://www.coolblue.nl/en/vacancies/senior-software-engineer-ai-enablement",
         "Senior Software Engineer AI Enablement"),
        ("https://example.eu/jobs/software-engineer-in-berlin", "Software Engineer in Berlin"),
        ("https://example.eu/vacancies/relocation-specialist-12345", "Relocation Specialist"),
    ]
    for url, title in valid_cases:
        assert not ji.nonposting_url(url), f"False positive nonposting_url on {url}"
        assert not ji.nonposting_title(title), f"False positive nonposting_title on {title!r}"
        assert ji.posting_candidate(url, title), f"False rejection posting_candidate on {url} / {title}"


def test_anchor_in_chrome_landmark_fails_open_on_stubs_and_honors_evaluate():
    class _StubNoEval:
        pass

    class _StubChrome:
        def evaluate(self, _script):
            return True

    class _StubMain:
        def evaluate(self, _script):
            return False

    assert bp._anchor_in_chrome_landmark(_StubNoEval()) is False
    assert bp._anchor_in_chrome_landmark(_StubChrome()) is True
    assert bp._anchor_in_chrome_landmark(_StubMain()) is False

