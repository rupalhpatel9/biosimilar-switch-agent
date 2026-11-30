"""Explain identical vectors in an embedding table: are they identical text (expected) or different text (a bug)?

  .venv/bin/python scripts/evidence/check_duplicate_vectors.py               # every registered model
Read-only. Writes reports/duplicate_vectors_<date>.txt
"""
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db, embed  # noqa: E402

out = []


def p(s=''):
    print(s)
    out.append(str(s))


for tag in embed.registered_tags():
    T = f'evidence.chunk_embedding_{tag}'
    groups = db.query(
        f'WITH g AS (SELECT embedding, array_agg(chunk_id) ids, array_agg(part) parts, count(*) n FROM {T} '
        f'GROUP BY embedding HAVING count(*) > 1) SELECT ids, parts, n FROM g')
    p(f'== {tag}: {len(groups)} groups of identical vectors, {sum(g["n"] for g in groups)} windows')
    same_text = diff_text = 0
    kinds, examples = Counter(), []
    for g in groups:
        rows = db.query('SELECT c.chunk_id, c.text_sha256, c.section, d.source, d.title, d.external_id '
                        'FROM evidence.chunk c JOIN evidence.document d USING (doc_id) WHERE c.chunk_id = ANY(%s)',
                        (g['ids'],))
        shas = {r['text_sha256'] for r in rows}
        if len(shas) == 1 and len(set(g['ids'])) > 1:
            same_text += 1
            kinds[(rows[0]['source'], rows[0]['section'])] += 1
        else:
            diff_text += 1
            if len(examples) < 5:
                examples.append(rows)
    p(f'  identical chunk text (expected duplicates): {same_text} groups')
    for (src, sec), n in kinds.most_common(8):
        p(f'     {src:<15} {sec:<28} {n}')
    p(f'  DIFFERENT text with identical vectors (investigate): {diff_text} groups')
    for rows in examples:
        for r in rows:
            p(f"     chunk {r['chunk_id']} {r['source']} {r['external_id']} {r['section']} {(r['title'] or '')[:60]}")
        p('     --')
rep = ROOT / 'reports' / f'duplicate_vectors_{date.today()}.txt'
rep.write_text('\n'.join(out) + '\n', encoding='utf-8')
print('Saved', rep)
