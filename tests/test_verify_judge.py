"""Offline tests for the Verifier's model step (4.2) with a fake model. No network, no database.

  .venv/bin/python -m unittest tests.test_verify_judge -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.verify.claims import Claim, Source  # noqa: E402
from switchagent.verify.judge import _groups, cited, verify  # noqa: E402
from switchagent.verify.score import score  # noqa: E402

ABSTRACT = ('Patients on infliximab originator were randomised to continue or to switch to CT-P13 treatment. '
            '482 patients were enrolled and randomised. Adverse events leading to discontinuation, nine [4%] vs '
            'eight [3%], respectively. Switching to CT-P13 was not inferior to continued treatment.')
SRC = Source(study_id='PMID:1', families=['infliximab'])


def C(cid, field, value, quote):
    return Claim(claim_id=cid, type='study_field', text=f'{field} {value}', field=field, value=value, quote=quote,
                 source=SRC)


class FakeBackend:
    """Answers from a script: {claim_id: (status, deciding_words)}; records what it was asked."""
    name, model = 'fake', 'fake-model'

    def __init__(self, answers, bad_first=()):
        self.answers, self.bad_first, self.calls = answers, set(bad_first), []

    def generate(self, system, messages, schema):
        ids = schema['properties']['results']['items']['properties']['claim_id']['enum']
        self.calls.append(ids)
        rows = []
        for cid in ids:
            st, dw = self.answers[cid]
            if cid in self.bad_first and len(self.calls) == 1:
                dw = 'words that are not in the abstract'
            rows.append({'claim_id': cid, 'status': st, 'reason': 'r', 'deciding_words': dw})
        return {'text': json.dumps({'results': rows}), 'input_tokens': 100, 'output_tokens': 20, 'seconds': 0.1}


class Judge(unittest.TestCase):
    def test_code_decides_first_model_only_for_the_rest(self):
        claims = [C('a', 'population_size', 482, '482 patients were enrolled and randomised'),
                  C('b', 'population_size', 999, '482 patients were enrolled and randomised'),   # code: UNSUPPORTED
                  C('c', 'outcome', 'FAIL', 'Switching to CT-P13 was not inferior to continued treatment')]
        fb = FakeBackend({'a': ('VERIFIED', '482 patients were enrolled and randomised'),
                          'c': ('CONTRADICTED', 'was not inferior to continued treatment')})
        res = verify(claims, ABSTRACT, backend=fb)
        self.assertEqual([r['status'] for r in res], ['VERIFIED', 'UNSUPPORTED', 'CONTRADICTED'])
        self.assertEqual([r['stage'] for r in res], ['model', 'code', 'model'])
        self.assertTrue(all('b' not in ids for ids in fb.calls))

    def test_bad_citation_is_retried_then_accepted(self):
        claims = [C('a', 'population_size', 482, '482 patients were enrolled and randomised')]
        fb = FakeBackend({'a': ('VERIFIED', '482 patients were enrolled')}, bad_first=['a'])
        stats = {}
        res = verify(claims, ABSTRACT, backend=fb, stats=stats)
        self.assertEqual(res[0]['status'], 'VERIFIED')
        self.assertEqual(res[0]['attempt'], 2)
        self.assertEqual(stats['calls'], 2)

    def test_never_cites_becomes_review_flag_not_a_pass(self):
        class Liar(FakeBackend):
            def generate(self, system, messages, schema):
                r = super().generate(system, messages, schema)
                d = json.loads(r['text'])
                for row in d['results']:
                    row['deciding_words'] = 'invented words'
                r['text'] = json.dumps(d)
                return r
        res = verify([C('a', 'population_size', 482, '482 patients were enrolled and randomised')], ABSTRACT,
                     backend=Liar({'a': ('VERIFIED', 'x')}))
        self.assertEqual(res[0]['status'], 'UNSUPPORTED')
        self.assertIn('verifier_could_not_cite', res[0]['flags'])

    def test_a_downgrade_without_words_is_accepted_a_pass_is_not(self):
        class NoWords(FakeBackend):
            def generate(self, system, messages, schema):
                r = super().generate(system, messages, schema)
                d = json.loads(r['text'])
                for row in d['results']:
                    row['deciding_words'] = ''
                r['text'] = json.dumps(d)
                return r
        claims = [C('a', 'population_size', 482, '482 patients were enrolled and randomised'),
                  C('b', 'funding_source', 'Pfizer', '482 patients were enrolled and randomised')]
        res = verify(claims, ABSTRACT, backend=NoWords({'a': ('VERIFIED', ''), 'b': ('UNSUPPORTED', '')}))
        self.assertEqual(res[0]['status'], 'UNSUPPORTED')                 # VERIFIED without words is not accepted
        self.assertIn('verifier_could_not_cite', res[0]['flags'])
        self.assertEqual(res[1]['status'], 'UNSUPPORTED')                 # the model's own downgrade, kept
        self.assertIn('no_citation', res[1]['flags'])
        self.assertNotIn('verifier_could_not_cite', res[1]['flags'])

    def test_backend_failure_is_safe(self):
        class Down(FakeBackend):
            def generate(self, *a):
                raise RuntimeError('API down')
        stats = {}
        res = verify([C('a', 'population_size', 482, '482 patients were enrolled and randomised')], ABSTRACT,
                     backend=Down({}), stats=stats)
        self.assertEqual(res[0]['status'], 'UNSUPPORTED')
        self.assertTrue(stats['errors'])

    def test_one_claim_per_field_per_group(self):
        items = [(C('a', 'outcome', 'PASS', 'q'), None), (C('b', 'outcome', 'FAIL', 'q'), None),
                 (C('c', 'design', 'RCT', 'q'), None)]
        groups = _groups(items)
        self.assertEqual(len(groups), 2)
        for g in groups:
            fields = [c.field for c, _ in g]
            self.assertEqual(len(fields), len(set(fields)))


class Citation(unittest.TestCase):
    def test_symbols_and_dashes_do_not_block_a_real_citation(self):
        ab = 'a biosimilar follow-on of insulin lispro-Humalog\u00ae. Difference \u22120.084 to 0.197.'
        self.assertTrue(cited('follow-on of insulin lispro-Humalog.', ab))      # dropped the (R) symbol
        self.assertTrue(cited('Difference -0.084 to 0.197', ab))              # minus sign typed as hyphen
        self.assertFalse(cited('follow-on of insulin glargine', ab))          # different words still fail
        self.assertFalse(cited('', ab))


class Score(unittest.TestCase):
    def test_targets(self):
        rows = ([{'label': 'true', 'origin': 'gold', 'category': 'true', 'sources': [], 'status': 'VERIFIED',
                  'stage': 'model'}] * 9
                + [{'label': 'true', 'origin': 'gold', 'category': 'true', 'sources': [], 'status': 'PARTIAL',
                    'stage': 'model'}]
                + [{'label': 'false', 'origin': 'planted', 'category': 'outcome_reversed', 'sources': [],
                    'status': 'CONTRADICTED', 'stage': 'model'}]
                + [{'label': 'false', 'origin': 'real_error', 'category': 'made_up', 'sources': ['sonnet:p4:test'],
                    'status': 'VERIFIED', 'stage': 'model'}])
        m = score(rows, {}, 'test')
        self.assertAlmostEqual(m['T4_true_verified'], 0.9)
        self.assertEqual(m['T3_reversal_caught'], 1.0)
        self.assertEqual(m['sonnet_test_errors_still_verified'], 1)
        self.assertTrue(m['verdict']['T4_true_verified'])


if __name__ == '__main__':
    unittest.main()
