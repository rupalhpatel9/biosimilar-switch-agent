"""Search scope: which drug(s) a question is about, and whether the evidence store has documents for them.

Runs before every evidence search so a question about one drug never returns another drug's studies just because
they share words like "switch". Drug names are matched exactly against fda.drug_names (the resolver's name list),
longest phrase first, so "insulin lispro" wins over "insulin".

Statuses
  OK              search the families found (or the one the user picked)
  NOT_IN_CORPUS   the question names a drug, but the evidence store has no documents for it yet -> ingest first
  DRUG_MISMATCH   the question names one drug but the family filter is set to another
  NO_DRUG         no drug name found in the question and no family picked
"""
import re

from . import db
from .normalize import norm_name

MAX_GRAM = 4
# Common words never treated as a drug name even if some product happens to use them.
STOPWORDS = set('''
a an and any are as at be been between biosimilar biosimilars brand by can cause compared compare could did do does drug
drugs efficacy for from generic generics has have how in into is it its long more non of on or originator other outcome
outcomes patient patients reference safe safety should stable studies study switch switched switches switching than that
the their there these this to transition trial trials use used vs was were what when which who why will with would
'''.split())


def _grams(text: str) -> list:
    words = re.findall(r'[a-z0-9][a-z0-9\-]*', norm_name(text))
    out = []
    for n in range(MAX_GRAM, 0, -1):
        for i in range(len(words) - n + 1):
            g = words[i:i + n]
            if n == 1 and (len(g[0]) < 4 or g[0] in STOPWORDS):
                continue
            out.append((' '.join(g), i, i + n))
    return out


def detect_families(text: str) -> list:
    """[{'family', 'path', 'matched'}] for drug names in the text. Longest match wins; overlapping shorter ones drop."""
    grams = _grams(text)
    if not grams:
        return []
    rows = db.query('SELECT DISTINCT name_norm, family_key, path FROM fda.drug_names WHERE name_norm = ANY(%s)',
                    ([g for g, _, _ in grams],))
    by_name = {}
    for r in rows:
        by_name.setdefault(r['name_norm'], []).append(r)
    taken, found = set(), {}
    for g, a, b in grams:                       # grams are ordered longest first
        if g not in by_name or any(i in taken for i in range(a, b)):
            continue
        taken.update(range(a, b))
        for r in by_name[g]:
            found.setdefault((r['path'], r['family_key']), {'family': r['family_key'], 'path': r['path'], 'matched': g})
    return list(found.values())


def coverage(families: list) -> dict:
    """{family_key: documents in the evidence store}."""
    if not families:
        return {}
    rows = db.query('SELECT family_key, count(DISTINCT doc_id) AS n FROM evidence.document_family '
                    'WHERE family_key = ANY(%s) GROUP BY 1', (list(families),))
    got = {r['family_key']: r['n'] for r in rows}
    return {f: got.get(f, 0) for f in families}


def plan(question: str, family: str = None) -> dict:
    """Decide what to search. Returns {'status', 'families' (filter list), 'detected', 'coverage', 'message', 'warnings'}."""
    detected = detect_families(question)
    names = sorted({d['family'] for d in detected})
    cov = coverage(sorted(set(names) | ({family} if family else set())))
    out = {'detected': detected, 'coverage': cov, 'families': [], 'warnings': []}
    if family:
        if names and family not in names:
            return dict(out, status='DRUG_MISMATCH',
                        message=f"The question is about {', '.join(names)}, but the family filter is set to {family}. "
                                'Change the filter to "All" or to the drug in the question.')
        if cov.get(family, 0) == 0:
            return dict(out, status='NOT_IN_CORPUS', missing=[family],
                        message=f'No evidence for {family} in the evidence store yet.')
        return dict(out, status='OK', families=[family])
    if not names:
        return dict(out, status='NO_DRUG',
                    message='No drug name found in the question. Name the drug (brand or generic) or pick a family.')
    covered = [f for f in names if cov.get(f, 0) > 0]
    missing = [f for f in names if cov.get(f, 0) == 0]
    if not covered:
        return dict(out, status='NOT_IN_CORPUS', missing=missing,
                    message=f"No evidence for {', '.join(missing)} in the evidence store yet.")
    if missing:
        out['warnings'].append(f"Not in the evidence store yet: {', '.join(missing)}. Results cover {', '.join(covered)} only.")
    return dict(out, status='OK', families=covered, missing=missing)
