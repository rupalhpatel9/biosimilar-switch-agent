"""Phase 4.5: run the Verifier (code checks + Haiku) on the claims gold set and score it.

  .venv/bin/python scripts/verifier/run_verifier.py --split dev           # prompt work allowed on dev only
  .venv/bin/python scripts/verifier/run_verifier.py --split test          # once, after dev is settled
  options: --model claude-haiku-5-5 (default from .env VERIFIER_MODEL)  --backend anthropic  --only PMID:28502609
  .venv/bin/python scripts/verifier/run_verifier.py --rescore reports/verify_<...>.jsonl

Reads docs/gold/claims_v1.jsonl and the abstracts in docs/gold/abstracts.json (no database needed).
Writes reports/verify_<model>_<split>_<time>.jsonl (one line per claim: gold label + result) and
reports/score_verify_<...>.json, and prints the score against the pre-registered targets.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.verify.claims import Claim, Source  # noqa: E402
from switchagent.verify.judge import PROMPT_VERSION, get_verifier_backend, verify  # noqa: E402
from switchagent.verify.score import report, score  # noqa: E402

GOLD = ROOT / 'docs' / 'gold'
KEEP = ('claim_id', 'study_id', 'split', 'field', 'label', 'origin', 'category', 'sources', 'note')


def save_score(run_path: Path, rows, stats, split):
    m = score(rows, stats, split)
    head = f'Verifier score  {stats.get("model")}  prompt {stats.get("prompt_version")}  split {split}  ' \
           f'{len(rows)} claims  ({run_path.name})'
    print(report(m, head))
    out = run_path.with_name('score_' + run_path.stem + '.json')
    out.write_text(json.dumps(dict(m, run=run_path.name, model=stats.get('model'), split=split,
                                   prompt_version=stats.get('prompt_version')), indent=2, default=str))
    print('Saved', out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--split', choices=['dev', 'test', 'all'], default='dev')
    ap.add_argument('--backend', default=None)
    ap.add_argument('--model', default=None)
    ap.add_argument('--only', default=None)
    ap.add_argument('--rescore', default=None)
    a = ap.parse_args()
    if a.rescore:
        p = Path(a.rescore)
        lines = [json.loads(x) for x in p.read_text().splitlines() if x.strip()]
        stats = lines[0].get('_stats', {}) if lines and '_stats' in lines[0] else {}
        rows = [x for x in lines if '_stats' not in x]
        return save_score(p, rows, stats, rows[0]['split'] if rows else None)

    A = {x['study_id']: x for x in json.loads((GOLD / 'abstracts.json').read_text())}
    gold = [json.loads(x) for x in (GOLD / 'claims_v1.jsonl').read_text().splitlines() if x.strip()]
    gold = [g for g in gold if (a.split == 'all' or g['split'] == a.split) and g['label'] != 'excluded']
    if a.only:
        gold = [g for g in gold if g['study_id'] in a.only.split(',')]
    backend = get_verifier_backend(a.backend, a.model)
    stats, rows = {}, []
    by_study = {}
    for g in gold:
        by_study.setdefault(g['study_id'], []).append(g)
    for i, (sid, gs) in enumerate(by_study.items(), 1):
        ab = A[sid]
        src = Source(doc_id=ab['doc_id'], chunk_id=ab['chunk_id'], study_id=sid, url=ab['url'],
                     families=ab.get('families') or [])
        claims = [Claim(claim_id=g['claim_id'], type='study_field', text=g['text'], field=g['field'], value=g['value'],
                        quote=g['quote'], source=src) for g in gs]
        res = verify(claims, ab['chunk_text'], ab.get('title') or '', backend=backend, stats=stats)
        for g, r in zip(gs, res):
            rows.append(dict({k: g[k] for k in KEEP}, **{k: r[k] for k in ('status', 'stage', 'reason', 'flags',
                                                                             'deciding_words', 'text', 'value',
                                                                             'quote')}))
        print(f'  [{i}/{len(by_study)}] {sid}: {len(gs)} claims, {sum(1 for r in res if r["stage"] == "model")} '
              f'to the model, calls so far {stats.get("calls")}')
    stamp = datetime.now().strftime('%Y%m%d_%H%M')
    run = ROOT / 'reports' / f'verify_{backend.model}_{a.split}_{stamp}.jsonl'
    stats['prompt_version'] = PROMPT_VERSION
    with run.open('w', encoding='utf-8') as fh:
        fh.write(json.dumps({'_stats': stats}, default=str) + '\n')
        for r in rows:
            fh.write(json.dumps(r, default=str, ensure_ascii=False) + '\n')
    print('Saved', run)
    save_score(run, rows, stats, a.split)


if __name__ == '__main__':
    main()
