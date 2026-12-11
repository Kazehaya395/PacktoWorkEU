"""Retry UI guidance covers both ATS and career targets without network access."""
from packtoworkeu.application.scan_scope import retry_status, save_plan
from packtoworkeu.db import database as db


def _start(path, run_id, ats, career, *, retry_of=None):
    db.start_scan_run(path, run_id, "full", len(ats), len(career))
    scope = dict(version=1, method="full", ats=ats, career=career)
    if retry_of:
        scope["retry_of"] = retry_of
    save_plan(path, run_id, scope)


def _log(path, run_id, phase, target, *, status, error="", diagnostics="", jobs_found=0):
    db.record_scan_log_rows(path, run_id, phase, [dict(
        seed_name=target["name"], company=target["name"],
        target_country=target.get("target_country", "Global"),
        seed_url=target["careers_url"], status=status, error=error,
        diagnostics=diagnostics, jobs_found=jobs_found,
    )])


def test_latest_retry_outcome_names_ats_and_career_and_distinguishes_429_from_seed_fix(tmp_path):
    path = str(tmp_path / "retry.db")
    db.initialize(path)
    ats = dict(name="AtsFixture", careers_url="https://ats.example/jobs", target_country="Global")
    career = dict(name="CareerFixture", careers_url="https://career.example/jobs", target_country="Germany")

    _start(path, "retry-1", [ats], [career], retry_of="first-run")
    _log(path, "retry-1", "ats", ats, status="partial", jobs_found=20,
         diagnostics=("listing incomplete: Workday observed=20; total=586 | "
                      "JD coverage: observed=20; readable=20; thin=0; empty=0; failed=0; "
                      "blocked=0; unattempted=0 | "
                      "response evidence: url=https://ats.example/jobs; http_status=429; "
                      "throttled_429=5"))
    _log(path, "retry-1", "career", career, status="error",
         error="Seed identity conflict: configured careers board belongs to another employer")
    db.finish_scan_run(path, "retry-1", status="partial")

    result = retry_status(path, "retry-1")
    assert result["attempted_ats"] == 1 and result["attempted_career"] == 1
    assert result["retry_of"] == "first-run" and result["remaining"] == 2
    assert "did not resolve all targets" in result["message"]
    lines = "\n".join(result["incomplete_lines"])
    assert "[ATS] AtsFixture" in lines
    assert "listing 20/586 observed" in lines
    assert "HTTP 429 rate limit" in lines and "5 requests throttled" in lines
    assert "final cause is not established" in lines.casefold()
    assert "review the run log" in lines.casefold()
    assert "[CAREER] CareerFixture [Germany]" in lines
    assert "Seed/configuration mismatch" in lines
    assert "Data Management" in lines and "fresh Custom Scan" in lines
    assert "Retry reuses this saved scope" in lines


def test_complete_career_listing_with_unresolved_descriptions_is_review_only(tmp_path):
    path = str(tmp_path / "career-review.db")
    db.initialize(path)
    career = dict(name="CareerOnly", careers_url="https://career.example/jobs", target_country="Global")
    _start(path, "review-run", [], [career])
    diagnostics = (
        "AMS search: 3 distinct posting IDs on 1 page(s) | "
        "JD coverage: observed=3; readable=2; thin=0; empty=0; failed=1; blocked=0; unattempted=0 | "
        "response evidence: url=https://career.example/job/3; kind=failed; reason=description unavailable | "
        "JD coverage incomplete: 1 observed posting(s) without a usable full JD"
    )
    _log(path, "review-run", "career", career, status="partial", jobs_found=3,
         diagnostics=diagnostics)
    db.finish_scan_run(path, "review-run", status="partial")

    result = retry_status(path, "review-run")
    assert result["attempted_ats"] == 0 and result["attempted_career"] == 1
    assert result["remaining"] == 0
    assert result["incomplete_lines"] == []
    assert len(result["reviews"]) == 1
    assert "No portal targets remain eligible for retry" in result["message"]
    assert "do not need a portal rescan" in result["message"]
    assert "[CAREER] CareerOnly" in result["review_lines"][0]
    assert "descriptions readable 2/3, 1 unresolved" in result["review_lines"][0]
    assert "Review unresolved descriptions" in result["review_lines"][0]
    assert "no portal rescan is indicated" in result["review_lines"][0]


def test_404_and_missing_scan_log_have_different_actionable_guidance(tmp_path):
    path = str(tmp_path / "missing-outcome.db")
    db.initialize(path)
    ats = dict(name="StaleBoard", careers_url="https://old.example/jobs", target_country="Global")
    career = dict(name="NoOutcome", careers_url="https://career.example/jobs", target_country="Global")
    _start(path, "missing-run", [ats], [career])
    _log(path, "missing-run", "ats", ats, status="error", error="HTTP Error 404: Not Found")
    db.finish_scan_run(path, "missing-run", status="partial")

    result = retry_status(path, "missing-run")
    assert result["remaining"] == 2
    lines = "\n".join(result["incomplete_lines"])
    assert "HTTP 404" in lines and "Verify the official board URL/provider" in lines
    assert "fresh Custom Scan" in lines and "Retry repeats the saved URL" in lines
    assert "[CAREER] NoOutcome" in lines
    assert "No scan-log outcome was saved" in lines
