"""Local web server for live resolver tests: serves ui/ and a JSON API. Standard library only.

  .venv/bin/python -m switchagent.server          # http://127.0.0.1:8765

  GET /api/resolve?q=remicade                                    resolve a typed name
  GET /api/resolve?q=remicaid&family=infliximab&path=biologic&name=remicade    confirm a candidate
  add &nocache=1 to skip the answer cache
  GET /api/health
  GET /api/families                                              drug families in the evidence store
  GET /api/indications?family=infliximab                         indication vocabulary + approved/studied for a drug
  GET /api/search?q=...&mode=hybrid|semantic|keyword|rerank|compare&family=infliximab&k=10&per_doc=1
  GET /api/extract?q=...&family=infliximab&indication=ra,cd      top study abstracts -> structured fields (Phase 3.8).
      Reuses stored extractions; new ones call the Extractor model (Claude Sonnet 5.5 by default; costs money).
  GET /api/run?q=...&indication=ra,cd       start one Orchestrator run in the background (Phase 5.8); returns
      {session_id}. One run at a time; costs money (Sonnet 5.5 + any new extractions), capped at $1 per run.
  GET /api/session?id=<session_id>          a run's stored trace: status, totals, steps, final answer (poll while running)
  GET /api/sessions                         the 20 most recent runs
  Phase 9: /api/run also takes synthesize=1 (default; 0 = Orchestrator only) and optional patient factors from a fixed
      vocabulary: allergies=latex,polysorbate_80  prior_reaction=<product name>  setting=infusion_center
  GET /api/dossier?id=<session_id>          the run's dossier (dossier/v1). Patient fit only while this server runs.
  GET /api/dossier?sample=X1                a stored Phase 8 dossier (X1..X4), no cost
  GET /api/factors                          the patient-factor vocabulary (allergens, settings)
  GET /api/ingest?family=bevacizumab        status of a background evidence load (a run pauses while one is loading)
  Phase 10 (long-term memory, migration 011):
  GET /api/memory?family=&reference=        stored dossiers for a drug, newest first, with their age in days
  GET /api/recheck?id=<dossier_id>          re-check a stored dossier's time-sensitive facts by code ($0)
  GET /api/dossier?id=...&allergies=...     a stored dossier opened for reuse; patient factors re-run the
                                            patient-fit screen on it by code (shown, never stored)
  Phase 11 (guardrails, migration 012): questions to /api/run, /api/search and /api/extract are screened by code for
  patient identifiers (blocked, never stored) and out-of-scope requests (declined) before anything else runs.
  GET  /api/audit?id=<dossier_id>           the run's audit trail (steps, sources, verification, tree, versions, costs)
  GET  /api/signoff?id=<dossier_id>         sign-off state (DRAFT / SIGNED / REJECTED) and claim challenges
  POST /api/signoff   {"id","initials","role","decision","notes"}      pharmacist sign-off (initials + role only)
  POST /api/challenge {"id","claim_id","initials","note"}              challenge one claim
Binds to localhost only. Read-only against the FDA tables. Writes: the RxNav response cache, evidence.extraction /
evidence.verification and reports/extract_costs.jsonl for new extractions, agent.session / agent.step for runs, and
the evidence tables when a run starts a background ingestion (ensure_evidence).
"""
import json
import mimetypes
import threading
import time
import traceback
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db, embed, indications, rerank, scope, search
from .resolver import resolve

SEARCH_MODES = ('semantic', 'keyword', 'hybrid', 'rerank')
MODE_OPTS = {'rerank': {'design_weight': True, 'indication_weight': True}}   # the pipeline: MedCPT rerank + design + indication
UI = Path(__file__).resolve().parent.parent / 'ui'
HOST, PORT = '127.0.0.1', 8765


def _json_default(o):
    from decimal import Decimal
    from uuid import UUID
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, UUID):
        return str(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    raise TypeError(f'not serializable: {type(o)}')


def _guard(q: str, endpoint: str):
    """Phase 11.1-11.2: identifier screen and scope check by code, before any search, storage or model call."""
    from .guardrails import drug_checks, screen_question
    detect, is_drug = drug_checks()

    def safe(fn):
        def inner(x):
            try:
                return fn(x)
            except Exception:  # noqa: BLE001 - no drug list: treat as not a drug name
                return False
        return inner if fn else None
    return screen_question(q, endpoint=endpoint, detect=detect, is_drug=safe(is_drug))


def _search(qs: dict) -> dict:
    """Evidence search for the UI. Read-only. mode=compare runs all three modes on the same question."""
    q = (qs.get('q') or '').strip()[:500]
    if not q:
        return {'error': 'empty question', 'results': {}}
    g = _guard(q, 'search')
    if g:
        return dict(g, results={})
    mode = qs.get('mode', 'hybrid')
    modes = SEARCH_MODES if mode == 'compare' else (mode,)
    if any(m not in SEARCH_MODES for m in modes):
        return {'error': f'unknown mode {mode}', 'results': {}}
    try:
        k = max(1, min(int(qs.get('k', 10)), 50))
    except ValueError:
        k = 10
    family = (qs.get('family') or '').strip() or None
    per_doc = qs.get('per_doc') == '1'
    # Indications: picked in the UI (optional) win over those found in the question; a clash is asked, not guessed.
    selected, found = indications.parse_keys(qs.get('indication')), indications.detect(q)
    ind_source = qs.get('ind_source')
    if indications.conflicts(selected, found) and ind_source not in ('selected', 'question'):
        lab = lambda ks: ', '.join(indications.LABEL[k] for k in ks)  # noqa: E731
        return {'query': q, 'status': 'INDICATION_MISMATCH', 'results': {}, 'seconds': {}, 'detected': [],
                'indications_selected': selected, 'indications_found': found, 'model_was_cold': False,
                'message': f'The question mentions {lab(found)}, but the indication filter is set to {lab(selected)}. '
                           'Which should the search favor?'}
    if ind_source == 'question' or not selected:
        active, active_source = found, 'question'
    else:
        active, active_source = selected, 'selected'
    p = scope.plan(q, family)                    # which drug is this about, and do we have evidence for it?
    base = {'query': q, 'status': p['status'], 'detected': p['detected'], 'coverage': p['coverage'],
            'indications': [{'key': i, 'label': indications.LABEL[i]} for i in active], 'indication_source': active_source,
            'families': p['families'], 'missing': p.get('missing', []), 'warnings': p['warnings'],
            'message': p.get('message'), 'k': k, 'per_doc': per_doc, 'model': embed.encoder().model_name, 'reranker': rerank.MODEL_NAME}
    if p['status'] != 'OK':
        return dict(base, results={}, seconds={}, model_was_cold=False, family=family)
    family = p['families']
    model_cold = (not embed.encoder().loaded() and any(m != 'keyword' for m in modes)) or (rerank._model is None and 'rerank' in modes)
    out, timings = {}, {}
    for m in modes:
        t0 = time.time()
        extra = {'question_indications': active or None} if m == 'rerank' else {}
        rows = search.search(q, family=family, mode=m, k=k, per_doc=per_doc, **MODE_OPTS.get(m, {}), **extra)
        timings[m] = round(time.time() - t0, 2)
        for r in rows:
            r['text'] = r['text'][:4000]
            r.pop('metadata', None)
        out[m] = rows
    return dict(base, family=', '.join(family), model_was_cold=model_cold, seconds=timings, results=out)


_extract_lock = threading.Lock()   # one extraction request at a time: keeps the cost guard meaningful


def _extract(qs: dict) -> dict:
    """Evidence table for a question (Phase 3.8). New extractions call the Extractor model and are stored."""
    from .extract.pipeline import extract_for_question
    q = (qs.get('q') or '').strip()[:500]
    if not q:
        return {'error': 'empty question'}
    g = _guard(q, 'extract')
    if g:
        return g
    family = (qs.get('family') or '').strip() or None
    selected = indications.parse_keys(qs.get('indication')) or None
    if not _extract_lock.acquire(timeout=1):
        return {'error': 'another extraction is still running; try again when it finishes'}
    try:
        return extract_for_question(q, family=family, selected_indications=selected,
                                    log=lambda m: print('  [extract]', m))
    finally:
        _extract_lock.release()


DOSSIERS = Path(__file__).resolve().parent.parent / 'reports' / 'dossiers'      # population dossiers only
SAMPLES = Path(__file__).resolve().parent.parent / 'reports' / 'phase8_final_2026-11-20'
SAMPLE_IDS = ('X1', 'X2', 'X3', 'X4')


def _patient_factors(qs: dict):
    """Patient factors from the query string, fixed vocabulary only (validated by the screener). None if empty."""
    from .screener.screen import validate
    raw = {'allergies': [a for a in (qs.get('allergies') or '').split(',') if a.strip()],
           'prior_reaction': (qs.get('prior_reaction') or '').strip() or None,
           'setting': (qs.get('setting') or '').strip() or None}
    f = validate(raw)
    return f if (f['allergies'] or f['prior_reaction'] or f['setting']) else None


def _save_population(d: dict):
    """Keep the population dossier for later viewing. Patient fit is removed: patient factors are never stored."""
    try:
        DOSSIERS.mkdir(parents=True, exist_ok=True)
        pop = {k: v for k, v in d.items() if k != 'patient_fit'}
        (DOSSIERS / f"{d['session_id']}.json").write_text(json.dumps(pop, default=_json_default, indent=1))
    except Exception:  # noqa: BLE001 - not saved is not fatal; the dossier is still served from memory
        traceback.print_exc()


_rechecks = {}           # dossier_id -> latest re-check result (memory only), shown when the stored dossier is opened


def _audit(qs: dict) -> dict:
    """Phase 11.5: one file per dossier for audit: the run's steps, sources, verification results, strategy tree,
    versions and costs. Built from records that already exist; nothing patient-specific is included."""
    from .extract.extractor import PROMPT_VERSION as EXTRACT_PROMPT
    from .verify.judge import PROMPT_VERSION as VERIFY_PROMPT
    from .memory import history as H
    from .guardrails import signoff
    sid = (qs.get('id') or '').strip()
    if not sid or any(c not in '0123456789abcdef-' for c in sid.lower()):
        return {'error': 'missing or bad id'}
    from .orchestrator.session import get_store
    info = _runs.get(sid) or {}
    row = (info['store'].load(sid) if info.get('store') else None) or get_store().load(sid)
    stored = H.get(sid) if H.ready() else None
    d = (stored or {}).get('dossier') or (info.get('dossier') and H.population(info['dossier']))
    if row is None and d is None:
        return {'error': 'no run or dossier with this id'}
    sess = {k: (row or {}).get(k) for k in ('session_id', 'question', 'status', 'created_at', 'updated_at', 'models',
                                             'limits', 'totals', 'plan', 'resolved', 'tried_queries', 'evidence',
                                             'gaps', 'error')}
    out = {'schema': 'audit/v1', 'dossier_id': sid, 'generated_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
           'versions': {'extractor_prompt': EXTRACT_PROMPT, 'verifier_prompt': VERIFY_PROMPT,
                        'dossier_schema': (d or {}).get('schema')},
           'session': sess, 'steps': (row or {}).get('steps', []),
           'sources': [{k: c.get(k) for k in ('id', 'kind', 'status', 'source', 'source_url', 'as_of', 'quote')}
                       for c in (d or {}).get('citations') or []],
           'strategy_tree': (d or {}).get('strategy_tree'), 'recommendation': (d or {}).get('recommendation'),
           'gaps': (d or {}).get('gaps'), 'synthesis_run': (d or {}).get('run'), 'memory': (d or {}).get('memory'),
           'signoff': signoff.status(sid) if signoff.ready() else None,
           'note': 'Population level only: patient factors and patient fit are never stored, so they are not here.'}
    return json.loads(json.dumps(out, default=_json_default))


def _signoff_post(path: str, body: dict) -> dict:
    from .guardrails import signoff
    did = str(body.get('id') or '').strip()
    if not did or any(c not in '0123456789abcdef-' for c in did.lower()):
        return {'error': 'missing or bad id'}
    if not signoff.ready():
        return {'error': 'sign-off is not set up: apply migrations/012_signoff.sql'}
    try:
        if path == '/api/signoff':
            return signoff.sign(did, body.get('initials'), body.get('role'), body.get('decision'), body.get('notes'))
        return signoff.challenge(did, body.get('claim_id'), body.get('initials'), body.get('note'))
    except ValueError as e:
        return {'error': str(e)}


def _memory(qs: dict) -> dict:
    from .memory import freshness as F, history as H
    fam = (qs.get('family') or '').strip().lower()
    if not fam:
        return {'error': 'missing family'}
    if not H.ready():
        return {'ready': False, 'dossiers': []}
    rows = H.history(fam, (qs.get('reference') or '').strip() or None, limit=10)
    return {'ready': True, 'max_age_days': F.MAX_AGE_DAYS,
            'dossiers': [dict({k: r.get(k) for k in ('dossier_id', 'created_at', 'reference', 'question', 'level',
                                                      'best_product', 'source')}, age_days=F.age_days(r['created_at']))
                         for r in rows]}


def _recheck(qs: dict) -> dict:
    from .memory import reuse as R
    did = (qs.get('id') or '').strip()
    if not did or any(c not in '0123456789abcdef-' for c in did.lower()):
        return {'error': 'missing or bad id'}
    out = R.recheck(did)
    if 'error' not in out:
        _rechecks[did] = out
    return out


def _dossier(qs: dict) -> dict:
    sample = (qs.get('sample') or '').strip().upper()
    if sample:
        if sample not in SAMPLE_IDS:
            return {'error': f'unknown sample {sample}'}
        d = json.loads((SAMPLES / f'{sample}_dossier.json').read_text())
        from .guardrails import escalation
        return dict(d, sample=sample, escalations=escalation.escalations(d),
                    signoff={'state': 'DRAFT', 'available': False, 'note': 'stored report: sign-off needs a run dossier'})
    sid = (qs.get('id') or '').strip()
    if not sid or any(c not in '0123456789abcdef-' for c in sid.lower()):
        return {'error': 'missing or bad id'}
    try:
        factors = _patient_factors(qs)
    except ValueError as e:
        return {'error': f'patient factors: {e}'}
    info = _runs.get(sid) or {}
    if info.get('dossier') and not factors:
        return _decorate(sid, info['dossier'])
    from .memory import history as H, reuse as R
    row = H.get(sid) if H.ready() else None
    if row is not None:
        d = R.stored_view(row, _rechecks.get(sid))
    else:
        f = DOSSIERS / f'{sid}.json'
        if not f.is_file():
            return {'error': 'no dossier for this run (Orchestrator only, still running, or it failed)'}
        d = json.loads(f.read_text())
    return _decorate(sid, _dossier_body(sid, d, factors))


def _decorate(sid, d):
    """Phase 11: escalations (code) and the sign-off state go with every served dossier."""
    if not isinstance(d, dict) or 'error' in d:
        return d
    from .guardrails import escalation, signoff
    d = dict(d, escalations=escalation.escalations(d))
    try:
        d['signoff'] = signoff.status(sid)
    except Exception:  # noqa: BLE001
        d['signoff'] = {'state': 'DRAFT', 'available': False}
    return d


def _dossier_body(sid, d, factors):
    from .memory import reuse as R
    if factors:                       # re-run the patient-fit screen on the stored dossier by code; never stored
        d = {k: v for k, v in d.items() if k != 'patient_fit'}
        d['patient_fit'] = R.patient_fit(d, factors)
    elif 'patient_fit' not in d:
        d['patient_fit_note'] = 'Patient fit is not kept after the run ends; add a patient check to re-run it.'
    return d


_run_lock = threading.Lock()        # one Orchestrator run at a time (cost guard; the local encoders are shared)
_runs = {}                          # session_id -> {'store', 'thread', 'error'} for runs started by this server


def _run_start(qs: dict) -> dict:
    """Start an Orchestrator run in a background thread and return its session id at once (Phase 5.8)."""
    import uuid
    from .orchestrator.agent import run
    from .orchestrator.session import get_store
    q = (qs.get('q') or '').strip()[:500]
    if not q:
        return {'error': 'empty question'}
    g = _guard(q, 'run')
    if g:
        return g
    if not _run_lock.acquire(blocking=False):
        busy = next((k for k, v in _runs.items() if v['thread'].is_alive()), None)
        return {'error': 'another agent run is still going; wait for it to finish', 'running': busy}
    try:
        factors = _patient_factors(qs)
    except ValueError as e:
        _run_lock.release()
        return {'error': f'patient factors: {e}'}
    synth = qs.get('synthesize', '1') != '0'
    sid, store = str(uuid.uuid4()), get_store()
    inds = indications.parse_keys(qs.get('indication')) or None

    def _go():
        try:
            kw = {'synthesize': True} if synth else {}
            if factors:
                kw['patient_factors'] = factors
            res = run(q, indications=inds, store=store, session_id=sid, **kw) or {}
            if isinstance(res, dict) and res.get('dossier'):
                _runs[sid]['dossier'] = res['dossier']          # memory only: this copy may hold patient fit
                _save_population(res['dossier'])
        except Exception as e:  # noqa: BLE001 - recorded for the poller; run() itself records model errors
            traceback.print_exc()
            _runs[sid]['error'] = f'{type(e).__name__}: {e}'
        finally:
            _run_lock.release()

    t = threading.Thread(target=_go, daemon=True)
    _runs[sid] = {'store': store, 'thread': t, 'error': None, 'question': q, 'dossier': None,
                  'synthesize': synth, 'patient': bool(factors)}
    t.start()
    return {'session_id': sid, 'persisted': getattr(store, 'persistent', False), 'synthesize': synth,
            'patient_factors': bool(factors)}


def _session(qs: dict) -> dict:
    """A run's trace for the UI: the stored session row and steps (from Postgres, or this server's memory store)."""
    sid = (qs.get('id') or '').strip()
    if not sid:
        return {'error': 'missing id'}
    info = _runs.get(sid)
    if info:
        row = info['store'].load(sid)
    else:
        from .orchestrator.session import get_store
        row = get_store().load(sid)
    if row is None:
        return {'session_id': sid, 'status': 'starting' if info else 'unknown', 'steps': [],
                'error': info and info['error']}
    row = dict(row)
    row['running'] = bool(info and info['thread'].is_alive())
    row['server_error'] = info and info['error']
    final = [st for st in row.get('steps', []) if st.get('kind') == 'system' and
             'final_answer' in (st.get('summary') or {})]
    row['answer'] = final[-1]['summary']['final_answer'] if final else None
    row['has_dossier'] = bool((info or {}).get('dossier')) or (DOSSIERS / f'{sid}.json').is_file()
    row['synthesize'] = (info or {}).get('synthesize')
    wait = [st for st in row.get('steps', []) if st.get('tool') == 'wait_for_evidence']
    if wait:            # paused because evidence is loading: say how far the load is, so the UI can offer a re-run
        fam = (wait[-1].get('summary') or {}).get('family')
        row['waiting_evidence'] = dict(wait[-1].get('summary') or {}, job=_ingest({'family': fam}))
    return row


def _ingest(qs: dict) -> dict:
    """Status of a background evidence load (Phase 5.7 job), for the paused-run message."""
    from .orchestrator import jobs
    fam = (qs.get('family') or '').strip()
    if not fam:
        return {'error': 'missing family'}
    st = jobs.status(fam)
    if st is None:
        return {'family': fam, 'status': 'none'}
    return {k: st.get(k) for k in ('family', 'status', 'step', 'started', 'finished', 'updated', 'error', 'coverage')}


def _sessions() -> list:
    from .orchestrator.session import PgStore
    try:
        if not PgStore().table_ready():
            return []
    except Exception:  # noqa: BLE001
        return []
    rows = db.query("SELECT session_id, question, status, created_at, totals->>'cost_usd' AS cost_usd, "
                    "totals->>'actions' AS actions, totals->>'seconds' AS seconds FROM agent.session "
                    "ORDER BY created_at DESC LIMIT 20")
    for r in rows:
        sid = str(r['session_id'])
        r['has_dossier'] = bool((_runs.get(sid) or {}).get('dossier')) or (DOSSIERS / f'{sid}.json').is_file()
    return rows


def _warm_model():
    """Load the embedding model in the background so the first semantic search is not slow. Failure is not fatal."""
    for name, load in (('embedding model', lambda: embed.encoder().query('warm up')), (rerank.MODEL_NAME, rerank.model)):
        try:
            load()
            print('Model loaded:', name)
        except Exception as e:  # noqa: BLE001
            print(f'Model not loaded ({name}); the first search will retry:', e)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, default=_json_default).encode(), 'application/json')

    def do_GET(self):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == '/api/health':
                n = db.query('SELECT count(*) AS n FROM fda.drug_names')[0]['n']
                return self._json(200, {'ok': True, 'drug_names': n})
            if url.path == '/api/resolve':
                return self._json(200, resolve(qs.get('q', ''), family=qs.get('family'), path=qs.get('path'),
                                               name=qs.get('name'), use_cache=qs.get('nocache') != '1'))
            if url.path == '/api/families':
                return self._json(200, db.query('SELECT path, family_key, count(*) AS documents FROM evidence.document_family '
                                                'GROUP BY 1, 2 ORDER BY 3 DESC'))
            if url.path == '/api/indications':
                fam = (qs.get('family') or '').strip()
                out = {'vocabulary': indications.vocabulary(), 'family': fam or None, 'approved': [], 'studied': []}
                if fam and search._has_indications():
                    out.update(indications.for_family(fam))
                return self._json(200, out)
            if url.path == '/api/search':
                return self._json(200, _search(qs))
            if url.path == '/api/extract':
                return self._json(200, _extract(qs))
            if url.path == '/api/run':
                return self._json(200, _run_start(qs))
            if url.path == '/api/session':
                return self._json(200, _session(qs))
            if url.path == '/api/sessions':
                return self._json(200, _sessions())
            if url.path == '/api/dossier':
                return self._json(200, _dossier(qs))
            if url.path == '/api/audit':
                return self._json(200, _audit(qs))
            if url.path == '/api/signoff':
                from .guardrails import signoff
                return self._json(200, signoff.status((qs.get('id') or '').strip()))
            if url.path == '/api/memory':
                return self._json(200, _memory(qs))
            if url.path == '/api/recheck':
                return self._json(200, _recheck(qs))
            if url.path == '/api/ingest':
                return self._json(200, _ingest(qs))
            if url.path == '/api/factors':
                from .screener.screen import ALLERGENS, SETTINGS
                return self._json(200, {'allergies': ALLERGENS, 'settings': sorted(SETTINGS)})
            return self._static(url.path)
        except Exception as e:  # noqa: BLE001 - report to the UI instead of dropping the connection
            traceback.print_exc()
            self._json(500, {'error': f'{type(e).__name__}: {e}'})

    def do_POST(self):
        url = urlparse(self.path)
        try:
            n = min(int(self.headers.get('Content-Length') or 0), 20000)
            body = json.loads(self.rfile.read(n) or b'{}')
            if url.path in ('/api/signoff', '/api/challenge'):
                return self._json(200, _signoff_post(url.path, body))
            return self._json(404, {'error': 'not found'})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json(500, {'error': f'{type(e).__name__}: {e}'})

    def _static(self, path: str):
        rel = 'index.html' if path in ('', '/') else path.lstrip('/')
        f = (UI / rel).resolve()
        if UI.resolve() not in f.parents and f != UI.resolve() or not f.is_file():
            return self._json(404, {'error': 'not found'})
        self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or 'application/octet-stream')

    def log_message(self, fmt, *args):  # quieter console: one line per API call
        if '/api/' in (args[0] if args else ''):
            print(f'{self.address_string()} {args[0]}')


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    threading.Thread(target=_warm_model, daemon=True).start()
    print(f'Resolver UI on http://{HOST}:{PORT}  (Ctrl+C to stop)')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
