"""Phase 5.7: load one drug family into the evidence store as a background job (started by ensure_evidence).

  .venv/bin/python scripts/evidence/ensure_family.py adalimumab

Steps: PubMed + ClinicalTrials.gov + FDA labels (switchagent.ingest.ingest_family, which also tags indications) ->
embeddings for the active model (switchagent.embed.embed_pending) -> minimum-coverage check (at least
jobs.MIN_PUBMED abstracts, every chunk of the family embedded). Progress and the result go to
reports/ingest_jobs/<family>.json; the full log to reports/ingest_jobs/<family>.log. Only one job runs at a time
(lock file). Safe to re-run: unchanged documents are left alone and only missing embeddings are added.
"""
import fcntl
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db, embed  # noqa: E402
from switchagent.db import load_env  # noqa: E402
from switchagent.orchestrator import jobs  # noqa: E402


def log(msg):
    print(f'{time.strftime("%H:%M:%S")} {msg}', flush=True)


def coverage(family, table):
    docs = {r['source']: r['n'] for r in db.query(
        'SELECT d.source, count(DISTINCT d.doc_id) AS n FROM evidence.document d JOIN evidence.document_family f '
        'USING (doc_id) WHERE f.family_key = %s GROUP BY 1', (family,))}
    ch = db.query(f'SELECT count(DISTINCT c.chunk_id) AS total, count(DISTINCT e.chunk_id) AS embedded '
                  f'FROM evidence.chunk c JOIN evidence.document_family f USING (doc_id) '
                  f'LEFT JOIN {table} e USING (chunk_id) WHERE f.family_key = %s', (family,))[0]
    return {'documents': docs, 'chunks': ch['total'], 'embedded_chunks': ch['embedded']}


def main(family):
    load_env()
    jobs.JOBS.mkdir(parents=True, exist_ok=True)
    lock = open(jobs.JOBS / '.lock', 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        jobs.write_status(family, status='failed', error='another ingestion job holds the lock')
        return 1
    jobs.write_status(family, status='running', pid=os.getpid(), step='ingest (PubMed, trials, labels, tags)')
    t0 = time.time()
    try:
        from switchagent.ingest import ingest_family
        res = ingest_family(family, log=log)
        jobs.write_status(family, step='embed (active model)', ingest={k: res.get(k) for k in
                                                                       ('pubmed', 'clinicaltrials', 'labels')})
        emb = embed.embed_pending(log=log)
        table = embed.ensure_table(emb['tag'])
        cov = coverage(res['family'], table)
        ok = cov['documents'].get('pubmed', 0) >= jobs.MIN_PUBMED and cov['embedded_chunks'] == cov['chunks']
        msg = None if ok else (f"below minimum coverage: {cov['documents'].get('pubmed', 0)} abstracts "
                               f"(need {jobs.MIN_PUBMED}), {cov['embedded_chunks']}/{cov['chunks']} chunks embedded")
        jobs.write_status(family, status='done' if ok else 'insufficient', step='finished', coverage=cov,
                          embedding={'tag': emb['tag'], 'windows': emb['windows']}, error=msg,
                          seconds=round(time.time() - t0), finished=time.strftime('%Y-%m-%dT%H:%M:%S'))
        log(f"finished: {cov} ({'OK' if ok else msg})")
        return 0
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        jobs.write_status(family, status='failed', error=f'{type(e).__name__}: {str(e)[:300]}',
                          seconds=round(time.time() - t0))
        return 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
