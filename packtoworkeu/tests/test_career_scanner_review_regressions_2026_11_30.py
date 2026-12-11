"""Focused regressions from the Career scanner A–Z review (2026-11-30).

These are offline tests: portal responses and adapter rows are synthetic, and
no browser or live portal is required.
"""
from __future__ import annotations

import csv
import threading

import pytest

from packtoworkeu.core.job_identity import explicit_detail_url
from packtoworkeu.scanning import common
from packtoworkeu.scanning.career import career_scanner as cs
from packtoworkeu.scanning.progress_events import final_diagnostics
from packtoworkeu.scanning.response_evidence import ListingDiagnostic


class _HtmlResponse:
    headers = {"Content-Type": "text/html; charset=utf-8"}
    status = 200

    def __init__(self, body: str, url: str):
        self.body = body
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit=-1):
        return self.body.encode("utf-8")

    def geturl(self):
        return self.url


def _write_seed(path, url, *, provider="auto"):
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["name", "careers_url", "provider", "target_country", "scope_policy"],
        )
        writer.writeheader()
        writer.writerow({
            "name": "Fixture",
            "careers_url": url,
            "provider": provider,
            "target_country": "Global",
            "scope_policy": "global",
        })


def _csv_rows(path):
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


_AALTO_PROFESSOR_URL = (
    "https://aalto.wd3.myworkdayjobs.com/aalto/job/"
    "Otaniemi-Espoo-Finland/Professor--Energy-strategy_R48477"
)


def test_aalto_workday_slug_recovers_the_role_instead_of_the_location():
    scanner = cs.CareerPortalScanner(
        input_csv="unused", skip_preflight=True, detail_scan=False,
    )
    title = scanner._title_from_url_slug(_AALTO_PROFESSOR_URL)
    assert title == "Professor Energy Strategy"
    assert not scanner.is_valid_job_title("unknown", "Work in Finland", _AALTO_PROFESSOR_URL)
    assert scanner.is_valid_job_title(title, "Work in Finland", _AALTO_PROFESSOR_URL)


def test_aalto_unknown_card_title_is_rescued_and_written(tmp_path, monkeypatch):
    seed = tmp_path / "seed.csv"
    output = tmp_path / "jobs.csv"
    _write_seed(seed, "https://www.workinfinland.com/en/open-jobs/", provider="workday")
    scanner = cs.CareerPortalScanner(
        input_csv=str(seed), output_csv=str(output), skip_preflight=True,
        detail_scan=False, max_workers=1,
    )
    scanner._fetch_provider_jobs = lambda _target: ([{
        "job_title": "unknown",
        "job_url": _AALTO_PROFESSOR_URL,
        "location_hint": "Espoo, Finland",
        "extraction_method": "workday_api",
    }], "workday API: 1")
    monkeypatch.setattr(cs, "fetch_static_jobs", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("a rescued provider row must not fall through to static HTML")))
    monkeypatch.setattr(scanner, "_get_or_launch_worker_browser", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("a rescued provider row must not launch the browser")))
    monkeypatch.setattr(scanner, "_run_detail_pipeline", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("explicit detail_scan=False must skip detail enrichment")))

    scanner.execute_crawler()

    jobs = _csv_rows(output)
    assert len(jobs) == 1
    assert jobs[0]["Job Title"] == "Professor Energy Strategy"
    assert jobs[0]["Job Country"] == "Finland"
    assert jobs[0]["Extraction Method"] == "workday_api+slug_title"


def test_coolblue_workday_cxs_route_and_adapter_shape(monkeypatch):
    import json

    board = "https://coolblue.wd103.myworkdayjobs.com/Careers-at-Coolblue"
    provider, slug, note = cs.sniff_provider("", board)
    assert (provider, slug, note) == (
        "workday", "coolblue.wd103.myworkdayjobs.com|coolblue|Careers-at-Coolblue", "",
    )
    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True, detail_scan=False)
    calls = []

    def cxs(url, headers, post_body=None):
        calls.append((url, post_body))
        return json.dumps({"total": 1, "jobPostings": [{
            "title": "Senior Software Engineer",
            "externalPath": "/job/Amsterdam/Senior-Software-Engineer_R12345",
            "locationsText": "Rotterdam, Netherlands",
            "bulletFields": ["Technology"],
        }]})

    monkeypatch.setattr(scanner, "_http_fetch_with_retry", cxs)
    monkeypatch.setenv("PACKTOWORKEU_WORKDAY_DETAILS", "0")
    jobs, diagnostic = scanner._fetch_provider_jobs({
        "careers_url": board, "provider": "workday", "board_slug": "",
    })

    assert calls == [(
        "https://coolblue.wd103.myworkdayjobs.com/wday/cxs/coolblue/Careers-at-Coolblue/jobs",
        {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""},
    )]
    assert diagnostic == "workday API: 1 (0 with JD text)"
    assert jobs[0]["job_title"] == "Senior Software Engineer"
    assert jobs[0]["job_url"].endswith("/Careers-at-Coolblue/job/Amsterdam/Senior-Software-Engineer_R12345")
    assert jobs[0]["location_hint"] == "Rotterdam, Netherlands"


def test_manychat_ashby_public_posting_route_and_adapter_shape(monkeypatch):
    import json

    ashby = "https://jobs.ashbyhq.com/manychat"
    assert cs.sniff_provider("", ashby)[:2] == ("ashby", "manychat")
    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True, detail_scan=False)
    calls = []

    def ashby_api(url, headers):
        calls.append(url)
        return json.dumps({"jobs": [{
            "title": "Staff Platform Product Manager, Core",
            "jobUrl": "https://jobs.ashbyhq.com/manychat/fixture-id",
            "applyUrl": "https://jobs.ashbyhq.com/manychat/fixture-id/application",
            "location": "Barcelona, Spain",
            "secondaryLocations": [{"location": "Amsterdam, Netherlands"}],
            "department": "Product", "employmentType": "FullTime",
            "workplaceType": "Hybrid", "descriptionPlain": "Own the Core platform roadmap.",
        }]})

    monkeypatch.setattr(scanner, "_http_fetch_with_retry", ashby_api)
    jobs, diagnostic = scanner._fetch_provider_jobs({
        "careers_url": "https://careers.manychat.com/positions",
        "provider": "ashby", "board_slug": "manychat",
    })

    assert calls == [
        "https://api.ashbyhq.com/posting-api/job-board/manychat?includeCompensation=false"
    ]
    assert diagnostic == "ashby API: 1"
    assert jobs[0]["job_title"] == "Staff Platform Product Manager, Core"
    assert jobs[0]["job_url"] == "https://jobs.ashbyhq.com/manychat/fixture-id"
    assert jobs[0]["location_hint"] == "Barcelona, Spain"
    assert jobs[0]["card_context"] == "Product | FullTime | Hybrid"
    assert jobs[0]["extraction_method"] == "ashby_api"


def test_csod_native_row_keys_are_normalized_before_provider_success(tmp_path, monkeypatch):
    seed = tmp_path / "seed.csv"
    output = tmp_path / "jobs.csv"
    _write_seed(seed, "https://gmv.csod.com/ux/ats/careersite/4/home?c=gmv&lang=en-US")
    monkeypatch.setattr(cs.ProductionScannerConfig, "ENABLE_DETAIL_SCAN", True)
    scanner = cs.CareerPortalScanner(
        input_csv=str(seed), output_csv=str(output), skip_preflight=True,
        detail_scan=False,
    )
    scanner._fetch_csod_jobs = lambda _target: ([{
        "title": "Systems Engineer",
        "url": "https://gmv.csod.com/ux/ats/careersite/4/home/requisition/5213?c=gmv&lang=en-US",
        "location": "Lisbon, Lisbon, PT",
        "method": "api:csod",
    }], "csod API: 1 of 1")
    monkeypatch.setattr(cs, "fetch_static_jobs", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("usable CSOD rows must not fall through to static fetch")))
    monkeypatch.setattr(scanner, "_get_or_launch_worker_browser", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("usable CSOD rows must not launch browser fallback")))
    monkeypatch.setattr(scanner, "_run_detail_pipeline", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("explicit detail_scan=False must skip detail enrichment")))

    scanner.execute_crawler()

    jobs = _csv_rows(output)
    assert len(jobs) == 1
    assert jobs[0]["Job Title"] == "Systems Engineer"
    assert jobs[0]["Job URL"].endswith("/requisition/5213?lang=en-US")
    assert jobs[0]["Extraction Method"] == "api:csod"
    assert jobs[0]["JD Read Status"] == "unattempted"
    assert _csv_rows(tmp_path / "jobs_quarantine.csv") == []
    log = _csv_rows(tmp_path / "jobs_scan_log.csv")[0]
    # The row is deliberately unread because detail scanning was opted out.
    # Target-level Status remains partial: it describes overall scan coverage,
    # not just whether the listing page itself was traversed.
    assert log["Status"] == "partial"
    assert "JD coverage incomplete:" in log["Diagnostics"]
    assert "detail scan disabled by request" in log["Diagnostics"]
    assert "unattempted=1" in log["Diagnostics"]


def test_unusable_provider_batch_falls_back_and_retires_stale_failure(tmp_path, monkeypatch):
    seed = tmp_path / "seed.csv"
    output = tmp_path / "jobs.csv"
    _write_seed(seed, "https://jobs.fixture.invalid/jobs")
    monkeypatch.setattr(cs.ProductionScannerConfig, "ENABLE_DETAIL_SCAN", True)
    scanner = cs.CareerPortalScanner(
        input_csv=str(seed), output_csv=str(output), skip_preflight=True,
        detail_scan=False,
    )
    scanner._fetch_provider_jobs = lambda _target: ([{
        "job_title": "Software Engineer",
        "job_url": "https://jobs.fixture.invalid/apply",
        "location_hint": "Berlin, Germany",
        "extraction_method": "fixture_api",
    }], "provider API failed: listing incomplete: endpoint unavailable")

    static_calls = []

    def static_fallback(url, **_kwargs):
        static_calls.append(url)
        return ([{
            "job_title": "Reliability Engineer",
            "job_url": "https://jobs.fixture.invalid/jobs/reliability-engineer-12345",
            "location_hint": "Berlin, Germany",
            "extraction_method": "static_html",
        }], ListingDiagnostic(
            "static HTML: 1; stated total 1 reconciled",
            complete=True, expected_total=1,
        ))

    monkeypatch.setattr(cs, "fetch_static_jobs", static_fallback)
    monkeypatch.setattr(scanner, "_get_or_launch_worker_browser", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("a complete static fallback must not launch the browser")))
    monkeypatch.setattr(scanner, "_run_detail_pipeline", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("explicit detail_scan=False must skip detail enrichment")))

    scanner.execute_crawler()

    assert static_calls == ["https://jobs.fixture.invalid/jobs"]
    jobs = _csv_rows(output)
    assert len(jobs) == 1 and jobs[0]["Job Title"] == "Reliability Engineer"
    assert len(_csv_rows(tmp_path / "jobs_quarantine.csv")) == 1
    log = _csv_rows(tmp_path / "jobs_scan_log.csv")[0]
    assert log["Status"] == "partial"
    assert "provider attempt superseded by completed listing fallback" in log["Diagnostics"]
    assert "JD coverage incomplete:" in log["Diagnostics"]
    assert "detail scan disabled by request" in log["Diagnostics"]
    assert "unattempted=1" in log["Diagnostics"]
    assert "endpoint unavailable" not in log["Diagnostics"]
    assert "listing incomplete:" not in log["Diagnostics"]


def test_detail_scan_false_is_an_explicit_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(cs.ProductionScannerConfig, "ENABLE_DETAIL_SCAN", True)
    assert cs.CareerPortalScanner(input_csv=str(tmp_path / "unused.csv")).detail_scan is True
    assert cs.CareerPortalScanner(
        input_csv=str(tmp_path / "unused.csv"), detail_scan=True,
    ).detail_scan is True
    assert cs.CareerPortalScanner(
        input_csv=str(tmp_path / "unused.csv"), detail_scan=False,
    ).detail_scan is False


def test_dotlinkers_seed_and_real_posting_shapes_are_admitted_and_paged(monkeypatch):
    seed = "https://dotlinkers-itrecruitment.com/category/job-offers-en/"
    page2 = seed + "page/2/"
    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True, detail_scan=False)
    scanner._current_seed_url = seed
    assert scanner._is_direct_listing_seed_url(seed)
    assert scanner._is_direct_listing_seed_url(seed + "page/2/")
    first_url = "https://dotlinkers-itrecruitment.com/client-success-growth-manager-warsaw-1665-2/"
    second_url = "https://dotlinkers-itrecruitment.com/java-engineer-team-lead-krakow-1662-2/"
    assert scanner.is_valid_job_url(first_url)
    assert scanner.is_valid_job_url(second_url)
    assert not scanner.is_valid_job_url("https://dotlinkers-itrecruitment.com/about-us/")
    assert not scanner.is_valid_job_url(
        "https://other.invalid/client-success-growth-manager-warsaw-1665-2/"
    )

    class DirectRows:
        url = seed

        def evaluate(self, _javascript):
            return [
                {"job_title": "Senior .NET Engineer | Warsaw | #1647",
                 "job_url": "https://dotlinkers-itrecruitment.com/senior-net-engineer-warsaw-1647-2/",
                 "location_hint": ""},
                {"job_title": "AI Software Engineer | Remote | #1659",
                 "job_url": "https://dotlinkers-itrecruitment.com/ai-software-engineer-remote-1659-2/",
                 "location_hint": ""},
            ]

    direct = {row["job_url"]: row for row in scanner._direct_listing_anchor_rows(DirectRows())}
    assert direct["https://dotlinkers-itrecruitment.com/senior-net-engineer-warsaw-1647-2/"]["job_title"] == "Senior .NET Engineer"
    assert direct["https://dotlinkers-itrecruitment.com/senior-net-engineer-warsaw-1647-2/"]["location_hint"] == "Warsaw"
    assert direct["https://dotlinkers-itrecruitment.com/ai-software-engineer-remote-1659-2/"]["job_title"] == "AI Software Engineer"
    assert direct["https://dotlinkers-itrecruitment.com/ai-software-engineer-remote-1659-2/"]["location_hint"] == "Remote"
    assert direct["https://dotlinkers-itrecruitment.com/ai-software-engineer-remote-1659-2/"]["posting_location_field"] is True

    first_titles = [
        ("Client Success & Growth Manager | Warsaw | #1665", "client-success-growth-manager-warsaw-1665-2"),
        ("Java Engineer Team Lead | Krakow | #1662", "java-engineer-team-lead-krakow-1662-2"),
        ("Digital Marketing Manager | Warsaw | #1664", "digital-marketing-manager-warsaw-1664-2"),
        ("Vendor Due Diligence Specialist | Warsaw | #1657", "vendor-due-diligence-specialist-warsaw-1657-2"),
        ("Fullstack Python Software Engineer | Warsaw | #1656", "fullstack-python-software-engineer-warsaw-1656-2"),
    ]
    second_titles = [
        ("AI Software Engineer | Remote | #1659", "ai-software-engineer-remote-1659-2"),
        ("AI Platform Engineer | Remote | #1658", "ai-platform-engineer-remote-1658-2"),
        ("Product Engineer with Golang | Remote | #1660", "product-engineer-with-golang-remote-1660-2"),
        ("Senior Java Engineer | Krakow | #1649", "senior-java-engineer-krakow-1649-2"),
        ("Senior .NET Engineer | Warsaw | #1647", "senior-net-engineer-warsaw-1647-2"),
    ]

    def page(items, pager=""):
        cards = []
        for title, slug in items:
            role, place, _req = [part.strip() for part in title.split("|")]
            location = ("Warsaw, Poland" if place == "Warsaw"
                        else "Krakow" if place == "Krakow" else "")
            position = "Software Engineer" if slug.startswith("senior-net-") else role
            location_row = (
                f"<li><strong>Location:</strong> {location}</li>" if location else "")
            cards.append(
                '<div class="gdlr-core-blog-grid"><div class="gdlr-core-blog-grid-frame">'
                f'<h3 class="gdlr-core-blog-title"><a href="/{slug}/">{title}</a></h3>'
                '<div class="gdlr-core-blog-content"><ul>'
                f'<li><strong>Position:</strong> {position}</li>{location_row}'
                '</ul></div></div></div>'
            )
        facets = ('<button id="toggle-categories">See All</button>'
                  '<button id="toggle-locations">See All</button>')
        return f"<html><body>{facets}{''.join(cards)}{pager}</body></html>"

    first = page(first_titles,
                 '<nav class="pagination"><a href="/category/job-offers-en/page/2/">2</a>'
                 '<a href="/category/job-offers-en/page/3/">3</a></nav>')
    second = page(second_titles,
                  '<nav class="pagination"><a href="/category/job-offers-en/page/2/">2</a></nav>')
    responses = {seed: first, page2: second}
    fetched = []

    def fake_urlopen(req, *_args, **_kwargs):
        url = req.full_url
        fetched.append(url)
        if url not in responses:
            raise AssertionError(f"unexpected static pagination URL: {url}")
        return _HtmlResponse(responses[url], url)

    monkeypatch.setattr(cs.urllib.request, "urlopen", fake_urlopen)
    class FixtureOpener:
        def open(self, req, timeout=None):
            return fake_urlopen(req, timeout=timeout)
    monkeypatch.setattr(cs.urllib.request, "build_opener", lambda *_: FixtureOpener())
    jobs, diagnostic = cs.fetch_static_jobs(
        seed,
        url_validator=scanner.is_valid_job_url,
        title_validator=lambda title, url: scanner.is_valid_job_title(title, "Dotlinkers", url),
    )
    assert len(jobs) == 10
    assert fetched == [seed, page2]
    assert "2 page(s)" in str(diagnostic)
    assert "listing incomplete:" not in str(diagnostic)
    assert diagnostic.needs_dom is False
    by_url = {job["job_url"]: job for job in jobs}
    assert by_url[first_url]["job_title"] == "Client Success & Growth Manager"
    assert by_url[first_url]["location_hint"] == "Warsaw, Poland"
    assert by_url[second_url]["job_title"] == "Java Engineer Team Lead"
    assert by_url[second_url]["location_hint"] == "Krakow"
    remote_url = "https://dotlinkers-itrecruitment.com/ai-software-engineer-remote-1659-2/"
    assert by_url[remote_url]["job_title"] == "AI Software Engineer"
    assert by_url[remote_url]["location_hint"] == "Remote"
    senior_dotnet_url = "https://dotlinkers-itrecruitment.com/senior-net-engineer-warsaw-1647-2/"
    assert by_url[senior_dotnet_url]["job_title"] == "Senior .NET Engineer"
    assert by_url[senior_dotnet_url]["location_hint"] == "Warsaw, Poland"


def test_tencent_post_id_query_is_a_nonempty_job_identifier():
    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True)
    scanner._current_seed_url = "https://careers.tencent.com/en-us/search.html"
    posting = "https://careers.tencent.com/en-us/jobdesc.html?postId=2074064866687238144"
    assert scanner.has_job_identifier_query(posting)
    assert explicit_detail_url(posting)
    assert scanner.is_valid_job_url(posting)
    assert not scanner.has_job_identifier_query(
        "https://careers.tencent.com/en-us/jobdesc.html?postId="
    )


def test_empty_page_proof_requires_a_standalone_message():
    positive = cs.explicit_empty_state_text([
        "There are currently no jobs available.",
        "Our company builds software for teams that have no jobs listed in this article.",
    ])
    assert positive == "There are currently no jobs available."
    for localized in (
        "Keine offenen Stellen gefunden.",
        "Geen vacatures",
        "Inga lediga jobb",
        "No hay vacantes",
    ):
        assert cs.explicit_empty_state_text([localized]) == localized
    assert cs.explicit_empty_state_text([
        "No jobs? Learn more about our team and follow our careers updates."
    ]) == ""
    assert cs.explicit_empty_state_text([
        "The page explains why no jobs are listed in an unrelated news story."
    ]) == ""
    assert common.completion_status(0, "", []) == "unverified_empty"
    assert common.completion_status(
        0, "", [f"verified empty: page states no vacancies ({positive})"]
    ) == "empty"


def test_truncated_diagnostics_keep_the_listing_incomplete_marker():
    coverage = {
        "observed": 1, "readable": 1, "thin": 0, "empty": 0,
        "failed": 0, "blocked": 0, "unattempted": 0,
    }
    text = final_diagnostics(
        ["listing incomplete: provider page cap reached"]
        + ["large embedded note " * 150 for _ in range(30)],
        coverage,
        extra=["additional note " * 1000],
    )
    assert len(text) == 4000
    assert text.endswith("unattempted=0")
    assert "completion warning: listing incomplete:" in text
    assert common.completion_status(1, "", [text]) == "partial"


def test_unverified_empty_after_navigation_retracts_a_stale_dns_error(tmp_path):
    seed_url = "https://target.example/jobs"
    scan_log = tmp_path / "scan_log.csv"
    errors = tmp_path / "errors.csv"
    with scan_log.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["Run ID", "Seed Name", "Company", "Status", "Error", "Diagnostics", "Seed URL"]
        )
        writer.writeheader()
        writer.writerow({
            "Run ID": "R1", "Seed Name": "Target", "Company": "Target",
            "Status": "unverified_empty", "Error": "",
            "Diagnostics": "first navigation: ERR_NAME_NOT_RESOLVED; retry: seed navigation returned; "
                           "dead end: no job cards",
            "Seed URL": seed_url,
        })
    with errors.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=cs._ERROR_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "Run ID": "R1", "Seed Name": "Target", "Phase": "target",
            "Error Type": "RuntimeError",
            "Message": "seed page unreachable: no network route from the scanning machine "
                       "[ERR_NAME_NOT_RESOLVED]",
            "Seed URL": seed_url,
        })

    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True)
    scanner.run_id = "R1"
    scanner._errors_csv = str(errors)
    scanner._clear_recovered_dns_errors(str(scan_log))
    assert _csv_rows(errors) == []


def test_unrecovered_dns_error_is_not_retracted(tmp_path):
    seed_url = "https://target.example/jobs"
    scan_log = tmp_path / "scan_log.csv"
    errors = tmp_path / "errors.csv"
    with scan_log.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["Run ID", "Seed Name", "Company", "Status", "Error", "Diagnostics", "Seed URL"]
        )
        writer.writeheader()
        writer.writerow({
            "Run ID": "R1", "Seed Name": "Target", "Company": "Target",
            "Status": "error", "Error": "seed page unreachable: ERR_NAME_NOT_RESOLVED",
            "Diagnostics": "first navigation failed: ERR_NAME_NOT_RESOLVED",
            "Seed URL": seed_url,
        })
    with errors.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=cs._ERROR_COLUMNS)
        writer.writeheader()
        writer.writerow({
            "Run ID": "R1", "Seed Name": "Target", "Phase": "target",
            "Error Type": "RuntimeError",
            "Message": "seed page unreachable: ERR_NAME_NOT_RESOLVED",
            "Seed URL": seed_url,
        })

    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True)
    scanner.run_id = "R1"
    scanner._errors_csv = str(errors)
    scanner._clear_recovered_dns_errors(str(scan_log))
    assert len(_csv_rows(errors)) == 1


def test_offline_streak_updates_are_atomic_across_company_workers():
    scanner = cs.CareerPortalScanner(input_csv="unused", skip_preflight=True)
    scanner._route_down = threading.Event()
    scanner._offline_streak = 0
    workers = 32
    barrier = threading.Barrier(workers)

    def fail_without_route():
        barrier.wait()
        scanner._note_offline_seed_failure()

    threads = [threading.Thread(target=fail_without_route) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
    assert all(not thread.is_alive() for thread in threads)
    assert scanner._offline_streak_snapshot() == workers
    assert scanner._route_down.is_set()

    scanner._note_route_restored()
    assert scanner._offline_streak_snapshot() == 0
    assert not scanner._route_down.is_set()


@pytest.mark.parametrize(
    "raw_location,target_country,expected",
    [
        ("Barcelona, Spain; Amsterdam, Netherlands", "Spain", "Barcelona, Spain"),
        ("Barcelona, Spain; Amsterdam, Netherlands", "Netherlands", "Amsterdam, Netherlands"),
        ("Barcelona, Spain / Amsterdam, Netherlands", "Netherlands", "Amsterdam, Netherlands"),
        ("Barcelona / Spain; Amsterdam / Netherlands", "Spain", "Barcelona, Spain"),
        ("Barcelona, Spain, Amsterdam, Netherlands", "Netherlands", "Amsterdam, Netherlands"),
        ("Barcelona, Spain or Amsterdam, Netherlands", "Spain", "Barcelona, Spain"),
        (
            "Milan (Italy), London (UK), Madrid (Spain), or Warsaw (Poland)",
            "Italy", "Milan, Italy",
        ),
        # A city-only list, a single site, an all-same-country list, and an
        # ambiguous country/state label must not be promoted into a selection.
        ("Barcelona; Amsterdam", "Spain", ""),
        ("Barcelona, Spain", "Spain", ""),
        ("Berlin, Germany; Munich, Germany", "Germany", ""),
        ("Barcelona, Spain; Tbilisi, Georgia", "Spain", ""),
        ("Barcelona (Spain); Tbilisi (Georgia)", "Spain", ""),
    ],
)
def test_mixed_country_observed_location_list_selects_only_explicit_target(
    raw_location, target_country, expected,
):
    scanner = cs.CareerPortalScanner(
        input_csv="unused", skip_preflight=True, detail_scan=False,
    )
    assert scanner._location_in_target_country(
        raw_location, {"target_country": target_country},
    ) == expected


def test_title_rescue_never_uses_listing_heading_as_posting_title():
    scanner = cs.CareerPortalScanner(input_csv='unused', skip_preflight=True)
    url = 'https://fixture.invalid/jobs/software-engineer-12345'
    scanner._detail_state.put(url, ('', '', ''), metadata={
        'listing': True, 'titles': ['Software Engineer']})
    assert scanner._title_from_detail_page(url, 'Fixture') == ''
    scanner._detail_state.put(url, ('', '', ''), metadata={
        'listing': False, 'titles': ['Software Engineer']})
    assert scanner._title_from_detail_page(url, 'Fixture') == 'Software Engineer'
