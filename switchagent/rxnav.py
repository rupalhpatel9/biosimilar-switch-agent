"""RxNav (NLM RxNorm) client: second opinion for misspellings/synonyms and source of RxCUI ids.

Read-only. Responses are cached in fda.rxnav_cache for CACHE_DAYS. Failures raise RxNavError; callers treat them
as "no second opinion" and add a warning instead of failing the resolution.
"""
import json
import ssl
import urllib.parse
import urllib.request

from . import db
from .normalize import norm_name

BASE = 'https://rxnav.nlm.nih.gov/REST'
CACHE_DAYS = 30
_UA = {'User-Agent': 'switchagent/0.1 (drug name resolver)'}


def _ssl_context():
    # python.org builds on macOS ship without root certificates; certifi supplies them.
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


class RxNavError(RuntimeError):
    pass


def _get(path: str, params: dict, cache_key: str) -> dict:
    hit = db.query("SELECT response FROM fda.rxnav_cache WHERE cache_key = %s "
                   "AND fetched_at > now() - make_interval(days => %s)", (cache_key, CACHE_DAYS))
    if hit:
        return hit[0]['response']
    url = f'{BASE}/{path}?{urllib.parse.urlencode(params)}'
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=10, context=_ssl_context()) as r:
            data = json.loads(r.read())
    except Exception as e:  # noqa: BLE001
        raise RxNavError(f'RxNav request failed: {e}') from e
    db.query("INSERT INTO fda.rxnav_cache (cache_key, response) VALUES (%s, %s::jsonb) "
             "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, fetched_at = now()",
             (cache_key, json.dumps(data)))
    return data


def approximate(term: str, limit: int = 5) -> list:
    """Best RxNorm concepts for a (possibly misspelled) term: [{rxcui, name, score}], best first, one per rxcui."""
    t = norm_name(term)
    data = _get('approximateTerm.json', {'term': t, 'maxEntries': limit * 2}, f'approx|{t}')
    seen, out = set(), []
    for c in data.get('approximateGroup', {}).get('candidate', []) or []:
        if c.get('source') != 'RXNORM' or not c.get('name') or c['rxcui'] in seen:
            continue
        seen.add(c['rxcui'])
        out.append({'rxcui': c['rxcui'], 'name': c['name'], 'score': float(c.get('score', 0))})
    return out[:limit]


def ingredients_of(rxcui: str) -> list:
    """Active-ingredient concepts (tty=IN) behind a drug concept: [{rxcui, name}]."""
    data = _get(f'rxcui/{rxcui}/related.json', {'tty': 'IN'}, f'related-in|{rxcui}')
    out = []
    for g in data.get('relatedGroup', {}).get('conceptGroup', []) or []:
        for p in g.get('conceptProperties', []) or []:
            out.append({'rxcui': p['rxcui'], 'name': p['name']})
    return out


def rxcui_for_name(name: str):
    """Exact-ish RxCUI for a name (e.g. a generic ingredient), or None."""
    t = norm_name(name)
    data = _get('rxcui.json', {'name': t, 'search': 2}, f'rxcui|{t}')
    ids = data.get('idGroup', {}).get('rxnormId') or []
    return ids[0] if ids else None
