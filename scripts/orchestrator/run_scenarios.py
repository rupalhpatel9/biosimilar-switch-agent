"""Phase 5.9: run the pre-registered scenario test (docs/scenarios_v1.json) and score it.

  .venv/bin/python scripts/orchestrator/run_scenarios.py              # run every scenario not yet run (each once)
  .venv/bin/python scripts/orchestrator/run_scenarios.py --only S2 S3 # run some of them
  .venv/bin/python scripts/orchestrator/run_scenarios.py --rerun-errors   # only scenarios whose run ended in a
                                                                       # technical error (status 'error'); the old
                                                                       # result is kept beside the new one
  .venv/bin/python scripts/orchestrator/run_scenarios.py --score      # after filling author_review.csv

Each scenario runs once: a scenario with a result file is never run again (pre-registration), except a run that
ended with status 'error' and --rerun-errors. Code checks are applied at once; checks that need judgement go to
reports/scenarios/v1/author_review.csv (fill the verdict column with Y or N, then --score).
Outputs in reports/scenarios/v1/: <id>.json (result, stored trace, checks), <id>.txt (readable trace and answer),
author_review.csv, score.json and score.md. Cost: about $0.05-0.30 per scenario (Sonnet 5.5 + new extractions).
"""
import argparse
import csv
import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.db import load_env  # noqa: E402

load_env()
from switchagent.orchestrator import scenarios as SC  # noqa: E402

SPEC = ROOT / 'docs' / 'scenarios_v1.json'
OUT = ROOT / 'reports' / 'scenarios' / 'v1'
REVIEW = OUT / 'author_review.csv'


def _trace_mod():
    spec = importlib.util.spec_from_file_location('run_agent', ROOT / 'scripts' / 'orchestrator' / 'run_agent.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run_one(sc, store, trace_lines):
    from switchagent.orchestrator.agent import run
    t0 = time.time()
    out = run(sc['question'], indications=sc.get('indications'), store=store)
    row = store.load(out['session_id']) or {}
    row = json.loads(json.dumps(row, default=str))
    checks = SC.run_checks(sc['checks'], out, row)
    res = {'id': sc['id'], 'question': sc['question'], 'indications': sc.get('indications'), 'expect': sc['expect'],
           'ran_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'seconds': round(time.time() - t0, 1),
           'status': out['status'], 'error': out.get('error'), 'answer': out['answer'], 'totals': out['totals'],
           'tried_queries': out['tried_queries'], 'checks': checks,
           'code_passed': all(c['passed'] for c in checks), 'author_checks': sc.get('author_checks', []),
           'session_id': out['session_id'], 'session': row}
    text = '\n'.join([f"{sc['id']}: {sc['question']}" + (f"  [indications {sc.get('indications')}]"
                                                          if sc.get('indications') else ''),
                      f"Expected: {sc['expect']}", f"Session {out['session_id']}", '',
                      *trace_lines(store, out['session_id']), '', f"STATUS: {out['status']}",
                      'CODE CHECKS:', *[f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['check'][0]}: {c['detail']}"
                                        for c in checks],
                      *(['AUTHOR CHECKS (fill author_review.csv):'] + [f'  - {a}' for a in res['author_checks']]
                        if res['author_checks'] else []), '', 'ANSWER', '------', out['answer'] or ''])
    return res, text


def update_review(results):
    rows = {}
    if REVIEW.exists():
        with REVIEW.open(newline='', encoding='utf-8') as fh:
            for r in csv.DictReader(fh):
                rows[(r['scenario'], r['check'])] = r
    for res in results:
        for a in res['author_checks']:
            key = (res['id'], a)
            if key not in rows:
                rows[key] = {'scenario': res['id'], 'check': a, 'answer_file': f"{res['id']}.txt", 'verdict': '',
                             'note': ''}
    with REVIEW.open('w', newline='', encoding='utf-8') as fh:
        w = csv.DictWriter(fh, fieldnames=['scenario', 'check', 'answer_file', 'verdict', 'note'])
        w.writeheader()
        for k in sorted(rows):
            w.writerow(rows[k])


def score(spec):
    review = {}
    if REVIEW.exists():
        with REVIEW.open(newline='', encoding='utf-8') as fh:
            for r in csv.DictReader(fh):
                review.setdefault(r['scenario'], []).append(r)
    results, lines = {}, ['| Scenario | Status | Code checks | Author checks | Result |', '|---|---|---|---|---|']
    for sc in spec['scenarios']:
        f = OUT / f"{sc['id']}.json"
        if not f.exists():
            results[sc['id']] = {'passed': False, 'state': 'not run'}
            lines.append(f"| {sc['id']} | not run | | | not run |")
            continue
        r = json.loads(f.read_text())
        auth = review.get(sc['id'], [])
        verdicts = [a['verdict'].strip().upper()[:1] for a in auth]
        pending = len(verdicts) < len(r['author_checks']) or any(v not in ('Y', 'N') for v in verdicts)
        author_ok = all(v == 'Y' for v in verdicts) and not pending
        passed = r['code_passed'] and author_ok
        state = 'pending author review' if (pending and r['author_checks']) else ('PASS' if passed else 'FAIL')
        results[sc['id']] = {'passed': passed and not pending, 'state': state, 'status': r['status'],
                             'failed_checks': [c['check'][0] + ': ' + c['detail'] for c in r['checks'] if not c['passed']],
                             'author': [{'check': a['check'], 'verdict': a['verdict'], 'note': a['note']} for a in auth],
                             'cost_usd': r['totals'].get('cost_usd'), 'seconds': r['totals'].get('seconds')}
        nc = sum(c['passed'] for c in r['checks'])
        lines.append(f"| {sc['id']} | {r['status']} | {nc}/{len(r['checks'])} | "
                     f"{'-' if not r['author_checks'] else ('pending' if pending else ''.join(verdicts))} | {state} |")
    v = SC.verdict(results)
    pending = [s for s, r in results.items() if r['state'] in ('pending author review', 'not run')]
    st = lambda s: results.get(s, {}).get('state', 'not run')  # noqa: E731
    lines += ['', f"Passed {v['passed']} of {v['of']} · S2 recovery: {st('S2')} · S3: {st('S3')} · S7: {st('S7')} · "
                  f"**Phase 5 done (pre-registered rule): "
                  f"{'YES' if v['phase5_done'] else ('not decided yet: ' + ', '.join(pending) if pending else 'NO')}**",
              '', 'Rule: ' + spec['rule']]
    for sid, r in results.items():
        for fc in r.get('failed_checks') or []:
            lines.append(f'- {sid} failed: {fc}')
    (OUT / 'score.json').write_text(json.dumps({'results': results, 'verdict': v}, indent=1, default=str))
    (OUT / 'score.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', nargs='*')
    ap.add_argument('--rerun-errors', action='store_true')
    ap.add_argument('--score', action='store_true')
    a = ap.parse_args()
    spec = json.loads(SPEC.read_text())
    OUT.mkdir(parents=True, exist_ok=True)
    if a.score:
        return score(spec)
    from switchagent.orchestrator.session import get_store
    store, tr = get_store(), _trace_mod().trace
    done = []
    for sc in spec['scenarios']:
        if a.only and sc['id'] not in a.only:
            continue
        f = OUT / f"{sc['id']}.json"
        if f.exists():
            old = json.loads(f.read_text())
            if not (a.rerun_errors and old['status'] == 'error'):
                print(f"{sc['id']}: already run ({old['status']}); results stand")
                done.append(old)
                continue
            f.rename(OUT / f"{sc['id']}_error_{old['ran_at'].replace(':', '')}.json")
        elif a.rerun_errors:
            continue
        print(f"{sc['id']}: running ...", flush=True)
        res, text = run_one(sc, store, tr)
        f.write_text(json.dumps(res, indent=1, default=str))
        (OUT / f"{sc['id']}.txt").write_text(text, encoding='utf-8')
        print(f"{sc['id']}: {res['status']} · code checks {'PASS' if res['code_passed'] else 'FAIL'} · "
              f"${res['totals'].get('cost_usd', 0):.3f} · {res['totals'].get('seconds')} s")
        for c in res['checks']:
            print(f"   [{'PASS' if c['passed'] else 'FAIL'}] {c['check'][0]}: {c['detail']}")
        done.append(res)
    update_review(done)
    print(f'\nTraces and answers: {OUT}\nAuthor checks to fill: {REVIEW} (Y or N), then run with --score')
    score(spec)


if __name__ == '__main__':
    main()
