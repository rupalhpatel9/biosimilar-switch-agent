"""Phase 12.2 offline tests: D20 (one definition of a product's switching study) and D17 (operational conditions by
code). Built before any Phase 12 run; their effect is judged on the held-out drug only.

  .venv/bin/python -m pytest tests/test_phase12_fixes.py -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.synthesizer import critic as K  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack  # noqa: E402
from switchagent.synthesizer.operational import operational_conditions, patient_conditions  # noqa: E402
from switchagent.synthesizer.product_score import score_products  # noqa: E402
from tests.test_synthesizer_claims_score import design, infliximab_session, study  # noqa: E402


def no_outcome(sid, switch_to, des):
    s = study(sid, switch_to, 'PASS', des)
    del s['fields']['outcome']
    return s


class TestD20(unittest.TestCase):
    def scores(self, extra):
        s = infliximab_session()
        s._studies.update(extra)
        return {r['product']: r for r in score_products(build_claim_pack(s))}

    def test_switching_study_without_outcome_counts_weakly(self):
        base = self.scores({})
        self.assertEqual(base['Renflexis']['components']['evidence'], 20.0 * 0.75)    # SB2 RCT, PARTIAL outcome
        r = self.scores({'PMID:7': no_outcome('PMID:7', 'Avsola', design('observational', 1))})
        self.assertIn('PMID:7', r['Avsola']['credited_studies'])
        self.assertEqual(r['Avsola']['components']['evidence'], 8 * 0.25)              # descriptive: 0.25
        self.assertNotIn('evidence gap', r['Avsola']['labels'])

    def test_descriptive_study_adds_no_bonus_to_a_product_with_outcomes(self):
        before = self.scores({})['Inflectra']['components']['evidence']
        after = self.scores({'PMID:8': no_outcome('PMID:8', 'CT-P13', design('observational', 1))})
        self.assertEqual(after['Inflectra']['components']['evidence'], before)
        self.assertIn('PMID:8', after['Inflectra']['credited_studies'])

    def test_critic_cap_follows_the_product_score(self):
        ctx = {'products': [{'product': 'Inflectra', 'credited_studies': ['PMID:28502609']},
                            {'product': 'Avsola', 'credited_studies': []}], 'claims': {}}
        self.assertIsNone(K.evidence_cap({'product': 'Inflectra'}, ctx))
        self.assertEqual(K.evidence_cap({'product': 'Avsola'}, ctx), 1)
        self.assertIsNone(K.evidence_cap({'product': None}, ctx))
        self.assertIn('not reported', K.product_evidence_line(
            {'products': [{'product': 'Avsola', 'credited_studies': ['PMID:7']}],
             'claims': {'C1': {'id': 'C1', 'kind': 'study_design', 'study_id': 'PMID:7', 'design': 'observational'}}},
            'Avsola'))


def ctx_for(path, rules=(), mode=None, product='Inflectra'):
    claims = {f'C{i}': {'id': f'C{i}', 'kind': 'state_rule', 'rule': r} for i, r in enumerate(rules, 1)}
    claims['C90'] = {'id': 'C90', 'kind': 'savings', 'source': 'part_b (payment limit)'}
    claims['C91'] = {'id': 'C91', 'kind': 'regulatory', 'subject': product, 'assertion': 'interchangeable'}
    claims['C92'] = {'id': 'C92', 'kind': 'regulatory', 'assertion': 'ab_rated_generic'}
    return {'drug': {'path': path}, 'claims': claims, 'products': [{'product': product, 'mode': mode}]}


NY = {'state': 'NY', 'substitution': 'mandatory', 'notice_days': 5, 'prescriber_can_block': True, 'patient_can_refuse': False}
FL = {'state': 'FL', 'substitution': 'permitted', 'prescriber_can_block': True, 'patient_can_refuse': True}


class TestD17(unittest.TestCase):
    def test_pharmacy_substitution_lists_each_state(self):
        ops = operational_conditions(ctx_for('biologic', [NY, FL], 'pharmacy_substitution', 'Cyltezo'),
                                     {'product': 'Cyltezo', 'mode': 'pharmacy_substitution'},
                                     [{'name': 'Cyltezo', 'routes': ['SUBCUTANEOUS']}])
        t = {o['what']: o for o in ops}
        self.assertIn('NY: substitution mandatory, notify the prescriber within 5 days, prescriber can block',
                      t['state_rules']['text'])
        self.assertIn('FL: substitution permitted, prescriber can block, patient can refuse', t['state_rules']['text'])
        self.assertEqual(t['state_rules']['claims'], ['C1', 'C2'])
        self.assertIn('device training', t['presentation']['text'])
        self.assertIn('confirm the net cost', t['net_cost']['text'])

    def test_prescriber_led_and_routes(self):
        ops = operational_conditions(ctx_for('biologic', [NY]), {'product': 'Inflectra', 'mode': 'prescriber_led'},
                                     [{'name': 'Inflectra', 'routes': ['INTRAVENOUS']}])
        t = {o['what']: o['text'] for o in ops}
        self.assertIn('Prescriber-led switch', t['prescriber_led'])
        self.assertNotIn('state_rules', t)
        self.assertIn('infusion order sets', t['presentation'])
        both = operational_conditions(ctx_for('biologic', product='Wezlana'), {'product': 'Wezlana', 'mode': 'x'},
                                      [{'name': 'Wezlana', 'routes': ['INTRAVENOUS', 'SUBCUTANEOUS']}])
        self.assertIn('intravenous vial and subcutaneous', next(o['text'] for o in both if o['what'] == 'presentation'))

    def test_small_molecule(self):
        ops = operational_conditions(ctx_for('small_molecule', [NY], product='generic'), {'product': 'generic'})
        t = {o['what']: o['text'] for o in ops}
        self.assertIn('same strength and dosage form', t['same_product'])
        self.assertIn('dispense-as-written', t['same_product'])
        self.assertIn('generic substitution rule', t['state_rules'])
        self.assertEqual(operational_conditions(ctx_for('biologic'), None), [])

    def test_latex_free_presentation_for_mixed_labels(self):
        screen = {'products': {'Humira': {'checks': [{'factor': 'latex', 'signal': 'MIXED'}]},
                               'Simlandi': {'checks': [{'factor': 'latex', 'signal': 'EXPLICIT_FREE'}]}}}
        self.assertIn('latex-free presentation', patient_conditions(screen, 'Humira')[0]['text'])
        self.assertEqual(patient_conditions(screen, 'Simlandi'), [])

    def test_dossier_carries_the_conditions(self):
        from tests.test_synthesizer_dossier import TestPipeline
        t = TestPipeline()
        _, d, _ = t.run_synth()
        ops = d['recommendation']['operational_conditions']
        self.assertTrue(any(o['what'] == 'net_cost' for o in ops))
        self.assertTrue(any(o['what'] == 'prescriber_led' for o in ops))


if __name__ == '__main__':
    unittest.main()
