"""Phase 8.0: D1 product-code synonyms, D9 one design per study, D14 calculator figures. Offline, hand-worked cases.

  .venv/bin/python -m pytest tests/test_phase8_prework.py -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent import product_codes as pc  # noqa: E402
from switchagent.calculator.savings import SWITCH_BACK_DEFINITION, scenarios  # noqa: E402
from switchagent.extract.design import resolve_design  # noqa: E402
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.orchestrator.session import Session  # noqa: E402
from tests.test_orchestrator_tools import Fake  # noqa: E402

PARAMS = {'patients': 100, 'conversion_rates': [0.5, 0.75, 0.9], 'contract_discounts': [0.0, 0.1, 0.2, 0.3],
          'switch_back': []}


class TestProductCodes(unittest.TestCase):
    def test_names_include_codes_eu_names_and_suffix(self):
        self.assertEqual(pc.names_for('Renflexis', 'infliximab-abda'), ['Renflexis', 'SB2', 'Flixabi', 'infliximab-abda'])
        self.assertEqual(pc.names_for('Lipitor', 'atorvastatin'), ['Lipitor'])           # no suffix, no codes
        self.assertEqual(pc.names_for('INFLECTRA')[:2], ['INFLECTRA', 'CT-P13'])          # FDA casing
        self.assertEqual(pc.names_for('Lantus', 'insulin glargine'), ['Lantus'])
        self.assertEqual(pc.names_for('Semglee', 'insulin glargine-yfgn')[-1], 'insulin glargine-yfgn')

    def test_code_spelling_variants(self):
        n = pc.names_for('Avsola', 'infliximab-axxq')
        for text in ('ABP 710', 'ABP-710', 'abp710', 'Infliximab-AXXQ', '(Avsola)'):
            self.assertTrue(pc.mentions(f'patients switched to {text} at week 0', n), text)

    def test_no_match_inside_longer_codes_or_words(self):
        n = pc.names_for('Renflexis', 'infliximab-abda')
        for text in ('SB25 was studied', 'CSB2X', 'renflexisvariant'):
            self.assertEqual(pc.mentions(text, n), [], text)
        self.assertEqual(pc.mentions('CT-P131 trial', pc.names_for('Inflectra')), [])
        self.assertEqual(pc.mentions('SB2-treated patients', n), ['SB2'])

    def test_product_studies_orders_by_design_and_flags_unnamed(self):
        docs = [{'study_id': 'PMID:1', 'title': 'Switch to CT-P13', 'text': 'observational cohort', 'design': 'other',
                 'year': '2020'},
                {'study_id': 'PMID:2', 'title': 'NOR-SWITCH', 'text': 'randomised to CT-P13 or originator',
                 'design': 'rct', 'year': '2017'},
                {'study_id': 'PMID:3', 'title': 'SB2 transition', 'text': 'switched to SB2', 'design': 'trial',
                 'year': '2018'}]
        out = pc.product_studies(docs, [{'brand': 'Inflectra', 'proper_name': 'infliximab-dyyb'},
                                        {'brand': 'Renflexis', 'proper_name': 'infliximab-abda'},
                                        {'brand': 'Avsola', 'proper_name': 'infliximab-axxq'}])
        self.assertEqual([s['study_id'] for s in out['Inflectra']['studies']], ['PMID:2', 'PMID:1'])   # RCT first
        self.assertEqual(out['Renflexis']['n_studies'], 1)
        self.assertEqual(out['Avsola']['flag'], 'LOW_RELEVANCE')
        self.assertIsNone(out['Inflectra']['flag'])


class TestDesign(unittest.TestCase):
    def test_verified_extractor_design_wins_and_conflict_is_flagged(self):
        d = resolve_design('observational', 'VERIFIED', 'rct')               # PMID:33070332's case
        self.assertEqual((d['design'], d['source'], d['tier']), ('observational', 'extractor', 1))
        self.assertEqual(d['conflict'], {'extractor': 'observational', 'extractor_verdict': 'VERIFIED',
                                         'pubmed_type': 'rct'})

    def test_partial_keeps_extractor_with_qualifier(self):
        d = resolve_design('RCT', 'PARTIAL', 'rct', 'open-label re-randomization at week 24')
        self.assertEqual((d['design'], d['partial'], d['conflict']), ('rct', True, None))
        self.assertEqual(d['qualifier'], 'open-label re-randomization at week 24')

    def test_unsupported_falls_back_to_pubmed_tag(self):
        d = resolve_design('RCT', 'UNSUPPORTED', 'trial')
        self.assertEqual((d['design'], d['source']), ('trial', 'pubmed_type'))
        self.assertIsNotNone(d['conflict'])                                   # tiers 3 vs 2 differ

    def test_same_tier_is_not_a_conflict_and_nothing_known_is_other(self):
        self.assertIsNone(resolve_design('extension', 'VERIFIED', 'trial')['conflict'])
        self.assertIsNone(resolve_design('registry', 'VERIFIED', 'other')['conflict'])  # PubMed 'other' says nothing
        self.assertEqual(resolve_design(None, None, 'other')['design'], 'other')
        self.assertEqual(resolve_design('not reported', None, None)['tier'], 0)


class TestCalculatorFigures(unittest.TestCase):
    def test_per_patient_year_figures(self):
        r = scenarios({'low': 80, 'mid': 84, 'high': 86}, {'low': 10, 'mid': 12.5, 'high': 15}, 1040, PARAMS)
        self.assertEqual(r['reference_cost_per_patient_year'], 87360.0)       # 1040 x 84
        self.assertEqual(r['alternative_cost_per_patient_year'], 13000.0)     # 1040 x 12.5
        by = {x['discount']: x['savings'] for x in r['per_patient_year_by_discount']}
        self.assertEqual(by[0.0], 74360.0)                                    # 1040 x (84 - 12.5)
        self.assertEqual(by[0.3], 78260.0)                                    # 1040 x (84 - 8.75)

    def test_alternative_costs_more_negative_saving(self):
        r = scenarios({'low': 3, 'mid': 3, 'high': 3}, {'low': 3.5, 'mid': 3.5, 'high': 3.5}, 2000, PARAMS)
        by = {x['discount']: x['savings'] for x in r['per_patient_year_by_discount']}
        self.assertEqual(by[0.0], -1000.0)                                    # 2000 x (3 - 3.5)
        self.assertEqual(by[0.2], 400.0)                                      # 2000 x (3 - 2.8)

    def test_switch_back_definition_says_proxy(self):
        self.assertIn('proxy', SWITCH_BACK_DEFINITION)


class TestToolsUseTheFixes(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.s = Session('Is it safe to switch from Remicade to a biosimilar?')
        self.d = self.f.deps()
        self.seen = []

        def product_evidence(family, products):
            self.seen.append((family, [p['brand'] for p in products]))
            return {p['brand']: {'n_studies': 1 if p['brand'] == 'Inflectra' else 0,
                                 'studies': [{'study_id': 'PMID:28502609'}] if p['brand'] == 'Inflectra' else [],
                                 'flag': None if p['brand'] == 'Inflectra' else 'LOW_RELEVANCE'} for p in products}
        self.d.product_evidence = product_evidence

    def call(self, _tool, **args):
        return T.call_tool(self.s, self.d, _tool, args)

    def test_gather_evidence_adds_product_evidence_once(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('gather_evidence')
        self.assertEqual(self.seen, [('infliximab', ['Avsola', 'Inflectra', 'Renflexis'])])   # active only
        self.assertEqual(o['product_evidence']['Inflectra'], {'n_studies': 1, 'top': ['PMID:28502609']})
        self.assertEqual(o['product_evidence']['Avsola']['flag'], 'LOW_RELEVANCE')
        self.assertEqual(self.s.evidence['product_evidence']['counts'],
                         {'Avsola': 0, 'Inflectra': 1, 'Renflexis': 0})
        self.call('gather_evidence', indications=['uc'])
        self.assertEqual(len(self.seen), 1)                                   # computed once per run

    def test_product_lookup_failure_is_a_gap(self):
        def boom(family, products):
            raise RuntimeError('db down')
        self.d.product_evidence = boom
        self.call('resolve_drug', name='Remicade')
        o = self.call('gather_evidence')
        self.assertNotIn('product_evidence', o)
        self.assertTrue(any('Product-name evidence lookup failed' in g['reason'] for g in self.s.gaps))

    def test_extract_reports_one_design_and_conflict(self):
        orig = self.f.extract

        def extract(q, **kw):
            r = orig(q, **kw)
            st = r['studies'][0]
            st['design_tag'] = 'rct'
            st['fields']['design'] = {'value': 'observational', 'quote': 'q'}
            st['verification']['design'] = {'status': 'VERIFIED', 'next_action': 'accept'}
            return r
        self.d.extract_for_question = extract
        self.call('resolve_drug', name='Remicade')
        o = self.call('extract_and_verify', question='NOR-SWITCH outcomes')
        st = o['studies'][0]
        self.assertEqual(st['design'], 'observational')
        self.assertIn('PubMed lists it as rct', st['design_conflict'])
        self.assertEqual(self.s.evidence['PMID:28502609']['design'], 'observational')


if __name__ == '__main__':
    unittest.main()
