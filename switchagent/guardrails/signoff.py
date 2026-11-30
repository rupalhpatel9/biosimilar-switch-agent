"""Phase 11.6: sign-off gate and claim challenges (migration 012).

A dossier is a DRAFT until a pharmacist signs it off (initials + role, decision, optional notes). Any claim can be
challenged with a note; challenges are listed with the dossier and count against sign-off until they are answered by
a rebuild or a sign-off note. Notes are screened for patient identifiers; a note with one is refused.

  status(dossier_id)                      -> {'state': 'DRAFT' | 'SIGNED' | 'REJECTED', 'signoff', 'challenges'}
  sign(dossier_id, initials, role, decision, notes)
  challenge(dossier_id, claim_id, initials, note)
"""
import re

from . import identifiers

ROLES = ('PharmD', 'RPh', 'BCPS', 'BCOP', 'Other pharmacist')
DECISIONS = ('approved', 'approved_with_changes', 'rejected')


def _db():
    from .. import db
    return db


def ready(db=None) -> bool:
    db = db or _db()
    try:
        return bool(db.query("SELECT to_regclass('agent.claim_challenge') AS t")[0]['t'])
    except Exception:  # noqa: BLE001
        return False


def _initials(x):
    x = (x or '').strip().upper().replace('.', '').replace(' ', '')
    if not re.fullmatch(r'[A-Z]{2,4}', x):
        raise ValueError('initials must be 2 to 4 letters, e.g. AB')
    return x


def _text(x, name, lo=0, hi=1000):
    x = (x or '').strip()
    if not lo <= len(x) <= hi:
        raise ValueError(f'{name} must be {lo} to {hi} characters')
    found = identifiers.find(x)
    if found:
        raise ValueError(identifiers.message(found))
    return x


def status(dossier_id, db=None) -> dict:
    db = db or _db()
    if not ready(db):
        return {'state': 'DRAFT', 'signoff': None, 'challenges': [], 'available': False}
    s = db.query('SELECT initials, role, decision, notes, signed_at FROM agent.signoff WHERE dossier_id = %s '
                 'ORDER BY signed_at DESC LIMIT 1', (str(dossier_id),))
    ch = db.query('SELECT claim_id, initials, note, created_at FROM agent.claim_challenge WHERE dossier_id = %s '
                  'ORDER BY created_at', (str(dossier_id),))
    so = s[0] if s else None
    state = 'DRAFT' if not so else ('REJECTED' if so['decision'] == 'rejected' else 'SIGNED')
    if so and ch and any(str(c['created_at']) > str(so['signed_at']) for c in ch):
        state = 'DRAFT'                       # a challenge after the sign-off reopens the dossier
    return {'state': state, 'signoff': so, 'challenges': ch, 'available': True}


def sign(dossier_id, initials, role, decision, notes='', db=None) -> dict:
    db = db or _db()
    if role not in ROLES:
        raise ValueError(f'role must be one of {", ".join(ROLES)}')
    if decision not in DECISIONS:
        raise ValueError(f'decision must be one of {", ".join(DECISIONS)}')
    ini, nt = _initials(initials), _text(notes, 'notes')
    if not db.query('SELECT 1 FROM agent.dossier WHERE dossier_id = %s', (str(dossier_id),)):
        raise ValueError('only a stored dossier can be signed off')
    db.query('INSERT INTO agent.signoff (dossier_id, initials, role, decision, notes) VALUES (%s,%s,%s,%s,%s) '
             'RETURNING signoff_id', (str(dossier_id), ini, role, decision, nt or None))
    return status(dossier_id, db=db)


def challenge(dossier_id, claim_id, initials, note, db=None) -> dict:
    db = db or _db()
    if not re.fullmatch(r'C\d{1,4}', claim_id or ''):
        raise ValueError('claim id must look like C12')
    ini, nt = _initials(initials), _text(note, 'note', 3)
    if not db.query('SELECT 1 FROM agent.dossier WHERE dossier_id = %s', (str(dossier_id),)):
        raise ValueError('only a stored dossier can be challenged')
    db.query('INSERT INTO agent.claim_challenge (dossier_id, claim_id, initials, note) VALUES (%s,%s,%s,%s) '
             'RETURNING challenge_id', (str(dossier_id), claim_id, ini, nt))
    return status(dossier_id, db=db)
