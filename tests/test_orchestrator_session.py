"""Offline tests for the Orchestrator's session context (Phase 5.1), with a fake database.

  .venv/bin/python -m unittest tests.test_orchestrator_session -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator.session import (Limits, MemoryStore, PgStore, Session,  # noqa: E402
                                              check_no_patient_data, norm_query)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeDB:
    def __init__(self):
        self.sessions, self.steps = {}, []

    def query(self, sql, params=None):
        if 'to_regclass' in sql:
            return [{'t': 'agent.step'}]
        if sql.startswith('INSERT INTO agent.session'):
            self.sessions[params[0]] = params
            return [{'?column?': 1}]
        if sql.startswith('INSERT INTO agent.step'):
            if not any(s[0] == params[0] and s[1] == params[1] for s in self.steps):
                self.steps.append(params)
            return [{'?column?': 1}]
        raise AssertionError(sql)


class TestSession(unittest.TestCase):
    def test_steps_totals_and_store(self):
        store = MemoryStore()
        s = Session.start('Remicade to Inflectra?', store=store, models={'orchestrator': 'claude-sonnet-5-5'})
        s.add_step('thought', summary={'text': 'resolve the drug first'}, input_tokens=100, output_tokens=20,
                   cost_usd=0.001)
        s.add_step('action', tool='resolve_drug', args={'name': 'Remicade'})
        s.add_step('observation', tool='resolve_drug', summary={'canonical': 'infliximab'})
        s.add_cost(1000, 200, 0.01)                       # e.g. the Extractor inside a tool
        self.assertEqual(s.totals['steps'], 3)
        self.assertEqual(s.totals['actions'], 1)
        self.assertEqual(s.totals['input_tokens'], 1100)
        self.assertAlmostEqual(s.totals['cost_usd'], 0.011)
        saved = store.load(s.session_id)
        self.assertEqual([x['step_no'] for x in saved['steps']], [1, 2, 3])
        self.assertEqual(saved['status'], 'running')
        s.finish('done')
        self.assertEqual(store.load(s.session_id)['status'], 'done')
        self.assertFalse(s.persisted)

    def test_unknown_kind_and_status(self):
        s = Session('q')
        with self.assertRaises(ValueError):
            s.add_step('guess')
        with self.assertRaises(ValueError):
            s.finish('finished')

    def test_step_limit(self):
        s = Session('q', limits=Limits(max_steps=2))
        s.add_step('thought')                             # thoughts do not count
        s.add_step('action', tool='a', args={'x': 1})
        self.assertIsNone(s.stop_reason())
        s.add_step('action', tool='a', args={'x': 2})
        self.assertEqual(s.stop_reason(), 'stopped_steps')

    def test_budget_and_time_limits(self):
        clock = Clock()
        s = Session('q', limits=Limits(max_cost_usd=0.05, max_seconds=10), clock=clock)
        s.add_cost(cost_usd=0.06)
        self.assertEqual(s.stop_reason(), 'stopped_budget')
        s2 = Session('q', limits=Limits(max_seconds=10), clock=clock)
        clock.t = 11
        self.assertEqual(s2.stop_reason(), 'stopped_time')

    def test_retry_cap_same_call_only(self):
        s = Session('q', limits=Limits(max_retries_per_action=2))
        args = {'query': 'infliximab switch'}
        for _ in range(2):
            self.assertTrue(s.can_call('search_evidence', args))
            s.add_step('action', tool='search_evidence', args=args)
        self.assertFalse(s.can_call('search_evidence', args))
        self.assertTrue(s.can_call('search_evidence', {'query': 'CT-P13 switch'}))   # a reformulation is allowed

    def test_queries_normalised(self):
        s = Session('q')
        s.record_query('Infliximab-dyyb  SWITCH!', n_results=0)
        self.assertEqual(norm_query('Infliximab-dyyb  SWITCH!'), 'infliximab-dyyb switch')
        self.assertTrue(s.already_tried('infliximab-dyyb switch'))
        self.assertFalse(s.already_tried('infliximab-dyyb switch', tool='search_pubmed'))
        self.assertFalse(s.already_tried('CT-P13 switch'))

    def test_gaps_deduplicated(self):
        s = Session('q')
        s.add_gap('cost analysis', 'CMS ASP not loaded (deferred to Phase 6)')
        s.add_gap('cost analysis', 'CMS ASP not loaded (deferred to Phase 6)')
        self.assertEqual(len(s.gaps), 1)

    def test_patient_factors_never_stored(self):
        store = MemoryStore()
        s = Session.start('q', store=store, patient_factors={'allergies': ['latex']})
        s.add_step('thought', summary={'text': 'check labels'})
        self.assertEqual(s.patient_factors, {'allergies': ['latex']})        # available to the run
        dumped = json.dumps(store.load(s.session_id))
        self.assertNotIn('latex', dumped)
        self.assertNotIn('allerg', dumped)
        with self.assertRaises(ValueError):
            s.add_step('action', tool='screen', args={'patient_factors': {'allergies': ['latex']}})
        with self.assertRaises(ValueError):
            s.add_evidence('PMID:1', patient={'dob': '1970-01-01'})
        with self.assertRaises(ValueError):
            check_no_patient_data([{'ok': 1}, {'nested': {'MRN': '123'}}])

    def test_long_summary_trimmed(self):
        s = Session('q')
        st = s.add_step('observation', summary={'text': 'x' * 10000})
        self.assertTrue(st.summary['truncated'])
        self.assertLessEqual(len(st.summary['text']), 4000)


class TestPgStore(unittest.TestCase):
    def test_writes_session_and_steps(self):
        db = FakeDB()
        store = PgStore(db)
        self.assertTrue(store.table_ready())
        s = Session.start('q', store=store)
        self.assertTrue(s.persisted)
        s.add_step('action', tool='resolve_drug', args={'name': 'Remicade'})
        s.add_gap('state rules', 'not loaded')
        s.finish('done')
        row = db.sessions[s.session_id]
        self.assertEqual(row[2], 'done')
        self.assertEqual(json.loads(row[7]), [{'section': 'state rules', 'reason': 'not loaded'}])   # gaps
        self.assertEqual(len(db.steps), 1)
        self.assertEqual(json.loads(db.steps[0][4]), {'name': 'Remicade'})


if __name__ == '__main__':
    unittest.main()
