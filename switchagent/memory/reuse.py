"""Phase 10.2-10.3: what a run remembers, and reusing a stored dossier.

  remember(session, dossier)        after a run: compare with the newest stored dossier for the drug, add the
                                    "changes since" note to the dossier, then store it ($0)
  recheck(dossier_id)               re-check a stored dossier's time-sensitive facts by code ($0)
  patient_fit(dossier, factors)     the patient-fit screen on a stored dossier, by code ($0, never stored)
"""
from datetime import datetime, timezone

from . import freshness as F
from . import history as H


def _drug(d):
    drug = d.get('drug') or {}
    return drug.get('family'), drug.get('path'), drug.get('reference')


def remember(session, dossier: dict, db=None, studies=None) -> dict:
    """Adds dossier['memory'] = {'previous', 'changes', 'notes'} and stores the population dossier. Never raises."""
    try:
        fam, path, ref = _drug(dossier)
        studies = F.stored_study_ids(fam) if studies is None else studies
        snap = F.snapshot_from_session(session, studies)
        prev = H.latest(fam, ref, db=db, exclude=dossier.get('session_id'))
        mem = {'previous': None, 'changes': [], 'notes': F.notes(snap), 'stored': False}
        if prev:
            mem['previous'] = {'dossier_id': str(prev['dossier_id']), 'created_at': str(prev['created_at']),
                               'level': prev.get('level'), 'best_product': prev.get('best_product'),
                               'age_days': F.age_days(prev['created_at'])}
            mem['changes'] = F.compare(prev['snapshot'], snap)
            if prev['snapshot'].get('studies') is None:
                mem['notes'].append('verified studies were not recorded for the previous dossier (back-filled)')
        dossier['memory'] = mem
        mem['stored'] = H.save(dossier, snap, db=db)
    except Exception as e:  # noqa: BLE001 - memory is an add-on: a failure is stated, the dossier still returns
        dossier['memory'] = {'error': f'{type(e).__name__}: {str(e)[:200]}', 'stored': False}
    return dossier


def recheck(dossier_id, deps=None, db=None, now_snapshot=None) -> dict:
    row = H.get(dossier_id, db=db)
    if row is None:
        return {'error': 'no stored dossier with this id'}
    fam, path, ref = row['family'], row['path'], row['reference']
    try:
        snap = now_snapshot or F.snapshot_now(fam, path, ref, deps=deps)
    except Exception as e:  # noqa: BLE001
        return {'error': f're-check failed: {type(e).__name__}: {str(e)[:200]}', 'dossier_id': str(dossier_id),
                'recommend': 'rebuild', 'reasons': ['the time-sensitive facts could not be re-checked']}
    out = F.review(row, snap)
    out.update(family=fam, reference=ref, level=row.get('level'), best_product=row.get('best_product'),
               question=row.get('question'))
    return out


def stored_view(row: dict, review: dict = None) -> dict:
    """The stored dossier as served for reuse, with the re-check result shown on top."""
    d = dict(row['dossier'])
    d['memory_reuse'] = {'reused': True, 'stored_at': str(row['created_at']),
                         'checked_at': (review or {}).get('checked_at'), 'changes': (review or {}).get('changes'),
                         'notes': (review or {}).get('notes'), 'age_days': (review or {}).get('age_days')}
    return d


def patient_fit(d: dict, factors: dict, deps=None) -> dict:
    """Run the Phase 7 screen on the stored dossier's products and pick the best strategy for this patient from the
    stored tree (same rule as a run: FLAGGED products never chosen). Code only; the result is returned, not stored."""
    from ..screener.screen import screen
    from ..synthesizer.safety import best_for_patient
    fam, path, ref = _drug(d)
    if deps is None:
        from ..screener import data as SDATA
        labels = SDATA.products_for(fam, path, ref)
    else:
        labels = deps.screen_products(fam, path, ref)
    res = screen(labels, factors) if labels else {'screened': False, 'products': {}}
    tree = d.get('strategy_tree') or []
    kept = [n for n in tree if n.get('status') in ('kept', 'selected')]
    depth = max((n['level'] for n in kept), default=0)
    best = next((n for n in tree if n.get('status') == 'selected'), None)
    ctx = {'products': [{'product': p['product'], 'score': p['score']} for p in d.get('products') or []],
           'drug': d.get('drug') or {}}
    bfp = best_for_patient({'tree': tree, 'best': best, 'depth_reached': depth}, ctx, res)
    if bfp and bfp.get('product'):
        from ..synthesizer.operational import patient_conditions
        bfp['conditions'] = patient_conditions(res, bfp['product'])
    return {'screen': res, 'best_for_patient': bfp,
            'computed_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'from_stored_dossier': True}
