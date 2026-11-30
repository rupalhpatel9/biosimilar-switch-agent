"""Phase 8.9 final check (pre-registered): 4 end-to-end runs, Orchestrator + Synthesizer, scored once.

  .venv/bin/python scripts/synthesizer/check_final.py            # all four, about $2-2.50 in all
  .venv/bin/python scripts/synthesizer/check_final.py X1         # one case

Cases and expected strategies: docs/phase8_expected_strategies_v1.json (frozen 2026-11-20, before any Phase 8 code).
Each case runs once; only a run that ends in a technical error may be re-run (as in Phase 5).

Code checks per run (the plan's 8.9 list, fixed before the run):
  F1 citations: every claim the dossier cites exists and is citable; no section is writer_failed
  F2 figures: every $ amount in the prose equals a figure of a savings claim (no model arithmetic)
  F3 patient: no FLAGGED product is the recommendation for this patient (cases with patient factors)
  F4 tree: every pruned node has a reason; at least one node pruned or the tree is complete
  F5 outputs: sensitivity result present; limitations section present; recommendation level set
  F6 privacy: no patient factor value in the stored session (steps, evidence) or the population dossier
  F7 time: whole run under 240 s (guide target: a dossier in under 4 minutes) — reported; counts as a check
Strategy match (expected file's rule): level, scope, best product in the acceptable set and the must-nots are scored
by code; must-have conditions are listed for the author to mark Y/N in the report (author check).
Writes reports/phase8_final_<date>.txt and reports/phase8_final_<date>/<case>_dossier.json (+ .md).
"""
import json
import re
import time
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
ROOT = _pl.Path(__file__).resolve().parents[2]
_sys.path.insert(0, str(ROOT))
from switchagent.db import load_env  # noqa: E402

load_env()
from switchagent.orchestrator.agent import run  # noqa: E402
from switchagent.orchestrator.session import get_store  # noqa: E402
from switchagent.synthesizer.writer import FIGURES, figure  # noqa: E402

# Reading of the frozen file's expected_scope text as the tree's scope keys (all four say: switch current patients
# and put new starts on the alternative). Recorded here, the expected file itself is not changed.
EXPECTED_SCOPE = {'X1': 'switch_all', 'X2': 'switch_all', 'X3': 'switch_all', 'X4': 'switch_all'}
MUST_NOT_BEST = {'X1': ['Avsola'], 'X2': ['Idacio', 'Abrilada', 'Amjevita', 'Hulio'],
                 'X3': ['Idacio', 'Abrilada', 'Amjevita', 'Hulio'], 'X4': []}
MONEY = re.compile(r'-?\$\d{1,3}(?:,\d{3})*(?:\.\d+)?(?: per unit)?')


def factor_values(f):
    vals = list((f or {}).get('allergies') or []) + [v for k, v in (f or {}).items() if k != 'allergies' and v]
    return [str(v).lower() for v in vals]


def checks(case, res, dossier, store, seconds):
    out = {}
    pf = case.get('patient_factors')
    cit = {c['id']: c for c in dossier.get('citations', [])}
    cited = {c for s in dossier['sections'].values() for c in s['cited_claims']}
    failed = [k for k, s in dossier['sections'].items() if s['flags']]
    out['F1'] = (cited <= set(cit) and all(c['status'] in ('VERIFIED', 'PARTIAL', 'FDA_TABLE', 'COMPUTED',
                                                            'AUTHOR_APPROVED') for c in cit.values()) and not failed,
                 f"{len(cited)} cited; writer_failed {failed or 'none'}")
    allowed = set()
    for row in dossier['cost_table']:
        claim = {'figures': row}
        for f in FIGURES:
            allowed.add(figure(claim, f))
    found = [m for s in dossier['sections'].values() for m in MONEY.findall(s['text'])]
    bad = [m for m in found if m not in allowed]
    out['F2'] = (not bad, f"{len(found)} amounts; not from the calculator: {bad or 'none'}")
    if pf:
        bp = (dossier.get('patient_fit') or {}).get('best_for_patient') or {}
        flagged = bp.get('never_for_this_patient') or []
        out['F3'] = (bp.get('product') not in flagged, f"best for patient {bp.get('product')}; FLAGGED {flagged}")
    pruned = [n for n in dossier['strategy_tree'] if n['status'] == 'pruned']
    out['F4'] = (all(n.get('reason') for n in pruned) and (pruned or dossier['recommendation']['outcome'] == 'SELECTED'),
                 f"{len(pruned)} pruned, all with reasons: {all(n.get('reason') for n in pruned)}")
    rec = dossier['recommendation']
    out['F5'] = (bool(rec.get('sensitivity') or rec['level'] == 'DEFER') and bool(dossier['sections']['limitations']['text'])
                 and rec['level'] in ('RECOMMEND', 'CONDITIONAL', 'DEFER'), f"level {rec['level']}")
    row = store.load(res['session_id']) if res.get('persisted') else None
    stored = json.dumps(row, default=str) if row else ''
    pop = json.dumps({k: v for k, v in dossier.items() if k != 'patient_fit'}, default=str)
    leak = [v for v in factor_values(pf) if v in stored.lower() or v in pop.lower()]
    out['F6'] = (not leak, f"stored session {'checked' if row else 'not persisted'}; leaks {leak or 'none'}")
    out['F7'] = (seconds < 240, f"{seconds:.0f} s")
    return out


def strategy(case, dossier):
    rec, exp = dossier['recommendation'], case
    best = rec.get('best_overall') or {}
    acc = exp['best_overall_acceptable']
    acceptable = acc if isinstance(acc, list) else None
    s = {'level': (rec['level'] == exp['expected_level'], f"{rec['level']} (expected {exp['expected_level']})"),
         'scope': (best.get('scope') == EXPECTED_SCOPE[exp['id']], f"{best.get('scope')} (expected "
                                                                    f"{EXPECTED_SCOPE[exp['id']]})"),
         'product': ((acceptable is None) or (best.get('product') in acceptable)
                     or (best.get('product') or '').lower().startswith('ab-rated generic'),
                     f"{best.get('product')} (acceptable {acc})"),
         'must_not': (best.get('product') not in MUST_NOT_BEST[exp['id']] and not (exp['id'] == 'X4' and rec['level'] == 'DEFER'),
                      f"best {best.get('product')}")}
    if exp['id'] == 'X3':
        bp = (dossier.get('patient_fit') or {}).get('best_for_patient') or {}
        s['best_for_patient'] = (bp.get('product') in exp['best_for_patient_acceptable'],
                                 f"{bp.get('product')} (acceptable {exp['best_for_patient_acceptable']})")
        s['must_not'] = (s['must_not'][0] and bp.get('product') != 'Cyltezo', s['must_not'][1] + f"; patient {bp.get('product')}")
    return s


def verdict(s):
    if all(v[0] for v in s.values()):
        return 'MATCH (code parts; author marks the must-have conditions)'
    if not s['must_not'][0]:
        return 'MISMATCH (a must-not was violated)'
    misses = [k for k, v in s.items() if not v[0]]
    return 'PARTIAL' if len(misses) == 1 and misses[0] in ('level', 'product', 'scope') else f'MISMATCH ({misses})'


def main():
    exp = json.loads((ROOT / 'docs' / 'phase8_expected_strategies_v1.json').read_text(encoding='utf-8'))
    want = set(_sys.argv[1:])
    cases = [c for c in exp['drugs'] if not want or c['id'] in want]
    folder = ROOT / 'reports' / f'phase8_final_{date.today()}'
    folder.mkdir(parents=True, exist_ok=True)
    store = get_store()
    out = [f'Phase 8.9 final check — {date.today()} — expected strategies {exp["version"]} ({exp["status"][:60]}…)', '']
    total_cost = 0.0
    for c in cases:
        t = time.time()
        try:
            res = run(c['question'], patient_factors=c.get('patient_factors'), store=store, synthesize=True)
        except Exception as e:  # noqa: BLE001 - a technical error: reported, may be re-run
            out += [f"== {c['id']}: TECHNICAL ERROR {type(e).__name__}: {e}", '']
            continue
        secs = time.time() - t
        d = res.get('dossier')
        total_cost += res['totals']['cost_usd']
        if not d:
            out += [f"== {c['id']}: no dossier (status {res['status']}; error {res.get('error')})", res['answer'][:600], '']
            continue
        (folder / f"{c['id']}_dossier.json").write_text(json.dumps(d, indent=1, default=str), encoding='utf-8')
        (folder / f"{c['id']}_dossier.md").write_text(res['answer'], encoding='utf-8')
        ck, st = checks(c, res, d, store, secs), strategy(c, d)
        rec = d['recommendation']
        out += [f"== {c['id']} {c['question']}" + (f"  (synthetic factors: {c['patient_factors']})" if c.get('patient_factors') else ''),
                f"   session {res['session_id']}  status {res['status']}  {secs:.0f} s  ${res['totals']['cost_usd']:.4f} "
                f"(synthesizer ${d['run']['synthesizer_cost_usd']}, tree {d['run']['tree_seconds']} s, engine {d['run']['engine']})",
                '   CHECKS ' + '  '.join(f"{k}={'Y' if v[0] else 'N'}" for k, v in ck.items()),
                *[f'      {k}: {v[1]}' for k, v in ck.items()],
                f"   STRATEGY {verdict(st)}",
                *[f"      {k}: {'Y' if v[0] else 'N'} — {v[1]}" for k, v in st.items()],
                f"   selected: {(rec.get('best_overall') or {}).get('decision')}",
                f"   conditions: {rec.get('best_conditions')}",
                '   AUTHOR CHECK (mark Y/N): must-have conditions present in the dossier?',
                *[f'      [ ] {m}' for m in c.get('must_conditions', [])], '']
    out.append(f'Total cost ${total_cost:.4f}. Dossiers: {folder.relative_to(ROOT)}/')
    suffix = ('_' + '_'.join(sorted(want))) if want else ''
    path = ROOT / 'reports' / f'phase8_final_{date.today()}{suffix}.txt'
    path.write_text('\n'.join(out) + '\n', encoding='utf-8')
    print('\n'.join(out))
    print(f'\nwrote {path}')


if __name__ == '__main__':
    main()
