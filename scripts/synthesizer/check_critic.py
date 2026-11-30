"""Phase 8.4 working check: the critic (Claude Haiku 5.5) on the saved generator tree.

  .venv/bin/python scripts/synthesizer/check_critic.py [remicade|humira|lipitor]    # default remicade

Reads reports/phase8_claimpack_<drug>_<date>.json and reports/phase8_generator_<drug>_<date>.json, scores levels 1,
2 and 3 (each level twice, the second in reverse order): about 6 calls, a few cents. A working check of the prompt and
the code checks, not a scored test. Writes reports/phase8_critic_<drug>_<date>.txt and .json.
"""
import json
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT  # noqa: E402
from switchagent.synthesizer import critic as K  # noqa: E402
from switchagent.synthesizer import generator as G  # noqa: E402


def latest(pattern):
    files = sorted((ROOT / 'reports').glob(pattern))
    if not files:
        raise SystemExit(f'missing reports/{pattern}: run the earlier check scripts first')
    return json.loads(files[-1].read_text(encoding='utf-8')), files[-1].name


def main():
    drug = (_sys.argv[1] if len(_sys.argv) > 1 else 'remicade').lower()
    saved, pack_name = latest(f'phase8_claimpack_{drug}_*.json')
    tree, tree_name = latest(f'phase8_generator_{drug}_*.json')
    ctx = G.tree_context(saved['pack'], saved['scores'])
    dig, backend, st = G.digest(ctx), K.get_critic_backend(), K.new_stats()
    nodes = tree['nodes']
    for level in (1, 2, 3):
        K.score_level([n for n in nodes if n['level'] == level], ctx, backend, dig, st)
    out = [f'Phase 8.4 critic check — {date.today()} — {drug} ({pack_name}, {tree_name})',
           f"model {getattr(backend, 'model', K.MODEL)}; calls {st['calls']}, retries {st['retries']}, tokens "
           f"{st['input_tokens']} in (+{st['cache_read_tokens']} from cache) / {st['output_tokens']} out, ${st['cost_usd']}",
           f"errors: {st['errors'] or 'none'}", f"unresolved problems: {st['problems'] or 'none'}", '',
           f"{'node':<10} {'ev':>4} {'reg':>4} {'sav':>5} {'risk':>5} {'gaps':>4}  {'runs':<12} {'weighted':>8}  flags / decision"]
    for n in nodes:
        if not n.get('scored'):
            out.append(f"{n['node_id']:<10} (not scored: {n.get('note')})  {n['decision'][:70]}")
            continue
        s = n['scores']
        out.append(f"{n['node_id']:<10} {s['evidence']:>4} {s['regulatory']:>4} {s['savings']:>5} {s['risk']:>5} "
                   f"{s['gaps']:>4}  {str(n['score_runs']):<12} {n['weighted']:>8}  "
                   f"{','.join(n['flags']) + ' ' if n['flags'] else ''}{n['decision'][-80:]}")
    out.append('')
    for n in nodes:
        if not n.get('scored'):
            continue
        out.append(f"{n['node_id']} {n['decision']}")
        for i, c in enumerate(n['critic'], 1):
            out.append(f"   run {i}: evidence {c['evidence']} ({c['evidence_reason']}) | risk {c['risk']} "
                       f"({c['risk_reason']}) | cites {', '.join(c['cited_claims'])}"
                       + (f" | {', '.join(c['flags'])}" if c['flags'] else ''))
        out.append(f"   code: {n['code']['reasons']}")
    base = ROOT / 'reports' / f'phase8_critic_{drug}_{date.today()}'
    base.with_suffix('.txt').write_text('\n'.join(out) + '\n', encoding='utf-8')
    base.with_suffix('.json').write_text(json.dumps({'nodes': nodes, 'stats': st}, indent=1, default=str),
                                         encoding='utf-8')
    print('\n'.join(out[:4]))
    print(f'wrote {base}.txt')


if __name__ == '__main__':
    main()
