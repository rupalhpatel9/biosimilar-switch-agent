"""Load the Phase 6 pricing sources from data/pricing/ into Supabase (migration 009).

  python scripts/pricing/load_pricing.py --dry-run          # parse everything and report, no database
  python scripts/pricing/load_pricing.py                    # load every source not already loaded
  python scripts/pricing/load_pricing.py --only nadac       # one source: cms | nadac | ndc
  python scripts/pricing/load_pricing.py --replace          # reload a source whose period is already loaded

Files (found by pattern, so the CMS folders can stay as unzipped):
  data/pricing/cms/**/section 508 version of * Medicare Part B Payment Limit File *.csv
  data/pricing/cms/**/section 508 version of * ASP NDC-HCPCS Crosswalk *.csv
  data/pricing/nadac/*.csv          (latest file by name; only its latest weekly as-of date is kept)
  data/pricing/ndc/ndctext.zip

A source is refused if more than 0.5% of its rows cannot be parsed; the problem count is stored with the release.
"""
import argparse
import json
import sys
import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))   # switchagent
from common import ROOT, connect, copy_rows, sha256_of
from switchagent.pricing import parse

DATA = ROOT / 'data' / 'pricing'
MAX_PROBLEM_SHARE = 0.005

PL_COLS = ['hcpcs', 'short_desc', 'hcpcs_dosage', 'payment_limit', 'coinsurance_pct', 'notes']
XW_COLS = ['hcpcs', 'short_desc', 'labeler', 'ndc_raw', 'ndc11', 'drug_name', 'hcpcs_dosage', 'pkg_size', 'pkg_qty',
           'bill_units', 'bill_units_pkg']
NADAC_COLS = ['ndc11', 'description', 'nadac_per_unit', 'pricing_unit', 'effective_date', 'pharmacy_type', 'otc',
              'explanation_code', 'classification', 'generic_nadac_per_unit', 'generic_effective_date', 'as_of_date']
PRODUCT_COLS = ['product_id', 'product_ndc', 'product_type', 'proprietary_name', 'proprietary_suffix',
                'nonproprietary_name', 'dosage_form', 'route', 'start_marketing', 'end_marketing', 'marketing_category',
                'application_number', 'appl_prefix', 'appl_no', 'labeler', 'substance', 'strength', 'strength_unit',
                'exclude_flag']
PACKAGE_COLS = ['product_id', 'product_ndc', 'package_ndc', 'ndc11', 'description', 'start_marketing', 'end_marketing',
                'exclude_flag', 'sample_package']


def one(pattern, folder):
    hits = sorted(p for p in (DATA / folder).rglob(pattern) if p.is_file())
    if not hits:
        raise SystemExit(f'No file matching {pattern!r} under data/pricing/{folder}/')
    return hits[-1]


def check(name, rows, problems):
    share = len(problems) / max(1, len(rows) + len(problems))
    print(f'  {name}: {len(rows)} rows, {len(problems)} problems ({share:.2%})')
    for p in problems[:5]:
        print('    PROBLEM', p)
    if share > MAX_PROBLEM_SHARE:
        raise SystemExit(f'{name}: too many problems; fix the parser or the file before loading.')


def collect(only):
    """Parse the chosen sources. Returns a list of (source, label, start, end, files, tables, notes)."""
    out = []
    if only in (None, 'cms'):
        pl_path = one('section 508 version of * Medicare Part B Payment Limit File *.csv', 'cms')
        xw_path = one('section 508 version of * ASP NDC-HCPCS Crosswalk *.csv', 'cms')
        pl, xw = parse.parse_payment_limits(pl_path), parse.parse_crosswalk(xw_path)
        print(f'CMS payment limits  {pl_path.name}  period={pl["period"]}')
        check('payment_limit', pl['rows'], pl['problems'])
        print(f'CMS ASP crosswalk   {xw_path.name}  period={xw["period"]}')
        check('ndc_hcpcs', xw['rows'], xw['problems'])
        if not pl['period'] or pl['period'] != xw['period']:
            raise SystemExit('The payment limit file and the crosswalk must state the same effective quarter.')
        start, end = pl['period']
        label = start.strftime('%B %Y')
        no_limit = sorted({r['hcpcs'] for r in xw['rows']} - {r['hcpcs'] for r in pl['rows']})
        out.append(('cms_payment_limit', label, start, end, [pl_path], {'pricing.payment_limit': (PL_COLS, pl['rows'])},
                    {'problems': len(pl['problems'])}))
        out.append(('cms_asp_crosswalk', label, start, end, [xw_path], {'pricing.ndc_hcpcs': (XW_COLS, xw['rows'])},
                    {'problems': len(xw['problems']), 'hcpcs_without_limit': no_limit[:50],
                     'hcpcs_without_limit_count': len(no_limit)}))
    if only in (None, 'nadac'):
        path = one('*.csv', 'nadac')
        print(f'NADAC               {path.name}  (reading twice: about a minute)')
        nd = parse.parse_nadac(path)
        print(f'  latest as-of {nd["as_of"]} of {nd["as_of_dates"]} weekly dates; '
              f'{nd["dropped_ndcs"]} NDCs priced earlier in the file but not that week (not loaded)')
        check('nadac', nd['rows'], nd['problems'])
        out.append(('nadac', f'NADAC as of {nd["as_of"]}', nd['as_of'], None, [path],
                    {'pricing.nadac': (NADAC_COLS, nd['rows'])},
                    {'problems': len(nd['problems']), 'as_of_dates_in_file': nd['as_of_dates'],
                     'dropped_ndcs': nd['dropped_ndcs']}))
    if only in (None, 'ndc'):
        path = DATA / 'ndc' / 'ndctext.zip'
        if not path.exists():
            raise SystemExit('Missing data/pricing/ndc/ndctext.zip')
        nd = parse.parse_ndc_directory(path)
        print(f'FDA NDC Directory   {path.name}  file date {nd["file_date"]}')
        check('ndc_product + ndc_package', nd['products'] + nd['packages'], nd['problems'])
        cats = {}
        for p in nd['products']:
            cats[p['appl_prefix'] or 'none'] = cats.get(p['appl_prefix'] or 'none', 0) + 1
        print(f'  products by application type: {cats}')
        out.append(('fda_ndc', f'NDC {nd["file_date"]}', nd['file_date'], None, [path],
                    {'fda.ndc_product': (PRODUCT_COLS, nd['products']),
                     'fda.ndc_package': (PACKAGE_COLS, nd['packages'])},
                    {'problems': len(nd['problems']), 'products_by_application_type': cats}))
    return out


def load(conn, item, replace):
    source, label, start, end, files, tables, notes = item
    sha = sha256_of(files)
    cur = conn.cursor()
    cur.execute('SELECT release_id, file_sha256 FROM pricing.release WHERE source = %s AND (effective_from = %s '
                'OR file_sha256 = %s)', (source, start, sha))
    found = cur.fetchone()
    if found and not replace:
        print(f'{source}: already loaded (release_id={found[0]}). Use --replace to reload.')
        return
    if found:
        cur.execute('DELETE FROM pricing.release WHERE release_id = %s', (found[0],))   # rows cascade
    cur.execute('INSERT INTO pricing.release (source, label, effective_from, effective_to, source_file, file_sha256, '
                'notes) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) RETURNING release_id',
                (source, label, start, end, '; '.join(str(f.relative_to(ROOT)) for f in files), sha,
                 json.dumps(notes, default=str)))
    rid = cur.fetchone()[0]
    counts = {}
    for table, (cols, rows) in tables.items():
        counts[table] = copy_rows(cur, table, ['release_id'] + cols, ([rid] + [r[c] for c in cols] for r in rows))
    cur.execute('UPDATE pricing.release SET row_counts = %s::jsonb WHERE release_id = %s', (json.dumps(counts), rid))
    print(f'{source}: loaded release_id={rid} {counts}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dry-run', action='store_true', help='parse only; no database connection')
    ap.add_argument('--only', choices=['cms', 'nadac', 'ndc'])
    ap.add_argument('--replace', action='store_true', help='reload a source whose period is already loaded')
    args = ap.parse_args()
    items = collect(args.only)
    if args.dry_run:
        print(f'Dry run: {len(items)} sources parsed, nothing written.')
        return
    with connect() as conn:   # one transaction: commits on success, rolls back on any error
        if not conn.execute("SELECT to_regclass('pricing.release')").fetchone()[0]:
            raise SystemExit('Apply migrations/009_pricing.sql first (scripts/setup/apply_sql.py).')
        for item in items:
            load(conn, item, args.replace)
    print('Done.')


if __name__ == '__main__':
    sys.exit(main())
