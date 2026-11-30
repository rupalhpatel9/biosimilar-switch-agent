"""Coverage report for the pricing data (step 6.2): how well each demo drug's FDA products link to prices.

  python scripts/pricing/coverage.py                      # demo drugs -> reports/pricing_coverage_<date>.txt
  python scripts/pricing/coverage.py infliximab Humira    # any names the resolver knows

For each family: every product in the latest Purple / Orange Book, the NDC packages the FDA NDC Directory lists for
its application, how many of those have a NADAC rate (latest week) and which HCPCS codes they bill under, with the
Part B payment limit. Products with no NDC, no price, or an HCPCS code without a limit are listed as gaps.
"""
import sys
from collections import defaultdict
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
from common import ROOT, connect

DEMO = ['infliximab', 'adalimumab', 'atorvastatin', 'insulin lispro', 'insulin glargine']


def families(conn, name):
    rows = conn.execute('SELECT DISTINCT family_key, path FROM fda.drug_names WHERE name_norm = fda.norm_name(%s)',
                        (name,)).fetchall()
    return rows


def book_products(conn, family, path):
    if path == 'biologic':
        sql = """SELECT DISTINCT bla_number AS appl_no, 'BLA' AS prefix, proprietary_name AS name, license_type AS kind
                 FROM fda.latest_pb
                 WHERE (CASE WHEN license_type LIKE '351(k)%%' AND ref_product_proper_name IS NOT NULL
                             THEN fda.norm_name(ref_product_proper_name) ELSE fda.norm_name(proper_name) END) = %s
                   AND coalesce(marketing_status, '') NOT LIKE 'Disc%%'
                 ORDER BY kind, name"""
    else:
        sql = """SELECT DISTINCT appl_no, CASE appl_type WHEN 'N' THEN 'NDA' ELSE 'ANDA' END AS prefix,
                        trade_name AS name, appl_type || CASE WHEN is_rld THEN ' RLD' ELSE '' END AS kind
                 FROM fda.latest_ob WHERE fda.ingredient_family(ingredient) = %s AND product_type <> 'DISCN'
                 ORDER BY kind, name"""
    return conn.execute(sql, (family,)).fetchall()


def report(conn, names):
    rel = conn.execute('SELECT source, label, effective_from, effective_to FROM pricing.latest_release '
                       'ORDER BY source').fetchall()
    out = [f'Pricing coverage report — {date.today()}', '', 'Sources:']
    out += [f'  {s:<18} {label}  ({a}{" to " + str(b) if b else ""})' for s, label, a, b in rel]
    totals = defaultdict(int)
    for name in names:
        fams = families(conn, name)
        if not fams:
            out += ['', f'== {name}: not known to the resolver']
            continue
        for family, path in fams:
            out += ['', f'== {family} ({path})']
            for appl_no, prefix, pname, kind in book_products(conn, family, path):
                pk = conn.execute(
                    """SELECT f.ndc11, n.nadac_per_unit, n.pricing_unit, n.classification,
                              x.hcpcs, l.payment_limit, l.hcpcs_dosage
                       FROM pricing.ndc_family f
                       LEFT JOIN pricing.latest_nadac n ON n.ndc11 = f.ndc11
                       LEFT JOIN pricing.latest_ndc_hcpcs x ON x.ndc11 = f.ndc11
                       LEFT JOIN pricing.latest_payment_limit l ON l.hcpcs = x.hcpcs
                       WHERE f.appl_prefix = %s AND f.appl_no = %s AND f.package_end IS NULL""",
                    (prefix, appl_no)).fetchall()
                ndcs = {r[0] for r in pk}
                nadac = {r[0] for r in pk if r[1] is not None}
                hcpcs = sorted({(r[4], r[5], r[6]) for r in pk if r[4]}, key=lambda t: t[0])
                units = sorted({r[2] for r in pk if r[2]})
                gap = []
                if not ndcs:
                    gap.append('no NDC listed')
                elif not nadac and not hcpcs:
                    gap.append('no benchmark price')
                gap += [f'{h} has no payment limit' for h, lim, _ in hcpcs if lim is None]
                prices = []
                if nadac:
                    vals = sorted(float(r[1]) for r in pk if r[1] is not None)
                    prices.append(f'NADAC {len(nadac)}/{len(ndcs)} NDCs ${vals[0]:,.2f}-${vals[-1]:,.2f} per '
                                  f'{"/".join(units)}')
                for h, lim, dose in hcpcs:
                    prices.append(f'{h} ${float(lim):,.3f} per {dose}' if lim is not None else f'{h} (no limit)')
                out.append(f'  {pname or "?":<28} {prefix}{appl_no} {kind:<24} NDCs {len(ndcs):>3}  '
                           f'{"; ".join(prices) or "-"}{"  GAP: " + ", ".join(gap) if gap else ""}')
                totals['products'] += 1
                totals['with_ndc'] += bool(ndcs)
                totals['with_price'] += bool(nadac or hcpcs)
    out += ['', f'Products {totals["products"]}: with an NDC {totals["with_ndc"]}, '
                f'with a benchmark price {totals["with_price"]}']
    return '\n'.join(out) + '\n'


def main():
    names = sys.argv[1:] or DEMO
    with connect() as conn:
        text = report(conn, names)
    print(text)
    if not sys.argv[1:]:
        path = ROOT / 'reports' / f'pricing_coverage_{date.today()}.txt'
        path.write_text(text, encoding='utf-8')
        print('Saved', path)


if __name__ == '__main__':
    main()
