"""D17 (built 2026-11-21, before the Phase 12 runs): the operational conditions a P&T committee needs, added by code to
the selected strategy. Exactly the D17 list logged after the Phase 8 final check, so nothing here was tuned on a run:

  - pharmacy substitution: each state's rule (notification, prescriber can block, patient can refuse); prescriber-led
    otherwise, with the reason
  - match presentation, device and strength, with training (self-injected); infusion order sets (IV); every
    presentation used locally when a product has both
  - benchmark prices are not net cost: confirm the net cost first
  - small molecules: same strength and dosage form; dispense-as-written honoured
  - patient check: a latex-free presentation when a label is mixed for latex (patient part only, never stored)

  operational_conditions(ctx, best, labels) -> [{'what', 'text', 'claims'}]
  patient_conditions(screen, product)       -> [{'what', 'text'}]
"""


# D25 (2026-11-21, after the Phase 12 held-out run): drugs whose label starts some indications with an induction dose
# in a different presentation from maintenance. A clinical assumption from the reference label, pending the
# pharmacist review (D27); extend by hand when a family is added.
INDUCTION = {
    'ustekinumab': {'indications': ['cd', 'uc'],
                    'text': ("Crohn's disease and ulcerative colitis start with a single weight-based intravenous "
                             "induction dose: confirm {prod} is available as the 130 mg/26 mL intravenous vial as well "
                             "as the subcutaneous presentations, or plan which product covers induction."),
                    'source': 'Stelara prescribing information (dosage and administration)'},
}


def _rules(ctx):
    return [(c['id'], c['rule']) for c in ctx['claims'].values() if c.get('kind') == 'state_rule' and c.get('rule')]


def _rule_text(r):
    bits = [f"{r['state']}: substitution {r.get('substitution')}"]
    if r.get('notice_days'):
        bits.append(f"notify the prescriber within {r['notice_days']} days")
    elif r.get('prescriber_notice'):
        bits.append('prescriber notice required')
    if r.get('prescriber_can_block'):
        bits.append('prescriber can block')
    if r.get('patient_can_refuse'):
        bits.append('patient can refuse')
    return ', '.join(bits)


def _routes(labels, product):
    for p in labels or []:
        if str(p.get('name', '')).lower() == str(product or '').lower():
            return {str(r).upper() for r in p.get('routes') or []}
    return set()


def operational_conditions(ctx, best, labels=None) -> list:
    if not best:
        return []
    drug = ctx.get('drug') or {}
    path, prod = drug.get('path'), best.get('product')
    mode = best.get('mode') or next((p.get('mode') for p in ctx.get('products') or [] if p['product'] == prod), None)
    rules = _rules(ctx)
    out = []
    if path == 'biologic':
        if mode == 'pharmacy_substitution':
            out.append({'what': 'state_rules',
                        'text': ('Pharmacy-level substitution only where state law allows, following each state\'s '
                                 'rule: ' + '; '.join(_rule_text(r) for _, r in rules) + '.') if rules else
                                ('Pharmacy-level substitution only after the state\'s substitution law is checked: no '
                                 'approved state rule is loaded.'),
                        'claims': [i for i, _ in rules]})
        else:
            reg = [c['id'] for c in ctx['claims'].values() if c.get('kind') == 'regulatory'
                   and str(c.get('subject', '')).lower() == str(prod or '').lower()]
            out.append({'what': 'prescriber_led',
                        'text': (f'Prescriber-led switch: {prod} is not designated interchangeable, so each patient '
                                 'needs a new prescription; pharmacies may not substitute it on their own.'),
                        'claims': reg[:2]})
        routes = _routes(labels, prod)
        iv, sc = any('INTRAVENOUS' in r for r in routes), any('SUBCUTANEOUS' in r for r in routes)
        if iv and sc:
            text = (f'Confirm {prod} is stocked in every presentation used locally (intravenous vial and subcutaneous '
                    'syringe or pen), match strength and device to each patient\'s current product, and offer device '
                    'training before the first self-injected dose.')
        elif sc:
            text = (f'Match presentation and device (prefilled syringe or pen, strength) to each patient\'s current '
                    f'product and offer device training before the first dose of {prod}.')
        elif iv:
            text = (f'Update infusion order sets, compounding and vial-size dose rounding to {prod} before the first '
                    'infusion.')
        else:
            text = (f'Match presentation, device and strength of {prod} to each patient\'s current product, with '
                    'training where the device changes.')
        out.append({'what': 'presentation', 'text': text, 'claims': []})
        ind = INDUCTION.get(str(drug.get('family') or '').lower())
        if ind:                                                  # D25
            out.append({'what': 'induction_form', 'text': ind['text'].format(prod=prod), 'claims': []})
    else:
        reg = [c['id'] for c in ctx['claims'].values() if c.get('kind') == 'regulatory'
               and c.get('assertion') == 'ab_rated_generic']
        out.append({'what': 'same_product',
                    'text': ('Substitute only AB-rated generics of the same strength and dosage form, and honour '
                             'dispense-as-written (brand medically necessary) prescriptions.'),
                    'claims': reg[:1]})
        if rules:
            out.append({'what': 'state_rules', 'text': 'Follow each state\'s generic substitution rule: '
                        + '; '.join(_rule_text(r) for _, r in rules) + '.', 'claims': [i for i, _ in rules]})
    sav = [c for c in ctx['claims'].values() if c.get('kind') == 'savings']
    src = sav[0].get('source') if sav else None
    out.append({'what': 'net_cost',
                'text': ('Prices are benchmarks' + (f' ({src})' if src else '') + ', before rebates and contract '
                         'prices: confirm the net cost with purchasing before switching.'),
                'claims': [c['id'] for c in sav[:3]]})
    return out


def patient_conditions(screen, product) -> list:
    """For the patient part only: a label that is mixed for latex means only its latex-free presentation fits."""
    p = ((screen or {}).get('products') or {}).get(product) or {}
    out = []
    for c in p.get('checks') or []:
        if c.get('factor') == 'latex' and c.get('signal') == 'MIXED':
            out.append({'what': 'latex_free_presentation',
                        'text': f'Use only a latex-free presentation of {product}: its label says some presentations '
                                'contain natural rubber latex and others do not.'})
    return out
