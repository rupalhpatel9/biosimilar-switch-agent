"""Patient-Fit Screener rules (build guide 5.4; Phase 7.2). Pure functions; no database, no model.

Inputs (memory only, never stored):
  factors = {'allergies': ['latex', 'polysorbate_80', 'polysorbate_20', 'sorbitol'],     # fixed vocabulary
             'prior_reaction': 'Remicade',                                              # a product name, optional
             'setting': 'infusion_center' | 'clinic' | 'home_self_injection'}          # optional
  products = [{'name', 'role': 'reference'|'alternative', 'routes': [...], 'signals': product_signals(...)}]

Per factor:
  allergy   MENTIONED -> FLAGGED; MIXED -> REVIEW (some presentations contain it); EXPLICIT_FREE -> CLEARS;
            NOT_MENTIONED -> REVIEW (decision A: a silent label is not proof); UNKNOWN (no label) -> UNKNOWN
  prior reaction   that product -> FLAGGED; any other product of the same molecule -> REVIEW
  setting   home_self_injection and no presentation for self-administration (every route intravenous) -> REVIEW
A product's status is its worst: FLAGGED > REVIEW > UNKNOWN > CLEARS. Every alternative stays in the comparison,
fit never changes a score, and a FLAGGED product can never be the recommended switch. The wording is "no conflict
found in the label", never "safe".
"""
import re

ALLERGENS = {'latex': 'natural rubber latex', 'polysorbate_80': 'polysorbate 80', 'polysorbate_20': 'polysorbate 20',
             'sorbitol': 'sorbitol (hereditary fructose intolerance)'}
SETTINGS = {'infusion_center', 'clinic', 'home_self_injection'}
ORDER = {'CLEARS': 0, 'UNKNOWN': 1, 'REVIEW': 2, 'FLAGGED': 3}
SELF_ADMIN_ROUTES = ('SUBCUTANEOUS', 'ORAL', 'TOPICAL', 'INHAL', 'NASAL', 'TRANSDERMAL')


def _n(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def validate(factors):
    """Only the fixed vocabulary is accepted (no free text, so no identifiers). Returns cleaned factors."""
    factors = factors or {}
    unknown = set(factors) - {'allergies', 'prior_reaction', 'setting'}
    if unknown:
        raise ValueError(f'unknown patient factors: {sorted(unknown)}')
    allergies = list(dict.fromkeys(factors.get('allergies') or []))
    bad = [a for a in allergies if a not in ALLERGENS]
    if bad:
        raise ValueError(f'allergies must be from {sorted(ALLERGENS)}; got {bad}')
    setting = factors.get('setting')
    if setting and setting not in SETTINGS:
        raise ValueError(f'setting must be one of {sorted(SETTINGS)}')
    prior = factors.get('prior_reaction')
    if prior is not None and (not isinstance(prior, str) or len(prior) > 60):
        raise ValueError('prior_reaction must be a product name')
    return {'allergies': allergies, 'prior_reaction': prior or None, 'setting': setting or None}


def _allergy(product, allergen):
    s = product['signals'].get(allergen, {'signal': 'UNKNOWN', 'quotes': []})
    label = ALLERGENS[allergen]
    sig = s['signal']
    status, text = {
        'MENTIONED': ('FLAGGED', f'label states the product contains or may contain {label}'),
        'MIXED': ('REVIEW', f'label says some presentations contain {label} and others do not; '
                            f'choose a presentation free of it'),
        'EXPLICIT_FREE': ('CLEARS', f'label states it is free of {label}: no conflict found'),
        'NOT_MENTIONED': ('REVIEW', f'label does not mention {label}; absence is not proof (check device parts '
                                    f'and the package insert)'),
        'UNKNOWN': ('UNKNOWN', f'no label loaded for this product; {label} could not be checked'),
    }[sig]
    return {'factor': allergen, 'status': status, 'signal': sig, 'reason': text,
            'quotes': [q for q in s.get('quotes', []) if sig != 'NOT_MENTIONED'][:3]}


def screen(products, factors):
    """Fit per product. Returns {'screened': bool, 'products': {name: {...}}, 'note': ...}."""
    f = validate(factors)
    if not (f['allergies'] or f['prior_reaction'] or f['setting']):
        return {'screened': False, 'products': {},
                'note': 'No patient factors given: population-level ranking only.'}
    prior = _n(f['prior_reaction'])
    names = {_n(p['name']) for p in products}
    out = {}
    for p in products:
        checks = [_allergy(p, a) for a in f['allergies']]
        if prior:
            if _n(p['name']) == prior:
                checks.append({'factor': 'prior_reaction', 'status': 'FLAGGED', 'signal': None, 'quotes': [],
                               'reason': f"prior reaction to {p['name']} itself"})
            else:
                checks.append({'factor': 'prior_reaction', 'status': 'REVIEW', 'signal': None, 'quotes': [],
                               'reason': f"prior reaction to {f['prior_reaction']}, a product of the same molecule; "
                                         f"the reaction may be to the molecule rather than the product"})
        if f['setting'] == 'home_self_injection':
            routes = [r.upper() for r in p.get('routes') or []]
            if routes and not any(any(k in r for k in SELF_ADMIN_ROUTES) for r in routes):
                checks.append({'factor': 'setting', 'status': 'REVIEW', 'signal': None, 'quotes': [],
                               'reason': 'no presentation for self-administration (intravenous only); '
                                         'needs an infusion setting'})
        status = max((c['status'] for c in checks), key=ORDER.get, default='CLEARS')
        out[p['name']] = {'status': status, 'role': p.get('role'), 'checks': checks}
    note = None
    if prior and prior not in names:
        note = f"{f['prior_reaction']} is not one of this drug's products; prior reaction treated as same molecule."
    return {'screened': True, 'products': out, 'note': note, 'factors_used': sorted(
        [k for k in ('allergies', 'prior_reaction', 'setting') if f[k]])}


def callout(result, ranking, ranking_label='interim ranking'):
    """'Safest for this patient' (guide 5.4 rule 2) over an ordered list of alternative names.
    Returns {'best_overall', 'best_for_patient', 'callout' (text or None), 'cannot_recommend': [...]}."""
    prods = result.get('products') or {}
    ranked = [r for r in ranking if r in prods]
    flagged = sorted(n for n, v in prods.items() if v['status'] == 'FLAGGED' and v.get('role') != 'reference')
    if not result.get('screened') or not ranked:
        return {'best_overall': ranked[0] if ranked else None, 'best_for_patient': None, 'callout': None,
                'cannot_recommend': flagged, 'ranking': ranking_label}
    leader = ranked[0]
    lead = prods[leader]
    out = {'best_overall': leader, 'best_for_patient': leader if lead['status'] == 'CLEARS' else None,
           'callout': None, 'cannot_recommend': flagged, 'ranking': ranking_label}
    if lead['status'] == 'CLEARS':
        return out
    safer = next((r for r in ranked[1:] if prods[r]['status'] == 'CLEARS'), None)
    why = '; '.join(c['reason'] for c in lead['checks'] if c['status'] == lead['status'])
    if safer:
        pos = ranked.index(safer) + 1
        out['best_for_patient'] = safer
        out['callout'] = (f"Safest for this patient: {safer} (no conflict found in its label for the factors given) "
                          f"instead of {leader} ({lead['status']}: {why}). Trade-off: {safer} is #{pos} of "
                          f"{len(ranked)} in the {ranking_label}, not #1.")
    else:
        out['callout'] = (f"No ranked alternative clears for this patient; {leader} is {lead['status']} ({why}). "
                          f"Pharmacist review needed before any switch.")
    return out
