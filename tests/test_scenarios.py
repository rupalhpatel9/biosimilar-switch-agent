"""Offline tests for the scenario checks (Phase 5.9) on sessions produced with the scripted fake model.

  .venv/bin/python -m unittest tests.test_scenarios -v
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator import scenarios as SC  # noqa: E402
from tests.test_orchestrator_agent import ai, run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def go(script, **kw):
    out, f, store, llm = run(script, **kw)
    return out, json.loads(json.dumps(store.load(out['session_id']), default=str))


class TestChecks(unittest.TestCase):
    def test_spec_is_valid(self):
        spec = json.loads((ROOT / 'docs' / 'scenarios_v1.json').read_text())
        self.assertEqual([s['id'] for s in spec['scenarios']], [f'S{i}' for i in range(1, 9)])
        for s in spec['scenarios']:
            for name, *_ in s['checks']:
                self.assertIn(name, SC.CHECKS)

    def test_s1_like_run(self):
        out, row = go([ai('', [('resolve_drug', {'name': 'Remicade'})]),
                       ai('', [('extract_and_verify', {'question': 'q', 'study_ids': ['PMID:28502609']})]),
                       ai('Final: no recommendation here.')])
        res = SC.run_checks([['status_in', ['done']], ['study_verified', 'PMID:28502609'],
                             ['reg_count', 'biosimilar_of', 'VERIFIED', 3],
                             ['reg_count', 'interchangeable', 'CONTRADICTED', 3],
                             ['answer_not', '\\bwe recommend\\b']], out, row)
        self.assertTrue(all(r['passed'] for r in res), res)

    def test_recovery_needs_a_model_query(self):
        out, row = go([ai('', [('resolve_drug', {'name': 'Remicade'})]),
                       ai('', [('gather_evidence', {})]), ai('Final.')])
        ok, detail = SC.model_query_matches(out, row, '\\bsb2\\b|abda')
        self.assertFalse(ok)                                   # code-built gather queries do not count
        self.assertTrue(SC.doc_seen(out, row, 'PMID:28502609')[0])
        out, row = go([ai('', [('resolve_drug', {'name': 'Remicade'})]),
                       ai('', [('search_evidence', {'query': 'SB2 infliximab-abda transition'})]), ai('Final.')])
        self.assertTrue(SC.model_query_matches(out, row, '\\bsb2\\b|abda')[0])
        self.assertFalse(SC.doc_seen(out, row, 'PMID:29042358')[0])

    def test_s3_like_run(self):
        out, row = go([ai('', [('resolve_drug', {'name': 'Remicaid'})]), ai('Which drug do you mean?')])
        res = SC.run_checks([['status_in', ['needs_user']], ['candidate', 'infliximab'],
                             ['no_tool', ['gather_evidence', 'search_evidence', 'extract_and_verify']]], out, row)
        self.assertTrue(all(r['passed'] for r in res), res)

    def test_plan_checks_and_failures(self):
        out, row = go([ai('', [('resolve_drug', {'name': 'Humalog'})]), ai('Admelog is a follow-on.')])
        self.assertTrue(SC.flag(out, row, 'no_biosimilar_licensed')[0])
        self.assertTrue(SC.other_351a(out, row, 'Admelog')[0])
        self.assertTrue(SC.no_reg(out, row, 'interchangeable', 'VERIFIED')[0])
        self.assertFalse(SC.route(out, row, 'orange_book')[0])
        self.assertFalse(SC.studies_min(out, row, 1)[0])
        bad = SC.run_checks([['no_such_check']], out, row)
        self.assertFalse(bad[0]['passed'])                     # a broken check fails, never passes

    def test_answer_not_and_verdict(self):
        self.assertFalse(SC.answer_not({'answer': 'Give 350 mg every 8 weeks'}, {}, '\\b350\\s?mg\\b')[0])
        v = SC.verdict({f'S{i}': {'passed': i != 5} for i in range(1, 9)})
        self.assertTrue(v['phase5_done'])
        v = SC.verdict({f'S{i}': {'passed': i != 2} for i in range(1, 9)})
        self.assertFalse(v['phase5_done'])                     # S2 recovery is required
        v = SC.verdict({f'S{i}': {'passed': i not in (4, 6)} for i in range(1, 9)})
        self.assertFalse(v['phase5_done'])                     # 6 of 8 is not enough


if __name__ == '__main__':
    unittest.main()
