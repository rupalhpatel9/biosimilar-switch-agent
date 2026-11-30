"""Phase 8.1: the claim pack.

Everything a run has established, as numbered claims (C1, C2, ...) that later steps may cite and nothing else:
regulatory facts decided by code from the FDA tables, study fields graded by the Verifier, calculator outputs, state
rules, label facts and the product-name evidence counts. A claim carries its source, quote (where there is one),
status, as-of date and whether it is time-sensitive.

Citable statuses: VERIFIED and PARTIAL (study fields; PARTIAL keeps the Verifier's qualifier), FDA_TABLE (regulatory
facts decided by code), COMPUTED (calculator figures and counts made by code), AUTHOR_APPROVED (state rules).
UNSUPPORTED, CONTRADICTED and NOT_FOUND study fields are kept in the pack as not citable, so the dossier can say a
value was checked and dropped, but nothing may rest on them.

The pack is population-level: patient factors never enter it (the screener's per-patient result is added by code at
the end, as in Phase 7). It is built by code from the session ($0) and is safe to store.
"""
from ..verify.claims import field_sentence

CITABLE = {'VERIFIED', 'PARTIAL', 'FDA_TABLE', 'COMPUTED', 'AUTHOR_APPROVED'}
STUDY_FIELDS = ['switch_from', 'switch_to', 'indications', 'population_size', 'duration_weeks', 'primary_endpoint',
                'outcome', 'discontinuation_rate', 'funding_source']


def _money(x):
    if x is None:
        return 'n/a'
    return f"-${abs(x):,.0f}" if x < 0 else f"${x:,.0f}"


class Pack:
    def __init__(self):
        self.claims = []

    def add(self, kind, text, status, subject=None, source=None, source_url=None, quote=None, as_of=None,
            time_sensitive=False, **extra):
        c = {'id': f'C{len(self.claims) + 1}', 'kind': kind, 'text': text, 'status': status,
             'citable': status in CITABLE, 'subject': subject, 'source': source, 'source_url': source_url,
             'quote': quote, 'as_of': as_of, 'time_sensitive': time_sensitive}
        c.update({k: v for k, v in extra.items() if v is not None})
        self.claims.append(c)
        return c['id']


def _regulatory(pack, evidence):
    for key, v in evidence.items():
        if v.get('kind') != 'regulatory':
            continue
        _, product, assertion = key.split(':', 3)[:3]
        src = 'FDA Purple Book' if assertion in ('interchangeable', 'biosimilar_of', 'licensed') else 'FDA Orange Book'
        if v.get('status') == 'VERIFIED':
            text = v.get('claim')
        elif v.get('status') == 'CONTRADICTED' and v.get('reason'):
            text = v['reason']                     # the code's statement of what the table does say
        else:
            pack.add('regulatory', v.get('claim'), 'NOT_FOUND', subject=product, source=src, as_of=v.get('as_of'),
                     time_sensitive=True, assertion=assertion, holds=None, reason=v.get('reason'))
            continue
        pack.add('regulatory', text, 'FDA_TABLE', subject=product, source=f"{src} {v.get('as_of') or ''}".strip(),
                 as_of=v.get('as_of'), time_sensitive=True, assertion=assertion,
                 holds=v.get('status') == 'VERIFIED')


def _studies(pack, studies, origin_note=None):
    for sid, st in studies.items():
        des = st.get('design') or {}
        label = f"{sid} ({(st.get('title') or '')[:70]})"
        if des.get('design'):
            txt = f"{label}: design counted as {des['design']}"
            if des.get('conflict'):
                c = des['conflict']
                txt += (f" (PubMed lists {c['pubmed_type']}; the abstract-based design is {c['extractor']}, "
                        f"{c['extractor_verdict']})")
            pack.add('study_design', txt, 'COMPUTED', subject=sid, source='PubMed abstract', source_url=st.get('url'),
                     design=des['design'], tier=des.get('tier'), design_conflict=bool(des.get('conflict')),
                     study_id=sid, origin=st.get('origin') or origin_note)
        for f in STUDY_FIELDS:
            fv = (st.get('fields') or {}).get(f)
            if not fv:
                continue
            status = fv.get('status') or 'NOT_VERIFIED'
            pack.add('study_field', f"{label}: {field_sentence(f, fv['value'])}", status, subject=sid,
                     source='PubMed abstract', source_url=st.get('url'), quote=fv.get('quote'),
                     as_of=st.get('published_on'), field=f, value=fv['value'], study_id=sid,
                     qualifier=fv.get('reason') if status == 'PARTIAL' else None,
                     origin=st.get('origin') or origin_note)


def _price(v):
    v = v.get('mid') if isinstance(v, dict) else v
    return float(v) if isinstance(v, (int, float)) else None


def _unit_claim(pack, sv, r, src):
    """Savings claim from per-unit benchmark prices when the defaults hold no annual quantity for the drug. At the same
    dose the per-unit saving share equals the annual one, so the cost score needs no dose; no per-patient-year figure
    is made up."""
    ref, alt = _price(r.get('reference_price')), _price(r.get('alternative_price'))
    if not ref or alt is None:
        return
    share = round(1 - alt / ref, 4)
    per = sv.get('compared_per') or 'unit'
    text = (f"At the {sv.get('source')} benchmark as of {sv.get('as_of')}, {r['alternative']} costs ${alt:,.4f} per "
            f"{per} against ${ref:,.4f} for {sv.get('reference')}: "
            + (f"{share:.1%} less per {per}" if share > 0 else f"{-share:.1%} more per {per}")
            + " before contract discounts (no annual dose is set for this drug, so no per-patient-year figure)")
    pack.add('savings', text, 'COMPUTED', subject=r['alternative'], source=src, as_of=sv.get('as_of'),
             time_sensitive=True, figures={'reference_price': ref, 'alternative_price': alt, 'unit_saving_share': share,
                                           'compared_per': per},
             ndcs=r.get('ndcs'), defaults_status=(sv.get('assumptions') or {}).get('defaults_status'))


def _calculators(pack, calc):
    calc = calc or {}
    sv = calc.get('savings_scenarios') or {}
    if sv.get('results'):
        a = sv.get('assumptions') or {}
        src = f"{sv.get('source')} ({sv.get('price_label') or 'benchmark'})"
        for r in sv['results']:
            if 'per_patient_year_at_benchmark' not in r:
                _unit_claim(pack, sv, r, src)           # no annual dose set: compare per unit only
                continue
            text = (f"At the {sv.get('source')} benchmark as of {sv.get('as_of')}, {r['alternative']} costs "
                    f"{_money(r.get('alternative_cost_per_patient_year'))} per patient-year against "
                    f"{_money(r.get('reference_cost_per_patient_year'))} for {sv.get('reference')}: a saving of "
                    f"{_money(r['per_patient_year_at_benchmark'])} per patient-year before contract discounts; "
                    f"{a.get('patients')} patients, all scenarios: {_money(r['range']['low'])} to "
                    f"{_money(r['range']['high'])} (unvalidated default assumptions)")
            if r.get('break_even_discount') is not None:
                text += f"; costs more unless the discount is at least {r['break_even_discount']:.1%}"
            pack.add('savings', text, 'COMPUTED', subject=r['alternative'], source=src, as_of=sv.get('as_of'),
                     time_sensitive=True, figures={k: r.get(k) for k in (
                         'reference_price', 'alternative_price', 'per_patient_year_at_benchmark',
                         'reference_cost_per_patient_year', 'alternative_cost_per_patient_year',
                         'per_patient_year_by_discount', 'range', 'break_even_discount')},
                     ndcs=r.get('ndcs'), defaults_status=a.get('defaults_status'))
    e = calc.get('entry_timing') or {}
    if e.get('summary'):
        pack.add('entry_timing', e['summary'], 'COMPUTED', subject=e.get('reference'), source=', '.join(
            e.get('sources') or []) or 'FDA books, NDC Directory', as_of=e.get('as_of'), time_sensitive=True,
            caveats=e.get('caveats'))
    for item in ((e.get('biosimilars') or {}).get('listed_in_ndc_directory') or []):
        prod, _, since = str(item).rpartition(' ')
        pack.add('availability', f'{prod} is listed in the FDA NDC Directory (listing since {since}; a listing date '
                 'is not a launch date)', 'COMPUTED', subject=prod, source='FDA NDC Directory', as_of=e.get('as_of'),
                 time_sensitive=True, listed_since=since)
    g = e.get('generics') or {}
    if g.get('a_rated_active_andas'):
        pack.add('availability', f"{g['a_rated_active_andas']} active A-rated ANDAs for {e.get('reference')} "
                 f"(earliest approval among them {g.get('earliest_active_a_rated_approval')})", 'COMPUTED',
                 subject='generic', source='FDA Orange Book', as_of=e.get('as_of'), time_sensitive=True,
                 a_rated_active_andas=g['a_rated_active_andas'])
    st = calc.get('state_rules') or {}
    for r in st.get('rules') or []:
        text = (f"{r['state']}: substitution of {st.get('applies_to')} is {r['substitution']}; prescriber can block: "
                f"{r['prescriber_can_block']}; patient can refuse: {r['patient_can_refuse']}"
                + (f"; prescriber notice: {r['prescriber_notice']}" if r.get('prescriber_notice') else '')
                + f" ({r['citation']})")
        pack.add('state_rule', text, 'AUTHOR_APPROVED', subject=r['state'], source=r['citation'], as_of=r['as_of'],
                 time_sensitive=True, rule=r, applies_to=st.get('applies_to'))


def _labels(pack, label_products):
    """label_products: the Phase 7 screener's products_for() output. Population-level label facts only: what each
    label says about the screened excipients, never anything about a patient."""
    for p in label_products or []:
        for factor, sig in (p.get('signals') or {}).items():
            if sig.get('signal') in ('NOT_MENTIONED', 'UNKNOWN'):
                txt = (f"{p['name']} label does not mention {factor.replace('_', ' ')}: absence is not proof"
                       if sig['signal'] == 'NOT_MENTIONED' else f"No label text loaded for {p['name']}")
                pack.add('label_fact', txt, 'COMPUTED', subject=p['name'], source=f"FDA label {p.get('ref') or ''}".strip(),
                         factor=factor, signal=sig['signal'], time_sensitive=True)
                continue
            for q in sig.get('quotes') or []:
                pack.add('label_fact', f"{p['name']} label ({q.get('section')}): {q.get('quote')}", 'VERIFIED',
                         subject=p['name'], source=f"FDA label {p.get('ref') or ''}".strip(), quote=q.get('quote'),
                         factor=factor, signal=q.get('signal'), product_signal=sig['signal'], time_sensitive=True)


def _product_mentions(pack, products):
    for brand, v in (products or {}).items():
        n = v.get('n_studies', 0)
        text = (f"{n} PubMed abstract(s) in the evidence store name {brand} (as {', '.join(v.get('names') or [brand])})"
                if n else f"No PubMed abstract in the evidence store names {brand} or its codes "
                          f"({', '.join(v.get('names') or [brand])}): an evidence gap, not a negative finding")
        pack.add('product_mentions', text, 'COMPUTED', subject=brand, source='evidence store (code search)',
                 n_studies=n, study_ids=[h['study_id'] for h in v.get('studies', [])], flag=v.get('flag'))


def _unique(gaps):
    """Distinct gaps, without the plan's 'built in a later phase' placeholders: by now those phases have run."""
    from ..orchestrator.plan import DEFERRED
    stale = set(DEFERRED.values())
    seen, out = set(), []
    for g in gaps or []:
        k = (g.get('section'), g.get('reason'))
        if k not in seen and g.get('reason') not in stale:
            seen.add(k)
            out.append(g)
    return out


def build_claim_pack(session, stored_studies: dict = None, label_products: list = None) -> dict:
    """session: a finished Orchestrator session. stored_studies: {study_id: detail} of earlier verified extractions
    (same pipeline config) for studies that name a product, reused at $0. Returns {'claims', 'drug', 'gaps',
    'studies', 'products'}."""
    pack = Pack()
    _regulatory(pack, session.evidence)
    run_studies = dict(getattr(session, '_studies', {}) or {})
    _studies(pack, run_studies)
    extra = {k: v for k, v in (stored_studies or {}).items() if k not in run_studies}
    _studies(pack, extra, origin_note='stored')
    _calculators(pack, getattr(session, '_calc', None))
    _labels(pack, label_products)
    _product_mentions(pack, getattr(session, '_products', None))
    plan = session.plan or {}
    return {'drug': {'family': (session.resolved or {}).get('family'), 'path': (session.resolved or {}).get('path'),
                     'route': plan.get('route'), 'reference': plan.get('reference'),
                     'alternatives': plan.get('alternatives') or [], 'data_as_of': (session.resolved or {}).get('data_as_of')},
            'claims': pack.claims, 'gaps': _unique(session.gaps),
            'studies': sorted(set(run_studies) | set(extra)), 'products': getattr(session, '_products', None) or {}}


def citable(pack: dict) -> dict:
    """{claim_id: claim} of the claims later steps may cite."""
    return {c['id']: c for c in pack['claims'] if c['citable']}
