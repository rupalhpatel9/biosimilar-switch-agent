"""Phase 7.1: find latex / polysorbate / sorbitol statements in every stored label and load evidence.label_fact.

  python scripts/screener/build_label_facts.py --dry-run   # count facts, write the report, no database writes
  python scripts/screener/build_label_facts.py             # replace all facts (one transaction) and write the report

The report (reports/label_facts_<date>.txt) gives, per product application, the signal for each factor with its
quotes, plus the products that have no label loaded (their factors are UNKNOWN in the Screener).
"""
import argparse
import json
from collections import defaultdict
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent import db
from switchagent.db import ROOT
from switchagent.screener.label_facts import FACTORS, RULES_VERSION, facts_from_text, product_signals

COLS = ['doc_id', 'chunk_id', 'product_ref', 'factor', 'signal', 'section', 'quote', 'rule_id', 'rules_version']


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    rows = db.query("SELECT c.chunk_id, c.doc_id, c.section, c.text, d.product_ref, d.title "
                    "FROM evidence.chunk c JOIN evidence.document d USING (doc_id) "
                    "WHERE d.source = 'label' AND d.product_ref IS NOT NULL ORDER BY d.product_ref, c.chunk_id")
    facts, seen = [], set()
    for r in rows:
        for f in facts_from_text(r['section'], r['text']):
            assert f['quote'] in r['text'], 'quote must be an exact substring'
            key = (r['chunk_id'], f['factor'], f['signal'], f['quote'])
            if key in seen:
                continue
            seen.add(key)
            facts.append(dict(f, doc_id=r['doc_id'], chunk_id=r['chunk_id'], product_ref=r['product_ref'],
                              rules_version=RULES_VERSION))
    by_ref = defaultdict(list)
    for f in facts:
        by_ref[f['product_ref']].append(f)
    refs = sorted({r['product_ref'] for r in rows})
    titles = defaultdict(set)
    for r in rows:
        titles[r['product_ref']].add(r['title'] or '')
    out = [f'Label facts — {date.today()} (rules {RULES_VERSION}): {len(facts)} facts from {len(rows)} label chunks, '
           f'{len(refs)} products with labels', '']
    for ref in refs:
        sig = product_signals(by_ref.get(ref, []), True)
        out.append(f"== {ref}  ({'; '.join(sorted(t for t in titles[ref] if t))[:120]})")
        for fac in FACTORS:
            s = sig[fac]
            out.append(f"   {fac:<15} {s['signal']}")
            for q in s['quotes'][:3]:
                out.append(f"      {q['signal'][:8]:<8} [{q['section']}] {q['quote']}")
        out.append('')
    target = ROOT / 'reports' / f'label_facts_{date.today()}.txt'
    target.write_text('\n'.join(out) + '\n', encoding='utf-8')
    print('\n'.join(out[:3]))
    counts = defaultdict(int)
    for f in facts:
        counts[f"{f['factor']}:{f['signal']}"] += 1
    print(json.dumps(counts, indent=1, sort_keys=True))
    if args.dry_run:
        print('Dry run: nothing written. Report:', target)
        return
    from common import connect, copy_rows  # scripts/common.py
    with connect() as conn:
        cur = conn.cursor()
        cur.execute('DELETE FROM evidence.label_fact')
        n = copy_rows(cur, 'evidence.label_fact', COLS, ([f[c] for c in COLS] for f in facts))
    print(f'Loaded {n} facts. Report: {target}')


if __name__ == '__main__':
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))
    main()
