"""Offline tests for the Orchestrator's ReAct loop (Phase 5.4) with a scripted fake model and fake data.

  .venv/bin/python -m unittest tests.test_orchestrator_agent -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from langchain_core.messages import AIMessage  # noqa: E402

from switchagent.orchestrator import agent as A  # noqa: E402
from switchagent.orchestrator.session import Limits, MemoryStore  # noqa: E402
from tests.test_orchestrator_tools import Fake  # noqa: E402


def ai(text='', calls=(), tin=1000, tout=100):
    return AIMessage(content=text, tool_calls=[{'name': n, 'args': a, 'id': f'c{i}{n}'}
                                               for i, (n, a) in enumerate(calls)],
                     usage_metadata={'input_tokens': tin, 'output_tokens': tout, 'total_tokens': tin + tout})


class FakeLLM:
    model = 'claude-sonnet-5-5'

    def __init__(self, script, endless=None):
        self.script, self.endless, self.seen = list(script), endless, []

    def bind_tools(self, tools):
        self.tool_names = [t.name for t in tools]
        return self

    def invoke(self, messages):
        self.seen.append(messages)
        if self.script:
            m = self.script.pop(0)
            if isinstance(m, Exception):
                raise m
            return m
        return self.endless(len(self.seen)) if self.endless else ai('Done.')


def _sig(latex):
    base = {k: {'signal': 'NOT_MENTIONED', 'quotes': []} for k in ('latex', 'polysorbate_80', 'polysorbate_20',
                                                                     'sorbitol')}
    base['latex'] = {'signal': latex, 'quotes': [{'signal': latex, 'section': 'how_supplied',
                                                  'quote': 'Not made with natural rubber latex.'}]
                     if latex == 'EXPLICIT_FREE' else []}
    return base


SCREEN_PRODUCTS = [
    {'name': 'Remicade', 'role': 'reference', 'ref': 'BLA103772', 'routes': ['Intravenous'],
     'signals': _sig('NOT_MENTIONED'), 'has_label': True},
    {'name': 'Renflexis', 'role': 'alternative', 'ref': 'BLA761054', 'routes': ['Intravenous'],
     'signals': _sig('NOT_MENTIONED'), 'has_label': True},
    {'name': 'Inflectra', 'role': 'alternative', 'ref': 'BLA125544', 'routes': ['Intravenous'],
     'signals': _sig('EXPLICIT_FREE'), 'has_label': True}]
SAVINGS = {'results': [{'alternative': n, 'reference_price': {'mid': 2.9856}, 'alternative_price': {'mid': p},
                        'per_patient_year_at_benchmark': v, 'range': {'low': v * 50, 'high': v * 90},
                        'discount_needed_to_break_even': None}
                       for n, p, v in (('Renflexis', 2.5649, 957.1), ('Inflectra', 2.8456, 318.5))]}


def run(script, **kw):
    f = Fake()
    store = MemoryStore()
    llm = kw.pop('llm', None) or FakeLLM(script)
    deps = f.deps()
    if kw.pop('screen', False):
        deps.screen_products = lambda family, path, typed=None: [dict(p) for p in SCREEN_PRODUCTS]
        deps.savings_scenarios = lambda *a, **k: dict(SAVINGS, assumptions={}, gaps=[])
    out = A.run(kw.pop('question', 'Is it safe to switch from Remicade to a biosimilar?'), deps=deps, llm=llm,
                store=store, **kw)
    return out, f, store, llm


class TestAgent(unittest.TestCase):
    def test_recovery_and_planned_checks_run_by_code(self):
        script = [
            ai('Resolve the drug first.', [('resolve_drug', {'name': 'Remicade'})]),
            ai('Check two products now.', [('regulatory_status', {'product': 'Inflectra', 'assertion': 'biosimilar_of',
                                                                  'reference': 'infliximab'}),
                                           ('search_evidence', {'query': 'Renflexis switching'})]),
            ai('Empty: reformulate with the product code.', [('search_evidence', {'query': 'SB2 infliximab-abda switch'})]),
            ai('Extract the top studies.', [('extract_and_verify', {'question': 'NOR-SWITCH outcomes'})]),
            ai('Final: Drug infliximab ... Gaps: cost, state rules.'),
        ]
        out, f, store, llm = run(script)
        self.assertEqual(out['status'], 'done')
        self.assertTrue(out['answer'].startswith('Final: Drug infliximab'))
        self.assertNotIn('[Added by code', out['answer'])                    # code ran them with resolve_drug
        regs = [k for k in out['evidence'] if k.startswith('regulatory:')]
        self.assertEqual(len(regs), 6)
        self.assertEqual(out['totals']['actions'], 5)                        # the 6 checks used no model steps
        first_obs = json.loads(llm.seen[1][-1].content)
        self.assertEqual(len(first_obs['regulatory_results']), 6)
        self.assertEqual(first_obs['regulatory_results'][1]['status'], 'CONTRADICTED')
        q = [(t['query'], t['n_results']) for t in out['tried_queries']]
        self.assertEqual(q[0], ('Renflexis switching', 0))                   # the failed search ...
        self.assertEqual(q[1], ('SB2 infliximab-abda switch', 2))            # ... and the recovery
        self.assertEqual(out['plan']['route'], 'purple_book')
        saved = store.load(out['session_id'])
        kinds = [s['kind'] for s in saved['steps']]
        self.assertEqual(kinds[:3], ['thought', 'action', 'observation'])
        self.assertEqual(saved['steps'][-1]['summary']['status'], 'done')
        self.assertEqual(saved['status'], 'done')
        # orchestrator tokens: 5 calls x (1000 in, 100 out) at Sonnet prices + the extraction spend
        self.assertAlmostEqual(out['totals']['cost_usd'], 5 * A._cost('claude-sonnet-5-5', 1000, 100) + 0.031, 5)
        self.assertIn('regulatory_status', llm.tool_names)

    def test_tool_results_go_back_to_the_model(self):
        script = [ai('', [('resolve_drug', {'name': 'Lipitor'})]), ai('Final.')]
        out, f, store, llm = run(script, question='Switch from Lipitor to generic?')
        tool_msg = llm.seen[1][-1]
        self.assertEqual(json.loads(tool_msg.content)['route'], 'orange_book')
        self.assertEqual(out['status'], 'done')
        self.assertEqual(json.loads(tool_msg.content)['regulatory_results'][0]['status'], 'VERIFIED')
        self.assertIn('regulatory:LIPITOR:ab_rated_generic', out['evidence'])

    def test_unresolved_name_asks_the_user(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicaid'})]),
                  ai('Which drug do you mean: infliximab (Remicade)?')]
        out, *_ = run(script, question='Switch from Remicaid?')
        self.assertEqual(out['status'], 'needs_user')
        self.assertNotIn('[Added by code', out['answer'])
        self.assertFalse(any(k.startswith('regulatory:') for k in out['evidence']))

    def test_step_limit_stops_the_loop(self):
        llm = FakeLLM([ai('', [('resolve_drug', {'name': 'Remicade'})])],
                      endless=lambda n: ai('search again', [('search_evidence', {'query': f'query {n}'})]))
        out, f, store, _ = run([], llm=llm, limits=Limits(max_steps=4))
        self.assertEqual(out['status'], 'stopped_steps')
        self.assertEqual(out['totals']['actions'], 4)
        self.assertTrue(out['answer'].startswith('search again'))          # the one closing call, no tools
        last_call = llm.seen[-1]
        self.assertIn('step limit is reached', last_call[-1].content)
        self.assertFalse(getattr(last_call[-2], 'tool_calls', None))          # no unanswered tool call sent

    def test_budget_stop_uses_code_summary(self):
        llm = FakeLLM([ai('', [('resolve_drug', {'name': 'Remicade'})]),
                       ai('', [('search_evidence', {'query': 'never run'})], tin=500000, tout=10)])
        out, f, *_ = run([], llm=llm, limits=Limits(max_cost_usd=0.5))
        self.assertEqual(out['status'], 'stopped_budget')
        self.assertFalse(any(c[0] == 'search' for c in f.calls))            # the over-budget call never ran
        self.assertIn('stopped at a limit', out['answer'])
        self.assertIn('regulatory:Inflectra:interchangeable:infliximab', out['answer'])   # checks in the summary

    def test_budget_stops_the_loop(self):
        llm = FakeLLM([ai('', [('resolve_drug', {'name': 'Remicade'})], tin=200000, tout=20000)],
                      endless=lambda n: ai('more', [('search_evidence', {'query': f'q {n}'})], tin=200000, tout=20000))
        out, *_ = run([], llm=llm, limits=Limits(max_cost_usd=1.0))
        self.assertEqual(out['status'], 'stopped_budget')
        self.assertLess(out['totals']['actions'], 12)

    def test_model_error_is_recorded(self):
        out, f, store, _ = run([RuntimeError('API overloaded')])
        self.assertEqual(out['status'], 'error')
        self.assertIn('API overloaded', out['error'])
        self.assertEqual(store.load(out['session_id'])['status'], 'error')

    def test_thinking_block_error_retried_without_thinking(self):
        think = AIMessage(content=[{'type': 'thinking', 'thinking': 'plan the checks', 'signature': 's1'},
                                   {'type': 'text', 'text': 'Resolve first.'},
                                   {'type': 'tool_use', 'id': 'c0', 'name': 'resolve_drug',
                                    'input': {'name': 'Remicade'}}],
                          tool_calls=[{'name': 'resolve_drug', 'args': {'name': 'Remicade'}, 'id': 'c0'}],
                          usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})
        err = RuntimeError("Error code: 400 - messages.1.content.0: Invalid `signature` in `thinking` block.")
        llm = FakeLLM([think, err, ai('Final.'), ai('later')])
        out, f, store, _ = run([], llm=llm)
        self.assertEqual(out['status'], 'done')
        retry_msgs = llm.seen[2]
        self.assertFalse(any(isinstance(b, dict) and b.get('type') == 'thinking'
                             for m in retry_msgs if isinstance(m, AIMessage) for b in m.content
                             if isinstance(m.content, list)))
        steps = store.load(out['session_id'])['steps']
        self.assertTrue(any('thinking blocks removed' in (st['summary'] or {}).get('note', '') for st in steps))
        self.assertEqual(steps[0]['summary']['thinking'], 'plan the checks')         # thinking shown in the trace

    def test_other_errors_not_retried_but_summarised(self):
        llm = FakeLLM([ai('', [('resolve_drug', {'name': 'Remicade'})]), RuntimeError('rate limited')])
        out, *_ = run([], llm=llm)
        self.assertEqual(out['status'], 'error')
        self.assertIn('ended with an error', out['answer'])
        self.assertEqual(len([k for k in out['evidence'] if k.startswith('regulatory:')]), 6)   # checks still run
        self.assertEqual(len(llm.seen), 2)

    def test_stored_observation_keeps_status(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]),
                  ai('', [('extract_and_verify', {'question': 'NOR-SWITCH outcomes'})]), ai('Final.')]
        out, f, store, _ = run(script)
        obs = [st for st in store.load(out['session_id'])['steps']
               if st['kind'] == 'observation' and st['tool'] == 'extract_and_verify'][0]['summary']
        self.assertEqual(obs['status'], 'OK')
        self.assertEqual(obs['studies'], [{'study': 'PMID:28502609', 'origin': 'new',
                                           'verdicts': {'VERIFIED': 1, 'PARTIAL': 1, 'CONTRADICTED': 1}}])
        self.assertEqual(len(obs['send_backs']), 1)

    def test_partial_qualifier_reaches_the_model(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]),
                  ai('', [('extract_and_verify', {'question': 'NOR-SWITCH outcomes'})]), ai('Final.')]
        out, f, store, llm = run(script)
        obs = json.loads(llm.seen[2][-1].content)
        self.assertEqual(obs['studies'][0]['fields']['outcome']['verdict'], 'PARTIAL')
        self.assertIn('qualifier', obs['studies'][0]['fields']['outcome'])

    def test_patient_factors_not_stored(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('Final.')]
        out, f, store, llm = run(script, patient_factors={'allergies': ['latex']}, screen=True)
        dumped = json.dumps(store.load(out['session_id']), default=str)
        self.assertNotIn('latex', dumped)                       # nothing patient-specific stored
        self.assertNotIn('Patient fit', dumped)
        self.assertNotIn('latex', json.dumps([str(m) for ms in llm.seen for m in ms]))   # the model never saw it
        self.assertIn('**Patient fit**', out['answer'])           # ... but the caller gets the section
        self.assertIn('Inflectra', out['answer'])
        self.assertIn('screener:patient_fit', out['evidence'])
        self.assertNotIn('patient_fit', [g['section'] for g in out['gaps']])

    def test_patient_fit_callout_in_answer(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('Final.')]
        out, *_ = run(script, patient_factors={'allergies': ['latex']}, screen=True)
        self.assertIn('Safest for this patient: Inflectra', out['answer'])   # Renflexis leads the cost order
        self.assertIn('Renflexis', out['answer'])

    def test_no_patient_factors_population_level(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('Final.')]
        out, *_ = run(script, screen=True)
        self.assertNotIn('Patient fit', out['answer'])
        self.assertIn('patient_fit', [g['section'] for g in out['gaps']])

    def test_bad_patient_factor_rejected_before_any_call(self):
        with self.assertRaises(ValueError):
            run([], patient_factors={'allergies': ['peanut']})
        with self.assertRaises(ValueError):
            run([], patient_factors={'name': 'J. Doe'})

    def test_screen_failure_is_a_stated_gap(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('Final.')]
        out, *_ = run(script, patient_factors={'allergies': ['latex']})      # no screen_products in the fakes
        self.assertEqual(out['status'], 'done')
        self.assertIn('The screen could not run', out['answer'])


if __name__ == '__main__':
    unittest.main()
