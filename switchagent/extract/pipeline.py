"""Phase 3.8: question -> evidence search -> structured extraction of the top study abstracts, stored and reused.

  from switchagent.extract.pipeline import extract_for_question
  out = extract_for_question('Is it safe to switch from Remicade to a biosimilar?')

Steps
  1. Scope check (which drug, is it in the store?) - same rules as the search panel.
  2. The accepted search pipeline: hybrid top 50 -> MedCPT rerank + study-design weight + soft indication weight,
     one result per document.
  3. The top K study abstracts (PubMed) are taken in rank order; labels and trial-record chunks are listed but not
     extracted (schema v1 describes a study abstract).
  4. For each abstract: reuse the stored extraction for this schema, prompt, backend and model if there is one;
     otherwise extract it (in parallel) and store it in evidence.extraction.
  5. Verification (Phase 4.6): every extracted study's fields are graded by the Verifier (code checks, then Claude
     Haiku 5.5); stored grades in evidence.verification are reused. Each field gets a status and a next_action.
  6. Cost guard: at most MAX_NEW new extractions per request; every request is logged with tokens and estimated cost
     to reports/extract_costs.jsonl.

Model: EXTRACTOR_BACKEND / CLAUDE_MODEL in .env (default for the pipeline: Claude Sonnet 5.5, chosen in step 3.7).
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from .. import db, indications, scope, search
from . import schema as S
from .backends import get_backend
from .extractor import PROMPT_VERSION, extract, store

ROOT = Path(__file__).resolve().parent.parent.parent
COST_LOG = ROOT / 'reports' / 'extract_costs.jsonl'
TOP_K = 5
MAX_NEW = 5
SEARCH_K = 15          # look a little deeper so labels/trial records in the top ranks do not starve the study list
# USD per million tokens (input, output). Estimates for the cost log only; check current pricing before relying on them.
PRICE = {'claude-sonnet-5-5': (2.0, 10.0), 'claude-haiku-5-5': (0.10, 0.50)}


def _cost(model, tin, tout):
    pin, pout = PRICE.get(model, (0.0, 0.0))
    return round((tin or 0) * pin / 1e6 + (tout or 0) * pout / 1e6, 4)


def _stored(doc_ids, backend):
    if not doc_ids:
        return {}
    rows = db.query('SELECT doc_id, extraction_id, fields, field_status, attempts, input_tokens, output_tokens, '
                    'latency_ms, created_at FROM evidence.extraction WHERE doc_id = ANY(%s) AND schema_version = %s '
                    'AND prompt_version = %s AND backend = %s AND model = %s',
                    (list(doc_ids), S.SCHEMA_VERSION, PROMPT_VERSION, backend.name, backend.model))
    return {r['doc_id']: r for r in rows}


def _log(entry):
    try:
        COST_LOG.parent.mkdir(parents=True, exist_ok=True)
        with COST_LOG.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry, default=str) + '\n')
    except OSError:
        pass


def extract_for_question(question: str, family: str = None, selected_indications: list = None, k: int = TOP_K,
                         max_new: int = MAX_NEW, backend=None, log=None, verify: bool = True,
                         verify_backend=None, rows: list = None) -> dict:
    """rows (Phase 5.6): study rows chosen by the caller (e.g. the Orchestrator's picks from gather_evidence);
    the scope check and search are skipped and those studies are extracted and verified in the given order."""
    t0 = time.time()
    q = (question or '').strip()[:500]
    if not q:
        return {'status': 'EMPTY', 'message': 'empty question', 'studies': []}
    plan = ({'status': 'OK', 'detected': [], 'families': [family] if family else [], 'warnings': [], 'message': None}
            if rows is not None else scope.plan(q, family))
    base = {'query': q, 'status': plan['status'], 'message': plan.get('message'), 'detected': plan['detected'],
            'families': plan['families'], 'warnings': plan['warnings'], 'studies': [], 'skipped': []}
    if plan['status'] != 'OK':
        return base
    found = indications.detect(q)
    q_inds = selected_indications or found or None
    if rows is None:
        rows = search.search(q, family=plan['families'], mode='rerank', k=SEARCH_K, per_doc=True, design_weight=True,
                             indication_weight=True, question_indications=q_inds)
    from ..guardrails.injection import screen_rows
    rows, flagged = screen_rows(rows)                   # Phase 11.3: instruction-like text never reaches a model
    studies = [r for r in rows if r['source'] == 'pubmed'][:k]
    base['skipped'] = [{'rank': r['rank'], 'source': r['source'], 'external_id': r['external_id'], 'title': r['title'],
                        'why': 'not a study abstract (schema v1 covers abstracts)'}
                       for r in rows if r['source'] != 'pubmed' and r['rank'] <= (studies[-1]['rank'] if studies else 0)]
    base['skipped'] += [{'external_id': f['id'], 'why': 'left out: instruction-like text (' + ', '.join(f['patterns'])
                         + ')'} for f in flagged]
    if not db.query("SELECT to_regclass('evidence.extraction') AS t")[0]['t']:
        return dict(base, status='NOT_READY', message='The extraction table is missing. Apply it once with: '
                    '.venv/bin/python scripts/setup/apply_sql.py migrations/006_extraction.sql')
    backend = backend or get_backend()
    have = _stored({r['doc_id'] for r in studies}, backend)
    todo = [r for r in studies if r['doc_id'] not in have][:max_new]
    over = [r for r in studies if r['doc_id'] not in have][max_new:]

    def _run(r):
        return r['doc_id'], extract(f"PMID:{r['external_id']}", r['title'] or '', r['text'], backend, log=log)

    new = {}
    if todo:
        with ThreadPoolExecutor(max_workers=min(5, len(todo))) as ex:
            for doc_id, res in ex.map(_run, todo):
                new[doc_id] = res
        for r in todo:                                   # store in the main thread
            res = new[r['doc_id']]
            if not res['errors'] or any(v != 'failed_validation' for v in res['status'].values()):
                res['extraction_id'] = store(res, r['doc_id'], r['chunk_id'])
    tin = sum(v['input_tokens'] or 0 for v in new.values())
    tout = sum(v['output_tokens'] or 0 for v in new.values())
    out_studies = []
    for r in studies:
        item = {'rank': r['rank'], 'doc_id': r['doc_id'], 'study_id': f"PMID:{r['external_id']}", 'title': r['title'],
                'url': r['url'], 'published_on': r['published_on'], 'design_tag': r.get('design'),
                'rerank_score': r.get('rerank_score')}
        if r['doc_id'] in have:
            h = have[r['doc_id']]
            item.update(origin='stored', fields=h['fields'], field_status=h['field_status'],
                        stored_at=h['created_at'], cost_usd=0.0)
        elif r['doc_id'] in new:
            res = new[r['doc_id']]
            item.update(origin='new', fields=res['fields'], field_status=res['status'], attempts=res['attempts'],
                        errors=res['errors'], seconds=res['seconds'],
                        cost_usd=_cost(backend.model, res['input_tokens'], res['output_tokens']))
        else:
            item.update(origin='over_limit', fields=None, field_status=None, cost_usd=0.0,
                        note=f'not extracted: more than {max_new} new abstracts in one request')
        out_studies.append(item)
    # Phase 4.6: verify every extracted study (stored verifications are reused); the Verifier only grades.
    vinfo = {'ran': False}
    if verify:
        from ..verify import store as vstore
        if not vstore.table_ready():
            vinfo['note'] = ('Verification skipped: apply migrations/007_verification.sql once with '
                             '.venv/bin/python scripts/setup/apply_sql.py migrations/007_verification.sql')
        else:
            from ..verify.judge import get_verifier_backend
            vb = verify_backend or get_verifier_backend()
            items = []
            for r, it in zip(studies, out_studies):
                ext_id = (have[r['doc_id']]['extraction_id'] if r['doc_id'] in have
                          else (new.get(r['doc_id']) or {}).get('extraction_id'))
                it['extraction_id'] = ext_id
                if ext_id and it.get('fields'):
                    items.append({'extraction_id': ext_id, 'doc_id': r['doc_id'], 'study_id': it['study_id'],
                                  'title': r['title'], 'text': r['text'], 'families': r.get('families') or [],
                                  'fields': it['fields']})
            v = vstore.verify_studies(items, vb)
            for it in out_studies:
                it['verification'] = v['by_extraction'].get(it.get('extraction_id'))
            vs = v['stats']
            vinfo = {'ran': True, 'reused': v['reused'], 'verified': v['verified'], 'backend': v['backend'],
                     'model': v['model'], 'prompt_version': v['prompt_version'],
                     'input_tokens': vs.get('input_tokens', 0), 'output_tokens': vs.get('output_tokens', 0),
                     'est_cost_usd': _cost(v['model'], vs.get('input_tokens'), vs.get('output_tokens')),
                     'errors': vs.get('errors', [])[:3]}
    totals = {'studies': len(out_studies), 'reused': len(have), 'new': len(new), 'over_limit': len(over),
              'input_tokens': tin, 'output_tokens': tout, 'est_cost_usd': _cost(backend.model, tin, tout),
              'verify_reused': vinfo.get('reused', 0), 'verify_new': vinfo.get('verified', 0),
              'verify_est_cost_usd': vinfo.get('est_cost_usd', 0.0),
              'seconds': round(time.time() - t0, 1)}
    _log({'at': datetime.now().isoformat(timespec='seconds'), 'query': q, 'families': plan['families'],
          'backend': backend.name, 'model': backend.model, 'prompt_version': PROMPT_VERSION, **totals,
          'verify': {k: vinfo.get(k) for k in ('ran', 'reused', 'verified', 'model', 'est_cost_usd')},
          'studies': [s['study_id'] + ':' + s['origin'] for s in out_studies]})
    return dict(base, studies=out_studies, totals=totals, verification=vinfo, backend=backend.name, model=backend.model,
                prompt_version=PROMPT_VERSION, schema_version=S.SCHEMA_VERSION, fields=S.FIELDS,
                indications=[{'key': i, 'label': indications.LABEL[i]} for i in (q_inds or [])],
                price_note='Cost is an estimate from token counts at list prices in pipeline.PRICE.')
