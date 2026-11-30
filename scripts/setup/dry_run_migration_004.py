"""Dry run of migrations/004_embedding_parts.sql: apply, exercise with a real chunk, then ROLL BACK.

  .venv/bin/python scripts/setup/dry_run_migration_004.py
"""
import sys

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import ROOT, connect

SQL = (ROOT / 'migrations' / '004_embedding_parts.sql').read_text(encoding='utf-8')


def main():
    conn = connect()
    try:
        conn.execute(SQL)
        print('migration 004 executed without error')
        cid = conn.execute('SELECT chunk_id FROM evidence.chunk ORDER BY chunk_id LIMIT 1').fetchone()[0]
        print('table ->', conn.execute("SELECT evidence.create_embedding_table('dryrun_parts', 'test', 'test-8d', 8)").fetchone()[0])
        conn.execute("INSERT INTO evidence.chunk_embedding_dryrun_parts (chunk_id, part, embedding) VALUES "
                     "(%s, 0, '[1,0,0,0,0,0,0,0]'), (%s, 1, '[0,1,0,0,0,0,0,0]')", (cid, cid))
        try:
            conn.execute("SAVEPOINT s")
            conn.execute("INSERT INTO evidence.chunk_embedding_dryrun_parts (chunk_id, part, embedding) VALUES (%s, 1, '[0,0,1,0,0,0,0,0]')", (cid,))
            print('FAIL: duplicate (chunk, part) accepted')
        except Exception as e:  # noqa: BLE001
            conn.execute('ROLLBACK TO SAVEPOINT s')
            print('duplicate (chunk, part) rejected:', type(e).__name__)
        best = conn.execute("SELECT chunk_id, min(embedding <=> '[0,0.9,0.1,0,0,0,0,0]') d, count(*) parts "
                            "FROM evidence.chunk_embedding_dryrun_parts GROUP BY chunk_id").fetchone()
        print('best-window score per chunk:', best)
        print('DRY RUN OK')
    finally:
        conn.rollback()
        n = conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema='evidence' AND table_name LIKE 'chunk_embedding_%'").fetchone()[0]
        print('after rollback: embedding tables =', n, '| registry rows =',
              conn.execute('SELECT count(*) FROM evidence.embedding_model').fetchone()[0])
        conn.close()


if __name__ == '__main__':
    sys.exit(main())
