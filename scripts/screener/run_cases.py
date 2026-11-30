"""Phase 7.4: run the pre-registered synthetic cases once against the real label facts ($0, no model).

  python scripts/screener/run_cases.py                  # docs/screener_cases_v1.json -> reports/screener_cases_v1_<date>.txt

Only the values a case asserts are compared (statuses of the listed products, best overall, best for patient,
whether a call-out appears, products that cannot be recommended, screened, or the error type).
"""
import json
import re
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.db import ROOT
from switchagent.screener.data import products_for, render
from switchagent.screener.screen import callout, screen


def _n(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


def check(case, products):
    exp, got = case['expect'], {}
    try:
        res = screen(products, case['factors'])
    except Exception as e:  # noqa: BLE001
        got['error'] = type(e).__name__
        return [('error', exp.get('error'), got['error'])], None
    co = callout(res, case['ranking'], 'case ranking')
    by = {_n(k): v['status'] for k, v in res['products'].items()}
    rows = []
    for name, want in (exp.get('status') or {}).items():
        rows.append((f'status {name}', want, by.get(_n(name), 'MISSING')))
    for k in ('best_overall', 'best_for_patient'):
        if k in exp:
            rows.append((k, exp[k], co[k]))
    if 'callout' in exp:
        rows.append(('callout', exp['callout'], bool(co['callout'])))
    if 'cannot_recommend_includes' in exp:
        have = {_n(x) for x in co['cannot_recommend']}
        for x in exp['cannot_recommend_includes']:
            rows.append((f'cannot_recommend {x}', True, _n(x) in have))
    if 'screened' in exp:
        rows.append(('screened', exp['screened'], res['screened']))
    if 'error' in exp:
        rows.append(('error', exp['error'], None))
    return rows, render(res, co, products)


def main():
    spec = json.loads((ROOT / 'docs' / 'screener_cases_v1.json').read_text(encoding='utf-8'))
    cache, lines, all_ok = {}, [f"Screener cases {spec['version']} — {date.today()}", spec['pass_rule'], ''], True
    for case in spec['cases']:
        key = (case['family'], case['path'], case['typed'])
        if key not in cache:
            cache[key] = products_for(*key)
        rows, text = check(case, [dict(p) for p in cache[key]])
        ok = all(w == g for _, w, g in rows)
        all_ok &= ok
        lines.append(f"== {case['id']} {'PASS' if ok else 'FAIL'}  {case['name']}")
        for what, want, g in rows:
            lines.append(f"   {'ok ' if want == g else 'XX '} {what}: expected {want}, got {g}")
        if text:
            lines += ['   ' + t for t in text.splitlines()]
        lines.append('')
    n = len(spec['cases'])
    passed = sum(1 for ln in lines if ln.startswith('== ') and ' PASS ' in ln)
    lines.append(f"RESULT: {passed}/{n} cases pass — Phase 7 {'DONE' if all_ok else 'NOT DONE'} under the rule above.")
    target = ROOT / 'reports' / f"screener_cases_{spec['version']}_{date.today()}.txt"
    target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(ln for ln in lines if ln.startswith(('==', 'RESULT', '   XX'))))
    print('Saved', target)


if __name__ == '__main__':
    main()
