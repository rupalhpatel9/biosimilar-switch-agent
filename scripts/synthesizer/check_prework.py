"""Phase 8.0 real-data check of D1 (product-code synonyms) and D9 (one design per study). Reads the evidence store
only; no model calls, $0.

  .venv/bin/python scripts/synthesizer/check_prework.py      # -> reports/phase8_prework_<date>.txt

D1: for every active alternative of the demo biologics, the PubMed abstracts whose title or text name the product
(brand, development code, EU name or proper name with suffix), with the words that matched, so a wrong match can be
spotted by eye. D9: every stored, verified extraction of the demo families with the design the rule chooses, and
every study where the two sources disagree.
"""
from collections import Counter
from datetime import date

import sys as _sys, pathlib as _pl  # noqa: E401
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
from switchagent import db, product_codes, rerank, resolver  # noqa: E402
from switchagent.db import ROOT  # noqa: E402
from switchagent.extract.design import resolve_design  # noqa: E402

BIOLOGICS = ['infliximab', 'adalimumab', 'insulin glargine']
FAMILIES = [('biologic', 'infliximab'), ('biologic', 'adalimumab'), ('small_molecule', 'atorvastatin')]


def d1(out):
    out += ['== D1 product-code synonyms: abstracts naming each product', '']
    for fam in BIOLOGICS:
        f = resolver.build_family('biologic', fam)
        alts = [a for a in f.get('alternatives') or [] if a.get('active')]
        docs = product_codes.fetch_family_abstracts(fam)
        res = product_codes.product_studies(docs, [{'brand': a['brand'], 'proper_name': a.get('generic_name')}
                                                   for a in alts])
        out.append(f'-- {fam}: {len(docs)} abstracts, {len(alts)} active alternatives')
        titles = {d['study_id']: (d['title'] or '')[:90] for d in docs}
        for brand, r in res.items():
            out.append(f"   {brand:<11} names {r['names']}  -> {r['n_studies']} studies"
                       + (f"  [{r['flag']}]" if r['flag'] else ''))
            for h in r['studies'][:8]:
                out.append(f"      {h['study_id']:<14} {h['design'] or '-':<10} {h['year'] or '----'}  "
                           f"matched {h['matched']}  {titles.get(h['study_id'], '')}")
            if r['n_studies'] > 8:
                out.append(f"      … {r['n_studies'] - 8} more")
        out.append('')


def d9(out):
    # the same extraction and verification the agent reuses: pipeline schema, prompt, backend and model
    from switchagent.extract import schema as S
    from switchagent.extract.backends import get_backend
    from switchagent.extract.extractor import PROMPT_VERSION as EXTRACT_PROMPT
    from switchagent.verify.judge import PROMPT_VERSION as VERIFY_PROMPT, get_verifier_backend
    eb, vb = get_backend(), get_verifier_backend()
    out += [f'== D9 one design per study (extractions {EXTRACT_PROMPT}/{eb.model}, verification {VERIFY_PROMPT}/{vb.model})', '']
    for path, fam in FAMILIES:
        rows = db.query(
            "SELECT DISTINCT ON (e.doc_id) e.extraction_id, e.doc_id, d.external_id, d.source, d.metadata, "
            "e.fields->'design'->>'value' AS design "
            "FROM evidence.extraction e JOIN evidence.document d USING (doc_id) "
            "JOIN evidence.document_family f ON f.doc_id = e.doc_id "
            "WHERE f.path = %s AND f.family_key = %s AND e.schema_version = %s AND e.prompt_version = %s "
            "AND e.backend = %s AND e.model = %s ORDER BY e.doc_id, e.created_at DESC",
            (path, fam, S.SCHEMA_VERSION, EXTRACT_PROMPT, eb.name, eb.model))
        ver = {}
        if rows:
            for v in db.query("SELECT DISTINCT ON (extraction_id) extraction_id, status, reason FROM evidence.verification "
                              "WHERE field = 'design' AND extraction_id = ANY(%s) AND prompt_version = %s AND backend = %s "
                              "AND model = %s ORDER BY extraction_id, created_at DESC",
                              ([r['extraction_id'] for r in rows], VERIFY_PROMPT, vb.name, vb.model)):
                ver[v['extraction_id']] = v
        counts, sources, conflicts = Counter(), Counter(), []
        for r in rows:
            v = ver.get(r['extraction_id']) or {}
            tag = rerank.design({'source': r['source'], 'metadata': r['metadata']})
            res = resolve_design(r['design'], v.get('status'), tag, v.get('reason'))
            counts[res['design']] += 1
            sources[res['source']] += 1
            if res['conflict']:
                conflicts.append((f"PMID:{r['external_id']}", res))
        out.append(f'-- {fam}: {len(rows)} extracted studies; designs {dict(counts)}; chosen from {dict(sources)}')
        for sid, res in conflicts:
            c = res['conflict']
            out.append(f"   CONFLICT {sid:<14} PubMed {c['pubmed_type']:<10} extractor {c['extractor']} "
                       f"({c['extractor_verdict']}) -> {res['design']}")
        out.append('')


def main():
    out = [f'Phase 8.0 pre-work check — {date.today()} (evidence store only, $0)', '']
    d1(out)
    d9(out)
    path = ROOT / 'reports' / f'phase8_prework_{date.today()}.txt'
    path.write_text('\n'.join(out) + '\n', encoding='utf-8')
    print('\n'.join(out[-12:]))
    print(f'\nwrote {path}')


if __name__ == '__main__':
    main()
