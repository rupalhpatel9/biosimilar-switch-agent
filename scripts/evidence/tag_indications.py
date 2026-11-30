"""Tag documents with the indications they are about (soft indication filter). Safe to re-run.

  .venv/bin/python scripts/setup/apply_sql.py migrations/005_indications.sql     # once
  .venv/bin/python scripts/evidence/tag_indications.py            # tag documents not checked yet
  .venv/bin/python scripts/evidence/tag_indications.py --retag    # re-tag everything (after a lexicon change)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db, indications  # noqa: E402

print(indications.tag_missing(retag='--retag' in sys.argv))
for r in db.query('SELECT f.family_key, i.indication, count(*) AS n FROM evidence.document_indication i '
                  'JOIN evidence.document_family f USING (doc_id) GROUP BY 1, 2 ORDER BY 1, 3 DESC'):
    print(f"  {r['family_key']:<18} {indications.LABEL.get(r['indication'], r['indication']):<50} {r['n']:>5}")
n = db.query('SELECT count(*) AS n FROM evidence.document d WHERE NOT EXISTS '
             '(SELECT 1 FROM evidence.document_indication i WHERE i.doc_id = d.doc_id)')[0]['n']
print(f'  documents with no indication found: {n} (no penalty: the filter is a soft boost)')
