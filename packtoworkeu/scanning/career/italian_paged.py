"""Exact public HTML pagination for Ferrero and UniCredit; no guessed pages."""
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit
from packtoworkeu.scanning.response_evidence import ListingDiagnostic, visible_text

FERRERO = 'www.ferrerocareers.com'
UNICREDIT = 'careers.unicredit.eu'
TIM = 'timretailrecruiting.gruppotim.it'


def matches(seed):
    p = urlsplit(seed)
    return (p.scheme == 'https' and not p.query and not p.fragment and
            ((p.netloc == FERRERO and p.path == '/int/en/jobs') or
             (p.netloc in (UNICREDIT, TIM) and p.path == '/')))


class Card(HTMLParser):
    def __init__(self, seed):
        super().__init__(); self.seed = seed; self.stack = []; self.title = []
        self.location = []; self.ids = []; self.links = set()
    def handle_starttag(self, tag, attrs):
        a = dict(attrs); classes = (a.get('class') or '').split()
        flags = self.stack[-1][1:] if self.stack else (False, False, False)
        heading, location, ident = flags
        heading = heading or tag == ('h5' if urlsplit(self.seed).netloc == TIM else 'h3')
        location = location or 'location' in classes or 'job-info-icon_world' in classes or 'flaticon-location-pin' in classes
        ident = ident or 'field--name-field-id' in classes
        if tag not in ('meta','link','br','hr','img','input','source','wbr'):
            self.stack.append((tag, heading, location, ident))
        if tag == 'a' and ('bookmark' in (a.get('rel') or '').split() or heading or urlsplit(self.seed).netloc == TIM):
            u = urljoin(self.seed, a.get('href') or ''); p = urlsplit(u)
            if (p.scheme == 'https' and p.netloc == TIM and p.path == '/jobs/job-details' and not p.fragment
                    and re.fullmatch(r'JobID=\d+',p.query)):
                self.links.add(u)
            if p.scheme == 'https' and p.netloc == urlsplit(self.seed).netloc and not p.query and not p.fragment:
                if p.netloc == FERRERO and re.fullmatch(r'/int/en/jobs/[^/]+/?',p.path): self.links.add(u)
                if p.netloc == UNICREDIT and re.fullmatch(r'/en_GB/jobsuche/JobDetail/(?:[^/]+/)?\d+/?',p.path): self.links.add(u)
    def handle_data(self, text):
        if not self.stack: return
        _, heading, location, ident = self.stack[-1]
        if heading: self.title.append(text)
        if location: self.location.append(text)
        if ident: self.ids.append(text)
    def handle_endtag(self, tag):
        for n in range(len(self.stack)-1,-1,-1):
            if self.stack[n][0] == tag:
                self.stack = self.stack[:n]; break


class Links(HTMLParser):
    def __init__(self): super().__init__(); self.links = []
    def handle_starttag(self,tag,attrs):
        a = dict(attrs)
        if tag == 'a' and ('next' in (a.get('rel') or '').split() or 'paginationLink' in (a.get('class') or '').split()):
            self.links.append(a.get('href') or '')


def read_page(html, seed):
    host = urlsplit(seed).netloc
    if host == FERRERO:
        counts = re.findall(r'<div\b[^>]*class=["\'][^"\']*\bview-summary\b[^"\']*["\'][^>]*>(.*?)</div>',html,re.S|re.I)
        values = [re.fullmatch(r'\s*(\d+)\s+Job positions\s*', visible_text(c),re.I) for c in counts]
        if len(values) != 1 or not values[0]: raise ValueError('missing Ferrero published count')
        total = int(values[0][1]); rg = None
        blocks = re.findall(r'<article\b[^>]*class=["\'][^"\']*\bnode--type-job--view-mode-teaser\b[^"\']*["\'][^>]*>(.*?)</article>',html,re.I|re.S)
    else:
        legends = re.findall(r'<div\b[^>]*class=["\']list-controls__text__legend["\'][^>]*>(.*?)</div>',html,re.S|re.I)
        ranges = [re.fullmatch(r'\s*(\d+)\s*-\s*(\d+)\s+of\s+(\d+)\s+results\s*',visible_text(c),re.I) for c in legends]
        if not ranges or any(not r for r in ranges): raise ValueError('missing UniCredit published range')
        triples = {tuple(map(int,r.groups())) for r in ranges}
        if len(triples) != 1: raise ValueError('inconsistent UniCredit ranges')
        rg = triples.pop(); total = rg[2]
        blocks = re.findall(r'<article\b[^>]*class=["\'][^"\']*\barticle--result\b[^"\']*["\'][^>]*>(.*?)</article>',html,re.I|re.S)
    rows = []
    for block in blocks:
        p = Card(seed); p.feed(block); p.close()
        title = ' '.join(''.join(p.title).split()); loc = ' '.join(''.join(p.location).split())
        if len(p.links) != 1 or not title: raise ValueError('ambiguous posting card title/URL')
        rid = ''.join(p.ids).strip() if host == FERRERO else re.search(r'/(\d+)/?$',urlsplit(next(iter(p.links))).path)[1]
        if not rid.isdigit(): raise ValueError('posting card has no requisition identity')
        rows.append(dict(job_url=next(iter(p.links)),job_title=title,location_hint=loc,
                         posting_location_field=bool(loc),extraction_method='italian_published_pagination',_id=rid))
    links = Links(); links.feed(html); links.close()
    return total, rg, rows, links.links


def listing(seed, first, fetch, check, cap=250):
    if urlsplit(seed).netloc == TIM: return tim_listing(seed, first, fetch, check, cap)
    records = {}; ids = set(); total = None; expected = 1; number = 0; size = None; html = first
    def partial(reason, needs_dom=True):
        return list(records.values()), ListingDiagnostic(
            f'listing incomplete: public Italian pagination: {reason}; {len(records)} of {total}',
            needs_dom=needs_dom,complete=False,expected_total=total)
    try:
        for page_number in range(cap):
            check(); count, rg, rows, links = read_page(html,seed)
            if total is not None and total != count: return partial('published total changed')
            total = count
            if size is None: size = len(rows)
            if len(rows) != min(size, max(0,total-expected+1)) or (not rows and total):
                return partial('page size/count mismatch')
            if rg and rg != (expected,expected+len(rows)-1,total): return partial('range does not match cursor/cards')
            urls = [r['job_url'] for r in rows]; batch_ids = [r['_id'] for r in rows]
            if len(set(urls)) != len(rows) or len(set(batch_ids)) != len(rows) or records.keys() & set(urls) or ids & set(batch_ids):
                return partial('repeated posting identity')
            for r in rows:
                ids.add(r.pop('_id')); records[r['job_url']] = r
            if len(records) == total:
                if total == 0: return partial('zero count requires a separately verified empty state')
                return list(records.values()), ListingDiagnostic(
                    f'Published HTML: {total} distinct postings reconciled on {page_number+1} pages',
                    complete=True,expected_total=total)
            expected += len(rows); number += 1
            next_url = None
            for link in links:
                u = urljoin(seed,unescape(link)); p = urlsplit(u); q = parse_qs(p.query)
                if p.scheme != 'https' or p.netloc != urlsplit(seed).netloc or p.fragment: continue
                if p.netloc == FERRERO and p.path == '/int/en/jobs' and q == {'page':[str(number)]}: next_url = u; break
                if p.netloc == UNICREDIT and p.path == '/en_GB/jobsuche/SearchJobs/' and q == {'jobRecordsPerPage':[str(size)],'jobOffset':[str(expected-1)]}: next_url = u; break
            if not next_url: return partial('no observed consecutive next-page link')
            check(); html = fetch(next_url)
            if not html:
                reason = getattr(html,'fetch_error','next page unavailable')
                return partial(reason, not bool(getattr(html,'fetch_error','') and not getattr(html,'block_reason','')))
        return partial('page cap reached')
    except ValueError as exc:
        return partial(str(exc))


def tim_page(html, seed):
    tables = re.findall(r'<table\b[^>]*class=["\']pager["\'][^>]*>(.*?)</table>',html,re.I|re.S)
    if len(tables) != 1: raise ValueError('missing TIM pager')
    current = re.findall(r'<span\b[^>]*class=["\']GRID_PAGER_BUTTON["\'][^>]*>\s*(\d+)\s*</span>',tables[0])
    if len(current) != 1: raise ValueError('ambiguous TIM current page')
    number = int(current[0]); rows = []
    blocks = re.split(r'<div\b[^>]*class=["\']row align-items-center pubblicazione-panel["\'][^>]*>',html)[1:]
    for block in blocks:
        block = block.split('<table class="pager">',1)[0]
        c = Card(seed); c.feed(block); c.close()
        title = ' '.join(''.join(c.title).split())
        if title.casefold() == 'candidatura spontanea' and not c.links: continue
        if len(c.links) != 1 or not title: raise ValueError('ambiguous TIM posting panel')
        u = next(iter(c.links)); rid = parse_qs(urlsplit(u).query)['JobID'][0]
        loc_hint = ' '.join(''.join(c.location).split())
        rows.append(dict(job_url=u,job_title=title,location_hint=loc_hint,
                         posting_location_field=bool(loc_hint),extraction_method='tim_public_pager',_id=rid))
    class Pager(HTMLParser):
        def __init__(self): super().__init__(); self.next = []; self.disabled = False; self.capture = None
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag in ('a','span'):
                self.capture=(tag,a,[])
        def handle_data(self,text):
            if self.capture: self.capture[2].append(text)
        def handle_endtag(self,tag):
            if self.capture and tag == self.capture[0]:
                _,a,text=self.capture
                if ''.join(text).strip() == 'Successiva':
                    if tag == 'span' and a.get('aria-disabled') == 'true': self.disabled=True
                    if tag == 'a': self.next.append(urljoin(seed,a.get('href') or ''))
                self.capture=None
    pager=Pager();pager.feed(tables[0]);pager.close()
    if len(pager.next)>1 or (pager.next and pager.disabled): raise ValueError('ambiguous TIM next state')
    return number,rows,pager.next[0] if pager.next else None,pager.disabled


def tim_listing(seed,first,fetch,check,cap):
    records={}; ids=set(); html=first; head=None
    def partial(reason):
        return list(records.values()),ListingDiagnostic('listing incomplete: TIM public pager: '+reason,
                                                       needs_dom=True,complete=False)
    try:
        for number in range(1,cap+1):
            check();current,rows,nxt,terminal=tim_page(html,seed)
            if current != number or not rows: return partial('wrong page number or empty unverified page')
            if head is None: head=[r['job_url'] for r in rows]
            batch=[r['_id'] for r in rows]
            if len(set(batch)) != len(rows) or ids.intersection(batch): return partial('repeated posting IDs')
            for r in rows: ids.add(r.pop('_id'));records[r['job_url']]=r
            if terminal:
                check();recheck=tim_page(fetch(seed),seed)
                if recheck[0] != 1 or [r['job_url'] for r in recheck[1]] != head: return partial('head changed on final recheck')
                return list(records.values()),ListingDiagnostic(
                    f'TIM public pager: {len(records)} distinct postings on {number} pages; disabled next control verified',
                    complete=True,expected_total=len(records))
            if not nxt: return partial('no observed next link or disabled terminal control')
            u=urlsplit(nxt);q=parse_qs(u.query)
            if (u.scheme!='https' or u.netloc!=TIM or u.path!='/' or u.fragment
                    or q!={'ctl66':[str(number+1)],'StartupViewID':['TableView'],'RunDefaultAction':['true'],'PagerAnnunci':[str(number+1)]}):
                return partial('next link changes scope or skips a page')
            check();html=fetch(nxt)
            if not html:return partial('next page unavailable')
        return partial('page cap reached')
    except ValueError as exc:return partial(str(exc))


def unicredit_id(url):
    p=urlsplit(url)
    m=re.fullmatch(r'/en_GB/jobsuche/JobDetail/(?:[^/]+/)?(\d+)/?',p.path)
    return m[1] if p.scheme=='https' and p.netloc==UNICREDIT and not p.query and not p.fragment and m else None


def unicredit_detail(url, final, html):
    """All primary posting sections, not the short JSON-LD summary or related ads."""
    rid=unicredit_id(url)
    if not rid or unicredit_id(final)!=rid:return None
    class Meta(HTMLParser):
        def __init__(self):super().__init__();self.urls=[]
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag=='meta' and a.get('property')=='og:url':self.urls.append(a.get('content') or '')
    meta=Meta();meta.feed(html);meta.close()
    if len(meta.urls)!=1 or unicredit_id(meta.urls[0])!=rid:return None
    sections=re.findall(r'<article\b[^>]*class=["\'][^"\']*\barticle--details\b[^"\']*["\'][^>]*>(.*?)</article>',html,re.I|re.S)
    if len(sections)<2:return None
    pairs=re.findall(r'<div\b[^>]*class=["\']article__content__view__field__label["\'][^>]*>(.*?)</div>\s*<div\b[^>]*class=["\']article__content__view__field__value["\'][^>]*>(.*?)</div>',sections[0],re.I|re.S)
    fields={}
    for k,v in pairs:
        key=visible_text(k).casefold();value=visible_text(v)
        if key in fields and fields[key]!=value:return None
        fields[key]=value
    if fields.get('job id')!=rid:return None
    from packtoworkeu.scanning.jd_support import normalize_jd_text
    desc='\n\n'.join(normalize_jd_text(section) for section in sections).strip()
    if not 200<=len(desc)<=32000:return None
    location=', '.join(dict.fromkeys(filter(None,(fields.get('city'),fields.get('country')))))
    return desc,location,fields.get('company','')


ANGELINI_SEED='https://careers.angelinipharma.com/search/?createNewAlert=false&q=&optionsFacetsDD_customfield2='


def angelini_empty(seed,html):
    """Only the saved empty search and publisher's explicit no-results state."""
    if seed!=ANGELINI_SEED:return None
    labels=re.findall(r'<div\b[^>]*id="noresults"[^>]*>\s*<div\b[^>]*id="attention"[^>]*>(.*?)</div>',html,re.S|re.I)
    message=visible_text(labels[0]) if len(labels)==1 else ''
    if (re.fullmatch(r'There are currently no open positions matching "\s*"\.',message)
        and not re.search(r'jobTitle-link|class=["\'][^"\']*\bjob-tile\b|href=["\'][^"\']*/job/',html,re.I)):
        return [],ListingDiagnostic('Angelini exact saved search: explicit publisher no-results state; navigation links excluded',complete=True,expected_total=0,needs_dom=False)
    return None
