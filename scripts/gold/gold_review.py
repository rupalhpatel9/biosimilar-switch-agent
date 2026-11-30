"""Gold-set review tooling (docs/gold/README.md).

  .venv/bin/python scripts/gold/gold_review.py check       # validate gold_draft.jsonl against abstracts.json
  .venv/bin/python scripts/gold/gold_review.py make-csv    # gold_draft.jsonl -> review.csv (one row per study x field)
  .venv/bin/python scripts/gold/gold_review.py merge       # reviewed review.csv -> gold_v1.jsonl (refuses on any problem)
"""
import csv
import json
import sys
from pathlib import Path

GOLD = Path(__file__).resolve().parents[2] / 'docs' / 'gold'
sys.path.insert(0, str(GOLD.parent.parent))
from switchagent.extract.schema import FIELDS, NR, NUMERIC, check_field  # noqa: E402  (shared with the Extractor)


def load_abstracts():
    return {a['study_id']: a for a in json.loads((GOLD / 'abstracts.json').read_text(encoding='utf-8'))}


def cmd_check():
    abstracts, n_bad = load_abstracts(), 0
    for line in (GOLD / 'gold_draft.jsonl').read_text(encoding='utf-8').splitlines():
        g = json.loads(line)
        text = abstracts[g['study_id']]['chunk_text']
        for f in FIELDS:
            item = g['fields'].get(f) or {}
            for p in check_field(f, item.get('value'), item.get('quote'), text):
                n_bad += 1
                print(f"  {g['study_id']:<14} {f:<20} {p}")
    print('draft OK' if not n_bad else f'{n_bad} problem(s)')
    return n_bad


def cmd_make_csv():
    abstracts = load_abstracts()
    rows = []
    for line in (GOLD / 'gold_draft.jsonl').read_text(encoding='utf-8').splitlines():
        g = json.loads(line)
        a = abstracts[g['study_id']]
        for f in FIELDS:
            item = g['fields'].get(f) or {}
            v, q = item.get('value'), item.get('quote')
            rows.append({'study_id': g['study_id'], 'split': g['split'], 'title': a['title'][:90], 'url': a['url'],
                         'field': f, 'draft_value': ', '.join(v) if isinstance(v, list) else v, 'draft_quote': q or '',
                         'quote_found': '' if v == NR else ('yes' if q and q in a['chunk_text'] else 'no'),
                         'drafter_note': item.get('note', ''), 'decision': '', 'corrected_value': '',
                         'corrected_quote': '', 'reviewer_note': ''})
    path = GOLD / 'review.csv'
    with path.open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f'{len(rows)} rows written to {path}')


def cmd_merge():
    abstracts = load_abstracts()
    with (GOLD / 'review.csv').open(newline='', encoding='utf-8-sig') as fh:
        rows = list(csv.DictReader(fh))
    studies, problems, unsure = {}, [], 0
    for r in rows:
        d = (r['decision'] or '').strip().lower()
        if d not in ('ok', 'fix', 'unsure'):
            problems.append(f"{r['study_id']} {r['field']}: decision is blank or not ok/fix/unsure")
            continue
        if d == 'unsure':
            unsure += 1
        v = r['corrected_value'].strip() if d == 'fix' and r['corrected_value'].strip() else r['draft_value']
        q = r['corrected_quote'] if d == 'fix' and r['corrected_quote'].strip() else r['draft_quote']
        v = NR if v.strip().lower() == NR else v.strip()
        if r['field'] == 'indications' and v != NR:
            v = [x.strip() for x in v.split(',') if x.strip()]
        q = None if v == NR else (q or None)
        text = abstracts[r['study_id']]['chunk_text']
        for p in check_field(r['field'], v, q, text):
            problems.append(f"{r['study_id']} {r['field']}: {p}")
        if r['field'] in NUMERIC and v != NR:
            try:
                v = NUMERIC[r['field']](v)
            except ValueError:
                pass
        s = studies.setdefault(r['study_id'], {'study_id': r['study_id'], 'split': r['split'], 'fields': {}})
        s['fields'][r['field']] = {'value': v, 'quote': q, 'status': d, 'note': r['reviewer_note']}
    if problems:
        print('NOT merged. Fix these rows in review.csv and run again:')
        for p in problems:
            print('  ' + p)
        sys.exit(1)
    out = GOLD / 'gold_v1.jsonl'
    out.write_text('\n'.join(json.dumps(s, ensure_ascii=False) for s in studies.values()) + '\n', encoding='utf-8')
    print(f'{len(studies)} studies written to {out} ({unsure} field(s) marked unsure are excluded from scoring)')


if __name__ == '__main__':
    {'check': cmd_check, 'make-csv': cmd_make_csv, 'merge': cmd_merge}.get(
        (sys.argv[1:] or [''])[0], lambda: print(__doc__))()
