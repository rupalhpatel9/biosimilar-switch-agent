"""Earliest-entry calculator (build guide 7.2; Phase 6.4). Deterministic: the same data and `today` give the same answer.

Two pure functions do the reasoning and take plain dicts, so they are tested on hand-computed cases:
  small_molecule_entry(reference, patents, exclusivities, generics, today)
  biologic_entry(reference, alternatives, today)
`entry_timing(family, path, typed=None, today=None)` fetches the data from Postgres and calls them.

Barrier kinds (what a barrier blocks):
  blocks_all       drug-substance patent, NCE or NP exclusivity, or a PED extension of one of these
  design_around    drug-product (formulation) patent only: a generic may design around it
  carve_out        method-of-use patent, or indication/condition exclusivity (I, D, M, ODE): may be avoided with a
                   label carve-out ("skinny label")
  unclassified     an exclusivity code whose meaning is not confirmed (GAIN, CGT, RTO, NS, NPP, W ...): reported, soft
  first_generic    PC exclusivity: the first generic's 180 days, not a barrier to entry itself
The estimate is a range: earliest_possible (only blocks_all barriers) to latest_listed (every listed barrier).
Orange Book dates for '*PED' patents and PED exclusivities already include the 6-month extension; nothing is added.
"""
from datetime import date, timedelta

HARD_EXCLUSIVITY = {'NCE', 'NP'}
CARVE_OUT_EXCLUSIVITY = {'I', 'D', 'M', 'ODE'}
PED_WINDOW = timedelta(days=200)            # a PED date sits 6 months after the term it extends

SMALL_MOLECULE_CAVEATS = [
    'Litigation, settlements and Paragraph IV certifications are not in the data; a settlement can set a later '
    'launch date and a court ruling can remove a patent barrier.',
    'Only patents the NDA holder listed in the Orange Book are counted; unlisted patents (for example on '
    'manufacturing processes) are not.',
    'Dates for *PED patents and PED exclusivities already include the 6-month pediatric extension.',
    'The Orange Book drops expired patents and discontinued ANDAs, so the first generic may no longer be listed; '
    'generic counts and dates cover currently active A-rated ANDAs only.',
]
BIOLOGIC_CAVEATS = [
    'Biosimilar patent expiry dates are not in the loaded data (the Purple Book only says whether a patent list was '
    'provided); patent litigation and settlements often set the real launch date.',
    'Licensure is not launch: a licensed biosimilar may not be on the market yet.',
]
NDC_CAVEAT = ('"Listed since" is the start-marketing date in the FDA NDC Directory, not a launch date: labelers can '
              'list a product at approval before launch, and a relabeled product shows its newer date.')


# ------------------------------------------------------------------ helpers
def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:                       # 29 February -> 28 February
        return d.replace(year=d.year + years, day=28)


def _iso(d):
    return d.isoformat() if d else None


def _family(code: str) -> str:
    code = (code or '').strip().upper()
    head = code.split('-')[0].rstrip('*0123456789')
    return head or code


def consolidate_patents(patents):
    """One entry per patent number across products and use codes; the latest date wins (the *PED row)."""
    out = {}
    for p in patents:
        no = p['patent_no']
        e = out.setdefault(no, {'patent_no': no, 'expire_date': p['expire_date'], 'drug_substance': False,
                                'drug_product': False, 'use_codes': set(), 'pediatric_ext': False,
                                'delisted': False, 'products': set()})
        e['expire_date'] = max(e['expire_date'], p['expire_date'])
        e['drug_substance'] |= bool(p.get('drug_substance'))
        e['drug_product'] |= bool(p.get('drug_product'))
        e['pediatric_ext'] |= bool(p.get('has_pediatric_ext'))
        e['delisted'] |= bool(p.get('delist_requested'))
        if p.get('use_code'):
            e['use_codes'].add(p['use_code'])
        if p.get('product_no'):
            e['products'].add(p['product_no'])
    return list(out.values())


def classify_patent(p) -> str:
    if p['drug_substance']:
        return 'blocks_all'
    if p['drug_product']:
        return 'design_around'
    if p['use_codes']:
        return 'carve_out'
    return 'unclassified'


def _patent_barrier(p):
    kind = classify_patent(p)
    what = {'blocks_all': 'drug-substance patent', 'design_around': 'drug-product (formulation) patent',
            'carve_out': 'method-of-use patent', 'unclassified': 'patent with no type flag'}[kind]
    extra = []
    if p['use_codes']:
        extra.append('use codes ' + ', '.join(sorted(p['use_codes'])))
    if p['pediatric_ext']:
        extra.append('includes pediatric extension')
    return {'source': 'patent', 'id': p['patent_no'], 'date': p['expire_date'], 'kind': kind,
            'label': f"{what} {p['patent_no']}" + (f" ({'; '.join(extra)})" if extra else ''),
            'products': sorted(p['products'])}


def _base_kind(fam):
    if fam in HARD_EXCLUSIVITY:
        return 'blocks_all'
    if fam in CARVE_OUT_EXCLUSIVITY:
        return 'carve_out'
    if fam == 'PC':
        return 'first_generic'
    return 'unclassified'


def _ped_kind(d, others):
    """A PED date extends the term ending about six months earlier; it takes that term's kind (the strongest if
    several end then). No such term: unclassified."""
    rank = {'blocks_all': 0, 'design_around': 1, 'carve_out': 2, 'unclassified': 3}
    kinds = [k for (od, k) in others if timedelta(0) < d - od <= PED_WINDOW and k in rank]
    return min(kinds, key=rank.get) if kinds else 'unclassified'


def _exclusivity_barriers(exclusivities, patent_barriers):
    others = [(b['date'], b['kind']) for b in patent_barriers] + [
        (e['exclusivity_date'], _base_kind(_family(e['exclusivity_code']))) for e in exclusivities
        if _family(e['exclusivity_code']) != 'PED']
    out = []
    seen = set()
    for e in exclusivities:
        code = e['exclusivity_code']
        if (code, e['exclusivity_date']) in seen:
            continue
        seen.add((code, e['exclusivity_date']))
        fam = _family(code)
        d = e['exclusivity_date']
        kind = _ped_kind(d, others) if fam == 'PED' else _base_kind(fam)
        names = {'NCE': 'new chemical entity exclusivity', 'NP': 'new product exclusivity',
                 'I': 'new indication exclusivity', 'D': 'new dosing exclusivity', 'M': 'exclusivity (M code)',
                 'ODE': 'orphan drug exclusivity', 'PED': 'pediatric exclusivity extension',
                 'PC': '180-day first-generic exclusivity'}
        out.append({'source': 'exclusivity', 'id': code, 'date': d, 'kind': kind,
                    'label': f"{names.get(fam, 'exclusivity')} {code}", 'products': [e.get('product_no')] if e.get('product_no') else []})
    return out


def _range(barriers, today):
    future = [b for b in barriers if b['date'] > today and b['kind'] != 'first_generic']
    hard = [b for b in future if b['kind'] == 'blocks_all']
    driver = max(hard, key=lambda b: b['date']) if hard else None
    latest = max(future, key=lambda b: b['date']) if future else None
    return future, hard, driver, latest


def _public(b, today):
    return {**{k: v for k, v in b.items() if k != 'date'}, 'date': _iso(b['date']), 'expired': b['date'] <= today}


# ------------------------------------------------------------------ small molecules
def small_molecule_entry(reference, patents, exclusivities, generics, today):
    """reference: {brand, nda, approval_date, dosage_forms: ['TABLET;ORAL', ...]}
    patents: Orange Book patent rows for the NDA; exclusivities: its exclusivity rows;
    generics: ANDA products {anda, applicant, te_code, approval_date, product_type, dosage_form, route, marketed_since}.
    """
    pats = consolidate_patents(patents)
    delisted = sorted(p['patent_no'] for p in pats if p['delisted'])
    pbar = [_patent_barrier(p) for p in pats if not p['delisted']]
    ebar = _exclusivity_barriers(exclusivities, pbar)
    barriers = sorted(pbar + ebar, key=lambda b: (b['date'], b['source'], b['id']))
    future, hard, driver, latest = _range(barriers, today)

    forms = {f.upper() for f in reference.get('dosage_forms') or []}
    same_form = [g for g in generics if f"{g.get('dosage_form')};{g.get('route')}".upper() in forms] if forms else list(generics)
    a_rated = [g for g in same_form if (g.get('te_code') or '').upper().startswith('A') and g.get('product_type') != 'DISCN']
    first_approval = min((g['approval_date'] for g in a_rated if g.get('approval_date')), default=None)
    marketed = [g['marketed_since'] for g in a_rated if g.get('marketed_since')]
    pc = [b for b in barriers if b['kind'] == 'first_generic']

    if a_rated:
        status = 'generic_available'
        summary = (f"A-rated generics of {reference['brand']} are approved and active "
                   f"({len({g['anda'] for g in a_rated})} active ANDAs; earliest approval among them "
                   f"{_iso(first_approval) or 'not listed'}).")
    elif hard:
        status = 'blocked_until'
        summary = (f"Earliest generic entry approx. {_iso(driver['date'])}, driven by the {driver['label']}"
                   + (f"; the latest listed barrier ends {_iso(latest['date'])} ({latest['label']}), which may be "
                      f"avoidable" if latest is not driver and latest['kind'] != 'blocks_all' else '') + '.')
    elif future:
        status = 'possible_with_carve_outs'
        summary = (f"No substance patent or NCE/NP exclusivity remains; a generic could enter now if it avoids the "
                   f"remaining barriers (latest: {latest['label']}, {_iso(latest['date'])}).")
    else:
        status = 'no_listed_barrier'
        summary = f"No listed patent or exclusivity remains for {reference['brand']}; no A-rated generic is active yet."

    caveats = list(SMALL_MOLECULE_CAVEATS) + ([NDC_CAVEAT] if marketed else [])
    if delisted:
        caveats.append(f"Patents with a delisting request were not counted: {', '.join(delisted)}.")
    if any(b['kind'] == 'unclassified' and b['date'] > today for b in barriers):
        caveats.append('Some remaining barriers have no confirmed meaning in the data (unclassified); check them.')
    if pc and any(b['date'] > today for b in pc):
        caveats.append('A 180-day first-generic exclusivity is running: only the first generic may be on the '
                       'market until it ends.')
    return {
        'path': 'small_molecule', 'reference': reference['brand'], 'application': f"NDA{reference['nda']}",
        'as_of': _iso(today), 'status': status, 'summary': summary,
        'estimate': {'earliest_possible': _iso(driver['date']) if driver else (_iso(today) if not a_rated else None),
                     'latest_listed': _iso(latest['date']) if latest else None,
                     'driver': driver['label'] if driver else None},
        'generics': {'a_rated_active_andas': len({g['anda'] for g in a_rated}),
                     'earliest_active_a_rated_approval': _iso(first_approval),
                     'earliest_ndc_listing': _iso(min(marketed)) if marketed else None},
        'first_generic_exclusivity': [_public(b, today) for b in pc],
        'barriers': [_public(b, today) for b in barriers if b['kind'] != 'first_generic'],
        'caveats': caveats}


# ------------------------------------------------------------------ biologics
def biologic_entry(reference, alternatives, today, follow_ons=()):
    """reference: {brand, bla, approval_date, first_licensure_date, ref_product_excl_exp, orphan_excl_exp,
                   patent_list_provided}
    alternatives: 351(k) products {brand, bla, license_type, is_interchangeable, approval_date,
                  first_interchangeable_excl_exp, active, marketed_since}
    follow_ons: other active 351(a) products of the same molecule (names): not biosimilars, never substitutable.
    """
    first = reference.get('first_licensure_date') or reference.get('approval_date')
    excl = reference.get('ref_product_excl_exp')
    excl_source = 'Purple Book'
    if not excl and first:
        excl, excl_source = add_years(first, 12), 'computed: first licensure + 12 years'
    filing_bar = add_years(first, 4) if first else None

    barriers = []
    if excl:
        barriers.append({'source': 'exclusivity', 'id': 'BPCIA-12', 'date': excl, 'kind': 'blocks_all',
                         'label': f'12-year reference product exclusivity ({excl_source})', 'products': []})
    if reference.get('orphan_excl_exp'):
        barriers.append({'source': 'exclusivity', 'id': 'ODE', 'date': reference['orphan_excl_exp'],
                         'kind': 'carve_out', 'label': 'orphan drug exclusivity (orphan indication only)',
                         'products': []})
    future, hard, driver, latest = _range(barriers, today)

    active = [a for a in alternatives if a.get('active')]
    marketed = [a for a in active if a.get('marketed_since')]
    inter_excl = [{'product': a['brand'], 'date': _iso(a['first_interchangeable_excl_exp'])}
                  for a in alternatives if a.get('first_interchangeable_excl_exp')
                  and a['first_interchangeable_excl_exp'] > today]

    if marketed:
        first_m = min(marketed, key=lambda a: a['marketed_since'])
        status = 'biosimilar_on_market'
        summary = (f"{len(marketed)} of {len(active)} active biosimilars are currently listed in the FDA NDC "
                   f"Directory (earliest listing date {_iso(first_m['marketed_since'])}, {first_m['brand']}).")
    elif active:
        status = 'licensed_not_confirmed_marketed'
        summary = (f"{len(active)} biosimilars are licensed but none is listed in the FDA NDC Directory; launch "
                   f"may be held by patents or settlements.")
    elif hard:
        status = 'blocked_until'
        summary = f"No biosimilar can be licensed before approx. {_iso(driver['date'])} ({driver['label']})."
    else:
        status = 'no_statutory_barrier'
        summary = ('Reference product exclusivity has ended and no biosimilar is licensed yet; patents may still '
                   'block entry.')

    caveats = list(BIOLOGIC_CAVEATS) + ([NDC_CAVEAT] if marketed else [])
    if follow_ons:
        caveats.append('Other licensed products of the same molecule are separate 351(a) products, not biosimilars, '
                       'and cannot be substituted at the pharmacy: ' + ', '.join(sorted(follow_ons)) + '.')
    if reference.get('patent_list_provided'):
        caveats.append('The reference product sponsor provided a BPCIA patent list (Purple Book); its patents are '
                       'not dated in the data.')
    if inter_excl:
        caveats.append('A first-interchangeable exclusivity is running: other biosimilars cannot be designated '
                       'interchangeable until it ends: ' + '; '.join(f"{x['product']} to {x['date']}" for x in inter_excl) + '.')
    if excl_source.startswith('computed'):
        caveats.append('Reference exclusivity was computed from the first licensure date; the Purple Book gives no date.')
    return {
        'path': 'biologic', 'reference': reference['brand'], 'application': f"BLA{reference['bla']}",
        'as_of': _iso(today), 'status': status, 'summary': summary,
        'estimate': {'earliest_possible': _iso(driver['date']) if driver else (_iso(today) if not active else None),
                     'latest_listed': _iso(latest['date']) if latest else None,
                     'driver': driver['label'] if driver else None,
                     'filing_allowed_from': _iso(filing_bar)},
        'biosimilars': {'licensed_active': len(active),
                        'interchangeable_active': sum(bool(a.get('is_interchangeable')) for a in active),
                        'listed_in_ndc_directory': [{'product': a['brand'], 'since': _iso(a['marketed_since'])}
                                               for a in sorted(marketed, key=lambda a: a['marketed_since'])],
                        'not_listed': sorted(a['brand'] for a in active if not a.get('marketed_since'))},
        'first_interchangeable_exclusivity': inter_excl,
        'other_351a_products': sorted(follow_ons),
        'barriers': [_public(b, today) for b in barriers],
        'caveats': caveats}


# ------------------------------------------------------------------ database layer
def _marketed_since(db, prefix, numbers, today):
    """Earliest start-marketing date per application among NDC Directory products still listed."""
    if not numbers or not db.query("SELECT to_regclass('fda.latest_ndc_product') AS t")[0]['t']:
        return {}
    rows = db.query(
        'SELECT appl_no, min(start_marketing) AS since FROM fda.latest_ndc_product '
        'WHERE appl_prefix = %s AND appl_no = ANY(%s) AND (end_marketing IS NULL OR end_marketing > %s) '
        'GROUP BY appl_no', (prefix, list(numbers), today))
    return {r['appl_no']: r['since'] for r in rows}


def entry_timing(family, path, typed=None, today=None):
    """Fetch the reference product, alternatives, patents and exclusivities for a family and compute entry timing."""
    from switchagent import db, resolver
    from switchagent.orchestrator.plan import pick_reference
    today = today or date.today()
    fam = resolver.build_family(path, family)
    small = path == 'small_molecule'
    ref = pick_reference(fam.get('reference_products') or [], typed, small_molecule=small)
    if not ref:
        return {'path': path, 'family': family, 'status': 'no_reference_product', 'as_of': _iso(today),
                'summary': f'No reference product found for {family}.', 'caveats': []}
    releases = {r['source']: r['m'] for r in db.query(
        'SELECT source, max(release_month) AS m FROM fda.ingest_release GROUP BY source')}

    if small:
        rel = "(SELECT release_id FROM fda.ingest_release WHERE source = 'orange_book' ORDER BY release_month DESC LIMIT 1)"
        nda = ref['nda_number']
        patents = db.query(f"SELECT * FROM fda.ob_patent WHERE release_id = {rel} AND appl_type = 'N' AND appl_no = %s",
                           (nda,))
        excl = db.query(f"SELECT * FROM fda.ob_exclusivity WHERE release_id = {rel} AND appl_type = 'N' "
                        'AND appl_no = %s', (nda,))
        andas = db.query("SELECT appl_no, applicant_full_name, te_code, approval_date, product_type, dosage_form, route "
                         "FROM fda.latest_ob WHERE appl_type = 'A' AND fda.ingredient_family(ingredient) = %s", (family,))
        since = _marketed_since(db, 'ANDA', {a['appl_no'] for a in andas}, today)
        generics = [{'anda': a['appl_no'], 'applicant': a['applicant_full_name'], 'te_code': a['te_code'],
                     'approval_date': a['approval_date'], 'product_type': a['product_type'],
                     'dosage_form': a['dosage_form'], 'route': a['route'], 'marketed_since': since.get(a['appl_no'])}
                    for a in andas]
        out = small_molecule_entry({'brand': ref['brand'], 'nda': nda, 'approval_date': ref.get('approval_date'),
                                    'dosage_forms': ref.get('dosage_forms') or []}, patents, excl, generics, today)
        out['sources'] = {'orange_book': _iso(releases.get('orange_book'))}
    else:
        bla = ref['bla_number']
        row = db.query('SELECT min(first_licensure_date) AS first, max(ref_product_excl_exp) AS excl, '
                       'max(orphan_excl_exp) AS orphan, bool_or(patent_list_provided) AS plp '
                       'FROM fda.latest_pb WHERE bla_number = %s', (bla,))[0]
        alts = fam.get('alternatives') or []
        since = _marketed_since(db, 'BLA', {a['bla_number'] for a in alts}, today)
        out = biologic_entry(
            {'brand': ref['brand'], 'bla': bla, 'approval_date': ref.get('approval_date'),
             'first_licensure_date': row['first'], 'ref_product_excl_exp': row['excl'],
             'orphan_excl_exp': row['orphan'], 'patent_list_provided': row['plp']},
            [{**a, 'marketed_since': since.get(a['bla_number'])} for a in alts], today,
            follow_ons=[p['brand'] or p['generic_name'] for p in fam.get('reference_products') or []
                        if p is not ref and p.get('active') and (p['brand'] or p['generic_name']) != ref['brand']])
        out['sources'] = {'purple_book': _iso(releases.get('purple_book'))}
    ndc = db.query("SELECT effective_from FROM pricing.latest_release WHERE source = 'fda_ndc'") \
        if db.query("SELECT to_regclass('pricing.latest_release') AS t")[0]['t'] else []
    out['sources']['fda_ndc_directory'] = _iso(ndc[0]['effective_from']) if ndc else None
    out['family'] = family
    return out
