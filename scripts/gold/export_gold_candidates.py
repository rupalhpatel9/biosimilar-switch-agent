"""Export the abstracts chosen for the Phase 3 extractor gold set, with the EXACT stored chunk text.

  .venv/bin/python scripts/gold/export_gold_candidates.py                   # writes docs/gold/abstracts.json
  .venv/bin/python scripts/gold/export_gold_candidates.py --ingest-missing  # first adds missing PMIDs to the store (and embeds)
Read-only. The gold set's evidence quotes must appear verbatim in chunk_text, the same text the Verifier will check.
Selection (fixed 2026-11-18): 12 infliximab abstracts by PMID (known switching studies + observational/registry
studies + 1 systematic review), and 1-2 per other family picked by a fixed rule (first match by doc_id).
Change 2026-11-18 (prompt p3): the two insulin glargine picks were therapy switches (NPH -> glargine), not biosimilar
switches; replaced by PMID with INSTRIDE 3 (31691472, test) and the ABES post hoc switch analysis (35471721, dev).
Read-only unless --ingest-missing is given.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db  # noqa: E402

INFLIXIMAB = ['28502609', '30762274', '32965617', '27117698', '27130908', '29042358', '28473425',
              '33070332', '39139221', '29368188', '28667429', '30411382']
GLARGINE = [('31691472', 'glargine biosimilar switching RCT (INSTRIDE 3)'),
            ('35471721', 'glargine biosimilar switch, post hoc (ABES)')]
RULES = [   # (family, label, SQL condition on d = evidence.document)
    ('insulin lispro', 'lispro follow-on (SAR342434 / Admelog)',
     "(d.title ILIKE '%%SAR342434%%' OR d.title ILIKE '%%admelog%%' OR d.title ILIKE '%%SORELLA%%')"),
    ('atorvastatin', 'atorvastatin generic',
     "(d.title ILIKE '%%generic%%' OR d.title ILIKE '%%bioequivalen%%')"),
]
SQL = ('SELECT d.doc_id, d.external_id AS pmid, d.url, d.title, d.published_on, d.metadata, c.chunk_id, c.text, '
       '(SELECT array_agg(f.family_key) FROM evidence.document_family f WHERE f.doc_id = d.doc_id) AS families '
       'FROM evidence.document d JOIN evidence.chunk c ON c.doc_id = d.doc_id AND c.chunk_index = 0 '
       "WHERE d.source = 'pubmed' ")


def rec(r, why):
    m = r['metadata'] or {}
    return {'doc_id': r['doc_id'], 'study_id': f"PMID:{r['pmid']}", 'url': r['url'], 'title': r['title'],
            'journal': m.get('journal'), 'year': r['published_on'].year if r['published_on'] else None,
            'publication_types': m.get('publication_types'), 'families': r['families'], 'selected_as': why,
            'chunk_id': r['chunk_id'], 'chunk_text': r['text']}


if '--ingest-missing' in sys.argv[1:]:
    from switchagent import embed
    from switchagent.ingest import ingest_pmids
    have = {r['pmid'] for r in db.query(SQL + 'AND d.external_id = ANY(%s)', ([p for p, _ in GLARGINE],))}
    need = [p for p, _ in GLARGINE if p not in have]
    if need:
        print('Adding to the evidence store (insulin glargine):', need)
        ingest_pmids(need, 'insulin glargine')
        for tag in embed.registered_tags():
            print(f'Embedding new chunks with {tag}:', embed.embed_pending(tag=tag))
    else:
        print('Glargine PMIDs already in the store.')

out, missing = [], []
rows = {r['pmid']: r for r in db.query(SQL + 'AND d.external_id = ANY(%s)', (INFLIXIMAB,))}
for p in INFLIXIMAB:
    (out.append(rec(rows[p], 'infliximab, by PMID')) if p in rows else missing.append(p))
grows = {r['pmid']: r for r in db.query(SQL + 'AND d.external_id = ANY(%s)', ([p for p, _ in GLARGINE],))}
for p, label in GLARGINE:
    (out.append(rec(grows[p], label)) if p in grows else missing.append(f'{p} (run with --ingest-missing)'))
for fam, label, cond in RULES:
    r = db.query(SQL + 'AND EXISTS (SELECT 1 FROM evidence.document_family f WHERE f.doc_id = d.doc_id AND f.family_key = %s) '
                 f'AND {cond} ORDER BY d.doc_id LIMIT 1', (fam,))
    (out.append(rec(r[0], label)) if r else missing.append(label))
path = ROOT / 'docs' / 'gold' / 'abstracts.json'
path.write_text(json.dumps(out, indent=2, default=str), encoding='utf-8')
print(f'{len(out)} abstracts written to {path}')
for x in out:
    print(f"  {x['study_id']:<14} {x['selected_as']:<38} {x['title'][:70]}")
if missing:
    print('NOT FOUND (not in the evidence store):', missing)
