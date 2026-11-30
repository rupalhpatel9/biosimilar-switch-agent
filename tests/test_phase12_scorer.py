"""D26: the Phase 12 fact scorer reads product names with added text, unbranded generics and a cut-off answer.
  .venv/bin/python -m pytest tests/test_phase12_scorer.py -q
"""
import importlib.util
import unittest
from pathlib import Path

_p = Path(__file__).resolve().parents[1] / 'scripts' / 'evaluation' / 'phase12.py'
_spec = importlib.util.spec_from_file_location('phase12', _p)
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)


def truth(names, inter=False):
    return {'products': {k: {'active': True, 'interchangeable': inter} for k in names}, 'prices': {}}


class TestScorer(unittest.TestCase):
    def test_name_with_added_text_matches(self):
        stated = {'products': {'Inflectra (infliximab-dyyb)': {'active': True, 'interchangeable': False},
                               'Unbranded infliximab (Janssen)': {'active': True, 'interchangeable': False}}}
        r = P.fact_score(stated, truth(['Inflectra', 'Avsola']), 'infliximab')
        self.assertEqual(r['missing'], ['Avsola'])
        self.assertEqual(r['made_up'], ['Unbranded infliximab (Janssen)'])
        self.assertEqual(r['correct'], 3)

    def test_wrong_flag_still_wrong(self):
        stated = {'products': {'Cyltezo (adalimumab-adbm), unbranded': {'active': True, 'interchangeable': False}}}
        r = P.fact_score(stated, truth(['Cyltezo'], inter=True), 'adalimumab')
        self.assertIn('Cyltezo interchangeable', r['wrong'])

    def test_unbranded_generic(self):
        stated = {'products': {'Atorvastatin calcium tablets (generic, AB-rated)': {'active': True,
                                                                                    'interchangeable': True}}}
        r = P.fact_score(stated, {'products': {None: {'active': True, 'interchangeable': True}}}, 'atorvastatin')
        self.assertEqual((r['missing'], r['made_up'], r['correct']), ([], [], 3))

    def test_exact_names_unchanged(self):
        stated = {'products': {'Hyrimoz': {'active': True, 'interchangeable': True}}}
        r = P.fact_score(stated, truth(['Hyrimoz'], inter=True))
        self.assertEqual(r['accuracy'], 1.0)

    def test_unnamed_generic_matches_itself(self):
        t = {'products': {None: {'active': True, 'interchangeable': True}}, 'prices': {None: 1.0}}
        r = P.fact_score(t, t, 'atorvastatin')
        self.assertEqual((r['correct'], r['slots'], r['missing'], r['made_up']), (4, 4, [], []))

    def test_cut_off_answer(self):
        raw = '{"alternatives": [{"name": "Wezlana (x)", "note": "a ] in \\"text\\""}], "recommendation": {"level": "CON'
        self.assertEqual(P.lenient_alternatives(raw)['alternatives'][0]['name'], 'Wezlana (x)')
        self.assertIsNone(P.lenient_alternatives('{"alternatives": [{"name": "Wez'))


if __name__ == '__main__':
    unittest.main()
