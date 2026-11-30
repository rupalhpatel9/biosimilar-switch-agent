"""Phase 7 (step 7.4 input): every label sentence that mentions latex, rubber, polysorbate, sorbitol or fructose, by
product, found by plain keyword search (independent of the Screener's rules). Used to draft the expected results of the
synthetic cases by reading the label text itself.

  python scripts/screener/dump_label_mentions.py        # -> reports/label_mentions_<date>.txt
"""
import re
from collections import defaultdict
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent import db
from switchagent.db import ROOT

FAMILIES = ['biologic:infliximab', 'biologic:adalimumab', 'small_molecule:atorvastatin',
            'biologic:insulin glargine', 'biologic:insulin lispro']
WORDS = re.compile(r'latex|rubber|polysorbate|sorbitol|fructose', re.I)
SENT = re.compile(r'(?<=[.;])\s+|\n+')


def main():
    out = [f'Label mentions — {date.today()} (keywords: latex, rubber, polysorbate, sorbitol, fructose)', '']
    for fam in FAMILIES:
        path, key = fam.split(':', 1)
        docs = db.query(
            "SELECT d.doc_id, d.product_ref, d.external_id, d.title, d.published_on, d.metadata->>'brand' AS brand "
            "FROM evidence.document d JOIN evidence.document_family f USING (doc_id) "
            "WHERE d.source = 'label' AND f.path = %s AND f.family_key = %s ORDER BY d.product_ref, d.published_on",
            (path, key))
        out += [f'==== {fam}: {len(docs)} labels', '']
        by_ref = defaultdict(list)
        for d in docs:
            by_ref[d['product_ref']].append(d)
        for ref, ds in sorted(by_ref.items(), key=lambda kv: str(kv[0])):
            out.append(f'-- {ref}: ' + '; '.join(f"{d['brand'] or d['title']} (set {d['external_id'][:8]}, "
                                                    f"{d['published_on']})" for d in ds))
            hits = 0
            for d in ds:
                rows = db.query('SELECT section, text FROM evidence.chunk WHERE doc_id = %s ORDER BY chunk_id',
                                (d['doc_id'],))
                seen = set()
                for r in rows:
                    for s in SENT.split(r['text']):
                        s = s.strip()
                        if WORDS.search(s) and (r['section'], s) not in seen:
                            seen.add((r['section'], s))
                            hits += 1
                            out.append(f"   [{d['external_id'][:8]} {r['section']}] {s[:400]}")
            if not hits:
                out.append('   (no sentence mentions any keyword)')
            out.append('')
    path = ROOT / 'reports' / f'label_mentions_{date.today()}.txt'
    path.write_text('\n'.join(out) + '\n', encoding='utf-8')
    print('\n'.join(out[:60]))
    print('...\nSaved', path)


if __name__ == '__main__':
    main()
