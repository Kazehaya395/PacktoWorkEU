"""Italian job-listing portals added 2026-12-17: seed validation & live probe.

Offline tests always run and verify:
- Every unique portal URL is present in company_Career_seed.csv
- Schema, source_type, scope_policy, exact URL, and host structure pass
- No duplicate targets exist (including Adecco(Italy), which already existed)
- CareerPortalScanner.read_seed_file() loads every new portal untouched

Live site-load and job-detection checks are opt-in so offline CI stays fast:
    PACKTOWORKEU_LIVE_TESTS=1 uv run python -m pytest packtoworkeu/tests/test_italian_new_portals.py -v
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import pytest

from packtoworkeu.application import seed_manager
from packtoworkeu.scanning.career.career_scanner import CareerPortalScanner

NEW_ITALIAN_PORTALS = [
    ("Gi Group Italia", "https://www.gigroup.it/offerte-lavoro/"),
    (
        "Trovolavoro Italia (Search)",
        "https://offerte.trovolavoro.com/en/careers/jobs/search?uiid=12451367&temp=1#by-cand_search-degree_gt=1&cand_search-salary_gt=1&cand_search-career_gt=1&cand_search-percent_gt=1&cand_search-e_type_gt=1&order_by=default&",
    ),
    ("Randstad Italia", "https://www.randstad.it/offerte-lavoro/"),
    (
        "Umana (Secretariat - Rome)",
        "https://www.umana.it/per-le-persone/offerte-di-lavoro/segreteria/lazio/roma/",
    ),
    (
        "Umana (Tourism & Catering - Rome)",
        "https://www.umana.it/per-le-persone/offerte-di-lavoro/turismo-ristorazione/lazio/roma/",
    ),
    ("Openjobmetis", "https://www.openjobmetis.it/it/candidati/offerte-di-lavoro"),
    ("Manpower Italia", "https://www.manpower.it/it/trova-lavoro?page=1"),
    ("Synergie Italia", "https://www.synergie-italia.it/candidato/offerte-di-lavoro"),
    ("Lavoropiù", "https://www.lavoropiu.it/offerte-di-lavoro/?category=&city=&dst=10"),
    ("During", "https://portale.during.it/offerta-lavoro"),
    ("Archimede", "https://portale.archimedespa.it/offerte-lavoro/"),
]

# Already present in company_Career_seed.csv prior to 2026-12-17.
EXISTING_ADECCO_ITALY_URL = "https://www.adecco.com/it-it/offerte-lavoro"

ALL_UNIQUE_ITALIAN_PORTALS = NEW_ITALIAN_PORTALS + [
    ("Adecco(Italy)", EXISTING_ADECCO_ITALY_URL),
]


def _load_career_rows():
    path = seed_manager.bundled_career_path()
    return [
        r
        for r in seed_manager.read_seed_rows(path)["rows"]
        if not seed_manager.is_comment_row(r)
    ]


def test_new_italian_portals_present_and_valid():
    rows = _load_career_rows()
    by_name = {r["name"].strip(): r for r in rows}
    url_counts: dict[str, int] = {}
    for r in rows:
        u = r["careers_url"].strip().casefold()
        url_counts[u] = url_counts.get(u, 0) + 1

    for name, url in NEW_ITALIAN_PORTALS:
        assert name in by_name, f"Missing seed row: {name}"
        row = by_name[name]
        assert row["careers_url"].strip() == url, f"{name}: URL mismatch"
        assert row["target_country"].strip() == "Italy", f"{name}: expected target_country=Italy"
        assert row["scope_policy"].strip() == "seed_url", f"{name}: expected scope_policy=seed_url"
        assert row["source_type"].strip() == "recruiter", f"{name}: expected source_type=recruiter"
        assert not seed_manager.validate_row(row), (name, seed_manager.validate_row(row))
        parsed = urlsplit(url)
        assert parsed.scheme == "https" and parsed.hostname and not parsed.username
        assert url_counts[url.casefold()] == 1, f"{name}: duplicate URL in career seed"

    # Confirm Adecco(Italy) was not duplicated.
    assert url_counts.get(EXISTING_ADECCO_ITALY_URL.casefold()) == 1


def test_career_scanner_loads_new_italian_portals():
    path = seed_manager.bundled_career_path()
    loaded = CareerPortalScanner(input_csv=str(path), skip_preflight=True).read_seed_file()
    loaded_by_name = {(r["seed_name"], r["careers_url"]): r for r in loaded}
    for name, url in NEW_ITALIAN_PORTALS:
        assert (name, url) in loaded_by_name, f"CareerPortalScanner skipped {name}"
        assert loaded_by_name[(name, url)]["target_country"] == "Italy"


@pytest.mark.skipif(
    os.environ.get("PACKTOWORKEU_LIVE_TESTS", "").strip() != "1",
    reason="Set PACKTOWORKEU_LIVE_TESTS=1 to run live site-load and job-detection probes",
)
@pytest.mark.parametrize("name,url", ALL_UNIQUE_ITALIAN_PORTALS)
def test_live_italian_portal_load_and_job_detection(name: str, url: str):
    """Live HTTP load & basic listing check (run locally with internet access)."""
    import re
    import urllib.request

    req = urllib.request.Request(
        url.split("#", 1)[0],
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        assert 200 <= resp.status < 400, f"{name}: HTTP {resp.status}"
        html = resp.read().decode("utf-8", errors="replace")

    assert len(html) > 2000, f"{name}: response body unexpectedly short ({len(html)} bytes)"
    # Check for job-listing indicators or explicit JS-rendered shell marker.
    lower = html.casefold()
    has_job_signal = bool(
        re.search(
            r'offerta|offerte|annunci|posizion|jobposting|job-card|job_card|'
            r'vacancy|vacancies|candidati|careers|lavoro|__next__|__nuxt__|data-reactroot',
            lower,
        )
    )
    assert has_job_signal, f"{name}: no job-listing or app-shell signals found in HTML"
