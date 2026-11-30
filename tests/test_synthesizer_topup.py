"""Phase 8.2a evidence top-up (author's choice A), with fake Extractor/Verifier.

  .venv/bin/python -m pytest tests/test_synthesizer_topup.py -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack  # noqa: E402
from switchagent.synthesizer.product_score import score_products  # noqa: E402
from switchagent.synthesizer.topup import candidates, topup  # noqa: E402
from tests.test_synthesizer_claims_score import infliximab_session  # noqa: E402


class FakeDeps:
    def __init__(self):
        self.calls = []

    def deps(self):
        return T.Deps(fetch_studies=self.fetch, extract_for_question=self.extract)

    def fetch(self, family, ids):
        self.calls.append(('fetch', list(ids)))
        return [{'external_id': i.split(':')[1], 'doc_id': n, 'chunk_id': n, 'title': f'study {i}', 'text': 't'}
                for n, i in enumerate(ids)]

    def extract(self, q, family=None, selected_indications=None, rows=None):
        self.calls.append(('extract', [r['external_id'] for r in rows]))
        studies = []
        for r in rows:
            sid = f"PMID:{r['external_id']}"
            studies.append({'study_id': sid, 'title': r['title'], 'origin': 'new', 'extraction_id': 1,
                            'design_tag': 'rct', 'url': f'https://pubmed/{sid}',
                            'fields': {'switch_to': {'value': 'ABP 710', 'quote': 'switched to ABP 710'},
                                       'outcome': {'value': 'PASS', 'quote': 'equivalent'},
                                       'design': {'value': 'RCT', 'quote': 'randomised'}},
                            'verification': {'switch_to': {'status': 'VERIFIED', 'next_action': 'accept'},
                                             'outcome': {'status': 'VERIFIED', 'next_action': 'accept'},
                                             'design': {'status': 'VERIFIED', 'next_action': 'accept'}}})
        return {'status': 'OK', 'studies': studies, 'skipped': [],
                'totals': {'est_cost_usd': 0.04, 'verify_est_cost_usd': 0.004, 'input_tokens': 4000,
                           'output_tokens': 600}, 'verification': {'input_tokens': 900, 'output_tokens': 100}}


def session_with_gap():
    s = infliximab_session()
    s._products['Avsola']['studies'] = [{'study_id': 'PMID:3'}, {'study_id': 'PMID:7'}, {'study_id': 'PMID:8'}]
    return s


class TestCandidates(unittest.TestCase):
    def test_one_study_per_gap_product_skipping_known(self):
        s = session_with_gap()
        scores = score_products(build_claim_pack(s))
        got = candidates(scores, s._products, known=set(s._studies))
        self.assertEqual(got, [('Avsola', 'PMID:7')])        # PMID:3 already extracted in the run

    def test_limits_rank_and_number(self):
        scores = [{'product': f'P{i}', 'rank': i, 'labels': ['evidence gap']} for i in range(1, 9)]
        products = {f'P{i}': {'studies': [{'study_id': f'PMID:{i}'}]} for i in range(1, 9)}
        self.assertEqual([p for p, _ in candidates(scores, products, set())], ['P1', 'P2', 'P3'])
        self.assertEqual(len(candidates(scores, products, set(), top_k=2, max_n=5)), 2)
        scores[0]['labels'] = []
        self.assertEqual(candidates(scores, products, set(), max_n=1), [('P2', 'PMID:2')])


class TestTopup(unittest.TestCase):
    def test_extracts_logs_costs_and_rescores(self):
        s, f = session_with_gap(), FakeDeps()
        before = {r['product']: r for r in score_products(build_claim_pack(s))}['Avsola']
        res = topup(s, f.deps(), stored={})
        self.assertEqual(res['extracted'], [('Avsola', 'PMID:7')])
        self.assertEqual(f.calls, [('fetch', ['PMID:7']), ('extract', ['7'])])
        self.assertAlmostEqual(res['cost_usd'], 0.044)
        step = s.steps[-1]
        self.assertEqual((step.kind, step.tool, step.summary['to']), ('system', 'evidence_topup', 'Extractor + Verifier'))
        self.assertEqual(s.totals['actions'], 0)                      # not one of the Orchestrator's tool calls
        after = {r['product']: r for r in score_products(build_claim_pack(s))}['Avsola']
        self.assertEqual((before['components']['evidence'], after['components']['evidence']), (0.0, 20.0))
        self.assertNotIn('evidence gap', after['labels'])
        self.assertEqual(after['credited_studies'], ['PMID:7'])

    def test_skipped_at_budget_with_a_gap(self):
        s, f = session_with_gap(), FakeDeps()
        s.totals['cost_usd'] = 1.0
        res = topup(s, f.deps(), stored={})
        self.assertEqual((res['status'], f.calls), ('SKIPPED', []))
        self.assertTrue(any('top-up skipped' in g['reason'] for g in s.gaps))

    def test_small_molecule_not_applicable_and_nothing_to_do(self):
        s = session_with_gap()
        s.resolved['path'] = 'small_molecule'
        self.assertEqual(topup(s, FakeDeps().deps(), stored={})['status'], 'NOT_APPLICABLE')
        s = infliximab_session()                                       # Avsola's only naming study is known
        self.assertEqual(topup(s, FakeDeps().deps(), stored={})['status'], 'NOTHING_TO_DO')


if __name__ == '__main__':
    unittest.main()
