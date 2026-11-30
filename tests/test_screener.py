"""Phase 7 Patient-Fit Screener: label-fact rules on real label sentences (reports/label_mentions_2026-11-20.txt),
product signals, screen rules, the 'safest for this patient' call-out, the interim ranking and the section text."""
import unittest

from switchagent.screener.data import interim_ranking, render
from switchagent.screener.label_facts import facts_from_text, product_signals, sentences
from switchagent.screener.screen import callout, screen, validate

HUMIRA_NOTE = ('NOTE: Instruct patients sensitive to latex not to handle the needle cover of the HUMIRA 40 mg/0.8 mL '
               'Pen and 40 mg/0.8 mL prefilled syringe because it may contain natural rubber latex [see How '
               'Supplied/Storage and Handling ( 16 ) ] .')


def sig(facts_by_signal):
    return [(f['factor'], f['signal']) for f in facts_by_signal]


class TestLabelFacts(unittest.TestCase):
    def check(self, text, want):
        self.assertEqual(sorted(sig(facts_from_text('s', text))), sorted(want), text)

    def test_latex_statements_from_real_labels(self):
        self.check('The needle cover may contain natural rubber latex.', [('latex', 'MENTIONED')])
        self.check('The needle cap contains natural rubber latex.', [('latex', 'MENTIONED')])
        self.check(HUMIRA_NOTE, [('latex', 'MENTIONED')])
        self.check('The black needle cover is not made with natural rubber latex.', [('latex', 'EXPLICIT_FREE')])
        self.check('Not made with natural rubber latex.', [('latex', 'EXPLICIT_FREE')])
        self.check('The needle cover is not manufactured from natural rubber latex.', [('latex', 'EXPLICIT_FREE')])
        self.check('The AMJEVITA prefilled syringe and prefilled SureClick autoinjector are not made with natural '
                   'rubber latex.', [('latex', 'EXPLICIT_FREE')])
        self.check('ADMELOG is latex free.', [('latex', 'EXPLICIT_FREE')])

    def test_rubber_stopper_is_not_latex(self):
        self.check('Insert the syringe needle into the vial through the center of the rubber stopper and direct the '
                   'stream of Sterile Water for Injection, USP, to the glass wall of the vial.', [])
        self.check('Remove plastic flip off cap from vial and disinfect the rubber stopper.', [])

    def test_excipients(self):
        self.check('Each 0.8 mL of HADLIMA contains adalimumab-bwwd (40 mg), citric acid monohydrate (0.544 mg), '
                   'polysorbate 20 (0.64 mg), sodium citrate dihydrate (1.6 mg), sorbitol (20 mg), and Water for '
                   'Injection, USP.', [('polysorbate_20', 'MENTIONED'), ('sorbitol', 'MENTIONED')])
        self.check('Each single-dose vial contains 100 mg infliximab, polysorbate 80 (0.5 mg), and sucrose (500 mg).',
                   [('polysorbate_80', 'MENTIONED')])
        self.check('polysorbate 80, NF;', [('polysorbate_80', 'MENTIONED')])
        self.check('The vial also contains polysorbate 20 (20 mcg).', [('polysorbate_20', 'MENTIONED')])
        self.check('This product does not contain polysorbate 80.', [('polysorbate_80', 'EXPLICIT_FREE')])

    def test_decimal_points_do_not_split_sentences(self):
        spans = list(sentences(HUMIRA_NOTE + ' The black needle cover is not made with natural rubber latex.'))
        self.assertEqual(len(spans), 2)
        f = facts_from_text('dosage', HUMIRA_NOTE)
        self.assertEqual(f[0]['quote'], HUMIRA_NOTE)

    def test_quotes_are_exact_and_windowed(self):
        long = ('80 mg/0.8 mL single-dose prefilled Pen with a fixed 29 gauge needle Carton of 2 NDC 61314-454-20 '
                * 4) + 'the needle cap is not made with natural rubber latex ' + ('Carton of 3 NDC 61314-454-36 ' * 6)
        f = facts_from_text('how_supplied', long)
        self.assertEqual(sig(f), [('latex', 'EXPLICIT_FREE')])
        self.assertIn(f[0]['quote'], long)
        self.assertLessEqual(len(f[0]['quote']), 320)
        self.assertIn('not made with natural rubber latex', f[0]['quote'])

    def test_product_signals(self):
        humira = facts_from_text('d', HUMIRA_NOTE) + facts_from_text(
            'h', 'The black needle cover is not made with natural rubber latex.')
        s = product_signals(humira, True)
        self.assertEqual(s['latex']['signal'], 'MIXED')
        self.assertEqual(s['sorbitol']['signal'], 'NOT_MENTIONED')
        self.assertEqual(product_signals([], False)['latex']['signal'], 'UNKNOWN')


def product(name, role='alternative', routes=('Subcutaneous',), **signals):
    sigs = {k: {'signal': 'NOT_MENTIONED', 'quotes': []} for k in ('latex', 'polysorbate_80', 'polysorbate_20',
                                                                     'sorbitol')}
    for k, v in signals.items():
        sigs[k] = {'signal': v, 'quotes': [{'signal': v, 'section': 'how_supplied', 'quote': f'{name} {k} {v}'}]}
    return {'name': name, 'role': role, 'routes': list(routes), 'signals': sigs, 'has_label': True}


PRODUCTS = [product('Humira', 'reference', latex='MIXED', polysorbate_80='MENTIONED'),
            product('Yuflyma', polysorbate_80='MENTIONED'),
            product('Simlandi', latex='EXPLICIT_FREE', polysorbate_80='MENTIONED'),
            product('Cyltezo', latex='MENTIONED', polysorbate_80='MENTIONED'),
            product('Hadlima', polysorbate_20='MENTIONED', sorbitol='MENTIONED'),
            {**product('Nolabel'), 'signals': {k: {'signal': 'UNKNOWN', 'quotes': []} for k in
                                               ('latex', 'polysorbate_80', 'polysorbate_20', 'sorbitol')},
             'has_label': False}]


class TestScreen(unittest.TestCase):
    def status(self, factors):
        return {n: v['status'] for n, v in screen(PRODUCTS, factors)['products'].items()}

    def test_latex(self):
        self.assertEqual(self.status({'allergies': ['latex']}),
                         {'Humira': 'REVIEW', 'Yuflyma': 'REVIEW', 'Simlandi': 'CLEARS', 'Cyltezo': 'FLAGGED',
                          'Hadlima': 'REVIEW', 'Nolabel': 'UNKNOWN'})

    def test_two_allergies_take_the_worst(self):
        st = self.status({'allergies': ['latex', 'polysorbate_80']})
        self.assertEqual(st['Simlandi'], 'FLAGGED')
        self.assertEqual(st['Hadlima'], 'REVIEW')

    def test_prior_reaction(self):
        st = self.status({'prior_reaction': 'HUMIRA'})
        self.assertEqual(st['Humira'], 'FLAGGED')
        self.assertTrue(all(v == 'REVIEW' for k, v in st.items() if k != 'Humira'))
        r = screen(PRODUCTS, {'prior_reaction': 'Enbrel'})
        self.assertIn('not one of this drug', r['note'])

    def test_setting(self):
        iv = [product('Remicade', 'reference', routes=('Intravenous',)), product('Inflectra', routes=('Intravenous',))]
        st = {n: v['status'] for n, v in screen(iv, {'setting': 'home_self_injection'})['products'].items()}
        self.assertEqual(st, {'Remicade': 'REVIEW', 'Inflectra': 'REVIEW'})
        st = {n: v['status'] for n, v in screen(iv, {'setting': 'infusion_center'})['products'].items()}
        self.assertEqual(st, {'Remicade': 'CLEARS', 'Inflectra': 'CLEARS'})

    def test_no_factors(self):
        r = screen(PRODUCTS, {})
        self.assertFalse(r['screened'])
        self.assertIn('population-level', r['note'])

    def test_validation_fixed_vocabulary(self):
        for bad in ({'allergies': ['peanut']}, {'name': 'J. Doe'}, {'setting': 'hospital ward 4'},
                    {'prior_reaction': 'x' * 80}):
            with self.assertRaises(ValueError):
                validate(bad)
        self.assertEqual(validate({'allergies': ['latex', 'latex']})['allergies'], ['latex'])

    def test_callout_safest_for_patient(self):
        r = screen(PRODUCTS, {'allergies': ['latex']})
        co = callout(r, ['Yuflyma', 'Cyltezo', 'Simlandi'], 'test ranking')
        self.assertEqual(co['best_overall'], 'Yuflyma')
        self.assertEqual(co['best_for_patient'], 'Simlandi')
        self.assertIn('Safest for this patient: Simlandi', co['callout'])
        self.assertIn('#3 of 3', co['callout'])
        self.assertEqual(co['cannot_recommend'], ['Cyltezo'])

    def test_callout_none_clears(self):
        r = screen(PRODUCTS, {'allergies': ['polysorbate_80']})
        co = callout(r, ['Yuflyma', 'Simlandi', 'Cyltezo'])
        self.assertIsNone(co['best_for_patient'])
        self.assertIn('No ranked alternative clears', co['callout'])
        self.assertEqual(co['cannot_recommend'], ['Cyltezo', 'Simlandi', 'Yuflyma'])

    def test_no_callout_when_leader_clears(self):
        r = screen(PRODUCTS, {'allergies': ['latex']})
        co = callout(r, ['Simlandi', 'Yuflyma'])
        self.assertEqual((co['best_for_patient'], co['callout']), ('Simlandi', None))

    def test_flagged_never_best_for_patient(self):
        r = screen(PRODUCTS, {'allergies': ['latex']})
        co = callout(r, ['Cyltezo'])
        self.assertIsNone(co['best_for_patient'])


class TestRankingAndRender(unittest.TestCase):
    def test_interim_ranking(self):
        savings = {'results': [{'alternative': 'Yuflyma', 'per_patient_year_at_benchmark': 64049},
                               {'alternative': 'Yuflyma (unbranded adalimumab, CELLTRION USA)',
                                'per_patient_year_at_benchmark': 74788},
                               {'alternative': 'Simlandi', 'per_patient_year_at_benchmark': 74600},
                               {'alternative': 'Hadlima', 'per_patient_year_at_benchmark': 74470}]}
        self.assertEqual(interim_ranking(savings, PRODUCTS),
                         ['Yuflyma', 'Simlandi', 'Hadlima', 'Cyltezo', 'Nolabel'])
        lip = [{'name': 'LIPITOR', 'role': 'reference'}, {'name': 'generic', 'role': 'alternative'}]
        self.assertEqual(interim_ranking({'results': [{'alternative': 'generic 10 mg',
                                                       'per_patient_year_at_benchmark': 4876}]}, lip), ['generic'])

    def test_render(self):
        r = screen(PRODUCTS, {'allergies': ['latex']})
        text = render(r, callout(r, ['Yuflyma', 'Simlandi']), PRODUCTS)
        self.assertTrue(text.startswith('**Patient fit**'))
        self.assertIn('Cyltezo: **FLAGGED**', text)
        self.assertIn('never "safe"', text)
        self.assertIn('No label loaded (UNKNOWN): Nolabel', text)
        self.assertIn('Safest for this patient: Simlandi', text)
        self.assertIn('Humira (current/reference): **REVIEW**', text)


if __name__ == '__main__':
    unittest.main()
