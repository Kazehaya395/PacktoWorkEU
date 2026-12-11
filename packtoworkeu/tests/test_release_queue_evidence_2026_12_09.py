"""Confirmed detail walls must not disappear behind unrelated error text."""
import csv
import pytest
from packtoworkeu.core.blocked_portals import blocked_portals_from_errors_csv


def rows(tmp_path, error, diagnostics):
    path = tmp_path / 'scan_log.csv'
    with path.open('w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['Seed URL', 'Seed Name', 'Jobs Found', 'Error', 'Diagnostics'])
        w.writeheader()
        w.writerow({'Seed URL': 'https://fixture.example/careers', 'Seed Name': 'Fixture',
                    'Jobs Found': '10', 'Error': error, 'Diagnostics': diagnostics})
    return blocked_portals_from_errors_csv(path, 'ats', include_detail_issues=True)


WALL = 'Cloudflare challenge page served instead of the job detail text at https://fixture.example/job/1'


def test_diagnostic_wall_with_unrelated_error_is_queued_and_visible(tmp_path):
    result = rows(tmp_path, 'listing incomplete: page budget reached',
                  'blocked access: 2 unresolved response(s); ' + WALL)
    assert len(result) == 1 and result[0]['access_scope'] == 'details'
    assert WALL in result[0]['reason'] and 'page budget reached' in result[0]['reason']


@pytest.mark.parametrize('diagnostics', [
    'blocked access: 1 unresolved response(s); ' + WALL,
    'blocked access: 2 unresolved response(s)',
    'blocked access: 2 unresolved response(s); HTTP 429 Too Many Requests',
    'response evidence: Cloudflare challenge page served instead of the job detail text',
])
def test_unconfirmed_or_single_incident_does_not_queue(tmp_path, diagnostics):
    assert not rows(tmp_path, 'listing incomplete: page budget reached', diagnostics)


def test_later_confirmed_summary_is_not_hidden_by_earlier_single_incident(tmp_path):
    result = rows(tmp_path, 'blocked access: 1 unresolved response(s); ' + WALL,
                  'blocked access: 2 unresolved response(s); ' + WALL)
    assert len(result) == 1
    assert '2 unresolved response(s)' in result[0]['reason']


def test_count_and_wall_must_belong_to_same_summary(tmp_path):
    result = rows(tmp_path, 'blocked access: 2 unresolved response(s); HTTP 429',
                  'blocked access: 1 unresolved response(s); ' + WALL)
    assert result == []
