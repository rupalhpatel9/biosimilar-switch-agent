"""Load one Orange Book release (products.txt, patent.txt, exclusivity.txt) into Supabase.

  python scripts/fda/load_orange_book.py --dry-run          # parse and report, no database
  python scripts/fda/load_orange_book.py                    # load the newest OrangeBook/EOBZIP_YYYY_MM folder
  python scripts/fda/load_orange_book.py --replace          # reload a release that is already in the database

Files are '~' delimited, CRLF, ASCII, no quote characters. The release month comes from the folder name.
"""
import argparse
import csv
import json
import re
import sys
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import ROOT, connect, copy_rows, find_release, nz, parse_date, refresh_drug_names, sha256_of

FILES = ['products.txt', 'patent.txt', 'exclusivity.txt']
HEADERS = {
    'products.txt': ['Ingredient', 'DF;Route', 'Trade_Name', 'Applicant', 'Strength', 'Appl_Type', 'Appl_No',
                     'Product_No', 'TE_Code', 'Approval_Date', 'RLD', 'RS', 'Type', 'Applicant_Full_Name'],
    'patent.txt': ['Appl_Type', 'Appl_No', 'Product_No', 'Patent_No', 'Patent_Expire_Date_Text',
                   'Drug_Substance_Flag', 'Drug_Product_Flag', 'Patent_Use_Code', 'Delist_Flag', 'Submission_Date'],
    'exclusivity.txt': ['Appl_Type', 'Appl_No', 'Product_No', 'Exclusivity_Code', 'Exclusivity_Date'],
}
PRODUCT_COLS = ['release_id', 'appl_type', 'appl_no', 'product_no', 'ingredient', 'dosage_form', 'route',
                'trade_name', 'applicant', 'applicant_full_name', 'strength', 'te_code', 'approval_date',
                'approved_pre_1982', 'is_rld', 'is_rs', 'product_type']
PATENT_COLS = ['release_id', 'appl_type', 'appl_no', 'product_no', 'patent_no_raw', 'patent_no',
               'has_pediatric_ext', 'expire_date', 'drug_substance', 'drug_product', 'use_code',
               'delist_requested', 'submission_date']
EXCL_COLS = ['release_id', 'appl_type', 'appl_no', 'product_no', 'exclusivity_code', 'exclusivity_date']


def read_table(folder, name):
    with open(folder / name, encoding='latin-1', newline='') as f:
        rd = csv.reader(f, delimiter='~', quoting=csv.QUOTE_NONE)
        header = next(rd)
        if header != HEADERS[name]:
            raise SystemExit(f'{name}: unexpected header {header}')
        rows = []
        for i, r in enumerate(rd, 2):
            if not r:
                continue
            if len(r) != len(header):
                raise SystemExit(f'{name} line {i}: expected {len(header)} fields, got {len(r)}')
            rows.append(r)
    return rows


def parse(folder):
    """Return (products, patents, exclusives, problems). Rows exclude release_id."""
    problems = []
    products, patents, excl = [], [], []

    for r in read_table(folder, 'products.txt'):
        ing, dfroute, trade, applicant, strength, atype, ano, pno, te, appr, rld, rs, ptype, full = r
        form, _, route = dfroute.partition(';')
        pre82 = appr.strip().lower().startswith('approved prior')
        adate = None if pre82 else parse_date(appr)
        if not pre82 and adate is None:
            problems.append(f'products {atype}{ano}/{pno}: unparseable approval date {appr!r}')
        products.append((atype, ano, pno, ing.strip(), nz(form), nz(route), trade.strip(), nz(applicant),
                         nz(full), nz(strength), nz(te), adate, pre82,
                         rld.strip().lower() == 'yes', rs.strip().lower() == 'yes', ptype.strip()))

    for r in read_table(folder, 'patent.txt'):
        atype, ano, pno, pat, exp, dsub, dprod, use, delist, sub = r
        edate = parse_date(exp)
        if edate is None:
            problems.append(f'patent {atype}{ano}/{pno} {pat}: unparseable expire date {exp!r}')
            continue
        patents.append((atype, ano, pno, pat.strip(), pat.replace('*PED', '').strip(), '*PED' in pat,
                        edate, dsub.strip() == 'Y', dprod.strip() == 'Y', nz(use), delist.strip() == 'Y',
                        parse_date(sub)))

    for r in read_table(folder, 'exclusivity.txt'):
        atype, ano, pno, code, dt = r
        d = parse_date(dt)
        if d is None:
            problems.append(f'exclusivity {atype}{ano}/{pno} {code}: unparseable date {dt!r}')
            continue
        excl.append((atype, ano, pno, code.strip(), d))
    return products, patents, excl, problems


def release_month(folder):
    m = re.search(r'(\d{4})_(\d{2})', folder.name)
    if not m:
        raise SystemExit(f'Cannot read the release month from folder name {folder.name!r} (expected EOBZIP_YYYY_MM)')
    return date(int(m.group(1)), int(m.group(2)), 1)


def newest_folder(root):
    folders = sorted(p for p in root.iterdir() if p.is_dir() and re.search(r'\d{4}_\d{2}', p.name))
    if not folders:
        raise SystemExit(f'No EOBZIP_YYYY_MM folder under {root}')
    return folders[-1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dir', help='release folder (default: newest under OrangeBook/)')
    ap.add_argument('--dry-run', action='store_true', help='parse only; no database connection')
    ap.add_argument('--replace', action='store_true', help='replace this release if it is already loaded')
    args = ap.parse_args()

    folder = ROOT / args.dir if args.dir else newest_folder(ROOT / 'OrangeBook')
    month = release_month(folder)
    products, patents, excl, problems = parse(folder)
    counts = {'ob_product': len(products), 'ob_patent': len(patents), 'ob_exclusivity': len(excl)}
    print(f'{folder.name}  release_month={month}  parsed={counts}  problems={len(problems)}')
    for p in problems[:10]:
        print('  PROBLEM', p)
    if problems:
        raise SystemExit('Fix the problems above before loading.')
    if args.dry_run:
        print('Dry run: nothing written.')
        return

    sha = sha256_of(folder / f for f in FILES)
    with connect() as conn, conn.cursor() as cur:
        found = find_release(cur, 'orange_book', month, sha)
        if found and not args.replace:
            print(f'Already loaded (release_id={found[0]}, month={found[1]}). Nothing changed. Use --replace to reload.')
            return
        if found:
            rid = found[0]
            for t in ('ob_patent', 'ob_exclusivity', 'ob_product'):
                cur.execute(f'DELETE FROM fda.{t} WHERE release_id = %s', (rid,))
            cur.execute('DELETE FROM fda.ingest_release WHERE release_id = %s', (rid,))
        cur.execute(
            'INSERT INTO fda.ingest_release (source, release_label, release_month, source_file, file_sha256, row_counts) '
            "VALUES ('orange_book', %s, %s, %s, %s, %s::jsonb) RETURNING release_id",
            (folder.name, month, str(folder.relative_to(ROOT)), sha, json.dumps(counts)))
        rid = cur.fetchone()[0]
        # products first: patents and exclusivities reference them
        copy_rows(cur, 'fda.ob_product', PRODUCT_COLS, ((rid,) + r for r in products))
        copy_rows(cur, 'fda.ob_patent', PATENT_COLS, ((rid,) + r for r in patents))
        copy_rows(cur, 'fda.ob_exclusivity', EXCL_COLS, ((rid,) + r for r in excl))
        for t, want in counts.items():
            got = conn.execute(f'SELECT count(*) FROM fda.{t} WHERE release_id = %s', (rid,)).fetchone()[0]
            if got != want:
                raise SystemExit(f'{t}: loaded {got} rows but parsed {want}; rolling back')
            print(f'  fda.{t:<16} {got} rows')
        refresh_drug_names(conn)
    print(f'Loaded release_id={rid}.')


if __name__ == '__main__':
    sys.exit(main())
