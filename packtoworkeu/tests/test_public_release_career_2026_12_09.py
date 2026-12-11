"""Offline Career seed and title-evidence checks; never contacts portals."""
import csv
from pathlib import Path
from urllib.parse import urlsplit
from packtoworkeu.scanning.career.career_scanner import CareerPortalScanner


def test_bundled_career_seed_loads_every_enabled_row_without_url_rewrite():
    path = Path(__file__).resolve().parents[1] / 'data/seeds/company_Career_seed.csv'
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = [r for r in csv.DictReader(stream) if (r.get('name') or '').strip()
                and not r['name'].lstrip().startswith('#')
                and (r.get('enabled') or 'true').strip().lower() not in ('0', 'false', 'no', 'disabled')]
    scanner = CareerPortalScanner(input_csv=str(path), skip_preflight=True)
    targets = scanner.read_seed_file()
    assert len(targets) == len(rows)
    by_name = {target['seed_name']: target for target in targets}
    assert len(by_name) == len(rows)
    for row in rows:
        target = by_name[row['name'].strip()]
        assert target['careers_url'] == row['careers_url'].strip()
        parsed = urlsplit(target['careers_url'])
        assert parsed.scheme in ('http', 'https') and parsed.hostname
        assert target['provider'] == (row.get('provider') or row.get('ats_type') or 'auto').strip().lower()
        assert target['target_country'] == (row.get('target_country') or 'Global').strip()
        assert target['scope_policy'] == (row.get('scope_policy') or 'global').strip().lower()


def test_career_workday_capped_total_traverses_to_terminal(monkeypatch):
    import json
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    scanner = CareerPortalScanner(input_csv='unused', skip_preflight=True)
    offsets = []
    def fetch(url, headers, **kwargs):
        offset = kwargs['post_body']['offset']; offsets.append(offset)
        return json.dumps({'total': 2000, 'jobPostings': [
            {'title': f'Engineer {i}', 'externalPath': f'/job/Engineer_R{i}', 'locationsText': 'Berlin'}
            for i in range(offset, min(2021, offset + 20))]})
    monkeypatch.setattr(scanner, '_http_fetch_with_retry', fetch)
    jobs, note = scanner._fetch_workday_jobs({'careers_url':'https://acme.myworkdayjobs.com/careers', 'board_slug':'acme.myworkdayjobs.com|acme|careers'})
    assert len(jobs) == 2021 and offsets[-2:] == [2020, 2021]
    assert 'listing incomplete' not in note


def test_career_workday_duplicate_or_missing_identity_is_incomplete(monkeypatch):
    import json
    monkeypatch.setenv('PACKTOWORKEU_WORKDAY_DETAILS', '0')
    scanner = CareerPortalScanner(input_csv='unused', skip_preflight=True)
    pages = {0: [{'title':'Engineer', 'externalPath':'/job/A'}, {'title':'Missing', 'externalPath':''}],
             2: [{'title':'Engineer', 'externalPath':'/job/A'}]}
    monkeypatch.setattr(scanner, '_http_fetch_with_retry', lambda url, headers, **kw:
                        json.dumps({'total':3, 'jobPostings':pages.get(kw['post_body']['offset'], [])}))
    jobs, note = scanner._fetch_workday_jobs({'careers_url':'https://acme.myworkdayjobs.com/careers', 'board_slug':'acme.myworkdayjobs.com|acme|careers'})
    assert len(jobs) == 1 and 'listing incomplete' in note
