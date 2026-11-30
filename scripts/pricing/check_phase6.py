"""Phase 6.7: the final checks of the Calculator phase.

  python scripts/pricing/check_phase6.py prices     # A: 5-price spot check -> reports/phase6_price_check_<date>.csv
  python scripts/pricing/check_phase6.py agent      # B: 3 end-to-end Orchestrator runs (about $0.5) -> reports/...

A. Price spot check (no model). For 5 HCPCS codes the stored Part B payment limit is compared, in code, with the raw
   CMS file; the author then opens the CMS file and fills `author_check` (Y/N) for each row.
B. End-to-end runs (Remicade, Humira, Lipitor), each run once. Checks fixed before the runs:
   C1 the run ends with status done
   C2 the three planned calculator results are stored for the session and none is an ERROR
   C3 the answer names the right price source (Remicade: Part B payment limit; Humira and Lipitor: NADAC)
   C4 the answer states that the savings assumptions are unvalidated (or assumptions)
   C5 the answer gives state rules for at least 3 of PA, NY, CA, TX, FL
   Phase 6 is done when all checks pass for all 3 runs, every price row matches the CMS file, and the author has
   answered Y for the 5 prices and for reading the 3 answers.
"""
import csv
import re
import sys
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT

HCPCS = ['J1745', 'Q5103', 'Q5104', 'Q5121', 'J0135']
RUNS = [
    ('remicade', 'Is it safe and cost-effective to switch stable patients from Remicade to an infliximab biosimilar?',
     r'part b|payment limit'),
    ('humira', 'Should our health system move patients from Humira to an adalimumab biosimilar? Compare the costs.',
     r'nadac'),
    ('lipitor', 'Can we substitute generic atorvastatin for Lipitor, and what would it save?', r'nadac'),
]
STATES = ('PA', 'NY', 'CA', 'TX', 'FL')


def check_prices():
    from switchagent import db
    from switchagent.pricing import parse
    rel = db.query("SELECT source_file FROM pricing.latest_release WHERE source = 'cms_payment_limit'")
    if not rel:
        raise SystemExit('No Part B payment limit release loaded.')
    path = ROOT / rel[0]['source_file']
    raw = {r['hcpcs']: r for r in parse.parse_payment_limits(path)['rows']}
    rows = db.query('SELECT hcpcs, short_desc, hcpcs_dosage, payment_limit, quarter FROM pricing.latest_payment_limit '
                    'WHERE hcpcs = ANY(%s) ORDER BY hcpcs', (HCPCS,))
    out = []
    for r in rows:
        f = raw.get(r['hcpcs'], {})
        match = f.get('payment_limit') is not None and abs(float(r['payment_limit']) - f['payment_limit']) < 1e-6
        out.append({'hcpcs': r['hcpcs'], 'short_desc': r['short_desc'], 'billing_unit': r['hcpcs_dosage'],
                    'stored_payment_limit': float(r['payment_limit']), 'cms_file_value': f.get('payment_limit'),
                    'code_match': 'Y' if match else 'N', 'quarter': r['quarter'], 'cms_file': path.name,
                    'author_check': ''})
    missing = sorted(set(HCPCS) - {r['hcpcs'] for r in out})
    target = ROOT / 'reports' / f'phase6_price_check_{date.today()}.csv'
    with open(target, 'w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]) if out else ['hcpcs'])
        w.writeheader()
        w.writerows(out)
    for r in out:
        print(f"{r['hcpcs']}  {r['short_desc']:<32} {r['billing_unit']:<8} stored {r['stored_payment_limit']:>10.3f}  "
              f"file {r['cms_file_value']}  match {r['code_match']}")
    if missing:
        print('Not in the payment limit file:', ', '.join(missing))
    print(f"\n{sum(r['code_match'] == 'Y' for r in out)}/{len(out)} match the CMS file in code. Open "
          f"{out[0]['cms_file'] if out else 'the CMS file'} and fill author_check (Y/N) in\n  {target}")


def checks(name, pattern, result):
    ev, ans = result.get('evidence') or {}, (result.get('answer') or '')
    calc = {k: ev.get(k, {}).get('status') for k in
            ('calculator:entry_timing', 'calculator:savings_scenarios', 'calculator:state_rules')}
    return {'C1_done': result.get('status') == 'done',
            'C2_calculators': all(v and v != 'ERROR' for v in calc.values()),
            'C3_price_source': bool(re.search(pattern, ans, re.I)),
            'C4_unvalidated': bool(re.search(r'unvalidated|assumption', ans, re.I)),
            'C5_states': sum(bool(re.search(rf'\b{s}\b', ans)) for s in STATES) >= 3}, calc


def check_agent():
    from switchagent.orchestrator.agent import run
    lines, all_pass, cost = [f'Phase 6.7 end-to-end runs — {date.today()}', ''], True, 0.0
    for name, question, pattern in RUNS:
        r = run(question)
        c, calc = checks(name, pattern, r)
        ok = all(c.values())
        all_pass &= ok
        cost += float((r.get('totals') or {}).get('cost_usd') or 0)
        lines += [f"== {name}: {'PASS' if ok else 'FAIL'}  session {r['session_id']}  status {r['status']}  "
                  f"{(r.get('totals') or {}).get('seconds')} s  ${(r.get('totals') or {}).get('cost_usd')}",
                  '   ' + '  '.join(f"{k}={'Y' if v else 'N'}" for k, v in c.items()),
                  '   calculators: ' + ', '.join(f'{k.split(":")[1]}={v}' for k, v in calc.items()),
                  '', r.get('answer') or f"(no answer) {r.get('error')}", '']
        print(lines[-5])
    lines.append(f"Code checks: {'ALL PASS' if all_pass else 'NOT ALL PASS'}; total ${cost:.2f}. "
                 'Author: read the three answers and record Y/N.')
    target = ROOT / 'reports' / f'phase6_e2e_{date.today()}.txt'
    target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(lines[-1], '\nSaved', target)


if __name__ == '__main__':
    what = sys.argv[1] if len(sys.argv) > 1 else ''
    if what == 'prices':
        check_prices()
    elif what == 'agent':
        check_agent()
    else:
        raise SystemExit(__doc__)
