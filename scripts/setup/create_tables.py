"""Create the fda schema in Supabase by running schema.sql in one transaction.

  python scripts/setup/create_tables.py            # creates everything; stops if the schema already exists
  python scripts/setup/create_tables.py --reset --yes   # DROPS schema fda (all loaded data) and recreates it
"""
import argparse

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import ROOT, connect

TABLES = ['ingest_release', 'ob_product', 'ob_patent', 'ref_exclusivity_code',
          'ob_exclusivity', 'pb_product']


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--reset', action='store_true', help='drop schema fda first (destroys loaded data)')
    ap.add_argument('--yes', action='store_true', help='required together with --reset')
    args = ap.parse_args()
    if args.reset and not args.yes:
        raise SystemExit('--reset deletes all data in schema fda. Re-run with --reset --yes to confirm.')

    sql = (ROOT / 'schema.sql').read_text(encoding='utf-8')
    with connect() as conn:  # commits on success, rolls back on any error
        exists = conn.execute("SELECT to_regclass('fda.ingest_release')").fetchone()[0]
        if exists and not args.reset:
            raise SystemExit('Schema fda already exists. Nothing changed. Use --reset --yes to rebuild it.')
        if args.reset:
            conn.execute('DROP SCHEMA IF EXISTS fda CASCADE')
        conn.execute(sql)  # no parameters, so multiple statements and literal % are fine
        print('Created tables:')
        for t in TABLES:
            n = conn.execute(f'SELECT count(*) FROM fda.{t}').fetchone()[0]
            print(f'  fda.{t:<22} {n} rows')


if __name__ == '__main__':
    main()
