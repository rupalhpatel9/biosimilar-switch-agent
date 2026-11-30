"""Phase 4.3: build the Verifier's claims gold set from the reviewed Extractor gold set and the Extractor's real runs.

  .venv/bin/python scripts/verifier/build_claims_gold.py

Writes (deterministic: same inputs, same output)
  docs/gold/claims_v1.jsonl            one claim per line, with label true/false, category and split
  docs/gold/claims_reviewed.csv        the author's answers (read if present, else claims_review_sample.csv)
  docs/gold/claims_review_sample.csv   the author's spot check: every real Extractor error + one planted claim per
                                       model-judged category. Written once; re-running reads your Y/N answers and
                                       excludes the claims you mark N (label 'excluded').

Three kinds of claim, each on the same dev/test split as its abstract (no test abstract leaks into dev):
  true        every reported field of the reviewed gold set (gold_v1) as a claim         label true
  planted     false versions made by fixed rules (below)                                  label false
  real_error  every wrong or made-up value from the Extractor's real runs (Qwen p1-p4, Haiku p4, Sonnet p4)
                                                                                           label false
              Text-field "mismatches" that are only terser wordings of the gold value (e.g. "RP" for
              "infliximab reference product (RP)") are skipped: they are not errors.

Planted rules (one claim per rule per abstract, where the rule applies)
  number_changed       patients x 2, same quote                         (the code should catch it)
  duration_changed     weeks x 2, same quote                            (code)
  fake_quote           a true value with a quote the abstract does not contain     (code: NOT_FOUND)
  quote_other_study    another abstract's patient-count claim attached to this one (code: NOT_FOUND)
  wrong_product        switch_to replaced by a product code the abstract never names (code)
  outcome_reversed     PASS <-> FAIL with the same quote: the planted negation      (model)
  outcome_overstated   INCONCLUSIVE -> PASS                                         (model)
  wrong_design         e.g. RCT -> observational                                    (model)
  wrong_indication     a disease the abstract never mentions                         (model)
  wrong_group_rate     the other arm's percentage from the same discontinuation quote (model, hard case)
  unsupported_funding  "funded by <company>" on an abstract that names no funder   (model)
"""
import csv
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import indications  # noqa: E402
from switchagent.extract import schema as S  # noqa: E402
from switchagent.verify.claims import field_sentence  # noqa: E402

GOLD = ROOT / 'docs' / 'gold'
_spec = importlib.util.spec_from_file_location('score_extractor', ROOT / 'scripts' / 'extractor' / 'score_extractor.py')
_se = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_se)

RUNS = [  # Extractor runs whose errors become real_error claims (file name pattern -> label)
    ('extract_qwen3.5-9b_dev_*.jsonl', 'qwen'), ('extract_qwen3.5-9b_test_*.jsonl', 'qwen'),
    ('extract_claude-haiku-5-5_*.jsonl', 'haiku'), ('extract_claude-sonnet-5-5_*.jsonl', 'sonnet')]
PRODUCTS = ['SB2', 'CT-P13', 'GP1111', 'MYL-1501D', 'LY2963016', 'SAR342434']
OTHER_DISEASES = ['lipids', 'ra', 't1d']
SPONSORS = ['Pfizer', 'Amgen', 'Novartis']
DESIGN_SWAP = {'RCT': 'observational', 'observational': 'RCT', 'registry': 'RCT', 'extension': 'systematic_review',
               'systematic_review': 'RCT', 'other': 'RCT'}
OUTCOME_FLIP = {'PASS': ('FAIL', 'outcome_reversed'), 'FAIL': ('PASS', 'outcome_reversed'),
                'INCONCLUSIVE': ('PASS', 'outcome_overstated')}
_PCT = re.compile(r'(\d+(?:\.\d+)?)\s*%(?!\s*(?:CI\b|confidence))', re.I)   # not '95% CI'


def claim(study, split, field, value, quote, label, origin, category, note='', sources=None):
    return {'claim_id': '', 'study_id': study, 'split': split, 'field': field, 'value': value, 'quote': quote,
            'text': field_sentence(field, value), 'label': label, 'origin': origin, 'category': category,
            'sources': sources or [], 'note': note}


def main():
    A = {a['study_id']: a for a in json.loads((GOLD / 'abstracts.json').read_text())}
    gold = [json.loads(x) for x in (GOLD / 'gold_v1.jsonl').read_text().splitlines() if x.strip()]
    out = []
    order = [g['study_id'] for g in gold]
    G = {g['study_id']: g for g in gold}
    for i, g in enumerate(gold):
        sid, split, F = g['study_id'], g['split'], g['fields']
        text = A[sid]['chunk_text']
        low = text.lower()
        val = {f: S.parse_value(f, F[f]['value']) for f in S.FIELDS}
        q = {f: F[f]['quote'] for f in S.FIELDS}
        for f in S.FIELDS:                                                   # true claims
            if val[f] != S.NR:
                out.append(claim(sid, split, f, val[f], q[f], 'true', 'gold', 'true'))
        if val['population_size'] != S.NR:
            out.append(claim(sid, split, 'population_size', val['population_size'] * 2, q['population_size'],
                             'false', 'planted', 'number_changed'))
            out.append(claim(sid, split, 'population_size', val['population_size'],
                             q['population_size'] + ' at all sites', 'false', 'planted', 'fake_quote'))
        if val['duration_weeks'] != S.NR:
            out.append(claim(sid, split, 'duration_weeks', round(val['duration_weeks'] * 2, 1), q['duration_weeks'],
                             'false', 'planted', 'duration_changed'))
        other = G[order[(i + 1) % len(order)]]['fields']['population_size']
        if other['value'] != S.NR and not S.quote_in(other['quote'], text):
            out.append(claim(sid, split, 'population_size', S.parse_value('population_size', other['value']),
                             other['quote'], 'false', 'planted', 'quote_other_study', 'quote taken from '
                             + order[(i + 1) % len(order)]))
        if val['switch_to'] != S.NR:
            prod = next(p for p in PRODUCTS if p.lower() not in low)
            out.append(claim(sid, split, 'switch_to', prod, q['switch_to'], 'false', 'planted', 'wrong_product'))
        if val['outcome'] != S.NR:
            new, cat = OUTCOME_FLIP[val['outcome']]
            out.append(claim(sid, split, 'outcome', new, q['outcome'], 'false', 'planted', cat))
        if val['design'] != S.NR:
            out.append(claim(sid, split, 'design', DESIGN_SWAP[val['design']], q['design'], 'false', 'planted',
                             'wrong_design'))
        if val['indications'] != S.NR:
            seen = set(indications.detect(text)) | set(val['indications'])
            d = next(k for k in OTHER_DISEASES if k not in seen)
            out.append(claim(sid, split, 'indications', [d], q['indications'], 'false', 'planted',
                             'wrong_indication'))
        if val['discontinuation_rate'] != S.NR:
            pcts = [float(x) for x in _PCT.findall(q['discontinuation_rate'])]
            others = [x for x in pcts if abs(x - val['discontinuation_rate']) > 0.05
                      and abs(100 - x - val['discontinuation_rate']) > 0.05]
            if others:
                out.append(claim(sid, split, 'discontinuation_rate', others[0], q['discontinuation_rate'], 'false',
                                 'planted', 'wrong_group_rate', 'the other arm\'s figure in the same sentence'))
        if val['funding_source'] == S.NR:
            sp = next(s for s in SPONSORS if s.lower() not in low)
            anchor = next(q[f] for f in ('outcome', 'design', 'drug_family') if val[f] != S.NR)
            out.append(claim(sid, split, 'funding_source', sp, anchor, 'false', 'planted', 'unsupported_funding'))

    seen_err = {}                                                            # real Extractor errors
    for pattern, model in RUNS:
        for path in sorted((ROOT / 'reports').glob(pattern)):
            for line in path.read_text().splitlines():
                r = json.loads(line)
                sid = r['study_id']
                if sid not in G:
                    continue
                for f in S.FIELDS:
                    fv = r['fields'].get(f) or {}
                    p = _se.safe_parse(f, fv.get('value'))
                    gv = _se.safe_parse(f, G[sid]['fields'][f]['value'])
                    if p == S.NR:
                        continue
                    if gv != S.NR and _se.match(f, gv, p):
                        continue
                    if gv != S.NR and f in S.TEXT_FIELDS and set(_se.tokens(p)) <= set(_se.tokens(gv)):
                        continue                                             # terser wording, not an error
                    key = (sid, f, json.dumps(p, sort_keys=True).lower())
                    src = f'{model}:{r.get("prompt_version")}:{"test" if "_test_" in path.name else "dev"}'
                    if key in seen_err:
                        if src not in seen_err[key]['sources']:
                            seen_err[key]['sources'].append(src)
                        continue
                    kind = 'made_up' if gv == S.NR else 'wrong_value'
                    c = claim(sid, G[sid]['split'], f, p, fv.get('quote'), 'false', 'real_error', kind,
                              f'gold: {gv}', [src])
                    seen_err[key] = c
    out += list(seen_err.values())

    counts = {}
    for c in out:
        k = (c['study_id'], c['field'], c['category'])
        counts[k] = counts.get(k, 0) + 1
        c['claim_id'] = f"{c['study_id']}:{c['field']}:{c['category']}:{counts[k]}"
    path = GOLD / 'claims_v1.jsonl'

    # Spot-check sample: every real Extractor error (their labels need human judgement) plus one planted claim from
    # each category the model must judge (planted claims are false by construction). Your answers are kept: the
    # sample file is never overwritten once it exists, and claims you mark N are excluded from scoring.
    rev_path = GOLD / 'claims_review_sample.csv'
    done_path = GOLD / 'claims_reviewed.csv'          # the author's filled-in copy, if saved under this name
    read_path = done_path if done_path.exists() else rev_path
    verdicts = {}
    if read_path.exists():
        with read_path.open(newline='', encoding='utf-8-sig') as fh:
            for row in csv.DictReader(fh):
                verdicts[row['claim_id']] = (row.get('agree_false (Y/N)') or '').strip().upper()[:1]
    excluded = {cid for cid, v in verdicts.items() if v == 'N'}
    for c in out:
        if c['claim_id'] in excluded:
            c['label'], c['note'] = 'excluded', (c['note'] + ' | excluded by the author\'s spot check').strip(' |')
    path.write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in out), encoding='utf-8')
    if not rev_path.exists():
        model_cats = ['outcome_reversed', 'outcome_overstated', 'wrong_design', 'wrong_indication',
                      'wrong_group_rate', 'unsupported_funding']
        sample = [c for c in out if c['origin'] == 'real_error']
        for k in model_cats:
            pool = [c for c in out if c['category'] == k]
            if pool:
                sample.append(pool[len(pool) // 2])
        with rev_path.open('w', newline='', encoding='utf-8') as fh:
            w = csv.writer(fh)
            w.writerow(['claim_id', 'split', 'origin', 'category', 'claim', 'quote', 'note', 'sources', 'url',
                        'agree_false (Y/N)', 'comment'])
            for c in sample:
                w.writerow([c['claim_id'], c['split'], c['origin'], c['category'], c['text'], c['quote'], c['note'],
                            ' '.join(c['sources']), A[c['study_id']]['url'], '', ''])
        print(f'{len(sample)} claims for the spot check written to {rev_path}')
    else:
        print(f'Spot check read from {read_path}: {sum(1 for v in verdicts.values() if v == "Y")} agreed, '
              f'{len(excluded)} excluded, {sum(1 for v in verdicts.values() if v not in ("Y", "N"))} not yet answered')
    tally = {}
    for c in out:
        tally[(c['split'], c['label'], c['category'])] = tally.get((c['split'], c['label'], c['category']), 0) + 1
    print(f'{len(out)} claims written to {path}')
    for (sp, lab, cat), n in sorted(tally.items()):
        print(f'  {sp:<5} {lab:<6} {cat:<22} {n}')


if __name__ == '__main__':
    main()
