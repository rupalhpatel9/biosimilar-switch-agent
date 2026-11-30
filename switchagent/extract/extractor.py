"""The Extractor: one abstract -> a study record where every reported value has a word-for-word quote.

Loop (build guide 5.1 / Phase 3): ask the model for all fields (JSON schema enforced) -> check every field
(schema.check_field: allowed values, quote found in the abstract, number in its quote) -> send ONLY the failed fields
back with the exact problem, up to MAX_RETRIES times -> a field that still fails becomes "not reported" with status
failed_validation. It never guesses: "not reported" is always allowed and always valid.
"""
import json
import time

from . import schema as S

PROMPT_VERSION = 'p4'   # p2: number rules, no arithmetic; p3: switch must be shown, no eligible counts; p4: outcome and discontinuation definitions aligned with the author's gold review
MAX_RETRIES = 2

SYSTEM = """You extract facts about a drug-switching study from ONE PubMed abstract, for a hospital pharmacy & therapeutics committee.

Rules
1. Use only the ABSTRACT text. Never infer, never use outside knowledge. If the abstract does not state something,
   value = "not reported" and quote = "". "not reported" is often the right answer (funding, primary endpoint).
2. Every reported value needs a quote: copy a short contiguous span (under 40 words) character for character from the
   ABSTRACT (not from the title) that shows the value. Do not paraphrase, shorten words, or fix typos inside a quote.
3. Numbers: write the number only, no units (e.g. "52", "12.8"). Every number must appear in its quote. Do no
   arithmetic except converting days/months/years to weeks and 100 minus a retention rate: never add groups,
   subtract time points, or divide counts. If the number you need is not stated, the value is "not reported".
4. Answer with the JSON object only.

Fields
""" + '\n'.join(f'- {f}: {r}' for f, r in S.FIELD_RULES.items())


def user_message(title: str, abstract: str) -> str:
    return f'TITLE (context only, do not quote): {title}\n\nABSTRACT:\n{abstract}'


def _parse(text: str) -> dict:
    t = (text or '').strip()
    if t.startswith('```'):
        t = t.strip('`').removeprefix('json').strip()
    try:
        d = json.loads(t)
    except ValueError:
        # unconstrained output: take the outermost {...} (models sometimes add a sentence or <think> text)
        a, b = t.find('{'), t.rfind('}')
        if a < 0 or b <= a:
            return {}
        try:
            d = json.loads(t[a:b + 1])
        except ValueError:
            return {}
    return d if isinstance(d, dict) else {}


def _check(raw: dict, abstract: str) -> tuple:
    """(accepted {field: (value, quote)}, problems {field: [msg]})"""
    ok, bad = {}, {}
    for f, item in raw.items():
        if f not in S.FIELDS:
            continue
        item = item if isinstance(item, dict) else {'value': item, 'quote': ''}
        value, quote = item.get('value'), (item.get('quote') or '').strip()
        probs = S.check_field(f, value, quote, abstract)
        if probs:
            bad[f] = probs
        else:
            v = S.parse_value(f, value)
            ok[f] = (v, None if v == S.NR else quote)
    return ok, bad


def extract(study_id: str, title: str, abstract: str, backend, log=None) -> dict:
    """Run the loop. Returns {'study_id', 'fields', 'status', 'attempts', 'input_tokens', 'output_tokens', 'seconds',
    'backend', 'model', 'prompt_version', 'schema_version', 'errors'}."""
    t0 = time.time()
    messages = [{'role': 'user', 'content': user_message(title, abstract)}]
    pending = list(S.FIELDS)
    accepted, status, last_problems, errors = {}, {}, {}, []
    tokens_in = tokens_out = 0
    attempt = 0
    modes = []
    while pending and attempt <= MAX_RETRIES:
        attempt += 1
        try:
            r = backend.generate(SYSTEM, messages, S.llm_json_schema(pending))
        except Exception as e:  # noqa: BLE001 - a backend failure is recorded, not raised, so a batch keeps going
            errors.append(f'attempt {attempt}: {type(e).__name__}: {str(e)[:200]}')
            break
        tokens_in += r.get('input_tokens') or 0
        if r.get('output_mode') and r['output_mode'] not in modes:
            modes.append(r['output_mode'])
        tokens_out += r.get('output_tokens') or 0
        raw = _parse(r['text'])
        ok, bad = _check({f: raw.get(f) for f in pending if f in raw}, abstract)
        missing = [f for f in pending if f not in raw]
        for f in missing:
            bad[f] = ['field missing from the answer']
        for f, (v, q) in ok.items():
            accepted[f] = (v, q)
            status[f] = 'not_reported' if v == S.NR else ('ok' if attempt == 1 else 'retried_ok')
        pending = [f for f in pending if f in bad]
        last_problems = bad
        if log and bad:
            log(f'    {study_id} attempt {attempt}: {len(bad)} field(s) failed: {", ".join(bad)}')
        if pending and attempt <= MAX_RETRIES:
            fix = '\n'.join(f'- {f}: {"; ".join(p)}' for f, p in bad.items())
            messages += [{'role': 'assistant', 'content': r['text']},
                         {'role': 'user', 'content': 'Some fields failed the checks. Answer again for ONLY these fields, '
                                                     'copying quotes exactly from the ABSTRACT, or use "not reported":\n' + fix}]
    for f in pending:                           # still failing after the retries: never guess
        accepted[f] = (S.NR, None)
        status[f] = 'failed_validation'
    return {'study_id': study_id, 'schema_version': S.SCHEMA_VERSION, 'prompt_version': PROMPT_VERSION,
            'backend': backend.name, 'model': backend.model,
            'fields': {f: {'value': accepted[f][0], 'quote': accepted[f][1]} for f in S.FIELDS},
            'status': {f: status[f] for f in S.FIELDS}, 'last_problems': last_problems if pending else {},
            'attempts': attempt, 'input_tokens': tokens_in, 'output_tokens': tokens_out,
            'seconds': round(time.time() - t0, 2), 'errors': errors, 'output_mode': ','.join(modes) or None}


def store(result: dict, doc_id: int, chunk_id: int = None) -> int:
    """Upsert one result into evidence.extraction (migration 006). Returns extraction_id."""
    from .. import db
    r = result
    return db.query(
        'INSERT INTO evidence.extraction (doc_id, chunk_id, schema_version, prompt_version, backend, model, fields, '
        'field_status, attempts, input_tokens, output_tokens, latency_ms, errors) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s::jsonb) '
        'ON CONFLICT (doc_id, schema_version, prompt_version, backend, model) DO UPDATE SET chunk_id = EXCLUDED.chunk_id, '
        'fields = EXCLUDED.fields, field_status = EXCLUDED.field_status, attempts = EXCLUDED.attempts, '
        'input_tokens = EXCLUDED.input_tokens, output_tokens = EXCLUDED.output_tokens, latency_ms = EXCLUDED.latency_ms, '
        'errors = EXCLUDED.errors, created_at = now() RETURNING extraction_id',
        (doc_id, chunk_id, r['schema_version'], r['prompt_version'], r['backend'], r['model'],
         json.dumps(r['fields'], default=str), json.dumps(r['status']), r['attempts'], r['input_tokens'] or None,
         r['output_tokens'] or None, int(r['seconds'] * 1000), json.dumps(r['errors'])))[0]['extraction_id']
