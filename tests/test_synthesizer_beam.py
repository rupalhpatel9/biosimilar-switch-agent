"""Phase 8.5 beam controller with the generator and critic replaced by scripted stand-ins (no API calls).

  .venv/bin/python -m pytest tests/test_synthesizer_beam.py -q
"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.synthesizer import beam as B  # noqa: E402
from switchagent.synthesizer import generator as G  # noqa: E402
from tests.test_synthesizer_generator import ctx_for  # noqa: E402


def node(nid, w, risk=3, **kw):
    return dict({'node_id': nid, 'scored': True, 'weighted': w, 'scores': {'risk': risk}, 'flags': [],
                 'decision': nid, 'level': 2}, **kw)


class TestPruneSelect(unittest.TestCase):
    def test_prune_rules(self):
        ns = [node('a', 3.0), node('b', 2.4), node('c', 2.0, flags=['critic_disagreement']),
              node('d', 4.0, hard_fail='not confirmed as a licensed alternative'),
              {'node_id': 'e', 'scored': False}]
        alive = B.prune(ns)
        self.assertEqual([n['node_id'] for n in alive], ['a', 'c'])
        self.assertEqual(ns[1]['reason'], 'weighted score 2.4 below 2.5')
        self.assertIn('hard constraint', ns[3]['reason'])
        self.assertIn('disagree', ns[2]['note'])

    def test_beam_order_near_ties_and_edge_tie(self):
        ns = [node('a', 3.5, risk=2), node('b', 3.4, risk=4), node('c', 3.0), node('d', 2.9, risk=3), node('e', 2.6)]
        kept = B.select(ns)
        self.assertEqual([n['node_id'] for n in kept], ['b', 'a', 'c', 'd'])   # b: within .2, lower risk; d ties c
        self.assertIn('lower risk ranks first', ns[1]['tie_rule'])
        self.assertEqual(ns[2]['tie_with'], ['d'])
        self.assertEqual(ns[3]['note'], 'tie at the beam edge: kept')
        self.assertEqual((ns[4]['status'], ns[4]['reason']), ('pruned', 'outside the beam (rank 5 of 5)'))


def fake_expand(level, parents, ctx, backend, stats=None):
    parents = [p for p in parents if not p.get('leaf')]
    acc = {}
    if level == 3:
        acc = {p['node_id']: [{'option': f'set {i}', 'rationale': 'r', 'cited_claims': ['C1'],
                               'conditions': {'timing': 't'}} for i in (1, 2)] for p in parents}
    stats and stats.update(calls=stats['calls'] + 1)
    return G.build_children(level, parents, acc, ctx)


def table(scores, cost_per_call=0.0):
    def fake_score(nodes, ctx, backend, digest, stats=None):
        for n in nodes:
            if n.get('scope') == 'defer':
                n.update(scored=False, weighted=None)
                continue
            key = (n['level'], n.get('scope'), n.get('product'), n.get('option'))
            w, risk = next((v for k, v in scores.items() if all(a is None or a == b for a, b in zip(k, key))), (3.0, 3))
            n.update(scored=True, weighted=w, scores={'evidence': 3, 'regulatory': 3, 'savings': 1, 'risk': risk, 'gaps': 5},
                     flags=n.get('flags', []))
            if n.get('product') == 'Avsola':
                n['hard_fail'] = None
        if stats is not None:
            stats['cost_usd'] = round(stats['cost_usd'] + cost_per_call, 5)
        return nodes
    return fake_score


SCORES = {(1, 'switch_all', None, None): (3.0, 2), (1, 'new_starts', None, None): (3.2, 3),
          (2, None, 'Avsola', None): (1.2, 1), (2, 'new_starts', 'Inflectra', None): (3.6, 4),
          (2, 'switch_all', 'Inflectra', None): (3.3, 3), (2, 'switch_all', 'Renflexis', None): (2.9, 3),
          (2, 'new_starts', 'Renflexis', None): (2.6, 3),
          (3, 'new_starts', 'Inflectra', 'set 1'): (3.7, 4), (3, 'new_starts', 'Inflectra', 'set 2'): (3.1, 3),
          (3, None, None, None): (2.8, 3)}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


class TestRunTree(unittest.TestCase):
    def run_with(self, scores, cost=0.0, engine='loop'):
        ctx, _ = ctx_for()
        with mock.patch.object(B.G, 'expand', fake_expand), mock.patch.object(B.K, 'score_level', table(scores, cost)):
            return B.run_tree(ctx, None, None, clock=Clock(), engine=engine)

    def test_full_tree(self):
        r = self.run_with(SCORES)
        self.assertEqual((r['outcome'], r['engine'], r['depth_reached']), ('SELECTED', 'loop', 3))
        self.assertEqual(r['best']['node_id'], 'L3-2.1.1')                     # new starts → Inflectra → set 1
        by = {n['node_id']: n for n in r['tree']}
        self.assertEqual(by['L1-3']['status'], 'fallback')                       # defer
        self.assertTrue(all(n['status'] == 'pruned' and 'below 2.5' in n['reason']
                            for n in r['tree'] if n.get('product') == 'Avsola'))
        l2_kept = [n['node_id'] for n in r['tree'] if n['level'] == 2 and n['status'] == 'kept']
        self.assertEqual(len(l2_kept), 3)                                        # beam width
        self.assertEqual(len([n for n in r['tree'] if n['level'] == 3]), 6)      # 2 sets x 3 kept parents
        self.assertEqual([x['agent'] for x in r['log'][:3]], ['Thought generator', 'Critic', 'Beam controller'])

    def test_defer_when_no_scope_reaches_the_minimum(self):
        r = self.run_with({(1, None, None, None): (2.0, 2)})
        self.assertEqual((r['outcome'], r['depth_reached'], r['best']), ('DEFER', 1, None))
        self.assertEqual(len(r['defer_reasons']), 2)
        self.assertIn('below 2.5', r['defer_reasons'][0])

    def test_budget_stop_gives_incomplete(self):
        r = self.run_with(SCORES, cost=0.7)                                      # over the cap after level 1
        self.assertEqual((r['outcome'], r['stop'], r['depth_reached']), ('INCOMPLETE', 'stopped_budget', 1))
        self.assertEqual(r['best']['node_id'], 'L1-2')

    @unittest.skipUnless(importlib.util.find_spec('langgraph'), 'LangGraph not installed here')
    def test_langgraph_engine_gives_the_same_tree(self):
        a, b = self.run_with(SCORES, engine='loop'), self.run_with(SCORES, engine='langgraph')
        self.assertEqual(b['engine'], 'langgraph')
        self.assertEqual(a['best']['node_id'], b['best']['node_id'])
        self.assertEqual([(n['node_id'], n['status']) for n in a['tree']], [(n['node_id'], n['status']) for n in b['tree']])


if __name__ == '__main__':
    unittest.main()
