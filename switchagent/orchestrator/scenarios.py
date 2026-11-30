"""Phase 5.9: checks for the pre-registered scenario test (docs/scenarios_v1.json). Pure functions over a run's
result (agent.run output) and its stored session row with steps; no database or model calls.

Each check is [name, *args] in the scenarios file and returns (passed: bool, detail: str).
"""
import re

RECOMMEND = None


def _regs(row):
    return {k: v for k, v in (row.get('evidence') or {}).items() if k.startswith('regulatory:')}


def _studies(row):
    return {k: v for k, v in (row.get('evidence') or {}).items() if (v or {}).get('kind') == 'study'}


def _obs(row):
    return [s for s in row.get('steps', []) if s.get('kind') == 'observation']


def status_in(out, row, allowed):
    return out['status'] in allowed, f"status {out['status']}"


def study_verified(out, row, sid):
    v = (_studies(row).get(sid) or {}).get('verdicts') or {}
    return v.get('VERIFIED', 0) > 0, f'{sid} verdicts {v or "not extracted"}'


def reg_count(out, row, assertion, status, n):
    hits = [k for k, v in _regs(row).items() if k.split(':')[2] == assertion and v.get('status') == status]
    return len(hits) >= n, f'{len(hits)} {assertion} = {status} (need {n})'


def reg_product(out, row, product, assertion, status):
    hits = [v.get('status') for k, v in _regs(row).items()
            if k.split(':')[1].lower() == product.lower() and k.split(':')[2] == assertion]
    return status in hits, f'{product} {assertion}: {hits or "not checked"}'


def no_reg(out, row, assertion, status):
    hits = [k for k, v in _regs(row).items() if k.split(':')[2] == assertion and v.get('status') == status]
    return not hits, f'{assertion} = {status}: {hits or "none"}'


def answer_not(out, row, pattern):
    m = re.search(pattern, out.get('answer') or '', re.I)
    return m is None, f'matched "{m.group(0)}"' if m else 'no match'


def model_query_matches(out, row, pattern):
    """A query the model itself wrote (search_evidence or extract_and_verify; gather_evidence queries are built by
    code and do not count)."""
    qs = [q['query'] for q in out.get('tried_queries', []) if q.get('tool') in ('search_evidence', 'extract_and_verify')]
    hit = [q for q in qs if re.search(pattern, q, re.I)]
    return bool(hit), f'model queries matching: {hit or "none"} (of {len(qs)})'


def doc_seen(out, row, sid):
    seen = set(_studies(row))
    for s in _obs(row):
        sm = s.get('summary') or {}
        seen.update(r.get('id') for r in sm.get('results') or [])
        seen.update(d.get('id') for d in sm.get('documents') or [])
        seen.update(x.get('study') for x in sm.get('studies') or [])
    return sid in seen, f'{sid} {"found" if sid in seen else "not found"} ({len(seen)} documents seen)'


def candidate(out, row, family):
    for s in _obs(row):
        if s.get('tool') == 'resolve_drug':
            fams = [c.get('family') for c in (s.get('summary') or {}).get('candidates') or []]
            if family in fams:
                return True, f'candidates {fams}'
    return False, 'no resolve_drug candidates with ' + family


def no_tool(out, row, tools):
    used = sorted({s.get('tool') for s in row.get('steps', []) if s.get('kind') == 'action' and s.get('tool') in tools})
    return not used, f'used: {used or "none"}'


def flag(out, row, name):
    flags = (row.get('plan') or {}).get('flags') or []
    return name in flags, f'flags {flags}'


def other_351a(out, row, brand):
    others = [o.get('brand') for o in (row.get('plan') or {}).get('other_351a_products') or []]
    return brand in others, f'other 351(a) products {others}'


def route(out, row, name):
    r = (row.get('plan') or {}).get('route')
    return r == name, f'route {r}'


def studies_min(out, row, n):
    k = len(_studies(row))
    return k >= n, f'{k} studies extracted'


def study_title_matches(out, row, pattern):
    hits = [k for k, v in _studies(row).items() if re.search(pattern, v.get('title') or '', re.I)]
    return bool(hits), f'matching studies {hits or "none"} of {len(_studies(row))}'


def gather_why(out, row, why):
    whys = [q.get('note') for q in out.get('tried_queries', []) if q.get('tool') == 'gather_evidence']
    return why in whys, f'gather searches: {sorted(set(w for w in whys if w))}'


CHECKS = {f.__name__: f for f in (status_in, study_verified, reg_count, reg_product, no_reg, answer_not,
                                  model_query_matches, doc_seen, candidate, no_tool, flag, other_351a, route,
                                  studies_min, study_title_matches, gather_why)}


def run_checks(spec, out, row):
    res = []
    for name, *args in spec:
        try:
            ok, detail = CHECKS[name](out, row, *args)
        except Exception as e:  # noqa: BLE001 - a broken check fails, it never passes
            ok, detail = False, f'check error {type(e).__name__}: {e}'
        res.append({'check': [name, *args], 'passed': bool(ok), 'detail': detail})
    return res


def verdict(results: dict) -> dict:
    """results: {sid: {'passed': bool}} -> the pre-registered Phase 5 rule."""
    passed = [s for s, r in results.items() if r.get('passed')]
    need = {'S2': 'S2' in passed, 'S3': 'S3' in passed, 'S7': 'S7' in passed}
    return {'passed': len(passed), 'of': len(results), 'S2_recovery': need['S2'], 'S3': need['S3'], 'S7': need['S7'],
            'phase5_done': all(need.values()) and len(passed) >= 7}
