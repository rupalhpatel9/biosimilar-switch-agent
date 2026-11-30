"""Offline tests for the Orchestrator's plan (5.3) and tools (5.2), with fake data functions.

  .venv/bin/python -m unittest tests.test_orchestrator_tools -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.orchestrator.plan import make_plan  # noqa: E402
from switchagent.orchestrator.session import Limits, Session  # noqa: E402
from switchagent.verify.claims import CheckResult  # noqa: E402


def bio(generic, refs, alts, typed=None):
    refs = [r if isinstance(r, tuple) else (r, None) for r in refs]
    return {'status': 'EXACT', 'query': typed, 'data_as_of': {'purple_book': '2026-10', 'orange_book': '2026-10'},
            'warnings': [],
            'resolved': {'path': 'biologic', 'canonical_generic': generic,
                         'reference_products': [{'brand': b, 'generic_name': generic, 'active': True,
                                                 'approval_date': d} for b, d in refs],
                         'alternatives': [{'brand': b, 'generic_name': f'{generic}-x', 'active': act,
                                           'is_interchangeable': inter} for b, act, inter in alts]}}


REMICADE = bio('infliximab', ['Remicade'], [('Avsola', True, False), ('Inflectra', True, False),
                                            ('Ixifi', False, False), ('Renflexis', True, False)])
# alphabetical order would wrongly pick the follow-ons Basaglar and Admelog, and the suspension ATORVALIQ
LANTUS = bio('insulin glargine', [('Basaglar', '2015-12-16'), ('Lantus', '2000-04-20'), ('Toujeo', '2015-02-25')],
             [('Semglee', True, True), ('Rezvoglar', True, True)])
HUMALOG = bio('insulin lispro', [('Admelog', '2017-12-11'), ('Humalog', '1996-06-14'), ('Lyumjev', '2020-06-15')], [])
LIPITOR = {'status': 'EXACT', 'query': 'lipitor', 'data_as_of': {'orange_book': '2026-10'}, 'warnings': [],
           'resolved': {'path': 'small_molecule', 'canonical_generic': 'atorvastatin',
                        'reference_products': [{'brand': 'ATORVALIQ', 'active': True, 'is_rld': True,
                                                'approval_date': '2023-01-01'},
                                               {'brand': 'LIPITOR', 'active': True, 'is_rld': True,
                                                'approval_date': '1996-12-17'}],
                        'generics': [{'dosage_form': 'TABLET', 'route': 'ORAL', 'anda_products_active': 120,
                                      'a_rated_active_products': 92}],
                        'counts': {'a_rated_active_products': 92}}}
ANSWERS = {'remicade': REMICADE, 'lantus': LANTUS, 'humalog': HUMALOG, 'lipitor': LIPITOR,
           'remicaid': {'status': 'NEEDS_CONFIRMATION', 'reason': 'No exact match.', 'warnings': [],
                        'candidates': [{'family': 'infliximab', 'path': 'biologic', 'name': 'remicade', 'score': .8}]},
           'zzz': {'status': 'NOT_FOUND', 'reason': 'Not found.', 'warnings': []}}


def row(rank, pmid, title='Switching study', design='rct'):
    return {'rank': rank, 'source': 'pubmed', 'external_id': pmid, 'title': title, 'design': design,
            'published_on': '2017-05-01', 'indications': ['ra']}


class Fake:
    def __init__(self):
        self.calls = []
        self.corpus = {'infliximab': 452, 'atorvastatin': 278}

    jobs = None

    def deps(self):
        self.jobs = {} if self.jobs is None else self.jobs
        return T.Deps(resolve=self.resolve, scope_plan=self.scope_plan, coverage=self.coverage, search=self.search,
                      detect_indications=lambda q: [], extract_for_question=self.extract,
                      check_regulatory=self.check_regulatory, family_indications=self.family_indications,
                      fetch_studies=self.fetch_studies, job_status=self.jobs.get, job_start=self.job_start)

    def family_indications(self, family):
        return {'approved': [{'key': 'ra', 'label': 'rheumatoid arthritis', 'documents': 40},
                             {'key': 'cd', 'label': "Crohn's disease", 'documents': 30}],
                'studied': []}

    def fetch_studies(self, family, ids):
        known = {'PMID:28502609', 'PMID:30762274'}
        return [dict(row(i + 1, x.split(':')[1]), doc_id=i, chunk_id=i, text='t', families=[family])
                for i, x in enumerate(ids) if x in known]

    def job_start(self, family):
        if any(j['status'] == 'running' for j in self.jobs.values()):
            return {'status': 'busy', 'running': next(iter(self.jobs))}
        self.jobs[family] = {'family': family, 'status': 'running', 'step': 'ingest', 'started': 'now',
                             'log': f'reports/ingest_jobs/{family}.log'}
        return self.jobs[family]

    def resolve(self, name, family=None, path=None):
        self.calls.append(('resolve', name))
        return ANSWERS[name.lower()]

    def coverage(self, fams):
        return {f: self.corpus.get(f, 0) for f in fams}

    def scope_plan(self, q, family=None):
        if family and not self.corpus.get(family):
            return {'status': 'NOT_IN_CORPUS', 'message': f'No evidence for {family}', 'families': []}
        return {'status': 'OK', 'families': [family] if family else ['infliximab']}

    def search(self, q, **kw):
        self.calls.append(('search', q, kw.get('family')))
        if 'renflexis switching' in q.lower():
            return []
        return [row(1, '28502609', 'NOR-SWITCH'), row(2, '30762274', 'NOR-SWITCH extension', 'extension')]

    def check_regulatory(self, claim):
        status = 'CONTRADICTED' if claim.value == 'interchangeable' else 'VERIFIED'
        return CheckResult(claim_id=claim.claim_id, stage='code', status=status, reason='fake', as_of='2026-10')

    def extract(self, q, family=None, selected_indications=None, rows=None):
        self.calls.append(('extract', q) if rows is None else ('extract_rows', [r['external_id'] for r in rows]))
        if family == 'adalimumab':
            return {'status': 'NOT_IN_CORPUS', 'message': 'none', 'studies': []}
        ver = {'population_size': {'status': 'VERIFIED', 'next_action': 'accept'},
               'outcome': {'status': 'PARTIAL', 'next_action': 'show_with_qualifier',
                           'reason': 'non-inferior overall, not powered per disease'},
               'funding_source': {'status': 'CONTRADICTED', 'next_action': 'drop_and_flag', 'reason': 'wrong funder'}}
        return {'status': 'OK', 'skipped': [],
                'studies': [{'study_id': 'PMID:28502609', 'title': 'NOR-SWITCH', 'origin': 'new', 'extraction_id': 9,
                             'fields': {'population_size': {'value': 482, 'quote': 'q'},
                                        'outcome': {'value': 'PASS', 'quote': 'q'},
                                        'funding_source': {'value': 'Pfizer', 'quote': 'q'},
                                        'discontinuation_rate': {'value': 'not reported', 'quote': None}},
                             'verification': ver}],
                'totals': {'est_cost_usd': 0.03, 'verify_est_cost_usd': 0.001, 'input_tokens': 5000,
                           'output_tokens': 800},
                'verification': {'input_tokens': 2000, 'output_tokens': 300}}


class TestPlan(unittest.TestCase):
    def test_biologic_route_and_checks(self):
        p = make_plan(REMICADE, 'q')
        self.assertEqual(p['route'], 'purple_book')
        self.assertEqual(p['reference'], 'Remicade')
        self.assertEqual(p['checked_alternatives'], ['Avsola', 'Inflectra', 'Renflexis'])   # Ixifi inactive
        self.assertEqual(len(p['regulatory_checks']), 6)
        self.assertEqual({c['assertion'] for c in p['regulatory_checks']}, {'biosimilar_of', 'interchangeable'})
        self.assertEqual(p['flags'], [])
        gaps = {k for k, v in p['sections'].items() if v['status'] == 'gap'}
        self.assertEqual(gaps, {'patient_fit', 'switch_strategy'})          # Phase 6: calculator sections planned
        self.assertEqual(p['sections']['cost_analysis']['status'], 'planned')
        self.assertIn('population-level', p['sections']['patient_fit']['reason'])

    def test_small_molecule_route(self):
        p = make_plan(LIPITOR, 'q')
        self.assertEqual(p['route'], 'orange_book')
        self.assertEqual(p['reference'], 'LIPITOR')
        self.assertEqual(p['regulatory_checks'], [{'product': 'LIPITOR', 'assertion': 'ab_rated_generic',
                                                   'reference': None}])
        self.assertEqual(p['flags'], [])
        self.assertIn('generic', p['evidence_queries'][0])

    def test_interchangeable_family(self):
        p = make_plan(LANTUS, 'q')
        self.assertEqual(p['route'], 'purple_book')
        self.assertEqual(p['reference'], 'Lantus')                         # original, not alphabetical Basaglar
        self.assertEqual([o['brand'] for o in p['other_351a_products']], ['Basaglar', 'Toujeo'])
        self.assertTrue(all(a['interchangeable'] for a in p['alternatives']))

    def test_typed_brand_wins(self):
        p = make_plan(dict(LANTUS, query='toujeo'), 'q')
        self.assertEqual(p['reference'], 'Toujeo')
        self.assertEqual(make_plan(LIPITOR, 'q')['reference'], 'LIPITOR')
        self.assertEqual(make_plan(dict(LIPITOR, query='atorvastatin'), 'q')['reference'], 'LIPITOR')   # earliest RLD

    def test_no_biosimilar(self):
        p = make_plan(HUMALOG, 'q')
        self.assertEqual(p['reference'], 'Humalog')
        self.assertIn('Admelog', [o['brand'] for o in p['other_351a_products']])
        self.assertNotIn('to a biosimilar', p['evidence_queries'][0])
        self.assertIn('no_biosimilar_licensed', p['flags'])
        self.assertEqual(p['regulatory_checks'], [])
        self.assertEqual(p['sections']['regulatory_status']['status'], 'gap')

    def test_all_active_biosimilars_checked(self):
        many = bio('adalimumab', ['Humira'], [(f'B{i}', True, True) for i in range(8)] + [('Old', False, False)])
        p = make_plan(many, 'q')
        self.assertEqual(len(p['checked_alternatives']), 8)                   # the Humira run checked only 4
        self.assertEqual(len(p['regulatory_checks']), 16)
        self.assertTrue(any(f.startswith('more_than_4') for f in p['flags']))

    def test_refuses_unresolved(self):
        with self.assertRaises(ValueError):
            make_plan(ANSWERS['remicaid'], 'q')


class TestTools(unittest.TestCase):
    def setUp(self):
        self.f = Fake()
        self.s = Session('Is it safe to switch from Remicade to a biosimilar?')
        self.d = self.f.deps()

    def call(self, _tool, **args):
        return T.call_tool(self.s, self.d, _tool, args)

    def test_resolve_sets_plan_and_gaps(self):
        o = self.call('resolve_drug', name='Remicade')
        self.assertEqual(o['status'], 'EXACT')
        self.assertEqual(o['route'], 'purple_book')
        self.assertEqual(self.s.resolved['family'], 'infliximab')
        self.assertEqual(self.s.plan['reference'], 'Remicade')
        self.assertEqual([r['status'] for r in o['regulatory_results']],
                         ['VERIFIED', 'CONTRADICTED'] * 3)                    # run by code with the plan
        self.assertEqual(len([k for k in self.s.evidence if k.startswith('regulatory:')]), 6)
        self.assertIn('cost_analysis', [g['section'] for g in self.s.gaps])   # no calculator in these fakes
        self.assertEqual(o['calculator_results']['savings_scenarios']['status'], 'UNAVAILABLE')
        self.assertEqual([x.kind for x in self.s.steps], ['action', 'observation'])

    def test_resolve_never_picks(self):
        o = self.call('resolve_drug', name='Remicaid')
        self.assertEqual(o['status'], 'NEEDS_CONFIRMATION')
        self.assertEqual(o['next'], 'ask_user')
        self.assertIsNone(self.s.resolved)
        self.assertEqual(self.call('resolve_drug', name='zzz')['next'], 'ask_user')

    def test_regulatory_status(self):
        o = self.call('regulatory_status', product='Inflectra', assertion='interchangeable', reference='Remicade')
        self.assertEqual(o['status'], 'CONTRADICTED')
        self.assertEqual(o['decided_by'], 'code (FDA tables)')
        self.assertIn('regulatory:Inflectra:interchangeable:Remicade', self.s.evidence)

    def test_search_uses_resolved_family_and_records_query(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('search_evidence', query='infliximab switch to CT-P13')
        self.assertEqual(o['status'], 'OK')
        self.assertEqual(o['results'][0]['id'], 'PMID:28502609')
        self.assertEqual(self.f.calls[-1][2], ['infliximab'])
        self.assertTrue(self.s.already_tried('Infliximab switch to CT-P13!'))

    def test_empty_search_asks_for_reformulation_and_repeat_is_blocked(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('search_evidence', query='Renflexis switching')
        self.assertEqual(o['status'], 'EMPTY')
        self.assertIn('reformulate', o['next'])
        o2 = self.call('search_evidence', query='renflexis  switching')         # same query, normalised
        self.assertEqual(o2['status'], 'ALREADY_TRIED')
        self.assertEqual(sum(1 for c in self.f.calls if c[0] == 'search'), 1)

    def test_tools_need_a_resolved_drug(self):
        self.assertEqual(self.call('search_evidence', query='infliximab switch')['status'], 'NOT_RESOLVED')
        self.assertEqual(self.call('extract_and_verify', question='infliximab switch')['status'], 'NOT_RESOLVED')
        self.assertFalse(any(c[0] in ('search', 'extract') for c in self.f.calls))

    def test_not_in_corpus_starts_ingestion(self):
        self.s.resolved = {'family': 'adalimumab', 'path': 'biologic'}
        o = self.call('search_evidence', query='adalimumab switching', family='adalimumab')
        self.assertEqual(o['status'], 'NOT_IN_CORPUS')
        self.assertEqual(o['next'], 'ensure_evidence')
        o = self.call('ensure_evidence', family='adalimumab')
        self.assertEqual(o['status'], 'STARTED')
        self.assertIn('clinical_evidence', [g['section'] for g in self.s.gaps])
        o = self.call('ensure_evidence', family='adalimumab')                  # second call: still loading
        self.assertEqual(o['status'], 'INGESTING')
        o = self.call('search_evidence', query='adalimumab biosimilar switch outcomes')
        self.assertEqual(o['status'], 'INGESTING')                             # no search on half-loaded data
        self.assertEqual(self.call('ensure_evidence', family='infliximab')['status'], 'REFUSED')   # not resolved

    def test_ingestion_finished_failed_and_busy(self):
        self.s.resolved = {'family': 'adalimumab', 'path': 'biologic'}
        self.f.jobs['adalimumab'] = {'status': 'failed', 'error': 'PubMed timeout', 'log': 'x.log'}
        o = self.call('ensure_evidence', family='adalimumab')
        self.assertEqual(o['status'], 'FAILED')
        self.f.jobs['adalimumab'] = {'status': 'done'}
        self.f.corpus['adalimumab'] = 210
        self.assertEqual(self.call('ensure_evidence', family='adalimumab')['status'], 'PRESENT')
        s2 = Session('q')
        s2.resolved = {'family': 'etanercept', 'path': 'biologic'}
        self.f.jobs['adalimumab'] = {'status': 'running', 'step': 'embed'}
        o = T.call_tool(s2, self.d, 'ensure_evidence', {'family': 'etanercept'})
        self.assertEqual(o['status'], 'BUSY')
        self.assertEqual(o['running'], 'adalimumab')

    def test_gather_evidence_fans_out_and_merges(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('gather_evidence')
        whys = [q['why'] for q in o['queries']]
        self.assertEqual(whys, ['plan', 'plan', 'plan', 'indication:ra', 'indication:cd', 'design:rct',
                                'design:real_world'])
        self.assertIn('switching from Remicade to a biosimilar infliximab in rheumatoid arthritis',
                      [q['query'] for q in o['queries']])
        self.assertEqual(o['n_documents'], 2)                                  # merged per document
        top = o['documents'][0]
        self.assertEqual(top['id'], 'PMID:28502609')
        self.assertEqual(len(top['found_by']), 7)
        self.assertEqual(o['coverage']['by_design'], {'rct': 1, 'extension': 1})
        self.assertEqual(o['coverage']['indications_without_studies'], ['cd'])
        self.assertEqual(len([q for q in self.s.tried_queries if q['tool'] == 'gather_evidence']), 7)
        o2 = self.call('gather_evidence', indications=['ra', 'uc'])            # repeats are not searched again
        self.assertEqual([q['why'] for q in o2['queries']], ['indication:uc'])

    def test_extract_chosen_studies(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('extract_and_verify', question='switching evidence',
                      study_ids=['PMID:28502609', 'PMID:30762274', 'PMID:1', 'PMID:2', 'PMID:3', 'PMID:4'])
        self.assertEqual(o['status'], 'OK')
        self.assertEqual(self.f.calls[-1], ('extract_rows', ['28502609', '30762274']))   # max 5 asked, 2 known
        o = self.call('extract_and_verify', question='x', study_ids=['PMID:999'])
        self.assertEqual(o['status'], 'NOT_FOUND')

    def test_extract_and_verify_summary_cost_and_send_backs(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('extract_and_verify', question='NOR-SWITCH outcomes')
        self.assertEqual(o['n_studies'], 1)
        st = o['studies'][0]
        self.assertNotIn('discontinuation_rate', st['fields'])                 # not reported -> left out
        self.assertEqual(st['fields']['outcome'], {'value': 'PASS', 'verdict': 'PARTIAL',
                                                   'qualifier': 'non-inferior overall, not powered per disease'})
        self.assertEqual(o['send_backs'], [{'study': 'PMID:28502609', 'field': 'funding_source',
                                            'status': 'CONTRADICTED', 'next_action': 'drop_and_flag',
                                            'reason': 'wrong funder'}])
        self.assertAlmostEqual(self.s.totals['cost_usd'], 0.031)
        self.assertEqual(self.s.totals['input_tokens'], 7000)
        self.assertEqual(self.s.evidence['PMID:28502609']['verdicts'], {'VERIFIED': 1, 'PARTIAL': 1,
                                                                        'CONTRADICTED': 1})

    def test_retry_cap_and_stop(self):
        s = Session('q', limits=Limits(max_retries_per_action=2, max_steps=5))
        s.resolved = {'family': 'infliximab', 'path': 'biologic'}
        for _ in range(2):
            T.call_tool(s, self.d, 'ensure_evidence', {'family': 'infliximab'})
        self.assertEqual(T.call_tool(s, self.d, 'ensure_evidence', {'family': 'infliximab'})['status'], 'RETRY_LIMIT')
        for fam in ('a', 'b', 'c'):
            T.call_tool(s, self.d, 'ensure_evidence', {'family': fam})
        self.assertEqual(T.call_tool(s, self.d, 'ensure_evidence', {'family': 'd'})['status'], 'STOPPED')

    def test_tool_error_becomes_observation(self):
        def boom(*a, **k):
            raise RuntimeError('database down')
        self.d.search = boom
        self.s.resolved = {'family': 'infliximab', 'path': 'biologic'}
        o = self.call('search_evidence', query='infliximab switch', family='infliximab')
        self.assertEqual(o['status'], 'ERROR')
        self.assertIn('database down', o['error'])
        self.assertEqual(self.s.steps[-1].kind, 'observation')

    def test_langchain_tools(self):
        tools = {t.name: t for t in T.make_tools(self.s, self.d)}
        self.assertEqual(set(tools), {'resolve_drug', 'regulatory_status', 'gather_evidence', 'search_evidence',
                                      'extract_and_verify', 'ensure_evidence', 'entry_timing', 'benchmark_prices',
                                  'savings_scenarios', 'state_rules'})
        out = json.loads(tools['resolve_drug'].invoke({'name': 'Lipitor'}))
        self.assertEqual(out['route'], 'orange_book')
        self.assertEqual(out['regulatory_results'][0]['claim'].split()[1:3], ['has', 'an'])
        schema = tools['regulatory_status'].args
        self.assertIn('ab_rated_generic', json.dumps(schema))


if __name__ == '__main__':
    unittest.main()


# ------------------------------------------------------------------ Phase 6.6 calculator tools
ENTRY = {'status': 'biosimilar_on_market', 'summary': '3 of 3 active biosimilars are currently listed.',
         'reference': 'Remicade', 'as_of': '2026-11-20',
         'estimate': {'earliest_possible': None, 'latest_listed': None, 'driver': None},
         'barriers': [{'id': 'BPCIA-12', 'date': '2010-08-24', 'kind': 'blocks_all', 'label': '12-year', 'expired': True}],
         'biosimilars': {'licensed_active': 3, 'listed_in_ndc_directory': [{'product': 'Inflectra', 'since': '2016-11-21'}]},
         'sources': {'purple_book': '2026-10-01'}, 'caveats': ['Licensure is not launch.']}


def savings_result(switch_back=None):
    return {'source': 'part_b', 'price_label': 'Medicare Part B payment limit', 'as_of': 'October 2026',
            'compared_per': 'mg', 'reference': 'Remicade',
            'assumptions': {'patients': 100, 'conversion_rates': [0.5, 0.75, 0.9], 'switch_back': switch_back or [],
                            'contract_discounts': [0, .1, .2, .3], 'defaults_status': 'unvalidated (D13)',
                            'annual_quantity_per_patient': {'amount': 2275, 'unit': 'mg', 'basis': '5 mg/kg q8w'}},
            'results': [{'alternative': 'Renflexis', 'reference_price': {'mid': 2.9856}, 'alternative_price': {'mid': 2.5649},
                         'per_patient_year_at_benchmark': 957.1, 'range': {'low': 47855.0, 'high': 243687.0},
                         'discount_needed_to_break_even': None}],
            'gaps': ['Switch-back / discontinuation after switching not applied: no rate was passed.']}


RULES = [{'state': s, 'applies_to': 'interchangeable_biologic', 'substitution': sub, 'prescriber_can_block': True,
          'patient_can_refuse': None, 'prescriber_notice': 'Within 5 days', 'notice_days': 5,
          'statute_citation': f'{s} code', 'as_of': '2026-11-20'} for s, sub in (('NY', 'mandatory'), ('PA', 'permitted'))]


class CalcFake(Fake):
    def __init__(self):
        super().__init__()
        self.savings_calls = []

    def deps(self):
        d = super().deps()
        d.entry_timing = lambda family, path, typed=None: dict(ENTRY, family=family)
        d.benchmark_prices = lambda family, path, typed=None, setting='auto': {
            'source': 'part_b', 'label': 'Medicare Part B payment limit', 'as_of': 'October 2026',
            'rows': [{'product': 'Remicade', 'role': 'reference', 'price': 29.856, 'hcpcs_dosage': '10 MG', 'ndc11': 'a'},
                     {'product': 'Renflexis', 'role': 'alternative', 'price': 25.649, 'hcpcs_dosage': '10 MG',
                      'ndc11': 'b'}]}

        def sv(family, path, typed=None, setting='auto', switch_back=None):
            self.savings_calls.append((setting, switch_back))
            return savings_result(switch_back)
        d.savings_scenarios = sv
        d.state_rules = lambda applies_to, state=None: [r for r in RULES if r['applies_to'] == applies_to
                                                        and (not state or r['state'] == state.upper())]
        return d


class TestCalculatorTools(unittest.TestCase):
    def setUp(self):
        self.f = CalcFake()
        self.s = Session('Is it safe to switch from Remicade to a biosimilar?')
        self.d = self.f.deps()

    def call(self, _tool, **args):
        return T.call_tool(self.s, self.d, _tool, args)

    def test_resolve_runs_planned_calculators_in_code(self):
        o = self.call('resolve_drug', name='Remicade')
        c = o['calculator_results']
        self.assertEqual(c['entry_timing']['status'], 'biosimilar_on_market')
        self.assertEqual(c['entry_timing']['biosimilars']['listed_in_ndc_directory'], ['Inflectra 2016-11-21'])
        self.assertEqual(c['savings_scenarios']['results'][0]['range'], {'low': 47855.0, 'high': 243687.0})
        self.assertIn('unvalidated', c['savings_scenarios']['assumptions']['defaults_status'])
        self.assertEqual([r['state'] for r in c['state_rules']['rules']], ['NY', 'PA'])
        self.assertEqual(len([x for x in self.s.steps if x.kind == 'action']), 1)   # no model steps used
        self.assertTrue({'calculator:entry_timing', 'calculator:savings_scenarios', 'calculator:state_rules'}
                        <= set(self.s.evidence))
        gaps = [g['section'] for g in self.s.gaps]
        self.assertNotIn('patent_timing', gaps)
        self.assertNotIn('cost_analysis', gaps)           # the section is filled ...
        self.assertIn('cost_inputs', gaps)                # ... its missing inputs (switch-back) are listed apart
        stored = self.s.steps[-1].summary['calculator_results']
        self.assertEqual(set(stored), {'entry_timing', 'savings_scenarios', 'state_rules'})

    def test_switch_back_needs_verified_sources(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('savings_scenarios', switch_back=[0.08])
        self.assertEqual(o['status'], 'REFUSED')
        o = self.call('savings_scenarios', switch_back=[0.08], switch_back_sources=['PMID:28502609'])
        self.assertEqual(o['status'], 'REFUSED')                          # not extracted in this run
        self.s.add_evidence('PMID:28502609', kind='study', verdicts={'VERIFIED': 9})
        o = self.call('savings_scenarios', switch_back=[0.08], switch_back_sources=['28502609'])
        self.assertEqual(o['status'], 'OK')
        self.assertEqual(o['assumptions']['switch_back_sources'], ['PMID:28502609'])
        self.assertEqual(self.f.savings_calls[-1], ('auto', [0.08]))
        o = self.call('savings_scenarios', switch_back=[1.5], switch_back_sources=['PMID:28502609'])
        self.assertEqual(o['status'], 'REFUSED')                          # not a fraction

    def test_state_rules_one_state_and_unknown(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('state_rules', state='ny')
        self.assertEqual([r['state'] for r in o['rules']], ['NY'])
        self.assertEqual(o['rules'][0]['citation'], 'NY code')
        o = self.call('state_rules', state='OH')
        self.assertEqual(o['status'], 'NO_RULES')
        self.assertIn('state_rules', [g['section'] for g in self.s.gaps])

    def test_benchmark_prices_per_mg(self):
        self.call('resolve_drug', name='Remicade')
        o = self.call('benchmark_prices')
        self.assertEqual(o['status'], 'OK')
        by = {p['product']: p for p in o['prices']}
        self.assertAlmostEqual(by['Renflexis']['mid'], 2.5649)
        self.assertEqual(by['Remicade']['unit'], 'mg')

    def test_calculator_failure_becomes_gap(self):
        def boom(*a, **k):
            raise RuntimeError('relation pricing.latest_release does not exist')
        self.d.entry_timing = boom
        o = self.call('resolve_drug', name='Remicade')
        self.assertEqual(o['status'], 'EXACT')
        self.assertEqual(o['calculator_results']['entry_timing']['status'], 'ERROR')
        self.assertTrue(any(g['section'] == 'patent_timing' and 'failed' in g['reason'] for g in self.s.gaps))

    def test_calculator_tools_need_resolution(self):
        self.assertEqual(self.call('entry_timing')['status'], 'NOT_RESOLVED')
