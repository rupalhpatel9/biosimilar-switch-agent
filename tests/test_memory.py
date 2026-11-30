"""Phase 10 offline tests: freshness rules, change comparison, dossier history, reuse, MCP tools ($0, no database).

  .venv/bin/python -m pytest tests/test_memory.py -q
"""
import copy
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from switchagent.memory import freshness as F, history as H, mcp_server as M, reuse as R  # noqa: E402
from switchagent.orchestrator import tools as T  # noqa: E402

X1 = json.loads((ROOT / 'reports/phase8_final_2026-11-20/X1_dossier.json').read_text())
X3 = json.loads((ROOT / 'reports/phase8_final_2026-11-20/X3_dossier.json').read_text())


class FakeDB:
    """Just enough of switchagent.db.query for the history module's statements."""
    def __init__(self):
        self.dossiers, self.claims = {}, {}

    def query(self, sql, args=()):
        s = ' '.join(sql.split())
        if 'to_regclass' in s:
            return [{'t': 'agent.dossier_claim'}]
        if s.startswith('INSERT INTO agent.dossier ('):
            (did, fam, path, ref, q, lvl, best, das, snap, src, dj) = args
            prev = self.dossiers.get(did, {})
            self.dossiers[did] = {'dossier_id': did, 'family': fam, 'path': path, 'reference': ref, 'question': q,
                                  'level': lvl, 'best_product': best, 'data_as_of': json.loads(das),
                                  'snapshot': json.loads(snap), 'source': src, 'dossier': json.loads(dj),
                                  'created_at': prev.get('created_at', datetime.now(timezone.utc))}
            return [{'?column?': 1}]
        if s.startswith('INSERT INTO agent.dossier_claim'):
            self.claims.setdefault((args[0], args[1]), dict(zip(
                ('dossier_id', 'claim_id', 'kind', 'status', 'text', 'source', 'source_url', 'quote', 'qualifier',
                 'as_of', 'time_sensitive'), args)))
            return [{'?column?': 1}]
        if 'FROM agent.dossier WHERE family' in s:
            rows = [r for r in self.dossiers.values() if r['family'] == args[0]
                    and ('lower(reference)' not in s or r['reference'].lower() == args[1].lower())]
            rows.sort(key=lambda r: r['created_at'], reverse=True)
            return [{k: v for k, v in r.items() if k != 'dossier'} for r in rows][:args[-1]]
        if 'FROM agent.dossier WHERE dossier_id' in s:
            r = self.dossiers.get(args[0])
            return [dict(r)] if r else []
        if s.startswith('SELECT * FROM agent.dossier_claim'):
            rows = [c for (d, _), c in self.claims.items() if d == args[0] and (len(args) < 2 or c['kind'] == args[1])]
            return sorted(rows, key=lambda c: int(c['claim_id'][1:]))
        raise AssertionError(f'unexpected SQL: {s[:80]}')


def snap():
    return F.snapshot_from_dossier(X1, studies=['PMID:28502609', 'PMID:30762274'])


class TestFreshness(unittest.TestCase):
    def test_snapshot_of_a_dossier(self):
        s = snap()
        self.assertEqual(set(s['products']), {'Avsola', 'Inflectra', 'Renflexis', 'Ixifi'})
        self.assertFalse(s['products']['Inflectra']['interchangeable'])
        self.assertAlmostEqual(s['prices']['_reference'], 2.9856)
        self.assertTrue(s['state_rules'] and s['price_as_of'])
        self.assertEqual(s['studies_source'], 'store')
        self.assertEqual(F.snapshot_from_dossier(X1)['studies_source'], 'not recorded')

    def test_no_changes_against_itself(self):
        self.assertEqual(F.compare(snap(), snap()), [])

    def test_changes_are_found(self):
        old, new = snap(), snap()
        new['products']['Inflectra']['interchangeable'] = True
        new['products']['Zymfentra'] = {'active': True, 'interchangeable': False}
        new['prices']['Avsola'] = round(old['prices']['Avsola'] * 1.10, 4)          # +10%: a change
        new['prices']['Renflexis'] = round(old['prices']['Renflexis'] * 1.02, 4)    # +2%: not a change
        st = sorted(new['state_rules'])[0]
        new['state_rules'][st]['substitution'] = 'mandatory' if new['state_rules'][st]['substitution'] != 'mandatory' else 'permitted'
        new['studies'] = old['studies'] + ['PMID:99']
        new['data_as_of'] = dict(old['data_as_of'], purple_book='2026-11')
        whats = [c['what'] for c in F.compare(old, new)]
        self.assertIn('Inflectra: interchangeability changed', whats)
        self.assertIn('Zymfentra is a new alternative', whats)
        self.assertTrue(any(w.startswith('Avsola benchmark price changed by +10.0%') for w in whats))
        self.assertFalse(any(w.startswith('Renflexis benchmark') for w in whats))
        self.assertTrue(any(w.startswith(f'{st} rule changed') for w in whats))
        self.assertIn('1 newly verified study in the store', whats)
        self.assertIn('data', {c['kind'] for c in F.compare(old, new)})

    def test_review_age_and_recommendation(self):
        now = datetime.now(timezone.utc)
        row = {'dossier_id': 'a', 'created_at': now - timedelta(days=3), 'snapshot': snap()}
        r = F.review(row, snap())
        self.assertEqual((r['recommend'], r['age_days'], r['stale']), ('open', 3, False))
        row['created_at'] = now - timedelta(days=31)
        r = F.review(row, snap())
        self.assertEqual((r['recommend'], r['stale']), ('rebuild', True))
        row['created_at'] = now
        changed = snap()
        changed['products']['Avsola']['active'] = False
        self.assertEqual(F.review(row, changed)['recommend'], 'rebuild')
        new_release = snap()
        new_release['data_as_of'] = {'purple_book': '2026-11', 'orange_book': '2026-11'}
        self.assertEqual(F.review(row, new_release)['recommend'], 'open')        # a new file, same facts
        row['snapshot'] = F.snapshot_from_dossier(X1)                              # back-filled
        self.assertIn('not recorded', F.review(row, snap())['notes'][-1])

    def test_old_state_rule_is_flagged(self):
        s = snap()
        st = sorted(s['state_rules'])[0]
        s['state_rules'][st]['as_of'] = '2025-01-01'
        self.assertTrue(any('re-verify' in n for n in F.notes(s)))

    def test_snapshot_now_is_code_only(self):
        from tests.test_orchestrator_tools import Fake
        s = F.snapshot_now('infliximab', 'biologic', 'Remicade', deps=Fake().deps(), studies=[])
        self.assertEqual(s['cost_usd'], 0)
        self.assertIn('Inflectra', s['products'])
        with self.assertRaises(ValueError):
            F.snapshot_now('adalimumab', 'biologic', 'Remicade', deps=Fake().deps(), studies=[])


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()

    def test_save_get_latest_claims(self):
        self.assertTrue(H.save(X1, snap(), db=self.db))
        row = H.get(X1['session_id'], db=self.db)
        self.assertEqual((row['family'], row['reference'], row['level']), ('infliximab', 'Remicade', 'CONDITIONAL'))
        self.assertEqual(row['best_product'], 'Inflectra')
        self.assertEqual(len(H.claims(X1['session_id'], db=self.db)), len(X1['citations']))
        self.assertTrue(all(c['kind'] == 'savings' for c in H.claims(X1['session_id'], 'savings', db=self.db)))
        self.assertEqual(str(H.latest('infliximab', 'remicade', db=self.db)['dossier_id']), X1['session_id'])
        self.assertIsNone(H.latest('infliximab', 'Remicade', db=self.db, exclude=X1['session_id']))

    def test_patient_fit_never_stored(self):
        H.save(X3, F.snapshot_from_dossier(X3), db=self.db)
        stored = self.db.dossiers[X3['session_id']]['dossier']
        self.assertNotIn('patient_fit', stored)
        self.assertNotIn('latex', json.dumps(stored['gaps']))
        with self.assertRaises(ValueError):
            H.population(dict(X1, extra={'allergies': ['latex']}))

    def test_no_table_means_no_memory(self):
        class NoTable:
            def query(self, *a):
                return [{'t': None}]
        self.assertFalse(H.save(X1, snap(), db=NoTable()))
        self.assertEqual(H.history('infliximab', db=NoTable()), [])


class FakeSession:
    def __init__(self, dossier, bump=1.0):
        self.plan = {'alternatives': dossier['drug']['alternatives']}
        self.resolved = {'family': 'infliximab', 'data_as_of': dossier['drug']['data_as_of']}
        self._calc = {'savings_scenarios': {'source': 'part_b', 'as_of': dossier['cost_table'][0]['as_of'], 'results': [
            {'alternative': r['alternative'], 'reference_price': r['reference_price'],
             'alternative_price': round(r['alternative_price'] * bump, 4)} for r in dossier['cost_table']]},
            'state_rules': {'rules': dossier['state_rules']}}


class TestReuse(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        old = dict(X1, session_id='11111111-1111-1111-1111-111111111111')
        H.save(old, snap(), db=self.db)
        self.db.dossiers[old['session_id']]['created_at'] -= timedelta(days=2)

    def test_remember_lists_changes_and_stores(self):
        new = copy.deepcopy(X1)
        new['session_id'] = '22222222-2222-2222-2222-222222222222'
        R.remember(FakeSession(X1, bump=1.2), new, db=self.db, studies=snap()['studies'] + ['PMID:5'])
        mem = new['memory']
        self.assertTrue(mem['stored'])
        self.assertEqual(mem['previous']['dossier_id'], '11111111-1111-1111-1111-111111111111')
        whats = [c['what'] for c in mem['changes']]
        self.assertTrue(any('benchmark price changed by +20.0%' in w for w in whats))
        self.assertIn('1 newly verified study in the store', whats)
        self.assertIn(new['session_id'], self.db.dossiers)

    def test_remember_never_raises(self):
        d = copy.deepcopy(X1)
        R.remember(object(), d, db=self.db, studies=[])
        self.assertIn('error', d['memory'])

    def test_recheck_and_stored_view(self):
        rc = R.recheck('11111111-1111-1111-1111-111111111111', db=self.db, now_snapshot=dict(snap(), cost_usd=0))
        self.assertEqual((rc['recommend'], rc['cost_usd'], rc['age_days']), ('open', 0, 2))
        view = R.stored_view(H.get('11111111-1111-1111-1111-111111111111', db=self.db), rc)
        self.assertTrue(view['memory_reuse']['reused'])
        self.assertEqual(R.recheck('33333333-3333-3333-3333-333333333333', db=self.db)['error'],
                         'no stored dossier with this id')

    def test_patient_fit_on_stored_dossier(self):
        from tests.test_synthesizer_dossier import FakeLabels
        pop = H.population(X1)

        class D:
            screen_products = FakeLabels()
        pf = R.patient_fit(pop, {'allergies': ['latex']}, deps=D())
        self.assertTrue(pf['screen']['screened'])
        self.assertEqual(pf['screen']['products']['Inflectra']['status'], 'FLAGGED')
        self.assertNotEqual(pf['best_for_patient']['product'], 'Inflectra')        # FLAGGED never chosen
        self.assertIn('Inflectra', pf['best_for_patient']['never_for_this_patient'])


class TestServerAndMCP(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        H.save(X1, snap(), db=self.db)
        self.p = mock.patch.object(H, '_db', lambda: self.db)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_server_memory_recheck_dossier(self):
        from switchagent import server
        m = server._memory({'family': 'infliximab', 'reference': 'Remicade'})
        self.assertEqual(m['dossiers'][0]['dossier_id'], X1['session_id'])
        with mock.patch.object(F, 'snapshot_now', lambda *a, **k: dict(snap(), cost_usd=0, checked_at='t')):
            rc = server._recheck({'id': X1['session_id']})
        self.assertEqual(rc['recommend'], 'open')
        d = server._dossier({'id': X1['session_id']})
        self.assertEqual(d['memory_reuse']['checked_at'], 't')
        self.assertIn('patient_fit_note', d)
        self.assertIn('patient factors', server._dossier({'id': X1['session_id'], 'allergies': 'peanut'})['error'])
        self.assertIn('error', server._recheck({'id': '../x'}))

    def test_mcp_tools(self):
        self.assertEqual(M.dossier_history('Infliximab')[0]['dossier_id'], X1['session_id'])
        g = M.get_dossier(X1['session_id'])
        self.assertEqual(g['recommendation']['level'], 'CONDITIONAL')
        self.assertNotIn('citations', g)
        self.assertIn('citations', M.get_dossier(X1['session_id'], full=True))
        self.assertTrue(M.get_claims(X1['session_id'], 'regulatory'))
        self.assertIn('error', M.get_dossier('00000000-0000-0000-0000-000000000000'))
        try:
            import mcp  # noqa: F401
        except ImportError:
            self.skipTest('mcp package not installed here')
        import asyncio
        srv = M.build()
        self.assertEqual(srv.name, M.NAME)
        names = sorted(t.name for t in asyncio.run(srv.list_tools()))
        self.assertEqual(names, ['dossier_history', 'freshness', 'get_claims', 'get_dossier'])


class TestRunStoresDossier(unittest.TestCase):
    def test_run_calls_remember_only_with_a_persistent_store(self):
        from switchagent.orchestrator import agent as A
        from switchagent.orchestrator.session import MemoryStore
        from tests.test_orchestrator_agent import FakeLLM, ai
        from tests.test_orchestrator_tools import Fake
        import switchagent.synthesizer.synth_pipeline as P
        seen = []
        script = lambda: [ai('', [('resolve_drug', {'name': 'Remicade'})]), ai('Answer.')]  # noqa: E731

        class PStore(MemoryStore):
            persistent = True
        with mock.patch.object(P, 'synthesize', lambda *a, **k: (copy.deepcopy(X1), None)), \
                mock.patch.object(R, 'remember', lambda s, d, **k: seen.append(d['session_id']) or d.update(memory={'stored': True})):
            out = A.run('Remicade?', deps=Fake().deps(), llm=FakeLLM(script()), store=PStore(), synthesize=True)
            self.assertEqual(seen, [X1['session_id']])
            self.assertTrue(out['dossier']['memory']['stored'])
            A.run('Remicade?', deps=Fake().deps(), llm=FakeLLM(script()), store=MemoryStore(), synthesize=True)
            self.assertEqual(len(seen), 1)


if __name__ == '__main__':
    unittest.main()
