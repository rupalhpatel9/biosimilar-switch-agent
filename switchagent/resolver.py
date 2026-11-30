"""Drug Resolver: typed name -> one FDA-grounded drug family and its alternatives, or a clear non-answer.

Order of evidence: exact match in our FDA tables, then fuzzy match, then RxNav as a second opinion.
Only an exact match is accepted without the user's confirmation. Statuses:
  EXACT                 one family matched the name exactly
  CONFIRMED             the user picked a candidate (family passed back in)
  NEEDS_CONFIRMATION    several families, or a misspelling / partial name: candidates are returned
  NOT_FOUND             nothing plausible in the FDA books or RxNav
  EMPTY                 no input
"""
import copy
import threading
import time
from collections import OrderedDict, defaultdict

from . import db, rxnav
from .normalize import clean_query

FUZZY_MIN = 0.35        # candidate floor for trigram similarity
RXNAV_IF_BELOW = 0.5    # ask RxNav too when the best fuzzy score is under this
ACTIVE_BIO_STATUS = {'Rx', 'OTC'}


# ------------------------------------------------------------------ matching
def _exact(q: str) -> list:
    return db.query('SELECT name_norm, name_kind, source, family_key, path, product_role, display_name '
                    'FROM fda.drug_names WHERE name_norm = %s', (q,))


def _fuzzy(q: str) -> list:
    """Trigram + prefix matches, best score per family."""
    rows = db.query(
        'SELECT name_norm, name_kind, source, family_key, path, product_role, display_name, '
        '       similarity(name_norm, %s) AS sim '
        'FROM fda.drug_names WHERE name_norm %% %s '
        'UNION ALL '
        "SELECT name_norm, name_kind, source, family_key, path, product_role, display_name, 0.6 AS sim "
        'FROM fda.drug_names WHERE length(%s) >= 3 AND name_norm LIKE %s '
        'ORDER BY sim DESC LIMIT 60',
        (q, q, q, q.replace('%', '') + '%'))
    return [r for r in rows if r['sim'] >= FUZZY_MIN]


def _group_candidates(rows: list, via: str, limit: int = 6) -> list:
    """Collapse name rows to one candidate per (path, family), best score first."""
    best = {}
    for r in rows:
        key = (r['path'], r['family_key'])
        score = float(r.get('sim', 1.0))
        if key not in best or score > best[key]['score']:
            best[key] = {'path': r['path'], 'family': r['family_key'], 'matched_name': r['display_name'],
                         'name_norm': r['name_norm'], 'product_role': r['product_role'],
                         'source': r['source'], 'score': round(score, 2), 'via': via}
    return sorted(best.values(), key=lambda c: -c['score'])[:limit]


def _rxnav_candidates(q: str, warnings: list) -> list:
    """Map RxNav concepts back onto our FDA families via their active ingredients."""
    try:
        concepts = rxnav.approximate(q, 4)
        found = []
        for c in concepts:
            names = [c['name']] + [i['name'] for i in rxnav.ingredients_of(c['rxcui'])]
            for n in names:
                from .normalize import norm_name
                rows = _exact(norm_name(n))
                for r in rows:
                    r = dict(r, sim=min(0.55, c['score'] / 20))
                    found.append(r)
        return _group_candidates(found, 'rxnav')
    except rxnav.RxNavError as e:
        warnings.append(f'RxNav second opinion unavailable: {e}')
        return []


# ------------------------------------------------------------------ families
def _release_months() -> dict:
    rows = db.query("SELECT source, max(release_month) AS m FROM fda.ingest_release GROUP BY source")
    return {r['source']: r['m'].strftime('%Y-%m') for r in rows}


def _biologic_family(key: str) -> dict:
    rows = db.query(
        "SELECT * FROM fda.latest_pb WHERE "
        "(license_type LIKE '351(k)%%' AND fda.norm_name(ref_product_proper_name) = %s) "
        "OR (license_type = '351(a)' AND fda.norm_name(proper_name) = %s)", (key, key))
    by_bla = defaultdict(list)
    for r in rows:
        by_bla[r['bla_number']].append(r)
    products = []
    for bla, rs in by_bla.items():
        first = rs[0]
        is_ref = first['license_type'] == '351(a)'
        inter_dates = [r['interchangeable_approval_date'] for r in rs if r['interchangeable_approval_date']]
        products.append({
            'role': 'reference' if is_ref else 'alternative',
            'brand': first['proprietary_name'], 'generic_name': first['proper_name'],
            'applicant': first['applicant'], 'bla_number': bla, 'license_type': first['license_type'],
            'is_interchangeable': any(r['is_interchangeable'] for r in rs),
            'interchangeable_approval_date': min(inter_dates) if inter_dates else None,
            'first_interchangeable_excl_exp': next((r['first_interchangeable_excl_exp'] for r in rs if r['first_interchangeable_excl_exp']), None),
            'ref_product_excl_exp': next((r['ref_product_excl_exp'] for r in rs if r['ref_product_excl_exp']), None),
            'approval_date': min([r['approval_date'] for r in rs if r['approval_date']], default=None),
            'marketing_status': sorted({r['marketing_status'] for r in rs if r['marketing_status']}),
            'licensure': sorted({r['licensure'] for r in rs if r['licensure']}),
            'active': any(r['marketing_status'] in ACTIVE_BIO_STATUS and r['licensure'] == 'Licensed' for r in rs),
            'presentations': sorted({(r['presentation'] or '', r['strength'] or '', r['route'] or '', r['dosage_form'] or '')
                                     for r in rs}),
        })
    for p in products:
        p['presentations'] = [dict(zip(('presentation', 'strength', 'route', 'dosage_form'), t)) for t in p['presentations']]
    refs = sorted((p for p in products if p['role'] == 'reference'), key=lambda p: p['brand'] or '')
    alts = sorted((p for p in products if p['role'] == 'alternative'), key=lambda p: (not p['active'], p['brand'] or ''))
    return {'path': 'biologic', 'canonical_generic': key, 'reference_products': refs, 'alternatives': alts,
            'counts': {'reference_products': len(refs), 'alternatives': len(alts),
                       'alternatives_active': sum(p['active'] for p in alts),
                       'alternatives_interchangeable': sum(p['is_interchangeable'] for p in alts)}}


def _small_molecule_family(key: str) -> dict:
    rows = db.query('SELECT * FROM fda.latest_ob WHERE fda.ingredient_family(ingredient) = %s', (key,))
    refs_by_appl, groups = {}, defaultdict(list)
    for r in rows:
        if r['appl_type'] == 'N':
            d = refs_by_appl.setdefault(r['appl_no'], {
                'role': 'reference', 'brand': r['trade_name'], 'applicant': r['applicant_full_name'],
                'nda_number': r['appl_no'], 'is_rld': r['is_rld'], 'te_codes': set(), 'strengths': set(),
                'dosage_forms': set(), 'approval_date': None, 'product_types': set()})
            d['te_codes'].update([r['te_code']] if r['te_code'] else [])
            d['strengths'].add(r['strength'])
            d['dosage_forms'].add(f"{r['dosage_form']};{r['route']}")
            d['product_types'].add(r['product_type'])
            if r['approval_date'] and (d['approval_date'] is None or r['approval_date'] < d['approval_date']):
                d['approval_date'] = r['approval_date']
            d['is_rld'] = d['is_rld'] or r['is_rld']
        else:
            groups[(r['dosage_form'], r['route'])].append(r)
    refs = []
    for d in refs_by_appl.values():
        for k in ('te_codes', 'strengths', 'dosage_forms', 'product_types'):
            d[k] = sorted(x for x in d[k] if x)
        d['active'] = any(t != 'DISCN' for t in d['product_types'])
        refs.append(d)
    refs.sort(key=lambda d: (not d['active'], d['brand'] or ''))
    generics = []
    for (form, route), rs in groups.items():
        active = [r for r in rs if r['product_type'] != 'DISCN']
        applicants = sorted({r['applicant_full_name'] or r['applicant'] for r in active})
        generics.append({
            'dosage_form': form, 'route': route, 'anda_products': len(rs), 'anda_products_active': len(active),
            'applicants_active': len(applicants), 'top_applicants': applicants[:8],
            'te_codes': sorted({r['te_code'] for r in rs if r['te_code']}),
            'a_rated_active_products': sum(1 for r in active if r['te_a_rated'])})
    generics.sort(key=lambda g: -g['anda_products_active'])
    return {'path': 'small_molecule', 'canonical_generic': key, 'reference_products': refs,
            'ingredient_strings': sorted({r['ingredient'] for r in rows}),
            'generics': generics[:12],
            'counts': {'reference_products': len(refs),
                       'anda_products': sum(g['anda_products'] for g in generics),
                       'anda_products_active': sum(g['anda_products_active'] for g in generics),
                       'a_rated_active_products': sum(g['a_rated_active_products'] for g in generics)}}


def build_family(path: str, key: str) -> dict:
    return _biologic_family(key) if path == 'biologic' else _small_molecule_family(key)


# ------------------------------------------------------------------ public API
# ------------------------------------------------------------------ answer cache
# In-memory, per process. An answer is reused for CACHE_TTL seconds, but only while the loaded data is unchanged:
# the key includes a data version (newest release id and count), so loading a new Orange/Purple Book release makes
# every cached answer miss automatically. Answers carrying an "unavailable" warning (RxNav down) are never stored.
CACHE_TTL = 3600
CACHE_MAX = 500
_cache: 'OrderedDict' = OrderedDict()
_cache_lock = threading.Lock()
_version = {'value': None, 'at': 0.0}


def _data_version() -> tuple:
    now = time.time()
    if _version['value'] is None or now - _version['at'] > 30:   # re-read at most every 30 s
        r = db.query('SELECT max(release_id) AS m, count(*) AS n FROM fda.ingest_release')[0]
        _version.update(value=(r['m'], r['n']), at=now)
    return _version['value']


def cache_clear() -> None:
    with _cache_lock:
        _cache.clear()
    _version.update(value=None, at=0.0)


def resolve(text: str, family: str = None, path: str = None, name: str = None, with_rxcui: bool = True,
            use_cache: bool = True) -> dict:
    """Resolve a typed drug name, with a short-lived answer cache. See _resolve for the logic.

    The result gains 'cache': {'hit': bool, 'age_seconds': int}.
    """
    key = ((text or '').strip().lower(), family, path, name, with_rxcui, _data_version() if use_cache else None)
    now = time.time()
    if use_cache:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and now - hit[0] <= CACHE_TTL:
                _cache.move_to_end(key)
                out = copy.deepcopy(hit[1])
                out['cache'] = {'hit': True, 'age_seconds': int(now - hit[0])}
                return out
    result = _resolve(text, family, path, name, with_rxcui)
    if use_cache and not any('unavailable' in w for w in result['warnings']):
        with _cache_lock:
            _cache[key] = (now, copy.deepcopy(result))
            while len(_cache) > CACHE_MAX:
                _cache.popitem(last=False)
    result['cache'] = {'hit': False, 'age_seconds': 0}
    return result


def _resolve(text: str, family: str = None, path: str = None, name: str = None, with_rxcui: bool = True) -> dict:
    """Resolve a typed drug name. Pass family+path (and optionally name) to confirm a candidate."""
    raw = (text or '').strip()
    result = {'input': raw, 'status': 'EMPTY', 'warnings': [], 'candidates': []}
    if not raw and not family:
        return result
    q = clean_query(raw) if raw else ''
    result['query'] = q
    warnings = result['warnings']

    if family and path:                                    # user confirmed a candidate
        result['status'] = 'CONFIRMED'
        result['match'] = {'matched_via': 'user_confirmed', 'name': name}
        role_rows = db.query('SELECT product_role, name_kind FROM fda.drug_names WHERE family_key = %s AND path = %s '
                             'AND name_norm = %s', (family, path, name or q)) if (name or q) else []
        roles = {r['product_role'] for r in role_rows}
        result['input_role'] = 'molecule' if 'molecule' in roles else (sorted(roles)[0] if roles else 'unknown')
        return _finish(result, path, family, with_rxcui)

    rows = _exact(q)
    groups = {(r['path'], r['family_key']) for r in rows}
    if len(groups) == 1:
        (p, fam), = groups
        roles = {r['product_role'] for r in rows}
        result['status'] = 'EXACT'
        result['input_role'] = 'molecule' if 'molecule' in roles else sorted(roles)[0]
        result['match'] = {'matched_via': 'exact_name', 'name': rows[0]['display_name'], 'source': rows[0]['source']}
        return _finish(result, p, fam, with_rxcui)
    if len(groups) > 1:
        result['status'] = 'NEEDS_CONFIRMATION'
        result['reason'] = 'The name belongs to more than one drug family. Pick the one you mean.'
        result['candidates'] = _group_candidates([dict(r, sim=1.0) for r in rows], 'exact')
        return result

    fuzzy = _group_candidates(_fuzzy(q), 'fuzzy') if len(q) >= 3 else []
    best = fuzzy[0]['score'] if fuzzy else 0.0
    rx = _rxnav_candidates(q, warnings) if (len(q) >= 3 and best < RXNAV_IF_BELOW) else []
    merged = {}
    for c in fuzzy + rx:
        k = (c['path'], c['family'])
        if k not in merged or c['score'] > merged[k]['score']:
            merged[k] = c
    cands = sorted(merged.values(), key=lambda c: -c['score'])[:6]
    if cands:
        result['status'] = 'NEEDS_CONFIRMATION'
        result['reason'] = ('No exact match. These are the closest drugs in the FDA books; '
                            'nothing is chosen for you.')
        result['candidates'] = cands
    else:
        result['status'] = 'NOT_FOUND'
        result['reason'] = ('Not found in the FDA Purple Book or Orange Book, and RxNav had no match. '
                            'It may be OTC-only, unapproved, non-US, or spelled very differently.')
    return result


def _finish(result: dict, path: str, family: str, with_rxcui: bool) -> dict:
    fam = build_family(path, family)
    result['resolved'] = fam
    months = _release_months()
    result['data_as_of'] = months
    if with_rxcui:
        try:
            result['rxcui'] = rxnav.rxcui_for_name(family)
        except rxnav.RxNavError as e:
            result['rxcui'] = None
            result['warnings'].append(f'RxCUI lookup unavailable: {e}')
    if path == 'biologic':
        result['warnings'].append(
            f"Interchangeability and licensure come from the Purple Book snapshot of {months.get('purple_book')}. "
            'Confirm in the live Purple Book before acting. Approval is not the same as commercial availability.')
        if not fam['reference_products']:
            result['warnings'].append('No reference product (351(a)) was found for this family in the latest snapshot.')
        if not fam['alternatives']:
            result['warnings'].append('No licensed biosimilar of this product was found in the latest snapshot.')
    else:
        result['warnings'].append(
            f"TE codes and product status come from the Orange Book release of {months.get('orange_book')}. "
            'Salt forms are grouped under one active ingredient; check ingredient_strings.')
        if not fam['reference_products']:
            result['warnings'].append('No NDA (brand) product was found for this ingredient in the latest release.')
    return result
