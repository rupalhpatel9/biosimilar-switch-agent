"""Load the Purple Book monthly CSVs into Supabase (one release per file).

  python scripts/fda/load_purple_book.py --dry-run     # parse every file and report, no database
  python scripts/fda/load_purple_book.py               # load every file not already loaded, oldest month first
  python scripts/fda/load_purple_book.py --replace     # reload months that are already in the database

Each file holds a short "changes" section and then the full product list. Only the full list is loaded:
it starts at the LAST header row whose first cell is 'N/R/U'. Columns are matched by name, because the
files come in two layouts:
  bla_type_v1     ('BLA Type',  Jan 2025 - Mar 2026)
  license_type_v2 ('License Type' plus 'Inter. Approval Date', 'Inter. Supplement Number', 'Patent List Provided')
The release month is read from the title in line 1, not from the file name.
"""
import argparse
import csv
import io
import json
import re
import sys
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import MONTH_NUM, ROOT, connect, copy_rows, find_release, nz, parse_date, refresh_drug_names, sha256_of

COLS = ['release_id', 'bla_number', 'product_number', 'applicant', 'proprietary_name', 'proper_name',
        'license_type', 'strength', 'dosage_form', 'route', 'presentation', 'marketing_status', 'licensure',
        'approval_date', 'interchangeable_approval_date', 'interchangeable_supplement_number',
        'ref_product_proper_name', 'ref_product_proprietary_name', 'supplement_number', 'submission_type',
        'license_number', 'center', 'first_licensure_date', 'exclusivity_exp_date',
        'first_interchangeable_excl_exp', 'ref_product_excl_exp', 'orphan_excl_exp',
        'patent_list_provided', 'date_notes', 'change_flag']

# CSV header -> (target column, kind)
TEXT = {'Applicant': 'applicant', 'Proprietary Name': 'proprietary_name', 'Proper Name': 'proper_name',
        'Strength': 'strength', 'Dosage Form': 'dosage_form', 'Route of Administration': 'route',
        'Product Presentation': 'presentation', 'Marketing Status': 'marketing_status', 'Licensure': 'licensure',
        'Inter. Supplement Number': 'interchangeable_supplement_number',
        'Ref. Product Proper Name': 'ref_product_proper_name',
        'Ref. Product Proprietary Name': 'ref_product_proprietary_name',
        'Supplement Number': 'supplement_number', 'Submission Type': 'submission_type',
        'License Number': 'license_number', 'Center': 'center'}
# header -> (target column, two-digit-year pivot; see common.parse_date)
_NOW_YY = date.today().year % 100
DATES = {'Approval Date': ('approval_date', _NOW_YY), 'Inter. Approval Date': ('interchangeable_approval_date', _NOW_YY),
         'Date of First Licensure': ('first_licensure_date', _NOW_YY),
         'Exclusivity Expiration Date': ('exclusivity_exp_date', 50),
         'First Interchangeable Exclusivity Exp. Date': ('first_interchangeable_excl_exp', 50),
         'Ref. Product Exclusivity Exp. Date': ('ref_product_excl_exp', 50),
         'Orphan Exclusivity Exp. Date': ('orphan_excl_exp', 50)}


def read_text(path):
    raw = path.read_bytes()
    try:
        return raw.decode('utf-8-sig'), 'utf-8'
    except UnicodeDecodeError:
        return raw.decode('cp1252'), 'cp1252'


def parse_file(path):
    """Return dict(label, month, layout, encoding, rows, problems). Rows exclude release_id."""
    text, enc = read_text(path)
    rows = list(csv.reader(io.StringIO(text, newline='')))
    m = re.search(r'-\s*([A-Za-z]+)\s+(\d{4})', rows[0][0]) if rows and rows[0] else None
    if not m or m.group(1).title() not in MONTH_NUM:
        raise SystemExit(f'{path.name}: cannot read the month from the title line {rows[0][:1]}')
    label = f'{m.group(1).title()} {m.group(2)}'
    month = date(int(m.group(2)), MONTH_NUM[m.group(1).title()], 1)

    hdr_at = [i for i, r in enumerate(rows) if r and r[0].strip() == 'N/R/U']
    if not hdr_at:
        raise SystemExit(f'{path.name}: no N/R/U header row')
    header = [c.strip() for c in rows[hdr_at[-1]]]
    idx = {c: i for i, c in enumerate(header) if c}
    if 'License Type' in idx:
        layout, type_col = 'license_type_v2', 'License Type'
    elif 'BLA Type' in idx:
        layout, type_col = 'bla_type_v1', 'BLA Type'
    else:
        raise SystemExit(f'{path.name}: neither "License Type" nor "BLA Type" in header')
    for need in ('BLA Number', 'Product Number'):
        if need not in idx:
            raise SystemExit(f'{path.name}: missing column {need!r}')
    width = max(idx.values()) + 1

    problems, out, seen, shorts = [], [], set(), {}
    for lineno, r in enumerate(rows[hdr_at[-1] + 1:], hdr_at[-1] + 2):
        if not any(c.strip() for c in r):
            continue
        if len(r) < width:
            problems.append(f'line {lineno}: only {len(r)} fields (need {width})')
            continue
        get = lambda col: r[idx[col]].strip() if col in idx else ''
        # Spreadsheet-saved months dropped leading zeros ('17835'/'1'); every clean month uses 6 and 3 digits.
        bla, prod = get('BLA Number'), get('Product Number')
        key = (bla.zfill(6) if bla.isdigit() else bla, prod.zfill(3) if prod.isdigit() else prod)
        if not key[0] or not key[1] or not get(type_col):
            problems.append(f'line {lineno}: missing BLA number, product number or license type')
            continue
        if key in seen:
            problems.append(f'line {lineno}: duplicate key {key}')
            continue
        seen.add(key)
        rec = {col: nz(get(h)) for h, col in TEXT.items()}
        notes = {}
        for h, (col, pivot) in DATES.items():
            raw = get(h)
            rec[col] = parse_date(raw, pivot)
            if rec[col] is not None and parse_date(raw) is None:
                shorts.setdefault(len(out), {})[col] = raw  # '14-Jun-30': year is a guess until cross-checked
            if raw and rec[col] is None:
                notes[col] = raw  # e.g. 'Date TBD'
        flag = r[0].strip() or None
        if flag not in (None, 'N', 'R', 'U'):
            # Source typo (e.g. 'Y' on one May 2025 row): keep the raw text in date_notes, store no flag.
            notes['change_flag_raw'] = flag
            flag = None
        plp = None if 'Patent List Provided' not in idx else get('Patent List Provided').upper() == 'YES'
        out.append((key[0], key[1], rec['applicant'], rec['proprietary_name'], rec['proper_name'], get(type_col),
                    rec['strength'], rec['dosage_form'], rec['route'], rec['presentation'],
                    rec['marketing_status'], rec['licensure'], rec['approval_date'],
                    rec['interchangeable_approval_date'], rec['interchangeable_supplement_number'],
                    rec['ref_product_proper_name'], rec['ref_product_proprietary_name'],
                    rec['supplement_number'], rec['submission_type'], rec['license_number'], rec['center'],
                    rec['first_licensure_date'], rec['exclusivity_exp_date'],
                    rec['first_interchangeable_excl_exp'], rec['ref_product_excl_exp'], rec['orphan_excl_exp'],
                    plp, json.dumps(notes) if notes else None, flag))
    return {'label': label, 'month': month, 'layout': layout, 'encoding': enc, 'rows': out, 'problems': problems, 'shorts': shorts}

POS = {c: i - 1 for i, c in enumerate(COLS)}  # tuple position (rows exclude release_id)


def resolve_short_dates(parsed):
    """Fix two-digit years ('13-Mar-24' is 1924 or 2024?) using the same product's unambiguous dates in other months."""
    truth = {}
    for _, d in parsed:
        for i, row in enumerate(d['rows']):
            for col, _pivot in DATES.values():
                v = row[POS[col]]
                if v is not None and col not in d['shorts'].get(i, {}):
                    truth.setdefault((row[0], row[1], col), set()).add(v)
    stats, pivot_only = {'confirmed by another month': 0, 'corrected by another month': 0, 'pivot guess only': 0}, {}
    for _, d in parsed:
        for i, cols in d['shorts'].items():
            row = list(d['rows'][i])
            for col, raw in cols.items():
                day, mon, yy = raw.split('-')
                cands = [t for t in truth.get((row[0], row[1], col), ())
                         if t.day == int(day) and t.year % 100 == int(yy) and t.strftime('%b') == mon.title()]
                if len(cands) == 1:
                    key = 'confirmed by another month' if cands[0] == row[POS[col]] else 'corrected by another month'
                    stats[key] += 1
                    row[POS[col]] = cands[0]
                else:
                    stats['pivot guess only'] += 1
                    pivot_only[(col, raw)] = row[POS[col]]
            d['rows'][i] = tuple(row)
    return stats, pivot_only


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dir', default='PurpleBook', help='folder with the monthly CSVs (relative to the project)')
    ap.add_argument('--dry-run', action='store_true', help='parse only; no database connection')
    ap.add_argument('--replace', action='store_true', help='reload months that are already loaded')
    args = ap.parse_args()

    folder = ROOT / args.dir
    parsed = [(p, parse_file(p)) for p in sorted(folder.glob('*.csv'))]
    if not parsed:
        raise SystemExit(f'No CSV files in {folder}')
    parsed.sort(key=lambda x: x[1]['month'])
    months = [x[1]['month'] for x in parsed]
    if len(set(months)) != len(months):
        raise SystemExit('Two files claim the same month; check the title lines.')

    stats, pivot_only = resolve_short_dates(parsed)
    print('Two-digit-year dates:', stats)
    risky = sorted((k, v) for k, v in pivot_only.items() if v.year >= 2000 and k[0] in
                   ('approval_date', 'interchangeable_approval_date', 'first_licensure_date') and v.year <= 2026)
    if risky:
        print(f'  {len(risky)} distinct guessed approval-type values read as 20xx (could be 19xx), e.g. {risky[:4]}')

    bad = False
    for p, d in parsed:
        print(f"{d['label']:<16} {d['layout']:<16} {d['encoding']:<6} rows={len(d['rows']):<5} "
              f"problems={len(d['problems'])}  {p.name}")
        for msg in d['problems'][:5]:
            print('    PROBLEM', msg)
        bad = bad or bool(d['problems'])
    if bad:
        raise SystemExit('Fix the problems above before loading.')
    if args.dry_run:
        print(f'Dry run: {len(parsed)} files parsed, nothing written.')
        return

    with connect() as conn:
        for p, d in parsed:
            sha = sha256_of([p])
            with conn.transaction(), conn.cursor() as cur:
                found = find_release(cur, 'purple_book', d['month'], sha)
                if found and not args.replace:
                    print(f"skip   {d['label']}: already loaded (release_id={found[0]})")
                    continue
                if found:
                    cur.execute('DELETE FROM fda.pb_product WHERE release_id = %s', (found[0],))
                    cur.execute('DELETE FROM fda.ingest_release WHERE release_id = %s', (found[0],))
                cur.execute(
                    'INSERT INTO fda.ingest_release (source, release_label, release_month, source_file, '
                    "file_sha256, layout, row_counts) VALUES ('purple_book', %s, %s, %s, %s, %s, %s::jsonb) "
                    'RETURNING release_id',
                    (d['label'], d['month'], str(p.relative_to(ROOT)), sha, d['layout'],
                     json.dumps({'pb_product': len(d['rows'])})))
                rid = cur.fetchone()[0]
                copy_rows(cur, 'fda.pb_product', COLS, ((rid,) + r for r in d['rows']))
                got = conn.execute('SELECT count(*) FROM fda.pb_product WHERE release_id = %s', (rid,)).fetchone()[0]
                if got != len(d['rows']):
                    raise SystemExit(f"{d['label']}: loaded {got} rows but parsed {len(d['rows'])}; rolled back")
                print(f"loaded {d['label']}: {got} rows (release_id={rid})")
        refresh_drug_names(conn)


if __name__ == '__main__':
    sys.exit(main())
