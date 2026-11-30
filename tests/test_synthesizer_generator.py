"""Phase 8.3 thought generator with a scripted fake model (no API calls).

  .venv/bin/python -m pytest tests/test_synthesizer_generator.py -q
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.synthesizer import generator as G  # noqa: E402
from switchagent.synthesizer.claims import build_claim_pack  # noqa: E402
from switchagent.synthesizer.product_score import score_products  # noqa: E402
from tests.test_synthesizer_claims_score import infliximab_session  # noqa: E402

G.PARALLEL = False          # the scripted fake answers in order; parallel calls are tested on their own below


class Script:
    """A fake backend that answers from a list of JSON objects, recording what it was sent."""
    model = 'claude-sonnet-5-5'

    def __init__(self, *answers, stop='end_turn'):
        self.answers, self.sent, self.stop = list(answers), [], stop

    def generate(self, system, messages, schema):
        self.sent.append(json.loads(json.dumps(messages)))
        a = self.answers.pop(0)
        return {'text': a if isinstance(a, str) else json.dumps(a), 'input_tokens': 1000, 'output_tokens': 200,
                'stop_reason': self.stop if self.answers else 'end_turn', 'cache_read_tokens': 0,
                'cache_write_tokens': 0}


def task_text(messages):
    return messages[0]['content'][1]['text']


def ctx_for(session=None):
    pack = build_claim_pack(session or infliximab_session())
    return G.tree_context(pack, score_products(pack)), pack


def cid(ctx, kind, subject=None):
    return next(i for i, c in ctx['claims'].items() if c['kind'] == kind and (subject is None or c['subject'] == subject))


class TestContext(unittest.TestCase):
    def test_products_modes_and_digest(self):
        ctx, _ = ctx_for()
        self.assertEqual([p['product'] for p in ctx['products']], ['Inflectra', 'Renflexis', 'Avsola'])
        self.assertEqual({p['mode'] for p in ctx['products']}, {'prescriber_led'})     # none interchangeable
        d = G.digest(ctx)
        self.assertIn('(savings, COMPUTED)', d)
        self.assertNotIn('Pfizer', d)                                # CONTRADICTED field: not citable, not shown

    def test_interchangeable_with_permitting_state_is_pharmacy_substitution(self):
        s = infliximab_session()
        s.evidence['regulatory:Renflexis:interchangeable:infliximab'].update(status='VERIFIED')
        ctx, _ = ctx_for(s)
        self.assertEqual({p['product']: p['mode'] for p in ctx['products']}['Renflexis'], 'pharmacy_substitution')


class TestLevels(unittest.TestCase):
    def setUp(self):
        self.ctx, _ = ctx_for()
        self.c_sav = cid(self.ctx, 'savings', 'Inflectra')
        self.c_reg = cid(self.ctx, 'regulatory', 'Inflectra')

    def l1(self, **override):
        kids = [{'parent': 'L0-0', 'option': k, 'rationale': f'About {k}.', 'cited_claims': [self.c_reg]}
                for k in G.SCOPES]
        for k, v in override.items():
            next(x for x in kids if x['option'] == k).update(v)
        return {'children': kids}

    def test_level1_accepts_all_three_scopes(self):
        st = G.new_stats()
        kids = G.expand(1, [G.ROOT], self.ctx, Script(self.l1()), st)
        self.assertEqual([k['node_id'] for k in kids], ['L1-1', 'L1-2', 'L1-3'])
        self.assertEqual([k['scope'] for k in kids], ['switch_all', 'new_starts', 'defer'])
        self.assertTrue(kids[2]['leaf'])
        self.assertEqual((st['calls'], st['retries'], st['problems']), (1, 0, []))
        self.assertAlmostEqual(st['cost_usd'], 0.004)                         # 1000 x $2 + 200 x $10 per million

    def test_figures_bad_ids_and_missing_options_are_sent_back(self):
        bad = self.l1(switch_all={'rationale': 'Saves $500 a year.'},
                      new_starts={'cited_claims': ['C999']})
        bad['children'] = [c for c in bad['children'] if c['option'] != 'defer']
        fake = Script(bad, self.l1())
        st = G.new_stats()
        kids = G.expand(1, [G.ROOT], self.ctx, fake, st)
        retry = fake.sent[1][-1]['content']
        self.assertIn('no prices, percentages or currency symbols', retry)
        self.assertIn("['C999']", retry)
        self.assertIn("missing options ['switch_all', 'new_starts', 'defer']", retry)
        self.assertEqual((st['calls'], st['retries']), (2, 1))
        self.assertTrue(all(k['cited_claims'] for k in kids))

    def test_uncited_or_unknown_inline_ids_rejected(self):
        ctx = self.ctx
        _, probs = G.check_children(1, [G.ROOT], [
            {'parent': 'L0-0', 'option': 'defer', 'rationale': 'Wait.', 'cited_claims': []},
            {'parent': 'L0-0', 'option': 'switch_all', 'rationale': 'Per C998 it is fine.', 'cited_claims': [self.c_reg]},
            {'parent': 'L0-0', 'option': 'switch_some', 'rationale': 'x', 'cited_claims': [self.c_reg]}], ctx)
        self.assertEqual(len(probs), 3)
        self.assertIn('cite at least one claim id', probs[0])
        self.assertIn("['C998']", probs[1])
        self.assertIn('option must be one of', probs[2])

    def test_fallback_after_retries_flags_generator_failed(self):
        fake = Script({'children': []}, {'children': []}, {'children': []})
        st = G.new_stats()
        kids = G.expand(1, [G.ROOT], self.ctx, fake, st)
        self.assertEqual(st['calls'], 1 + G.MAX_RETRIES)
        self.assertTrue(all(k['flags'] == ['generator_failed'] and not k['cited_claims'] for k in kids))
        self.assertEqual(len(kids), 3)

    def test_level2_one_child_per_product_and_defer_is_a_leaf(self):
        l1 = G.expand(1, [G.ROOT], self.ctx, Script(self.l1()))
        ans = {'children': [{'parent': p['node_id'], 'option': prod, 'rationale': f'{prod} under {p["scope"]}.',
                             'cited_claims': [self.c_sav]} for p in l1[:2] for prod in ('Inflectra', 'Renflexis', 'Avsola')]}
        fake = Script(ans)
        l2 = G.expand(2, l1, self.ctx, fake)
        self.assertEqual(len(l2), 6)
        self.assertEqual(l2[0]['node_id'], 'L2-1.1')
        self.assertEqual(l2[0]['decision'], f"{G.SCOPES['switch_all']} → Inflectra (prescriber-led switch)")
        self.assertNotIn('L1-3', task_text(fake.sent[0]))                        # defer not expanded
        self.assertEqual(fake.sent[0][0]['content'][0]['cache_control'], {'type': 'ephemeral'})   # claims cached

    def test_level3_conditions_checked_and_capped(self):
        parent = {'node_id': 'L2-1.2', 'decision': 'Switch all → Renflexis (prescriber-led switch)', 'scope': 'switch_all',
                  'product': 'Renflexis', 'mode': 'prescriber_led', 'leaf': False}
        cond = {'timing': 'after contract', 'phasing': 'by clinic', 'exclusions': ['prior failed switch'],
                'monitoring': 'disease activity at each infusion', 'switch_back': 'back to Remicade on loss of response'}

        def kid(name, **kw):
            k = {'parent': 'L2-1.2', 'option': name, 'rationale': 'Phased.', 'cited_claims': [self.c_reg],
                 'conditions': dict(cond)}
            k.update(kw)
            return k
        first = {'children': [kid('a', rationale='Use Inflectra stock first.'), kid('b')]}   # names another product
        second = {'children': [kid('c'), kid('d'), kid('e'), kid('f')]}
        fake = Script(first, second)
        l3 = G.expand(3, [parent], self.ctx, fake)
        self.assertIn('conditions may name only Renflexis', fake.sent[1][-1]['content'])
        self.assertEqual([n['option'] for n in l3], ['b', 'c', 'd'])               # capped at 3
        self.assertEqual(l3[0]['node_id'], 'L3-1.2.1')
        self.assertTrue(all(n['leaf'] and n['conditions'] for n in l3))

    def test_cut_off_or_broken_answer_is_sent_back(self):
        st = G.new_stats()
        fake = Script('{"children": [{"parent": "L0-0", "option": "def', self.l1(), stop='max_tokens')
        kids = G.expand(1, [G.ROOT], self.ctx, fake, st)
        self.assertIn('cut off at the output limit', fake.sent[1][-1]['content'])
        self.assertEqual(st['errors'], ['level 1: answer cut off at the output limit'])
        self.assertTrue(all(k['cited_claims'] for k in kids))
        fake = Script('not json', self.l1())
        G.expand(1, [G.ROOT], self.ctx, fake)
        self.assertIn('not a JSON object', fake.sent[1][-1]['content'])

    def test_too_many_citations_rejected(self):
        many = list(self.ctx['claims'])[:G.MAX_CITED + 5]
        _, probs = G.check_children(1, [G.ROOT], [{'parent': 'L0-0', 'option': 'defer', 'rationale': 'Wait.',
                                                   'cited_claims': many}], self.ctx)
        self.assertIn('cite at most 8', probs[0])

    def test_cache_reads_are_priced_at_a_tenth(self):
        self.assertAlmostEqual(G._cost('claude-sonnet-5-5', 1000, 0, cache_read=10000, cache_write=0), 0.004)
        self.assertAlmostEqual(G._cost('claude-sonnet-5-5', 0, 0, cache_write=1000), 0.0025)

    def test_parallel_jobs_keep_order_and_exact_totals(self):
        import time
        G.PARALLEL = True
        try:
            def job(i):
                def run(st):
                    time.sleep(0.02 * (3 - i))              # later jobs finish first
                    st['calls'] += 1
                    st['cost_usd'] += 0.01
                    st['errors'].append(f'e{i}')
                    return i
                return run
            total = G.new_stats()
            self.assertEqual(G.parallel([job(i) for i in range(3)], total), [0, 1, 2])
            self.assertEqual((total['calls'], total['cost_usd'], total['errors']), (3, 0.03, ['e0', 'e1', 'e2']))
        finally:
            G.PARALLEL = False

    def test_no_patient_data_reaches_the_model(self):
        fake = Script(self.l1())
        G.expand(1, [G.ROOT], self.ctx, fake)
        self.assertNotIn('latex', json.dumps(fake.sent))


if __name__ == '__main__':
    unittest.main()
