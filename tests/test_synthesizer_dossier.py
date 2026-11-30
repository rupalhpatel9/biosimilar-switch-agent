"""Phase 8.7 writer and 8.8 pipeline with scripted stand-ins (no API calls, no database).

  .venv/bin/python -m pytest tests/test_synthesizer_dossier.py -q
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator import tools as T  # noqa: E402
from switchagent.synthesizer import synth_pipeline as P  # noqa: E402
from switchagent.synthesizer import writer as W  # noqa: E402
from tests.test_synthesizer_beam import SCORES, fake_expand, table  # noqa: E402
from tests.test_synthesizer_claims_score import infliximab_session  # noqa: E402
from tests.test_synthesizer_generator import Script, cid, ctx_for  # noqa: E402


def sections(sav, reg, study, level='CONDITIONAL', **override):
    base = {k: {'text': f'{k} text [{reg}] [{study}].'} for k in W.SECTIONS}
    base['executive_summary'] = {'text': f'The level is {level}: prescriber-led switch [{reg}].'}
    base['cost_analysis'] = {'text': f'Saving {{{{{sav}.per_patient_year_at_benchmark}}}} per patient-year at the '
                                     f'benchmark; break-even {{{{{sav}.break_even_discount}}}} [{sav}].'}
    base.update({k: {'text': v} for k, v in override.items()})
    return {'sections': base}


class TestWriterChecks(unittest.TestCase):
    def setUp(self):
        self.ctx, _ = ctx_for()
        self.c = self.ctx['claims']
        self.sav = cid(self.ctx, 'savings', 'Inflectra')
        self.reg = cid(self.ctx, 'regulatory', 'Inflectra')
        self.study = cid(self.ctx, 'study_field')

    def test_check_section_rules(self):
        ok = W.check_section('cost_analysis', f'Saves {{{{{self.sav}.range_high}}}} [{self.sav}].', self.c, 'CONDITIONAL')
        self.assertEqual(ok, [])
        p = W.check_section('cost_analysis', f'Saves $500 or 5% [C999] {{{{{self.reg}.range_high}}}}.', self.c,
                            'CONDITIONAL')
        self.assertTrue(any('C999' in x for x in p))
        self.assertTrue(any('must name a savings claim' in x for x in p))
        self.assertTrue(any('outside a placeholder' in x for x in p))
        p = W.check_section('executive_summary', f'We RECOMMEND it [{self.reg}].', self.c, 'CONDITIONAL')
        self.assertTrue(any("do not write ['RECOMMEND']" in x for x in p))
        self.assertTrue(any('state the recommendation level CONDITIONAL' in x for x in p))
        self.assertIn('cite at least one claim', W.check_section('state_rules', 'No rules apply.', self.c, 'DEFER')[0])
        self.assertEqual(W.check_section('limitations', 'Prices are benchmarks.', self.c, 'DEFER'), [])

    def test_fill_formats_figures(self):
        text = W.fill(f'{{{{{self.sav}.per_patient_year_at_benchmark}}}} / {{{{{self.sav}.break_even_discount}}}} / '
                      f'{{{{{self.sav}.range_low}}}}', self.c)
        self.assertEqual(text, '$500 / none (it costs less) / $20,000')
        avs = cid(self.ctx, 'savings', 'Avsola')
        self.assertEqual(W.fill(f'{{{{{avs}.break_even_discount}}}}', self.c), '9.1%')

    def test_write_retries_failed_sections_and_stubs_the_rest(self):
        st = {'calls': 0, 'retries': 0, 'input_tokens': 0, 'output_tokens': 0, 'cache_read_tokens': 0,
              'cost_usd': 0.0, 'errors': [], 'problems': []}
        safety = {'recommendation_level': 'CONDITIONAL', 'level_reasons': ['prescriber-led'], 'best_overall': None,
                  'lowest_risk': None, 'sensitivity': None}
        tree = {'outcome': 'SELECTED', 'limits': {'width': 3, 'depth': 3, 'min_score': 2.5}, 'tree': [], 'best': None}
        first = sections(self.sav, self.reg, self.study, cost_analysis='It saves $500.',
                         state_rules='Rules [C999].')
        fix = {'sections': {'cost_analysis': {'text': f'Saves {{{{{self.sav}.range_high}}}} [{self.sav}].'}}}
        out = W.write(self.ctx, 'digest', tree, safety, [], Script(first, fix, fix), st)
        self.assertEqual(out['cost_analysis']['text'], f'Saves $45,000 [{self.sav}].')
        self.assertEqual(out['state_rules']['flags'], ['writer_failed'])
        self.assertEqual(out['executive_summary']['flags'], [])
        self.assertEqual((st['calls'], st['retries']), (3, 2))


class FakeLabels:
    def __init__(self):
        self.called = []

    def __call__(self, family, path, ref):
        self.called.append(family)
        return [{'name': 'Remicade', 'role': 'reference', 'ref': 'BLA1', 'has_label': True, 'routes': ['INTRAVENOUS'],
                 'signals': {'latex': {'signal': 'NOT_MENTIONED', 'quotes': []}}},
                {'name': 'Inflectra', 'role': 'alternative', 'ref': 'BLA2', 'has_label': True, 'routes': ['INTRAVENOUS'],
                 'signals': {'latex': {'signal': 'MENTIONED', 'quotes': [{'signal': 'MENTIONED', 'section': 'how',
                                                                          'quote': 'contains natural rubber latex'}]}}},
                {'name': 'Renflexis', 'role': 'alternative', 'ref': 'BLA3', 'has_label': True,
                 'routes': ['INTRAVENOUS'], 'signals': {'latex': {'signal': 'EXPLICIT_FREE', 'quotes': [
                     {'signal': 'EXPLICIT_FREE', 'section': 'how', 'quote': 'not made with natural rubber latex'}]}}},
                {'name': 'Avsola', 'role': 'alternative', 'ref': 'BLA4', 'has_label': True, 'routes': ['INTRAVENOUS'],
                 'signals': {'latex': {'signal': 'NOT_MENTIONED', 'quotes': []}}}]


class TestPipeline(unittest.TestCase):
    def run_synth(self, factors=None):
        s = infliximab_session()
        s.patient_factors = dict(factors or {})
        ctx, _ = ctx_for(s)
        sav, reg, study = cid(ctx, 'savings', 'Inflectra'), cid(ctx, 'regulatory', 'Inflectra'), cid(ctx, 'study_field')
        deps = T.Deps(screen_products=FakeLabels(), writer_backend=lambda: Script(sections(sav, reg, study)),
                      generator_backend=lambda: None, critic_backend=lambda: None)
        with mock.patch.object(P, 'topup', lambda *a, **k: {'status': 'NOTHING_TO_DO', 'extracted': []}), \
                mock.patch.object(P.B.G, 'expand', fake_expand), \
                mock.patch.object(P.B.K, 'score_level', table(SCORES)), \
                mock.patch.object(P.B, 'build_graph', side_effect=ImportError):
            pop, patient = P.synthesize(s, deps, stored_studies={})
        return s, pop, patient

    def test_population_dossier(self):
        s, d, patient = self.run_synth()
        self.assertIsNone(patient)
        self.assertEqual(d['recommendation']['level'], 'CONDITIONAL')                 # prescriber-led biologic
        self.assertEqual(d['recommendation']['best_overall']['node_id'], 'L3-2.1.1')
        self.assertTrue(d['sections']['cost_analysis']['text'].startswith('Saving $500 per patient-year'))
        self.assertEqual([p['product'] for p in d['products']], ['Inflectra', 'Renflexis', 'Avsola'])
        self.assertTrue(d['citations'] and all(c['id'].startswith('C') for c in d['citations']))
        hand = [(st.summary['from'], st.summary['to']) for st in s.steps if st.tool == 'handoff']
        self.assertEqual(hand[0], ('Orchestrator', 'Synthesizer'))
        self.assertEqual(hand[1:4], [('Thought generator', 'Critic'), ('Critic', 'Beam controller'),
                                     ('Beam controller', 'Thought generator')])
        self.assertEqual(hand[-2:], [('Beam controller', 'Safety outputs (code)'),
                                     ('Safety outputs (code)', 'Dossier writer')])
        md = P.render(d)
        self.assertIn('**Recommendation: CONDITIONAL**', md)
        self.assertIn('population-level ranking only', md)

    def test_handoffs_are_written_live_through_langgraph(self):
        """Phase 9: each hand-off is a session step as soon as it happens (the UI polls them), on the LangGraph engine."""
        s = infliximab_session()
        s.patient_factors = {}
        ctx, _ = ctx_for(s)
        sav, reg, study = cid(ctx, 'savings', 'Inflectra'), cid(ctx, 'regulatory', 'Inflectra'), cid(ctx, 'study_field')
        deps = T.Deps(screen_products=FakeLabels(), writer_backend=lambda: Script(sections(sav, reg, study)),
                      generator_backend=lambda: None, critic_backend=lambda: None)
        counts = []
        score = table(SCORES)

        def scoring(nodes, *a, **k):     # when the Critic scores level n, the generator hand-off is already a step
            counts.append(sum(1 for st in s.steps if st.tool == 'handoff'))
            return score(nodes, *a, **k)
        with mock.patch.object(P, 'topup', lambda *a, **k: {'status': 'NOTHING_TO_DO', 'extracted': []}), \
                mock.patch.object(P.B.G, 'expand', fake_expand), mock.patch.object(P.B.K, 'score_level', scoring):
            d, _ = P.synthesize(s, deps, stored_studies={})
        self.assertEqual(d['run']['engine'], 'langgraph')
        self.assertEqual(counts[:3], [2, 5, 8])      # Orchestrator->Synth, then 3 hand-offs per level, live
        hand = [(st.summary['from'], st.summary['to']) for st in s.steps if st.tool == 'handoff']
        self.assertEqual(hand[-2:], [('Beam controller', 'Safety outputs (code)'),
                                     ('Safety outputs (code)', 'Dossier writer')])

    def test_patient_part_only_in_memory_and_flagged_never_chosen(self):
        s, d, patient = self.run_synth({'allergies': ['latex'], 'prior_reaction': None, 'setting': None})
        bp = patient['best_for_patient']
        self.assertEqual(patient['screen']['products']['Inflectra']['status'], 'FLAGGED')
        self.assertNotEqual(bp['product'], 'Inflectra')
        self.assertIn('Inflectra', bp['never_for_this_patient'])
        stored = json.dumps([st.summary for st in s.steps], default=str) + json.dumps(d, default=str)
        self.assertNotIn('latex', stored)                                          # population parts only
        md = P.render(d, patient)
        self.assertIn('Never the recommendation for this patient (FLAGGED): Inflectra', md)


if __name__ == '__main__':
    unittest.main()
