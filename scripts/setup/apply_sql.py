"""Run a .sql file against Supabase in one transaction.   python scripts/setup/apply_sql.py migrations/002_resolver.sql"""
import sys
import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1]))   # scripts/common.py (shared helpers)
from common import ROOT, connect

if len(sys.argv) != 2:
    raise SystemExit(__doc__)
sql = (ROOT / sys.argv[1]).read_text(encoding='utf-8')
with connect() as conn:   # commits on success, rolls back on any error
    conn.execute(sql)
    n = conn.execute('SELECT count(*) FROM fda.drug_names').fetchone()[0] if 'drug_names' in sql else None
print('Applied', sys.argv[1], '' if n is None else f'| fda.drug_names rows: {n}')
