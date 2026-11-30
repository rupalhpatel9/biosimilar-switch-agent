"""Phase 10.0: dossier history in Postgres (migration 011). Population level only.

  save(dossier, snapshot, source='run')        store a finished population dossier and its cited claims
  latest(family, reference)                    newest stored dossier for this drug, or None
  history(family, reference=None, limit=20)    stored dossiers, newest first (without the dossier JSON)
  get(dossier_id)                              one row with the dossier JSON
  claims(dossier_id, kind=None)                its cited claims

Every function returns None / [] when the table is missing, so a run never fails because memory is unavailable.
"""
import json

from ..orchestrator.session import check_no_patient_data

COLS = 'dossier_id, family, path, reference, question, level, best_product, data_as_of, snapshot, source, created_at'


def _db():
    from .. import db
    return db


def ready(db=None) -> bool:
    db = db or _db()
    try:
        return bool(db.query("SELECT to_regclass('agent.dossier_claim') AS t")[0]['t'])
    except Exception:  # noqa: BLE001 - no database: memory is simply unavailable
        return False


def population(d: dict) -> dict:
    """The dossier without anything patient-specific (patient fit is shown for one run only, never stored)."""
    pop = {k: v for k, v in d.items() if k not in ('patient_fit', 'patient_fit_note', 'memory_reuse', 'sample')}
    check_no_patient_data(pop)
    return pop


def save(d: dict, snapshot: dict, source='run', db=None) -> bool:
    db = db or _db()
    if not ready(db):
        return False
    pop = population(d)
    drug, rec = pop.get('drug') or {}, pop.get('recommendation') or {}
    best = (rec.get('best_overall') or {}).get('product')
    db.query(f'INSERT INTO agent.dossier ({COLS.replace(", created_at", "")}, dossier) '
             'VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s::jsonb) '
             'ON CONFLICT (dossier_id) DO UPDATE SET snapshot = EXCLUDED.snapshot, dossier = EXCLUDED.dossier, '
             'level = EXCLUDED.level, best_product = EXCLUDED.best_product RETURNING 1',
             (pop['session_id'], drug.get('family'), drug.get('path'), drug.get('reference'), pop.get('question'),
              rec.get('level'), best, json.dumps(drug.get('data_as_of') or {}), json.dumps(snapshot, default=str),
              source, json.dumps(pop, default=str)))
    for c in pop.get('citations') or []:
        db.query('INSERT INTO agent.dossier_claim (dossier_id, claim_id, kind, status, text, source, source_url, '
                 'quote, qualifier, as_of, time_sensitive) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) '
                 'ON CONFLICT (dossier_id, claim_id) DO NOTHING RETURNING 1',
                 (pop['session_id'], c['id'], c.get('kind') or '', c.get('status') or '', c.get('text') or '',
                  c.get('source'), c.get('source_url'), c.get('quote'), c.get('qualifier'),
                  str(c['as_of']) if c.get('as_of') else None, bool(c.get('time_sensitive'))))
    return True


def history(family, reference=None, limit=20, db=None) -> list:
    db = db or _db()
    if not ready(db):
        return []
    sql = f'SELECT {COLS} FROM agent.dossier WHERE family = %s'
    args = [family]
    if reference:
        sql += ' AND lower(reference) = lower(%s)'
        args.append(reference)
    return db.query(sql + ' ORDER BY created_at DESC LIMIT %s', (*args, int(limit)))


def latest(family, reference, db=None, exclude=None):
    rows = [r for r in history(family, reference, limit=5, db=db) if str(r['dossier_id']) != str(exclude or '')]
    return rows[0] if rows else None


def get(dossier_id, db=None):
    db = db or _db()
    if not ready(db):
        return None
    rows = db.query(f'SELECT {COLS}, dossier FROM agent.dossier WHERE dossier_id = %s', (str(dossier_id),))
    return rows[0] if rows else None


def claims(dossier_id, kind=None, db=None) -> list:
    db = db or _db()
    if not ready(db):
        return []
    sql, args = 'SELECT * FROM agent.dossier_claim WHERE dossier_id = %s', [str(dossier_id)]
    if kind:
        sql += ' AND kind = %s'
        args.append(kind)
    return db.query(sql + " ORDER BY substring(claim_id from 2)::int", tuple(args))
