"""Phase 10.5: load the dossiers made before Phase 10 into the dossier history ($0, no model call).

  .venv/bin/python scripts/memory/backfill.py            # dry run: lists what would be stored
  .venv/bin/python scripts/memory/backfill.py --apply

Sources: the Phase 8 final-check dossiers (reports/phase8_final_2026-11-20/X1..X4_dossier.json) and the population
copies saved by the server (reports/dossiers/*.json). Patient fit is removed (X3 has one). Their verified study ids
were not recorded at the time, so their snapshot says so ("not recorded") instead of guessing. created_at is the file's
modification time.
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.memory import freshness as F, history as H  # noqa: E402


def sources():
    files = sorted((ROOT / 'reports/phase8_final_2026-11-20').glob('X*_dossier.json'))
    files += sorted((ROOT / 'reports/dossiers').glob('*.json'))
    return files


def main(apply=False):
    if apply and not H.ready():
        raise SystemExit('agent.dossier is missing: apply migrations/011_dossier_history.sql first')
    from switchagent import db
    seen = set()
    for f in sources():
        d = json.loads(f.read_text())
        if d.get('schema') != 'dossier/v1' or d['session_id'] in seen:
            continue
        seen.add(d['session_id'])
        pop = H.population(d)
        snap = F.snapshot_from_dossier(pop)
        when = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
        drug = pop['drug']
        print(f"{f.relative_to(ROOT)}: {drug['reference']} ({drug['family']}) {pop['recommendation']['level']} "
              f"{'stored' if apply else 'would store'} as of {when:%Y-%m-%d %H:%M}")
        if apply:
            H.save(pop, snap, source='backfill')
            db.query('UPDATE agent.dossier SET created_at = %s WHERE dossier_id = %s RETURNING 1',
                     (when, pop['session_id']))
    print(f'{len(seen)} dossiers', 'stored' if apply else '(dry run; add --apply)')


if __name__ == '__main__':
    main('--apply' in sys.argv)
