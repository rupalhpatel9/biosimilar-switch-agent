"""Offline tests for the run endpoints (Phase 5.8) with a fake Orchestrator run and an in-memory store.

  .venv/bin/python -m unittest tests.test_server_run -v
"""
import json
import sys
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent import server  # noqa: E402
from switchagent.orchestrator import agent, session  # noqa: E402

gate = threading.Event()


def fake_run(q, indications=None, store=None, session_id=None, **kw):
    s = session.Session.start(q, store=store, session_id=session_id)
    s.add_step('action', tool='resolve_drug', args={'name': 'Remicade'})
    gate.wait(5)                                  # hold the run open so the test can see it running
    s.add_step('system', summary={'final_answer': f'answer for {indications}', 'status': 'done'})
    s.finish('done')


class TestRunEndpoints(unittest.TestCase):
    def setUp(self):
        self.orig = (agent.run, session.get_store)
        agent.run = fake_run
        session.get_store = lambda: session.MemoryStore()
        gate.clear()

    def tearDown(self):
        agent.run, session.get_store = self.orig
        gate.set()

    def test_start_poll_finish_and_one_at_a_time(self):
        r = server._run_start({'q': 'Remicade?', 'indication': 'ra,cd'})
        sid = r['session_id']
        time.sleep(0.2)
        busy = server._run_start({'q': 'Second Remicade switch question?'})
        self.assertIn('still going', busy['error'])
        st = server._session({'id': sid})
        self.assertTrue(st['running'])
        self.assertEqual(st['status'], 'running')
        self.assertIsNone(st['answer'])
        gate.set()
        server._runs[sid]['thread'].join(5)
        st = server._session({'id': sid})
        self.assertFalse(st['running'])
        self.assertEqual(st['status'], 'done')
        self.assertEqual(st['answer'], "answer for ['cd', 'ra']")
        self.assertIn('session_id', server._run_start({'q': 'Third Remicade switch question?'}))   # the lock was released
        gate.set()

    def test_empty_question_and_unknown_id(self):
        self.assertEqual(server._run_start({'q': ' '}), {'error': 'empty question'})
        self.assertEqual(server._session({'id': 'nope'})['status'], 'unknown')

    def test_json_handles_database_types(self):
        out = json.dumps({'c': Decimal('0.0123'), 'id': UUID(int=1)}, default=server._json_default)
        self.assertEqual(json.loads(out), {'c': 0.0123, 'id': '00000000-0000-0000-0000-000000000001'})


if __name__ == '__main__':
    unittest.main()
