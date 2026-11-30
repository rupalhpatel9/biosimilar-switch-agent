"""Phase 9 server tests, offline: dossier hand-back, patient-factor validation, samples, and no patient data on disk.

  .venv/bin/python -m pytest tests/test_server_phase9.py -q
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent import server  # noqa: E402
from switchagent.orchestrator import agent, session  # noqa: E402

seen = {}


def fake_run(q, indications=None, store=None, session_id=None, **kw):
    seen.clear()
    seen.update(kw)
    s = session.Session.start(q, store=store, session_id=session_id)
    s.add_step('system', tool='handoff', summary={'from': 'Orchestrator', 'to': 'Synthesizer', 'claims': 3})
    s.add_step('system', summary={'final_answer': 'notes', 'status': 'done'})
    s.finish('done')
    d = {'schema': 'dossier/v1', 'session_id': session_id, 'question': q, 'recommendation': {'level': 'CONDITIONAL'}}
    if kw.get('patient_factors'):
        d['patient_fit'] = {'screen': {'factors_used': kw['patient_factors']}}
    return {'session_id': session_id, 'status': 'done', 'dossier': d if kw.get('synthesize') else None}


class TestPhase9Server(unittest.TestCase):
    def setUp(self):
        self.orig = (agent.run, session.get_store, server.DOSSIERS)
        agent.run = fake_run
        session.get_store = lambda: session.MemoryStore()
        self.tmp = tempfile.TemporaryDirectory()
        server.DOSSIERS = Path(self.tmp.name)

    def tearDown(self):
        agent.run, session.get_store, server.DOSSIERS = self.orig
        self.tmp.cleanup()

    def _start(self, qs):
        r = server._run_start(qs)
        if 'session_id' in r:
            server._runs[r['session_id']]['thread'].join(5)
        return r

    def test_dossier_with_patient_fit_in_memory_population_on_disk(self):
        r = self._start({'q': 'Remicade?', 'allergies': 'latex', 'setting': 'infusion_center'})
        self.assertTrue(r['synthesize'] and r['patient_factors'])
        self.assertTrue(seen['synthesize'])
        self.assertEqual(seen['patient_factors']['allergies'], ['latex'])
        d = server._dossier({'id': r['session_id']})
        self.assertIn('patient_fit', d)                                     # served from memory
        disk = json.loads((server.DOSSIERS / f"{r['session_id']}.json").read_text())
        self.assertNotIn('patient_fit', disk)                               # never stored
        self.assertNotIn('latex', json.dumps(disk))
        st = server._session({'id': r['session_id']})
        self.assertTrue(st['has_dossier'])
        self.assertEqual([x['tool'] for x in st['steps'] if x.get('tool') == 'handoff'], ['handoff'])
        del server._runs[r['session_id']]                                   # after a restart: disk copy, no patient fit
        d2 = server._dossier({'id': r['session_id']})
        self.assertNotIn('patient_fit', d2)
        self.assertIn('patient_fit_note', d2)

    def test_bad_factors_refused_and_lock_released(self):
        r = server._run_start({'q': 'Remicade?', 'allergies': 'peanut'})
        self.assertIn('patient factors', r['error'])
        r = server._run_start({'q': 'Remicade?', 'prior_reaction': 'x' * 80})
        self.assertIn('patient factors', r['error'])
        r = self._start({'q': 'Remicade?'})                                # lock was released
        self.assertIn('session_id', r)
        self.assertNotIn('patient_factors', seen)

    def test_orchestrator_only(self):
        r = self._start({'q': 'Remicade?', 'synthesize': '0'})
        self.assertNotIn('synthesize', seen)
        self.assertIn('error', server._dossier({'id': r['session_id']}))

    def test_samples_and_bad_ids(self):
        d = server._dossier({'sample': 'x1'})
        self.assertEqual(d['schema'], 'dossier/v1')
        self.assertEqual(d['sample'], 'X1')
        self.assertIn('error', server._dossier({'sample': 'X9'}))
        self.assertIn('error', server._dossier({'id': '../../etc/passwd'}))


if __name__ == '__main__':
    unittest.main()
