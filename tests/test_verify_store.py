"""Offline tests for Verifier storage and next actions (4.6-4.7), with a fake database and a fake model.

  .venv/bin/python -m unittest tests.test_verify_store -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.verify import store  # noqa: E402

ABSTRACT = ('Patients on infliximab originator were randomised to continue or to switch to CT-P13 treatment. '
            '482 patients were enrolled and randomised. Switching to CT-P13 was not inferior to continued treatment.')
FIELDS = {'population_size': {'value': 482, 'quote': '482 patients were enrolled and randomised'},
          'switch_to': {'value': 'CT-P13', 'quote': 'to switch to CT-P13 treatment'},
          'funding_source': {'value': 'not reported', 'quote': None}}
ITEM = {'extraction_id': 7, 'doc_id': 1, 'study_id': 'PMID:1', 'title': 't', 'text': ABSTRACT,
        'families': ['infliximab'], 'fields': FIELDS}


class FakeDB:
    def __init__(self):
        self.rows = []

    def query(self, sql, params=None):
        if sql.startswith('SELECT extraction_id'):
            return [r for r in self.rows if r['extraction_id'] in params[0]]
        if sql.startswith('INSERT INTO evidence.verification'):
            self.rows.append({'extraction_id': params[0], 'field': params[2], 'status': params[5],
                              'stage': params[6], 'reason': params[7], 'deciding_words': params[8],
                              'flags': json.loads(params[9]), 'next_action': params[10], 'created_at': None})
            return [{'?column?': 1}]
        raise AssertionError(sql)


class FakeBackend:
    name, model = 'fake', 'fake-model'

    def __init__(self):
        self.calls = 0

    def generate(self, system, messages, schema):
        self.calls += 1
        ids = schema['properties']['results']['items']['properties']['claim_id']['enum']
        words = {'PMID:1:population_size': '482 patients were enrolled and randomised',
                 'PMID:1:switch_to': 'switch to CT-P13 treatment'}
        rows = [{'claim_id': i, 'reason': 'stated', 'deciding_words': words[i], 'status': 'VERIFIED'} for i in ids]
        return {'text': json.dumps({'results': rows}), 'input_tokens': 10, 'output_tokens': 5}


class Store(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        store.db.query = self.db.query            # the module's db handle, replaced for the test

    def test_verify_store_then_reuse(self):
        fb = FakeBackend()
        a = store.verify_studies([ITEM], fb)
        v = a['by_extraction'][7]
        self.assertEqual(set(v), {'population_size', 'switch_to'})        # 'not reported' makes no claim
        self.assertEqual(v['population_size']['status'], 'VERIFIED')
        self.assertEqual(v['population_size']['next_action'], 'accept')
        self.assertEqual(len(self.db.rows), 2)
        calls = fb.calls
        b = store.verify_studies([ITEM], fb)                                # second time: from storage, no calls
        self.assertEqual(b['reused'], 1)
        self.assertEqual(fb.calls, calls)
        self.assertEqual(b['by_extraction'][7]['switch_to']['origin'], 'stored')

    def test_next_action(self):
        self.assertEqual(store.next_action('CONTRADICTED'), 'drop_and_flag')
        self.assertEqual(store.next_action('PARTIAL'), 'show_with_qualifier')
        self.assertEqual(store.next_action('UNSUPPORTED', ['verifier_could_not_cite']), 'pharmacist_review')
        self.assertEqual(store.next_action('NOT_FOUND'), 'recheck_source')


if __name__ == '__main__':
    unittest.main()
