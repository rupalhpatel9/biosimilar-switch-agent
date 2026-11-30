"""Phase 8.8: the Synthesizer after the Orchestrator — claim pack, top-up, product score, strategy tree, safety
outputs, writer — and the dossier JSON and its rendering.

Order (each hand-off logged as a code step for the Agents working screen):
  Orchestrator → claim pack (code) → evidence top-up (Extractor + Verifier) → product score (code)
  → strategy tree (Thought generator ⇄ Critic, Beam controller) → safety outputs (code) → Dossier writer → dossier

The stored part is population-level. Patient factors stay in memory: the screener's result, "best for this patient"
and the Patient fit section are added to the returned dossier only, after the population dossier is recorded.
"""
import time

from . import beam as B
from . import critic as K
from . import data as SD
from . import generator as G
from . import writer as W
from .claims import build_claim_pack
from .product_score import class_evidence, score_products
from .safety import safety_outputs
from .topup import topup


def backends(deps):
    """Real backends unless the deps carry test doubles (generator_backend, critic_backend, writer_backend)."""
    def get(name, real):
        b = getattr(deps, name, None)
        return b() if b else real()
    return (get('generator_backend', G.get_generator_backend), get('critic_backend', K.get_critic_backend),
            get('writer_backend', W.get_writer_backend))


def _log(session, frm, to, **info):
    session.add_step('system', tool='handoff', summary=dict({'from': frm, 'to': to}, **info))


def synthesize(session, deps, stored_studies=None):
    """Build the dossier for a finished Orchestrator session. Returns (population_dossier, patient_part or None)."""
    t0 = time.time()
    r = session.resolved or {}
    family, path = r.get('family'), r.get('path')
    gen_b, crit_b, wr_b = backends(deps)
    if stored_studies is None:
        stored_studies = SD.stored_studies(family, None if path == 'small_molecule'
                                           else SD.product_study_ids(getattr(session, '_products', None)))
    try:
        labels = deps.screen_products(family, path, (session.plan or {}).get('reference')) if deps.screen_products else []
    except Exception as e:  # noqa: BLE001 - label facts missing: the product comparison says so
        labels = []
        session.add_gap('product_comparison', f'Label facts unavailable: {type(e).__name__}')
    tu = topup(session, deps, stored=stored_studies, label_products=labels)
    pack = build_claim_pack(session, stored_studies=stored_studies, label_products=labels)
    scores = score_products(pack)
    _log(session, 'Orchestrator', 'Synthesizer', claims=len(pack['claims']),
         citable=sum(c['citable'] for c in pack['claims']), studies=len(pack['studies']),
         topup=[s for _, s in tu.get('extracted', [])], products_scored=len(scores))
    ctx = G.tree_context(pack, scores)
    sent = []

    def live(entry):                     # written as the tree runs, so the UI can show each hand-off live
        to = entry.get('to')
        if not to:                       # the Beam controller passes kept nodes down, or ends the tree
            to = 'Thought generator' if entry.get('kept') and entry.get('level', 0) < B.DEPTH else 'Safety outputs (code)'
        _log(session, entry['agent'], to, **{k: v for k, v in entry.items() if k not in ('agent', 'from', 'to')})
        sent.append((entry['agent'], to))

    tree = B.run_tree(ctx, gen_b, crit_b, on_log=live)
    if not sent or sent[-1] != ('Beam controller', 'Safety outputs (code)'):   # stopped at a limit mid-tree
        _log(session, 'Beam controller', 'Safety outputs (code)', outcome=tree['outcome'], stop=tree.get('stop'))
    session.add_cost(0, 0, tree['cost_usd'])
    safety = safety_outputs(tree, ctx, None)
    from .operational import operational_conditions, patient_conditions
    safety['operational_conditions'] = operational_conditions(ctx, tree.get('best'), labels)    # D17, by code
    wstats = G.new_stats()
    sections = W.write(ctx, G.digest(ctx), tree, safety, scores, wr_b, wstats)
    session.add_cost(0, 0, wstats['cost_usd'])
    _log(session, 'Safety outputs (code)', 'Dossier writer', level=safety['recommendation_level'],
         best=(safety.get('best_overall') or {}).get('node_id'), writer_calls=wstats['calls'],
         writer_failed=[k for k, v in sections.items() if v['flags']])
    dossier = build_dossier(session, pack, scores, tree, safety, sections, wstats, tu, round(time.time() - t0, 1))
    # Phase 12 ablation 3: the exact input the strategy search saw, so a single-pass answer can be given the same
    dossier['tot_input'] = {'digest': G.digest(ctx), 'products': ctx['products'], 'drug': ctx['drug']}
    session.add_step('system', tool='dossier', summary={
        'level': dossier['recommendation']['level'],
        'best': (dossier['recommendation'].get('best_overall') or {}).get('node_id'),
        'cost_usd': dossier['run']['synthesizer_cost_usd'], 'seconds': dossier['run']['synthesizer_seconds']})
    patient = None
    if session.patient_factors:
        from ..screener.screen import screen
        res = screen(labels, session.patient_factors) if labels else {'screened': False, 'products': {}}
        bfp = safety_outputs(tree, ctx, res)['best_for_patient']
        if bfp and bfp.get('product'):
            bfp['conditions'] = patient_conditions(res, bfp['product'])
        patient = {'screen': res, 'best_for_patient': bfp}
        session.add_evidence('screener:patient_fit', kind='screener', status='run', n_products=len(labels))
    return dossier, patient


def build_dossier(session, pack, scores, tree, safety, sections, wstats, tu, seconds):
    claims = {c['id']: c for c in pack['claims']}
    cited = sorted({c for s in sections.values() for c in s['cited_claims']}
                   | set((tree.get('best') or {}).get('cited_claims') or []), key=lambda x: int(x[1:]))
    gs, cs = tree['stats']['generator'], tree['stats']['critic']
    return {
        'schema': 'dossier/v1', 'session_id': session.session_id, 'question': session.question,
        'drug': pack['drug'],
        'recommendation': {'level': safety['recommendation_level'], 'level_reasons': safety['level_reasons'],
                           'outcome': tree['outcome'], 'best_overall': safety['best_overall'],
                           'best_conditions': (tree.get('best') or {}).get('conditions'),
                           'operational_conditions': safety.get('operational_conditions') or [],
                           'lowest_risk': safety['lowest_risk'], 'sensitivity': safety['sensitivity'],
                           'defer_reasons': tree.get('defer_reasons'), 'population_only': True},
        'sections': sections,
        'products': [{k: r.get(k) for k in ('rank', 'product', 'score', 'components', 'labels', 'reasons',
                                            'credited_studies', 'tied_with', 'to_strategy_tree')} for r in scores],
        'class_evidence': class_evidence(pack),
        'strategy_tree': [{k: n.get(k) for k in ('node_id', 'parent', 'level', 'decision', 'scope', 'product', 'mode',
                                                 'status', 'reason', 'note', 'weighted', 'score_runs', 'scores',
                                                 'flags', 'rationale', 'conditions', 'cited_claims', 'tie_with')}
                          for n in tree['tree']],
        'cost_table': [{'alternative': c['subject'], **(c.get('figures') or {}), 'claim': c['id'], 'source': c['source'],
                        'as_of': c['as_of']} for c in pack['claims'] if c['kind'] == 'savings'],
        'state_rules': [dict(c['rule'], claim=c['id']) for c in pack['claims'] if c['kind'] == 'state_rule'],
        'citations': [{k: claims[c].get(k) for k in ('id', 'kind', 'text', 'status', 'source', 'source_url', 'quote',
                                                     'qualifier', 'as_of', 'time_sensitive')} for c in cited if c in claims],
        'gaps': pack['gaps'],
        'labels': {'prices': 'benchmark prices (source and date per row), not acquisition cost; savings defaults '
                             'unvalidated (pharmacist check pending)',
                   'use': 'professional decision support for a P&T committee; pharmacist review and sign-off required'},
        'run': {'engine': tree['engine'], 'tree_seconds': tree['seconds'], 'synthesizer_seconds': seconds,
                'synthesizer_cost_usd': round(tree['cost_usd'] + wstats['cost_usd'] + (tu.get('cost_usd') or 0), 5),
                'calls': {'generator': gs['calls'], 'critic': cs['calls'], 'writer': wstats['calls']},
                'retries': {'generator': gs['retries'], 'critic': cs['retries'], 'writer': wstats['retries']},
                'errors': gs['errors'] + cs['errors'] + wstats['errors'],
                'unresolved': gs['problems'] + cs['problems'] + wstats['problems'],
                'topup': tu.get('extracted', []), 'limits': tree['limits']},
    }


TITLES = {'executive_summary': 'Executive summary', 'regulatory_status': 'Regulatory status',
          'product_comparison': 'Product comparison', 'switch_strategy': 'Switch strategy',
          'clinical_evidence': 'Clinical evidence', 'cost_analysis': 'Cost analysis (benchmark)',
          'state_rules': 'State rules', 'limitations': 'Limitations'}


def render(dossier, patient=None, patient_text=None):
    """Markdown for the CLI and the run view. The Patient fit part is appended only to the returned text."""
    rec = dossier['recommendation']
    best = rec.get('best_overall') or {}
    out = [f"# Switch dossier: {dossier['drug'].get('reference')} ({dossier['drug'].get('family')})",
           f"**Recommendation: {rec['level']}**" + (f" — {'; '.join(rec['level_reasons'])}" if rec['level_reasons'] else ''),
           f"Best overall: {best.get('decision', 'none')}" + (f" (score {best.get('weighted')} of 5)" if best else '')]
    if best.get('tied_with'):
        out.append(f"Tied with: {', '.join(best['tied_with'])} (both go to the committee)")
    for c in rec.get('operational_conditions') or []:
        out.append(f"- Condition (code): {c['text']}" + (f" [{', '.join(c['claims'])}]" if c.get('claims') else ''))
    if rec.get('lowest_risk'):
        out.append(f"Lowest-risk strategy: {rec['lowest_risk']['decision']}")
    if rec.get('sensitivity'):
        out.append('Sensitivity (risk 40%): ' + ('the ranking flips to ' + rec['sensitivity']['winner_decision']
                                                 if rec['sensitivity']['flips'] else 'the winner does not change'))
    out.append(f"_{dossier['labels']['use']}. Prices: {dossier['labels']['prices']}._")
    for k, title in TITLES.items():
        out += ['', f'## {title}', dossier['sections'][k]['text']]
    out += ['', '## Products (score 0-100; patient fit never included)']
    for p in dossier['products']:
        out.append(f"- {p['rank']}. {p['product']}: {p['score']} {p['components']}"
                   + (f" — {', '.join(p['labels'])}" if p['labels'] else ''))
    out += ['', '## Strategy tree']
    for n in dossier['strategy_tree']:
        out.append(f"- {n['node_id']} [{n['status']}] {n.get('weighted')} {n['decision']}"
                   + (f" — {n['reason']}" if n.get('reason') else ''))
    out += ['', '## Citations'] + [f"- {c['id']} ({c['status']}) {c['text'][:160]} {c.get('source_url') or ''}"
                                   for c in dossier['citations']]
    if patient is not None:
        bp = patient.get('best_for_patient') or {}
        out += ['', patient_text or '## Patient fit (screened by code from FDA label text; not stored; '
                                    'professional review required)']
        res = patient.get('screen') or {}
        if not res.get('screened'):
            out.append(res.get('note') or 'The screen could not run: treat every product as UNKNOWN for this patient.')
        for name, v in sorted((res.get('products') or {}).items()):
            why = '; '.join(f"{c['factor']}: {c.get('reason')}" for c in v.get('checks', []) if c['status'] != 'CLEARS')
            out.append(f"- {name}: **{v['status']}**" + (f' — {why}' if why else ' — no conflict found in the label '
                                                                                 '(never "safe")'))
        if bp.get('product'):
            out.append(f"Best for this patient: {bp.get('decision') or bp['product']} ({bp.get('fit_status')})"
                       + (f" — {bp['note']}" if bp.get('note') else ''))
        if bp.get('callout'):
            out.append(f"Safest for this patient: {bp['callout']['gained']}; trade-off: {bp['callout']['traded_off']}")
        if bp.get('never_for_this_patient'):
            out.append(f"Never the recommendation for this patient (FLAGGED): {', '.join(bp['never_for_this_patient'])}")
    else:
        out += ['', 'No patient factors given: population-level ranking only.']
    return '\n'.join(out)
