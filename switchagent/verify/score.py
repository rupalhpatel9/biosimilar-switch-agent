"""Phase 4.4: score a Verifier run against the claims gold set, with the targets fixed before any model run.

Targets (pre-registered 2026-11-19, docs/gold/CLAIMS_README.md; verdicts count on the TEST split only)
  T1  planted false claims caught (any status but VERIFIED)                 >= 95%
  T2  planted false claims that passed the code checks, caught by the model >= 90%
      (so the easy code-caught categories cannot inflate T1)
  T3  planted outcome reversals (the planted negation) caught              100%
  T4  true claims VERIFIED                                                  >= 90%
Reported without a target
  - real Extractor errors caught, overall and per model (the hard cases from the patterns where the Extractors failed)
  - residual: Sonnet 5.5's real test-split errors that the Verifier still marks VERIFIED (what would reach the reader)
  - every category, true claims marked PARTIAL (review flags), stage counts, calls, tokens, estimated cost
"""
from collections import Counter, defaultdict

TARGETS = {'T1_planted_caught': 0.95, 'T2_model_planted_caught': 0.90, 'T3_reversal_caught': 1.0,
           'T4_true_verified': 0.90}
PRICE = {'claude-haiku-5-5': (0.10, 0.50), 'claude-sonnet-5-5': (2.0, 10.0)}   # USD per million tokens, estimates


def _rate(xs):
    return (sum(xs) / len(xs)) if xs else None


def score(rows, stats=None, split=None):
    """rows: one dict per claim with the gold fields (label, origin, category, sources) and the result (status,
    stage)."""
    stats = stats or {}
    rows = [r for r in rows if r['label'] != 'excluded']          # removed by the author's spot check
    caught = lambda r: r['status'] != 'VERIFIED'  # noqa: E731
    true = [r for r in rows if r['label'] == 'true']
    planted = [r for r in rows if r['origin'] == 'planted']
    real = [r for r in rows if r['origin'] == 'real_error']
    model_planted = [r for r in planted if r['stage'] == 'model']
    rev = [r for r in planted if r['category'] == 'outcome_reversed']
    sonnet_test = [r for r in real if any(s.startswith('sonnet:') and s.endswith(':test') for s in r['sources'])]
    per_cat = defaultdict(list)
    for r in rows:
        if r['label'] == 'false':
            per_cat[(r['origin'], r['category'])].append(caught(r))
    per_model = defaultdict(list)
    for r in real:
        for m in {s.split(':')[0] for s in r['sources']}:
            per_model[m].append(caught(r))
    m = {
        'n_claims': len(rows), 'n_true': len(true), 'n_planted': len(planted), 'n_real_errors': len(real),
        'T1_planted_caught': _rate([caught(r) for r in planted]),
        'T2_model_planted_caught': _rate([caught(r) for r in model_planted]), 'n_model_planted': len(model_planted),
        'T3_reversal_caught': _rate([caught(r) for r in rev]), 'n_reversals': len(rev),
        'T4_true_verified': _rate([r['status'] == 'VERIFIED' for r in true]),
        'true_partial': _rate([r['status'] == 'PARTIAL' for r in true]),
        'true_rejected': _rate([r['status'] in ('UNSUPPORTED', 'CONTRADICTED', 'NOT_FOUND') for r in true]),
        'real_errors_caught': _rate([caught(r) for r in real]),
        'real_errors_caught_by_model_source': {k: _rate(v) for k, v in sorted(per_model.items())},
        'sonnet_test_errors': len(sonnet_test),
        'sonnet_test_errors_still_verified': sum(1 for r in sonnet_test if not caught(r)),
        'per_category_caught': {f'{o}/{c}': {'n': len(v), 'caught': _rate(v)} for (o, c), v in sorted(per_cat.items())},
        'status_counts': dict(Counter(r['status'] for r in rows)),
        'stage_counts': dict(Counter(r['stage'] for r in rows)),
        'could_not_cite': sum(1 for r in rows if 'verifier_could_not_cite' in (r.get('flags') or [])),
        'false_caught_only_by_could_not_cite': sum(1 for r in rows if r['label'] == 'false'
                                                   and 'verifier_could_not_cite' in (r.get('flags') or [])),
        'downgrades_without_citation': sum(1 for r in rows if 'no_citation' in (r.get('flags') or [])),
        'calls': stats.get('calls'), 'input_tokens': stats.get('input_tokens'),
        'output_tokens': stats.get('output_tokens'), 'errors': stats.get('errors', [])[:5],
    }
    pin, pout = PRICE.get(stats.get('model'), (0.0, 0.0))
    m['est_cost_usd'] = round((stats.get('input_tokens') or 0) * pin / 1e6 + (stats.get('output_tokens') or 0) * pout / 1e6, 4)
    m['verdict'] = {k: (m[k] is not None and m[k] >= t) for k, t in TARGETS.items()}
    m['verdict_counts'] = split == 'test'
    return m


def report(m, header=''):
    pct = lambda x: '  n/a' if x is None else f'{100 * x:5.1f}%'  # noqa: E731
    lines = [header, '']
    for k, t in TARGETS.items():
        ok = 'PASS' if m['verdict'][k] else 'MISS'
        lines.append(f'  {k:<26} {pct(m[k])}   target >= {100 * t:.0f}%   {ok}')
    lines.append(f'  (n: true {m["n_true"]}, planted {m["n_planted"]} of which reached the model '
                 f'{m["n_model_planted"]}, reversals {m["n_reversals"]})')
    lines.append('' if m['verdict_counts'] else '  dev split: informational only; verdicts count on the test split')
    lines += ['', f'  true claims: VERIFIED {pct(m["T4_true_verified"])} · PARTIAL (review flag) {pct(m["true_partial"])}'
              f' · rejected {pct(m["true_rejected"])}',
              f'  real Extractor errors caught: {pct(m["real_errors_caught"])} of {m["n_real_errors"]}  by source: '
              + ', '.join(f'{k} {pct(v)}' for k, v in m['real_errors_caught_by_model_source'].items()),
              f'  residual: Sonnet test-split errors still VERIFIED: {m["sonnet_test_errors_still_verified"]} of '
              f'{m["sonnet_test_errors"]}', '', '  caught by category:']
    for k, v in m['per_category_caught'].items():
        lines.append(f'    {k:<34} {v["n"]:>3}  {pct(v["caught"])}')
    lines += ['', f'  statuses {m["status_counts"]} · stages {m["stage_counts"]} · could not cite {m["could_not_cite"]} '
              f'(false claims "caught" only that way: {m["false_caught_only_by_could_not_cite"]}) · downgrades without '
              f'citation {m["downgrades_without_citation"]}',
              f'  calls {m["calls"]} · tokens {m["input_tokens"]}/{m["output_tokens"]} · est ${m["est_cost_usd"]:.3f}']
    if m['errors']:
        lines.append(f'  backend errors: {m["errors"]}')
    return '\n'.join(lines)
