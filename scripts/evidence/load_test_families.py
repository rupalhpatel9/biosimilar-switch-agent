"""Load more drug families into the evidence store for testing, then embed them with every registered model.

  .venv/bin/python scripts/evidence/load_test_families.py                    # Lipitor, Humalog, Lantus + DANBIO for infliximab
  .venv/bin/python scripts/evidence/load_test_families.py Humira             # any names the resolver resolves exactly
Writes only to the evidence schema. Safe to re-run: unchanged documents are left alone, embedded chunks are skipped.
Progress is printed and saved to reports/load_families_<time>.log.
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db, embed  # noqa: E402
from switchagent.ingest import IngestError, ingest_family, ingest_pmids  # noqa: E402

DEFAULT = ['Lipitor', 'Humalog', 'Lantus']
KNOWN_MISSING = [('Remicade', ['28473425'])]          # DANBIO nationwide switch (Ann Rheum Dis 2017)

(ROOT / 'reports').mkdir(exist_ok=True)
log_path = ROOT / 'reports' / f"load_families_{datetime.now():%Y%m%d_%H%M}.log"
log_file = log_path.open('w', encoding='utf-8')


def log(msg=''):
    print(msg, flush=True)
    log_file.write(str(msg) + '\n')
    log_file.flush()


names = sys.argv[1:] or DEFAULT
summary = {}
t0 = time.time()
for name in names:
    log(f'\n=== {name}')
    try:
        r = ingest_family(name, log=log)
        summary[name] = {'family': r['family'], 'path': r['path'], 'pubmed': r['pubmed'],
                         'clinicaltrials': r['clinicaltrials'], 'labels': r['labels']}
    except IngestError as e:
        log(f'  SKIPPED: {e}')
        summary[name] = {'skipped': str(e)}
if not sys.argv[1:]:
    for fam_name, pmids in KNOWN_MISSING:
        log(f'\n=== known studies for {fam_name}: {pmids}')
        summary[f'{fam_name} PMIDs'] = ingest_pmids(pmids, fam_name, log=log)

for tag in embed.registered_tags():
    log(f'\n=== embedding new chunks with {tag}')
    summary[f'embed {tag}'] = embed.embed_pending(log=log, tag=tag)

log('\n=== evidence store by family')
for r in db.query('SELECT f.path, f.family_key, d.source, count(DISTINCT d.doc_id) AS docs, count(c.chunk_id) AS chunks '
                  'FROM evidence.document_family f JOIN evidence.document d USING (doc_id) '
                  'LEFT JOIN evidence.chunk c USING (doc_id) GROUP BY 1, 2, 3 ORDER BY 2, 3'):
    log(f"  {r['family_key']:<22} {r['path']:<15} {r['source']:<15} {r['docs']:>5} docs {r['chunks']:>6} chunks")
for tag in embed.registered_tags():
    m = db.query(f'SELECT count(*) AS n FROM evidence.chunk c WHERE NOT EXISTS '
                 f'(SELECT 1 FROM evidence.chunk_embedding_{tag} e WHERE e.chunk_id = c.chunk_id)')[0]['n']
    log(f'  chunks without {tag} vectors: {m}')
log(f'\nSummary: {json.dumps(summary, indent=2, default=str)}')
log(f'Done in {time.time() - t0:.0f}s. Log: {log_path}')
