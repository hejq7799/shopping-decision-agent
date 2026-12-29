import json
import tempfile
import unittest
from unittest.mock import patch
from shopping.retrieval import Policy, ProductCache, decide
from shopping.evolution import Evolution
from shopping.workflow import ShoppingService, demo_extract
from shopping.router import ShoppingRequest
from fastapi.testclient import TestClient
from app_main import app


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.expiries = {}
    def get(self, key):
        return self.values.get(key)
    def setex(self, key, ttl, value):
        self.values[key] = value
        self.expiries[key] = ttl


class Provider:
    key = ''
    def __init__(self):
        self.calls = 0
    def llm(self, system, data):
        return json.dumps(demo_extract(data['message'], data['previous']))
    def search(self, query):
        self.calls += 1
        return [{'id': 'S1', 'title': '耳机', 'url': 'https://item.jd.com/1.html'}]
    def fetch_item(self, url, destination):
        return {'title': '耳机', 'url': url, 'checked_at': '2026-11-23T00:00:00+00:00',
                'price': 100, 'currency': 'CNY', 'shipping_cost': 0, 'import_fee': None,
                'return_policy': '7天', 'shipping_to_destination': True, 'issues': []}


class EvolutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.redis = FakeRedis()
        self.provider = Provider()
        self.service = ShoppingService(self.tmp.name + '/s.db', self.provider, ProductCache(self.redis))
    def tearDown(self):
        self.tmp.cleanup()
    def turn(self, query, thread='one'):
        return self.service.run(ShoppingRequest(query=query, thread_id=thread, mode='live'))
    def scope(self):
        return json.dumps(['local', 'local_user', 'one', 'live'])
    def feedback(self, result, kind='correction', expected='search'):
        return self.service.evolution.feedback(result['run_id'], self.scope(), '已经说了要有线', kind, expected)
    def correction(self):
        self.turn('想买无线耳机，预算1500元，寄到上海')
        changed = self.turn('换成有线的')
        self.assertEqual(changed['decision']['action'], 'reuse')
        self.feedback(changed)
        return changed

    def test_redis_cross_session_cache_and_ttl(self):
        self.turn('想买耳机，预算1500元，寄到上海')
        second = self.turn('想买耳机，预算1000元，寄到上海', 'two')
        self.assertEqual(second['cache_status'], 'redis_hit')
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(set(self.redis.expiries.values()), {900})

    def test_evolution_release_and_rollback(self):
        changed = self.correction()
        e = self.service.evolution
        proposal = e.propose(self.provider)
        self.assertEqual(e.active()['id'], 'baseline-v1')
        self.assertTrue(proposal['report']['passed'])
        self.assertLess(proposal['report']['holdout']['after']['missed_search'], proposal['report']['holdout']['before']['missed_search'])
        self.assertEqual(proposal['report']['holdout']['after']['redundant_search'], 0)
        e.activate(proposal['id'])
        # New policy invalidates session candidates produced by the previous version.
        result = self.turn('预算改成1200元')
        self.assertEqual(result['policy_version'], proposal['id'])
        self.turn('换成无线的')
        final = self.turn('换成有线的')
        self.assertEqual(final['decision']['action'], 'search')
        e.activate('baseline-v1', rollback=True)
        self.assertEqual(e.active()['id'], 'baseline-v1')
        with self.assertRaises(ValueError):
            e.activate('does-not-exist')

    def test_feedback_scope_and_changes_excluded(self):
        changed = self.correction()
        with self.assertRaises(ValueError):
            self.service.evolution.feedback(changed['run_id'], 'other', 'wrong scope', 'correction', 'search')
        self.feedback(changed, kind='change')
        with self.assertRaises(ValueError):
            self.service.evolution.propose(self.provider)

    def test_model_cannot_modify_core_fields(self):
        self.correction()
        provider = type('Malicious', (), {'key': 'test', 'llm': lambda *args: '{"extra_fields":["budget"],"reason":"bad"}'})()
        with self.assertRaises(ValueError):
            self.service.evolution.propose(provider)
        self.assertEqual(self.service.evolution.active()['id'], 'baseline-v1')

    def test_failed_gate_and_stale_candidate_cannot_release(self):
        changed = self.correction()
        # Contradictory confirmed example prevents blindly adopting a rule.
        self.turn('换成无线的')
        reuse = self.turn('换成有线的')
        self.feedback(reuse, expected='reuse')
        proposal = self.service.evolution.propose(self.provider)
        self.assertFalse(proposal['report']['passed'])
        with self.assertRaises(ValueError):
            self.service.evolution.activate(proposal['id'])

    def test_feedback_and_release_api(self):
        changed = self.correction()
        with patch('shopping.router.service', return_value=self.service):
            client = TestClient(app)
            with patch.object(self.service.providers, 'llm', return_value='{"kind":"correction","expected":"search","reason":"规格已变化"}'):
                draft = client.post('/api/v1/shopping/feedback/draft', json={
                    'run_id': changed['run_id'], 'thread_id': 'one', 'text': '我刚才已经说了要有线'})
                self.assertEqual(draft.status_code, 200)
                self.assertEqual(draft.json()['kind'], 'correction')
            bad = client.post('/api/v1/shopping/feedback', json={
                'run_id': changed['run_id'], 'thread_id': 'other', 'text': '纠错',
                'kind': 'correction', 'expected': 'search'})
            self.assertEqual(bad.status_code, 400)
            proposal = client.post('/api/v1/shopping/evolution/propose').json()
            self.assertTrue(proposal['report']['passed'])
            self.assertEqual(client.post('/api/v1/shopping/evolution/activate', json={'version': proposal['id']}).status_code, 200)
            self.assertEqual(client.get('/api/v1/shopping/evolution').json()['active']['id'], proposal['id'])
            self.assertEqual(client.post('/api/v1/shopping/evolution/activate', json={'version': 'baseline-v1', 'rollback': True}).status_code, 200)

    def test_valid_qwen_proposal_and_stale_release(self):
        self.correction()
        provider = type('Model', (), {'key': 'test', 'llm': lambda *args: '{"extra_fields":["specs"],"reason":"连接方式变化需要检索"}'})()
        first = self.service.evolution.propose(provider)
        second = self.service.evolution.propose(provider)
        self.assertEqual(first['origin'], 'qwen_feedback_analysis')
        self.service.evolution.activate(first['id'])
        with self.assertRaises(ValueError):
            self.service.evolution.activate(second['id'])

    def test_redis_failure_is_visible_and_required_fails(self):
        class Broken:
            def get(self, key):
                raise ConnectionError()
        cache = ProductCache(Broken())
        cache.required = False
        self.assertIsNone(cache.get('x'))
        self.assertEqual(cache.status, 'unavailable')
        cache.required = True
        with self.assertRaises(ValueError):
            cache.get('x')

    def test_spec_extraction_and_budget_only_reuse(self):
        old = demo_extract('想买无线耳机，预算1500元，寄到上海', {})
        new = demo_extract('换成有线的', old)
        self.assertEqual(new['specs']['connection'], '有线')
        self.assertEqual(decide(old, new, Policy(extra_fields=['specs']), True, 60)['action'], 'search')
        self.assertEqual(decide(old, {**old, 'budget': 100}, Policy(extra_fields=['specs']), True, 60)['action'], 'reuse')
        with self.assertRaises(ValueError):
            Policy(extra_fields=['priority']).checked()

if __name__ == '__main__':
    unittest.main()
