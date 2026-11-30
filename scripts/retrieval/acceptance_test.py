"""Phase 2 acceptance test for the evidence search (build guide section 11, Phase 2).

Columns (every mode returns one result per document; the drug-family filter is OFF on purpose, see below):
  keyword   Postgres full-text
  semantic  MedCPT query/article encoders (the active embedding model since 2026-11-18)
  hybrid    both, merged by reciprocal rank
  rerank    hybrid top 50 -> MedCPT cross-encoder -> top 5
  rerank_d  rerank + study-design weight (randomized trials / systematic reviews win near-ties)
  rerank_di rerank_d + soft indication boost (documents about the question's disease win near-ties). THE PIPELINE
            from 2026-11-18 if it does not lose on A/B/C.
  rr_pb     rerank with the old PubMedBERT first stage, kept for the report's comparison

Metrics
  A. Target study in top 5, on the 5 targeted questions (pass mark). Targets: NOR-SWITCH (PMID 28502609) for
     Q1 Q2 Q3 Q10; its open-label extension (PMID 30762274) for Q5, which asks about LONG-TERM outcomes
     (retargeted 2026-11-18, approved: the 52-week trial is not a long-term study).
  H. Held-out questions: 4 questions written 2026-11-18 before any run of the design weight, never used for tuning.
     Reported, not a pass mark: they show whether the design weight generalizes or just fits the 5 targets.
  B. Wrong drug in top 5: title and opening never name infliximab, its products, or the biosimilar antibody /
     anti-TNF class. Mixed (title also names another molecule) and Class (class-level, infliximab not named; added
     2026-11-17 after review of PMID 30551802) are reported, not failed.
  C. Known-study recall: known switching studies in the corpus found in any question's top 10.
  I. Indication match: 4 questions naming one disease (written 2026-11-18). Counts top-5 results tagged ONLY with
     unrelated indications (e.g. a Crohn's-only study for an RA question). Untagged and multi-disease documents
     never count. Reported, not a pass mark.
  I2. Selected indication: the same count for 4 questions that name NO disease, with the indication picked in the UI
     field instead (question_indications). Only rerank_di uses the selection; other columns show the unboosted ranking.
  F. Family isolation: questions about the other drug families now in the store (insulin lispro, insulin glargine,
     atorvastatin). Off-family results in the top 5 are counted. Reported, not a pass mark (new data, 2026-11-18).

The filter is off because it hides wrong-drug results; this test shows what the ranking itself does. The production
pipeline also filters by the drug named in the question (switchagent/scope.py).

PASS MARKS (fixed 2026-11-17 before the first reranked run; unchanged), applied to rerank_d and rerank:
  A >= 4/5 targeted questions, B = 0 wrong-drug results, C = 100% of known studies in the corpus.

  .venv/bin/python scripts/retrieval/acceptance_test.py          # table + reports/acceptance_<date>_v5.json
  .venv/bin/python scripts/retrieval/acceptance_test.py --family infliximab
"""
import argparse
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db, indications, search  # noqa: E402

MC, PB = 'medcpt_768', 'pubmedbert_768'
MODES = ('keyword', 'semantic', 'hybrid', 'rerank', 'rerank_d', 'rerank_di', 'rr_pb')
MODE_ARGS = {'keyword': {'mode': 'keyword'}, 'semantic': {'mode': 'semantic', 'tag': MC},
             'hybrid': {'mode': 'hybrid', 'tag': MC}, 'rerank': {'mode': 'rerank', 'tag': MC},
             'rerank_d': {'mode': 'rerank', 'tag': MC, 'design_weight': True},
             'rerank_di': {'mode': 'rerank', 'tag': MC, 'design_weight': True, 'indication_weight': True},
             'rr_pb': {'mode': 'rerank', 'tag': PB}}
VERDICT_MODES = ('rerank_di', 'rerank_d', 'rerank')
TOP_N, RECALL_K = 5, 10
PASS = {'A': 4, 'B': 0, 'C': 1.0}
NOR, NOR_EXT = 'PMID:28502609', 'PMID:30762274'

QUESTIONS = [
    'Is it safe to switch stable patients from Remicade to a biosimilar infliximab?',
    'Randomized trial of switching from originator infliximab to CT-P13',
    'Does a non-medical switch to biosimilar infliximab cause disease worsening?',
    'Do anti-drug antibodies increase after switching to an infliximab biosimilar?',
    'Long-term outcomes after switching from reference infliximab to biosimilar in inflammatory bowel disease',
    'Switching infliximab to CT-P13 in rheumatoid arthritis and ankylosing spondylitis extension studies',
    'Outcomes when patients transition from Remicade to Inflectra',
    'Switching from Remicade to SB2 (Renflexis) in rheumatoid arthritis',
    'Nationwide mandatory switch to biosimilar infliximab registry retention',
    'Non-inferiority of switching to biosimilar infliximab across Crohn disease, ulcerative colitis, spondyloarthritis and psoriasis',
]
TARGETS = {0: {NOR}, 1: {NOR}, 2: {NOR}, 4: {NOR_EXT}, 9: {NOR}}      # question index -> acceptable target documents

# Held-out (written 2026-11-18 before the design-weight run; not used for tuning).
HELD_OUT = [
    ('Can patients stable on Remicade be moved to CT-P13 without losing disease control?', {NOR}),
    ('Double-blind randomized switching study of an infliximab biosimilar in Crohn disease and ulcerative colitis',
     {NOR, 'PMID:32965617'}),
    ('Switching from reference infliximab to CT-P13 in ankylosing spondylitis', {'PMID:27117698', 'NCT:NCT01571206'}),
    ('Immunogenicity after transition from Remicade to SB2 in rheumatoid arthritis', {'PMID:29042358', 'NCT:NCT01936181'}),
]

KNOWN_STUDIES = {
    'NOR-SWITCH (Lancet 2017)':                {NOR, 'NCT:NCT02148640'},
    'NOR-SWITCH extension (JIM 2019)':         {NOR_EXT},
    'NOR-SWITCH IBD analyses (BioDrugs 2020)': {'PMID:32965617'},
    'PLANETAS extension (ARD 2017)':           {'PMID:27117698', 'NCT:NCT01571206'},
    'PLANETRA extension (ARD 2017)':           {'PMID:27130908', 'NCT:NCT01571219'},
    'DANBIO nationwide switch (ARD 2017)':     {'PMID:28473425'},
    'SB2 transition study (ARD 2018)':         {'PMID:29042358', 'NCT:NCT01936181'},
}

# Indication match (written 2026-11-18 with the indication filter, before its first run).
INDICATION_QUESTIONS = [
    'Switching to biosimilar infliximab in rheumatoid arthritis patients',
    'Crohn disease patients switched from Remicade to CT-P13',
    'Ulcerative colitis outcomes after switching to an infliximab biosimilar',
    'Ankylosing spondylitis patients switched from originator infliximab',
]

# Selected indication (UI field) on questions that name no disease (written 2026-11-18, before the first run).
SELECTED_INDICATION_QUESTIONS = [
    ('Outcomes after switching from Remicade to CT-P13', 'ra'),
    ('Outcomes after switching from Remicade to CT-P13', 'cd'),
    ('Outcomes after switching from Remicade to CT-P13', 'uc'),
    ('Outcomes after switching from Remicade to CT-P13', 'axspa'),
]

# Family isolation: (question, family key in evidence.document_family, names that make a result on-family)
FAMILY_QUESTIONS = [
    ('Is there a switch for Humalog?', 'insulin lispro', ['insulin lispro', 'lispro', 'humalog', 'admelog', 'sar342434']),
    ('Switching patients from Lantus to an interchangeable insulin glargine biosimilar', 'insulin glargine',
     ['insulin glargine', 'glargine', 'lantus', 'semglee', 'basaglar', 'rezvoglar', 'toujeo']),
    ('Outcomes after substituting generic atorvastatin for Lipitor', 'atorvastatin', ['atorvastatin', 'lipitor']),
]

INFLIXIMAB_NAMES = ['infliximab', 'remicade', 'inflectra', 'renflexis', 'avsola', 'ixifi', 'zymfentra', 'remsima',
                    'flixabi', 'zessly', 'ct-p13', 'ct p13', 'sb2', 'gp1111', 'pf-06438179', 'abp 710', 'abp710', 'ifx']
OTHER_MOLECULES = ['adalimumab', 'etanercept', 'golimumab', 'certolizumab', 'vedolizumab', 'ustekinumab',
                   'risankizumab', 'tocilizumab', 'rituximab', 'trastuzumab', 'methotrexate', 'azathioprine',
                   'tofacitinib', 'upadacitinib', 'insulin', 'lispro', 'glargine', 'atorvastatin', 'statin']


def _rx(names):
    return re.compile(r'(?<![a-z0-9])(' + '|'.join(re.escape(n) for n in names) + r')(?![a-z0-9])')


_INF, _OTHER = _rx(INFLIXIMAB_NAMES), _rx(OTHER_MOLECULES)
_BIOSIM = re.compile(r'biosimilar')
_CLASS = re.compile(r'monoclonal antibod|anti-tnf|anti-tumou?r necrosis factor|tnf[- ]?(alpha|α)? ?inhibitor|tnf[- ]?blocker|biologic')
OPENING_CHARS = 400


def key(row) -> str:
    prefix = {'pubmed': 'PMID', 'clinicaltrials': 'NCT', 'label': 'LABEL'}.get(row['source'], row['source'].upper())
    return f"{prefix}:{row['external_id']}"


def drug_check(row) -> str:
    """'ok' | 'class' (biosimilar antibody / anti-TNF class, infliximab not named) | 'wrong' | 'mixed'."""
    title = (row.get('title') or '').lower()
    opening = (row.get('text') or '')[:OPENING_CHARS].lower()
    if not _INF.search(title) and not _INF.search(opening):
        head = title + ' ' + opening
        if _BIOSIM.search(head) and _CLASS.search(head) and not _OTHER.search(title):
            return 'class'
        return 'wrong'
    if _OTHER.search(title):
        return 'mixed'
    return 'ok'


def on_family(row, names) -> bool:
    blob = ((row.get('title') or '') + ' ' + (row.get('text') or '')[:OPENING_CHARS]).lower()
    return bool(_rx(names).search(blob))


def doc_indications(doc_ids) -> dict:
    if not doc_ids or not search._has_indications():
        return {}
    rows = db.query('SELECT doc_id, array_agg(indication) AS t FROM evidence.document_indication '
                    'WHERE doc_id = ANY(%s) GROUP BY doc_id', (list(doc_ids),))
    return {r['doc_id']: r['t'] for r in rows}


def run_q(q, family, mode, per_doc):
    return search.search(q, family=family, k=RECALL_K, per_doc=per_doc, **MODE_ARGS[mode])


def doc_ranks(rows):
    out = {}
    for r in rows:
        out.setdefault(key(r), r['rank'])
    return out


def active_modes():
    tags = {r['tag'] for r in db.query('SELECT tag FROM evidence.embedding_model')}
    keep = tuple(m for m in MODES if MODE_ARGS[m].get('tag') is None or MODE_ARGS[m]['tag'] in tags)
    for m in MODES:
        if m not in keep:
            print(f"(skipping {m}: no {MODE_ARGS[m]['tag']} table)")
    return keep


def run(family=None, per_doc=True) -> dict:
    modes = active_modes()
    present = {key(r) for r in db.query('SELECT source, external_id FROM evidence.document')}
    findable = [n for n, ids in KNOWN_STUDIES.items() if ids & present]
    fam_present = {r['family_key'] for r in db.query('SELECT DISTINCT family_key FROM evidence.document_family')}
    fam_qs = [fq for fq in FAMILY_QUESTIONS if fq[1] in fam_present]
    per_mode = {}
    for mode in modes:
        t0 = time.time()
        per_q, found = [], set()
        c = {'wrong': 0, 'mixed': 0, 'class': 0, 'label': 0, 'top': 0}
        for qi, q in enumerate(QUESTIONS):
            rows = run_q(q, family, mode, per_doc)
            dr = doc_ranks(rows)
            top = rows[:TOP_N]
            checks = [(r, drug_check(r)) for r in top]
            for k in ('wrong', 'mixed', 'class'):
                c[k] += sum(ch == k for _, ch in checks)
            c['label'] += sum(r['source'] == 'label' for r in top)
            c['top'] += len(top)
            hits = [n for n, ids in KNOWN_STUDIES.items() if ids & set(dr)]
            found.update(hits)
            tgt = TARGETS.get(qi)
            t_rank = min((dr[t] for t in (tgt or ()) if t in dr), default=None)
            per_q.append({
                'question': q, 'targets': sorted(tgt) if tgt else None, 'target_rank': t_rank,
                'nor_switch_rank': dr.get(NOR), 'known_studies_top10': hits,
                'flagged_top5': [{'rank': r['rank'], 'id': key(r), 'check': ch, 'title': (r['title'] or '')[:140]}
                                 for r, ch in checks if ch != 'ok'],
                'top5': [{'rank': r['rank'], 'id': key(r), 'section': r['section'], 'check': ch,
                          'design': r.get('design'), 'sem_rank': r.get('sem_rank'), 'kw_rank': r.get('kw_rank'),
                          'pre_rank': r.get('pre_rank'), 'rerank_score': r.get('rerank_score'),
                          'final_score': r.get('final_score'), 'title': (r['title'] or '')[:140]}
                         for r, ch in checks]})
        held = []
        for q, tgt in HELD_OUT:
            dr = doc_ranks(run_q(q, family, mode, per_doc))
            held.append({'question': q, 'targets': sorted(tgt),
                         'target_rank': min((dr[t] for t in tgt if t in dr), default=None)})
        ind_q, ind_off, ind_top = [], 0, 0
        for q in INDICATION_QUESTIONS:
            q_inds = indications.detect(q)
            top = run_q(q, family, mode, per_doc)[:TOP_N]
            tags = doc_indications([r['doc_id'] for r in top])
            off = [{'rank': r['rank'], 'id': key(r), 'tags': tags.get(r['doc_id'], []), 'title': (r['title'] or '')[:110]}
                   for r in top if tags.get(r['doc_id']) and not indications.matches(q_inds, tags.get(r['doc_id']))]
            ind_off += len(off)
            ind_top += len(top)
            ind_q.append({'question': q, 'indications': q_inds, 'off_indication': off})
        sel_q, sel_off, sel_top = [], 0, 0
        for q, ind in SELECTED_INDICATION_QUESTIONS:
            extra = {'question_indications': [ind]} if mode == 'rerank_di' else {}
            top = search.search(q, family=family, k=RECALL_K, per_doc=per_doc, **MODE_ARGS[mode], **extra)[:TOP_N]
            tags = doc_indications([r['doc_id'] for r in top])
            off = [{'rank': r['rank'], 'id': key(r), 'tags': tags.get(r['doc_id'], []), 'title': (r['title'] or '')[:110]}
                   for r in top if tags.get(r['doc_id']) and not indications.matches([ind], tags.get(r['doc_id']))]
            sel_off += len(off)
            sel_top += len(top)
            sel_q.append({'question': q, 'selected': ind, 'off_indication': off})
        fam = []
        for q, fkey, names in fam_qs:
            top = run_q(q, family, mode, per_doc)[:TOP_N]
            off = [{'rank': r['rank'], 'id': key(r), 'title': (r['title'] or '')[:120]} for r in top if not on_family(r, names)]
            fam.append({'question': q, 'family': fkey, 'results': len(top), 'off_family': off})
        t_ranks = [x['target_rank'] for x in per_q if x['targets']]
        per_mode[mode] = {
            'target_top5': sum(1 for r in t_ranks if r and r <= TOP_N), 'targeted': len(t_ranks),
            'target_mean_rank': round(sum(r or RECALL_K + 1 for r in t_ranks) / len(t_ranks), 1),
            'heldout_top5': sum(1 for h in held if h['target_rank'] and h['target_rank'] <= TOP_N), 'heldout': len(held),
            'wrong_drug_top5': c['wrong'], 'mixed_drug_top5': c['mixed'], 'class_top5': c['class'],
            'label_top5': c['label'], 'top5_results': c['top'],
            'known_recall': round(len(found & set(findable)) / len(findable), 3) if findable else None,
            'known_found': sorted(found), 'known_missed': sorted(set(findable) - found),
            'family_off_top5': sum(len(f['off_family']) for f in fam), 'family_top5': sum(f['results'] for f in fam),
            'indication_off_top5': ind_off, 'indication_top5': ind_top, 'indication_questions': ind_q,
            'selected_off_top5': sel_off, 'selected_top5': sel_top, 'selected_indication_questions': sel_q,
            'seconds': round(time.time() - t0, 1), 'questions': per_q, 'held_out': held, 'family_questions': fam,
        }
    verdicts = {}
    for vm in [m for m in VERDICT_MODES if m in per_mode]:
        r = per_mode[vm]
        verdicts[vm] = {'A': r['target_top5'] >= PASS['A'], 'B': r['wrong_drug_top5'] <= PASS['B'],
                        'C': (r['known_recall'] or 0) >= PASS['C']}
    return {'run_date': date.today().isoformat(), 'family_filter': family, 'one_per_document': per_doc,
            'modes_run': modes, 'pass_marks': PASS, 'verdicts': verdicts,
            'passed': all(verdicts.get('rerank_di', {'x': False}).values()),
            'known_not_in_corpus': sorted(n for n in KNOWN_STUDIES if n not in findable),
            'family_questions_skipped': [fq[0] for fq in FAMILY_QUESTIONS if fq not in fam_qs], 'modes': per_mode}


def print_report(rep: dict) -> None:
    m, modes = rep['modes'], rep['modes_run']
    print(f"\nAcceptance test  {rep['run_date']}  |  {len(QUESTIONS)} questions + {len(HELD_OUT)} held-out + "
          f"{len(FAMILY_QUESTIONS) - len(rep['family_questions_skipped'])} family  |  family filter: {rep['family_filter'] or 'OFF'}\n")
    w = 11
    row = lambda label, f: print(f'{label:38}' + ''.join(f'{f(x):>{w}}' for x in modes))  # noqa: E731
    print(f"{'':38}" + ''.join(f'{x:>{w}}' for x in modes))
    row('A. Target in top 5 (targeted)', lambda x: f"{m[x]['target_top5']}/{m[x]['targeted']}")
    row('   mean target rank', lambda x: str(m[x]['target_mean_rank']))
    row('H. Held-out target in top 5', lambda x: f"{m[x]['heldout_top5']}/{m[x]['heldout']}")
    row('B. Wrong drug in top 5', lambda x: f"{m[x]['wrong_drug_top5']}/{m[x]['top5_results']}")
    row('   Mixed (not failed)', lambda x: f"{m[x]['mixed_drug_top5']}/{m[x]['top5_results']}")
    row('   Class-level (not failed)', lambda x: f"{m[x]['class_top5']}/{m[x]['top5_results']}")
    row('C. Known-study recall (top 10)', lambda x: f"{m[x]['known_recall'] * 100:.0f}%" if m[x]['known_recall'] is not None else 'n/a')
    row('I. Other-indication-only in top 5', lambda x: f"{m[x]['indication_off_top5']}/{m[x]['indication_top5']}")
    row('I2. Selected ind.: other-only in top 5', lambda x: f"{m[x]['selected_off_top5']}/{m[x]['selected_top5']}")
    row('F. Off-family in top 5', lambda x: f"{m[x]['family_off_top5']}/{m[x]['family_top5']}")
    row('   Label sections in top 5', lambda x: f"{m[x]['label_top5']}/{m[x]['top5_results']}")
    row('   time (s)', lambda x: str(m[x]['seconds']))
    for name, v in rep['verdicts'].items():
        ok = all(v.values())
        print(f"\n{name} vs pass marks: A {'PASS' if v['A'] else 'FAIL'} (need >= {rep['pass_marks']['A']}/5)  "
              f"B {'PASS' if v['B'] else 'FAIL'} (need 0)  C {'PASS' if v['C'] else 'FAIL'} (need 100%)  =>  "
              f"{'PHASE 2 SEARCH ACCEPTED' if ok else 'NOT YET'}")
    if rep['known_not_in_corpus']:
        print('\nKnown studies NOT in the corpus:', ', '.join(rep['known_not_in_corpus']))
    if rep['family_questions_skipped']:
        print('Family questions skipped (family not in the store yet):', ', '.join(rep['family_questions_skipped']))
    print('\nTarget rank per question (None = not in top 10; only targeted questions):')
    for i, q in enumerate(QUESTIONS):
        if i in TARGETS:
            print(f"  Q{i + 1:<3}" + ' '.join(f"{x}={str(m[x]['questions'][i]['target_rank']):<4}" for x in modes) + f"  {q[:55]}")
    for i, (q, _) in enumerate(HELD_OUT):
        print(f"  H{i + 1:<3}" + ' '.join(f"{x}={str(m[x]['held_out'][i]['target_rank']):<4}" for x in modes) + f"  {q[:55]}")
    for vm in [x for x in VERDICT_MODES if x in m]:
        fl = [(i, f) for i, qq in enumerate(m[vm]['questions']) for f in qq['flagged_top5']]
        if fl:
            print(f'\n{vm}: top-5 results flagged by the drug check:')
            for i, f in fl:
                print(f"  Q{i + 1} #{f['rank']} {f['check']:<6} {f['id']}  {f['title'][:85]}")
        offi = [(f['question'], o) for f in m[vm]['indication_questions'] for o in f['off_indication']]
        if offi:
            print(f'{vm}: other-indication-only results on indication questions:')
            for q, o in offi:
                print(f"  [{q[:40]}] #{o['rank']} {o['id']} {o['tags']}  {o['title'][:60]}")
        off = [(f['question'], o) for f in m[vm]['family_questions'] for o in f['off_family']]
        if off:
            print(f'{vm}: off-family results on family questions:')
            for q, o in off:
                print(f"  [{q[:40]}] #{o['rank']} {o['id']}  {o['title'][:70]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--family', default=None, help='family filter, e.g. infliximab (default: off)')
    ap.add_argument('--chunks', action='store_true', help='allow several chunks per document')
    args = ap.parse_args()
    rep = run(args.family, per_doc=not args.chunks)
    print_report(rep)
    out = Path(__file__).resolve().parents[2] / 'reports'
    out.mkdir(exist_ok=True)
    tag = ('_' + args.family if args.family else '') + ('_chunks' if args.chunks else '')
    path = out / f"acceptance_{rep['run_date']}_v6{tag}.json"
    path.write_text(json.dumps(rep, indent=2, default=str), encoding='utf-8')
    print(f'\nFull results: {path}')


if __name__ == '__main__':
    main()
