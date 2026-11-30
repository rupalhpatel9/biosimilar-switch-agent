"""Phase 8.4 critic with a scripted fake model (no API calls).

  .venv/bin/python -m pytest tests/test_synthesizer_critic.py -q
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.synthesizer import critic as K  # noqa: E402
from switchagent.synthesizer import generator as G  # noqa: E402
from tests.test_synthesizer_generator import Script, cid, ctx_for, task_text  # noqa: E402


def level1(ctx):
    return G.build_children(1, [G.ROOT], {'L0-0': []}, ctx)


def level2(ctx, parents):
    return G.build_children(2, [p for p in parents if not p.get('leaf')], {}, ctx)


def ans(nid, ev, rk, cites):
    return {'node_id': nid, 'evidence': ev, 'risk': rk, 'evidence_reason': 'r', 'risk_reason': 'r',
            'cited_claims': cites}


class TestCodeScores(unittest.TestCase):
    def setUp(self):
        self.ctx, _ = ctx_for()
        self.l1 = level1(self.ctx)
        self.l2 = {(n['scope'], n['product']): n for n in level2(self.ctx, self.l1)}

    def test_level2_hand_worked(self):
        c = K.code_scores(self.l2[('switch_all', 'Inflectra')], self.ctx)
        self.assertEqual((c['regulatory'], c['savings'], c['gaps']), (3, 0.5, 5))      # 5 x .05/.5
        c = K.code_scores(self.l2[('new_starts', 'Inflectra')], self.ctx)
        self.assertEqual((c['regulatory'], c['savings']), (4, 0.25))                    # half weight
        c = K.code_scores(self.l2[('switch_all', 'Avsola')], self.ctx)
        self.assertEqual((c['savings'], c['gaps']), (0.0, 3))                           # costs more; evidence gap
        self.assertIn('costs more', c['reasons']['savings'])

    def test_level1_takes_the_best_product(self):
        c = K.code_scores(self.l1[0], self.ctx)                                         # switch_all
        self.assertEqual((c['regulatory'], c['savings'], c['gaps']), (3, 1.5, 5))      # Renflexis saving .15
        self.assertIn('Renflexis', c['reasons']['savings'])

    def test_weighted(self):
        self.assertEqual(K.weighted({'evidence': 4, 'regulatory': 3, 'savings': 1.5, 'risk': 3, 'gaps': 5}), 3.2)   # 1.2 + .6 + .3 + .6 + .5


class TestCritic(unittest.TestCase):
    def setUp(self):
        self.ctx, _ = ctx_for()
        self.l1 = level1(self.ctx)
        self.study = cid(self.ctx, 'study_field')
        self.reg = cid(self.ctx, 'regulatory')
        self.dig = G.digest(self.ctx)

    def test_scores_twice_in_reverse_order_and_averages(self):
        a, b = self.l1[0]['node_id'], self.l1[1]['node_id']
        run1 = {'scores': [ans(a, 4, 3, [self.study, self.reg]), ans(b, 3, 4, [self.study])]}
        run2 = {'scores': [ans(b, 3, 4, [self.study]), ans(a, 4, 2, [self.study, self.reg])]}
        fake, st = Script(run1, run2), K.new_stats()
        nodes = K.score_level(self.l1, self.ctx, fake, self.dig, st)
        first, second = task_text(fake.sent[0]), task_text(fake.sent[1])
        self.assertLess(first.index(a), first.index(b))
        self.assertLess(second.index(b), second.index(a))                  # reversed for the second run
        n = nodes[0]
        self.assertEqual(n['score_runs'], [3.2, 3.0])                       # 4x.3+3x.2+1.5x.2+3x.2+5x.1 ; risk 2
        self.assertEqual(n['weighted'], 3.1)
        self.assertEqual(n['scores']['risk'], 2.5)
        self.assertNotIn('critic_disagreement', n['flags'])
        self.assertFalse(nodes[2]['scored'])                                 # defer
        self.assertIsNone(nodes[2]['weighted'])
        self.assertEqual(st['calls'], 2)

    def test_disagreement_flag(self):
        a, b = self.l1[0]['node_id'], self.l1[1]['node_id']
        fake = Script({'scores': [ans(a, 5, 5, [self.study]), ans(b, 3, 3, [self.study])]},
                      {'scores': [ans(b, 3, 3, [self.study]), ans(a, 1, 1, [self.study])]})
        n = K.score_level(self.l1, self.ctx, fake, self.dig)[0]
        self.assertIn('critic_disagreement', n['flags'])                    # 5,5 vs 1,1: 2.0 points apart

    def test_uncited_scores_become_zero(self):
        a, b = self.l1[0]['node_id'], self.l1[1]['node_id']
        one = {'scores': [ans(a, 4, 4, [self.reg]), ans(b, 4, 4, [])]}      # a: no study claim; b: nothing cited
        n = K.score_level(self.l1, self.ctx, Script(one, one), self.dig)
        self.assertEqual((n[0]['scores']['evidence'], n[0]['scores']['risk']), (0, 4))
        self.assertIn('uncited_evidence', n[0]['flags'])
        self.assertEqual((n[1]['scores']['evidence'], n[1]['scores']['risk']), (0, 0))
        self.assertIn('uncited_risk', n[1]['flags'])

    def test_bad_answers_retried_then_failed(self):
        a, b = self.l1[0]['node_id'], self.l1[1]['node_id']
        bad = {'scores': [ans(a, 7, 3, [self.study]), ans(b, 3, 3, ['C999'])]}
        good_a = {'scores': [ans(a, 4, 3, [self.study])]}
        fake = Script(bad, good_a, {'scores': []},                         # run 1: b never answered
                      {'scores': [ans(b, 3, 3, [self.study]), ans(a, 4, 3, [self.study])]})
        st = K.new_stats()
        n = K.score_level(self.l1, self.ctx, fake, self.dig, st)
        retry = fake.sent[1][-1]['content']
        self.assertIn("['evidence'] must be whole numbers 0-5", retry)
        self.assertIn("['C999']", retry)
        self.assertIn('critic_failed', n[1]['flags'])                       # run 1 failed for b
        self.assertEqual(n[1]['critic'][0]['evidence'], 0)
        self.assertEqual(n[1]['critic'][1]['evidence'], 3)
        self.assertEqual(st['calls'], 4)

    def test_hard_fail_for_unconfirmed_product(self):
        ctx = dict(self.ctx, products=[dict(p) for p in self.ctx['products']])
        ctx['products'][0]['labels'] = ctx['products'][0]['labels'] + ['regulatory gap']
        node = {'node_id': 'L2-1.1', 'level': 2, 'scope': 'switch_all', 'product': ctx['products'][0]['product'],
                'decision': 'x', 'rationale': 'y'}
        c = K.code_scores(node, ctx)
        self.assertEqual((c['regulatory'], c['hard_fail']), (0, 'not confirmed as a licensed alternative'))

    def test_every_node_of_a_product_sees_its_verified_studies(self):
        line = K.product_evidence_line(self.ctx, 'Inflectra')
        self.assertTrue(line.startswith('Inflectra: PMID:28502609 (rct ['))
        self.assertIn('outcome PASS VERIFIED', line)
        self.assertEqual(K.product_evidence_line(self.ctx, 'Avsola'), 'Avsola: no verified switching study names it')
        one = {'scores': [ans(self.l1[0]['node_id'], 3, 3, [self.study]), ans(self.l1[1]['node_id'], 3, 3, [self.study])]}
        fake = Script(one, one)
        K.score_level(self.l1, self.ctx, fake, self.dig)
        txt = task_text(fake.sent[0])
        self.assertEqual(txt.count('verified switching studies (code): Renflexis'), 2)   # scope nodes: every product

    def test_level3_conditions_reach_the_critic_but_no_patient_data(self):
        node = {'node_id': 'L3-1.1.1', 'level': 3, 'scope': 'switch_all', 'product': 'Inflectra', 'mode': 'prescriber_led',
                'decision': 'Switch all → Inflectra → waves', 'rationale': 'Waves.',
                'conditions': {'timing': 't', 'phasing': 'waves', 'exclusions': ['prior failed switch'],
                               'monitoring': 'm', 'switch_back': 's'}}
        one = {'scores': [ans('L3-1.1.1', 4, 4, [self.study])]}
        fake = Script(one, one)
        K.score_level([node], self.ctx, fake, self.dig)
        self.assertIn('exclusions: [\'prior failed switch\']', task_text(fake.sent[0]))
        self.assertNotIn('latex', json.dumps(fake.sent))


if __name__ == '__main__':
    unittest.main()
