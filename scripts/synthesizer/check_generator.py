"""Phase 8.3 working check: the thought generator on a saved claim pack, with the real model (Claude Sonnet 5.5).

  .venv/bin/python scripts/synthesizer/check_generator.py [remicade|humira|lipitor]   # default remicade

Reads reports/phase8_claimpack_<drug>_<date>.json (from check_claims_scores.py), expands level 1 (scopes), level 2
(products under the two non-defer scopes) and level 3 (conditions for the first two level-2 nodes): 3 calls plus any
retries, about $0.05-0.15. A working check of the prompt and the code checks, not a scored test: nothing is tuned on
the expected strategies. Writes reports/phase8_generator_<drug>_<date>.txt and .json.
"""
import json
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT  # noqa: E402
from switchagent.synthesizer import generator as G  # noqa: E402


def main():
    drug = (_sys.argv[1] if len(_sys.argv) > 1 else 'remicade').lower()
    packs = sorted((ROOT / 'reports').glob(f'phase8_claimpack_{drug}_*.json'))
    if not packs:
        raise SystemExit(f'No claim pack for {drug}: run scripts/synthesizer/check_claims_scores.py first')
    saved = json.loads(packs[-1].read_text(encoding='utf-8'))
    ctx = G.tree_context(saved['pack'], saved['scores'])
    backend, st = G.get_generator_backend(), G.new_stats()
    l1 = G.expand(1, [G.ROOT], ctx, backend, st)
    l2 = G.expand(2, l1, ctx, backend, st)
    l3 = G.expand(3, l2[:2], ctx, backend, st)
    out = [f'Phase 8.3 generator check — {date.today()} — {drug} (pack {packs[-1].name})',
           f"model {getattr(backend, 'model', G.MODEL)}; calls {st['calls']}, retries {st['retries']}, tokens "
           f"{st['input_tokens']} in (+{st['cache_read_tokens']} read from cache) / {st['output_tokens']} out, ${st['cost_usd']}",
           f"errors: {st['errors'] or 'none'}", f"unresolved problems: {st['problems'] or 'none'}", '']
    for n in l1 + l2 + l3:
        out.append(f"{n['node_id']:<10} {n['decision']}" + (f"  [{', '.join(n['flags'])}]" if n['flags'] else ''))
        out.append(f"           rationale: {n['rationale']}")
        if n.get('conditions'):
            for k, v in n['conditions'].items():
                out.append(f"           {k}: {v}")
        cited = [f"{c} {ctx['claims'][c]['text'][:90]}" for c in n['cited_claims']]
        out += [f'           cites {x}' for x in cited]
        out.append('')
    base = ROOT / 'reports' / f'phase8_generator_{drug}_{date.today()}'
    base.with_suffix('.txt').write_text('\n'.join(out) + '\n', encoding='utf-8')
    base.with_suffix('.json').write_text(json.dumps({'nodes': l1 + l2 + l3, 'stats': st}, indent=1), encoding='utf-8')
    print('\n'.join(out[:5]))
    print(f'wrote {base}.txt')


if __name__ == '__main__':
    main()
