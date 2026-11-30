"""Phase 10.5 check, pre-registered 2026-11-21 before the paid run. Run AFTER one Remicade rebuild from the UI.

  .venv/bin/python scripts/memory/check_phase10.py                 # uses the newest Remicade run dossier
  .venv/bin/python scripts/memory/check_phase10.py <session_id>

Pass = M1-M5 all pass (rule fixed before the run; the rebuild runs once, only a technical error allows a re-run):
  M1 stable facts reused: in the run, at least one study came from storage ('stored') and every study that was
     already stored before the run was reused, not extracted again ('new' only for studies not stored before).
  M2 time-sensitive facts re-read: the run's snapshot equals a code-only re-check made now (no changes), its FDA data
     date and price date are the latest loaded, and its regulatory claims were checked in this run.
  M3 the dossier says what changed since the previous Remicade dossier (memory.previous set; changes listed or "none").
  M4 opening the stored dossier costs $0: the re-check makes no model call (cost 0) and returns the stored dossier.
  M5 no patient data: no stored dossier has patient_fit and no stored JSON has a patient key.
Writes reports/phase10_check_<date>.txt.
"""
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db  # noqa: E402
from switchagent.memory import freshness as F, history as H, reuse as R  # noqa: E402
from switchagent.orchestrator.session import check_no_patient_data, get_store  # noqa: E402

out = []


def say(*a):
    line = ' '.join(str(x) for x in a)
    print(line)
    out.append(line)


def main(sid=None):
    rows = [r for r in H.history('infliximab', 'Remicade', limit=20) if r['source'] == 'run']
    row = H.get(sid) if sid else (H.get(rows[0]['dossier_id']) if rows else None)
    if row is None:
        raise SystemExit('no Remicade run dossier stored yet: run one rebuild from the UI first')
    d, sid = row['dossier'], str(row['dossier_id'])
    say(f'Phase 10 check · dossier {sid} · {row["created_at"]} · {d["recommendation"]["level"]}')
    res = {}
    # M1
    sess = get_store().load(sid) or {'steps': []}
    origins = [s.get('origin') for st in sess['steps'] if st.get('kind') == 'observation'
               and st.get('tool') == 'extract_and_verify' for s in (st.get('summary') or {}).get('studies') or []]
    prev_ids = set()
    for r in H.history('infliximab', 'Remicade', limit=20):
        if str(r['dossier_id']) != sid and r['snapshot'].get('studies'):
            prev_ids |= set(r['snapshot']['studies'])
    topup = (d.get('run') or {}).get('topup') or []
    re_extracted = [t for t in topup if len(t) > 1 and t[1] in prev_ids]
    res['M1'] = 'stored' in origins and not re_extracted
    say(f"M1 stable facts reused: study origins {origins or 'none'}; top-up re-extracted stored studies: "
        f"{re_extracted or 'none'} -> {'PASS' if res['M1'] else 'FAIL'}")
    # M2
    now = F.snapshot_now('infliximab', 'biologic', 'Remicade')
    ch = [c for c in F.compare(row['snapshot'], now) if c['kind'] != 'evidence']
    regs = [k for k in (sess.get('evidence') or {}) if str(k).startswith('regulatory:')]   # checked by code in the run
    res['M2'] = not ch and bool(regs) and row['snapshot'].get('data_as_of') == now.get('data_as_of')
    say(f"M2 time-sensitive re-read: changes vs re-check now {ch or 'none'}; data {row['snapshot'].get('data_as_of')}; "
        f"prices as of {row['snapshot'].get('price_as_of')}; regulatory checks in the run {len(regs)} -> "
        f"{'PASS' if res['M2'] else 'FAIL'}")
    # M3
    mem = d.get('memory') or {}
    res['M3'] = bool(mem.get('previous')) and isinstance(mem.get('changes'), list)
    say(f"M3 changes since previous: previous {mem.get('previous')}; {len(mem.get('changes') or [])} change(s): "
        f"{[c['what'] for c in mem.get('changes') or []] or 'none'} -> {'PASS' if res['M3'] else 'FAIL'}")
    # M4
    rc = R.recheck(sid)
    view = R.stored_view(H.get(sid), rc)
    res['M4'] = rc.get('cost_usd') == 0 and view.get('session_id') == sid and 'error' not in rc
    say(f"M4 reuse at $0: re-check cost {rc.get('cost_usd')}, recommend {rc.get('recommend')} "
        f"({rc.get('reasons') or 'no reasons'}) -> {'PASS' if res['M4'] else 'FAIL'}")
    # M5
    bad = []
    for r in db.query('SELECT dossier_id, dossier FROM agent.dossier'):
        try:
            if 'patient_fit' in r['dossier']:
                raise ValueError('patient_fit present')
            check_no_patient_data(r['dossier'])
        except ValueError as e:
            bad.append((str(r['dossier_id']), str(e)))
    res['M5'] = not bad
    say(f"M5 no patient data in {len(db.query('SELECT 1 FROM agent.dossier'))} stored dossiers: {bad or 'none found'} -> "
        f"{'PASS' if res['M5'] else 'FAIL'}")
    say(f"RESULT: {sum(res.values())}/5 -> {'PASS' if all(res.values()) else 'FAIL'}")
    p = ROOT / f'reports/phase10_check_{date.today()}.txt'
    p.write_text('\n'.join(out) + '\n')
    print('written', p.relative_to(ROOT))


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else None)
