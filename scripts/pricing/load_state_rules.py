"""Load the author-reviewed state substitution rules into policy.state_substitution (step 6.3).

  python scripts/pricing/load_state_rules.py docs/state_rules_reviewed_v1.csv --dry-run
  python scripts/pricing/load_state_rules.py docs/state_rules_reviewed_v1.csv

Review workflow: copy docs/state_rules_draft_v1.csv to docs/state_rules_reviewed_v1.csv, check each row against the
statute, correct any cell in place, and set author_decision:
  Y = approved (the Calculator may use the row)    N = rejected (kept, never used)    blank = still a draft
Rows are replaced by (state, applies_to). The Calculator and the Orchestrator read only status = 'approved'.
"""
import argparse
import csv
import sys
from datetime import datetime

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
from common import ROOT, connect

STATES = {'PA', 'NY', 'CA', 'TX', 'FL'}
APPLIES = {'interchangeable_biologic', 'ab_rated_generic'}
SUBST = {'permitted', 'mandatory', 'not_permitted'}
COLS = ['state', 'applies_to', 'substitution', 'prescriber_can_block', 'block_method', 'patient_notice',
        'patient_can_refuse', 'prescriber_notice', 'notice_days', 'record_keeping', 'statute_citation', 'source_url',
        'as_of', 'notes', 'status', 'reviewed_by', 'reviewed_at']


def boolean(text, field, problems, key):
    t = (text or '').strip().lower()
    if t in ('', 'unknown'):
        return None
    if t in ('true', 'yes', 'y'):
        return True
    if t in ('false', 'no', 'n'):
        return False
    problems.append(f'{key}: {field} must be true/false/blank, got {text!r}')
    return None


def parse_day(text):
    """Dates as spreadsheets re-save them: 2026-11-20, 2026/11/20, "2026/11/20", 11/20/2026, 11/20/26."""
    t = (text or '').strip().strip('"\'').strip()
    for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%m/%d/%Y', '%m/%d/%y'):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            continue
    return None


def read(path):
    rows, problems, seen = [], [], set()
    with open(path, newline='', encoding='utf-8-sig') as f:
        for r in csv.DictReader(f):
            key = (r['state'].strip().upper(), r['applies_to'].strip())
            if key in seen:
                problems.append(f'{key}: duplicate row')
                continue
            seen.add(key)
            if key[0] not in STATES or key[1] not in APPLIES:
                problems.append(f'{key}: unknown state or applies_to')
            if r['substitution'].strip() not in SUBST:
                problems.append(f'{key}: substitution must be one of {sorted(SUBST)}')
            if not r['statute_citation'].strip():
                problems.append(f'{key}: statute_citation is required')
            decision = (r.get('author_decision') or '').strip().upper()
            if decision not in ('Y', 'N', ''):
                problems.append(f'{key}: author_decision must be Y, N or blank')
            status = {'Y': 'approved', 'N': 'rejected', '': 'draft'}[decision if decision in ('Y', 'N') else '']
            days = r['notice_days'].strip()
            if days and not days.isdigit():
                problems.append(f'{key}: notice_days must be a whole number')
            as_of = parse_day(r['as_of'])
            if as_of is None:
                problems.append(f'{key}: as_of must be a date such as 2026-11-20, got {r["as_of"]!r}')
            notes = r['notes'].strip()
            if (r.get('author_note') or '').strip():
                notes = (notes + ' | Author: ' + r['author_note'].strip()).strip(' |')
            rows.append({
                'state': key[0], 'applies_to': key[1], 'substitution': r['substitution'].strip(),
                'prescriber_can_block': boolean(r['prescriber_can_block'], 'prescriber_can_block', problems, key),
                'block_method': r['block_method'].strip() or None, 'patient_notice': r['patient_notice'].strip() or None,
                'patient_can_refuse': boolean(r['patient_can_refuse'], 'patient_can_refuse', problems, key),
                'prescriber_notice': r['prescriber_notice'].strip() or None,
                'notice_days': int(days) if days.isdigit() else None,
                'record_keeping': r['record_keeping'].strip() or None,
                'statute_citation': r['statute_citation'].strip(), 'source_url': r['source_url'].strip() or None,
                'as_of': as_of, 'notes': notes or None, 'status': status,
                'reviewed_by': 'author' if status != 'draft' else None,
                'reviewed_at': 'now()' if status != 'draft' else None})
    return rows, problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('csv', help='reviewed CSV, relative to the project')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    rows, problems = read(ROOT / args.csv)
    for p in problems:
        print('PROBLEM', p)
    if problems:
        raise SystemExit('Fix the problems above; nothing was loaded.')
    counts = {s: sum(r['status'] == s for r in rows) for s in ('approved', 'rejected', 'draft')}
    print(f'{len(rows)} rows: {counts}')
    for r in rows:
        print(f"  {r['state']} {r['applies_to']:<24} {r['substitution']:<10} notice_days={r['notice_days']}  {r['status']}")
    if args.dry_run:
        return
    with connect() as conn:
        for r in rows:
            vals = [r[c] for c in COLS[:-1]]
            conn.execute(
                f"INSERT INTO policy.state_substitution ({', '.join(COLS)}) "
                f"VALUES ({', '.join(['%s'] * (len(COLS) - 1))}, {'now()' if r['reviewed_at'] else 'NULL'}) "
                'ON CONFLICT (state, applies_to) DO UPDATE SET '
                + ', '.join(f'{c} = EXCLUDED.{c}' for c in COLS[2:]), vals)
    print('Loaded. The Calculator uses approved rows only.')


if __name__ == '__main__':
    sys.exit(main())
