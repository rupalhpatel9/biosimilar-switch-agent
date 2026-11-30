"""Phase 5.2-5.3 check: the Orchestrator's tools and plan on real data, without the Orchestrator model.

  .venv/bin/python scripts/orchestrator/check_tools.py

For Remicade, Lantus, Humalog and Lipitor: resolve -> plan (route, checks, gaps) -> every planned regulatory check ->
the planned evidence searches. Then one extract_and_verify on a question already extracted in Phase 3.8/4.6 (reused
from storage, about $0) and the guard cases (unknown name, repeated query, drug not in the store). Each drug runs in its
own session, stored in agent.session / agent.step (migration 008). Report: reports/check_tools_<date>.txt.
"""
import io
import sys
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.db import load_env  # noqa: E402
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.orchestrator.session import Session, get_store  # noqa: E402

load_env()
NOR_SWITCH = {'PMID:28502609', 'PMID:30762274'}
EXPECT = {'Remicade': ('purple_book', 'infliximab'), 'Lantus': ('purple_book', 'insulin glargine'),
          'Humalog': ('purple_book', 'insulin lispro'), 'Lipitor': ('orange_book', 'atorvastatin')}
Q1 = 'Is it safe to switch stable patients from Remicade to a biosimilar infliximab?'


def main():
    deps, store = T.Deps.real(), get_store()
    ok = True
    print(f'session store: {"Postgres (agent.session)" if store.persistent else "MEMORY ONLY - apply migration 008"}')
    for drug, (route, family) in EXPECT.items():
        s = Session.start(f'Should we switch from {drug}?', store=store, models={'orchestrator': 'none (tool check)'})
        o = T.call_tool(s, deps, 'resolve_drug', {'name': drug})
        good = o.get('route') == route and o.get('family') == family
        ok &= good
        print(f'\n== {drug}: {o["status"]} -> {o.get("family")} / {o.get("route")}  {"ok" if good else "WRONG"}')
        print(f'   reference {o.get("reference")}; checked {o.get("checked_alternatives")}; flags {o.get("flags")}')
        print(f'   gaps: {", ".join(o.get("gaps", []))}')
        for r in o.get('regulatory_results', []):                 # run by code inside resolve_drug
            print(f'   reg  {r["status"]:13s} {r["claim"]}  (as of {r.get("as_of")})')
        seen = set()
        for q in o.get('evidence_queries', []):
            r = T.call_tool(s, deps, 'search_evidence', {'query': q, 'k': 8})
            ids = [x['id'] for x in r.get('results', [])]
            seen.update(ids)
            print(f'   search [{r["status"]}] {q!r}: {", ".join(ids[:5])}{" ..." if len(ids) > 5 else ""}')
        if drug == 'Remicade':
            hit = sorted(NOR_SWITCH & seen)
            print(f'   NOR-SWITCH papers in the planned searches (top 8 each): {hit or "none"}')
        s.finish('done')
        print(f'   session {s.session_id}: {s.totals["actions"]} tool calls, persisted={s.persisted}')

    s = Session.start('guard cases', store=store)
    print('\n== guards')
    r = T.call_tool(s, deps, 'resolve_drug', {'name': 'Remicaid'})
    print(f'   misspelled "Remicaid": {r["status"]}, next={r.get("next")}, '
          f'candidates={[c["family"] for c in r.get("candidates", [])]}')
    ok &= r['status'] != 'EXACT' and r.get('next') == 'ask_user'
    T.call_tool(s, deps, 'resolve_drug', {'name': 'Remicade'})
    T.call_tool(s, deps, 'search_evidence', {'query': 'infliximab biosimilar switching'})
    r = T.call_tool(s, deps, 'search_evidence', {'query': 'Infliximab  biosimilar switching!'})
    print(f'   repeated query: {r["status"]}')
    ok &= r['status'] == 'ALREADY_TRIED'
    r = T.call_tool(s, deps, 'search_evidence', {'query': 'adalimumab switching', 'family': 'adalimumab'})
    print(f'   adalimumab search: {r["status"]}, next={r.get("next")}')
    r = T.call_tool(s, deps, 'ensure_evidence', {'family': 'adalimumab'})
    print(f'   ensure_evidence(adalimumab): {r["status"]} ({r.get("documents")} documents)')
    rows = T.fetch_studies('infliximab', ['PMID:28502609', 'PMID:30762274', 'PMID:99999999'])
    print(f"   study-id lookup (NOR-SWITCH, extension, unknown id): {[r['external_id'] for r in rows]}")
    ok &= [r['external_id'] for r in rows] == ['28502609', '30762274']
    wrong = T.fetch_studies('adalimumab', ['PMID:28502609'])
    print(f"   study-id lookup refuses another drug's study: {not wrong}")
    ok &= not wrong
    r = T.call_tool(s, deps, 'extract_and_verify', {'question': Q1})
    print(f'   extract_and_verify (stored, Phase 3.8 question): {r.get("status")}, {r.get("n_studies")} studies, '
          f'{len(r.get("send_backs", []))} send-backs, ${r.get("cost_usd")}')
    for sb in r.get('send_backs', [])[:6]:
        print(f'     send-back {sb["study"]} {sb["field"]}: {sb["status"]} -> {sb["next_action"]}')
    ok &= r.get('status') == 'OK'
    s.finish('done')
    print(f'   session {s.session_id}: cost ${s.totals["cost_usd"]}, persisted={s.persisted}')
    print('\nTOOLS CHECK ' + ('PASSED' if ok else 'FAILED'))
    return ok


if __name__ == '__main__':
    buf = io.StringIO()
    with redirect_stdout(buf):
        passed = main()
    text = buf.getvalue()
    print(text)
    out = ROOT / 'reports' / f'check_tools_{date.today()}.txt'
    out.write_text(text, encoding='utf-8')
    print(f'Saved {out}')
    sys.exit(0 if passed else 1)
