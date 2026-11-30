"""Phase 5.2: the Orchestrator's tools, as LangChain tools bound to one session.

  from switchagent.orchestrator.tools import make_tools
  tools = make_tools(session)              # real data; tests pass deps=Deps(...) with fakes

Each tool wraps existing, tested code and returns a short JSON observation for the model:
  resolve_drug        drug resolver (FDA books + RxNav). Never picks for the user: NEEDS_CONFIRMATION -> ask_user.
  regulatory_status   a regulatory claim decided by code from the latest Purple / Orange Book (Phase 4.1).
  search_evidence     scope check + the accepted search pipeline (rerank + design + indication weights).
  extract_and_verify  Phase 3.8 + 4.6: top study abstracts extracted (Sonnet 5.5), graded (Haiku 5.5), both reused
                      from storage when present. Spend counts against the run's budget.
  ensure_evidence     whether the evidence store covers a drug; if not, a background ingestion job (5.7).
  entry_timing        Phase 6.4 calculator: earliest generic / biosimilar entry (patents, exclusivities, listings).
  benchmark_prices    Phase 6.5: benchmark prices per product (Part B payment limits or NADAC), one source.
  savings_scenarios   Phase 6.5: savings range per alternative under stated (unvalidated) defaults.
  state_rules         Phase 6.3: author-approved state substitution rules (PA, NY, CA, TX, FL).
The planned calculator results (entry timing, savings, state rules) are run by code inside resolve_drug, like the
regulatory checks; the model calls these tools only to change an input (a state, a price source, switch-back rates).

Every call is recorded on the session (an action step and an observation step). Before a call the session's limits
are checked; the same call (tool + arguments) runs at most Limits.max_retries_per_action times. Errors become an
ERROR observation, never an exception in the loop. All tools are read-only except ensure_evidence (5.7), which
writes only to the agent's own evidence tables.
"""
import json
import time
from dataclasses import dataclass
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field

from .plan import apply_plan, fanout_queries, make_plan
from ..extract.design import resolve_design

TITLE_CHARS = 140
NEEDS_ACTION = ('retrieve_more_or_drop', 'drop_and_flag', 'recheck_source', 'pharmacist_review')


@dataclass
class Deps:
    """The functions the tools call. Defaults are the real modules; tests pass fakes."""
    resolve: Callable = None
    scope_plan: Callable = None
    coverage: Callable = None
    search: Callable = None
    detect_indications: Callable = None
    extract_for_question: Callable = None
    check_regulatory: Callable = None
    family_indications: Callable = None     # family -> {'approved': [{'key','label','documents'}], 'studied': [...]}
    fetch_studies: Callable = None          # (family, ['PMID:..']) -> study rows in the given order
    job_status: Callable = None             # family -> job status dict or None
    job_start: Callable = None              # family -> job status dict
    entry_timing: Callable = None           # (family, path, typed) -> calculator result (Phase 6.4)
    benchmark_prices: Callable = None       # (family, path, typed, setting) -> price rows (Phase 6.5)
    savings_scenarios: Callable = None      # (family, path, typed, setting=, switch_back=) -> scenarios (6.5)
    state_rules: Callable = None            # (applies_to, state) -> approved rule rows (6.3)
    screen_products: Callable = None        # (family, path, typed) -> products with label signals (Phase 7)
    product_evidence: Callable = None       # (family, [{'brand','proper_name'}]) -> studies naming each product (D1)
    generator_backend: Callable = None      # Phase 8 test doubles: () -> backend; None means the real Claude model
    critic_backend: Callable = None
    writer_backend: Callable = None

    @classmethod
    def real(cls) -> 'Deps':
        from .. import indications, resolver, scope, search
        from ..extract.pipeline import extract_for_question
        from ..verify.checks import check_regulatory
        from ..calculator import entry, savings, state_rules
        from ..screener import data as screener_data
        from .. import product_codes
        from . import jobs
        return cls(resolve=resolver.resolve, scope_plan=scope.plan, coverage=scope.coverage, search=search.search,
                   detect_indications=indications.detect, extract_for_question=extract_for_question,
                   check_regulatory=check_regulatory, family_indications=indications.for_family,
                   fetch_studies=fetch_studies, job_status=jobs.status, job_start=jobs.start,
                   entry_timing=entry.entry_timing, benchmark_prices=savings.benchmark_prices,
                   savings_scenarios=savings.savings_scenarios, state_rules=state_rules.get_rules,
                   screen_products=screener_data.products_for, product_evidence=product_codes.product_evidence)


def fetch_studies(family, study_ids):
    """PubMed study rows of this family for the given ids ('PMID:123' or '123'), in the given order."""
    from .. import db, rerank
    pmids = [str(i).replace('PMID:', '').strip() for i in study_ids]
    # chunk_search.families holds 'path:family' (e.g. 'biologic:infliximab'), so the family is matched on
    # evidence.document_family directly (the first real run passed 'infliximab' to ANY(families) and found nothing)
    rows = db.query('SELECT DISTINCT ON (s.doc_id) s.chunk_id, s.doc_id, s.source, s.external_id, s.title, s.section, '
                    's.url, s.published_on, s.text, s.families, s.metadata FROM evidence.chunk_search s '
                    'WHERE s.source = %s AND s.external_id = ANY(%s) AND EXISTS (SELECT 1 FROM '
                    'evidence.document_family f WHERE f.doc_id = s.doc_id AND f.family_key = %s) '
                    'ORDER BY s.doc_id, s.chunk_id', ('pubmed', pmids, family))
    by_id = {r['external_id']: dict(r) for r in rows}
    out = []
    for p in pmids:
        if p in by_id:
            r = by_id[p]
            r.update(rank=len(out) + 1, design=rerank.design(r))
            out.append(r)
    return out


def _short(t, n=TITLE_CHARS):
    t = (t or '').strip()
    return t if len(t) <= n else t[:n - 1] + '…'


# ------------------------------------------------------------------ tool bodies (plain functions, easy to test)
def do_resolve_drug(session, deps, name, family=None, path=None):
    ans = deps.resolve(name, family=family, path=path)
    st = ans['status']
    out = {'status': st, 'input': name}
    if st in ('EXACT', 'CONFIRMED'):
        fam = ans['resolved']
        session.resolved = {'family': fam['canonical_generic'], 'path': fam['path'], 'status': st,
                            'input': name, 'data_as_of': ans.get('data_as_of')}
        plan = make_plan(ans, session.question, indications=(session.plan or {}).get('indications'),
                         patient_factors=bool(session.patient_factors))
        apply_plan(session, plan)
        # The planned regulatory checks are fixed lookups in the FDA tables ($0): code runs them now, so they never
        # depend on the model and never use its step budget. The model can still call regulatory_status for more.
        reg = []
        for c in plan['regulatory_checks']:
            r = do_regulatory_status(session, deps, c['product'], c['assertion'], c.get('reference'))
            reg.append({'claim': r['claim'], 'status': r['status'], 'as_of': r['as_of']})
        calc = run_planned_calculators(session, deps)
        session._calc = calc            # memory only: the patient-fit screen uses the savings order after the run
        out.update(family=fam['canonical_generic'], path=fam['path'], route=plan['route'],
                   reference=plan['reference'], alternatives=plan['alternatives'][:8],
                   checked_alternatives=plan['checked_alternatives'], flags=plan['flags'],
                   regulatory_results=reg, regulatory_note='planned checks, run by code from the FDA tables',
                   calculator_results=calc,
                   calculator_note='entry timing, savings scenarios and state rules, run by code (Phase 6)',
                   other_351a_products=plan.get('other_351a_products', []), evidence_queries=plan['evidence_queries'],
                   gaps=[g['section'] for g in session.gaps], data_as_of=ans.get('data_as_of'),
                   warnings=ans.get('warnings', [])[:3])
    elif st == 'NEEDS_CONFIRMATION':
        out.update(reason=ans.get('reason'), next='ask_user',
                   candidates=[{'family': c.get('family'), 'path': c.get('path'), 'name': c.get('name'),
                                'score': c.get('score')} for c in ans.get('candidates', [])[:6]])
    else:
        out.update(reason=ans.get('reason'), next='ask_user')
    return out


def do_regulatory_status(session, deps, product, assertion, reference=None):
    from ..verify.claims import regulatory_claim
    n = sum(1 for s in session.steps if s.tool == 'regulatory_status' and s.kind == 'action')
    claim = regulatory_claim(f'R{n}', product, assertion, reference)
    r = deps.check_regulatory(claim)
    out = {'claim': claim.text, 'status': r.status, 'reason': r.reason, 'as_of': r.as_of,
           'decided_by': 'code (FDA tables)'}
    session.add_evidence(f'regulatory:{product}:{assertion}' + (f':{reference}' if reference else ''),
                         kind='regulatory', claim=claim.text, status=r.status, reason=r.reason, as_of=r.as_of)
    return out


def _screen(session, rows):
    """Phase 11.3: documents with instruction-like text are left out before the model sees them; a gap says so."""
    from ..guardrails.injection import screen_rows
    clean, flagged = screen_rows(rows)
    known = getattr(session, '_injection_flagged', set())
    new = [f for f in flagged if f['id'] not in known]
    if new:
        session._injection_flagged = known | {f['id'] for f in new}
        session.add_gap('evidence_screen', 'Left out (instruction-like text in a retrieved document): '
                        + ', '.join(f"{f['id']} ({'/'.join(f['patterns'])})" for f in new))
    return clean, flagged


def do_search_evidence(session, deps, query, family=None, indications=None, k=8):
    family = family or (session.resolved or {}).get('family')
    if session.already_tried(query):
        return {'status': 'ALREADY_TRIED', 'query': query,
                'next': 'reformulate: generic name + suffix, product codes (e.g. CT-P13), synonyms such as '
                        '"transition" or "non-medical switch", or a narrower indication'}
    job = deps.job_status(family) if (deps.job_status and family) else None
    if job and job.get('status') in ('starting', 'running'):
        return {'status': 'INGESTING', 'family': family, 'step': job.get('step'),
                'next': 'evidence for this drug is still loading; report the regulatory facts and the evidence gap'}
    sp = deps.scope_plan(query, family)
    if sp['status'] != 'OK':
        session.record_query(query, n_results=0, note=sp['status'])
        out = {'status': sp['status'], 'query': query, 'message': sp.get('message')}
        if sp['status'] == 'NOT_IN_CORPUS':
            out['next'] = 'ensure_evidence'
        return out
    q_inds = indications or (session.plan or {}).get('indications') or deps.detect_indications(query) or None
    rows = deps.search(query, family=sp['families'], mode='rerank', k=max(1, min(int(k), 15)), per_doc=True,
                       design_weight=True, indication_weight=True, question_indications=q_inds)
    rows, left_out = _screen(session, rows)
    session.record_query(query, n_results=len(rows))
    out = {'status': 'OK' if rows else 'EMPTY', 'query': query, 'families': sp['families'], 'n': len(rows),
           'results': [{'rank': r['rank'], 'source': r['source'],
                        'id': (f"PMID:{r['external_id']}" if r['source'] == 'pubmed' else r['external_id']),
                        'title': _short(r.get('title')), 'design': r.get('design'),
                        'year': str(r.get('published_on') or '')[:4] or None,
                        'indications': r.get('indications')} for r in rows]}
    if not rows:
        out['next'] = ('reformulate: generic name + suffix, product codes, synonyms ("transition", '
                       '"non-medical switch"), or drop the indication')
    return out


MAX_GATHERED = 15


def do_gather_evidence(session, deps, indications=None, k=6):
    """Phase 5.6: the plan's searches per indication and study design in one call, merged per document."""
    plan = session.plan or {}
    family = (session.resolved or {}).get('family')
    job = deps.job_status(family) if deps.job_status else None
    if job and job.get('status') in ('starting', 'running'):
        return {'status': 'INGESTING', 'family': family, 'step': job.get('step')}
    if not deps.coverage([family]).get(family):
        return {'status': 'NOT_IN_CORPUS', 'family': family, 'next': 'ensure_evidence'}
    from ..indications import LABEL
    labels = dict(LABEL)
    inds = list(indications or plan.get('indications') or [])
    if not inds and deps.family_indications:
        fi = deps.family_indications(family)
        inds = [i['key'] for i in fi.get('approved', [])]
        labels.update({i['key']: i['label'] for i in fi.get('approved', []) + fi.get('studied', [])})
    queries = [q for q in fanout_queries(plan, inds, labels)
               if not (session.already_tried(q['query']) or session.already_tried(q['query'], tool='gather_evidence'))]
    merged, runs = {}, []
    for q in queries:
        ind = [q['why'].split(':', 1)[1]] if q['why'].startswith('indication:') else (plan.get('indications') or None)
        rows = deps.search(q['query'], family=[family], mode='rerank', k=k, per_doc=True, design_weight=True,
                           indication_weight=True, question_indications=ind)
        rows, _ = _screen(session, rows)
        session.record_query(q['query'], tool='gather_evidence', n_results=len(rows), note=q['why'])
        runs.append({'query': q['query'], 'why': q['why'], 'n': len(rows)})
        for r in rows:
            key = f"PMID:{r['external_id']}" if r['source'] == 'pubmed' else r['external_id']
            m = merged.setdefault(key, {'id': key, 'source': r['source'], 'title': _short(r.get('title')),
                                        'design': r.get('design'), 'year': str(r.get('published_on') or '')[:4] or None,
                                        'indications': r.get('indications'), 'best_rank': r['rank'], 'found_by': []})
            m['best_rank'] = min(m['best_rank'], r['rank'])
            m['found_by'].append(q['why'])
    docs = sorted(merged.values(), key=lambda d: (-len(d['found_by']), d['best_rank']))[:MAX_GATHERED]
    studies = [d for d in docs if d['source'] == 'pubmed']
    by_design, by_ind = {}, {}
    for d in studies:
        by_design[d['design'] or 'other'] = by_design.get(d['design'] or 'other', 0) + 1
        for i in d.get('indications') or []:
            by_ind[i] = by_ind.get(i, 0) + 1
    missing = [i for i in inds[:4] if not any(i in (d.get('indications') or []) for d in studies)]
    product_ev = product_evidence_for(session, deps, family, plan)
    return {'status': 'OK' if docs else 'EMPTY', 'family': family, 'queries': runs, 'n_documents': len(docs),
            'documents': docs, 'coverage': {'by_design': by_design, 'by_indication': by_ind,
                                            'indications_without_studies': missing},
            **({'product_evidence': product_ev} if product_ev else {}),
            'next': 'pick up to 5 studies (mix of designs and indications) and call extract_and_verify with '
                    'study_ids; product_evidence lists studies whose text names a product (brand, development code '
                    'or proper name): include one for a product that has no other study; '
                    'search_evidence for anything still missing'}


def product_evidence_for(session, deps, family, plan):
    """D1 (Phase 8.0): studies in the evidence store whose text names each active alternative, by brand, development
    code, EU name or proper name with suffix ($0, code only). Kept in memory for the Phase 8 product score; a product
    no abstract names gets LOW_RELEVANCE (an evidence gap, not a negative finding)."""
    alts = [a for a in (plan.get('alternatives') or []) if a.get('active') and a.get('brand')]
    if not alts or not deps.product_evidence:
        return None
    if getattr(session, '_products', None) is None:
        try:
            session._products = deps.product_evidence(
                family, [{'brand': a['brand'], 'proper_name': a.get('generic_name')} for a in alts])
        except Exception as e:                                   # a lookup failure is a gap, not a crash
            session._products = {}
            session.add_gap('clinical_evidence', f'Product-name evidence lookup failed: {type(e).__name__}: {e}')
        if session._products:
            session.add_evidence('product_evidence', kind='code',
                                 counts={b: v['n_studies'] for b, v in session._products.items()})
        from ..product_codes import missing                     # D23: no development codes on file
        gone = missing([a['brand'] for a in alts])
        if gone:
            session.add_gap('clinical_evidence', 'No development codes or EU names on file for ' + ', '.join(gone)
                            + ': studies that name them only by code are not credited to them (add them to '
                            'switchagent/product_codes.py)')
    return {b: {'n_studies': v['n_studies'], 'top': [h['study_id'] for h in v['studies'][:3]],
                **({'flag': v['flag']} if v.get('flag') else {})} for b, v in (session._products or {}).items()} or None


def do_extract_and_verify(session, deps, question, family=None, indications=None, study_ids=None):
    family = family or (session.resolved or {}).get('family')
    q_inds = indications or (session.plan or {}).get('indications') or None
    rows = None
    if study_ids:
        rows = deps.fetch_studies(family, list(study_ids)[:5])
        if not rows:
            return {'status': 'NOT_FOUND', 'message': f'none of {list(study_ids)[:5]} is a {family} study abstract '
                                                     'in the evidence store'}
    res = deps.extract_for_question(question, family=family, selected_indications=q_inds,
                                    **({'rows': rows} if rows is not None else {}))
    session.record_query(question, tool='extract_and_verify', n_results=len(res.get('studies') or []))
    tot = res.get('totals') or {}
    spend = float(tot.get('est_cost_usd') or 0) + float(tot.get('verify_est_cost_usd') or 0)
    vinfo = res.get('verification') or {}
    session.add_cost(int(tot.get('input_tokens') or 0) + int(vinfo.get('input_tokens') or 0),
                     int(tot.get('output_tokens') or 0) + int(vinfo.get('output_tokens') or 0), spend)
    if res.get('status') != 'OK':
        out = {'status': res.get('status'), 'message': res.get('message')}
        if res.get('status') == 'NOT_IN_CORPUS':
            out['next'] = 'ensure_evidence'
        return out
    studies, send_backs = [], []
    for s in res.get('studies') or []:
        ver = s.get('verification') or {}
        counts = {}
        for f, v in ver.items():
            counts[v['status']] = counts.get(v['status'], 0) + 1
            if v.get('next_action') in NEEDS_ACTION:
                send_backs.append({'study': s['study_id'], 'field': f, 'status': v['status'],
                                   'next_action': v['next_action'], 'reason': _short(v.get('reason'), 400)})
        fields = {}
        for f, fv in (s.get('fields') or {}).items():
            val = fv.get('value') if isinstance(fv, dict) else fv
            if val in (None, 'not reported'):
                continue
            vf = ver.get(f) or {}
            fields[f] = {'value': val, 'verdict': vf.get('status')}
            if vf.get('status') == 'PARTIAL' and vf.get('reason'):
                fields[f]['qualifier'] = _short(vf['reason'], 300)          # shown beside the value
        dfield = (s.get('fields') or {}).get('design')
        dver = ver.get('design') or {}
        des = resolve_design(dfield.get('value') if isinstance(dfield, dict) else dfield, dver.get('status'),
                             s.get('design_tag'), _short(dver.get('reason'), 300) if dver.get('reason') else None)
        session.add_evidence(s['study_id'], kind='study', extraction_id=s.get('extraction_id'), title=s.get('title'),
                             origin=s.get('origin'), verdicts=counts, design=des['design'],
                             design_source=des['source'], design_conflict=des['conflict'])
        session._studies[s['study_id']] = study_detail(s, des)            # memory: the claim pack (8.1)
        st = {'study': s['study_id'], 'title': _short(s.get('title')), 'origin': s.get('origin'),
              'verdicts': counts, 'fields': fields, 'design': des['design']}
        if des['conflict']:
            st['design_conflict'] = (f"PubMed lists it as {des['conflict']['pubmed_type']}; the abstract-based "
                                     f"design is {des['conflict']['extractor']} ({des['conflict']['extractor_verdict']}); "
                                     f"using {des['design']}")
        studies.append(st)
    return {'status': 'OK', 'question': question, 'n_studies': len(studies), 'studies': studies,
            'send_backs': send_backs, 'cost_usd': round(spend, 4), 'skipped': len(res.get('skipped') or [])}


def study_detail(s, des):
    """One extracted and verified study as the claim pack needs it: every reported field with its quote and the
    Verifier's status and reason, plus the one design chosen by the D9 rule."""
    ver = s.get('verification') or {}
    fields = {}
    for f, fv in (s.get('fields') or {}).items():
        val = fv.get('value') if isinstance(fv, dict) else fv
        if val in (None, 'not reported'):
            continue
        v = ver.get(f) or {}
        fields[f] = {'value': val, 'quote': fv.get('quote') if isinstance(fv, dict) else None,
                     'status': v.get('status'), 'reason': v.get('reason')}
    return {'study_id': s['study_id'], 'title': s.get('title'), 'url': s.get('url'),
            'published_on': str(s.get('published_on') or '')[:10] or None, 'origin': s.get('origin'),
            'fields': fields, 'design': des}


def do_ensure_evidence(session, deps, family):
    """Phase 5.7: make sure the evidence store covers the resolved drug; if not, start a background ingestion."""
    resolved = (session.resolved or {}).get('family')
    if resolved and family != resolved:
        return {'status': 'REFUSED', 'family': family,
                'reason': f'only the resolved drug ({resolved}) can be loaded in this run'}
    job = deps.job_status(family) if deps.job_status else None
    if job and job.get('status') in ('starting', 'running'):
        session.add_gap('clinical_evidence', f'Evidence for {family} is still loading (started {job.get("started")}).')
        return {'status': 'INGESTING', 'family': family, 'step': job.get('step'),
                'next': 'report the regulatory facts and the evidence gap now; re-run when loading has finished'}
    cov = deps.coverage([family]).get(family, 0)
    if cov:
        out = {'status': 'PRESENT', 'family': family, 'documents': cov}
        if job and job.get('status') == 'insufficient':
            out['warning'] = f"last loading was below minimum coverage: {job.get('error')}"
        return out
    if job and job.get('status') == 'failed':
        session.add_gap('clinical_evidence', f"Loading evidence for {family} failed: {job.get('error')}")
        return {'status': 'FAILED', 'family': family, 'error': job.get('error'), 'log': job.get('log'),
                'next': 'report the gap; a person should check the log before retrying'}
    if not deps.job_start:
        session.add_gap('clinical_evidence', f'No evidence for {family} in the evidence store.')
        return {'status': 'MISSING', 'family': family, 'documents': 0}
    job = deps.job_start(family)
    if job.get('status') == 'busy':
        session.add_gap('clinical_evidence', f"No evidence for {family} yet; another drug ({job.get('running')}) "
                                             'is loading.')
        return {'status': 'BUSY', 'family': family, 'running': job.get('running'),
                'next': 'report the gap; only one drug is loaded at a time'}
    session.add_gap('clinical_evidence', f'Evidence for {family} is loading in the background (PubMed, trials, '
                                         'labels, embeddings: several minutes).')
    return {'status': 'STARTED', 'family': family, 'log': job.get('log'),
            'next': 'report the regulatory facts and the evidence gap now; re-run the question when loading has '
                    'finished'}


# ------------------------------------------------------------------ Phase 6 calculator tools
CALC_SECTION = {'entry_timing': 'patent_timing', 'savings_scenarios': 'cost_analysis', 'state_rules': 'state_rules',
                'benchmark_prices': 'cost_analysis'}


def _ctx(session):
    r, p = session.resolved or {}, session.plan or {}
    return r.get('family'), r.get('path'), p.get('reference')


def compact_entry(e):
    future = [b for b in e.get('barriers', []) if not b.get('expired')]
    out = {k: e.get(k) for k in ('status', 'summary', 'estimate', 'sources', 'as_of', 'reference')}
    out['barriers_running'] = [{k: b[k] for k in ('date', 'kind', 'label')} for b in future[:6]]
    if len(future) > 6:
        out['barriers_running'].append({'more': len(future) - 6})
    for k in ('generics', 'biosimilars', 'first_generic_exclusivity', 'first_interchangeable_exclusivity',
              'other_351a_products'):
        if e.get(k):
            out[k] = e[k]
    if out.get('biosimilars', {}).get('listed_in_ndc_directory'):
        out['biosimilars'] = dict(out['biosimilars'], listed_in_ndc_directory=[
            f"{x['product']} {x['since']}" for x in out['biosimilars']['listed_in_ndc_directory']])
    out['caveats'] = e.get('caveats', [])
    return out


def compact_savings(sv):
    a = sv.get('assumptions') or {}
    q = a.get('annual_quantity_per_patient') or {}
    res = []
    for x in sv.get('results', []):
        r = {'alternative': x['alternative'], 'reference_price': round(x['reference_price']['mid'], 4),
             'alternative_price': round(x['alternative_price']['mid'], 4),
             'ndcs': x['alternative_price'].get('n_ndcs')}
        if 'range' in x:
            r.update(per_patient_year_at_benchmark=x['per_patient_year_at_benchmark'], range=x['range'],
                     break_even_discount=x['discount_needed_to_break_even'])
            for k in ('reference_cost_per_patient_year', 'alternative_cost_per_patient_year',
                      'per_patient_year_by_discount'):
                if k in x:
                    r[k] = x[k]
        res.append(r)
    return {'source': sv.get('source'), 'price_label': sv.get('price_label'), 'as_of': sv.get('as_of'),
            'compared_per': sv.get('compared_per'), 'reference': sv.get('reference'),
            'assumptions': {'patients': a.get('patients'), 'conversion_rates': a.get('conversion_rates'),
                            'contract_discounts': a.get('contract_discounts'),
                            'switch_back': a.get('switch_back') or None,
                            'switch_back_sources': a.get('switch_back_sources'),
                            'switch_back_definition': a.get('switch_back_definition') if a.get('switch_back') else None,
                            'annual_quantity': f"{q.get('amount')} {q.get('unit') or ''} ({q.get('basis')})".strip(),
                            'defaults_status': a.get('defaults_status')},
            'results': res, 'gaps': sv.get('gaps', [])}


def compact_rule(r):
    return {'state': r['state'], 'substitution': r['substitution'],
            'prescriber_can_block': r['prescriber_can_block'], 'patient_can_refuse': r['patient_can_refuse'],
            'prescriber_notice': _short(r.get('prescriber_notice'), 160), 'notice_days': r.get('notice_days'),
            'citation': r['statute_citation'], 'as_of': str(r['as_of'])}


def _calc_failed(session, name, e):
    session.add_gap(CALC_SECTION[name], f'{name} failed: {type(e).__name__}: {str(e)[:160]}')
    return {'status': 'ERROR', 'error': f'{type(e).__name__}: {str(e)[:200]}', 'section': CALC_SECTION[name]}


def do_entry_timing(session, deps, brand=None):
    family, path, ref = _ctx(session)
    if not deps.entry_timing:
        session.add_gap('patent_timing', 'Entry-timing calculator not available in this run.')
        return {'status': 'UNAVAILABLE'}
    e = deps.entry_timing(family, path, typed=brand or ref)
    out = dict(compact_entry(e), status=e.get('status'))
    session.add_evidence('calculator:entry_timing', kind='calculator', status=e.get('status'),
                         summary=e.get('summary'), estimate=e.get('estimate'), sources=e.get('sources'))
    return out


def do_benchmark_prices(session, deps, setting='auto'):
    family, path, ref = _ctx(session)
    if not deps.benchmark_prices:
        return {'status': 'UNAVAILABLE'}
    from ..calculator.savings import product_prices
    bp = deps.benchmark_prices(family, path, ref, setting)
    prices, skipped = product_prices(bp.get('rows', []), per='tablet' if path == 'small_molecule' else 'drug_unit')
    items = [{'product': (k if isinstance(k, str) else f'{k[0]} {k[1]}'), 'role': v['role'], 'unit': v['unit'],
              'low': round(v['low'], 4), 'mid': round(v['mid'], 4), 'high': round(v['high'], 4), 'ndcs': v['n_ndcs']}
             for k, v in sorted(prices.items(), key=lambda kv: str(kv[0]))]
    return {'status': 'OK' if items else 'NO_PRICES', 'source': bp.get('source'), 'price_label': bp.get('label'),
            'as_of': bp.get('as_of'), 'prices': items[:20], 'not_converted': len(skipped)}


def do_savings_scenarios(session, deps, setting='auto', switch_back=None, switch_back_sources=None):
    family, path, ref = _ctx(session)
    if not deps.savings_scenarios:
        session.add_gap('cost_analysis', 'Savings calculator not available in this run.')
        return {'status': 'UNAVAILABLE'}
    if switch_back:
        studies = {k for k, v in session.evidence.items() if v.get('kind') == 'study'}
        srcs = [s if str(s).startswith('PMID:') else f'PMID:{s}' for s in (switch_back_sources or [])]
        if not srcs or not set(srcs) <= studies or not all(0 <= float(x) < 1 for x in switch_back):
            return {'status': 'REFUSED', 'reason': 'switch_back rates (fractions between 0 and 1) need '
                    'switch_back_sources: PMIDs of studies extracted and verified in this run',
                    'verified_studies': sorted(studies)}
    sv = deps.savings_scenarios(family, path, ref, setting=setting, switch_back=list(switch_back or []) or None)
    if switch_back:
        sv.setdefault('assumptions', {})['switch_back_sources'] = srcs
    out = dict(compact_savings(sv), status='OK' if sv.get('results') else 'NO_SCENARIO')
    if switch_back and getattr(session, '_calc', None):
        session._calc['savings_scenarios'] = out          # the claim pack (8.1) uses the latest scenarios
    session.add_evidence('calculator:savings_scenarios', kind='calculator', status=out['status'],
                         source=sv.get('source'), as_of=sv.get('as_of'), n_results=len(sv.get('results', [])),
                         switch_back=list(switch_back or []))
    for g in sv.get('gaps', []):
        if g.startswith('No ') or 'not applied' in g:
            # Not a missing section: the cost analysis is present, these are its missing inputs (the 6.7 runs read
            # 'cost_analysis' gaps as the whole section being open)
            session.add_gap('cost_inputs', g)
    return out


def do_state_rules(session, deps, state=None):
    family, path, ref = _ctx(session)
    if not deps.state_rules:
        session.add_gap('state_rules', 'State rules not available in this run.')
        return {'status': 'UNAVAILABLE'}
    from ..calculator.state_rules import APPLIES
    rows = deps.state_rules(APPLIES.get(path), state)
    if not rows:
        session.add_gap('state_rules', f"No approved state rule for {state or 'any state'} ({APPLIES.get(path)}).")
        return {'status': 'NO_RULES', 'state': state, 'covered_states': ['PA', 'NY', 'CA', 'TX', 'FL']}
    session.add_evidence('calculator:state_rules' + (f':{state.upper()}' if state else ''), kind='calculator',
                         status='OK', states=[r['state'] for r in rows])
    return {'status': 'OK', 'applies_to': APPLIES.get(path), 'rules': [compact_rule(r) for r in rows],
            'note': 'author-approved rows; each cites its statute and as-of date'}


PLANNED_CALCULATORS = (('entry_timing', do_entry_timing), ('savings_scenarios', do_savings_scenarios),
                       ('state_rules', do_state_rules))


def run_planned_calculators(session, deps) -> dict:
    """Phase 6.6: the calculator results every dossier needs, run by code with the plan ($0, no model step)."""
    out = {}
    for name, fn in PLANNED_CALCULATORS:
        try:
            out[name] = fn(session, deps)
        except Exception as e:  # noqa: BLE001 - a calculator failure becomes a gap, never a failed run
            out[name] = _calc_failed(session, name, e)
    return out


# ------------------------------------------------------------------ argument schemas (what the model sees)
class ResolveArgs(BaseModel):
    name: str = Field(description='Drug name as typed: brand or generic, e.g. "Remicade" or "infliximab".')
    family: Optional[str] = Field(None, description='Only to confirm a candidate the user picked: its family.')
    path: Optional[Literal['biologic', 'small_molecule']] = Field(None, description='Only with family.')


class RegulatoryArgs(BaseModel):
    product: str = Field(description='Product name, e.g. "Inflectra" or "Lipitor".')
    assertion: Literal['interchangeable', 'biosimilar_of', 'licensed', 'ab_rated_generic'] = Field(
        description='What to check. ab_rated_generic is for small-molecule brands (Orange Book).')
    reference: Optional[str] = Field(None, description='Reference product for interchangeable / biosimilar_of.')


class SearchArgs(BaseModel):
    query: str = Field(description='Search question for the evidence store (PubMed abstracts, labels, trials).')
    family: Optional[str] = Field(None, description='Drug family filter; defaults to the resolved drug.')
    indications: Optional[list[str]] = Field(None, description='Indication keys to favour, e.g. ["ra", "ibd"].')
    k: int = Field(8, description='Number of documents to return (1-15).')


class ExtractArgs(BaseModel):
    question: str = Field(description='What the evidence is for; without study_ids its top 5 study abstracts are used.')
    study_ids: Optional[list[str]] = Field(None, description='Up to 5 PMIDs to extract and verify, e.g. picked '
                                           'from gather_evidence ("PMID:28502609").')
    family: Optional[str] = Field(None, description='Drug family filter; defaults to the resolved drug.')
    indications: Optional[list[str]] = Field(None, description='Indication keys to favour.')


class GatherArgs(BaseModel):
    indications: Optional[list[str]] = Field(None, description='Indication keys to cover; default: the user\'s '
                                             'selection, else the drug\'s label-approved indications (max 4).')


class EnsureArgs(BaseModel):
    family: str = Field(description='Canonical drug family, e.g. "adalimumab".')


class EntryArgs(BaseModel):
    brand: Optional[str] = Field(None, description='Reference brand to time entry against; default: the plan\'s '
                                 'reference.')


class PricesArgs(BaseModel):
    setting: Literal['auto', 'part_b', 'nadac'] = Field('auto', description='auto: Medicare Part B payment limits '
                                                        'for IV-only drugs, otherwise NADAC.')


class SavingsArgs(BaseModel):
    setting: Literal['auto', 'part_b', 'nadac'] = Field('auto', description='Price source, as for benchmark_prices.')
    switch_back: Optional[list[float]] = Field(None, description='Switch-back / discontinuation rates after '
                                               'switching (fractions, e.g. [0.05, 0.12]) taken from VERIFIED study '
                                               'values in this run.')
    switch_back_sources: Optional[list[str]] = Field(None, description='PMIDs of the extracted and verified studies '
                                                     'the switch_back rates come from (required with switch_back).')


class StateArgs(BaseModel):
    state: Optional[str] = Field(None, description='Two-letter state code (PA, NY, CA, TX or FL); default: all five.')


SPECS = {
    'resolve_drug': (do_resolve_drug, ResolveArgs,
                     'Resolve a drug name to its canonical family, path (biologic or small molecule) and FDA '
                     'alternatives, set the plan, and run the planned regulatory checks (results in '
                     'regulatory_results). Call this first. If the answer is NEEDS_CONFIRMATION or '
                     'NOT_FOUND, stop and ask the user; never pick a candidate yourself.'),
    'regulatory_status': (do_regulatory_status, RegulatoryArgs,
                          'Check one regulatory fact (interchangeable, biosimilar_of, licensed, ab_rated_generic) '
                          'against the latest loaded FDA Purple/Orange Book. Decided by code; cite its as_of month.'),
    'gather_evidence': (do_gather_evidence, GatherArgs,
                        'Run the planned evidence searches in one call: the plan\'s queries, one per indication and '
                        'one per study design (randomized, real-world). Returns the documents merged and a coverage '
                        'summary (by design, by indication, indications without studies). Use it before '
                        'extract_and_verify.'),
    'search_evidence': (do_search_evidence, SearchArgs,
                        'Search the evidence store for switching studies. Returns ranked documents (no extraction). '
                        'If EMPTY or ALREADY_TRIED, reformulate; if NOT_IN_CORPUS, call ensure_evidence.'),
    'extract_and_verify': (do_extract_and_verify, ExtractArgs,
                           'Extract structured facts from up to 5 study abstracts (study_ids, or the top 5 for the '
                           'question) and grade each field with the Verifier. Returns per-field values with verdicts and send_backs (fields '
                           'to re-search, drop or flag). Costs money unless results are stored.'),
    'ensure_evidence': (do_ensure_evidence, EnsureArgs,
                        'Check that the evidence store covers the resolved drug; if it does not, start loading it '
                        'in the background (several minutes; one drug at a time). STARTED or INGESTING means: '
                        'report the regulatory facts and the evidence gap now.'),
    'entry_timing': (do_entry_timing, EntryArgs,
                     'Earliest generic / biosimilar entry from the FDA books and NDC Directory: status, a date range '
                     'with its driving barrier, running barriers and caveats. Already run by resolve_drug '
                     '(calculator_results); call only for another reference brand.'),
    'benchmark_prices': (do_benchmark_prices, PricesArgs,
                         'Benchmark price per product (per mg / unit, or per tablet of the same strength) from one '
                         'source (Medicare Part B payment limits or NADAC), with source and date.'),
    'savings_scenarios': (do_savings_scenarios, SavingsArgs,
                          'Savings range per alternative (100 patients; conversion 50/75/90%; discounts 0-30%; '
                          'unvalidated defaults, always stated). Already run by resolve_drug; call again only to add '
                          'switch-back rates from verified studies (with their PMIDs) or to change the price source.'),
    'state_rules': (do_state_rules, StateArgs,
                    'Author-approved state substitution rules for this drug type (PA, NY, CA, TX, FL), each with its '
                    'statute and as-of date. Already run by resolve_drug for all five states.'),
}


def compact(obs: dict) -> dict:
    """What is stored for an observation: the status and counts always survive (the model sees the full text)."""
    out = dict(obs)
    if isinstance(out.get('studies'), list):
        out['studies'] = [{k: s.get(k) for k in ('study', 'origin', 'verdicts')} for s in out['studies']]
    if isinstance(out.get('documents'), list):
        out['documents'] = [{k: d.get(k) for k in ('id', 'design', 'found_by')} for d in out['documents']]
    if isinstance(out.get('results'), list) and all(isinstance(r, dict) and 'rank' in r for r in out['results']):
        out['results'] = [{k: r.get(k) for k in ('rank', 'id', 'design')} for r in out['results']]
    if isinstance(out.get('rules'), list):
        out['rules'] = [f"{r['state']}: {r['substitution']}" for r in out['rules']]
    if isinstance(out.get('calculator_results'), dict):
        out['calculator_results'] = {k: {kk: v.get(kk) for kk in ('status', 'summary', 'source', 'as_of') if v.get(kk)}
                                     for k, v in out['calculator_results'].items()}
    if isinstance(out.get('barriers_running'), list):
        out['barriers_running'] = len(out['barriers_running'])
    if isinstance(out.get('alternatives'), list) and len(out['alternatives']) > 4:
        out['alternatives'] = out['alternatives'][:4] + [{'more': len(obs['alternatives']) - 4}]
    return out


TOOL_TIMEOUT_S = 60          # Phase 11.4: per tool call; the evidence fan-out and extraction get longer (they batch)
TOOL_TIMEOUTS = {'gather_evidence': 120, 'extract_and_verify': 150}


def _with_timeout(fn, seconds, *a, **kw):
    """Run fn in a worker thread and stop waiting after `seconds` (the thread cannot be killed; it finishes on its
    own and its result is dropped). Raises TimeoutError."""
    import concurrent.futures as cf
    ex = cf.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, *a, **kw)
    try:
        return fut.result(timeout=seconds)
    except cf.TimeoutError:
        raise TimeoutError(seconds) from None
    finally:
        ex.shutdown(wait=False)


def call_tool(session, deps, name, args: dict) -> dict:
    """Run one tool with the session's limits and recording. Returns the observation dict."""
    fn = SPECS[name][0]
    args = {k: v for k, v in (args or {}).items() if v is not None}
    stop = session.stop_reason()
    if stop:
        obs = {'status': 'STOPPED', 'reason': stop, 'next': 'finish now and report what is verified and the gaps'}
        session.add_step('observation', tool=name, summary=obs)
        return obs
    if not session.can_call(name, args):
        obs = {'status': 'RETRY_LIMIT', 'next': 'this exact call already ran the maximum number of times; change '
                                                'the arguments (reformulate) or move on'}
        session.add_step('observation', tool=name, summary=obs)
        return obs
    if name != 'resolve_drug' and not session.resolved and not (name == 'regulatory_status'):
        obs = {'status': 'NOT_RESOLVED', 'next': 'call resolve_drug first; if it needs confirmation, ask the user'}
        session.add_step('observation', tool=name, summary=obs)
        return obs
    session.add_step('action', tool=name, args=args)
    t = time.time()
    try:
        obs = _with_timeout(fn, TOOL_TIMEOUTS.get(name, TOOL_TIMEOUT_S), session, deps, **args)
    except TimeoutError:
        session.add_gap('tool_timeout', f'{name} did not answer within {TOOL_TIMEOUTS.get(name, TOOL_TIMEOUT_S)} s.')
        obs = {'status': 'TIMEOUT', 'error': f'{name} took longer than {TOOL_TIMEOUTS.get(name, TOOL_TIMEOUT_S)} s',
               'next': 'move on; record the section as a gap'}
    except Exception as e:  # noqa: BLE001 - a failed tool becomes an observation and, at worst, a gap
        obs = {'status': 'ERROR', 'error': f'{type(e).__name__}: {str(e)[:200]}',
               'next': 'try a different call, or record the section as a gap'}
    session.add_step('observation', tool=name, summary=compact(obs), ms=int((time.time() - t) * 1000))
    return obs


def make_tools(session, deps: Deps = None):
    """LangChain StructuredTools bound to this session. Each returns the observation as JSON text."""
    from langchain_core.tools import StructuredTool
    deps = deps or Deps.real()
    tools = []
    for name, (_, schema, desc) in SPECS.items():
        def _run(_name=name, **kw):
            return json.dumps(call_tool(session, deps, _name, kw), default=str)
        tools.append(StructuredTool.from_function(func=_run, name=name, description=desc, args_schema=schema))
    return tools
