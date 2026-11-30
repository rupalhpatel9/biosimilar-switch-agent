"""Phase 8.2: the product score (build guide 5.3), 0-100 per alternative, computed by code from the claim pack ($0).

  evidence 35 · regulatory 25 · cost 25 · availability 15

Patient fit is never part of it. Every point rests on cited claims (claim_ids); a component with nothing to cite
scores 0 and says why ("evidence gap", "cost gap"), so a low score is never mistaken for a negative finding unless a
study reported one ("risk signal").

Evidence (35): a study is credited to a product only when it was extracted and verified as a switching study (its
switch_to and outcome fields are VERIFIED or PARTIAL) and the verified switch_to names the product (brand, code,
EU name or proper name: D1); for a small molecule, switch_to must name a generic. Points per credited study:
design tier (D9) randomized 20 · extension / systematic review / other trial 14 · observational / registry 8 · other 4,
times outcome PASS 1.0 (VERIFIED) or 0.75 (PARTIAL), INCONCLUSIVE 0.5, FAIL 0 (and a risk signal); a verified switching
study with no reported outcome (descriptive real-world use) is still the product's switching evidence, at 0.25 (D20,
2026-11-21: one definition for the product score and the critic). Score: the best study, plus 5 for each further
credited study with an outcome and points (at most +15), capped at 35. Studies that switch to an unnamed
biosimilar count as class evidence for the strategy tree, not for one product.

Regulatory (25): biologic: licensed biosimilar of the reference (FDA table) 15, plus designated interchangeable 10.
Small molecule: AB-rated generic available 25.

Cost (25): saving per patient-year at the benchmark as a share of the reference's cost: 25 x min(1, share / 0.5)
(a 50% saving or more scores full marks; small savings stay small). Costs more at the benchmark: 0 with the
break-even discount. No annual dose set for the drug: the per-unit saving share is used (the same share at an equal
dose; no per-patient-year figure is made up). No benchmark price: 0, "cost gap". Several price rows for one product (branded and unbranded):
the best is used and the others are listed. Small molecule: the smallest share across strengths.

Availability (15): listed in the FDA NDC Directory (biologic) or active A-rated ANDAs (small molecule) 7; a benchmark
price exists (it is traded) 5; two or more NDCs priced 3.
"""
import re

from ..product_codes import mentions, names_for

TIER_POINTS = {3: 20, 2: 14, 1: 8, 0: 4}
OK = ('VERIFIED', 'PARTIAL')
FULL_COST_SHARE = 0.5
MAX_PRODUCTS = 4                    # ToT level 2 takes at most 4 products (guide 5.2)


def _n(t):
    return re.sub(r'[^a-z0-9]', '', (t or '').lower())


def outcome_factor(value, status):
    if value == 'PASS':
        return 1.0 if status == 'VERIFIED' else 0.75
    if value == 'INCONCLUSIVE':
        return 0.5
    return 0.0


def study_records(pack):
    """{study_id: {'switch_to', 'outcome', 'tier', 'design', 'claim_ids', 'title'}} from the pack's study claims."""
    out = {}
    for c in pack['claims']:
        sid = c.get('study_id')
        if not sid:
            continue
        r = out.setdefault(sid, {'study_id': sid, 'claim_ids': [], 'tier': 0, 'design': 'other'})
        if c['kind'] == 'study_design':
            r.update(tier=c.get('tier', 0), design=c.get('design'), design_claim=c['id'])
        elif c['kind'] == 'study_field' and c['field'] in ('switch_to', 'outcome') and c['status'] in OK:
            r[c['field']] = {'value': c['value'], 'status': c['status'], 'claim': c['id']}
    for r in out.values():
        r['claim_ids'] = [x for x in (r.get('design_claim'), (r.get('switch_to') or {}).get('claim'),
                                      (r.get('outcome') or {}).get('claim')) if x]
    return out


def products_of(pack):
    d = pack['drug']
    if d.get('path') == 'small_molecule':
        return [{'product': f"AB-rated generic {d.get('family')}", 'generic': True, 'interchangeable': None}]
    return [{'product': a['brand'], 'proper_name': a.get('generic_name'), 'interchangeable': a.get('interchangeable'),
             'generic': False} for a in d.get('alternatives') or [] if a.get('active') and a.get('brand')]


NO_OUTCOME_FACTOR = 0.25


def _credits(product, studies):
    names = None if product['generic'] else names_for(product['product'], product.get('proper_name'))
    out = []
    for r in studies.values():
        st, oc = r.get('switch_to'), r.get('outcome')
        if not st:
            continue
        val = str(st['value'])
        hit = ('generic' in val.lower()) if product['generic'] else bool(mentions(val, names))
        if hit and oc:
            pts = TIER_POINTS.get(r['tier'], 4) * outcome_factor(oc['value'], oc['status'])
            out.append(dict(r, points=round(pts, 2), outcome_value=oc['value']))
        elif hit:                                   # D20: switched to it, outcome not reported (descriptive)
            pts = TIER_POINTS.get(r['tier'], 4) * NO_OUTCOME_FACTOR
            out.append(dict(r, points=round(pts, 2), outcome_value='NOT_REPORTED',
                            outcome={'value': 'not reported', 'status': 'no outcome'}))
    return sorted(out, key=lambda x: -x['points'])


def evidence_component(product, studies, mention, extracted=()):
    cred = _credits(product, studies)
    labels, ids = [], [i for c in cred for i in c['claim_ids']]
    if not cred:
        n = (mention or {}).get('n_studies')
        why = 'no verified switching study names it'
        if n:
            done = [s for s in (mention or {}).get('study_ids') or [] if s in extracted]
            why += (f' ({n} abstract(s) in the store name it; {len(done)} extracted and verified ('
                    f"{', '.join(done)}) but none is a verified switching study to it)" if done
                    else f' ({n} abstract(s) in the store name it but none was extracted and verified)')
        elif n == 0:
            why += ' (no abstract in the store names it)'
        return 0.0, why, ['evidence gap'], ids + ([mention['claim']] if mention and mention.get('claim') else []), []
    if any(c['outcome_value'] == 'FAIL' for c in cred):
        labels.append('risk signal')
    more = sum(1 for c in cred[1:] if c['points'] > 0 and c['outcome_value'] != 'NOT_REPORTED')  # FAIL: risk label only
    score = min(35.0, cred[0]['points'] + min(15.0, 5.0 * more))
    why = (f"{len(cred)} verified switching stud{'y' if len(cred) == 1 else 'ies'}; best {cred[0]['study_id']} "
           f"({cred[0]['design']}, {cred[0]['outcome_value']} {cred[0]['outcome']['status']}, "
           f"{cred[0]['points']:g} points)")
    return round(score, 1), why, labels, ids, [c['study_id'] for c in cred]


def regulatory_component(product, claims, reference):
    if product['generic']:
        c = next((c for c in claims if c['kind'] == 'regulatory' and c.get('assertion') == 'ab_rated_generic'
                  and c['citable']), None)
        if c and c.get('holds'):
            return 25.0, 'AB-rated generics available (FDA Orange Book)', [], [c['id']]
        return 0.0, 'AB rating not confirmed', ['regulatory gap'], [c['id']] if c else []
    mine = [c for c in claims if c['kind'] == 'regulatory' and _n(c.get('subject')) == _n(product['product'])
            and c['citable']]
    bios = next((c for c in mine if c.get('assertion') == 'biosimilar_of'), None)
    inter = next((c for c in mine if c.get('assertion') == 'interchangeable'), None)
    if not bios or not bios.get('holds'):
        return 0.0, 'licensed-biosimilar status not confirmed by the FDA table', ['regulatory gap'], \
            [c['id'] for c in (bios, inter) if c]
    score, why, labels = 15.0, f'licensed biosimilar of {reference}', []
    if inter and inter.get('holds'):
        score, why = 25.0, why + ', designated interchangeable'
    else:
        labels.append('not interchangeable')
        why += ', not designated interchangeable (prescriber-led switch only)'
    return score, why, labels, [c['id'] for c in (bios, inter) if c]


def _price_rows(product, claims):
    rows = [c for c in claims if c['kind'] == 'savings']
    if product['generic']:
        return [c for c in rows if _n(c['subject']).startswith('generic')]
    return [c for c in rows if _n(c['subject']).startswith(_n(product['product']))]


def cost_component(product, claims):
    rows = _price_rows(product, claims)
    if not rows:
        return 0.0, 'no benchmark price', ['cost gap'], [], None
    shares, per_unit = [], False
    for c in rows:
        f = c.get('figures') or {}
        ref = f.get('reference_cost_per_patient_year')
        shares.append(((f.get('per_patient_year_at_benchmark') or 0) / ref if ref else None, c))
    shares = [s for s in shares if s[0] is not None]
    if not shares:          # no annual dose set: the per-unit share is the same share at an equal dose
        shares = [(c['figures']['unit_saving_share'], c) for c in rows
                  if (c.get('figures') or {}).get('unit_saving_share') is not None]
        per_unit = True
    if not shares:
        return 0.0, 'no annual cost to compare', ['cost gap'], [c['id'] for c in rows], None
    share, c = (min if product['generic'] else max)(shares, key=lambda s: s[0])
    ids = [x['id'] for x in rows]
    if share <= 0:
        be = (c.get('figures') or {}).get('break_even_discount')
        if per_unit:
            return 0.0, f'costs {-share:.1%} more per unit than the reference at the benchmark', \
                ['costs more at benchmark'], ids, share
        return 0.0, (f'costs more than the reference at the benchmark' +
                     (f' unless the discount is at least {be:.1%}' if be is not None else '')), \
            ['costs more at benchmark'], ids, share
    score = 25.0 * min(1.0, share / FULL_COST_SHARE)
    why = (f"saves {share:.1%} per unit at the benchmark ({c['subject']}; no annual dose set, so no per-patient-year "
           "figure)" if per_unit else f"saves {share:.1%} of the reference's annual cost at the benchmark ({c['subject']})")
    if len(rows) > 1:
        why += f'; {len(rows)} price rows, ' + ('smallest saving used' if product['generic'] else 'best used')
    return round(score, 1), why, [], ids, share


def availability_component(product, claims):
    pts, why, ids = 0.0, [], []
    if product['generic']:
        c = next((c for c in claims if c['kind'] == 'availability' and c.get('a_rated_active_andas')), None)
        if c:
            pts += 7
            why.append(f"{c['a_rated_active_andas']} active A-rated ANDAs")
            ids.append(c['id'])
    else:
        c = next((c for c in claims if c['kind'] == 'availability' and _n(c['subject']) == _n(product['product'])), None)
        if c:
            pts += 7
            why.append(f"NDC Directory listing since {c.get('listed_since')}")
            ids.append(c['id'])
    rows = _price_rows(product, claims)
    if rows:
        pts += 5
        why.append('benchmark price exists')
        if sum(r.get('ndcs') or 0 for r in rows) >= 2 or (product['generic'] and c and c.get('a_rated_active_andas', 0) >= 2):
            pts += 3
            why.append('two or more NDCs priced' if not product['generic'] else 'several A-rated sources')
    return pts, '; '.join(why) or 'no listing or price found', ([] if pts else ['availability gap']), ids


def score_products(pack) -> list:
    """Every active alternative with its score, components, reasons, labels and cited claim ids, best first."""
    claims = [c for c in pack['claims'] if c['citable']]
    studies = study_records({'claims': claims})
    mention_claims = {(_n(c['subject'])): dict(n_studies=c.get('n_studies'), claim=c['id'],
                                               study_ids=c.get('study_ids'))
                      for c in claims if c['kind'] == 'product_mentions'}
    extracted = set(pack.get('studies') or [])
    out = []
    for p in products_of(pack):
        ev, ev_why, ev_lab, ev_ids, credited = evidence_component(p, studies, mention_claims.get(_n(p['product'])),
                                                                  extracted)
        rg, rg_why, rg_lab, rg_ids = regulatory_component(p, claims, pack['drug'].get('reference'))
        co, co_why, co_lab, co_ids, share = cost_component(p, claims)
        av, av_why, av_lab, av_ids = availability_component(p, claims)
        out.append({'product': p['product'], 'score': round(ev + rg + co + av, 1),
                    'components': {'evidence': ev, 'regulatory': rg, 'cost': co, 'availability': av},
                    'reasons': {'evidence': ev_why, 'regulatory': rg_why, 'cost': co_why, 'availability': av_why},
                    'labels': ev_lab + rg_lab + co_lab + av_lab, 'credited_studies': credited,
                    'saving_share': None if share is None else round(share, 4),
                    'claim_ids': sorted(set(ev_ids + rg_ids + co_ids + av_ids), key=lambda x: int(x[1:]))})
    out.sort(key=lambda r: (-r['score'], r['product']))
    for i, r in enumerate(out, 1):
        r['rank'] = i
        r['to_strategy_tree'] = i <= MAX_PRODUCTS
        # Equal scores are a tie, shown as such: the name order is for display only; the strategy tree decides.
        r['tied_with'] = [x['product'] for x in out if x is not r and x['score'] == r['score']]
    return out


def class_evidence(pack) -> list:
    """Verified switching studies that name no single product (e.g. 'a biosimilar'): evidence for the class."""
    claims = [c for c in pack['claims'] if c['citable']]
    studies = study_records({'claims': claims})
    prods = products_of(pack)
    out = []
    for r in studies.values():
        if not r.get('switch_to') or not r.get('outcome'):
            continue
        if not any(_credits(p, {r['study_id']: r}) for p in prods):
            out.append({'study_id': r['study_id'], 'design': r['design'], 'tier': r['tier'],
                        'outcome': r['outcome']['value'], 'claim_ids': r['claim_ids']})
    return sorted(out, key=lambda x: (-x['tier'], x['study_id']))
