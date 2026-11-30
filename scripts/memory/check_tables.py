"""Read-only: are the Phase 10/11 tables there, and what do they hold? Prints no secrets.

  .venv/bin/python scripts/memory/check_tables.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db  # noqa: E402

TABLES = [('agent.dossier', 'migration 011'), ('agent.dossier_claim', 'migration 011'),
          ('agent.signoff', 'migration 012'), ('agent.claim_challenge', 'migration 012')]
for t, mig in TABLES:
    ok = db.query('SELECT to_regclass(%s)::text AS t', (t,))[0]['t']
    n = db.query(f'SELECT count(*) AS n FROM {t}')[0]['n'] if ok else None
    print(f"{t:24} {'present' if ok else 'MISSING (apply ' + mig + ')':32} rows: {'' if n is None else n}")
if db.query("SELECT to_regclass('agent.dossier')::text AS t")[0]['t']:
    rows = db.query('SELECT reference, family, level, best_product, source, created_at::date AS day, '
                    "(snapshot->>'studies_source') AS studies FROM agent.dossier ORDER BY created_at")
    print(f'\n{len(rows)} stored dossier(s):')
    for r in rows:
        print(f"  {r['day']}  {r['reference']:10} {r['family']:12} {r['level'] or '':12} {r['best_product'] or '':10} "
              f"{r['source']:9} studies {r['studies']}")
