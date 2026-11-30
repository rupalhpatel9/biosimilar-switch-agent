"""Fill the evidence tables for one drug family (documents and chunks; no embeddings).

  .venv/bin/python scripts/evidence/ingest_family.py Remicade        # any name the resolver resolves exactly
Safe to re-run: unchanged documents are left alone.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db  # noqa: E402
from switchagent.ingest import ingest_family  # noqa: E402

if len(sys.argv) < 2:
    raise SystemExit(__doc__)
result = ingest_family(' '.join(sys.argv[1:]))
print('\nSummary:', json.dumps(result, indent=2))
for r in db.query("SELECT d.source, count(DISTINCT d.doc_id) AS docs, count(c.chunk_id) AS chunks "
                  "FROM evidence.document d JOIN evidence.document_family f USING (doc_id) "
                  "LEFT JOIN evidence.chunk c USING (doc_id) WHERE f.family_key = %s GROUP BY d.source ORDER BY 1",
                  (result['family'],)):
    print(f"  {r['source']:<15} {r['docs']:>4} documents  {r['chunks']:>5} chunks")
