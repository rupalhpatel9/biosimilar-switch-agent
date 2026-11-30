"""Phase 4.6-4.7: run the Verifier on stored extractions, store the results, and say what should happen next.

  from switchagent.verify.store import verify_studies
  out = verify_studies(items, backend)    # items: [{'extraction_id','doc_id','study_id','title','text','families','fields'}]

Stored results (evidence.verification, migration 007) are reused when they exist for the same extraction, field,
verifier prompt, backend and model, so a study is verified once.

next_action (4.7) is what the Orchestrator (Phase 5) and the reader should do with each claim:
  VERIFIED      accept               use it
  PARTIAL       show_with_qualifier  use it, with the Verifier's reason shown beside it
  UNSUPPORTED   retrieve_more_or_drop look for better evidence; otherwise leave it out
  CONTRADICTED  drop_and_flag        leave it out and tell the pharmacist
  NOT_FOUND     recheck_source       the quote or product is not in the source: re-extract or drop
  any claim the Verifier could not cite -> pharmacist_review
"""
import json
from concurrent.futures import ThreadPoolExecutor

from .. import db
from .claims import Source, fields_to_claims
from .judge import PROMPT_VERSION, verify

NEXT_ACTION = {'VERIFIED': 'accept', 'PARTIAL': 'show_with_qualifier', 'UNSUPPORTED': 'retrieve_more_or_drop',
               'CONTRADICTED': 'drop_and_flag', 'NOT_FOUND': 'recheck_source'}


def next_action(status, flags=()):
    if 'verifier_could_not_cite' in (flags or ()):
        return 'pharmacist_review'
    return NEXT_ACTION.get(status, 'pharmacist_review')


def table_ready() -> bool:
    return bool(db.query("SELECT to_regclass('evidence.verification') AS t")[0]['t'])


def stored(extraction_ids, backend) -> dict:
    """{extraction_id: {field: row}} for this prompt, backend and model."""
    if not extraction_ids:
        return {}
    rows = db.query('SELECT extraction_id, field, status, stage, reason, deciding_words, flags, next_action, created_at '
                    'FROM evidence.verification WHERE extraction_id = ANY(%s) AND prompt_version = %s '
                    'AND backend = %s AND model = %s', (list(extraction_ids), PROMPT_VERSION, backend.name,
                                                         backend.model))
    out = {}
    for r in rows:
        out.setdefault(r['extraction_id'], {})[r['field']] = dict(r)
    return out


def _save(item, results, backend):
    for r in results:
        db.query('INSERT INTO evidence.verification (extraction_id, doc_id, field, claim_text, value, status, stage, '
                 'reason, deciding_words, flags, next_action, prompt_version, backend, model) '
                 'VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s) '
                 'ON CONFLICT (extraction_id, field, prompt_version, backend, model) DO UPDATE SET '
                 'claim_text = EXCLUDED.claim_text, value = EXCLUDED.value, status = EXCLUDED.status, '
                 'stage = EXCLUDED.stage, reason = EXCLUDED.reason, deciding_words = EXCLUDED.deciding_words, '
                 'flags = EXCLUDED.flags, next_action = EXCLUDED.next_action, created_at = now() RETURNING 1',
                 (item['extraction_id'], item['doc_id'], r['field'], r['text'], json.dumps(r['value'], default=str),
                  r['status'], r['stage'], r['reason'], r['deciding_words'], json.dumps(r['flags']),
                  r['next_action'], PROMPT_VERSION, backend.name, backend.model))


def verify_studies(items, backend, max_workers=5) -> dict:
    """Verify each item's reported fields (reusing stored results). Returns {'by_extraction': {extraction_id:
    {field: result}}, 'reused': n, 'verified': n, 'stats': {...}}."""
    items = [i for i in items if i.get('extraction_id') and i.get('fields')]
    have = stored({i['extraction_id'] for i in items}, backend)
    by_ext, todo, reused = {}, [], 0
    for i in items:
        claims = fields_to_claims(i['study_id'], i['fields'], Source(doc_id=i['doc_id'], study_id=i['study_id'],
                                                                      families=i.get('families') or []))
        h = have.get(i['extraction_id'], {})
        if claims and all(c.field in h for c in claims):
            by_ext[i['extraction_id']] = {f: {k: v for k, v in row.items() if k != 'created_at'} | {'origin': 'stored'}
                                          for f, row in h.items()}
            reused += 1
        elif claims:
            todo.append((i, claims))
    stats = {}

    def _run(pair):
        i, claims = pair
        s = {}
        res = verify(claims, i['text'], i.get('title') or '', backend=backend, stats=s)
        for r in res:
            r['next_action'] = next_action(r['status'], r['flags'])
        return i, res, s

    if todo:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(todo))) as ex:
            done = list(ex.map(_run, todo))
        for i, res, s in done:                                   # store in the main thread
            _save(i, res, backend)
            by_ext[i['extraction_id']] = {r['field']: {k: r[k] for k in ('status', 'stage', 'reason', 'deciding_words',
                                                                         'flags', 'next_action')} | {'origin': 'new'}
                                          for r in res}
            for k in ('calls', 'input_tokens', 'output_tokens'):
                stats[k] = stats.get(k, 0) + (s.get(k) or 0)
            stats.setdefault('errors', []).extend(s.get('errors', []))
    return {'by_extraction': by_ext, 'reused': reused, 'verified': len(todo), 'stats': stats,
            'prompt_version': PROMPT_VERSION, 'backend': backend.name, 'model': backend.model}
