"""Phase 8.2a: evidence top-up for products near the top (author's choice A, 2026-11-20).

Each run extracts at most 5 studies, picked by the Orchestrator, so a strong product can show an "evidence gap" only
because its trial was not picked. After the Orchestrator finishes, code extracts and verifies the best study that
names each such product:

  - products ranked in the top TOP_K by the product score, labelled "evidence gap", with at least one abstract in the
    store naming them (D1);
  - per product, the first naming study not yet extracted in this run or reused from the store, randomized trials
    first (the D1 list's order);
  - at most MAX_PER_RUN studies per run, in one Extractor + Verifier call (Sonnet 5.5 + Haiku 5.5, the same pipeline,
    stored, so a repeat costs $0);
  - skipped when the run's budget or time limit is reached (recorded as a gap), never counted against the
    Orchestrator's 12 tool calls, and logged as a code step so the run log shows the hand-off.

The product score is then recomputed. A product still without a credited study keeps its "evidence gap" label: the
top-up adds evidence, it never removes a label by itself.
"""
import time

from . import data as SD
from .claims import build_claim_pack
from .product_score import score_products

TOP_K = 6
MAX_PER_RUN = 3


def candidates(scores, products, known, top_k=TOP_K, max_n=MAX_PER_RUN):
    """[(product, study_id)] to extract: one per evidence-gap product in the top top_k, best naming study first."""
    out, taken = [], set(known)
    for r in scores:
        if len(out) >= max_n:
            break
        if r['rank'] > top_k or 'evidence gap' not in r['labels']:
            continue
        for h in (products.get(r['product']) or {}).get('studies') or []:
            if h['study_id'] not in taken:
                out.append((r['product'], h['study_id']))
                taken.add(h['study_id'])
                break
    return out


def topup(session, deps, stored=None, label_products=None, top_k=TOP_K, max_n=MAX_PER_RUN):
    """Run the top-up on a finished Orchestrator session. Returns {'status', 'extracted': [(product, study_id)],
    'cost_usd', 'scores_before'} and leaves the new studies in session._studies."""
    from ..orchestrator.tools import do_extract_and_verify
    if (session.resolved or {}).get('path') != 'biologic':
        return {'status': 'NOT_APPLICABLE', 'extracted': []}          # one generic product: nothing to top up
    family = session.resolved['family']
    stored = stored if stored is not None else SD.stored_studies(family, SD.product_study_ids(session._products))
    pack = build_claim_pack(session, stored_studies=stored, label_products=label_products)
    before = score_products(pack)
    known = set(getattr(session, '_studies', {}) or {}) | set(stored)
    todo = candidates(before, session._products or {}, known, top_k, max_n)
    if not todo:
        return {'status': 'NOTHING_TO_DO', 'extracted': [], 'scores_before': before}
    limit = session.stop_reason()
    if limit in ('stopped_budget', 'stopped_time'):
        session.add_gap('clinical_evidence', f'Evidence top-up skipped ({limit}): '
                        + ', '.join(f'{p} ({s})' for p, s in todo) + ' not extracted.')
        return {'status': 'SKIPPED', 'reason': limit, 'extracted': [], 'scores_before': before}
    spent0, t0 = session.totals['cost_usd'], time.time()
    obs = do_extract_and_verify(session, deps, question='product-specific switching evidence (top-up by code)',
                                family=family, study_ids=[s for _, s in todo])
    cost = round(session.totals['cost_usd'] - spent0, 5)
    session.add_step('system', tool='evidence_topup', args={'study_ids': [s for _, s in todo]},
                     summary={'by': 'code', 'from': 'Synthesizer', 'to': 'Extractor + Verifier',
                              'products': [p for p, _ in todo], 'status': obs.get('status'),
                              'studies': [x.get('study') for x in obs.get('studies') or []], 'cost_usd': cost},
                     ms=int((time.time() - t0) * 1000))
    return {'status': obs.get('status'), 'extracted': todo, 'cost_usd': cost, 'scores_before': before,
            'message': obs.get('message')}
