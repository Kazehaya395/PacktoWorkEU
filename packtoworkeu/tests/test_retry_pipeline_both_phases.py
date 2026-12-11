"""An offline pipeline regression exercises retry with ATS AND career seed targets."""
import csv
from pathlib import Path
from types import SimpleNamespace

from packtoworkeu.application import seed_manager
from packtoworkeu.application.scan_scope import retry_status
from packtoworkeu.db import database as db
from packtoworkeu.scanning import pipeline


def _write_csv(path, rows, fields):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_retry_runs_frozen_ats_and_career_seed_targets_then_explains_remaining(tmp_path, monkeypatch):
    ats_seed = tmp_path / "ats_seed.csv"
    career_seed = tmp_path / "career_seed.csv"
    _write_csv(ats_seed, [dict(name="AtsFixture", careers_url="https://ats.example/jobs",
                               target_country="Global", provider="workday")],
               ["name", "careers_url", "target_country", "provider"])
    _write_csv(career_seed, [dict(name="CareerFixture", careers_url="https://career.example/jobs",
                                  target_country="Germany", provider="auto")],
               ["name", "careers_url", "target_country", "provider"])
    out_dir = tmp_path / "exports"
    out_dir.mkdir()
    db_path = str(tmp_path / "pipeline.db")
    db.initialize(db_path)

    monkeypatch.setattr(seed_manager, "user_ats_path", lambda: ats_seed)
    monkeypatch.setattr(seed_manager, "user_career_path", lambda: career_seed)
    monkeypatch.setattr(seed_manager, "ensure_user_seeds", lambda: None)
    monkeypatch.setattr(pipeline.paths, "ensure_scan_output_dir", lambda: out_dir)
    monkeypatch.setattr(pipeline.paths, "ensure_user_data_dir", lambda: tmp_path)

    order = []
    job_fields = ["Job Title", "Job URL", "Company Name", "Job Location", "Job Country", "Seed Name", "Source Type"]
    log_fields = ["Seed Name", "Company", "Target Country", "Seed URL", "Status", "Jobs Found", "Error", "Diagnostics"]

    class FakeATS:
        def __init__(self, *, seed_file, output_file, **_kwargs):
            self.seed_file = Path(seed_file)
            self.output = Path(output_file)

        def run(self):
            order.append("ats")
            targets = list(csv.DictReader(self.seed_file.open(encoding="utf-8-sig", newline="")))
            _write_csv(self.output, [], job_fields)
            rows = [dict(
                **{"Seed Name": row["name"], "Company": row["name"],
                   "Target Country": row["target_country"], "Seed URL": row["careers_url"],
                   "Status": "partial", "Jobs Found": "20", "Error": "",
                   "Diagnostics": ("listing incomplete: Workday observed=20; total=586 | "
                                   "JD coverage: observed=20; readable=20; thin=0; empty=0; failed=0; "
                                   "blocked=0; unattempted=0 | HTTP Error 429: Too Many Requests")}
            ) for row in targets]
            _write_csv(self.output.with_name(self.output.stem + "_scan_log.csv"), rows, log_fields)

        def get_captured_jd(self, _url):
            return ""

    class FakeCareer:
        def __init__(self, *, input_csv, output_csv, **_kwargs):
            self.seed_file = Path(input_csv)
            self.output = Path(output_csv)

        def execute_crawler(self):
            order.append("career")
            targets = list(csv.DictReader(self.seed_file.open(encoding="utf-8-sig", newline="")))
            _write_csv(self.output, [], job_fields)
            rows = [dict(
                **{"Seed Name": row["name"], "Company": row["name"],
                   "Target Country": row["target_country"], "Seed URL": row["careers_url"],
                   "Status": "error", "Jobs Found": "0",
                   "Error": "Seed identity conflict: configured careers board belongs to another employer",
                   "Diagnostics": ""}
            ) for row in targets]
            _write_csv(self.output.with_name(self.output.stem + "_scan_log.csv"), rows, log_fields)

        def get_captured_jd(self, _url):
            return ""

    monkeypatch.setattr(pipeline, "ats_module", SimpleNamespace(ATSScanner=FakeATS, progress_cb=None))
    monkeypatch.setattr(pipeline, "career_module", SimpleNamespace(CareerPortalScanner=FakeCareer, progress_cb=None))

    first = pipeline.run_scan(db_path=db_path, method="full")
    assert order == ["ats", "career"]
    first_result = retry_status(db_path, first["run_id"])
    assert first_result["attempted_ats"] == 1 and first_result["attempted_career"] == 1
    assert first_result["remaining"] == 2

    retried = pipeline.run_scan(db_path=db_path, retry_from=first["run_id"])
    assert order == ["ats", "career", "ats", "career"]
    result = retry_status(db_path, retried["run_id"])
    assert result["retry_of"] == first["run_id"]
    assert result["attempted_ats"] == 1 and result["attempted_career"] == 1
    assert result["remaining"] == 2
    details = "\n".join(result["incomplete_lines"])
    assert "[ATS] AtsFixture" in details and "HTTP 429 rate limit" in details
    assert "[CAREER] CareerFixture [Germany]" in details
    assert "Seed/configuration mismatch" in details
