"""Phase 8.5 working check: the whole strategy tree (generator + critic + beam controller) on a saved claim pack.

  .venv/bin/python scripts/synthesizer/check_beam.py [remicade|humira|lipitor]     # default remicade

Uses reports/phase8_claimpack_<drug>_<date>.json; real models (Sonnet 5.5 generator, Haiku 5.5 critic); about
$0.15-0.30, capped by the tree's own limit ($0.60, 150 s). A working check of the controller on real output, not the
scored final check (8.9). Writes reports/phase8_beam_<drug>_<date>.txt and .json.
"""
import json
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT  # noqa: E402
from switchagent.synthesizer import beam as B  # noqa: E402
from switchagent.synthesizer import critic as K  # noqa: E402
from switchagent.synthesizer import generator as G  # noqa: E402


def main():
    drug = (_sys.argv[1] if len(_sys.argv) > 1 else 'remicade').lower()
    packs = sorted((ROOT / 'reports').glob(f'phase8_claimpack_{drug}_*.json'))
    if not packs:
        raise SystemExit(f'No claim pack for {drug}: run scripts/synthesizer/check_claims_scores.py first')
    saved = json.loads(packs[-1].read_text(encoding='utf-8'))
    ctx = G.tree_context(saved['pack'], saved['scores'])
    r = B.run_tree(ctx, G.get_generator_backend(), K.get_critic_backend())
    gs, cs = r['stats']['generator'], r['stats']['critic']
    out = [f'Phase 8.5 beam check — {date.today()} — {drug} ({packs[-1].name})',
           f"engine {r['engine']}; outcome {r['outcome']}; depth {r['depth_reached']}; stop {r['stop'] or 'none'}; "
           f"{r['seconds']} s; ${r['cost_usd']} (generator {gs['calls']} calls/{gs['retries']} retries "
           f"${gs['cost_usd']}; critic {cs['calls']} calls/{cs['retries']} retries ${cs['cost_usd']})",
           f"errors: {gs['errors'] + cs['errors'] or 'none'}; unresolved: {gs['problems'] + cs['problems'] or 'none'}",
           f"limits: {r['limits']}", '']
    if r['best']:
        b = r['best']
        out += [f"SELECTED {b['node_id']}: {b['decision']}  weighted {b['weighted']} runs {b['score_runs']}",
                f"   conditions: {b.get('conditions')}",
                f"   tied with: {r['tied_with_best'] or 'none'}", '']
    if r['defer_reasons']:
        out += ['DEFER reasons:'] + [f'   {x}' for x in r['defer_reasons']] + ['']
    out.append(f"{'node':<11} {'status':<9} {'weighted':>8}  {'runs':<16} flags / reason / decision")
    for n in r['tree']:
        out.append(f"{n['node_id']:<11} {n.get('status', '-'):<9} {str(n.get('weighted')):>8}  "
                   f"{str(n.get('score_runs', '')):<16} {','.join(n.get('flags', []))} "
                   f"{n.get('reason') or n.get('note') or n.get('tie_rule') or ''} | {n['decision'][-90:]}")
    out += ['', 'run log:'] + [f'   {x}' for x in r['log']]
    base = ROOT / 'reports' / f'phase8_beam_{drug}_{date.today()}'
    base.with_suffix('.txt').write_text('\n'.join(out) + '\n', encoding='utf-8')
    base.with_suffix('.json').write_text(json.dumps({k: v for k, v in r.items()}, indent=1, default=str),
                                         encoding='utf-8')
    print('\n'.join(out[:8]))
    print(f'wrote {base}.txt')


if __name__ == '__main__':
    main()
