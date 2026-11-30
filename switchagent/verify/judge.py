"""Phase 4.2: the Verifier's model step, and verify() which runs code checks (4.1) then the model.

  from switchagent.verify.judge import verify
  results = verify(claims, abstract_text)          # list of dicts, one per claim, in claim order

Only claims that pass the code checks reach the model. The model sees, for each claim: the sentence, the field's
definition (the same rule the Extractor followed), the Extractor's quote and the code's flags, plus the whole
abstract. It answers VERIFIED / PARTIAL / UNSUPPORTED / CONTRADICTED with a one-line reason and the deciding words
copied from the abstract. NOT_FOUND is never the model's call (it is code-only).

Safety rules
  - The Verifier never changes a value; it only grades.
  - A VERIFIED answer must cite deciding words from the abstract. A missing or malformed answer, or a VERIFIED one
    whose words are not in the abstract, is retried once (only those claims); if it is still bad, the claim gets
    UNSUPPORTED with flag 'verifier_could_not_cite': doubt becomes a review flag, never a pass. A downgrade (PARTIAL,
    UNSUPPORTED, CONTRADICTED) may rest on absence, so it is accepted without words, flagged 'no_citation'.
  - Claims are sent in groups with at most one claim per field, so two versions of the same field never sit side by
    side (in production there is one claim per field anyway).

Model: VERIFIER_BACKEND / VERIFIER_MODEL in .env (default anthropic / claude-haiku-5-5, chosen 2026-11-19).
"""
import json
import os
import re
import time
import unicodedata

from ..extract import schema as S
from ..extract.extractor import _parse
from .checks import check_claim
from .claims import Claim

PROMPT_VERSION = 'v3.1'   # v2: judge by definition, reason first; v3: lenient citation match, PASS sentence; v3.1: citation required to pass, not to fail
MODEL_STATUSES = ['VERIFIED', 'PARTIAL', 'UNSUPPORTED', 'CONTRADICTED']
MAX_RETRIES = 1

SYSTEM = """You verify claims about ONE PubMed abstract for a hospital pharmacy & therapeutics committee. Each claim was
extracted by another system and may be wrong. Your job is to grade each claim strictly against the ABSTRACT.

Statuses
- VERIFIED: the abstract supports the claim's value under its field definition, for the right drug, group,
  population and time.
- PARTIAL: the abstract supports part of the claim, or supports it only with a qualifier the claim leaves out (e.g. the
  abstract gives an adverse-event discontinuation rate and the claim presents it as all discontinuation).
- UNSUPPORTED: the abstract does not say this (wrong number, wrong group, wrong product, wrong indication, a subset
  presented as the whole, a statement about a different study or trial phase, or a detail the abstract never gives).
- CONTRADICTED: the abstract says the opposite (e.g. the claim says switching was worse and the abstract says it was
  non-inferior, or the reverse).

How to read a claim
Each claim sentence is generated from ONE structured field by a fixed template. Judge whether the field's VALUE is
right under the field definition given with it. Do not downgrade a claim because of the template's wording (e.g. "the
study period", "in the switching comparison", "another design (e.g. a post hoc or subgroup analysis)"): if the value is
what the definition asks for, it is VERIFIED. Design values: "observational" covers any non-randomised cohort,
pragmatic, real-world or before/after study; "other" covers post hoc and subgroup analyses and anything else.

Rules
1. Use only the ABSTRACT. No outside knowledge. Do not give the benefit of the doubt: if you cannot point to words in
   the abstract that support the value, it is not VERIFIED.
2. Read the quote in its context in the abstract: check which group, arm, study phase or analysis set the words belong
   to, and whether a number is the whole switching population or a subset (per-protocol, per-disease, eligible pool).
3. Watch for negation and hedging: "not inferior" supports non-inferiority; "not powered", "slightly lower", "more data
   are needed" weaken a PASS conclusion.
4. PARTIAL is about the value itself: right only with a qualifier the definition requires, or partly right (e.g. a list
   of diseases with one wrong). Do not use PARTIAL for a value that matches its definition.
5. Write "reason" first, then "deciding_words", then "status". The status must agree with your reason: if your reason
   says the value belongs to another group, arm or study, or that the abstract does not state it, the status cannot be
   VERIFIED.
6. "deciding_words": copy, character for character, the shortest words from the ABSTRACT that decide your status (at
   most 40 words). Never from the title, never paraphrased. A VERIFIED status always needs them. If the claim is not
   VERIFIED because the abstract never says it, leave deciding_words empty rather than inventing words.
7. Answer with the JSON object only."""


_SYMBOLS = re.compile(r'[\u00ae\u2122\u00a9]')                     # ® ™ ©
_DASHES = re.compile(r'[\u2010-\u2015\u2212]')                      # hyphens, en/em dashes, minus sign
_QUOTES = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201c': '"', '\u201d': '"'})


def _norm_cite(t: str) -> str:
    t = unicodedata.normalize('NFKC', t or '')
    t = _DASHES.sub('-', _SYMBOLS.sub('', t)).translate(_QUOTES)
    return re.sub(r'\s+', ' ', t).strip().lower()


def cited(words: str, abstract: str) -> bool:
    """Deciding words must come from the abstract. Exact match first; then the same words ignoring trademark
    symbols, dash and quote styles, case and spacing (models drop '®' or turn '−' into '-' when copying)."""
    w = (words or '').strip()
    return bool(w) and (S.quote_in(w, abstract) or _norm_cite(w) in _norm_cite(abstract))


def _schema(ids):
    item = {'type': 'object', 'additionalProperties': False,     # order matters: reason before status
            'required': ['claim_id', 'reason', 'deciding_words', 'status'],
            'properties': {'claim_id': {'type': 'string', 'enum': ids}, 'reason': {'type': 'string'},
                           'deciding_words': {'type': 'string'},
                           'status': {'type': 'string', 'enum': MODEL_STATUSES}}}
    return {'type': 'object', 'additionalProperties': False, 'required': ['results'],
            'properties': {'results': {'type': 'array', 'items': item}}}


def _claim_block(c: Claim, flags):
    rule = S.FIELD_RULES.get(c.field, '')
    return (f'- claim_id: {c.claim_id}\n  claim: {c.text}\n  field definition ({c.field}): {rule}\n'
            f'  extractor quote: "{c.quote}"\n  code flags: {", ".join(flags) or "none"}')


def user_message(title, abstract, items):
    return (f'TITLE (context only, do not quote): {title or ""}\n\nABSTRACT:\n{abstract}\n\nCLAIMS:\n'
            + '\n'.join(_claim_block(c, r.flags) for c, r in items))


def get_verifier_backend(name=None, model=None):
    from .. import db
    from ..extract.backends import get_backend
    db.load_env()
    name = name or os.environ.get('VERIFIER_BACKEND', 'anthropic')
    model = model or os.environ.get('VERIFIER_MODEL', 'claude-haiku-5-5')
    return get_backend(name, model)


def _groups(items):
    """Split into groups with at most one claim per field."""
    groups = []
    for it in items:
        for g in groups:
            if all(x[0].field != it[0].field for x in g):
                g.append(it)
                break
        else:
            groups.append([it])
    return groups


def _judge_group(items, title, abstract, backend, stats):
    ids = [c.claim_id for c, _ in items]
    messages = [{'role': 'user', 'content': user_message(title, abstract, items)}]
    got, pending, last_bad = {}, set(ids), {}
    for attempt in range(1 + MAX_RETRIES):
        try:
            r = backend.generate(SYSTEM, messages, _schema(sorted(pending)))
        except Exception as e:  # noqa: BLE001 - recorded; the claims fall to the safe default below
            stats['errors'].append(f'{type(e).__name__}: {str(e)[:200]}')
            break
        stats['calls'] += 1
        stats['input_tokens'] += r.get('input_tokens') or 0
        stats['output_tokens'] += r.get('output_tokens') or 0
        rows = (_parse(r['text']) or {}).get('results') or []
        problems = {}
        for row in rows if isinstance(rows, list) else []:
            cid = (row or {}).get('claim_id')
            if cid not in pending:
                continue
            st, dw = row.get('status'), (row.get('deciding_words') or '').strip()
            ok_cite = cited(dw, abstract)
            if st not in MODEL_STATUSES:
                problems[cid] = f'status must be one of {MODEL_STATUSES}'
            elif st == 'VERIFIED' and not ok_cite:          # a pass must be backed by the abstract's own words
                last_bad[cid] = dw
                problems[cid] = 'a VERIFIED status needs deciding_words copied word for word from the ABSTRACT'
            else:                                           # a downgrade may rest on absence: no words to cite
                got[cid] = {'status': st, 'reason': (row.get('reason') or '').strip()[:400],
                            'deciding_words': dw if ok_cite else None, 'uncited': not ok_cite,
                            'attempt': attempt + 1}
        pending -= set(got)
        for cid in pending:
            problems.setdefault(cid, 'no answer for this claim')
        if not pending:
            break
        messages += [{'role': 'assistant', 'content': r['text']},
                     {'role': 'user', 'content': 'Some answers failed the checks. Answer again for ONLY these claims:\n'
                      + '\n'.join(f'- {cid}: {p}' for cid, p in problems.items())}]
    return got, {cid: last_bad.get(cid, '') for cid in pending}


def verify(claims, abstract: str, title: str = '', backend=None, query=None, stats=None):
    """Code checks, then the model for claims that need it. Returns one result dict per claim, in order."""
    stats = stats if stats is not None else {}
    stats.setdefault('calls', 0), stats.setdefault('input_tokens', 0), stats.setdefault('output_tokens', 0)
    stats.setdefault('errors', [])
    t0 = time.time()
    code = [(c, check_claim(c, source_text=abstract, query=query)) for c in claims]
    need = [(c, r) for c, r in code if r.needs_model]
    judged, failed = {}, {}
    if need:
        backend = backend or get_verifier_backend()
        for g in _groups(need):
            got, pend = _judge_group(g, title, abstract, backend, stats)
            judged.update(got)
            failed.update(pend)
    out = []
    for c, r in code:
        base = {'claim_id': c.claim_id, 'type': c.type, 'field': c.field, 'text': c.text,
                'value': c.value, 'quote': c.quote, 'flags': list(r.flags),
                'checks': [ch.model_dump() for ch in r.checks], 'evidence': r.evidence, 'as_of': r.as_of}
        if not r.needs_model:
            out.append(dict(base, status=r.status, stage='code', reason=r.reason, deciding_words=None))
        elif c.claim_id in judged:
            j = judged[c.claim_id]
            out.append(dict(base, status=j['status'], stage='model', reason=j['reason'],
                            flags=base['flags'] + (['no_citation'] if j.get('uncited') else []),
                            deciding_words=j['deciding_words'], attempt=j['attempt']))
        else:
            out.append(dict(base, status='UNSUPPORTED', stage='model', flags=base['flags'] + ['verifier_could_not_cite'],
                            reason='The verifier gave no usable answer with words from the abstract; needs review.'
                            + (f' (it cited: "{failed[c.claim_id][:200]}")' if failed.get(c.claim_id) else ''),
                            deciding_words=None))
    stats['seconds'] = round(stats.get('seconds', 0) + time.time() - t0, 2)
    if backend is not None:
        stats['backend'], stats['model'] = backend.name, backend.model
    stats['prompt_version'] = PROMPT_VERSION
    return out
