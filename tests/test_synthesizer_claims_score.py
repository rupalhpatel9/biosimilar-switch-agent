"""Phase 8.1 claim pack and 8.2 product score on hand-worked cases (no database, no model).

  .venv/bin/python -m pytest tests/test_synthesizer_claims_score.py -q
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator.session import Session  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack, citable  # noqa: E402
from switchagent.synthesizer.product_score import class_evidence, score_products  # noqa: E402


def design(d, tier, conflict=None):
    return {'design': d, 'tier': tier, 'source': 'extractor', 'partial': False, 'conflict': conflict}


def study(sid, switch_to, outcome, des, st_status='VERIFIED', oc_status='VERIFIED', extra=None):
    f = {'switch_to': {'value': switch_to, 'quote': f'switched to {switch_to}', 'status': st_status,
                       'reason': 'partly' if st_status == 'PARTIAL' else None},
         'outcome': {'value': outcome, 'quote': 'non-inferior', 'status': oc_status,
                     'reason': 'no formal test' if oc_status == 'PARTIAL' else None}}
    f.update(extra or {})
    return {'study_id': sid, 'title': f'Study {sid}', 'url': f'https://pubmed/{sid}', 'published_on': '2017-05-01',
            'origin': 'new', 'fields': f, 'design': des}


def savings_row(alt, ppy, ref_cost=10000.0, ndcs=1, be=None):
    return {'alternative': alt, 'reference_price': 1.0, 'alternative_price': 1.0, 'ndcs': ndcs,
            'per_patient_year_at_benchmark': ppy, 'reference_cost_per_patient_year': ref_cost,
            'alternative_cost_per_patient_year': ref_cost - ppy, 'range': {'low': ppy * 40, 'high': ppy * 90},
            'break_even_discount': be, 'per_patient_year_by_discount': [{'discount': 0.0, 'savings': ppy}]}


def infliximab_session():
    s = Session('Remicade to a biosimilar?', patient_factors={'allergies': ['latex']})
    s.resolved = {'family': 'infliximab', 'path': 'biologic', 'status': 'EXACT'}
    s.plan = {'route': 'purple_book', 'reference': 'Remicade', 'alternatives': [
        {'brand': 'Avsola', 'generic_name': 'infliximab-axxq', 'active': True, 'interchangeable': False},
        {'brand': 'Inflectra', 'generic_name': 'infliximab-dyyb', 'active': True, 'interchangeable': False},
        {'brand': 'Ixifi', 'generic_name': 'infliximab-qbtx', 'active': False, 'interchangeable': False},
        {'brand': 'Renflexis', 'generic_name': 'infliximab-abda', 'active': True, 'interchangeable': False}]}
    for b in ('Avsola', 'Inflectra', 'Renflexis'):
        s.add_evidence(f'regulatory:{b}:biosimilar_of:infliximab', kind='regulatory', status='VERIFIED',
                       claim=f'{b} is a licensed biosimilar of infliximab.', reason='ok', as_of='2026-10')
        s.add_evidence(f'regulatory:{b}:interchangeable:infliximab', kind='regulatory', status='CONTRADICTED',
                       claim=f'{b} is designated interchangeable with infliximab.',
                       reason=f'{b} is a biosimilar but not designated interchangeable.', as_of='2026-10')
    s._studies = {
        'PMID:28502609': study('PMID:28502609', 'CT-P13', 'PASS', design('rct', 3),
                               extra={'population_size': {'value': 482, 'quote': '482', 'status': 'VERIFIED'},
                                      'funding_source': {'value': 'Pfizer', 'quote': 'q', 'status': 'CONTRADICTED',
                                                         'reason': 'wrong funder'}}),
        'PMID:30762274': study('PMID:30762274', 'CT-P13', 'PASS', design('extension', 2,
                               {'extractor': 'extension', 'extractor_verdict': 'VERIFIED', 'pubmed_type': 'rct'})),
        'PMID:29042358': study('PMID:29042358', 'SB2', 'PASS', design('rct', 3), oc_status='PARTIAL'),
        'PMID:1': study('PMID:1', 'SB2', 'FAIL', design('observational', 1)),
        'PMID:2': study('PMID:2', 'a biosimilar infliximab', 'PASS', design('registry', 1)),
        'PMID:3': study('PMID:3', 'Avsola', 'PASS', design('rct', 3), st_status='UNSUPPORTED'),
    }
    s._calc = {
        'savings_scenarios': {'source': 'Part B', 'price_label': 'payment limit', 'as_of': '2026-10-01',
                              'reference': 'Remicade', 'assumptions': {'patients': 100, 'defaults_status': 'v1'},
                              'results': [savings_row('Avsola', -1000.0, be=0.0909),
                                          savings_row('Inflectra', 500.0, ndcs=2),
                                          savings_row('Renflexis', 1500.0)]},
        'entry_timing': {'summary': 'Biosimilars on the market.', 'reference': 'Remicade', 'as_of': '2026-11-19',
                         'sources': ['Purple Book'], 'biosimilars': {'listed_in_ndc_directory': [
                             'Avsola 2019-12-06', 'Inflectra 2016-11-01', 'Renflexis 2017-07-24']}},
        'state_rules': {'applies_to': 'interchangeable biologic', 'rules': [
            {'state': 'NY', 'substitution': 'mandatory', 'prescriber_can_block': True, 'patient_can_refuse': False,
             'prescriber_notice': 'within 5 business days', 'citation': 'N.Y. Educ. Law §6816-a',
             'as_of': '2026-11-20'}]}}
    s._products = {'Avsola': {'n_studies': 2, 'names': ['Avsola', 'ABP 710'], 'studies': [{'study_id': 'PMID:3'}]},
                   'Inflectra': {'n_studies': 74, 'names': ['Inflectra', 'CT-P13'], 'studies': []},
                   'Renflexis': {'n_studies': 16, 'names': ['Renflexis', 'SB2'], 'studies': []}}
    s.add_gap('cost_inputs', 'Switch-back not applied.')
    return s


class TestClaimPack(unittest.TestCase):
    def setUp(self):
        self.s = infliximab_session()
        self.pack = build_claim_pack(self.s)

    def test_ids_are_sequential_and_citable_rules(self):
        ids = [c['id'] for c in self.pack['claims']]
        self.assertEqual(ids, [f'C{i}' for i in range(1, len(ids) + 1)])
        kinds = {c['kind'] for c in citable(self.pack).values()}
        self.assertTrue({'regulatory', 'study_field', 'study_design', 'savings', 'availability', 'state_rule',
                         'entry_timing', 'product_mentions'} <= kinds)
        bad = [c for c in self.pack['claims'] if c['status'] in ('CONTRADICTED', 'UNSUPPORTED')]
        self.assertTrue(bad and all(not c['citable'] for c in bad))     # kept, never citable

    def test_contradicted_regulatory_is_restated_as_the_table_fact(self):
        c = next(c for c in self.pack['claims'] if c['kind'] == 'regulatory' and c['subject'] == 'Avsola'
                 and c['assertion'] == 'interchangeable')
        self.assertEqual(c['text'], 'Avsola is a biosimilar but not designated interchangeable.')
        self.assertEqual((c['status'], c['holds'], c['time_sensitive']), ('FDA_TABLE', False, True))

    def test_study_claims_keep_quote_qualifier_and_design_conflict(self):
        oc = next(c for c in self.pack['claims']
                  if c.get('study_id') == 'PMID:29042358' and c.get('field') == 'outcome')
        self.assertEqual((oc['status'], oc['qualifier'], oc['quote']), ('PARTIAL', 'no formal test', 'non-inferior'))
        d = next(c for c in self.pack['claims'] if c['kind'] == 'study_design' and c['study_id'] == 'PMID:30762274')
        self.assertTrue(d['design_conflict'])
        self.assertIn('PubMed lists rct', d['text'])

    def test_savings_claim_text_uses_code_figures(self):
        c = next(c for c in self.pack['claims'] if c['kind'] == 'savings' and c['subject'] == 'Avsola')
        self.assertIn('-$1,000 per patient-year', c['text'])
        self.assertIn('at least 9.1%', c['text'])
        self.assertEqual(c['figures']['per_patient_year_at_benchmark'], -1000.0)

    def test_stored_studies_add_but_never_replace_run_studies(self):
        stored = {'PMID:28502609': study('PMID:28502609', 'X', 'FAIL', design('other', 0)),
                  'PMID:9': study('PMID:9', 'ABP 710', 'PASS', design('rct', 3))}
        pack = build_claim_pack(self.s, stored_studies=stored)
        nor = [c for c in pack['claims'] if c.get('study_id') == 'PMID:28502609' and c.get('field') == 'switch_to']
        self.assertEqual([c['value'] for c in nor], ['CT-P13'])
        self.assertTrue(any(c.get('study_id') == 'PMID:9' for c in pack['claims']))

    def test_no_patient_data_in_the_pack(self):
        text = json.dumps(self.pack, default=str)
        self.assertNotIn('latex', text)
        self.assertNotIn('allergies', text)

    def test_label_facts_population_level(self):
        labels = [{'name': 'Inflectra', 'ref': 'BLA125544', 'signals': {
            'latex': {'signal': 'EXPLICIT_FREE', 'quotes': [{'signal': 'EXPLICIT_FREE', 'section': 'how supplied',
                                                             'quote': 'not made with natural rubber latex'}]},
            'sorbitol': {'signal': 'NOT_MENTIONED', 'quotes': []}}}]
        pack = build_claim_pack(self.s, label_products=labels)
        lf = [c for c in pack['claims'] if c['kind'] == 'label_fact']
        self.assertEqual([c['status'] for c in lf], ['VERIFIED', 'COMPUTED'])
        self.assertIn('absence is not proof', lf[1]['text'])


class TestProductScore(unittest.TestCase):
    def setUp(self):
        self.pack = build_claim_pack(infliximab_session())
        self.ranked = score_products(self.pack)
        self.scores = {r['product']: r for r in self.ranked}

    def test_hand_worked_totals_and_order(self):
        inf, ren, avs = self.scores['Inflectra'], self.scores['Renflexis'], self.scores['Avsola']
        # Inflectra: 20 (RCT PASS) + 5 (extension) | 15 | 25 x .05/.5 | 7 + 5 + 3
        self.assertEqual(inf['components'], {'evidence': 25.0, 'regulatory': 15.0, 'cost': 2.5, 'availability': 15.0})
        self.assertEqual(inf['score'], 57.5)
        # Renflexis: 20 x .75 (PARTIAL PASS); the FAIL study adds no points | 15 | 25 x .15/.5 | 7 + 5
        self.assertEqual(ren['components'], {'evidence': 15.0, 'regulatory': 15.0, 'cost': 7.5, 'availability': 12.0})
        self.assertEqual(ren['score'], 49.5)
        self.assertEqual(avs['score'], 27.0)               # 0 | 15 | costs more | 7 + 5
        self.assertEqual([r['product'] for r in self.ranked], ['Inflectra', 'Renflexis', 'Avsola'])
        self.assertNotIn('Ixifi', self.scores)             # inactive
        self.assertTrue(all(r['to_strategy_tree'] for r in self.ranked))

    def test_labels_explain_low_scores(self):
        self.assertIn('risk signal', self.scores['Renflexis']['labels'])
        self.assertIn('evidence gap', self.scores['Avsola']['labels'])
        self.assertIn('2 abstract(s) in the store name it; 1 extracted and verified (PMID:3) but none is a '
                      'verified switching study to it', self.scores['Avsola']['reasons']['evidence'])
        self.assertIn('costs more at benchmark', self.scores['Avsola']['labels'])
        self.assertIn('at least 9.1%', self.scores['Avsola']['reasons']['cost'])
        self.assertIn('not interchangeable', self.scores['Inflectra']['labels'])

    def test_unsupported_switch_to_is_not_credited(self):
        self.assertEqual(self.scores['Avsola']['credited_studies'], [])      # PMID:3 switch_to UNSUPPORTED

    def test_every_point_cites_claims(self):
        cit = citable(self.pack)
        for r in self.ranked:
            self.assertTrue(r['claim_ids'] and all(i in cit for i in r['claim_ids']))

    def test_class_evidence_is_kept_apart(self):
        self.assertEqual([c['study_id'] for c in class_evidence(self.pack)], ['PMID:2'])

    def test_interchangeable_adds_ten(self):
        s = infliximab_session()
        s.evidence['regulatory:Renflexis:interchangeable:infliximab'].update(status='VERIFIED')
        r = {x['product']: x for x in score_products(build_claim_pack(s))}['Renflexis']
        self.assertEqual(r['components']['regulatory'], 25.0)

    def test_top_four_go_to_the_tree(self):
        s = infliximab_session()
        extra = [{'brand': b, 'generic_name': None, 'active': True, 'interchangeable': False} for b in ('Zz1', 'Zz2')]
        s.plan['alternatives'] += extra
        r = score_products(build_claim_pack(s))
        self.assertEqual([x['to_strategy_tree'] for x in r], [True, True, True, True, False])

    def test_equal_scores_are_marked_as_ties(self):
        s = infliximab_session()
        s._calc['savings_scenarios']['results'][2] = savings_row('Renflexis', 500.0, ndcs=2)
        s._studies['PMID:29042358']['fields']['outcome']['status'] = 'VERIFIED'
        s._studies.pop('PMID:30762274')
        r = {x['product']: x for x in score_products(build_claim_pack(s))}
        self.assertEqual(r['Inflectra']['score'], r['Renflexis']['score'])
        self.assertEqual(r['Inflectra']['tied_with'], ['Renflexis'])
        self.assertEqual(r['Avsola']['tied_with'], [])

    def test_repeated_gaps_listed_once(self):
        s = infliximab_session()
        s.add_gap('cost_inputs', 'Switch-back not applied.')
        self.assertEqual(len(build_claim_pack(s)['gaps']), 1)

    def test_small_molecule_generic(self):
        s = Session('Lipitor to generic?')
        s.resolved = {'family': 'atorvastatin', 'path': 'small_molecule'}
        s.plan = {'route': 'orange_book', 'reference': 'LIPITOR', 'alternatives': []}
        s.add_evidence('regulatory:LIPITOR:ab_rated_generic', kind='regulatory', status='VERIFIED',
                       claim='LIPITOR has an AB-rated (therapeutically equivalent) generic.', as_of='2026-10')
        s._studies = {'PMID:21095484': study('PMID:21095484', 'generic atorvastatin', 'INCONCLUSIVE',
                                             design('rct', 3))}
        s._calc = {'savings_scenarios': {'source': 'NADAC', 'as_of': '2026-11-18', 'reference': 'LIPITOR',
                                         'assumptions': {'patients': 100}, 'results': [
                                             savings_row('generic 10 mg', 9900.0, ndcs=60),
                                             savings_row('generic 20 mg', 9800.0, ndcs=58)]},
                   'entry_timing': {'summary': 'Generics available.', 'reference': 'LIPITOR', 'as_of': '2026-11',
                                    'generics': {'a_rated_active_andas': 24,
                                                 'earliest_active_a_rated_approval': '2012-05-29'}}}
        r = score_products(build_claim_pack(s))
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]['product'], 'AB-rated generic atorvastatin')
        # 20 x .5 (INCONCLUSIVE) | AB-rated | 98% saving -> full | 7 + 5 + 3
        self.assertEqual(r[0]['components'], {'evidence': 10.0, 'regulatory': 25.0, 'cost': 25.0, 'availability': 15.0})
        self.assertIn('smallest saving used', r[0]['reasons']['cost'])


if __name__ == '__main__':
    unittest.main()
