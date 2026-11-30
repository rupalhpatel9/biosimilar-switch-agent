"""Phase 4.1 check: run the Verifier's regulatory checks against the real loaded Purple Book / Orange Book.

  .venv/bin/python scripts/verifier/check_regulatory.py

Read-only. Two kinds of rows:
  FIXED      the answer is known regardless of the data month: these must come out as expected
  LOOKUP     real products whose current status this run reports (also answers the build guide's open item on
             infliximab interchangeability); nothing is assumed, the Purple Book decides
Writes reports/check_regulatory_<date>.txt.
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db  # noqa: E402
from switchagent.verify.checks import check_claim  # noqa: E402
from switchagent.verify.claims import regulatory_claim  # noqa: E402

db.load_env()
FIXED = [   # (subject, assertion, object, expected status)
    ('Remicade', 'interchangeable', None, 'CONTRADICTED'),        # a reference product is never "interchangeable"
    ('Remicade', 'biosimilar_of', 'Humira', 'CONTRADICTED'),
    ('Nosuchmab', 'interchangeable', None, 'NOT_FOUND'),
    ('Inflectra', 'biosimilar_of', 'Humira', 'CONTRADICTED'),      # wrong reference product
]
LOOKUP = [
    ('Inflectra', 'biosimilar_of', 'Remicade'), ('Renflexis', 'biosimilar_of', 'Remicade'),
    ('Avsola', 'biosimilar_of', 'Remicade'),
    ('Inflectra', 'interchangeable', 'Remicade'), ('Renflexis', 'interchangeable', 'Remicade'),
    ('Avsola', 'interchangeable', 'Remicade'), ('Ixifi', 'licensed', None),
    ('Lantus', 'interchangeable', None), ('Semglee', 'interchangeable', 'Lantus'),
    ('Admelog', 'biosimilar_of', 'Humalog'),
    ('Lipitor', 'ab_rated_generic', None),
]
out, ok_all = [], True


def p(line=''):
    print(line)
    out.append(line)


def show(i, s, a, o):
    r = check_claim(regulatory_claim(f'R{i}', s, a, o))
    n = (r.evidence or {}).get('count', 0)
    return r, f'{r.status:<13} {r.claim_id:<4} {regulatory_claim("x", s, a, o).text:<58} rows {n:<3} as of {r.as_of}  {r.reason}'


p('== FIXED (must match)')
for i, (s, a, o, want) in enumerate(FIXED, 1):
    r, line = show(i, s, a, o)
    good = r.status == want
    ok_all &= good
    p(('  ok   ' if good else '  FAIL ') + line + ('' if good else f'   (expected {want})'))
p('\n== LOOKUP (current status from the loaded FDA data)')
for i, (s, a, o) in enumerate(LOOKUP, len(FIXED) + 1):
    p('       ' + show(i, s, a, o)[1])
p(f"\n{'REGULATORY CHECK PASSED' if ok_all else 'REGULATORY CHECK DID NOT PASS (see above)'}")
rep = ROOT / 'reports' / f'check_regulatory_{date.today()}.txt'
rep.write_text('\n'.join(out) + '\n', encoding='utf-8')
print('Saved', rep)
