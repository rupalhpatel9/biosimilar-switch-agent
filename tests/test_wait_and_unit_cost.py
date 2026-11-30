"""Offline tests (2026-11-21): the run pauses while evidence loads; cost is scored per unit when no annual dose is set.

  .venv/bin/python -m pytest tests/test_wait_and_unit_cost.py -q
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent import server  # noqa: E402
from switchagent.orchestrator import agent as A  # noqa: E402
from switchagent.orchestrator.session import MemoryStore  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack  # noqa: E402
from switchagent.synthesizer.product_score import score_products  # noqa: E402
from switchagent.synthesizer.writer import figure  # noqa: E402
from tests.test_orchestrator_agent import FakeLLM, ai  # noqa: E402
from tests.test_orchestrator_tools import Fake  # noqa: E402
from tests.test_synthesizer_claims_score import infliximab_session  # noqa: E402


def unit_row(alt, ref_price, alt_price):
    return {'alternative': alt, 'reference_price': ref_price, 'alternative_price': alt_price, 'ndcs': 1}


class TestPauseWhileEvidenceLoads(unittest.TestCase):
    def run_agent(self, script, jobs=None, synthesize=True):
        f = Fake()
        f.corpus.pop('infliximab')                     # nothing loaded for the resolved drug
        if jobs:
            f.jobs = jobs
        llm = FakeLLM(script)
        called = []
        import switchagent.synthesizer.synth_pipeline as P
        orig, P.synthesize = P.synthesize, lambda *a, **k: called.append(1) or ({}, None)
        try:
            out = A.run('Switch from Remicade to a biosimilar?', deps=f.deps(), llm=llm, store=MemoryStore(),
                        synthesize=synthesize)
        finally:
            P.synthesize = orig
        return out, llm, called

    def test_started_load_pauses_the_run_and_asks_to_wait(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]),
                  ai('', [('ensure_evidence', {'family': 'infliximab'})]),
                  ai('This should never be asked for.')]
        out, llm, called = self.run_agent(script)
        self.assertEqual(out['status'], 'needs_user')
        self.assertIn('Please wait', out['answer'])
        self.assertIn('about 5 minutes', out['answer'])
        self.assertEqual(len(llm.seen), 2)              # no model call after the tool reported STARTED
        self.assertEqual(called, [])                    # no dossier without evidence
        self.assertIsNone(out['dossier'])

    def test_busy_says_which_drug_is_loading(self):
        script = [ai('', [('resolve_drug', {'name': 'Remicade'})]),
                  ai('', [('ensure_evidence', {'family': 'infliximab'})])]
        out, *_ = self.run_agent(script, jobs={'bevacizumab': {'status': 'running', 'step': 'embed'}})
        self.assertEqual(out['status'], 'needs_user')
        self.assertIn('bevacizumab', out['answer'])
        self.assertIn('one drug at a time', out['answer'])

    def test_present_evidence_does_not_pause(self):
        f = Fake()
        out = A.run('Switch from Remicade to a biosimilar?', deps=f.deps(), store=MemoryStore(), llm=FakeLLM(
            [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('', [('ensure_evidence', {'family': 'infliximab'})]),
             ai('Answer.')]))
        self.assertEqual(out['status'], 'done')
        self.assertNotIn('Please wait', out['answer'])

    def test_server_reports_the_wait_and_the_load(self):
        orig = server._ingest
        server._ingest = lambda qs: {'family': qs['family'], 'status': 'running', 'step': 'embed'}
        try:
            store = MemoryStore()
            f = Fake()
            f.corpus.pop('infliximab')
            out = A.run('Switch from Remicade?', deps=f.deps(), store=store, llm=FakeLLM(
                [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('', [('ensure_evidence', {'family': 'infliximab'})])]))
            server._runs[out['session_id']] = {'store': store, 'thread': type('T', (), {'is_alive': lambda s: False})(),
                                               'error': None, 'dossier': None}
            row = server._session({'id': out['session_id']})
            self.assertEqual(row['waiting_evidence']['family'], 'infliximab')
            self.assertEqual(row['waiting_evidence']['job']['step'], 'embed')
        finally:
            server._ingest = orig


class TestPerUnitCost(unittest.TestCase):
    def session(self):
        s = infliximab_session()
        s._calc['savings_scenarios']['compared_per'] = 'mg'
        s._calc['savings_scenarios']['results'] = [unit_row('Avsola', 7.5492, 7.9982), unit_row('Inflectra', 7.5492, 2.8294),
                                                   unit_row('Renflexis', 7.5492, 7.5492 * 0.9)]
        return s

    def test_unit_claims_and_scores(self):
        pack = build_claim_pack(self.session())
        rows = {c['subject']: c for c in pack['claims'] if c['kind'] == 'savings'}
        self.assertAlmostEqual(rows['Inflectra']['figures']['unit_saving_share'], 0.6252, places=3)
        self.assertNotIn('per_patient_year_at_benchmark', rows['Inflectra']['figures'])
        self.assertIn('no annual dose', rows['Inflectra']['text'])
        r = {p['product']: p for p in score_products(pack)}
        self.assertEqual(r['Inflectra']['components']['cost'], 25.0)            # 62.5% >= 50% -> full marks
        self.assertEqual(r['Renflexis']['components']['cost'], 5.0)             # 10% -> 25 x 0.2
        self.assertIn('per unit', r['Inflectra']['reasons']['cost'])
        self.assertNotIn('cost gap', r['Inflectra']['labels'])
        self.assertEqual(r['Avsola']['components']['cost'], 0.0)
        self.assertIn('more per unit', r['Avsola']['reasons']['cost'])
        self.assertIn('costs more at benchmark', r['Avsola']['labels'])
        self.assertAlmostEqual(r['Inflectra']['saving_share'], 0.6252, places=3)  # the critic's savings score uses it
        self.assertEqual(figure(rows['Inflectra'], 'unit_saving_share'), '62.5% less per unit')

    def test_annual_figures_still_win_when_present(self):
        r = {p['product']: p for p in score_products(build_claim_pack(infliximab_session()))}
        self.assertIn("of the reference's annual cost", r['Inflectra']['reasons']['cost'])


if __name__ == '__main__':
    unittest.main()
