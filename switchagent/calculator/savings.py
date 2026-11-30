"""Benchmark prices and savings scenarios (build guide 7.3; Phase 6.5). Deterministic; always a range.

Pure functions (tested on hand-computed cases):
  amount_per_pricing_unit(strength, strength_unit, pricing_unit)   NADAC unit (EA / ML) -> drug amount it holds
  part_b_amount(hcpcs_dosage)                                       '10 MG' -> (10, 'mg')
  product_prices(rows)                                              per-NDC prices -> per-product price per drug unit
  scenarios(ref, alt, annual_quantity, params)                      savings grid and range for one alternative
Database layer: benchmark_prices(family, path, typed) and savings_scenarios(family, path, typed, ...).

Rules
- Prices are compared per unit of drug (mg or insulin unit) for biologics, and per tablet of the same strength for
  small molecules (tablet prices are flat across strengths, so per-mg comparison would be wrong).
- Reference and alternatives always come from one source: Medicare Part B payment limits (when the reference has
  one) or NADAC. Part B figures are Medicare payment limits, not acquisition cost; NADAC is a pharmacy survey average.
- The contract discount applies to the alternative's benchmark; the reference stays at its benchmark.
- Savings = patients x conversion x (1 - switch_back) x annual quantity x (reference price - alternative price x
  (1 - discount)). Negative savings mean the alternative costs more at that discount.
"""
import json
import re
from statistics import median

from switchagent.db import ROOT

DEFAULTS_PATH = ROOT / 'docs' / 'savings_defaults_v1.json'
PART_B_LABEL = 'Medicare Part B payment limit (ASP-based), not acquisition cost'
NADAC_LABEL = 'NADAC (retail pharmacy acquisition cost survey average), before rebates and contracts'


def load_defaults(path=DEFAULTS_PATH):
    return json.loads(path.read_text(encoding='utf-8'))


# ------------------------------------------------------------------ units
_UNIT = {'MG': 'mg', '[IU]': 'unit', 'IU': 'unit', 'UNIT': 'unit', 'UNITS': 'unit'}


def _norm_unit(u):
    return _UNIT.get((u or '').strip().upper())


def amount_per_pricing_unit(strength, strength_unit, pricing_unit):
    """('40', 'mg/.8mL', 'EA') -> (40.0, 'mg');  ('40', 'mg/.8mL', 'ML') -> (50.0, 'mg');
    ('100', '[iU]/mL', 'ML') -> (100.0, 'unit');  ('10', 'mg/1', 'EA') -> (10.0, 'mg'). Unknown -> None.
    EA is taken as one container (syringe, pen or tablet) holding the labelled strength."""
    if not strength or ';' in str(strength) or not strength_unit:
        return None
    try:
        amount = float(strength)
    except ValueError:
        return None
    m = re.fullmatch(r'\s*([^/]+)/\s*([\d.]*)\s*([A-Za-z]*)\s*', strength_unit)
    if not m:
        return None
    unit = _norm_unit(m.group(1))
    if not unit:
        return None
    volume = float(m.group(2)) if m.group(2) not in ('', '.') else 1.0
    denom = m.group(3).upper()
    pu = (pricing_unit or '').upper()
    if pu == 'EA':
        return (amount, unit) if denom in ('', 'ML') else None
    if pu == 'ML' and denom == 'ML' and volume > 0:
        return (amount / volume, unit)
    return None


_DESC_SOLUTION = re.compile(r'(\d+(?:\.\d+)?)\s*(MG|UNITS?)\s*/\s*(\d*\.?\d+)?\s*ML\b')
_DESC_TABLET = re.compile(r'(\d+(?:\.\d+)?)\s*MG\b(?!\s*/)')


def amount_from_description(description, pricing_unit):
    """Fallback when the NDC Directory has no strength (kits): read it from NADAC's description.
    'HUMIRA PEN 40 MG/0.8 ML', EA -> (40.0, 'mg'); 'LANTUS 100 UNIT/ML VIAL', ML -> (100.0, 'unit');
    'LIPITOR 10 MG TABLET', EA -> (10.0, 'mg'). Anything else -> None."""
    d = (description or '').upper()
    pu = (pricing_unit or '').upper()
    m = _DESC_SOLUTION.search(d)
    if m:
        amount, unit = float(m.group(1)), _norm_unit(m.group(2))
        volume = float(m.group(3)) if m.group(3) else 1.0
        if pu == 'EA':
            return (amount, unit)
        if pu == 'ML' and volume > 0:
            return (amount / volume, unit)
        return None
    m = _DESC_TABLET.search(d)
    if m and pu == 'EA' and len(_DESC_TABLET.findall(d)) == 1:
        return (float(m.group(1)), 'mg')
    return None


def part_b_amount(hcpcs_dosage):
    """'10 MG' -> (10.0, 'mg'); '50 UNITS' -> (50.0, 'unit'); else None."""
    m = re.fullmatch(r'\s*([\d.]+)\s*([A-Za-z\[\]]+)\s*', hcpcs_dosage or '')
    if not m:
        return None
    unit = _norm_unit(m.group(2))
    return (float(m.group(1)), unit) if unit else None


def strength_label(strength, strength_unit):
    unit = (strength_unit or '').split('/')[0].strip().lower()
    try:
        s = float(strength)
        s = int(s) if s == int(s) else s
    except (TypeError, ValueError):
        return None
    return f'{s} {unit}'


# ------------------------------------------------------------------ prices
def product_prices(rows, per='drug_unit'):
    """rows: {product, role, price, pricing_unit | hcpcs_dosage, strength, strength_unit, source, ndc11}.
    per='drug_unit': price per mg / insulin unit; per='tablet': price per EA grouped by strength.
    Returns {product: {...}} or, for tablets, {(product, strength): {...}}; plus a list of skipped NDCs."""
    groups, skipped = {}, []
    for r in rows:
        if per == 'tablet':
            if (r.get('pricing_unit') or '').upper() != 'EA':
                skipped.append((r.get('ndc11'), 'not priced per tablet'))
                continue
            key = (r['product'], strength_label(r.get('strength'), r.get('strength_unit')))
            if key[1] is None:
                skipped.append((r.get('ndc11'), 'no strength'))
                continue
            unit, value = 'tablet', float(r['price'])
        else:
            amt = part_b_amount(r['hcpcs_dosage']) if r.get('hcpcs_dosage') else \
                (amount_per_pricing_unit(r.get('strength'), r.get('strength_unit'), r.get('pricing_unit'))
                 or amount_from_description(r.get('description'), r.get('pricing_unit')))
            if not amt or amt[0] <= 0:
                skipped.append((r.get('ndc11'), 'drug amount per pricing unit unknown'))
                continue
            key, unit, value = r['product'], amt[1], float(r['price']) / amt[0]
        g = groups.setdefault(key, {'product': r['product'], 'role': r.get('role'), 'unit': unit, 'values': [],
                                    'ndcs': set(), 'source': r.get('source')})
        if g['unit'] != unit:
            skipped.append((r.get('ndc11'), f'unit {unit} differs from {g["unit"]}'))
            continue
        g['values'].append(value)
        if r.get('ndc11'):
            g['ndcs'].add(r['ndc11'])
    out = {}
    for k, g in groups.items():
        v = sorted(g['values'])
        out[k] = {'product': g['product'], 'role': g['role'], 'unit': g['unit'], 'source': g['source'],
                  'low': v[0], 'mid': median(v), 'high': v[-1], 'n_ndcs': len(g['ndcs']) or len(v)}
        if per == 'tablet':
            out[k]['strength'] = k[1]
    return out, skipped


# ------------------------------------------------------------------ scenarios
# D14 (Phase 8.0): what a switch-back rate means here. Study figures are a proxy and must be labelled as one.
SWITCH_BACK_DEFINITION = ('Share of converted patients who return to the reference product (or stop the alternative) '
                          'within the year, so the saving is lost for them. Rates from switching studies are a proxy: '
                          'most report discontinuation for any reason, often in observational cohorts, with different '
                          'follow-up; they are not like-for-like and are labelled as a proxy wherever they are used.')


def _saving(patients, conv, back, qty, ref_price, alt_price, disc):
    return patients * conv * (1 - back) * qty * (ref_price - alt_price * (1 - disc))


def scenarios(ref, alt, annual_quantity, params):
    """ref / alt: {low, mid, high} price per drug unit (or per tablet). params: patients, conversion_rates,
    contract_discounts, switch_back (list of rates; empty = not applied). Returns grid (mid prices, no switch-back
    unless given) and the full range (worst: lowest conversion, no discount, highest switch-back, alternative at its
    highest and reference at its lowest price; best: the opposite)."""
    n = params['patients']
    convs, discs = params['conversion_rates'], params['contract_discounts']
    backs = params.get('switch_back') or [0.0]
    mid_back = median(backs)
    grid = [{'conversion': c, 'discount': d,
             'savings': round(_saving(n, c, mid_back, annual_quantity, ref['mid'], alt['mid'], d), 2)}
            for c in convs for d in discs]
    lo = _saving(n, min(convs), max(backs), annual_quantity, ref['low'], alt['high'], min(discs))
    hi = _saving(n, max(convs), min(backs), annual_quantity, ref['high'], alt['low'], max(discs))
    # A negative saving grows with conversion, so the worst case may use the highest conversion instead.
    lo = min(lo, _saving(n, max(convs), min(backs), annual_quantity, ref['low'], alt['high'], min(discs)))
    per_patient = annual_quantity * (ref['mid'] - alt['mid'])
    breakeven = None if ref['mid'] >= alt['mid'] else round(1 - ref['mid'] / alt['mid'], 4)
    # D14 (Phase 8.0): every figure a dossier states comes from here, so no model does arithmetic on prices.
    return {'per_patient_year_at_benchmark': round(per_patient, 2),
            'reference_cost_per_patient_year': round(annual_quantity * ref['mid'], 2),
            'alternative_cost_per_patient_year': round(annual_quantity * alt['mid'], 2),
            'per_patient_year_by_discount': [{'discount': d, 'savings': round(annual_quantity * (ref['mid'] - alt['mid'] * (1 - d)), 2)}
                                             for d in discs],
            'discount_needed_to_break_even': breakeven,
            'grid': grid, 'range': {'low': round(lo, 2), 'high': round(hi, 2)}}


# ------------------------------------------------------------------ database layer
def _role(row, ref_appl):
    if row['appl_no'] == ref_appl:
        return 'reference'
    if (row.get('license_type') or '').startswith('351(k)') or row.get('appl_prefix') == 'ANDA':
        return 'alternative'
    return 'other'


def _form(text):
    return (text or '').upper().split(',')[0].strip()


def _n(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def name_and_role(r, ref_appl):
    """Product name and role for one NADAC row. Generics and authorized generics (sold under the brand's NDA) are
    'generic' alternatives; an unbranded version sold under a brand's own licence is named as such, and the
    reference's unbranded version is 'other' so it never sets the reference price."""
    if r['appl_prefix'] == 'ANDA' or (r.get('marketing_category') or '').upper() == 'NDA AUTHORIZED GENERIC':
        return 'generic', 'alternative'
    brand = r.get('pb_name') or r.get('ob_trade_name')
    prop = r.get('proprietary_name')
    role = _role(r, ref_appl)
    if brand and prop and not _n(prop).startswith(_n(brand)):
        who = re.split(r'[,(]', r.get('labeler') or '')[0].strip()
        name = f"{brand} (unbranded {prop.lower()}{', ' + who if who else ''})"
        return name, ('other' if role == 'reference' else role)
    return brand or prop, role


def benchmark_prices(family, path, typed=None, setting='auto'):
    """Price rows for every product in the family, from one source. setting: 'auto' (Part B when the reference is
    given intravenously and has a payment limit, otherwise NADAC), 'part_b' or 'nadac'."""
    from switchagent import db, resolver
    from switchagent.orchestrator.plan import pick_reference
    small = path == 'small_molecule'
    fam = resolver.build_family(path, family)
    ref = pick_reference(fam.get('reference_products') or [], typed, small_molecule=small)
    if not ref:
        return {'family': family, 'rows': [], 'gaps': [f'No reference product for {family}.']}
    ref_appl = ref['nda_number'] if small else ref['bla_number']
    ref_name = ref['brand'] or ref.get('generic_name')

    rows, source = [], None
    routes = [(x.get('route') or '').upper() for x in ref.get('presentations') or []]
    infused = bool(routes) and all('INTRAVENOUS' in r for r in routes)   # Remicade yes; Humalog (IV or SC) no
    use_part_b = setting == 'part_b' or (setting == 'auto' and infused and not small)
    if use_part_b:
        pb = db.query('SELECT h.* FROM pricing.hcpcs_family h WHERE h.family_key = %s '
                      'AND h.payment_limit IS NOT NULL', (family,))
        if any(r['appl_no'] == ref_appl for r in pb):
            source = 'part_b'
            for r in pb:
                rows.append({'product': r['pb_name'] or r['drug_name'], 'appl_no': r['appl_no'],
                             'appl_prefix': r['appl_prefix'], 'license_type': r['license_type'],
                             'price': float(r['payment_limit']), 'hcpcs': r['hcpcs'],
                             'hcpcs_dosage': r['hcpcs_dosage'], 'ndc11': r['ndc11'], 'source': 'part_b',
                             'role': _role(r, ref_appl),
                             'as_of': f"{r['quarter']} ({r['effective_from']} to {r['effective_to']})"})
    if source is None:
        source = 'nadac'
        nd = db.query(
            'SELECT DISTINCT ON (f.ndc11) f.ndc11, f.appl_prefix, f.appl_no, f.license_type, f.pb_name, '
            'f.ob_trade_name, f.proprietary_name, f.marketing_category, f.labeler, n.nadac_per_unit, '
            'n.pricing_unit, n.description, n.as_of_date, p.strength, p.strength_unit, p.dosage_form '
            'FROM pricing.ndc_family f JOIN pricing.latest_nadac n ON n.ndc11 = f.ndc11 '
            'JOIN fda.latest_ndc_package k ON k.ndc11 = f.ndc11 '
            'JOIN fda.latest_ndc_product p ON p.release_id = k.release_id AND p.product_id = k.product_id '
            'WHERE f.family_key = %s ORDER BY f.ndc11', (family,))
        for r in nd:
            product, role = name_and_role(r, ref_appl)
            rows.append({'product': product, 'role': role, 'appl_no': r['appl_no'], 'appl_prefix': r['appl_prefix'],
                         'license_type': r['license_type'], 'price': float(r['nadac_per_unit']),
                         'pricing_unit': r['pricing_unit'], 'strength': r['strength'],
                         'strength_unit': r['strength_unit'], 'dosage_form': r['dosage_form'], 'ndc11': r['ndc11'],
                         'description': r['description'],
                         'source': 'nadac', 'as_of': str(r['as_of_date'])})
    if small:   # compare only the reference's dosage forms (Lipitor tablets, not Atorvaliq suspension)
        forms = {_form(f.split(';')[0]) for f in ref.get('dosage_forms') or []}
        rows = [r for r in rows if not forms or _form(r.get('dosage_form')) in forms]
    return {'family': family, 'path': path, 'reference': ref_name, 'reference_application': ref_appl,
            'source': source, 'label': PART_B_LABEL if source == 'part_b' else NADAC_LABEL,
            'as_of': rows[0]['as_of'] if rows else None, 'rows': rows}


def savings_scenarios(family, path, typed=None, setting='auto', patients=None, conversion_rates=None, contract_discounts=None,
                      switch_back=None, annual_quantity=None, defaults=None):
    """Savings per alternative against the reference, with every assumption stated."""
    d = defaults or load_defaults()
    params = {'patients': patients or d['patients'],
              'conversion_rates': conversion_rates or d['conversion_rates'],
              'contract_discounts': contract_discounts if contract_discounts is not None else d['contract_discounts'],
              'switch_back': switch_back or []}
    bp = benchmark_prices(family, path, typed, setting)
    gaps = list(bp.get('gaps', []))
    small = path == 'small_molecule'
    qty_default = d['annual_quantity_per_patient'].get(family)
    qty = annual_quantity or (qty_default or {}).get('amount')
    qty_info = ({'amount': annual_quantity, 'unit': None, 'basis': 'given by the caller'} if annual_quantity
                else (dict(qty_default, status=d['status']) if qty_default else None))
    if not qty:
        gaps.append(f'No annual quantity per patient for {family}: savings are shown per unit only.')

    prices, skipped = product_prices(bp['rows'], per='tablet' if small else 'drug_unit')
    if skipped:
        gaps.append(f'{len(skipped)} NDC prices could not be converted to a common unit and were left out.')
    results = []
    if small:
        strengths = sorted({k[1] for k in prices}, key=lambda s: float(s.split()[0]))
        for s in strengths:
            ref = next((v for (p, st), v in prices.items() if st == s and v['role'] == 'reference'), None)
            alt = prices.get(('generic', s))
            if not ref or not alt:
                continue
            results.append({'alternative': f'generic {s}', 'reference_price': ref, 'alternative_price': alt,
                            **(scenarios(ref, alt, qty, params) if qty else {})})
    else:
        ref = next((v for v in prices.values() if v['role'] == 'reference'), None)
        if not ref:
            gaps.append(f"No {bp.get('source')} price for the reference product {bp.get('reference')}.")
        for p, v in sorted(prices.items()):
            if v['role'] != 'alternative' or not ref:
                continue
            results.append({'alternative': p, 'reference_price': ref, 'alternative_price': v,
                            **(scenarios(ref, v, qty, params) if qty else {})})
        priced = {_n(v['product']) for v in prices.values() if v['role'] == 'alternative'}
        for a in resolver_alternatives(family, path):
            if not any(p.startswith(_n(a)) for p in priced):
                gaps.append(f'No {bp.get("source")} benchmark price for {a}.')
    if not params['switch_back']:
        gaps.append('Switch-back / discontinuation after switching not applied: no rate was passed from the '
                    'verified switching studies.')
    for r in results:
        for k in ('reference_price', 'alternative_price'):
            r[k] = {kk: (round(vv, 4) if isinstance(vv, float) else vv) for kk, vv in r[k].items()}
    return {'family': family, 'reference': bp.get('reference'), 'source': bp.get('source'),
            'price_label': bp.get('label'), 'as_of': bp.get('as_of'),
            'compared_per': 'tablet of the same strength' if small else f"{next(iter(prices.values()))['unit']}"
            if prices else None,
            'assumptions': {**params, 'annual_quantity_per_patient': qty_info,
                            'switch_back_definition': SWITCH_BACK_DEFINITION,
                            'switch_back_is_proxy': bool(params['switch_back']),
                            'discount_applies_to': d['discount_applies_to'], 'defaults_version': d['version'],
                            'defaults_status': d['status']},
            'results': results, 'gaps': gaps}


def resolver_alternatives(family, path):
    if path == 'small_molecule':
        return []
    from switchagent import resolver
    return [a['brand'] for a in resolver.build_family(path, family).get('alternatives') or [] if a.get('active')]
