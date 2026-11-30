"""Resolver ground-truth check against the live Supabase data.

  .venv/bin/python -m unittest tests.test_resolver -v        # or:  .venv/bin/python tests/test_resolver.py
Each case in cases.json is one subtest; failures list exactly which expectation broke.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from switchagent.resolver import resolve  # noqa: E402

CASES = json.loads((Path(__file__).parent / 'cases.json').read_text(encoding='utf-8'))['cases']


def check(result: dict, exp: dict) -> list:
    """Return a list of failure messages (empty = pass)."""
    bad = []
    if result['status'] != exp['status']:
        bad.append(f"status {result['status']!r} != {exp['status']!r}")
    res = result.get('resolved') or {}
    if 'family' in exp and res.get('canonical_generic') != exp['family']:
        bad.append(f"family {res.get('canonical_generic')!r} != {exp['family']!r}")
    if 'path' in exp and res.get('path') != exp['path']:
        bad.append(f"path {res.get('path')!r} != {exp['path']!r}")
    if 'role' in exp and result.get('input_role') != exp['role']:
        bad.append(f"role {result.get('input_role')!r} != {exp['role']!r}")
    alts = res.get('alternatives') or []
    brands = {(a['brand'] or '').lower() for a in alts}
    for b in exp.get('alternatives_include', []):
        if b not in brands:
            bad.append(f'alternative {b!r} missing (have {sorted(brands)})')
    if 'min_alternatives' in exp and len(alts) < exp['min_alternatives']:
        bad.append(f"{len(alts)} alternatives < {exp['min_alternatives']}")
    n_inter = sum(a['is_interchangeable'] for a in alts)
    if 'max_interchangeable' in exp and n_inter > exp['max_interchangeable']:
        bad.append(f"{n_inter} interchangeable > {exp['max_interchangeable']}")
    if 'min_interchangeable' in exp and n_inter < exp['min_interchangeable']:
        bad.append(f"{n_inter} interchangeable < {exp['min_interchangeable']}")
    if 'min_generics_active' in exp:
        got = (res.get('counts') or {}).get('anda_products_active', 0)
        if got < exp['min_generics_active']:
            bad.append(f"{got} active generics < {exp['min_generics_active']}")
    cands = result.get('candidates') or []
    if 'top_candidate_family' in exp and (not cands or cands[0]['family'] != exp['top_candidate_family']):
        bad.append(f"top candidate {cands[0]['family'] if cands else None!r} != {exp['top_candidate_family']!r}")
    if 'min_candidates' in exp and len(cands) < exp['min_candidates']:
        bad.append(f"{len(cands)} candidates < {exp['min_candidates']}")
    return bad


class ResolverGroundTruth(unittest.TestCase):
    def test_cases(self):
        for case in CASES:
            label = ('[held-out] ' if case.get('heldout') else '') + repr(case['input'])
            with self.subTest(label):
                result = resolve(case['input'], with_rxcui=False)
                failures = check(result, case['expect'])
                self.assertEqual(failures, [], f'{label}: ' + '; '.join(failures))


class AnswerCache(unittest.TestCase):
    def test_second_call_is_a_hit_and_identical(self):
        from switchagent.resolver import cache_clear
        cache_clear()
        a = resolve('Humira', with_rxcui=False)
        b = resolve('  humira ', with_rxcui=False)          # same question, different spelling of the input
        self.assertFalse(a['cache']['hit'])
        self.assertTrue(b['cache']['hit'])
        strip = lambda r: {k: v for k, v in r.items() if k != 'cache'}
        self.assertEqual(strip(a), strip(b))

    def test_nocache_bypasses(self):
        resolve('Humira', with_rxcui=False)
        self.assertFalse(resolve('Humira', with_rxcui=False, use_cache=False)['cache']['hit'])

    def test_cached_copy_cannot_be_mutated_by_caller(self):
        a = resolve('Humira', with_rxcui=False)
        a['resolved']['alternatives'].clear()
        self.assertTrue(resolve('Humira', with_rxcui=False)['resolved']['alternatives'])


if __name__ == '__main__':
    # Plain report instead of unittest noise: one line per case, then a tally split by held-out.
    tally = {'tuned': [0, 0], 'held-out': [0, 0]}
    for case in CASES:
        group = 'held-out' if case.get('heldout') else 'tuned'
        failures = check(resolve(case['input'], with_rxcui=False), case['expect'])
        tally[group][0 if not failures else 1] += 1
        print(('PASS ' if not failures else 'FAIL ') + f"{case['input']!r:<26}" + ('' if not failures else ' ' + '; '.join(failures)))
    for g, (p, f) in tally.items():
        print(f'{g}: {p} passed, {f} failed')
    sys.exit(1 if any(f for _, f in tally.values()) else 0)
