"""IKEA TalentBrew search: reproduce published AJAX criteria without losing scope."""
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin, urlencode, parse_qs
from packtoworkeu.scanning.response_evidence import ListingDiagnostic, visible_text

SEED='https://jobs.ikea.com/en/search-jobs?k=&l=&orgIds=22908'


def matches(seed):
    return seed == SEED


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__();self.modules=[];self.filters=[];self.cards=[];self.card=None
        self.feed(html);self.close()
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('id')=='search-results':self.modules.append(a)
        if a.get('id')=='search-filters':self.filters.append(a)
        if tag=='input' and 'checked' in a:raise ValueError('unexpected checked facet; scope not reproduced')
        if tag=='a' and 'job-list__anchor' in (a.get('class') or '').split():
            if self.card:raise ValueError('nested job anchor')
            self.card=[a,[]]
        elif self.card:self.card[1].append(self.get_starttag_text())
    def handle_data(self,text):
        if self.card:self.card[1].append(text)
    def handle_endtag(self,tag):
        if self.card:
            if tag=='a':self.cards.append(self.card);self.card=None
            else:self.card[1].append('</'+tag+'>')


def read(html):
    p=Page(html)
    if len(p.modules)!=1:raise ValueError('ambiguous search module')
    a=p.modules[0]
    if (a.get('data-organization-ids')!='22908' or a.get('data-keywords') or a.get('data-location')
        or a.get('data-facet-term') or a.get('data-refined-keywords')!='[]'
        or a.get('data-ajax-url')!='/en/search-jobs/results'):
        raise ValueError('published organization/filter scope changed')
    total=int(a['data-total-job-results']);page=int(a['data-current-page']);size=int(a['data-records-per-page']);pages=int(a['data-total-pages'])
    expected_pages = math.ceil(total/size) if total > 0 else 0
    if total!=int(a['data-total-results']) or size!=15 or total < 0 or (total > 0 and pages!=expected_pages):raise ValueError('invalid job count/pages')
    rows=[]
    for card,body in p.cards:
        u=urljoin(SEED,card.get('href',''));url=urlsplit(u);rid=card.get('data-job-id','');body=''.join(body)
        title=re.findall(r'<span\b[^>]*class="job-list__title"[^>]*>(.*?)</span>',body,re.S)
        loc=re.findall(r'<span\b[^>]*class="job-list__location"[^>]*>(.*?)</span>',body,re.S)
        if not rid.isdigit() or url.netloc!='jobs.ikea.com' or url.scheme!='https' or not re.fullmatch(r'/en/job/[^/]+/[^/]+/\d+/'+rid,url.path) or url.query or url.fragment or len(title)!=1:
            raise ValueError('ambiguous job card identity/title')
        rows.append(dict(job_url=u,job_title=visible_text(title[0]),location_hint=', '.join(visible_text(x) for x in loc),posting_location_field=bool(loc),extraction_method='ikea_published_ajax',_id=rid))
    if len({r['_id'] for r in rows})!=len(rows):raise ValueError('duplicate card IDs')
    return p,a,total,page,size,pages,rows


def request_url(p,a,number):
    if len(p.filters)!=1:raise ValueError('missing initial filter module')
    f=p.filters[0]
    if any(f.get('data-'+x) for x in ('filtered-categories','filtered-locations','filtered-custom-facet','filtered-advanced-categories','filtered-advanced-locations','filtered-advanced-custom-facet')):
        raise ValueError('unexpected static facets')
    mapping={'ActiveFacetID':'active-facet-id','RecordsPerPage':'records-per-page','Distance':'distance','Keywords':'keywords','Location':'location','Latitude':'latitude','Longitude':'longitude','ShowRadius':'show-radius','CustomFacetName':'custom-facet-name','FacetTerm':'facet-term','FacetType':'facet-type','SearchResultsModuleName':'search-results-module-name','SortCriteria':'sort-criteria','SortDirection':'sort-direction','SearchType':'search-type','CategoryFacetTerm':'category-facet-term','CategoryFacetType':'category-facet-type','LocationFacetTerm':'location-facet-term','LocationFacetType':'location-facet-type','KeywordType':'keyword-type','LocationType':'location-type','LocationPath':'location-path','OrganizationIds':'organization-ids','PostalCode':'postal-code','ResultsType':'results-type'}
    q={k:a.get('data-'+v,'') for k,v in mapping.items()}
    q.update(CurrentPage=number,IsPagination='True',TotalContentResults='',RadiusUnitType=f.get('data-radius-unit-type',''),SearchFiltersModuleName=f.get('data-search-filters-module-name',''))
    return 'https://jobs.ikea.com'+a['data-ajax-url']+'?'+urlencode(q)


def listing(seed,first,fetch,check):
    rows=[];seen=set();total=None
    try:
        p,a,total,page,size,pages,batch=read(first)
        if total == 0:
            if batch:raise ValueError('cards present on zero-total IKEA listing')
            return [],ListingDiagnostic('verified empty: published IKEA AJAX count is zero',complete=True,needs_dom=False)
        if page!=1:raise ValueError('initial page is not one')
        for n in range(1,pages+1):
            check()
            if n>1:
                raw=fetch(request_url(p,a,n))
                if not raw:
                    note=ListingDiagnostic(f'IKEA listing incomplete: page {n} unavailable; {len(rows)} of {total}',complete=False,needs_dom=getattr(raw,'needs_dom',False));return rows,note
                _,b,t,page,s,ps,batch=read(raw)
                if (t,page,s,ps)!=(total,n,size,pages):raise ValueError('changed count or repeated/skipped page')
                for key,value in a.items():
                    if key.startswith('data-') and key not in ('data-current-page',) and b.get(key)!=value:raise ValueError('search scope/metadata changed')
            if len(batch)!=min(size,total-len(rows)):raise ValueError('short or oversized result page')
            ids={r['_id'] for r in batch}
            if seen & ids:raise ValueError('cross-page duplicate posting')
            rows.extend(batch);seen.update(ids)
        check();head=fetch(seed)
        if not head:raise ValueError('final head recheck unavailable')
        _,_,t,pg,_,_,batch=read(head)
        if t!=total or pg!=1 or [x['_id'] for x in batch]!=[x['_id'] for x in rows[:size]]:raise ValueError('listing changed during traversal')
        return rows,ListingDiagnostic(f'IKEA published AJAX: {total} distinct jobs on {pages} pages; global org 22908 scope preserved',complete=True,needs_dom=False)
    except Exception as exc:
        if type(exc).__name__=='ScanCancelled':raise
        return rows,ListingDiagnostic(f'IKEA listing incomplete: {exc}; {len(rows)} of {total}',complete=False,needs_dom=False)
