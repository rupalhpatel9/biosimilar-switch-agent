"""Score an Extractor run against the gold set (build guide Phase 3: precision/recall on hand-labelled abstracts).

  .venv/bin/python scripts/extractor/score_extractor.py reports/extract_qwen3.5-9b_dev_<time>.jsonl
Gold: docs/gold/gold_v1.jsonl (reviewed) if it exists, else gold_draft.jsonl with an UNREVIEWED warning.
Fields marked "unsure" in the review are left out. Writes reports/score_<run name>.json

Per field and overall (micro):
  precision     correct / fields the model reported           recall  correct / fields the gold set reports
  made-up rate  model reported a value where gold says "not reported", / gold "not reported" fields
  quote validity  reported quotes found word for word in the abstract (re-checked here)
Matching (fixed 2026-11-18, before the first real run):
  design, outcome: exact                  population_size: exact      duration_weeks: within 1 week
  discontinuation_rate: within 0.5 points indications: key-set Jaccard >= 0.5 (key-level P/R also shown)
  free text (drug_family, switch_from, switch_to, primary_endpoint, funding_source): word-overlap F1 >= 0.5
  (lower case, punctuation and common words removed)
TARGETS (pre-registered 2026-11-18, before any real run; judged on the TEST split for the chosen local model):
  micro F1 >= 0.80     quote validity >= 0.95     made-up rate <= 0.05
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.extract import schema as S  # noqa: E402

TARGETS = {'micro_f1': 0.80, 'quote_validity': 0.95, 'made_up_rate': 0.05}
STOP = set('the a an of to and in with for on at by from vs versus during after before or its their was were is are'.split())


def tokens(s):
    return [t for t in re.findall(r'[a-z0-9]+', str(s).lower()) if t not in STOP]


def token_f1(a, b):
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    common = sum(min(ta.count(t), tb.count(t)) for t in set(ta))
    if not common:
        return 0.0
    p, r = common / len(tb), common / len(ta)
    return 2 * p * r / (p + r)


def match(field, g, p):
    if field in S.ENUMS:
        return g == p
    if field == 'population_size':
        return int(g) == int(p)
    if field == 'duration_weeks':
        return abs(float(g) - float(p)) <= 1
    if field == 'discontinuation_rate':
        return abs(float(g) - float(p)) <= 0.5
    if field == 'indications':
        gs, ps = set(g), set(p)
        return len(gs & ps) / len(gs | ps) >= 0.5
    return token_f1(g, p) >= 0.5


def safe_parse(field, v):
    try:
        return S.parse_value(field, v)
    except ValueError:
        return S.NR


def main(run_path):
    run_path = Path(run_path)
    gold_path = ROOT / 'docs' / 'gold' / 'gold_v1.jsonl'
    reviewed = gold_path.exists()
    if not reviewed:
        gold_path = ROOT / 'docs' / 'gold' / 'gold_draft.jsonl'
    gold = {}
    for line in gold_path.read_text(encoding='utf-8').splitlines():
        if line.strip():
            g = json.loads(line)
            gold[g['study_id']] = g
    texts = {a['study_id']: a['chunk_text'] for a in json.loads((ROOT / 'docs' / 'gold' / 'abstracts.json').read_text(encoding='utf-8'))}
    runs = [json.loads(l) for l in run_path.read_text(encoding='utf-8').splitlines() if l.strip()]
    per = {f: dict(tp=0, p_rep=0, g_rep=0, g_nr=0, made_up=0, missed=0, wrong=0, nr_ok=0, q_ok=0, n=0) for f in S.FIELDS}
    ind = dict(tp=0, p=0, g=0)
    mismatches, status_counts, secs, tin, tout, splits = [], {}, [], 0, 0, set()
    for r in runs:
        g = gold.get(r['study_id'])
        if not g:
            continue
        splits.add(g.get('split'))
        secs.append(r['seconds'])
        tin += r.get('input_tokens') or 0
        tout += r.get('output_tokens') or 0
        for f in S.FIELDS:
            gi = g['fields'].get(f) or {}
            if gi.get('status') == 'unsure':
                continue
            st = r['status'][f]
            status_counts[st] = status_counts.get(st, 0) + 1
            gv = safe_parse(f, gi.get('value'))
            pv = safe_parse(f, r['fields'][f]['value'])
            c = per[f]
            c['n'] += 1
            g_rep, p_rep = gv != S.NR, pv != S.NR
            c['g_rep'] += g_rep
            c['p_rep'] += p_rep
            c['g_nr'] += not g_rep
            if p_rep and S.quote_in(r['fields'][f]['quote'] or '', texts[r['study_id']]):
                c['q_ok'] += 1
            if f == 'indications':
                gs, ps = set(gv) if g_rep else set(), set(pv) if p_rep else set()
                ind['tp'] += len(gs & ps)
                ind['p'] += len(ps)
                ind['g'] += len(gs)
            if g_rep and p_rep:
                if match(f, gv, pv):
                    c['tp'] += 1
                else:
                    c['wrong'] += 1
                    mismatches.append((r['study_id'], f, gv, pv, 'wrong value'))
            elif p_rep:
                c['made_up'] += 1
                mismatches.append((r['study_id'], f, gv, pv, 'made up (gold: not reported)'))
            elif g_rep:
                c['missed'] += 1
                mismatches.append((r['study_id'], f, gv, pv, f'missed ({st})'))
            else:
                c['nr_ok'] += 1

    def prf(tp, p, g):
        pr, rc = (tp / p if p else 0.0), (tp / g if g else 0.0)
        return pr, rc, (2 * pr * rc / (pr + rc) if pr + rc else 0.0)

    tot = {k: sum(c[k] for c in per.values()) for k in per['design']}
    P, R, F = prf(tot['tp'], tot['p_rep'], tot['g_rep'])
    qv = tot['q_ok'] / tot['p_rep'] if tot['p_rep'] else 1.0
    mu = tot['made_up'] / tot['g_nr'] if tot['g_nr'] else 0.0
    model = runs[0]['backend'] + ':' + runs[0]['model'] if runs else '?'
    split = '/'.join(sorted(s for s in splits if s))
    print(f"\nExtractor score  {model}  prompt {runs[0]['prompt_version'] if runs else '?'}  split {split}  "
          f"{len(secs)} abstracts  gold: {'REVIEWED gold_v1' if reviewed else 'UNREVIEWED DRAFT (gold_draft.jsonl)'}\n")
    print(f"{'field':<22}{'prec':>7}{'recall':>8}{'F1':>7}{'made-up':>9}{'missed':>8}{'wrong':>7}{'n':>5}")
    for f in S.FIELDS:
        c = per[f]
        p, r_, f1 = prf(c['tp'], c['p_rep'], c['g_rep'])
        print(f"{f:<22}{p:>7.2f}{r_:>8.2f}{f1:>7.2f}{c['made_up']:>9}{c['missed']:>8}{c['wrong']:>7}{c['n']:>5}")
    ip, ir, if1 = prf(ind['tp'], ind['p'], ind['g'])
    print(f"{'(indication keys)':<22}{ip:>7.2f}{ir:>8.2f}{if1:>7.2f}")
    print(f"{'OVERALL (micro)':<22}{P:>7.2f}{R:>8.2f}{F:>7.2f}{tot['made_up']:>9}{tot['missed']:>8}{tot['wrong']:>7}{tot['n']:>5}")
    print(f"\nquote validity {qv:.2f} | made-up rate {mu:.2f} ({tot['made_up']}/{tot['g_nr']}) | "
          f"field status {status_counts} | mean {sum(secs) / max(len(secs), 1):.1f}s per abstract | tokens in/out {tin}/{tout}")
    verdict = {'micro_f1': F >= TARGETS['micro_f1'], 'quote_validity': qv >= TARGETS['quote_validity'],
               'made_up_rate': mu <= TARGETS['made_up_rate']}
    label = 'TARGETS' if split == 'test' else 'targets (informational: verdicts count on the TEST split only)'
    print(f"{label}: " + '  '.join(f"{k} {'PASS' if v else 'MISS'}" for k, v in verdict.items()))
    if mismatches:
        print('\nMismatches (gold -> model):')
        for sid, f, gv, pv, why in mismatches:
            print(f"  {sid:<14} {f:<20} {str(gv)[:45]!s:<46} -> {str(pv)[:45]!s:<46} {why}")
    out = ROOT / 'reports' / f'score_{run_path.stem}.json'
    out.write_text(json.dumps({'run': str(run_path.name), 'model': model, 'split': split, 'gold_reviewed': reviewed,
                               'micro': {'precision': P, 'recall': R, 'f1': F}, 'quote_validity': qv, 'made_up_rate': mu,
                               'targets': TARGETS, 'verdict': verdict, 'per_field': per, 'indication_keys': ind,
                               'status_counts': status_counts, 'mean_seconds': sum(secs) / max(len(secs), 1),
                               'input_tokens': tin, 'output_tokens': tout,
                               'mismatches': [dict(zip(['study_id', 'field', 'gold', 'model', 'why'], m)) for m in mismatches]},
                              indent=2, default=str), encoding='utf-8')
    print(f'\nSaved {out}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
