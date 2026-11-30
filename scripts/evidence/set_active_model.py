"""Choose which embedding model evidence search uses (the is_active row in evidence.embedding_model).

  .venv/bin/python scripts/evidence/set_active_model.py                 # show the models and which is active
  .venv/bin/python scripts/evidence/set_active_model.py medcpt_768      # make MedCPT active
Other tables are kept: switching back is one command.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db, embed  # noqa: E402

if len(sys.argv) > 1:
    embed.set_active(sys.argv[1])
    print('active model set to', sys.argv[1])
for r in db.query('SELECT m.tag, m.model_name, m.distance, m.is_active, m.created_at FROM evidence.embedding_model m ORDER BY created_at'):
    n = db.query(f"SELECT count(*) AS n FROM evidence.chunk_embedding_{r['tag']}")[0]['n']
    print(f"  {'*' if r['is_active'] else ' '} {r['tag']:<16} {r['model_name']:<58} {r['distance']:<14} {n} windows")
