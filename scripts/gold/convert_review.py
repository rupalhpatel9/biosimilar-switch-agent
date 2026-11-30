"""Turn the author's reviewed gold CSV into gold_v1.jsonl, the gold set the Extractor is scored against.

  .venv/bin/python scripts/gold/convert_review.py      # docs/gold/reviewed_switch_studies.csv -> docs/gold/gold_v1.jsonl

The review used its own decision words (ACCEPT, ACCEPT WITH CLARIFICATION, ACCEPT (NOT REPORTED), CORRECT) and
some corrected values in free text. Values must stay inside schema v1, so:
  - ACCEPT / ACCEPT WITH CLARIFICATION / ACCEPT (NOT REPORTED): the draft value and quote are kept; the
    reviewer's clarification is kept as a note. (Clarification quotes are not used: some carry bracketed comments.)
  - CORRECT: each correction is mapped by hand in RESOLVED below, with the reason. Any CORRECT row not listed
    there stops the script.
Every value is re-checked against the abstract with the same checks the Extractor uses. Nothing is written if any
check fails. Read-only apart from gold_v1.jsonl.
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.extract.schema import FIELDS, NR, NUMERIC, check_field  # noqa: E402

GOLD = ROOT / 'docs' / 'gold'
SRC = GOLD / 'reviewed_switch_studies.csv'

# (study_id, field) -> (value, quote, how the correction was mapped into schema v1)
RESOLVED = {
    ('PMID:32965617', 'design'): (
        'other', 'explorative subgroup analysis in CD and ulcerative colitis (UC) in the NOR-SWITCH trials',
        'Reviewer: exploratory subgroup analysis of an RCT plus its extension -> design "other".'),
    ('PMID:28473425', 'outcome'): (
        'INCONCLUSIVE', 'Adjusted 1-year CT-P13 retention rate was slightly lower than for INX in a historic cohort.',
        'Reviewer: mixed findings -> INCONCLUSIVE. The reviewer\'s quote was not verbatim (it joined two sentences); '
        'the conclusion sentence on lower retention is used.'),
    ('PMID:29368188', 'discontinuation_rate'): (
        NR, None, 'Reviewer: 12.8% is a nocebo-response rate, not a defined discontinuation rate -> not reported.'),
    ('PMID:30411382', 'outcome'): (
        'INCONCLUSIVE', None,
        'Reviewer: mostly uncontrolled evidence and authors call for more data -> INCONCLUSIVE.'),
    ('PMID:31691472', 'funding_source'): (
        NR, None,
        'Reviewer marked CORRECT but the note says to retain "not reported" unless full text confirms funding; the '
        'abstract has no funding statement and the schema is abstract-only -> not reported.'),
    ('PMID:35471721', 'design'): (
        'other', None, 'Reviewer: post hoc subgroup analysis of an RCT, not a separately randomised switch trial -> "other".'),
    ('PMID:28722480', 'design'): (
        'RCT', None,
        'Reviewer: parallel-group randomised trial, not a switching study. The design value stays RCT; "not a '
        'switching study" is already recorded by switch_from/switch_to = not reported.'),
    ('PMID:21095484', 'design'): (
        'RCT', None,
        'Reviewer: parallel-group randomised comparison, not a switching study. Design stays RCT; switch fields '
        'are not reported.'),
    ('PMID:21095484', 'outcome'): (
        'INCONCLUSIVE', None,
        'Reviewer: no significant difference without a formal equivalence/non-inferiority test -> INCONCLUSIVE.'),
}


# Changes the author made after the review, to rows the review had accepted. (study_id, field) -> (value, quote, why)
POST_REVIEW = {
    ('PMID:29368188', 'duration_weeks'): (
        39.1, 'after a median of 4 infusions in 9 months of study',
        'Author 2026-11-19 (Verifier spot check): the results report 9 months of study (9 x 4.345 = 39.1 weeks); '
        '"1-year results" in the aim is not the observed period. Was 52.2.'),
}


def main():
    abstracts = {a['study_id']: a['chunk_text'] for a in json.loads((GOLD / 'abstracts.json').read_text())}
    with SRC.open(newline='', encoding='utf-8-sig') as fh:
        rows = list(csv.DictReader(fh))
    studies, problems, log = {}, [], []
    for r in rows:
        sid, f, d = r['study_id'], r['field'], r['decision'].strip().upper()
        if d.startswith('ACCEPT'):
            v, q, how = r['draft_value'], r['draft_quote'], None
        elif d == 'CORRECT':
            if (sid, f) not in RESOLVED:
                problems.append(f'{sid} {f}: CORRECT row has no mapping in RESOLVED')
                continue
            v, q, how = RESOLVED[(sid, f)]
            if q is None and v != NR:
                q = r['corrected_quote'] or r['draft_quote']
            log.append(f'{sid} {f}: {r["draft_value"]!r} -> {v!r}. {how}')
        else:
            problems.append(f'{sid} {f}: unknown decision {r["decision"]!r}')
            continue
        v = NR if str(v).strip().lower() == NR else str(v).strip()
        if f == 'indications' and v != NR:
            v = [x.strip() for x in v.split(',') if x.strip()]
        q = None if v == NR else (q or None)
        for p in check_field(f, v, q, abstracts[sid]):
            problems.append(f'{sid} {f}: {p}')
        if f in NUMERIC and v != NR:
            v = NUMERIC[f](float(v))
        s = studies.setdefault(sid, {'study_id': sid, 'split': r['split'], 'reviewed_by': 'author (2026-11-18)',
                                     'fields': {}})
        s['fields'][f] = {'value': v, 'quote': q, 'decision': r['decision'].strip(), 'note': r['reviewer_note']}
        if how:
            s['fields'][f]['mapping'] = how
    for (sid, f), (v, q, why) in POST_REVIEW.items():
        if sid in studies:
            for p in check_field(f, v, q, abstracts[sid]):
                problems.append(f'{sid} {f} (post-review change): {p}')
            studies[sid]['fields'][f] = {'value': v, 'quote': q, 'decision': 'CHANGED AFTER REVIEW', 'note': why}
            log.append(f'{sid} {f}: changed after review -> {v!r}. {why}')
    for s in studies.values():
        missing = [f for f in FIELDS if f not in s['fields']]
        if missing:
            problems.append(f"{s['study_id']}: fields missing {missing}")
    if problems:
        print('NOT written. Problems:')
        for p in problems:
            print('  ' + p)
        sys.exit(1)
    out = GOLD / 'gold_v1.jsonl'
    out.write_text('\n'.join(json.dumps(s, ensure_ascii=False) for s in studies.values()) + '\n', encoding='utf-8')
    print(f'{len(studies)} studies, {sum(len(s["fields"]) for s in studies.values())} fields written to {out}')
    print(f'{len(log)} corrections applied:')
    for line in log:
        print('  ' + line)


if __name__ == '__main__':
    main()
