"""Safe static pagination and honest incomplete results."""
import pytest
from urllib.request import Request
from packtoworkeu.scanning.career import career_scanner as cs

@pytest.mark.parametrize('href', ['http://127.0.0.1:8000/private', 'https://other.test/jobs?page=2',
                                  'https://name@example.test/jobs?page=2', 'http://example.test/jobs?page=2'])
def test_untrusted_next_link_is_not_followed(href):
    reasons = []
    assert not cs._static_next_page_url(f'<a rel="next" href="{href}">Next</a>',
                                        'https://example.test/jobs', reasons.append)
    assert reasons


def test_same_origin_paging_still_works():
    assert cs._static_next_page_url('<a rel="next" href="?page=2">Next</a>',
                                    'https://example.test/jobs') == 'https://example.test/jobs?page=2'


def test_redirect_to_other_origin_rejected_before_request():
    handler = cs._StaticSameOriginRedirect()
    with pytest.raises(ValueError, match='cross-origin'):
        handler.redirect_request(Request('https://example.test/jobs?page=2'), None, 302,
                                 'Found', {}, 'http://127.0.0.1/private')


def test_unknown_numeric_route_is_reported():
    reasons = []
    assert not cs._static_next_page_url('<a href="/werknemers/jobs/page-2/">2</a>',
                                        'https://example.test/nl/jobs/', reasons.append)
    assert reasons == ['unverified static pagination path']


def test_rejected_pagination_retains_jobs_as_partial(monkeypatch):
    body = ('<a href="/jobs/engineer">Engineer</a>'
            '<a rel="next" href="http://127.0.0.1/private">Next</a>')
    class Resp:
        headers = {'Content-Type': 'text/html'}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, *_args): return body.encode()
    monkeypatch.setattr(cs.urllib.request, 'urlopen', lambda *a, **k: Resp())
    monkeypatch.setattr(cs, '_static_fetch_html', lambda *a: pytest.fail('unsafe URL fetched'))
    jobs, diag = cs.fetch_static_jobs('https://example.test/jobs', min_jobs=1,
                                      url_validator=lambda u: True,
                                      title_validator=lambda *args: True)
    assert len(jobs) == 1
    assert diag.complete is False
    assert 'cross-origin static pagination' in diag
