"""Phase 3.8 check: search -> extract -> store -> reuse, on 3 infliximab questions, each asked twice.

  .venv/bin/python scripts/extractor/check_pipeline.py

Pass when, for every question: the first pass returns up to 5 study abstracts with fields and verifier grades, and
the second pass extracts and verifies nothing new (everything from storage, cost $0). New extractions call the Extractor model set in .env
(Claude Sonnet 5.5 by default) - expect up to about $0.40 the first time, $0 on later runs.
Writes reports/check_pipeline_<date>.txt.
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db  # noqa: E402

db.load_env()
from switchagent.extract.pipeline import extract_for_question  # noqa: E402

QUESTIONS = [
    'Is it safe to switch stable patients from Remicade to a biosimilar infliximab?',
    'Long-term outcomes after switching from reference infliximab to CT-P13 in inflammatory bowel disease',
    'Switching from Remicade to SB2 in rheumatoid arthritis',
]
out, ok_all = [], True


def p(line=''):
    print(line)
    out.append(line)


for q in QUESTIONS:
    p(f'\n== {q}')
    for run in (1, 2):
        r = extract_for_question(q)
        if r['status'] != 'OK':
            p(f'  run {run}: status {r["status"]}: {r.get("message")}')
            ok_all = False
            break
        t = r['totals']
        p(f"  run {run}: {t['studies']} studies · {t['reused']} stored · {t['new']} new · {t['over_limit']} over limit · "
          f"{t['seconds']} s · tokens {t['input_tokens']}/{t['output_tokens']} · est ${t['est_cost_usd']:.3f} · {r['model']}")
        v = r.get('verification') or {}
        p(f"     verifier: " + (f"{v.get('verified')} new · {v.get('reused')} stored · {v.get('model')} {v.get('prompt_version')} · "
                               f"est ${v.get('est_cost_usd', 0):.3f}" if v.get('ran') else v.get('note', 'not run')))
        for s in r['studies']:
            st = s['field_status'] or {}
            rep = sum(1 for v in st.values() if v in ('ok', 'retried_ok'))
            bad = sum(1 for v in st.values() if v == 'failed_validation')
            vs = s.get('verification') or {}
            tally = {}
            for x in vs.values():
                tally[x['status']] = tally.get(x['status'], 0) + 1
            p(f"     #{s['rank']:<2} {s['study_id']:<14} {s['origin']:<10} {rep:>2} fields reported, {bad} failed  "
              f"{(s['title'] or '')[:60]}")
            if vs:
                p('         verified: ' + ', '.join(f'{k} {n}' for k, n in sorted(tally.items())))
        if r['skipped']:
            p('     ranked but not extracted: ' + ', '.join(f"{x['source']} {x['external_id']}" for x in r['skipped']))
        if not r['studies']:
            ok_all = False
        if run == 2 and (t.get('verify_new') or t.get('verify_est_cost_usd')):
            p('  FAIL: the second run verified again instead of reusing storage')
            ok_all = False
        if run == 2 and (t['new'] or t['est_cost_usd']):
            p('  FAIL: the second run extracted again instead of reusing storage')
            ok_all = False

p(f"\n{'PIPELINE CHECK PASSED' if ok_all else 'PIPELINE CHECK DID NOT PASS (see above)'}")
rep = ROOT / 'reports' / f'check_pipeline_{date.today()}.txt'
rep.write_text('\n'.join(out) + '\n', encoding='utf-8')
print('Saved', rep)
