"""Phase 8.6 safety outputs on hand-made trees (no model).

  .venv/bin/python -m pytest tests/test_synthesizer_safety.py -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.synthesizer import safety as S  # noqa: E402


def n(nid, product, w, risk, ev=4, status='kept', scope='switch_all'):
    return {'node_id': nid, 'level': 3, 'product': product, 'scope': scope, 'decision': f'{scope} → {product}',
            'weighted': w, 'status': status,
            'scores': {'evidence': ev, 'regulatory': 3, 'savings': 1, 'risk': risk, 'gaps': 5}}


CTX = {'drug': {'path': 'biologic'}, 'products': [
    {'product': 'Inflectra', 'score': 64.3, 'mode': 'prescriber_led', 'labels': ['not interchangeable']},
    {'product': 'Renflexis', 'score': 59.0, 'mode': 'prescriber_led', 'labels': ['not interchangeable']}]}


def tree(nodes, outcome='SELECTED', **kw):
    best = next((x for x in nodes if x['status'] == 'selected'), None)
    return dict({'outcome': outcome, 'best': best, 'tree': nodes, 'depth_reached': 3, 'tied_with_best': [],
                 'defer_reasons': []}, **kw)


class TestSafety(unittest.TestCase):
    def test_sensitivity_weights_sum_to_one(self):
        w = S.sensitivity_weights()
        self.assertAlmostEqual(sum(w.values()), 1.0, places=3)
        self.assertEqual((w['risk'], w['evidence']), (0.4, 0.225))

    def test_lowest_risk_and_flip(self):
        a = n('A', 'Renflexis', 3.3, 3, ev=5, status='selected')
        b = n('B', 'Inflectra', 3.2, 5, ev=3)
        out = S.safety_outputs(tree([a, b]), CTX)
        self.assertEqual(out['lowest_risk']['node_id'], 'B')
        self.assertTrue(out['sensitivity']['flips'])                 # risk at 40% favours B
        self.assertEqual(out['sensitivity']['winner'], 'B')
        self.assertTrue(out['population_only'])
        self.assertIsNone(out['best_for_patient'])

    def test_levels(self):
        a = n('A', 'Renflexis', 3.3, 3, status='selected')
        lvl, why = S.recommendation_level(tree([a]), CTX)
        self.assertEqual(lvl, 'CONDITIONAL')
        self.assertIn('not designated interchangeable', why[0])
        ctx = {'drug': {'path': 'biologic'}, 'products': [{'product': 'Renflexis', 'score': 85,
                                                           'mode': 'pharmacy_substitution', 'labels': [],
                                                           'credited_studies': ['PMID:29042358']}]}
        self.assertEqual(S.recommendation_level(tree([a]), ctx), ('RECOMMEND', []))
        ctx['products'][0]['labels'] = ['risk signal']
        self.assertEqual(S.recommendation_level(tree([a]), ctx)[0], 'CONDITIONAL')
        self.assertEqual(S.recommendation_level(tree([a], outcome='INCOMPLETE', stop='stopped_time'),
                                                {'drug': {'path': 'biologic'}, 'products': []})[0], 'CONDITIONAL')
        self.assertEqual(S.recommendation_level(tree([], outcome='DEFER'), CTX)[0], 'DEFER')
        gen = {'drug': {'path': 'small_molecule'}, 'products': [{'product': 'AB-rated generic atorvastatin',
                                                                  'score': 81, 'mode': 'pharmacy_substitution',
                                                                  'labels': []}]}
        g = n('G', 'AB-rated generic atorvastatin', 3.8, 4, status='selected')
        self.assertEqual(S.recommendation_level(tree([g]), gen), ('RECOMMEND', []))

    def test_best_for_patient_skips_flagged_with_callout(self):
        a = n('A', 'Renflexis', 3.3, 3, status='selected')
        b = n('B', 'Inflectra', 3.2, 4)
        screen = {'screened': True, 'products': {'Renflexis': {'status': 'FLAGGED'}, 'Inflectra': {'status': 'CLEARS'}}}
        p = S.best_for_patient(tree([a, b]), CTX, screen)
        self.assertEqual((p['product'], p['node_id'], p['in_tree']), ('Inflectra', 'B', True))
        self.assertEqual(p['never_for_this_patient'], ['Renflexis'])
        self.assertEqual(p['callout']['safest_for_this_patient'], 'Inflectra')
        self.assertIn('Renflexis (FLAGGED)', p['callout']['gained'])

    def test_unflagged_best_overall_is_best_for_patient_even_if_a_node_scores_higher(self):
        a = n('A', 'Renflexis', 3.2, 4, status='selected')                 # chosen by the tie rule (lower risk)
        b = n('B', 'Inflectra', 3.3, 3)
        screen = {'screened': True, 'products': {'Renflexis': {'status': 'CLEARS'}, 'Inflectra': {'status': 'CLEARS'}}}
        p = S.best_for_patient(tree([a, b]), CTX, screen)
        self.assertEqual((p['node_id'], p['callout']), ('A', None))

    def test_all_kept_flagged_falls_back_to_product_ranking(self):
        a = n('A', 'Renflexis', 3.3, 3, status='selected')
        screen = {'screened': True, 'products': {'Renflexis': {'status': 'FLAGGED'}, 'Inflectra': {'status': 'REVIEW'}}}
        p = S.best_for_patient(tree([a]), CTX, screen)
        self.assertEqual((p['product'], p['in_tree']), ('Inflectra', False))
        self.assertIn('not expanded in the tree', p['note'])

    def test_same_as_best_means_no_callout_and_generic_name_maps(self):
        g = n('G', 'AB-rated generic atorvastatin', 3.8, 4, status='selected')
        ctx = {'drug': {'path': 'small_molecule'}, 'products': [{'product': 'AB-rated generic atorvastatin',
                                                                  'score': 81, 'mode': 'pharmacy_substitution',
                                                                  'labels': []}]}
        p = S.best_for_patient(tree([g]), ctx, {'screened': True, 'products': {'generic': {'status': 'CLEARS'}}})
        self.assertEqual((p['fit_status'], p['callout']), ('CLEARS', None))


if __name__ == '__main__':
    unittest.main()
