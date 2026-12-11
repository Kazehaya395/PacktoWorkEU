"""Run-local JD/country enrichment in the explicitly opened Assisted session.

API first, at most one reused detail tab in the SAME browser context. Active
walls are never job prose; clearance is explicit/human, not an automated bypass.
Shared request/time/browser budgets, bounded caches/text, no startup or geocoder.
"""
from __future__ import annotations
from collections import Counter,OrderedDict
from dataclasses import dataclass
from html.parser import HTMLParser
import json,re,time,hashlib,unicodedata
from datetime import datetime,timezone
from urllib.parse import urljoin,urlsplit
from packtoworkeu.i18n import _
from packtoworkeu.scanning.common import recommended_workers
from packtoworkeu.core.job_identity import posting_identity,posting_candidate,administrative_action
from packtoworkeu.core.country_details import structured_job_country
from packtoworkeu.scanning.jd_support import normalize_jd_text
from packtoworkeu.scanning.response_evidence import challenge_reason,response_metadata,listing_block_message
from packtoworkeu.core.browser_evidence import inspect_page,public_snapshot,redact_url,redact_text,watch_page_responses

FLOW_REVISION='20261109-skip-walled-origin-v6'
MAX_JD_CHARS=60000


@dataclass
class DetailResult:
    text:str=''
    country:str=''
    country_source:str=''
    location:str=''
    hiring_org:str=''
    status:str='empty'
    method:str=''
    reason:str=''
    http_status:int=0
    title:str=''
    transport:str=''
    truncated:bool=False
    reused:bool=False
    captured_at:str=''
    requested_url:str=''
    final_url:str=''
    phase:str=''
    error:str=''
    http_reason:str=''
    http_title:str=''
    http_code:int=0
    http_final_url:str=''
    http_phase:str=''
    http_error:str=''
    browser_evidence:dict|None=None


_BODY_NOISE_RE = re.compile(r'(?is)<(script|style|svg|noscript)\b[^>]*>.*?</\1>')
_BODY_SKIP_RE = re.compile(r'(?i)cookie|consent|breadcrumb|related[-_ ]|recommend')
_BODY_SPECIFIC_RE = re.compile(r'(?i)job[-_ ]?description|job[-_ ]?details?|vacancy[-_ ]?description|posting[-_ ]?content|jobPostingDescription')
_SPECIFIC_HTML_HINT_RE = re.compile(r'(?i)itemprop\s*=\s*["\']description["\']|job[-_ ]?description|job[-_ ]?details?|vacancy[-_ ]?description|posting[-_ ]?content|jobPostingDescription')
_SPECIFIC_OPEN_RE = re.compile(
    r'''(?is)<([a-z][a-z0-9:-]*)\b[^>]*?(?:itemprop\s*=\s*["']description["']|\b(?:id|class|data-automation-id)\s*=\s*["'][^"']*(?:job[-_ ]?description|job[-_ ]?details?|vacancy[-_ ]?description|posting[-_ ]?content|jobPostingDescription)[^"']*["'])[^>]*>'''
)
_VOID_TAGS = frozenset(('br','hr','img','input','meta','link','source','wbr','area','base','embed','col','param','track'))
_SKIP_TAGS = frozenset(('script','style','noscript','nav','footer','header','aside','form'))
_BLOCK_TAGS = frozenset(('br','p','div','li','h1','h2','h3','section','article'))
_LABEL_ATTRS = frozenset(('id','class','data-automation-id'))


def _strip_body_noise(html):
    return _BODY_NOISE_RE.sub(' ', html) if html else ''


def _extract_specific_html_fragments(stripped):
    """Slice only semantic description subtrees so huge pages avoid full HTMLParser walks."""
    if not stripped:
        return ''
    out = []
    pos = 0
    for _ in range(12):
        hint = _SPECIFIC_HTML_HINT_RE.search(stripped, pos)
        if not hint:
            break
        lt = stripped.rfind('<', pos, hint.start())
        if lt < 0:
            pos = hint.end()
            continue
        gt = stripped.find('>', hint.end())
        if gt < 0:
            break
        open_tag = stripped[lt:gt + 1]
        m = _SPECIFIC_OPEN_RE.match(open_tag)
        if not m:
            pos = gt + 1
            continue
        tag = m.group(1).lower()
        if tag in _VOID_TAGS:
            pos = gt + 1
            continue
        depth = 1
        scan = re.compile(rf'(?is)<(/?){re.escape(tag)}\b[^>]*>')
        end = len(stripped)
        for t in scan.finditer(stripped, gt + 1):
            depth += -1 if t.group(1) else 1
            if depth == 0:
                end = t.end()
                break
        out.append(stripped[lt:end])
        pos = end
    return '\n'.join(out)


class _Body(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack=[];self.body=[];self.main=[];self.specific=[];self.h1=[]
        self._skip_depth=0
    def handle_starttag(self,tag,attrs):
        if self._skip_depth:
            if tag not in _VOID_TAGS:
                self.stack.append((tag,True,False,False,False))
                self._skip_depth+=1
            return
        if self.stack:
            _,skip,main,specific,heading=self.stack[-1]
        else:
            skip=main=specific=heading=False
        if tag in _SKIP_TAGS:
            skip=True
        elif attrs:
            label_parts=None
            for k,v in attrs:
                if not v:continue
                if k=='itemprop' and v=='description':
                    specific=True
                elif k in _LABEL_ATTRS:
                    if label_parts is None:label_parts=[v]
                    else:label_parts.append(v)
            if label_parts:
                label=' '.join(label_parts) if len(label_parts)>1 else label_parts[0]
                if _BODY_SKIP_RE.search(label):
                    skip=True
                elif not specific and _BODY_SPECIFIC_RE.search(label):
                    specific=True
        if not skip:
            if tag in ('main','article'):main=True
            if tag=='h1':heading=True
            if tag in _BLOCK_TAGS:
                self.body.append('\n')
                if main:self.main.append('\n')
                if specific:self.specific.append('\n')
        if tag not in _VOID_TAGS:
            self.stack.append((tag,skip,main,specific,heading))
            if skip:self._skip_depth=1
    def handle_endtag(self,tag):
        stack=self.stack
        for n in range(len(stack)-1,-1,-1):
            if stack[n][0]==tag:
                del stack[n:]
                self._skip_depth=1 if (stack and stack[-1][1]) else 0
                break
    def handle_data(self,value):
        if self._skip_depth:return
        if self.stack:
            _,skip,main,specific,heading=self.stack[-1]
            if skip:return
            self.body.append(value)
            if main:self.main.append(value)
            if specific:self.specific.append(value)
            if heading:self.h1.append(value)
        else:
            self.body.append(value)


def _nodes(value):
    if isinstance(value,list):
        for child in value[:64]:yield from _nodes(child)
    elif isinstance(value,dict):
        if value.get('@graph'):yield from _nodes(value['@graph'])
        kind=value.get('@type')
        if kind=='JobPosting'or isinstance(kind,list)and'JobPosting'in kind:yield value


def _page_content_stable(page):
    """Read current DOM content, absorbing a transient navigation race.

    Playwright can raise ``Unable to retrieve content because the page is
    navigating and changing the content`` just after ``goto``.  That is not a
    bot wall and must not start a 180-second human-verification wait.
    """
    last=None
    for attempt in range(4):
        try:
            return page.content()or''
        except Exception as exc:
            last=exc
            if 'Unable to retrieve content because the page is navigating' not in str(exc):
                raise
            if attempt<3:time.sleep(.1*(attempt+1))
    raise last


def parse_detail(text,url,final_url,scanner,title='',browser_evidence=None):
    """Select the primary JobPosting, never recommended jobs/employer prose."""
    result=DetailResult(title=title)
    if browser_evidence and browser_evidence.get('listing_ready')and not browser_evidence.get('detail_ready'):
        result.status='empty';result.reason='current rendered document is a listing, not the requested primary JD';return result
    nodes=[]
    for payload in re.findall(r'''(?is)<script\b[^>]*type=["']application/ld\+json(?:\s*;[^"']*)?["'][^>]*>(.*?)</script>''',text):
        try:nodes.extend(_nodes(json.loads(payload)))
        except (ValueError,TypeError):pass
    data=None
    if text.lstrip().startswith(('{','[')):
        try:data=json.loads(text);nodes.extend(_nodes(data))
        except (ValueError,TypeError):pass
    candidates=[]
    for node in nodes:
        target=node.get('url')or node.get('@id')or''
        if isinstance(target,str)and target:
            absolute=urljoin(final_url or url,target)
            if posting_identity(absolute)in {posting_identity(url),posting_identity(final_url)}:candidates.append(node)
    primary=candidates[0]if len(candidates)==1 else nodes[0]if len(nodes)==1 else None
    if len(nodes)==1 and not candidates:
        address=nodes[0].get('url')or nodes[0].get('@id')or''
        if isinstance(address,str)and(address.startswith(('http://','https://','/'))):
            result.status='empty';result.reason='JobPosting belongs to a different posting; primary identity unproven';return result
    from packtoworkeu.core.job_metadata import structured_job_locations, title_job_location
    observed=(browser_evidence or {}).get('job_locations') or []
    if isinstance(observed,list):
        result.location=' | '.join(dict.fromkeys(str(x).strip() for x in observed[:32] if isinstance(x,str) and x.strip()))
    if not result.location:
        result.location=title_job_location(title,getattr(scanner,'_ISO3_TO_COUNTRY',{}))
    description=''
    if primary is not None:
        description=primary.get('description')or''
        if isinstance(description,dict):description=description.get('text')or''
        if isinstance(description,list):description=' '.join(str(x)for x in description)
        result.country=structured_job_country(json.dumps(primary),getattr(scanner,'_ISO3_TO_COUNTRY',{}))
        ho=primary.get('hiringOrganization')
        if isinstance(ho,dict):
            result.hiring_org=str(ho.get('name') or '').strip()[:120]
        elif isinstance(ho,str):
            result.hiring_org=ho.strip()[:120]
        structured_locations=structured_job_locations(primary)
        structured_location=' | '.join(structured_locations)
        # A country-only schema value must not erase this same posting's
        # explicit city+country title. Conflicting countries still favor schema.
        from packtoworkeu.core.location_country import country_from_location
        same_country=bool(result.country and country_from_location(result.location)==result.country)
        if structured_location and not (result.location and same_country and
                len(structured_locations)==1 and ',' not in structured_location):
            result.location=structured_location
        if result.country:result.country_source='structured_job_country'
        result.method='jobposting_jsonld'
    elif isinstance(data,dict):
        info=data.get('jobPostingInfo')
        if isinstance(info,dict):
            description=info.get('jobDescription')or info.get('description')or''
            result.location=str(info.get('location')or'')
            result.method='provider_job_description'
    if result.location and not result.country:
        from packtoworkeu.core.location_country import country_from_location
        result.country=country_from_location(result.location) or ''
        if result.country:result.country_source='observed_detail_location'
    description=normalize_jd_text(str(description))
    if browser_evidence and browser_evidence.get('detail_ready') and not (len(nodes)>1 and primary is None):
        rendered=normalize_jd_text(str(browser_evidence.get('primary_text')or''))
        if len(rendered)>=200:
            result.text=rendered[:MAX_JD_CHARS];result.truncated=bool(browser_evidence.get('primary_truncated'))or len(rendered)>MAX_JD_CHARS
            result.method='rendered_visible_primary'+(' + jobposting_jsonld'if primary is not None else'')
            result.status='truncated'if result.truncated else'readable';return result
    if len(description)>=200:
        # Some sites publish a short JSON-LD preview (<1200 chars) but expose
        # a longer primary description container. Skip the extra DOM scan once
        # JSON-LD already supplies a full job description.
        if len(description)<1200 and (len(description)<400 or _SPECIFIC_HTML_HINT_RE.search(text)):
            stripped=_strip_body_noise(text)
            fragments=_extract_specific_html_fragments(stripped)
            if fragments:
                body_candidate=_Body()
                try:body_candidate.feed(fragments)
                except Exception:pass
                specific=normalize_jd_text(' '.join(body_candidate.specific))
                if len(specific)>len(description):
                    description=specific;result.method+=' + description_container'
        result.text=description[:MAX_JD_CHARS];result.truncated=len(description)>MAX_JD_CHARS
        result.status='truncated'if result.truncated else'readable';return result
    if len(nodes)>1 and primary is None:
        result.status='empty';result.reason='multiple unmatched JobPosting objects; primary JD unproven';return result
    if final_url and administrative_action(final_url):
        result.status='empty';result.reason='detail redirected to administrative action';return result
    stripped_body=_strip_body_noise(text)
    if not _SPECIFIC_HTML_HINT_RE.search(stripped_body) and not re.search(r'(?i)<h1\b', stripped_body):
        result.text=description[:MAX_JD_CHARS]
        result.status='thin'if result.text else'empty';result.reason='no substantial primary JD text'
        return result
    body=_Body()
    try:body.feed(stripped_body)
    except Exception:pass
    heading=normalize_jd_text(' '.join(body.h1))
    hrefs=set(re.findall(r'''(?i)href\s*=\s*["']([^"']+)''',text))
    detail_links=[h for h in hrefs if re.search(r'/(?:jobs?|vacancies|vacatures?)/[^/?#]+',h,re.I)]
    if len(detail_links)>=3 and re.search(r'(?i)search|results|vacancies|vacatures|jobs|careers',heading):
        result.status='empty';result.reason='listing document returned for a detail URL';return result
    specific=normalize_jd_text(' '.join(body.specific))
    main=normalize_jd_text(' '.join(body.main))
    fallback=normalize_jd_text(' '.join(body.body))
    candidate=specific if len(specific)>=200 else main if len(main)>=scanner.config.DETAIL_BODY_MIN_CHARS else fallback
    # Specific description containers are semantic evidence. Generic whole-body
    # fallback must be substantial AND have a non-listing primary role heading.
    role_heading=bool(heading and not re.search(r'(?i)^(?:search|job results|vacancies|vacatures|careers|sign in|log in|privacy)',heading))
    if (len(specific)>=200 or len(candidate)>=scanner.config.DETAIL_BODY_MIN_CHARS and role_heading):
        result.text=candidate[:MAX_JD_CHARS];result.truncated=len(candidate)>MAX_JD_CHARS
        result.method='description_container'if len(specific)>=200 else'primary_job_body'
        result.status='truncated'if result.truncated else'readable'
    else:
        result.text=description[:MAX_JD_CHARS]
        result.status='thin'if result.text else'empty';result.reason='no substantial primary JD text'
    return result


# ── Aggregator clickout redirects (2026-11-13) ─────────────────────────────
# Job boards like English Jobs DE never link a posting directly: every card
# exits through a clickout URL that redirects (often cross-domain, e.g. to
# Talent.com) before landing on the real JD. The strict identity rule
# (final URL must equal the requested posting) therefore rejected EVERY
# such JD as "a different posting", even when the landing page was exactly
# the clicked job. The escape is narrow and proof-based: the landing page
# must carry a JobPosting whose title matches the title the user clicked
# (supplied by the caller from the saved listing row). No expected title,
# no structured title, or a mismatched title keeps the old rejection --
# a redirect to a genuinely different job still cannot slip in.
def _norm_title(value):
    text=unicodedata.normalize('NFKD',str(value or '').casefold())
    text=''.join(c for c in text if not unicodedata.combining(c))
    return ' '.join(''.join(c if c.isalnum() else ' ' for c in text).split())


def _titles_match(expected,candidate):
    e=_norm_title(expected);c=_norm_title(candidate)
    if not e or not c:return False
    if e==c or e in c or c in e:return True
    et=set(e.split());ct=set(c.split())
    shared=et&ct
    return len(shared)>=2 and len(shared)/max(1,min(len(et),len(ct)))>=0.6


def _jobposting_titles(text):
    titles=[]
    raw=[]
    for payload in re.findall(r'''(?is)<script\b[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>''',text or ''):
        try:raw.extend(_nodes(json.loads(payload)))
        except (ValueError,TypeError):pass
    if (text or '').lstrip().startswith(('{','[')):
        try:raw.extend(_nodes(json.loads(text)))
        except (ValueError,TypeError):pass
    for node in raw:
        if isinstance(node,dict):
            title=node.get('title')or node.get('name')or''
            if isinstance(title,str)and title.strip():titles.append(title)
    return titles


class _AssistedBudget:
    """Only explicit Assisted reads use browser as a primary transport.

    Delegate all shared count/time limits; never mutate regular scanner config.
    Browser visits still reserve real requests, including a bounded retry.
    """
    def __init__(self,config):self.base=config
    def __getattr__(self,name):
        if name=='DETAIL_BROWSER_FALLBACK_PER_COMPANY':
            return max(0,int(self.base.MAX_DETAIL_SCAN_PER_COMPANY))
        return getattr(self.base,name)


class SessionDetailEnricher:
    def __init__(self,context,scanner,scope,*,conn=None,cancel_event=None,progress=None,clear_wait_s=180,control=None):
        self.context,self.scanner,self.scope=context,scanner,scope
        self.conn,self.cancel,self.progress,self.clear_wait=conn,cancel_event,progress,clear_wait_s
        self.policy=_AssistedBudget(scanner.config)
        self.counts=Counter();self.cache=OrderedDict();self.samples=[];self.page=None
        self.preferred_origins=set();self.browser_closed=False
        # Origins where a detail verification wall was left unresolved in
        # this session. Only that origin is skipped afterwards; other
        # origins keep reading. Never a clearance or bypass record.
        self.walled_origins=set()
        self.control=control;self.gate_reason='';self.events=[];self.event_counts=Counter();self._started=time.monotonic()
        cfg=scanner.config
        self.max_tabs=recommended_workers('browser', requested=min(3,max(1,int(getattr(cfg,'ASSISTED_DETAIL_TABS',3)or 3))))
        self.http_reprobe_enabled=bool(getattr(cfg,'ASSISTED_HTTP_REPROBE',True))
        self.http_reprobe_after=max(1,int(getattr(cfg,'ASSISTED_HTTP_REPROBE_AFTER',5)or 5))
        self.http_reprobe_cooldown=max(0,int(getattr(cfg,'ASSISTED_HTTP_REPROBE_COOLDOWN_SEC',60)or 0))
        self.pages=[];self._parallel_pages=[];self._free_parallel_pages=[]
        self._prefetched={};self._prefetched_results={}
        self._http_failed_origins=set();self._last_reprobe={};self._successful_browser_reads=0
        self._batch_mode=False;self.batch_interrupted=False;self.batch_interrupt_reason=''
        self._lookahead=[];self._lookahead_index=0;self._lookahead_active=False
    def prime_lookahead(self,urls):
        """Supply the upcoming JD URL order for cooperative prefetch in ``read``.

        This keeps the caller's existing per-row progress, persistence and
        interruption loop intact while overlapping known browser navigations.
        """
        self._lookahead=list(urls);self._lookahead_index=0;self._lookahead_active=bool(urls)
        self.batch_interrupted=False;self.batch_interrupt_reason=''
    def stopped(self):return self.cancel is not None and self.cancel.is_set()
    @staticmethod
    def _origin(url):
        parts=urlsplit(url or '')
        return parts.scheme.lower()+'://'+parts.netloc.lower()
    def _new_page(self):
        if self.context is None:return None
        page=self.context.new_page();watch_page_responses(page)
        self.pages.append(page)
        return page
    def _new_parallel_page(self):
        if len(self._parallel_pages)>=self.max_tabs:return None
        page=self._new_page()
        if page is not None:self._parallel_pages.append(page)
        return page
    def _release_parallel_page(self,page):
        if page is None:return
        try:
            if page.is_closed():return
        except Exception:
            return
        if not any(candidate is page for candidate in self._free_parallel_pages):
            self._free_parallel_pages.append(page)
    def _needs_browser(self,url):
        origin=self._origin(url)
        return origin in self.preferred_origins or origin in self._http_failed_origins
    def _event(self,phase,url,**data):
        self.event_counts[phase]+=1
        self.events.append(dict(captured_at=datetime.now(timezone.utc).isoformat(),elapsed_seconds=round(time.monotonic()-self._started,3),phase=phase,url=redact_url(url),**{k:redact_text(v)if k in('title','reason','error')else v for k,v in data.items()}))
        if len(self.events)>128:self.events=self.events[:16]+self.events[-112:]
    def _attention(self,waiting,url,reason=''):
        if self.control is not None:self.control.attention(dict(waiting=waiting,phase='detail',url=url,reason=reason))
    def defer_access(self,reason):self.gate_reason=str(reason)
    def _note(self,result,url):
        # Deferrals are counted per row but must not evict the actual wall.
        item=dict(url=url,status=result.status,http_status=result.http_status,title=result.title,
            transport=result.transport,reason=result.reason,jd_chars=len(result.text),method=result.method,
            requested_url=result.requested_url or url,final_url=result.final_url,phase=result.phase,error=result.error,
            http_reason=result.http_reason,http_title=result.http_title,http_code=result.http_code,
            http_final_url=result.http_final_url,http_phase=result.http_phase,http_error=result.http_error,browser_evidence=result.browser_evidence or{})
        if result.status=='budget_skipped':
            if any(x['status']=='budget_skipped'and x['reason']==result.reason for x in self.samples):return
        if self.samples and all(self.samples[-1].get(k)==item.get(k)for k in('url','status','transport','phase','reason')):return
        for key in('url','requested_url','final_url','http_final_url'):item[key]=redact_url(item.get(key))
        for key in('title','reason','error','http_reason','http_title','http_error'):item[key]=redact_text(item.get(key))
        self.samples.append(item)
        if len(self.samples)>24:self.samples=self.samples[:12]+self.samples[-12:]
    def _saved(self,url):
        if self.conn is None:return None
        from packtoworkeu.core.saved_details import saved_detail
        reader = getattr(self.scanner, '_saved_jd_reader', None)
        # A policy miss (changed/stale/forced) must not fall back around it.
        row = (reader.read(url) if callable(getattr(reader, 'read', None))
               else saved_detail(self.conn, url))
        if row:
            country=(row.get('country')or'') if row.get('country_source')in('structured_job_country','job_address','provider_country','observed_country_field')else''
            return DetailResult(text=row['description'],location=row.get('location')or'',country=country,
                country_source=row.get('country_source')or'',status='readable',method='stored_detail_cache',
                reused=True,captured_at=row['jd_captured_at'],requested_url=url,final_url=url,phase='saved_cache')
        return None
    def _deferred(self,url,reason):
        return DetailResult(status='budget_skipped',reason=reason,requested_url=url,phase='admission')
    def _budget_reason(self,url):
        scope=self.scanner._detail_state.scopes.get(self.scanner._detail_state.owner(url),{})
        stops=', '.join(sorted(scope.get('stops',())))
        if stops:return stops
        if url in self.scanner._detail_state.failed:return 'detail already failed; no automatic repeat'
        if url in self.scanner._detail_state.browser_attempted:return 'detail browser navigation already attempted'
        return 'detail reservation refused; limit exhaustion not established'
    def _reservation_refusal(self,url,*,browser=False,retry=False):
        state=self.scanner._detail_state
        reason=self._budget_reason(url)
        # allowed() rejects these BEFORE checking limits. Refusal alone is
        # therefore not evidence that any request/time cap was exhausted.
        if url in state.failed:
            return DetailResult(status='failed',reason='detail already failed; no automatic repeat',requested_url=url,phase='admission')
        if browser and url in state.browser_attempted and not retry:
            return DetailResult(status='unattempted',reason='detail browser navigation already attempted',requested_url=url,phase='admission')
        scope=state.scopes.get(state.owner(url),{})
        if scope.get('stops'):return self._deferred(url,reason)
        return DetailResult(status='unattempted',reason=reason,requested_url=url,phase='admission')

    def _maybe_reprobe_origin(self,url,*,force=False):
        """One bounded HTTP request after clearance/successful browser reads.

        Success removes only the observed origin from browser-preferred
        transport. Failure keeps the existing conservative fallback. The probe
        reserves the same shared request/time budget as every other read.
        """
        origin=self._origin(url)
        if not self.http_reprobe_enabled or self.context is None:return False
        if not force and origin not in self.preferred_origins:return False
        now=time.monotonic()
        if now-self._last_reprobe.get(origin,0)<self.http_reprobe_cooldown:return False
        self._last_reprobe[origin]=now
        state=self.scanner._detail_state;state.register(url,self.scope)
        if not state.reserve(url,self.policy,browser=False):
            self._event('http_reprobe_deferred',url,reason=self._budget_reason(url))
            return False
        self.counts['http_reprobe']+=1;response=None
        try:
            response=self.context.request.get(url,timeout=min(12000,self.scanner.config.DETAIL_SCAN_TIMEOUT_MS))
            html=response.text()[:2000000];code=int(response.status);final=str(getattr(response,'url',url))
            if challenge_reason(html,status=code,subject='detail')or code>=400:
                self._event('http_reprobe_failed',url,status=code)
                return False
            if posting_identity(final)!=posting_identity(url):
                self._event('http_reprobe_identity',url,status=code)
                return False
            parsed=parse_detail(html,url,final,self.scanner)
            if parsed.status not in('readable','truncated')or not parsed.text:
                self._event('http_reprobe_thin',url,status=code)
                return False
            self.preferred_origins.discard(origin);self._http_failed_origins.discard(origin)
            self.counts['http_reprobe_cleared']+=1
            self._event('http_reprobe_cleared',url,status=code)
            return True
        except Exception as exc:
            self._event('http_reprobe_error',url,reason=redact_text(type(exc).__name__+': '+str(exc))[:300])
            return False
        finally:
            if response is not None:
                try:response.dispose()
                except Exception:pass
    def _prefetch_ahead(self,urls,start):
        """Start up to ``max_tabs`` browser navigations with ``wait_until='commit'``.

        Only origins already observed to need the browser are prefetched, so a
        normal HTTP-readable portal does not waste shared budget or open tabs.
        Each navigation is reserved once; ``_browser`` later finalizes it.
        """
        if self.max_tabs<=1 or self.stopped() or self.browser_closed or self.gate_reason:return
        candidates=[]
        for offset in range(self.max_tabs):
            index=start+offset
            if index>=len(urls):break
            url=urls[index]
            if url in self._prefetched or url in self._prefetched_results:continue
            if self._origin(url) in self.walled_origins:continue
            if not self._needs_browser(url):continue
            candidates.append(url)
        for url in candidates:
            if self.stopped() or self.browser_closed or self.gate_reason:break
            page=self._free_parallel_pages.pop(0)if self._free_parallel_pages else self._new_parallel_page()
            if page is None:break
            try:
                if page.is_closed():
                    self.browser_closed=True;self._event('parallel_page_closed',url);break
            except Exception:
                pass
            state=self.scanner._detail_state;state.register(url,self.scope)
            if not state.reserve(url,self.policy,browser=True):
                self._prefetched_results[url]=self._finish(url,self._reservation_refusal(url,browser=True))
                self._release_parallel_page(page)
                continue
            self.counts['browser']+=1;self.counts['parallel_prefetch']+=1
            try:
                response=page.goto(url,wait_until='commit',timeout=self.scanner.config.DETAIL_BROWSER_TIMEOUT_MS)
                status=int(getattr(response,'status',0)or 0)
                try:page._assisted_nav_status=status
                except Exception:pass
                self._prefetched[url]=(page,status)
                self._event('parallel_navigation_started',url,status=status)
            except Exception as exc:
                error=redact_text(type(exc).__name__+': '+str(exc))[:600]
                self.counts['browser_errors']+=1
                self._prefetched_results[url]=self._finish(url,DetailResult(
                    status='failed',reason=error,transport='browser (assisted session)',
                    requested_url=url,phase='parallel_navigation',error=error))
                self._release_parallel_page(page)
    def read_many(self,urls,*,progress=None,should_stop=None):
        """Read a batch in order while overlapping known browser navigations.

        Results stay in the caller's order and always use ``read()`` for the
        final decision, preserving cache, saved-JD, HTTP, challenge, budget,
        verification and honest partial-result behavior. ``progress`` receives
        ``(done,total)``; ``should_stop`` is polled before every read so the
        listing page's Stop/close state remains authoritative.
        """
        results={};urls=list(urls)
        if not urls:return results
        self._batch_mode=True;self.counts['parallel_batches']+=1
        prior_lookahead=self._lookahead_active;self._lookahead_active=False
        try:
            for index,url in enumerate(urls):
                stopped=False
                if callable(should_stop):
                    try:stopped=bool(should_stop())
                    except Exception:stopped=False
                if stopped or self.stopped() or self.browser_closed or self.gate_reason:
                    reason=self.gate_reason or('cancelled'if self.stopped()or stopped else'detail browser was closed; resume explicitly')
                    if stopped and not self.gate_reason and not self.stopped():
                        reason='assisted browser closed during JD enrichment; resume explicitly'
                    self.batch_interrupted=True;self.batch_interrupt_reason=reason
                    for remaining in urls[index:]:
                        results[remaining]=self._finish(remaining,self._deferred(remaining,reason))
                    break
                if callable(progress):
                    try:progress(index+1,len(urls))
                    except Exception:pass
                if self.max_tabs>1:self._prefetch_ahead(urls,index)
                if url in self._prefetched_results:
                    results[url]=self._prefetched_results.pop(url)
                else:
                    results[url]=self.read(url)
                if self.gate_reason or self.browser_closed or self.stopped():
                    reason=self.gate_reason or('cancelled'if self.stopped()else'detail browser was closed; resume explicitly')
                    self.batch_interrupted=True;self.batch_interrupt_reason=reason
                    for remaining in urls[index+1:]:
                        results[remaining]=self._finish(remaining,self._deferred(remaining,reason))
                    break
        finally:
            self._batch_mode=False;self._lookahead_active=prior_lookahead
        return results
    def _redirect_result(self,text,url,final,title,expected_title,transport):
        """Verdict for a detail request that landed on a different URL.

        Aggregator clickouts redirect legitimately; accept the landing JD
        only when parse_detail finds a substantial primary JD AND a
        JobPosting title on the landing page matches the clicked posting's
        title. Everything else keeps the historical rejection, so a
        redirect to a genuinely different job is still never read as this
        posting's description."""
        result=parse_detail(text,url,final,self.scanner,title)
        if result.status in('readable','truncated')and expected_title and \
                any(_titles_match(expected_title,t)for t in _jobposting_titles(text)):
            result.transport=transport;result.requested_url=url;result.final_url=final
            result.phase='redirect_identity'
            self._event('redirect_identity_proven',url,final_url=final,title=title)
            return result
        return DetailResult(status='empty',reason='detail redirected to a different posting; identity unproven',
            title=title,transport=transport,requested_url=url,final_url=final,phase='identity_check')

    def read(self,url,expected_title=''):
        state=self.scanner._detail_state;state.register(url,self.scope)
        if self.stopped():return self._finish(url,self._deferred(url,'cancelled'))
        if url in self._prefetched_results:
            return self._prefetched_results.pop(url)
        if url in self.cache:
            self.counts['reused']+=1;state.count(url,'reused');return self.cache[url]
        saved=self._saved(url)
        if saved is not None:
            self.counts['reused']+=1;self.counts['readable']+=1;state.count(url,'reused')
            state.observe(url,saved.text,transport='saved JD',kind='readable')
            self._note(saved,url);return self._remember(url,saved)
        if not self.scanner.config.ENABLE_DETAIL_SCAN:
            return self._finish(url,DetailResult(status='disabled',reason='detail enrichment disabled',requested_url=url))
        if self.browser_closed:return self._finish(url,self._deferred(url,'detail browser was closed; resume explicitly'))
        if self.control is not None and self.control.save_requested:self.gate_reason='saved partial during verification; resume explicitly'
        if self.gate_reason:return self._finish(url,self._deferred(url,self.gate_reason))
        if self._origin(url) in self.walled_origins:
            # Fast, resumable deferral for this walled origin only. A page
            # already prefetched for it goes back to the free pool so a
            # later different-origin navigation can reuse the tab.
            prefetched=self._prefetched.pop(url,None)
            if prefetched is not None:self._release_parallel_page(prefetched[0])
            self.counts['wall_skipped']+=1
            return self._finish(url,self._deferred(url,'unresolved detail verification wall on this host; posting skipped; resume explicitly'))
        if self._lookahead_active and not self._batch_mode:
            # Overlap navigations for the current lookahead window. The current
            # URL may itself be prefetched; _browser() consumes that page.
            self._prefetch_ahead(self._lookahead,self._lookahead_index)
            self._lookahead_index+=1
            # The current URL may have failed DURING lookahead. Consume that
            # finished outcome before attempting another reservation.
            if url in self._prefetched_results:
                return self._prefetched_results.pop(url)
            if url in self.cache:
                return self.cache[url]
        origin=urlsplit(url).scheme.lower()+'://'+urlsplit(url).netloc.lower()
        if origin in self.preferred_origins:
            self.counts['browser_preferred']+=1
            result=self._browser(url,expected_title)
        elif not state.reserve(url,self.policy,browser=False):
            result=self._reservation_refusal(url)
        else:
            self.counts['http']+=1;response=None
            try:
                time.sleep(.12)
                response=self.context.request.get(url,timeout=min(12000,self.scanner.config.DETAIL_SCAN_TIMEOUT_MS))
                html=response.text()[:2000000];code=int(response.status);final=str(getattr(response,'url',url))
                meta=response_metadata(html,status=code,transport='HTTP (assisted session)')
                reason=challenge_reason(html,status=code,subject='detail')
                if reason:
                    self.counts['http_blocked']+=1
                    result=DetailResult(status='blocked',reason=reason,http_status=code,title=meta['title'],transport=meta['transport'])
                elif code>=400:
                    self.counts['http_failed']+=1
                    result=DetailResult(status='failed',reason=f'HTTP {code} detail unavailable',http_status=code,title=meta['title'],transport=meta['transport'])
                elif posting_identity(final)!=posting_identity(url):
                    result=self._redirect_result(html,url,final,meta['title'],expected_title,meta['transport'])
                    result.http_status=code
                else:
                    result=parse_detail(html,url,final,self.scanner,meta['title']);result.http_status=code;result.transport=meta['transport']
                result.final_url=final;result.phase='http_response'
            except Exception as exc:
                self.counts['http_failed']+=1
                error=redact_text(type(exc).__name__+': '+str(exc))[:1200]
                result=DetailResult(status='failed',reason=error,transport='HTTP (assisted session)',phase='http_request',error=error)
            finally:
                if response is not None:
                    try:response.dispose()
                    except Exception:pass
            result.requested_url=url
            if result.status not in('readable','truncated'):
                self._http_failed_origins.add(origin)
            if result.status not in('readable','truncated')and not self.stopped():
                self._note(result,url);http=result
                result=self._browser(url,expected_title)
                if not result.country:
                    result.country=http.country;result.country_source=http.country_source
                result.http_reason=http.reason;result.http_title=http.title;result.http_code=http.http_status;result.http_final_url=http.final_url;result.http_phase=http.phase;result.http_error=http.error
                if result.status in('readable','truncated')and http.status in('blocked','empty','thin'):
                    # Evidence is scoped to this explicit portal and origin,
                    # never a seed/host preset or a fingerprint/CAPTCHA bypass.
                    self.preferred_origins.add(origin)
                    self.counts['transport_switches']+=1
                    if callable(self.progress):
                        self.progress(_('Direct HTTP did not provide a JD; continuing in the existing Chromium detail tab within shared limits.'))
        if self._lookahead_active and not self._batch_mode and(
                self.gate_reason or self.browser_closed or self.stopped()):
            self.batch_interrupted=True
            self.batch_interrupt_reason=self.gate_reason or(
                'cancelled'if self.stopped()else'detail browser was closed; resume explicitly')
        return self._finish(url,result)
    def _finish(self,url,result):
        state=self.scanner._detail_state;result.requested_url=result.requested_url or url
        for key in('requested_url','final_url','http_final_url'):setattr(result,key,redact_url(getattr(result,key)))
        for key in('reason','error','title','http_reason','http_title','http_error'):setattr(result,key,redact_text(getattr(result,key)))
        if result.status in('readable','truncated'):
            result.captured_at=result.captured_at or datetime.now(timezone.utc).isoformat()
            self.counts[result.status]+=1;state.count(url,'fetched')
            state.observe(url,result.text,kind='readable',transport=result.transport,status=result.http_status,title=result.title)
            state.put(url,(result.text,result.location,result.hiring_org),dict(kind='full_jd',country=result.country,method=result.method,truncated=result.truncated))
            self.scanner.store_captured_jd(url,result.text)
        elif result.status in('blocked','failed'):
            if result.status=='blocked':
                # Skip-and-continue: only this origin is walled for the rest
                # of the session. The batch, and other origins, keep going;
                # walled postings stay resumable and never gain a JD verdict.
                self.walled_origins.add(self._origin(url));self.counts['walled_origins']=len(self.walled_origins)
            self.counts[result.status]+=1;state.failure(url,blocked=result.status=='blocked',reason=result.reason,transport=result.transport,status=result.http_status,title=result.title)
        else:
            self.counts[result.status]+=1
            if result.status not in('budget_skipped','disabled'):
                state.observe(url,result.text,kind='thin'if result.text else'empty',reason=result.reason,transport=result.transport,status=result.http_status,title=result.title)
        self._note(result,url);return self._remember(url,result)
    def _remember(self,url,result):
        # Normalize exact repeats on fresh AND proven saved-JD reads. This is
        # read-time metadata normalization, not a database/history cleanup.
        result.location=' | '.join(dict.fromkeys(x.strip() for x in str(result.location or '').split('|') if x.strip()))
        self.cache[url]=result;self.cache.move_to_end(url)
        while len(self.cache)>512:self.cache.popitem(last=False)
        return result
    def _verification_skipped(self,url,page,status,title,final,reason):
        """User closed a looping verification tab: skip only this posting.

        The wall stays unresolved (blocked, no JD text, resumable), its
        origin is recorded by ``_finish`` so same-host postings defer
        without reopening the wall, and the dead page is forgotten so a
        fresh detail tab can serve other origins. This is not clearance.
        """
        self._event('verification_skipped_by_user',url,status=status,title=title)
        self._attention(False,url,reason or 'detail tab closed during verification')
        self.counts['verification_skipped']+=1
        if self.page is page:self.page=None
        text=str(reason or 'unresolved detail verification').strip()
        return DetailResult(status='blocked',
            reason=text+'; detail tab closed by user during verification; posting skipped',
            http_status=status,title=title,transport='browser (assisted session)',
            requested_url=url,final_url=final,phase='human_clearance')
    def _browser(self,url,expected_title=''):
        state=self.scanner._detail_state;last=None
        prefetched=self._prefetched.pop(url,None)
        consumed_parallel_page=None
        try:
            for attempt in range(2):
                use_prefetched=attempt==0 and prefetched is not None
                if self.stopped():return self._deferred(url,'cancelled')
                if self.browser_closed:return self._deferred(url,'detail browser was closed; resume explicitly')
                if not use_prefetched:
                    if not state.reserve(url,self.policy,browser=True,retry=attempt>0):
                        deferred=self._reservation_refusal(url,browser=True,retry=attempt>0)
                        if last is not None:deferred.error=last.error;deferred.reason+='; '+last.reason
                        return deferred
                    self.counts['browser']+=1
                    if attempt:self.counts['browser_retries']+=1
                phase='page_creation';page=(prefetched[0]if use_prefetched else self.page);status=0;title='';prompted=False
                try:
                    if page is not None and page.is_closed():
                        self.browser_closed=True
                        return DetailResult(status='failed',reason='detail browser closed by user; resume explicitly',transport='browser (assisted session)',requested_url=url,phase='page_closed')
                    if page is None:
                        try:
                            self.page=page=self._new_page()
                        except Exception:
                            # A context that cannot create a page is gone as
                            # a whole; that (not a single closed tab) is what
                            # legitimately stops the batch.
                            self.browser_closed=True
                            return DetailResult(status='failed',reason='detail browser context closed; resume explicitly',transport='browser (assisted session)',requested_url=url,phase='page_creation')
                        if page is None:
                            return DetailResult(status='failed',reason='assisted browser context unavailable',transport='browser (assisted session)',requested_url=url,phase='page_creation')
                    if use_prefetched:
                        self.page=page;consumed_parallel_page=page;status=int(prefetched[1]or 0)
                        prefetched=None
                        # The commit-phase navigation is already in flight; wait
                        # briefly for DOM readiness before reading its document.
                        try:page.wait_for_load_state('domcontentloaded',timeout=min(3000,self.scanner.config.DETAIL_BROWSER_TIMEOUT_MS))
                        except Exception:pass
                        phase='document_read'
                    else:
                        time.sleep(.12)
                        phase='navigation'
                        # Never parse the previous document after a failed goto.
                        response=page.goto(url,wait_until='domcontentloaded',timeout=self.scanner.config.DETAIL_BROWSER_TIMEOUT_MS)
                        status=int(getattr(response,'status',0)or 0)
                    deadline=time.monotonic()+max(.1,self.clear_wait);prompted=False;waited=False
                    while not self.stopped()and not page.is_closed():
                        phase='document_read'
                        html=_page_content_stable(page);title=page.title()or'';final=page.url
                        status=int(getattr(page,'_assisted_nav_status',status)or 0)
                        snapshot=inspect_page(page,kind='detail',status=status,validator=getattr(self.scanner,'is_valid_job_url',None))
                        reason=snapshot['reason']if snapshot is not None else challenge_reason(html,title=title,frame_urls=[f.url for f in page.frames],subject='detail')
                        # A human can replace a 403 interstitial with a real JD
                        # without a new top-level response. Last-navigation status
                        # must not override a now-proven primary posting DOM.
                        if snapshot is None and not reason and status in(401,403,429)and parse_detail(html,url,final,self.scanner,title).status not in('readable','truncated'):
                            reason=challenge_reason(html,title=title,status=status,subject='detail')
                        if prompted and not reason and snapshot is not None and not snapshot.get('detail_ready'):
                            reason='Awaiting current visible primary job content after verification; human verification not confirmed'
                        if reason and snapshot is not None and snapshot.get('detail_ready'):
                            # Content proof beats challenge suspicion: a
                            # solved Cloudflare check can leave its iframe
                            # in the DOM, so a lingering frame/URL signal
                            # must not burn the whole clearance wait (and
                            # wall the origin) when the primary JD is
                            # already visibly readable. (2026-11-13)
                            if parse_detail(html,url,final,self.scanner,title,browser_evidence=snapshot).status in('readable','truncated'):
                                reason=''
                        if reason:
                            if not prompted:
                                prompted=True
                                self._event('verification_waiting',url,status=status,title=title,evidence=public_snapshot(snapshot))
                                self._attention(True,url,reason)
                                try:page.bring_to_front()
                                except Exception:pass
                                if callable(self.progress):
                                    message=_('Action needed: job-detail access was denied at {url}. Inspect Chromium or stop; no CAPTCHA was confirmed.') if 'not confirmed'in reason else _('Action needed: job-detail verification at {url} — please solve the check in Chromium, close the detail tab to skip this posting, or stop.')
                                    self.progress(message.format(url=url))
                                continue
                            command=self.control.poll(page)if self.control is not None else''
                            if command=='save':
                                self._event('verification_saved_partial',url,evidence=public_snapshot(snapshot));self._attention(False,url,reason)
                                self.gate_reason='saved partial during verification; resume explicitly'
                                result=self._deferred(url,self.gate_reason)
                                result.http_status=status;result.title=title;result.transport='browser (assisted session)'
                                result.final_url=final;result.phase='human_save_partial';result.browser_evidence=public_snapshot(snapshot)
                                return result
                            if command=='check':self._event('verification_check_requested',url,evidence=public_snapshot(snapshot))
                            if time.monotonic()>=deadline:
                                self._event('verification_not_accepted',url,status=status,title=title,evidence=public_snapshot(snapshot));self._attention(False,url,reason)
                                return DetailResult(status='blocked',reason=reason,http_status=status,title=title,transport='browser (assisted session)',requested_url=url,final_url=final,phase='human_clearance',browser_evidence=public_snapshot(snapshot))
                            time.sleep(min(.5,max(.01,deadline-time.monotonic())));continue
                        if status>=400 and not (snapshot and snapshot.get('detail_ready') and not snapshot.get('document_error')):
                            return DetailResult(status='failed',reason=f'HTTP {status} browser detail unavailable',http_status=status,title=title,transport='browser (assisted session)',requested_url=url,final_url=final,phase='browser_response',browser_evidence=public_snapshot(snapshot))
                        if posting_identity(final)!=posting_identity(url):
                            redirected=self._redirect_result(html,url,final,title,expected_title,'browser (assisted session)')
                            redirected.http_status=status
                            if redirected.status in('readable','truncated'):
                                self._successful_browser_reads+=1
                            return redirected
                        if prompted:
                            self._event('verification_cleared',url,status=status,title=title,evidence=public_snapshot(snapshot));self._attention(False,url)
                            prompted=False
                            self._maybe_reprobe_origin(url,force=True)
                        result=parse_detail(html,url,final,self.scanner,title,browser_evidence=snapshot)
                        result.http_status=status;result.transport='browser (assisted session)'
                        result.requested_url=url;result.final_url=final;result.phase=phase;result.browser_evidence=public_snapshot(snapshot)
                        if result.status in('readable','truncated')or waited:
                            if result.status in('readable','truncated'):
                                self._successful_browser_reads+=1
                                if self._successful_browser_reads%self.http_reprobe_after==0:
                                    self._maybe_reprobe_origin(url)
                            if last is not None:
                                result.error=last.error
                                result.phase+=' (recovered '+last.phase+')'
                            return result
                        phase='javascript_wait';waited=True
                        try:
                            page.wait_for_function("() => {const n=document.querySelector('[itemprop=description],[class*=job-description],main');return n && (n.innerText||'').length>=200}",timeout=min(3000,self.scanner.config.DETAIL_BROWSER_TIMEOUT_MS))
                        except Exception:pass
                        # Reinspect the wall and URL after JavaScript, not just prose.
                    if page.is_closed():
                        if prompted:
                            try:final=page.url
                            except Exception:final=''
                            return self._verification_skipped(url,page,status,title,final,reason if 'reason' in locals() else '')
                        self.browser_closed=True
                    return DetailResult(status='failed',reason='detail browser closed or cancelled; saved jobs retained',transport='browser (assisted session)',requested_url=url,phase='page_closed')
                except Exception as exc:
                    error=redact_text(type(exc).__name__+': '+str(exc))[:1200]
                    try:final=page.url if page is not None else''
                    except Exception:final=''
                    last=DetailResult(status='failed',reason=error,transport='browser (assisted session)',requested_url=url,final_url=final,phase=phase,error=error)
                    self._note(last,url);self.counts['browser_errors']+=1
                    try:closed=page is not None and page.is_closed()
                    except Exception:closed=False
                    if closed:
                        if prompted:
                            return self._verification_skipped(url,page,status,title,final,reason if 'reason' in locals() else '')
                        self.browser_closed=True;return last
                    if prompted:
                        self._event('verification_retry',url,status=status,title=title,reason=error)
                        self._attention(False,url,reason='transient detail read error; retrying')
                    if attempt:return last
                finally:
                    if consumed_parallel_page is not None:
                        self._release_parallel_page(consumed_parallel_page)
                        consumed_parallel_page=None
        finally:
            if consumed_parallel_page is not None:
                self._release_parallel_page(consumed_parallel_page)
        return last or self._deferred(url,'detail browser unavailable')
    def close(self):
        if self.control is not None:self.control.attention(dict(waiting=False,phase='detail',url='',reason=''))
        seen=set()
        for page in list(self.pages)+([self.page]if self.page is not None else[]):
            if page is None or id(page)in seen:continue
            seen.add(id(page))
            try:page.close()
            except Exception:pass
        self._free_parallel_pages=[];self._prefetched={};self._prefetched_results={}
    def report(self):return dict(self.counts),list(self.samples)
