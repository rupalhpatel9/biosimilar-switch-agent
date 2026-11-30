"""Phase 5.3: plan and routing, decided in code from the drug resolver's answer (never by the model).

  from switchagent.orchestrator.plan import make_plan
  plan = make_plan(resolved_answer, question)

Route: biologic -> Purple Book path, small molecule -> Orange Book path (guide 5.1).
Sections follow the dossier outline (guide section 8). Each section says how it is filled in this phase, or why it is
a gap: patient fit is Phase 7 and the switch strategy Phase 8. Patent timing, cost and state rules are filled by the
Phase 6 calculator (run by code in resolve_drug); if a calculator has no data, its section becomes a gap then.
The plan also lists the regulatory checks to run (decided by code from the FDA tables) and the first evidence
queries; the Orchestrator may add reformulations, but cannot remove a planned check.
"""

MAX_ALTERNATIVES = 4          # the ToT compares at most 4 products (guide 5.2); all active ones are still checked

DEFERRED = {
    'patient_fit': 'The Patient-Fit Screener is Phase 7; this run is a population-level answer.',
    'switch_strategy': 'The Tree of Thought synthesizer is Phase 8; this run gathers and verifies the evidence only.',
}


def _brands(products):
    return [p.get('brand') or p.get('generic_name') for p in products if p.get('brand') or p.get('generic_name')]


def _norm(t):
    return ''.join(ch for ch in (t or '').lower() if ch.isalnum())


def pick_reference(products, typed=None, small_molecule=False):
    """The reference product the question is about: the brand the user typed if it is one; otherwise the original
    (for small molecules the active reference listed drug), then the earliest approval. Never alphabetical."""
    if not products:
        return None
    t = _norm(typed)
    for p in products:
        if t and _norm(p.get('brand')) == t:
            return p

    def key(p):
        d = p.get('approval_date')
        return (not (small_molecule and p.get('is_rld') and p.get('active')), not p.get('active', True),
                str(d) if d else '9999', _norm(p.get('brand')))
    return sorted(products, key=key)[0]


def _biologic(fam, generic, typed=None):
    refs = fam.get('reference_products') or []
    alts = fam.get('alternatives') or []
    active = [a for a in alts if a.get('active')]
    checked = active          # every active biosimilar gets its $0 code checks; MAX_ALTERNATIVES limits the ToT later
    ref = pick_reference(refs, typed)
    ref_name = (ref.get('brand') or ref.get('generic_name')) if ref else generic
    others = [p for p in refs if p is not ref]
    checks = []
    for a in checked:
        checks.append({'product': a['brand'], 'assertion': 'biosimilar_of', 'reference': generic})
        checks.append({'product': a['brand'], 'assertion': 'interchangeable', 'reference': generic})
    flags = []
    if not refs:
        flags.append('no_reference_product')
    if not alts:
        flags.append('no_biosimilar_licensed')
    elif not active:
        flags.append('no_active_biosimilar')
    if len(active) > MAX_ALTERNATIVES:
        flags.append(f'more_than_{MAX_ALTERNATIVES}_biosimilars: all checked; the strategy comparison (Phase 8) '
                     f'will take at most {MAX_ALTERNATIVES}')
    if alts:
        queries = [f'switching from {ref_name} to a biosimilar {generic}: efficacy and safety',
                   f'{generic} biosimilar non-medical switch outcomes']
    else:                               # nothing licensed to switch to: look for any switching evidence
        queries = [f'switching from {ref_name} to another {generic} product: efficacy and safety',
                   f'{generic} biosimilar or follow-on product switching outcomes']
    if checked:
        queries.append(f'switching to {checked[0]["brand"]} ({generic}) from the reference product')
    return {
        'route': 'purple_book', 'reference': ref_name, 'references': _brands(refs),
        'other_351a_products': [{'brand': p.get('brand'), 'note': 'own 351(a) licence (e.g. a follow-on product): '
                                 'not a biosimilar, not substitutable at the pharmacy'} for p in others],
        'alternatives': [{'brand': a.get('brand'), 'generic_name': a.get('generic_name'), 'active': a.get('active'),
                          'interchangeable': a.get('is_interchangeable')} for a in alts],
        'checked_alternatives': [a['brand'] for a in checked],
        'regulatory_checks': checks, 'evidence_queries': queries, 'flags': flags,
        'exclusivity': [{'product': p.get('brand'), 'ref_product_excl_exp': p.get('ref_product_excl_exp'),
                         'first_interchangeable_excl_exp': p.get('first_interchangeable_excl_exp')}
                        for p in refs + alts if p.get('ref_product_excl_exp') or p.get('first_interchangeable_excl_exp')],
    }


def _small_molecule(fam, generic, typed=None):
    refs = fam.get('reference_products') or []
    gens = fam.get('generics') or []
    ref = pick_reference(refs, typed, small_molecule=True)
    ref_name = ref.get('brand') if ref else generic
    a_rated = (fam.get('counts') or {}).get('a_rated_active_products', 0)
    checks = [{'product': ref_name, 'assertion': 'ab_rated_generic', 'reference': None}] if refs else []
    flags = []
    if not refs:
        flags.append('no_brand_nda')
    if not a_rated:
        flags.append('no_a_rated_generic')
    queries = [f'switching from brand {ref_name} to generic {generic}: outcomes and adherence',
               f'{generic} generic substitution bioequivalence clinical outcomes']
    return {
        'route': 'orange_book', 'reference': ref_name, 'references': _brands(refs),
        'alternatives': [{'dosage_form': g.get('dosage_form'), 'route': g.get('route'),
                          'anda_products_active': g.get('anda_products_active'),
                          'a_rated_active_products': g.get('a_rated_active_products')} for g in gens],
        'checked_alternatives': [f'{a_rated} A-rated generic products'] if a_rated else [],
        'regulatory_checks': checks, 'evidence_queries': queries, 'flags': flags, 'exclusivity': [],
    }


def make_plan(answer: dict, question: str = '', indications: list = None, patient_factors: bool = False) -> dict:
    """answer: the resolver's result with status EXACT or CONFIRMED. Returns the plan (no database calls)."""
    if answer.get('status') not in ('EXACT', 'CONFIRMED') or not answer.get('resolved'):
        raise ValueError(f"cannot plan before the drug is resolved (status {answer.get('status')})")
    fam = answer['resolved']
    path, generic = fam['path'], fam['canonical_generic']
    typed = answer.get('query') or answer.get('input')
    body = _biologic(fam, generic, typed) if path == 'biologic' else _small_molecule(fam, generic, typed)
    inds = list(indications or [])
    sections = {
        'regulatory_status': {'how': 'regulatory_status (code, FDA tables)',
                              'status': 'planned' if body['regulatory_checks'] else 'gap',
                              **({} if body['regulatory_checks'] else
                                 {'reason': 'No product to check: ' + ', '.join(body['flags'])})},
        'alternatives': {'how': 'resolve_drug (FDA tables)', 'status': 'done'},
        'clinical_evidence': {'how': 'search_evidence, then extract_and_verify', 'status': 'planned'},
        'patent_timing': {'how': 'entry_timing (code, FDA books + NDC Directory)', 'status': 'planned'},
        'cost_analysis': {'how': 'savings_scenarios (code, CMS Part B / NADAC)', 'status': 'planned'},
        'state_rules': {'how': 'state_rules (code, author-approved table)', 'status': 'planned'},
        'patient_fit': ({'how': 'patient-fit screen (code, label facts; run after the answer, never stored)',
                         'status': 'planned'} if patient_factors else
                        {'how': None, 'status': 'gap',
                         'reason': 'No patient factors given: population-level ranking only.'}),
        'switch_strategy': {'how': None, 'status': 'gap', 'reason': DEFERRED['switch_strategy']},
    }
    return {'family': generic, 'path': path, 'question': question, 'indications': inds,
            'data_as_of': answer.get('data_as_of'), **body, 'sections': sections}


def apply_plan(session, plan: dict) -> None:
    """Store the plan on the session and record its gaps."""
    session.plan = plan
    for name, sec in plan['sections'].items():
        if sec['status'] == 'gap':
            session.add_gap(name, sec['reason'])
    session.save()


MAX_FANOUT_INDICATIONS = 4


def fanout_queries(plan: dict, indications: list = None, labels: dict = None) -> list:
    """Phase 5.6: the searches gather_evidence runs, decided in code: the plan's queries, one per indication (the
    user's selection, else the family's label-approved ones, at most 4) and one per study design (randomized; real
    world). Returns [{'query', 'why'}]."""
    ref, fam = plan.get('reference') or plan['family'], plan['family']
    to = 'a biosimilar' if plan.get('route') == 'purple_book' else 'a generic'
    out = [{'query': q, 'why': 'plan'} for q in plan.get('evidence_queries', [])]
    for k in (indications or [])[:MAX_FANOUT_INDICATIONS]:
        name = (labels or {}).get(k, k)
        out.append({'query': f'switching from {ref} to {to} {fam} in {name}', 'why': f'indication:{k}'})
    out.append({'query': f'randomized controlled trial of switching from {ref} to {to} {fam}', 'why': 'design:rct'})
    out.append({'query': f'real-world cohort or registry of switching from {ref} to {to} {fam}',
                'why': 'design:real_world'})
    seen, uniq = set(), []
    for q in out:
        if q['query'].lower() not in seen:
            seen.add(q['query'].lower())
            uniq.append(q)
    return uniq
