"""Identity-bound bodies from publisher state and explicitly embedded boards."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs, unquote
from packtoworkeu.scanning.jd_support import normalize_jd_text
from packtoworkeu.scanning.response_evidence import challenge_reason


class State(HTMLParser):
    def __init__(self):
        super().__init__();self.pages=[];self.next=[];self.scripts=[];self.active=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if a.get('data-page'):self.pages.append(a['data-page'])
        if tag=='script':
            if a.get('src'):self.scripts.append(a['src'])
            if a.get('id')=='__NEXT_DATA__':self.active=[]
    def handle_data(self,data):
        if self.active is not None:self.active.append(data)
    def handle_endtag(self,tag):
        if tag=='script' and self.active is not None:
            self.next.append(''.join(self.active));self.active=None


def rich_text(value):
    if not isinstance(value,dict):return ''
    if value.get('nodeType')=='text':return str(value.get('value') or '')
    parts=[rich_text(x) for x in value.get('content',[]) if isinstance(x,dict)]
    separator='' if value.get('nodeType') in ('paragraph','heading-1','heading-2','heading-3','hyperlink') else '\n'
    return separator.join(parts)


def capture(url,final_url,html,fetch_json):
    u=urlsplit(url);f=urlsplit(final_url or url)
    if u.scheme!='https' or f.scheme!='https' or challenge_reason(html):return None
    p=State();p.feed(html);p.close()
    host=f.hostname or '';body='';location='';org=''
    if host=='jobs.elastic.co' and u.hostname==host:
        rid=f.path.rstrip('/').rsplit('/',1)[-1]
        if not rid.isdigit() or u.path.rstrip('/')!=f.path.rstrip('/'):return None
        if any(v!=rid for v in parse_qs(f.query).get('gh_jid',[])):return None
        if len(p.pages)!=1:return None
        try:data=json.loads(p.pages[0])
        except (ValueError,TypeError):return None
        if not isinstance(data,dict):return None
        props=data.get('props') or {};job=props.get('job_object') or {}
        if not isinstance(job,dict):return None
        if str(job.get('unique_identifier'))!=rid or job.get('url')!=f.path.removeprefix('/jobs/'):return None
        if not job.get('title') or not isinstance(job.get('content'),str):return None
        body=job['content'];location=str(job.get('address') or '');org='Elastic'
    elif host in ('www.sumup.com','sumup.com') and u.hostname==host:
        if len(p.next)!=1 or unquote(u.path).rstrip('/')!=unquote(f.path).rstrip('/'):return None
        try:next_data=json.loads(p.next[0])
        except (ValueError,TypeError):return None
        if not isinstance(next_data,dict):return None
        page=(next_data.get('props') or {}).get('pageProps',{}).get('page',{})
        if not isinstance(page,dict):return None
        route=page.get('route') or {};rid=f.path.rstrip('/').rsplit('/',1)[-1]
        if (not rid.isdigit() or str(route.get('id'))!=rid or
            unquote('/'+str(route.get('pathname',''))).rstrip('/')!=unquote(f.path).rstrip('/') or
            page.get('contentType')!='careersPosition'):return None
        public=urlsplit(page.get('absolute_url') or '')
        if (public.scheme!='https' or public.hostname not in ('sumup.com','www.sumup.com') or
            parse_qs(public.query).get('gh_jid')!=[rid]):return None
        body=rich_text(page.get('content'));location=str((page.get('location') or {}).get('city') or '');org='SumUp'
    elif host in ('bolt.eu','www.bolt.eu') and u.hostname==host:
        m=re.fullmatch(r'/[a-z]{2}(?:-[a-z]{2})?/careers/positions/([0-9a-f-]{8,64})/?',f.path,re.I)
        if not m or unquote(u.path).rstrip('/')!=unquote(f.path).rstrip('/'):return None
        pid=m.group(1)
        chunks=[]
        for cm in re.finditer(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)',html):
            try:chunks.append(json.loads('"'+cm.group(1)+'"'))
            except (ValueError,TypeError):pass
        if not chunks:return None
        flight=''.join(chunks)
        if f'"positions","{pid}"' not in flight or '"data-testid":"position-page"' not in flight:
            return None
        # Resolve the RSC T-chunk explicitly referenced by __html inside position-page.
        pos_idx=flight.find('"data-testid":"position-page"')
        pos_slice=flight[pos_idx:]
        t_chunks={}
        for tm in re.finditer(r'(?:^|\n)([0-9a-f]+):T([0-9a-f]+),',flight):
            cid,hlen=tm.group(1),int(tm.group(2),16)
            raw=flight[tm.end():].encode('utf-8')[:hlen].decode('utf-8','ignore')
            t_chunks[cid]=raw
        for ref in re.findall(r'"__html":"\$([0-9a-f]+)"',pos_slice):
            if ref in t_chunks:
                body=t_chunks[ref];break
        if not body:
            # Fallback if RSC inlined the HTML string directly inside position-page
            m_inline=re.search(r'"__html":"((?:\\.|[^"\\]){200,})"',pos_slice)
            if m_inline:
                try:body=json.loads('"'+m_inline.group(1)+'"')
                except (ValueError,TypeError):body=''
        if not body:return None
        locs=re.findall(r'"data-testid":"sidebar-location","children":"([^"]{2,100})"',pos_slice)
        location=' | '.join(dict.fromkeys(locs)) if locs else ''
        org='Bolt'
    else:
        # The actual redirect or an explicit embed identifies the board. Never
        # infer a tenant from an employer name or an unrelated outbound link.
        board='';rid='';provider_host=''
        if host in ('job-boards.greenhouse.io','boards.greenhouse.io','job-boards.eu.greenhouse.io','boards.eu.greenhouse.io'):
            m=re.fullmatch(r'/([\w-]+)/jobs/(\d+)/?',f.path)
            if m:board,rid=m.groups();provider_host=host
            original_id=(parse_qs(u.query).get('gh_jid') or [''])[0]
            if not original_id:
                m=re.search(r'(\d+)/?$',u.path);original_id=m[1] if m else ''
            if original_id!=rid:return None
        elif u.hostname==host and parse_qs(u.query).get('gh_jid'):
            rid=parse_qs(u.query)['gh_jid'][0];boards=set()
            for src in p.scripts:
                s=urlsplit(src)
                if s.scheme=='https' and s.hostname in ('boards.greenhouse.io','boards.eu.greenhouse.io') and s.path=='/embed/job_board/js':
                    values=parse_qs(s.query).get('for',[])
                    if len(values)==1 and re.fullmatch(r'[\w-]+',values[0]):boards.add((values[0],s.hostname))
            if len(boards)==1:board,provider_host=boards.pop()
            if not board and host=='www.fivetran.com':
                # The publisher's own linked driver declares this job endpoint.
                for src in p.scripts:
                    driver=urlsplit(src)
                    if driver.scheme=='https' and driver.hostname=='fivetran-com.s3.amazonaws.com' and driver.path=='/js/scripts.js':
                        script=fetch_json(src) or ''
                        if isinstance(script,str) and 'https://boards-api.greenhouse.io/v1/boards/fivetran/jobs/${jobId}' in script:
                            board,provider_host='fivetran','boards.greenhouse.io'
                        break
        if not board or not rid.isdigit():return None
        api_host='boards-api.eu.greenhouse.io' if '.eu.' in provider_host else 'boards-api.greenhouse.io'
        raw_job=fetch_json(f'https://{api_host}/v1/boards/{board}/jobs/{rid}')
        if not raw_job:return None
        try:job=json.loads(raw_job) if isinstance(raw_job,str) else raw_job
        except (ValueError,TypeError):return None
        if not isinstance(job,dict):return None
        if str(job.get('id'))!=rid or not job.get('title') or not isinstance(job.get('content'),str):return None
        public=urlsplit(job.get('absolute_url') or '')
        if public.hostname in ('job-boards.greenhouse.io','boards.greenhouse.io','job-boards.eu.greenhouse.io','boards.eu.greenhouse.io'):
            if public.path.rstrip('/')!=f'/{board}/jobs/{rid}':return None
        body=job['content'];location=str((job.get('location') or {}).get('name') or '')
    text=normalize_jd_text(body).strip()
    if not 200<=len(text)<=32000:return None
    return text,location,org
