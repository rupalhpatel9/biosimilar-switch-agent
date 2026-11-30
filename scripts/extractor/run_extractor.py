"""Run the Extractor over the gold-set abstracts (docs/gold/abstracts.json).

  .venv/bin/python scripts/extractor/run_extractor.py --split dev                          # backend/model from .env
  .venv/bin/python scripts/extractor/run_extractor.py --split dev --model gemma4:12b
  .venv/bin/python scripts/extractor/run_extractor.py --split test --backend anthropic     # ablation 2 (needs ANTHROPIC_API_KEY)
  .venv/bin/python scripts/extractor/run_extractor.py --split dev --no-store               # do not write to the database
Writes reports/extract_<model>_<split>_<time>.jsonl (one result per abstract) and, unless --no-store, upserts
evidence.extraction (needs migration 006). Then score it: scripts/extractor/score_extractor.py <that file>.
The test split is meant to be run ONCE per model, after prompt tuning on dev is finished (build guide Phase 3).
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.extract import extractor  # noqa: E402
from switchagent.extract.backends import get_backend  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument('--split', choices=['dev', 'test', 'all'], default='dev')
ap.add_argument('--backend', default=None)
ap.add_argument('--model', default=None)
ap.add_argument('--no-store', action='store_true')
ap.add_argument('--only', default=None, help='comma-separated study ids, e.g. PMID:28502609')
args = ap.parse_args()

abstracts = json.loads((ROOT / 'docs' / 'gold' / 'abstracts.json').read_text(encoding='utf-8'))
gold_file = ROOT / 'docs' / 'gold' / ('gold_v1.jsonl' if (ROOT / 'docs' / 'gold' / 'gold_v1.jsonl').exists() else 'gold_draft.jsonl')
split_of = {json.loads(l)['study_id']: json.loads(l)['split'] for l in gold_file.read_text(encoding='utf-8').splitlines() if l.strip()}
todo = [a for a in abstracts if args.split == 'all' or split_of.get(a['study_id']) == args.split]
if args.only:
    keep = set(args.only.split(','))
    todo = [a for a in todo if a['study_id'] in keep]
backend = get_backend(args.backend, args.model)
safe = re.sub(r'[^A-Za-z0-9.]+', '-', backend.model)
out = ROOT / 'reports' / f"extract_{safe}_{args.split}_{datetime.now():%Y%m%d_%H%M}.jsonl"
out.parent.mkdir(exist_ok=True)
print(f'{len(todo)} abstracts ({args.split}) with {backend.name}:{backend.model}, prompt {extractor.PROMPT_VERSION} -> {out.name}')
t0, store_ok = time.time(), not args.no_store
with out.open('w', encoding='utf-8') as fh:
    for i, a in enumerate(todo, 1):
        r = extractor.extract(a['study_id'], a['title'], a['chunk_text'], backend, log=print)
        r['split'] = split_of.get(a['study_id'])
        fh.write(json.dumps(r, default=str) + '\n')
        st = r['status']
        print(f"  [{i}/{len(todo)}] {a['study_id']:<14} {r['seconds']:>6.1f}s attempts {r['attempts']}  "
              f"reported {sum(v in ('ok', 'retried_ok') for v in st.values())}, not reported {sum(v == 'not_reported' for v in st.values())}, "
              f"failed {sum(v == 'failed_validation' for v in st.values())}{'  ERR ' + r['errors'][0] if r['errors'] else ''}")
        if store_ok:
            try:
                extractor.store(r, a['doc_id'], a['chunk_id'])
            except Exception as e:  # noqa: BLE001
                print(f'  (not stored: {type(e).__name__}: {str(e)[:120]}; apply migrations/006_extraction.sql or use --no-store)')
                store_ok = False
print(f'done in {time.time() - t0:.0f}s -> {out}\nnext: .venv/bin/python scripts/extractor/score_extractor.py {out.relative_to(ROOT)}')
