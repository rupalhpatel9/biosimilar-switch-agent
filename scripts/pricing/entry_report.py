"""Earliest-entry timing on real data for the demo drugs (step 6.4 check).

  python scripts/pricing/entry_report.py                     # -> reports/entry_timing_<date>.txt
  python scripts/pricing/entry_report.py adalimumab biologic Humira
"""
import json
import sys
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.calculator.entry import entry_timing
from switchagent.db import ROOT

DEMO = [('infliximab', 'biologic', 'Remicade'), ('adalimumab', 'biologic', 'Humira'),
        ('atorvastatin', 'small_molecule', 'Lipitor'), ('insulin lispro', 'biologic', 'Humalog'),
        ('insulin glargine', 'biologic', 'Lantus')]


def show(r):
    out = [f"== {r.get('reference')} ({r.get('family')}, {r.get('application')})  status: {r['status']}",
           f"   {r['summary']}"]
    if r.get('estimate'):
        out.append('   estimate: ' + json.dumps(r['estimate']))
    for k in ('generics', 'biosimilars'):
        if r.get(k):
            out.append(f'   {k}: ' + json.dumps(r[k]))
    future = [b for b in r.get('barriers', []) if not b['expired']]
    past = len(r.get('barriers', [])) - len(future)
    out.append(f'   barriers: {len(future)} still running, {past} expired')
    for b in future:
        out.append(f"     {b['date']}  {b['kind']:<14} {b['label']}")
    if r.get('other_351a_products'):
        out.append('   other 351(a) products (not substitutable): ' + ', '.join(r['other_351a_products']))
    for x in r.get('first_generic_exclusivity', []) + r.get('first_interchangeable_exclusivity', []):
        out.append(f'   first-entrant exclusivity: {json.dumps(x)}')
    out.append('   sources: ' + json.dumps(r.get('sources', {})))
    out += [f'   caveat: {c}' for c in r.get('caveats', [])]
    return '\n'.join(out)


def main():
    cases = [tuple(sys.argv[1:4])] if len(sys.argv) >= 3 else DEMO
    text = f'Earliest-entry timing — {date.today()}\n\n' + '\n\n'.join(
        show(entry_timing(f, p, typed=(t[0] if t else None))) for f, p, *t in cases) + '\n'
    print(text)
    if len(sys.argv) < 3:
        path = ROOT / 'reports' / f'entry_timing_{date.today()}.txt'
        path.write_text(text, encoding='utf-8')
        print('Saved', path)


if __name__ == '__main__':
    main()
