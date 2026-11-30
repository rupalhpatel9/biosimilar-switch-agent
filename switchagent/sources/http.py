"""Polite, cached HTTP for the evidence sources. Read-only GETs only.

Responses are cached in evidence.http_cache. The cache key never contains API keys. A source-specific minimum gap
between requests keeps us inside the public rate limits (PubMed: 3 requests/s without a key, 10/s with one).
"""
import hashlib
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import db

_UA = {'User-Agent': 'switchagent/0.1 (biosimilar switch research; read-only)'}
_last_call = {}


class SourceError(RuntimeError):
    pass


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _min_gap(source: str) -> float:
    if source == 'pubmed':
        db.load_env()
        return 0.12 if os.environ.get('NCBI_API_KEY') else 0.4
    return {'clinicaltrials': 0.25, 'label': 0.3}.get(source, 0.3)


def _cache_key(source: str, base: str, params: dict) -> str:
    return source + '|' + base + '?' + urllib.parse.urlencode(sorted(params.items()))


def fetch(source: str, base: str, params: dict, as_text: bool = False, ttl_days: int = 7, secret: dict = None):
    """GET base?params (plus secret params such as api_key, never cached). Returns parsed JSON, or {'xml': text}.

    A 404 returns {'_http_status': 404} (openFDA uses 404 for "no matches").
    """
    key = _cache_key(source, base, params)
    hit = db.query("SELECT response FROM evidence.http_cache WHERE cache_key = %s "
                   "AND fetched_at > now() - make_interval(days => %s)", (key, ttl_days))
    if hit:
        return hit[0]['response']
    q = dict(params, **(secret or {}))
    url = f'{base}?{urllib.parse.urlencode(q)}'
    last = None
    for attempt in range(4):
        wait = _min_gap(source) - (time.time() - _last_call.get(source, 0))
        if wait > 0:
            time.sleep(wait)
        _last_call[source] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=30,
                                        context=_ssl_context()) as r:
                body = r.read().decode('utf-8')
            data = {'xml': body} if as_text else json.loads(body)
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                data = {'_http_status': 404}
                break
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise SourceError(f'{source}: HTTP {e.code} for {base}') from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        time.sleep(1.5 * (2 ** attempt))
    else:
        raise SourceError(f'{source}: gave up after retries ({last})')
    db.query("INSERT INTO evidence.http_cache (cache_key, response) VALUES (%s, %s::jsonb) "
             "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, fetched_at = now()",
             (key, json.dumps(data)))
    return data


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()
