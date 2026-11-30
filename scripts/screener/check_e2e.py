"""Phase 7.5: one end-to-end Orchestrator run with a synthetic patient factor (about $0.15). Run once.

  python scripts/screener/check_e2e.py          # -> reports/phase7_e2e_<date>.txt

Checks fixed before the run (Humira, synthetic latex allergy):
  E1 the run ends with status done
  E2 the returned answer has a code-built "Patient fit" section
  E3 the section matches the label facts: Cyltezo FLAGGED, Simlandi CLEARS, Humira REVIEW (latex)
  E4 the stored session (Postgres) contains neither "latex" nor the Patient fit section
  E5 the stored evidence records that a screen ran (screener:patient_fit) without factors
"""
import json
import re
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT
from switchagent.orchestrator.agent import run
from switchagent.orchestrator.session import get_store

QUESTION = 'Should we move patients from Humira to an adalimumab biosimilar?'
FACTORS = {'allergies': ['latex']}


def main():
    store = get_store()
    r = run(QUESTION, patient_factors=FACTORS, store=store)
    ans = r.get('answer') or ''
    section = ans[ans.find('**Patient fit**'):] if '**Patient fit**' in ans else ''
    stored = json.dumps(store.load(r['session_id']), default=str)
    ev = (r.get('evidence') or {}).get('screener:patient_fit') or {}
    checks = {
        'E1_done': r['status'] == 'done',
        'E2_section': bool(section),
        'E3_statuses': all(re.search(p, section) for p in (r'Cyltezo: \*\*FLAGGED\*\*', r'Simlandi: \*\*CLEARS\*\*',
                                                           r'Humira \(current/reference\): \*\*REVIEW\*\*')),
        'E4_not_stored': 'latex' not in stored.lower() and 'Patient fit' not in stored,
        'E5_screen_recorded': ev.get('status') == 'run' and 'allergies' not in json.dumps(ev),
    }
    ok = all(checks.values())
    t = r.get('totals') or {}
    lines = [f'Phase 7.5 end-to-end — {date.today()}', f'Question: {QUESTION}  (synthetic factor: latex allergy)',
             f"session {r['session_id']}  status {r['status']}  {t.get('seconds')} s  ${t.get('cost_usd')}",
             '  '.join(f"{k}={'Y' if v else 'N'}" for k, v in checks.items()),
             f"RESULT: {'PASS' if ok else 'FAIL'}", '', 'ANSWER (as returned; the Patient fit section is not stored)',
             '------', ans]
    target = ROOT / 'reports' / f'phase7_e2e_{date.today()}.txt'
    target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines[:5]))
    print('Saved', target)


if __name__ == '__main__':
    main()
