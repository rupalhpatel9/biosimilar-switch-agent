"""Savings scenarios on real data for the demo drugs (step 6.5 check).

  python scripts/pricing/savings_report.py                  # -> reports/savings_<date>.txt
  python scripts/pricing/savings_report.py adalimumab biologic Humira
"""
import sys
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent.calculator.savings import savings_scenarios
from switchagent.db import ROOT

DEMO = [('infliximab', 'biologic', 'Remicade'), ('adalimumab', 'biologic', 'Humira'),
        ('atorvastatin', 'small_molecule', 'Lipitor'), ('insulin lispro', 'biologic', 'Humalog'),
        ('insulin glargine', 'biologic', 'Lantus')]


def money(x):
    return f'-${abs(x):,.0f}' if x < 0 else f'${x:,.0f}'


def show(r):
    a = r['assumptions']
    q = a['annual_quantity_per_patient'] or {}
    out = [f"== {r['reference']} ({r['family']})  source: {r['price_label']}, as of {r['as_of']}",
           f"   compared per {r['compared_per']}; {a['patients']} patients; conversion {a['conversion_rates']}; "
           f"discounts {a['contract_discounts']} ({a['discount_applies_to']})",
           f"   annual quantity per patient: {q.get('amount')} {q.get('unit') or ''} — {q.get('basis')}",
           f"   defaults: {a['defaults_version']}, {a['defaults_status']}"]
    for x in r['results']:
        rp, ap = x['reference_price'], x['alternative_price']
        line = (f"   {x['alternative']:<40} ref {rp['mid']:.4f} vs alt {ap['mid']:.4f} "
                f"(alt range {ap['low']:.4f}-{ap['high']:.4f}, {ap['n_ndcs']} NDCs)")
        if 'range' in x:
            be = x['discount_needed_to_break_even']
            line += (f"\n      per patient-year at benchmark {money(x['per_patient_year_at_benchmark'])}; "
                     f"{a['patients']} patients: {money(x['range']['low'])} to {money(x['range']['high'])}"
                     + (f"; costs more unless discount >= {be:.1%}" if be is not None else ''))
        out.append(line)
    out += [f'   gap: {g}' for g in r['gaps']]
    return '\n'.join(out)


def main():
    cases = [tuple(sys.argv[1:4])] if len(sys.argv) >= 3 else DEMO
    text = f'Savings scenarios — {date.today()}\n\n' + '\n\n'.join(
        show(savings_scenarios(f, p, typed=(t[0] if t else None))) for f, p, *t in cases) + '\n'
    print(text)
    if len(sys.argv) < 3:
        path = ROOT / 'reports' / f'savings_{date.today()}.txt'
        path.write_text(text, encoding='utf-8')
        print('Saved', path)


if __name__ == '__main__':
    main()
