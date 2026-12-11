"""Sort-navigation evidence must not inflate static posting census."""
import pytest
from packtoworkeu.scanning.career import career_scanner as cs


def test_same_listing_sort_controls_only():
    base = 'https://englishjobsearch.at/jobs/Analyst?country=AT'
    assert cs._static_sort_control(base + '&sort=date', base)
    assert cs._static_sort_control('https://englishjobsearch.at/jobs/Analyst?sort=date',
                                   'https://englishjobsearch.at/jobs/Analyst')
    # Posting identifiers, fragments, different filter states and origins are
    # never removed by the sorting heuristic.
    for candidate in (base+'&sort=date&jobid=123', base+'&sort=date&id=123',
                      base+'&sort=date&pid=123', base+'&sort=date#job=123',
                      'https://englishjobsearch.at/jobs/Analyst?country=DE&sort=date',
                      'https://other.example/jobs/Analyst?country=AT&sort=date',
                      'https://englishjobsearch.at/jobs/Engineer?country=AT&sort=date'):
        assert not cs._static_sort_control(candidate, base)


@pytest.mark.parametrize('total, expected_complete', [(2, True), (3, False)])
def test_sort_control_not_counted_or_used_for_census(monkeypatch, total, expected_complete):
    base = 'https://englishjobsearch.at/jobs/Analyst'
    html = f'''<html><body><p>{total} jobs found</p>
      <a href="?sort=date">newest</a>
      <a href="?jobid=123&amp;sort=date">Backend Engineer</a>
      <a href="/clickout/456">Business Analyst</a>
    </body></html>'''
    class Response:
        headers = {'Content-Type':'text/html; charset=utf-8'}
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, *args): return html.encode()
        def geturl(self): return base
    monkeypatch.setattr(cs.urllib.request, 'urlopen', lambda *a, **k: Response())
    jobs, diagnostic = cs.fetch_static_jobs(base, min_jobs=1,
        url_validator=lambda u: True, title_validator=lambda title, url: True)
    assert [r['job_title'] for r in jobs] == ['Backend Engineer', 'Business Analyst']
    assert '?jobid=123&sort=date' in jobs[0]['job_url']
    assert 'newest' not in [r['job_title'] for r in jobs]
    assert 'static HTML: 2' in str(diagnostic)
    assert diagnostic.complete is expected_complete
