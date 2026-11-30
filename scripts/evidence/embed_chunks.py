"""Embed every chunk that has no vectors yet for one embedding model -> pgvector. Safe to re-run.

  .venv/bin/python scripts/evidence/embed_chunks.py                       # PubMedBERT (the active model)
  .venv/bin/python scripts/evidence/embed_chunks.py --tag medcpt_768      # MedCPT article encoder, a second table
The first run of a model downloads it from Hugging Face. Embedding a second model never touches the first one's table
and does not change which model is active.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import embed  # noqa: E402

tag = sys.argv[sys.argv.index('--tag') + 1] if '--tag' in sys.argv else embed.TAG
print(json.dumps(embed.embed_pending(tag=tag), indent=2))
