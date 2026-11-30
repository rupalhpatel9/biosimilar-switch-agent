"""Phase 8.1/8.2 real-data check: claim pack and product scores for the demo drugs, built by code only.

  .venv/bin/python scripts/synthesizer/check_claims_scores.py            # -> reports/phase8_scores_<date>.txt
  .venv/bin/python scripts/synthesizer/check_claims_scores.py --topup    # also run the 8.2a evidence top-up
                                                                         #  (Extractor + Verifier, about $0.03-0.05
                                                                         #  per new study, $0 when stored)

No model is called ($0). Each drug runs the Orchestrator's code steps without the model: resolve (regulatory checks
and calculators), the D1 product-name lookup, earlier verified extractions of the studies that name a product (reused
from the store), and the label facts. Studies the model would extract in a full run are therefore missing here, so
evidence scores can only be the same or lower than in a full run. Nothing is written to the session table.
"""
import json
from collections import Counter
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT  # noqa: E402
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.orchestrator.session import MemoryStore, Session  # noqa: E402
from switchagent.synthesizer import data as SD  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack  # noqa: E402
from switchagent.synthesizer.product_score import class_evidence, score_products  # noqa: E402
from switchagent.synthesizer.topup import topup  # noqa: E402

DRUGS = [('Remicade', 'Is it safe and cost-effective to switch stable patients from Remicade to an infliximab biosimilar?'),
         ('Humira', 'Should we move patients from Humira to an adalimumab biosimilar? Compare the costs.'),
         ('Lipitor', 'Can we substitute generic atorvastatin for Lipitor, and what would it save?')]


def run(name, question, deps, out, do_topup=False):
    s = Session(question, store=MemoryStore())
    r = T.do_resolve_drug(s, deps, name)
    fam, path = s.resolved['family'], s.resolved['path']
    T.product_evidence_for(s, deps, fam, s.plan)
    stored = SD.stored_studies(fam, None if path == 'small_molecule' else SD.product_study_ids(s._products))
    try:
        labels = deps.screen_products(fam, path, s.plan.get('reference'))
    except Exception as e:                                       # label facts missing: report, do not stop
        labels = []
        out.append(f'   (label facts unavailable: {e})')
    tu = None
    if do_topup:
        tu = topup(s, deps, stored=stored, label_products=labels)
    pack = build_claim_pack(s, stored_studies=stored, label_products=labels)
    scores = score_products(pack)
    cls = class_evidence(pack)
    kinds = Counter(c['kind'] for c in pack['claims'])
    cit = sum(c['citable'] for c in pack['claims'])
    out += [f'== {name} ({fam}, {path}): {r["status"]}',
            f'   claims {len(pack["claims"])} ({cit} citable): ' + ', '.join(f'{k} {v}' for k, v in sorted(kinds.items())),
            f'   stored verified studies reused: {len(stored)} ({", ".join(sorted(stored)) or "none"})',
            f'   gaps: {[g["section"] for g in pack["gaps"]]}',
            (f"   top-up: {tu['status']}; extracted {tu['extracted']}; cost ${tu.get('cost_usd', 0)}"
             if tu else '   top-up: not run'), '',
            f'   {"rank":<4} {"product":<34} {"score":>5}  {"evid":>4} {"reg":>4} {"cost":>4} {"avail":>5}  labels']
    for p in scores:
        c = p['components']
        out.append(f"   {p['rank']:<4} {p['product'][:34]:<34} {p['score']:>5}  {c['evidence']:>4} {c['regulatory']:>4} "
                   f"{c['cost']:>4} {c['availability']:>5}  {', '.join(p['labels'])}"
                   + (f"   (tied with {', '.join(p['tied_with'])})" if p['tied_with'] else '')
                   + ('' if p['to_strategy_tree'] else '   (not in tree)'))
    out.append('')
    for p in scores:
        out.append(f"   {p['product']}:")
        for k in ('evidence', 'regulatory', 'cost', 'availability'):
            out.append(f"      {k:<12} {p['reasons'][k]}")
        if p['credited_studies']:
            out.append(f"      credited     {', '.join(p['credited_studies'])}")
        out.append(f"      cites        {', '.join(p['claim_ids'])}")
    out.append(f"   class evidence (no single product named): "
               + (', '.join(f"{c['study_id']} {c['design']} {c['outcome']}" for c in cls) or 'none'))
    out.append('')
    path_json = ROOT / 'reports' / f'phase8_claimpack_{name.lower()}_{date.today()}.json'
    path_json.write_text(json.dumps({'pack': pack, 'scores': scores, 'class_evidence': cls}, indent=1, default=str),
                         encoding='utf-8')


def main():
    do_topup = '--topup' in _sys.argv
    deps = T.Deps.real()
    out = [f'Phase 8.1/8.2 check — {date.today()} (' + ('with the 8.2a evidence top-up' if do_topup
                                                          else 'code only, no model, $0') + ')', '']
    for name, q in DRUGS:
        try:
            run(name, q, deps, out, do_topup)
        except Exception as e:
            out += [f'== {name}: ERROR {type(e).__name__}: {e}', '']
    path = ROOT / 'reports' / f"phase8_scores{'_topup' if do_topup else ''}_{date.today()}.txt"
    path.write_text('\n'.join(out) + '\n', encoding='utf-8')
    print('\n'.join(out))
    print(f'\nwrote {path}')


if __name__ == '__main__':
    main()
