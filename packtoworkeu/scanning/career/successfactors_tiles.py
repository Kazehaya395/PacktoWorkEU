"""Published SuccessFactors tile listings for three exact Italian-group boards.

Read the page's own SearchResults configuration, not guessed query endpoints.
Responsive duplicate anchors are one posting, not three vacancies.
"""
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit
from packtoworkeu.scanning.response_evidence import ListingDiagnostic

HOSTS = {'jobs.barillagroup.com', 'jobs.lavazza.com', 'esselungajob.it'}
VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}


def matches(seed):
    p = urlsplit(seed)
    return (p.scheme == 'https' and p.netloc in HOSTS and not p.fragment and
            ((p.netloc != 'esselungajob.it' and p.path in ('/search', '/search/')) or
             (p.netloc == 'esselungajob.it' and p.path == '/go/Risultati_Ricerca/4414201/')))


class TileList(HTMLParser):
    def __init__(self): super().__init__(); self.lists = []
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'ul' and a.get('id') == 'job-tile-list': self.lists.append(a)


def config(html, seed):
    blocks = re.findall(r'j2w\.SearchResults\.init\(\{(.*?)\}\)', html, re.S)
    if len(blocks) != 1:
        raise ValueError('expected one published SearchResults configuration')
    b = blocks[0]
    def string(key):
        values = re.findall(r'\b' + key + r'\s*:\s*"([^"\\]*)"', b)
        if len(values) != 1: raise ValueError('unsupported published ' + key)
        return unescape(values[0])
    def number(key):
        values = re.findall(r'\b' + key + r'\s*:\s*parseInt\("(\d+)"\)', b)
        if len(values) != 1: raise ValueError('unsupported published ' + key)
        return int(values[0])
    endpoint = string('apiEndpoint'); query = string('searchQuery')
    total = number('jobRecordsFound'); size = number('jobRecordsPerPage')
    if not re.fullmatch(r'tile-search-results(?:/category/\d+)?', endpoint) or not 1 <= size <= 200:
        raise ValueError('unsupported public tile endpoint or page size')
    allowed_endpoint = ('tile-search-results/category/4414201' if urlsplit(seed).netloc == 'esselungajob.it'
                        else 'tile-search-results')
    if endpoint != allowed_endpoint: raise ValueError('tile endpoint changes saved board scope')
    metadata = TileList(); metadata.feed(html); metadata.close()
    if (len(metadata.lists) != 1 or metadata.lists[0].get('data-per-page') != str(size)
            or metadata.lists[0].get('data-record-returned') != str(min(total, size))):
        raise ValueError('tile list/config count mismatch')
    if query and not query.startswith('?'): raise ValueError('invalid published query')
    forwarded = parse_qs(query.lstrip('?'), keep_blank_values=True)
    original = parse_qs(urlsplit(seed).query, keep_blank_values=True)
    if 'startrow' in original or 'startrow' in forwarded:
        raise ValueError('offset seed/config is not an initial listing')
    if any(values != forwarded.get(k) for k, values in original.items()
           if k != 'createNewAlert' and any(values)):
        raise ValueError('published tile query does not preserve seed filters')
    # These observed boards publish an unbranded root-relative tile endpoint.
    return '/' + endpoint + '/', query, total, size


class Tiles(HTMLParser):
    def __init__(self, seed):
        super().__init__(convert_charrefs=True)
        self.seed = seed; self.rows = []; self.row = None; self.li_depth = 0
        self.fields = {}; self.stack = []; self.anchor = None; self.titles = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'li' and 'job-tile' in (a.get('class') or '').split():
            if self.row is not None: raise ValueError('nested job tile')
            u = urljoin(self.seed, a.get('data-url') or '')
            p = urlsplit(u); m = re.fullmatch(r'/job/[^/]+/(\d+)/?', p.path)
            index = a.get('data-row-index') or ''
            if (p.scheme != 'https' or p.netloc != urlsplit(self.seed).netloc or not m
                    or p.query or p.fragment or not index.isdigit()
                    or 'job-id-' + m[1] not in (a.get('class') or '').split()):
                raise ValueError('invalid tile posting identity/index')
            self.row = {'job_url': u, 'index': int(index)}
            self.li_depth = 0; self.fields = {}; self.stack = []; self.titles = set()
        if self.row is None: return
        if tag == 'li': self.li_depth += 1
        field = self.stack[-1][1] if self.stack else ''
        match = re.fullmatch(r'job-\d+-desktop-section-(city|country|location|customfield4)-value', a.get('id') or '')
        if match: field = match[1]
        if tag not in VOID: self.stack.append((tag, field))
        if tag == 'a' and 'jobTitle-link' in (a.get('class') or '').split():
            if urljoin(self.seed, a.get('href') or '') != self.row['job_url']:
                raise ValueError('tile title URL differs from posting identity')
            self.anchor = []

    def handle_data(self, text):
        if self.row is None: return
        if self.anchor is not None: self.anchor.append(text)
        if self.stack and self.stack[-1][1]:
            self.fields.setdefault(self.stack[-1][1], []).append(text)

    def handle_endtag(self, tag):
        if self.row is None: return
        if tag == 'a' and self.anchor is not None:
            self.titles.add(' '.join(''.join(self.anchor).split())); self.anchor = None
        for n in range(len(self.stack)-1, -1, -1):
            if self.stack[n][0] == tag:
                self.stack = self.stack[:n]; break
        if tag != 'li': return
        self.li_depth -= 1
        if self.li_depth: return
        if len(self.titles) != 1 or not next(iter(self.titles)):
            raise ValueError('missing or inconsistent responsive tile titles')
        fields = {k: ' '.join(''.join(v).split()) for k, v in self.fields.items()}
        # customfield4 is explicitly the published Country field on Barilla only.
        country = fields.get('country') or (fields.get('customfield4') if urlsplit(self.seed).netloc == 'jobs.barillagroup.com' else '') or ''
        place = fields.get('location') or ', '.join(dict.fromkeys(filter(None, (fields.get('city'), country))))
        self.row.update(job_title=next(iter(self.titles)), location_hint=place,
                        posting_location_field=bool(place), extraction_method='successfactors_published_tiles')
        if re.fullmatch(r'[A-Z]{2}', country): self.row['posting_country_code'] = country
        self.rows.append(self.row); self.row = None; self.stack = []


def page(html, seed):
    p = Tiles(seed); p.feed(html); p.close()
    if p.row is not None: raise ValueError('unclosed tile')
    return p.rows


def listing(seed, first, fetch, check, cap=250):
    records = {}; total = None; pages = 0
    def partial(reason, needs_dom=True):
        return list(records.values()), ListingDiagnostic(
            f'listing incomplete: SuccessFactors tiles: {reason}; {len(records)} distinct postings of {total}',
            needs_dom=needs_dom, complete=False, expected_total=total)
    try:
        endpoint, query, total, size = config(first, seed)
        html = first; expected = 1; head = None
        for _ in range(cap):
            check(); batch = page(html, seed); pages += 1
            if len(batch) != min(size, max(0, total-expected+1)):
                return partial('published page size/count mismatch')
            if [r['index'] for r in batch] != list(range(expected, expected+len(batch))):
                return partial('nonconsecutive published row indexes')
            urls = [r['job_url'] for r in batch]
            if len(set(urls)) != len(urls) or records.keys() & set(urls):
                return partial('repeated posting URLs')
            if head is None: head = urls
            for r in batch:
                r = dict(r); r.pop('index'); records[r['job_url']] = r
            if len(records) == total:
                if pages > 1:
                    check(); final = fetch(seed)
                    if not final: return partial('final census recheck unavailable')
                    if config(final, seed) != (endpoint, query, total, size) or [r['job_url'] for r in page(final, seed)] != head:
                        return partial('published census/head changed during traversal')
                note = (f'SuccessFactors tiles: {total} distinct postings reconciled on {pages} page(s)'
                        if total else 'verified empty: published SuccessFactors tiles count is zero')
                return list(records.values()), ListingDiagnostic(note, complete=True, expected_total=total)
            if not batch: return partial('empty intermediate page')
            expected += len(batch)
            check()
            # This is the exact URL construction in the page's published widget.
            _base_q = urljoin(seed, endpoint) + query
            _sep = '&' if '?' in _base_q else '?'
            html = fetch(_base_q + _sep + 'startrow=' + str(expected-1))
            if not html:
                return partial(f'next tile fragment unavailable at offset {expected-1}: ' + getattr(html,'fetch_error','no response'),
                               not bool(getattr(html,'fetch_error','') and not getattr(html,'block_reason','')))
        return partial('page cap reached')
    except ValueError as exc:
        return partial(str(exc))
