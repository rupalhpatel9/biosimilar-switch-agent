"""D23-D25 (2026-11-21, after the Phase 12 held-out run): product codes, the RECOMMEND rule, IV induction.
  .venv/bin/python -m pytest tests/test_phase12b_fixes.py -q
"""
import unittest

from switchagent import product_codes as PC
from switchagent.synthesizer import safety as S
from switchagent.synthesizer.operational import operational_conditions

USTEKINUMAB = ['Wezlana', 'Selarsdi', 'Pyzchiva', 'Otulfi', 'Imuldosa', 'Yesintek', 'Steqeyma', 'Starjemza']


def tree(best):
    return {'outcome': 'SELECTED', 'best': best, 'tree': [best], 'depth_reached': 3}


class TestD23Codes(unittest.TestCase):
    def test_every_ustekinumab_biosimilar_has_codes(self):
        self.assertEqual(PC.missing(USTEKINUMAB), [])
        for b in USTEKINUMAB:
            self.assertGreater(len(PC.names_for(b)), 1, b)

    def test_codes_match_as_written_in_abstracts(self):
        n = PC.names_for('Wezlana', 'ustekinumab-auub')
        self.assertEqual(PC.mentions('Patients switched from ustekinumab to ABP-654 at week 28', n), ['ABP-654'])
        self.assertEqual(PC.mentions('transition to SB17 (n=100)', PC.names_for('Pyzchiva')), ['SB17'])
        self.assertEqual(PC.mentions('BMAB1200 versus reference', PC.names_for('Yesintek')), ['BMAB1200'])
        self.assertEqual(PC.mentions('CT-P431 is another product', PC.names_for('Steqeyma')), [])

    def test_missing_flags_unknown_products(self):
        self.assertEqual(PC.missing(['Wezlana', 'Newbrand', 'Inflectra']), ['Newbrand'])


class TestD24Level(unittest.TestCase):
    def ctx(self, credited):
        return {'drug': {'path': 'biologic', 'family': 'ustekinumab'},
                'products': [{'product': 'Pyzchiva', 'mode': 'pharmacy_substitution', 'labels': [],
                              'credited_studies': credited}]}

    def test_interchangeable_without_own_study_is_conditional(self):
        lvl, why = S.recommendation_level(tree({'product': 'Pyzchiva', 'node_id': 'A'}), self.ctx([]))
        self.assertEqual(lvl, 'CONDITIONAL')
        self.assertIn('class-level', why[0])

    def test_interchangeable_with_own_study_is_recommend(self):
        self.assertEqual(S.recommendation_level(tree({'product': 'Pyzchiva', 'node_id': 'A'}),
                                                self.ctx(['PMID:1'])), ('RECOMMEND', []))

    def test_generics_unchanged(self):
        ctx = {'drug': {'path': 'small_molecule'}, 'products': [{'product': 'AB-rated generic atorvastatin',
                                                                  'mode': 'pharmacy_substitution', 'labels': []}]}
        self.assertEqual(S.recommendation_level(tree({'product': 'AB-rated generic atorvastatin', 'node_id': 'G'}),
                                                ctx)[0], 'RECOMMEND')


class TestD25Induction(unittest.TestCase):
    def ctx(self, family):
        return {'drug': {'path': 'biologic', 'family': family}, 'claims': {}, 'products': []}

    def test_ustekinumab_gets_iv_induction_condition(self):
        out = operational_conditions(self.ctx('ustekinumab'), {'product': 'Pyzchiva', 'mode': 'prescriber_led'})
        ind = [c for c in out if c['what'] == 'induction_form']
        self.assertEqual(len(ind), 1)
        self.assertIn('intravenous vial', ind[0]['text'])
        self.assertIn('Pyzchiva', ind[0]['text'])

    def test_other_families_unchanged(self):
        out = operational_conditions(self.ctx('adalimumab'), {'product': 'Hyrimoz', 'mode': 'prescriber_led'})
        self.assertFalse([c for c in out if c['what'] == 'induction_form'])


if __name__ == '__main__':
    unittest.main()
