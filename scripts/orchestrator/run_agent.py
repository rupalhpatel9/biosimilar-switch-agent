"""Run the Orchestrator (Phase 5.4) on one question and print its ReAct trace.

  .venv/bin/python scripts/orchestrator/run_agent.py "Is it safe to switch stable patients from Remicade to a biosimilar?"
  .venv/bin/python scripts/orchestrator/run_agent.py "..." --indications ra ibd --max-steps 12 --max-cost 1.0

Cost: Claude Sonnet 5.5 for the Orchestrator plus any new extractions/verifications (stored ones are reused), capped
by --max-cost (default $1). The trace is also saved to reports/runs/<date>_<session>.txt and the session to
agent.session / agent.step.
"""
import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.db import load_env  # noqa: E402

load_env()
from switchagent.orchestrator.agent import run  # noqa: E402
from switchagent.orchestrator.session import Limits, get_store  # noqa: E402


def _obs_line(s):
    o = s.get('summary') or {}
    bits = [str(o.get('status', ''))]
    for k in ('route', 'family', 'reference', 'claim', 'n', 'n_studies', 'cost_usd', 'next', 'error', 'reason'):
        if o.get(k) not in (None, '', []):
            v = o[k]
            bits.append(f'{k}={v if len(str(v)) < 110 else str(v)[:107] + "..."}')
    if o.get('results'):
        bits.append('top=' + ', '.join(r['id'] for r in o['results'][:4]))
    if o.get('send_backs'):
        bits.append(f"send_backs={len(o['send_backs'])}")
    return ' '.join(bits)


def trace(store, session_id):
    row = store.load(session_id)
    lines = []
    for s in row['steps']:
        k, tool = s['kind'], s.get('tool') or ''
        if k == 'thought':
            sm = s.get('summary') or {}
            txt = sm.get('text') or ''
            th = sm.get('thinking') or ''
            if th:
                txt = f'[thinking] {th[:400]}' + ('...' if len(th) > 400 else '') + (f' | {txt}' if txt else '')
            lines.append(f"[{s['step_no']:02d}] THOUGHT  {txt or '(no text)'}   ({s['input_tokens']}/"
                         f"{s['output_tokens']} tok, ${float(s['cost_usd']):.4f})"
                         + (f"  [{sm['thinking_dropped']} thinking block(s) dropped by the API]"
                            if sm.get('thinking_dropped') else ''))
        elif k == 'action':
            lines.append(f"[{s['step_no']:02d}] ACTION   {tool}({s.get('args')})")
        elif k == 'observation':
            lines.append(f"[{s['step_no']:02d}] OBSERVE  {tool}: {_obs_line(s)}   ({s['ms']} ms)")
        elif k == 'system' and 'final_answer' not in (s.get('summary') or {}):
            sm = s.get('summary') or {}
            lines.append(f"[{s['step_no']:02d}] CODE     " + (f"{tool}({s.get('args')}) -> {sm.get('status')}: " if tool
                                                           else '') + f"{sm.get('note')}")
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('question')
    ap.add_argument('--indications', nargs='*')
    ap.add_argument('--max-steps', type=int, default=12)
    ap.add_argument('--max-cost', type=float, default=1.0)
    ap.add_argument('--max-seconds', type=int, default=240)
    # Phase 7 patient factors (fixed vocabulary; memory only, never stored; the model never sees them)
    ap.add_argument('--allergy', action='append', choices=['latex', 'polysorbate_80', 'polysorbate_20', 'sorbitol'],
                    help='repeat for several')
    ap.add_argument('--prior-reaction', help='product name the patient reacted to, e.g. Remicade')
    ap.add_argument('--setting', choices=['infusion_center', 'clinic', 'home_self_injection'])
    a = ap.parse_args()
    store = get_store()
    factors = {k: v for k, v in (('allergies', a.allergy), ('prior_reaction', a.prior_reaction),
                                 ('setting', a.setting)) if v} or None
    out = run(a.question, indications=a.indications, store=store, patient_factors=factors,
              limits=Limits(max_steps=a.max_steps, max_cost_usd=a.max_cost, max_seconds=a.max_seconds))
    t = out['totals']
    lines = [f'Question: {a.question}', f"Session {out['session_id']} (stored: {out['persisted']})", '',
             *trace(store, out['session_id']), '', f"STATUS: {out['status']}" + (f"  ERROR: {out['error']}"
                                                                                if out['error'] else ''),
             f"tool calls {t['actions']} · tokens {t['input_tokens']}/{t['output_tokens']} · "
             f"est ${t['cost_usd']:.3f} · {t['seconds']} s",
             'queries tried: ' + '; '.join(f"{q['query']!r} -> {q['n_results']}" for q in out['tried_queries']),
             'gaps: ' + '; '.join(g['section'] for g in out['gaps']), '', 'ANSWER', '------', out['answer']]
    text = '\n'.join(lines)
    print(text)
    d = ROOT / 'reports' / 'runs'
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{date.today()}_{out['session_id'][:8]}.txt"
    f.write_text(text, encoding='utf-8')
    print(f'\nSaved {f}')


if __name__ == '__main__':
    main()
