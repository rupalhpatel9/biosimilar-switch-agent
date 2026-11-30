"""Patient-Fit Screener: products and label facts from Postgres, the interim ranking, and the dossier section.

Privacy: patient factors stay in memory. The model never sees them; code runs the screen after the model's answer
and appends the section to the answer returned to the caller only. The stored session keeps the population-level
answer and a record that a screen ran (no factors, no per-product results).
"""
import re
from collections import defaultdict

from .label_facts import FACTORS, product_signals
from .screen import ALLERGENS, callout, screen

INTERIM_RANKING = 'interim cost ranking (savings per patient-year at benchmark prices; Phase 8 replaces it)'


def _routes(p):
    out = []
    for x in p.get('presentations') or []:
        r = x.get('route') if isinstance(x, dict) else None
        if r:
            out.append(r)
    for f in p.get('dosage_forms') or []:       # small molecules: 'TABLET;ORAL'
        if ';' in f:
            out.append(f.split(';', 1)[1])
    return sorted(set(out))


def products_for(family, path, typed=None):
    """The reference product and every active alternative, each with its label signals."""
    from switchagent import db, resolver
    from switchagent.orchestrator.plan import pick_reference
    if not db.query("SELECT to_regclass('evidence.label_fact') AS t")[0]['t']:
        raise RuntimeError('evidence.label_fact is missing: apply migrations/010_label_facts.sql')
    if not db.query('SELECT 1 FROM evidence.label_fact LIMIT 1'):
        raise RuntimeError('no label facts: run scripts/screener/build_label_facts.py')
    small = path == 'small_molecule'
    fam = resolver.build_family(path, family)
    ref = pick_reference(fam.get('reference_products') or [], typed, small_molecule=small)
    if not ref:
        return []
    products = []
    if small:
        products.append({'name': ref['brand'], 'role': 'reference', 'ref': f"NDA{ref['nda_number']}",
                         'routes': _routes(ref)})
        products.append({'name': 'generic', 'role': 'alternative', 'ref': None, 'routes': _routes(ref)})
    else:
        products.append({'name': ref['brand'] or ref['generic_name'], 'role': 'reference',
                         'ref': f"BLA{ref['bla_number']}", 'routes': _routes(ref)})
        for a in fam.get('alternatives') or []:
            if a.get('active'):
                products.append({'name': a['brand'] or a['generic_name'], 'role': 'alternative',
                                 'ref': f"BLA{a['bla_number']}", 'routes': _routes(a)})
    refs = [p['ref'] for p in products if p['ref']]
    labelled = {r['product_ref'] for r in db.query(
        'SELECT product_ref FROM evidence.product_label WHERE product_ref = ANY(%s)', (refs,))}
    facts = defaultdict(list)
    for r in db.query('SELECT product_ref, factor, signal, section, quote FROM evidence.label_fact '
                      'WHERE product_ref = ANY(%s) ORDER BY fact_id', (refs,)):
        facts[r['product_ref']].append(r)
    for p in products:
        p['signals'] = product_signals(facts.get(p['ref'], []), p['ref'] in labelled)
        p['has_label'] = p['ref'] in labelled
    return products


def _k(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def interim_ranking(savings, products):
    """Alternatives ordered by savings per patient-year at benchmark (best first); unpriced ones after, A-Z.
    Unbranded versions ('Yuflyma (unbranded ...)') count for their brand; tablet strengths for 'generic'."""
    best = {}
    for r in (savings or {}).get('results') or []:
        name = r['alternative'].split(' (')[0]
        name = 'generic' if name.startswith('generic') else name
        v = r.get('per_patient_year_at_benchmark')
        if v is not None:
            best[_k(name)] = max(v, best.get(_k(name), float('-inf')))
    alts = [p['name'] for p in products if p['role'] == 'alternative']
    priced = sorted((a for a in alts if _k(a) in best), key=lambda a: -best[_k(a)])
    return priced + sorted(a for a in alts if _k(a) not in best)


def render(result, co, products):
    """The dossier's 'Patient fit' section (appended by code; never stored)."""
    lines = ['**Patient fit** (screened by code from FDA label text; not stored; professional review required)']
    if not result.get('screened'):
        return '\n'.join(lines + [result.get('note') or 'Not screened.'])
    used = []
    pf = result.get('factors_used') or []
    lines.append('Factors checked: ' + ', '.join(pf) + '. A status is a label check, not a clinical judgement: '
                 '"CLEARS" means no conflict found in the label, never "safe".')
    order = {'FLAGGED': 0, 'REVIEW': 1, 'UNKNOWN': 2, 'CLEARS': 3}
    for name, v in sorted(result['products'].items(), key=lambda kv: (kv[1]['role'] != 'reference',
                                                                       order[kv[1]['status']], kv[0])):
        reasons = '; '.join(f"{c['factor']}: {c['reason']}" for c in v['checks'] if c['status'] != 'CLEARS') \
            or 'no conflict found in the label for the factors given'
        q = next((c['quotes'][0] for c in v['checks'] if c['quotes'] and c['status'] == v['status']), None)
        quote = f' — label: "{q["quote"][:160]}" ({q["section"].replace("_", " ")})' if q else ''
        lines.append(f"- {name}{' (current/reference)' if v['role'] == 'reference' else ''}: **{v['status']}** — "
                     f"{reasons}{quote}")
        used.append(name)
    lines.append(f"Best overall ({co['ranking']}): {co['best_overall'] or 'n/a'}. "
                 f"Best for this patient: {co['best_for_patient'] or 'none clears; pharmacist review needed'}.")
    if co.get('callout'):
        lines.append(co['callout'])
    if co.get('cannot_recommend'):
        lines.append('Cannot be the recommended switch for this patient (FLAGGED): '
                     + ', '.join(co['cannot_recommend']) + '.')
    if result.get('note'):
        lines.append(result['note'])
    missing = [p['name'] for p in products if not p.get('has_label')]
    if missing:
        lines.append('No label loaded (UNKNOWN): ' + ', '.join(missing) + '.')
    return '\n'.join(lines)


def screen_for_session(session, deps):
    """Run the screen for a finished session; returns the section text. Records only that a screen ran."""
    r, p = session.resolved or {}, session.plan or {}
    products = deps.screen_products(r.get('family'), r.get('path'), p.get('reference'))
    result = screen(products, session.patient_factors)
    savings = (getattr(session, '_calc', None) or {}).get('savings_scenarios')
    co = callout(result, interim_ranking(savings, products), INTERIM_RANKING)
    session.add_evidence('screener:patient_fit', kind='screener', status='run', n_products=len(products))
    return render(result, co, products)


__all__ = ['products_for', 'interim_ranking', 'render', 'screen_for_session', 'ALLERGENS', 'FACTORS']
