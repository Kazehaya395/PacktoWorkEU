"""Immutable run targets. Resume never consults or expands the current seeds."""
from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path

from packtoworkeu.db import database as db
from packtoworkeu.scanning.common import is_transient_transport_failure, is_dns_failure


def target_key(row):
    return ((row.get('seed_name') or row.get('name') or row.get('company') or '').strip().casefold(),
            (row.get('target_country') or 'Global').strip().casefold(),
            (row.get('careers_url') or row.get('seed_url') or '').strip())


def read_targets(path, selected=None):
    wanted = None if selected is None else {str(x).strip().casefold() for x in selected}
    out, seen = [], set()
    with open(path, encoding='utf-8-sig', newline='') as fh:
        sample = fh.read(4096)
        fh.seek(0)
        for row in csv.DictReader(fh, delimiter='\t' if sample.count('\t') > sample.count(',') else ','):
            row = {k: str(v or '') for k, v in row.items() if k is not None}
            key = target_key(row)
            if not key[0] or key[0].startswith('#') or key in seen:
                continue
            if row.get('enabled', 'true').strip().casefold() in {'0', 'false', 'no', 'disabled'}:
                continue
            canonical = (row.get('canonical_name') or row.get('name') or '').strip().casefold()
            if wanted is not None and not {key[0], canonical} & wanted:
                continue
            seen.add(key)
            out.append(row)
    return out


def share_career_targets(rows):
    """Share exact equivalent routes after selection, before saving a new plan.

    Include every non-display field: never let one alias donate another's
    filters, employer type, scores, notes, or provider configuration.
    """
    out, groups = [], {}
    for source in rows:
        row = dict(source)
        alias = row.get('seed_name') or row.get('name')
        key = tuple(sorted((k,v) for k,v in row.items() if k not in ('name','seed_name')))
        if not row.get('careers_url') or key not in groups:
            out.append(row)
            groups[key] = row
            continue
        first = groups[key]
        aliases = json.loads(first.get('shared_seed_names') or '[]') or [first.get('seed_name') or first.get('name')]
        if alias not in aliases:
            first['shared_seed_names'] = json.dumps(aliases + [alias],ensure_ascii=False)
    return out


def _completed_listing_review(row):
    """A reconciled search with missing descriptions is not a failed portal crawl."""
    from packtoworkeu.scanning.common import completion_status
    if row['status'] != 'partial' or row['error'] or row['scanner'] not in ('career','ats'):
        return None
    pieces = [p.strip() for p in (row['diagnostics'] or '').split(' | ')]
    census = [m for p in pieces if (m := re.fullmatch(r'AMS search: (\d+) distinct posting IDs on (\d+) page\(s\)', p))]
    coverage = [dict(re.findall(r'(\w+)=(\d+)', p)) for p in pieces if p.startswith('JD coverage:')]
    if len(coverage)!=1:
        return None
    ats_source_short = False
    if row['scanner'] == 'ats':
        # Only direct nonempty Workday API descriptions or complete single-shot
        # ATS listings with a reconciled listing census qualify.
        # Failed/unattempted reads remain retryable.
        listings = [re.fullmatch(r'Workday listing complete: observed=(\d+); total=(\d+)', p) for p in pieces]
        listings = [m for m in listings if m]
        captures = [re.fullmatch(r'Workday descriptions captured: nonempty=(\d+)', p) for p in pieces]
        captures = [m for m in captures if m]
        ats_listings = [re.fullmatch(r'ATS listing complete: observed=(\d+); total=(\d+)', p) for p in pieces]
        ats_listings = [m for m in ats_listings if m]
        observed = int(coverage[0].get('observed',0))
        workday_ok = (len(listings) == 1 and listings[0][1] == listings[0][2]
                      and len(captures) == 1 and int(captures[0][1]) == observed
                      and not any(int(v) for k, v in coverage[0].items() if k not in ('observed', 'readable', 'thin')))
        ats_ok = (len(ats_listings) == 1 and ats_listings[0][1] == ats_listings[0][2]
                  and int(ats_listings[0][1]) >= observed
                  and not any(int(v) for k, v in coverage[0].items() if k not in ('observed', 'readable', 'thin', 'empty')))
        if not (workday_ok or ats_ok):
            return None
        ats_source_short = True
    elif len(census)!=1:
        return None
    counts = {k:int(v) for k,v in coverage[0].items()}
    observed = counts.pop('observed',0); readable = counts.pop('readable',0)
    if (not observed or (not ats_source_short and int(census[0][1]) != observed) or row['jobs_found'] != observed
            or observed-readable != sum(counts.values()) or observed <= readable):
        return None
    if completion_status(observed, diagnostics=[p for p in pieces if not p.startswith('JD coverage incomplete:')]) != 'ok':
        return None
    # Keep explicit transport problems, access walls and unfinished work retryable.
    if any(v for k,v in counts.items() if k not in ('thin','empty','failed')) or any(
            re.search(r'timeout|timed out|connection reset|http_status=(?:429|5\d\d)\b',p,re.I)
            for p in pieces if p.startswith('response evidence:')):
        return None
    return (row['seed_name'] or row['company'], observed, readable,
            {k:v for k,v in counts.items() if v},
            [p.partition(': ')[2] for p in pieces if p.startswith('response evidence:') or (ats_source_short and p.startswith('Workday descriptions captured:'))])


def _retry_reason(row, status=None):
    """Explain an unfinished target and give the next action, not just its status."""
    row = dict(row)
    status = str(status or row.get('status') or '').strip().casefold()
    error = str(row.get('error') or '').strip()
    diagnostics = str(row.get('diagnostics') or '')
    text = f'{error} | {diagnostics}'
    lower = text.casefold()
    short_error = re.sub(r'\s+', ' ', error).strip()[:220]

    if 'seed identity conflict' in lower or 'identity mismatch' in lower:
        detail = f' ({short_error})' if short_error else ''
        return ('Seed/configuration mismatch' + detail +
                '. Correct the employer name or official careers URL in Data Management, '
                'then start a fresh Custom Scan. Retry reuses this saved scope and will not fix the mismatch.')

    # A 404 can mean a stale board/route. Do not tell users to keep retrying a
    # URL that returned a definitive not-found response.
    if re.search(r'\bhttp(?:\s*error)?\s*[:=_ -]?\s*404\b|\bhttp_status\s*=\s*404\b|\bstatus\s*=\s*404\b|\b404\s+not found\b', lower):
        detail = f' ({short_error})' if short_error else ''
        return ('The saved scan route/resource returned HTTP 404' + detail +
                '. Verify the official board URL/provider in Data Management; if the seed is wrong, '
                'correct it and start a fresh Custom Scan. Retry repeats the saved URL.')

    # Listing outcomes and past transport events are different facts. A 429
    # observed earlier does not prove what finally stopped pagination.
    listing_failures = re.findall(r'listing incomplete:\s*([^|\n]+)', diagnostics, re.I)
    listing = re.search(r'(?:workday\s+)?observed\s*=\s*(\d+)\s*;\s*total\s*=\s*(\d+)', diagnostics, re.I)
    coverage_rows = re.findall(r'JD coverage: ([^|\n]+)', diagnostics, re.I)
    coverage = dict(re.findall(r'(\w+)=(\d+)', coverage_rows[-1])) if coverage_rows else {}
    throttles = [int(n) for n in re.findall(r'throttled_429\s*=\s*(\d+)', diagnostics, re.I)]
    count = max(throttles, default=0)
    history = f' Earlier responses: {count} requests throttled (HTTP 429).' if count else ''
    facts = []
    if listing:
        facts.append(f'listing {listing.group(1)}/{listing.group(2)} observed')
    if coverage and int(coverage.get('observed', 0)):
        facts.append(f"descriptions readable {coverage.get('readable', '0')}/{coverage['observed']}")
    prefix = '; '.join(facts) + '. ' if facts else ''
    # A count-only census is not a terminal failure. Prefer a separate
    # recorded Error when it supplies the actual cause.
    last_listing = listing_failures[-1].strip() if listing_failures else ''
    count_only = bool(re.fullmatch(r'(?:Workday\s+)?observed\s*=\s*\d+\s*;\s*total\s*=\s*\d+', last_listing, re.I))
    terminal = error if error and (not last_listing or count_only) else last_listing
    if is_dns_failure(terminal) or 'err_internet_disconnected' in terminal.casefold():
        return (prefix + 'A network/DNS interruption stopped this target. Keep any saved rows; '
                'check connectivity and review the Run Log before a targeted retry.' + history)
    if terminal and is_transient_transport_failure(terminal):
        return (prefix + 'A network/transport interruption stopped listing collection. '
                'Keep saved rows and review the Run Log; retry this target only when connectivity is stable.' + history)
    if listing_failures and not re.search(r'\b429\b', terminal, re.I) and (re.search(r'repeated a page|duplicates excluded|empty_listing_item', diagnostics, re.I)):
        return (prefix + 'The listing could not be reconciled because pages repeated, '
                'contained duplicate or incomplete posting identities. The saved results are kept; '
                'the reported total is not proof the missing postings can be recovered. Review the Run Log before a targeted retry.' + history)

    has_429 = (re.search(r'\b429\b', re.sub(r'throttled_429\s*=\s*\d+', '', lower))
               or count > 0)
    if has_429:
        workday = ('workday' in lower or 'workday' in str(row.get('provider') or '').casefold()
                   or 'myworkdayjobs.com' in str(row.get('seed_url') or '').casefold())
        terminal_429 = bool(re.search(r'\b429\b', terminal, re.I))
        if terminal_429:
            if workday:
                return (prefix + 'Listing stopped on HTTP 429 rate limiting. Keep the result marked partial; '
                        'the scanner uses bounded Workday cooldowns and page retries. '
                        'Do not bulk retry or repeatedly relaunch while the provider is rate-limiting.' + history)
            return (prefix + 'The provider rate-limited this target with HTTP 429. '
                    'Keep saved results and wait before a targeted retry.')
        return (prefix + 'HTTP 429 rate limiting occurred during this attempt, but the final cause '
                'is not established by that count alone. Keep saved results and review the Run Log.' + history)

    if re.search(r'\b(?:401|403)\b|blocked access|blocked by bot protection|challenge page|human verification|captcha|access denied', lower):
        return ('The portal refused automated access or showed a verification/access wall. '
                'The scanner already performs bounded automatic retries and known route fallbacks where supported; '
                'it will not try to bypass a human challenge. Keep the target marked blocked/partial and review the Run Log; '
                'do not repeatedly relaunch scans while the same wall persists. If the portal explicitly requires a person, '
                'use Assisted Ingestion where appropriate and resume only after access is restored.')

    if status == 'unverified_empty' or 'stated total' in lower and 'exceeds' in lower:
        return ('No postings were verified, so this is not a confirmed empty board. '
                'Check the saved URL/provider and the Run Log; after confirming the route, retry this target alone.')

    if is_transient_transport_failure(error, diagnostics):
        return ('A temporary network/timeout failure interrupted this target. The scanner has exhausted its bounded transport retries '
                '(and uses a delayed recovery probe on supported fallbacks). Keep any saved rows and review the Run Log; '
                'do not relaunch the full plan immediately. If a later targeted attempt is necessary, wait until connectivity is stable.')

    listing_issue = re.search(r'listing incomplete:\s*([^|]+)', diagnostics, re.I)
    if listing_issue:
        issue = re.sub(r'\s+', ' ', listing_issue.group(1)).strip()
        return (f'The listing did not finish/reconcile ({issue}). Open View Run Log; if this repeats after '
                'a cool-down, check the seed/provider route or pagination instead of retrying the whole set again.')

    coverage_rows = re.findall(r'JD coverage: ([^|\n]+)', diagnostics, re.I)
    coverage = dict(re.findall(r'(\w+)=(\d+)', coverage_rows[-1])) if coverage_rows else {}
    observed = int(coverage.get('observed', 0))
    readable = int(coverage.get('readable', 0))
    if observed > readable:
        gaps = [f'{key}={value}' for key, value in coverage.items()
                if key not in ('observed', 'readable') and int(value)]
        suffix = f" ({', '.join(gaps)})" if gaps else ''
        return (f'This target is still partial; descriptions readable {readable}/{observed}{suffix}. '
                'This retry rescans the saved portal route, not just unread descriptions. '
                'If the listing itself was complete, use Review unresolved descriptions instead of another portal retry.')

    if error:
        return (f'Scan error: {short_error or error[:220]}. Open View Run Log for the full evidence. '
                'If the seed URL/provider is wrong, correct it in Data Management and start a fresh Custom Scan; '
                'Retry reuses the saved scope.')
    return ('The target remains partial, but the log does not identify a transient or configuration cause. '
            'Open View Run Log before repeating it; if the same result recurs, verify the seed/provider rather than retrying unchanged.')


def retry_status(db_path, run_id):
    """Summarize a finished exact-scope run for the Tools tab and retry dialog."""
    run = db.get_scan_run(db_path, run_id)
    if not run or run['status'] not in ('completed', 'partial', 'error'):
        return None
    scope = load_plan(db_path, run_id)
    if scope is None:
        return None

    reasons, reviews = {}, {}
    pending = retry_plan(db_path, run_id, reasons=reasons, reviews=reviews)
    pending = pending or dict(ats=[], career=[])
    scope_rows = {(phase, target_key(row)): row
                  for phase in ('ats', 'career') for row in scope[phase]}

    def label(row):
        name = str(row.get('seed_name') or row.get('name') or row.get('company') or 'Unknown target')
        country = str(row.get('target_country') or '').strip()
        if country and country.casefold() != 'global':
            name += f' [{country}]'
        return name

    incomplete_lines = []
    for phase in ('ats', 'career'):
        for row in pending[phase]:
            state, why = reasons.get((phase, target_key(row)), ('incomplete', 'Open View Run Log for details.'))
            incomplete_lines.append(f'[{phase.upper()}] {label(row)} — {state}: {why}')

    review_rows = []
    review_lines = []
    for (phase, key), review in reviews.items():
        row = scope_rows.get((phase, key), {})
        name, observed, readable, counts, _samples = review
        review_rows.append(review)
        missing = max(0, int(observed) - int(readable))
        gaps = ', '.join(f'{kind}: {count}' for kind, count in counts.items() if count)
        suffix = f' ({gaps})' if gaps else ''
        display_name = label(row) if row else str(name or 'Unknown target')
        review_lines.append(
            f'[{phase.upper()}] {display_name} — listing complete; descriptions readable '
            f'{readable}/{observed}, {missing} unresolved{suffix}. Use Review unresolved descriptions; no portal rescan is indicated.')

    total = len(scope['ats']) + len(scope['career'])
    remaining = len(incomplete_lines)
    parent = str(scope.get('retry_of') or '').strip()
    if parent:
        message = (f'Retry of {parent} finished for {len(scope["ats"])} ATS and '
                   f'{len(scope["career"])} career target(s).')
    else:
        message = (f'Latest scan finished for {len(scope["ats"])} ATS and '
                   f'{len(scope["career"])} career target(s).')
    if remaining:
        if parent:
            message += f' This retry did not resolve all targets; {remaining} target(s) remain incomplete.'
        else:
            message += f' Still incomplete: {remaining} target(s).'
        message += ' The list below explains why and what to do next.'
    else:
        message += ' No portal targets remain eligible for retry.'
    if review_rows:
        message += (f' Separately, {len(review_rows)} completed listing(s) have unresolved descriptions; '
                    'these do not need a portal rescan. Use Review unresolved descriptions.')

    return {
        'run_id': run_id,
        'retry_of': parent,
        'method': scope.get('method') or run['method'],
        'attempted_ats': len(scope['ats']),
        'attempted_career': len(scope['career']),
        'total': total,
        'remaining': remaining,
        'incomplete_lines': incomplete_lines,
        'reviews': review_rows,
        'review_lines': review_lines,
        'message': message,
    }



def _unverified_only_complete_jds(row) -> bool:
    """True when a partial target read every observed JD cleanly and its only
    incomplete marker is 'listing completeness unverified' (e.g. no next-page
    button on the final page). Preserves PARTIAL in scan_log so saved-job
    closure protection stays strict, while keeping healthy portals out of Retry."""
    import re
    if (row['status'] or '').strip().casefold() != 'partial':
        return False
    if (row['error'] or '').strip():
        return False
    diag = row['diagnostics'] or ''
    if not re.search(r'listing completeness unverified', diag, re.I):
        return False
    # Any other incomplete marker keeps the target in Retry.
    other_incomplete = re.compile(
        r'(?i)(?:blocked access:|blocked by bot protection:|challenge page served instead of|'
        r'JD coverage incomplete:|listing incomplete:|'
        r'page\s+cap[^|]*reached|(?:dom|listing|row)\s+cap[^|]*(?:reached|more)|'
        r'pagination\s+(?:stopped|cap|incomplete)|\bboard has more pages\b|'
        r'\bpages? of repeats\b|no new listings on \d+ consecutive pages|'
        r're-served the same listing|listing[^|]*time budget[^|]*exhausted)'
    )
    if other_incomplete.search(diag):
        return False
    cov = re.findall(r'JD coverage: ([^|\n]+)', diag, re.I)
    if not cov:
        return False
    parts = dict(re.findall(r'(\w+)=(\d+)', cov[-1]))
    observed = int(parts.get('observed', 0))
    readable = int(parts.get('readable', 0))
    if observed <= 0 or readable != observed:
        return False
    for k in ('thin', 'empty', 'failed', 'blocked', 'unattempted'):
        if int(parts.get(k, 0)) != 0:
            return False
    return True


def retry_plan(db_path, run_id, *, reasons=None, reviews=None):
    """New campaign using only final unsuccessful routes of a finished run."""
    run = db.get_scan_run(db_path, run_id)
    if not run or run['status'] not in ('completed','partial','error'):
        return None
    plan = load_plan(db_path, run_id)
    if plan is None:
        return None
    conn = db.get_connection(db_path)
    try:
        from packtoworkeu.scanning.common import contradicted_zero
        import re
        # Walk the full resume chain (oldest ancestor -> current run_id) so
        # targets already settled in a parent run keep their recorded outcome
        # instead of being misreported as "No scan-log outcome was saved".
        chain = []
        seen_runs = set()
        cur_id = run_id
        while cur_id and cur_id not in seen_runs:
            seen_runs.add(cur_id)
            chain.append(cur_id)
            parent = conn.execute('SELECT error FROM scan_runs WHERE run_id=?', (cur_id,)).fetchone()
            cur_id = db.parse_resume_link(parent[0]) if parent else ''
        chain.reverse()

        states = {}
        for chain_run_id in chain:
            for r in conn.execute('SELECT scanner,seed_name,company,target_country,seed_url,provider,status,jobs_found,error,diagnostics FROM scan_log WHERE run_id=? ORDER BY id',(chain_run_id,)):
                key = (r['scanner'],target_key(dict(r)))
                status = r['status']; diag = r['diagnostics'] or ''
                conflict = not r['jobs_found'] and contradicted_zero(diag)
                if conflict and status == 'empty': status = 'unverified_empty'
                review = _completed_listing_review(r)
                if reviews is not None:
                    reviews.pop(key, None)
                    if review: reviews[key] = review
                states[key] = 'detail_review' if review else ('settled_unverified' if _unverified_only_complete_jds(r) else status)
                if reasons is not None:
                    why = _retry_reason(dict(r), status=status)
                    coverage = re.findall(r'JD coverage: ([^|\n]+)', diag)
                    parts = dict(re.findall(r'(\w+)=(\d+)',coverage[-1])) if coverage else {}
                    notes = []
                    if 'shared detail time budget exhausted' in diag: notes.append('detail time limit reached')
                    if 'LIST budget reached' in diag: notes.append('listing also stopped before its last page')
                    _bs_vals = re.findall(r'budget_skipped=(\d+)', diag)
                    if parts.get('unattempted','0') != '0' and _bs_vals and int(_bs_vals[-1]) > 0: notes.append('previously unread postings remain')
                    if notes: why += ' Additional evidence: ' + '; '.join(notes) + '.'
                    if chain_run_id != run_id:
                        why = f'[from {chain_run_id}] ' + why
                    reasons[key] = (status, why)

        # A target in the frozen scope with no final scan_log row is not a
        # success. Treat it as incomplete and say explicitly that its outcome
        # was never recorded, rather than silently removing it from Retry.
        for phase in ('ats', 'career'):
            for target in plan[phase]:
                key = (phase, target_key(target))
                if key not in states:
                    states[key] = 'error'
                    if reasons is not None:
                        reasons[key] = ('error',
                            'No scan-log outcome was saved for this target. Open View Run Log; '
                            'it may not have started or the run may have stopped before recording it.')

    finally:
        conn.close()
    result = dict(plan, retry_of=run_id)
    for phase in ('ats','career'):
        result[phase] = [r for r in plan[phase] if states.get((phase,target_key(r))) in ('error','partial','unverified_empty')]
    return result if result['ats'] or result['career'] else None


def save_plan(db_path, run_id, plan):
    conn = db.get_connection(db_path)
    try:
        with conn:
            conn.execute('CREATE TABLE IF NOT EXISTS scan_run_scopes (run_id TEXT PRIMARY KEY, scope_json TEXT NOT NULL)')
            conn.execute('INSERT INTO scan_run_scopes(run_id,scope_json) VALUES (?,?)',
                         (run_id, json.dumps(plan, ensure_ascii=False)))
    finally:
        conn.close()


def load_plan(db_path, run_id):
    conn = db.get_connection(db_path)
    try:
        try:
            row = conn.execute('SELECT scope_json FROM scan_run_scopes WHERE run_id=?', (run_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if 'no such table' not in str(exc).lower():
                raise
            return None
        if row is None:
            return None
        plan = json.loads(row[0])
        if plan.get('version') != 1 or plan.get('method') not in ('full', 'quick'):
            raise ValueError('Invalid saved scan scope')
        if 'refresh_descriptions' in plan and not isinstance(plan['refresh_descriptions'], bool):
            raise ValueError('Invalid saved description refresh policy')
        for phase in ('ats', 'career'):
            if not isinstance(plan.get(phase), list) or any(not isinstance(r, dict) for r in plan[phase]):
                raise ValueError('Invalid saved scan targets')
        return plan
    finally:
        conn.close()


def settled_targets(db_path, run_id):
    """Exact identities across a resume chain; phases and same-name routes stay distinct.

    Universal network resilience (2026-11-13, audit G2): a target whose only
    outcome is a transient transport error (lost route, DNS failure, timeout,
    connection reset) is NOT settled -- it says the machine could not reach
    the portal on that attempt, so Resume must offer it again. Run
    20261113T131421 recorded 80 such errors for one internet outage and the
    old rule (any 'error' is settled) made every one of them unresumable.
    Genuine portal outcomes (walls, 4xx, blocks -- see
    is_transient_transport_failure's exclusions) stay settled."""
    done = {'ats': set(), 'career': set()}
    seen = set()
    conn = db.get_connection(db_path)
    try:
        while run_id and run_id not in seen:
            seen.add(run_id)
            # F2 (2026-11-13): every run in the chain reconciles its own
            # on-disk scan_log artifacts first -- a killed parent (whose
            # rows never reached the DB) must not read as "0 done" when a
            # resume child is the run being examined.
            try:
                db.reconcile_scan_log_from_artifacts(db_path, run_id)
            except Exception:
                pass
            for row in conn.execute("SELECT scanner,seed_name,company,target_country,seed_url,status,error FROM scan_log WHERE run_id=? AND status IN ('ok','partial','empty','error','unverified_empty')", (run_id,)):
                if (row['status'] or '').strip().casefold() == 'error' \
                        and is_transient_transport_failure(row['error'] or ''):
                    continue
                phase = (row['scanner'] or '').lower()
                if phase in done:
                    done[phase].add(target_key(dict(row)))
            parent = conn.execute('SELECT error FROM scan_runs WHERE run_id=?', (run_id,)).fetchone()
            run_id = db.parse_resume_link(parent[0]) if parent else ''
    finally:
        conn.close()
    return done


def remaining_targets(db_path, run_id, plan):
    done = settled_targets(db_path, run_id)
    return {phase: [r for r in plan[phase] if target_key(r) not in done[phase]]
            for phase in ('ats', 'career')}


def checkpoint(db_path, run_id, plan):
    remaining = remaining_targets(db_path, run_id, plan)
    result = {'run_id': run_id, 'method': plan['method'], 'added_since_stop': 0}
    for phase in ('ats', 'career'):
        result['remaining_' + phase] = [r.get('seed_name') or r.get('name') for r in remaining[phase]]
        result['total_' + phase] = len(plan[phase])
        result['done_' + phase] = len(plan[phase]) - len(remaining[phase])
    return result if any(remaining.values()) else None


def write_seed(path, rows):
    """Private per-run input, not a rewrite of the user's seeds."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', encoding='utf-8-sig', newline='') as fh:
        writer = csv.DictWriter(fh, fieldnames=fields or ['name', 'careers_url'])
        writer.writeheader()
        writer.writerows(rows)
    return path
