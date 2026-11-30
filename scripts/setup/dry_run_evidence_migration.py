"""Dry run of migrations/003_evidence_store.sql: apply it, exercise it, then ROLL BACK. Nothing is kept.

  .venv/bin/python scripts/setup/dry_run_evidence_migration.py

Everything happens in one transaction that is rolled back at the end (and on any error). Afterwards the script
checks that schema "evidence" does not exist, which proves nothing persisted.
"""
import sys

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import ROOT, connect

SQL = (ROOT / 'migrations' / '003_evidence_store.sql').read_text(encoding='utf-8')


def main():
    conn = connect()
    try:
        avail = conn.execute("SELECT name, default_version, installed_version FROM pg_available_extensions "
                             "WHERE name = 'vector'").fetchone()
        print('vector extension available:', avail)
        if not avail:
            raise SystemExit('pgvector is not available on this Supabase project.')

        conn.execute(SQL)
        print('migration SQL executed without error')
        print('vector version:', conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()[0])

        # --- exercise the schema with throwaway data ---------------------------------------------------------
        conn.execute("INSERT INTO evidence.retrieval_run (source, query_text) VALUES ('pubmed', 'dry run') ")
        did = conn.execute(
            "INSERT INTO evidence.document (source, external_id, url, title, body_sha256) "
            "VALUES ('pubmed', '0', 'https://pubmed.ncbi.nlm.nih.gov/0/', 'Switching infliximab test', 'x') "
            "RETURNING doc_id").fetchone()[0]
        conn.execute("INSERT INTO evidence.document_family VALUES (%s, 'biologic', 'infliximab')", (did,))
        cid = conn.execute(
            "INSERT INTO evidence.chunk (doc_id, chunk_index, section, context, text, text_sha256) "
            "VALUES (%s, 0, 'abstract', 'Switching infliximab test', "
            "'Switching from originator infliximab to the biosimilar CT-P13 was non-inferior.', 'y') "
            "RETURNING chunk_id", (did,)).fetchone()[0]

        # keyword side: generated tsvector + GIN
        kw = conn.execute("SELECT chunk_id FROM evidence.chunk WHERE fts @@ websearch_to_tsquery('english', 'infliximab switching')").fetchall()
        print('keyword search hits:', len(kw))

        # semantic side, small vector table
        print('create_embedding_table ->', conn.execute(
            "SELECT evidence.create_embedding_table('dryrun_small', 'test', 'test-8d', 8)").fetchone()[0])
        conn.execute("INSERT INTO evidence.chunk_embedding_dryrun_small (chunk_id, embedding) VALUES (%s, '[1,0,0,0,0,0,0,0]')", (cid,))
        nn = conn.execute("SELECT chunk_id, embedding <=> '[0.9,0.1,0,0,0,0,0,0]' AS dist FROM evidence.chunk_embedding_dryrun_small "
                          "ORDER BY embedding <=> '[0.9,0.1,0,0,0,0,0,0]' LIMIT 1").fetchone()
        print('nearest neighbour:', nn)

        # >2000 dimensions must switch to halfvec and still build an HNSW index
        print('create_embedding_table (3072 dims) ->', conn.execute(
            "SELECT evidence.create_embedding_table('dryrun_large', 'test', 'test-3072d', 3072)").fetchone()[0])
        col = conn.execute("SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                           "WHERE attrelid = 'evidence.chunk_embedding_dryrun_large'::regclass AND attname = 'embedding'").fetchone()[0]
        idx = conn.execute("SELECT count(*) FROM pg_indexes WHERE schemaname = 'evidence' "
                           "AND tablename = 'chunk_embedding_dryrun_large' AND indexdef LIKE '%hnsw%'").fetchone()[0]
        print('3072-dim column type:', col, '| hnsw indexes:', idx)

        # combined view
        row = conn.execute("SELECT source, title, families FROM evidence.chunk_search WHERE chunk_id = %s", (cid,)).fetchone()
        print('chunk_search view row:', row)

        # guard: bad tag must be rejected
        try:
            conn.execute("SAVEPOINT s")
            conn.execute("SELECT evidence.create_embedding_table('Bad Tag; DROP', 'x', 'x', 8)")
            print('FAIL: bad tag was accepted')
        except Exception as e:  # noqa: BLE001
            conn.execute("ROLLBACK TO SAVEPOINT s")
            print('bad tag rejected:', type(e).__name__)
        print('DRY RUN OK')
    finally:
        conn.rollback()
        left = conn.execute("SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'evidence'").fetchone()[0]
        ext = conn.execute("SELECT count(*) FROM pg_extension WHERE extname = 'vector'").fetchone()[0]
        print(f"after rollback: evidence schema exists = {bool(left)}, vector extension installed = {bool(ext)}")
        conn.close()


if __name__ == '__main__':
    sys.exit(main())
