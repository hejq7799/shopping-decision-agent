import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from app_main import app
from shopping.router import ShoppingRequest
from shopping.workflow import Providers, ShoppingService, landed_cost, product_page_hits
from shopping.product_pages import ProductPageError
from shopping.retrieval import ProductCache
from unittest.mock import Mock


class FakeProviders:
    def llm(self, system, data):
        if 'schema' in data:
            return json.dumps({'product': '耳机', 'category': '数码', 'budget': 1500,
                               'destination': '中国上海', 'priority': '综合', 'details': ''})
        return '候选渠道见 [S1]。运费和到货时间待核实。'

    def search(self, query):
        return [{'id': 'S1', 'title': '测试来源', 'url': 'https://example.com/item', 'snippet': '测试摘要'}]


class ShoppingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'sessions.sqlite3'
        self.cache = ProductCache(Mock(get=Mock(return_value=None)))
        self.service = ShoppingService(self.path, FakeProviders(), self.cache)

    def tearDown(self):
        self.temp.cleanup()

    def turn(self, query, **kwargs):
        return self.service.run(ShoppingRequest(query=query, thread_id=kwargs.pop('thread_id', 'one'), **kwargs))

    def test_clarify_then_compare_and_update(self):
        first = self.turn('想买耳机')
        self.assertIn('预算', first['final'])
        self.assertEqual(first['candidates'], [])
        second = self.turn('预算 1500 元，寄到中国上海')
        self.assertEqual(second['profile']['product'], '耳机')
        self.assertIn('商店 A', second['candidates'][0]['name'])
        self.assertEqual(second['candidates'][0]['source_id'], 'E1')
        self.assertEqual([o['source_id'] for o in second['candidates'] if o['recommended']], ['E1'])
        self.assertIn('到手价', second['candidates'][0]['decision_reason'])
        self.assertEqual(second['candidates'][0]['total_cny'], 1004)
        self.assertEqual(next(o for o in second['candidates'] if o['source_id'] == 'E4')['status'], '待核实')
        third = self.turn('3天内到，更重视退货')
        self.assertEqual(third['profile']['budget'], 1500)
        self.assertEqual(third['profile']['days'], 3)
        self.assertIn('商店 C', third['candidates'][0]['name'])
        self.assertEqual([o['source_id'] for o in third['candidates'] if o['recommended']], ['E3'])
        self.assertIn('退货便利性', third['candidates'][0]['decision_reason'])
        self.assertTrue(next(o for o in third['candidates'] if '商店 A' in o['name'])['exclusions'])

    def test_no_matches_and_relax_constraints(self):
        result = self.turn('想买耳机，预算 100 元，寄到上海，3天内到')
        self.assertIn('没有同时满足', result['final'])
        result = self.turn('预算改成 2000 元，取消时限，价格优先')
        self.assertIsNone(result['profile']['days'])
        self.assertEqual(result['candidates'][0]['status'], '可选')

    def test_other_categories(self):
        for product, category, case_id in [('跑鞋', '鞋服', 'R1'), ('帐篷', '户外', 'T1')]:
            result = self.turn(f'买{product}，预算 2000 元，寄到杭州')
            self.assertEqual(result['profile']['category'], category)
            self.assertIn('虚构', result['final'])
            self.assertIn(case_id, [o['source_id'] for o in result['candidates']])

    def test_missing_case_does_not_borrow_another_products_prices(self):
        result = self.turn('想买键盘，预算 1500 元，寄到上海')
        self.assertEqual(result['candidates'], [])
        self.assertIn('没有“键盘”的案例报价', result['final'])

    def test_incomplete_cost_cannot_be_recommended(self):
        result = self.turn('想买耳机，预算 900 元，寄到上海')
        pending = next(o for o in result['candidates'] if o['source_id'] == 'E4')
        self.assertEqual(pending['budget_status'], '待核实')
        self.assertIsNone(pending['total_cny'])
        self.assertEqual(pending['status'], '待核实')
        self.assertFalse(any(o['recommended'] for o in result['candidates']))
        self.assertIn('没有同时满足', result['final'])

    def test_sessions_persist_and_are_isolated(self):
        self.turn('想买耳机，预算 1500 元，寄到上海')
        self.service = ShoppingService(self.path, FakeProviders(), self.cache)
        self.assertEqual(self.turn('更重视退货')['profile']['product'], '耳机')
        for kwargs in [{'thread_id': 'new'}, {'user_id': 'other'}, {'tenant_id': 'other'}]:
            self.assertIsNone(self.turn('更重视退货', **kwargs)['profile']['product'])

    def test_old_cross_border_session_is_reset(self):
        key = json.dumps(['local', 'local_user', 'one', 'demo'])
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT INTO shopping_sessions VALUES (?, 1, ?)',
                       (key, json.dumps({'profile': {'product': '耳机', 'budget': 1500,
                                                    'destination': '中国上海'}, 'history': [], 'items': []})))
        result = self.turn('更重视退货')
        self.assertIsNone(result['profile']['product'])
        self.assertIn('想买什么商品', result['final'])

    def test_calculator_keeps_unknown_fees_unknown(self):
        self.assertEqual(landed_cost(999, 5)['total'], 1004)
        self.assertIsNone(landed_cost(999, None)['total'])

    def test_live_path_has_sources_and_no_demo_offers(self):
        result = self.turn('想买耳机', mode='live')
        self.assertEqual(len(result['sources']), 1)
        self.assertEqual(result['candidates'], [])
        self.assertIn('未找到可核实的商品页', result['final'])

    def test_live_arbitrary_category_extracts_page_and_reuses_it(self):
        class CoffeeProvider:
            def __init__(self):
                self.search_calls = 0
                self.page_calls = 0

            def llm(self, system, data):
                previous = data['previous']
                return json.dumps({'product': '键盘' if '键盘' in data['message'] else previous.get('product', '咖啡机'), 'category': '其他',
                                   'budget': 1000 if '1000' in data['message'] else previous.get('budget', 1500),
                                   'destination': '中国北京' if '北京' in data['message'] else previous.get('destination', '中国上海'),
                                   'priority': '价格', 'details': ''})

            def search(self, query):
                self.search_calls += 1
                return [{'id': 'S1', 'title': '咖啡机商品页',
                         'url': 'https://item.jd.com/coffee.html', 'snippet': '搜索摘要声称价格 1 元'}]

            def fetch_item(self, url, destination):
                self.page_calls += 1
                return {'title': '手冲咖啡机', 'url': url, 'checked_at': '2026-10-15T00:00:00+00:00',
                        'price': 1200, 'currency': 'CNY', 'shipping_cost': 80,
                        'delivery_days': None, 'return_policy': None,
                        'shipping_to_destination': True, 'availability': 'InStock',
                        'issues': []}

        provider = CoffeeProvider()
        self.service = ShoppingService(self.path, provider, self.cache)
        result = self.turn('想买咖啡机，预算1500元，寄到上海', mode='live')
        self.assertEqual(result['profile']['product'], '咖啡机')
        self.assertEqual(result['candidates'][0]['price'], 1200)
        self.assertEqual(result['candidates'][0]['known_cost_cny'], 1280)
        self.assertEqual(result['candidates'][0]['total_cny'], 1280)
        self.assertFalse(result['candidates'][0]['recommended'])
        self.assertEqual((provider.search_calls, provider.page_calls), (1, 1))
        changed = self.turn('预算改成1000元', mode='live')
        self.assertEqual((provider.search_calls, provider.page_calls), (1, 1))
        self.assertEqual(changed['candidates'][0]['budget_status'], '超预算')
        self.turn('寄到中国北京', mode='live')
        self.assertEqual((provider.search_calls, provider.page_calls), (2, 2))
        switched = self.turn('现在想买键盘', mode='live')
        self.assertEqual(switched['profile']['product'], '键盘')
        self.assertEqual((provider.search_calls, provider.page_calls), (3, 3))

    def test_live_unreadable_page_does_not_use_search_snippet_as_price(self):
        class UnreadableProvider(FakeProviders):
            def search(self, query):
                return [{'id': 'S1', 'title': '耳机商品页',
                         'url': 'https://item.jd.com/earphones.html', 'snippet': '售价 1 元'}]

            def fetch_item(self, url, destination):
                raise ProductPageError('商品页没有可识别的结构化报价')

        self.service = ShoppingService(self.path, UnreadableProvider(), self.cache)
        result = self.turn('想买耳机', mode='live')
        self.assertEqual(len(result['candidates']), 1)
        self.assertIsNone(result['candidates'][0]['price'])
        self.assertIn('商品页读取失败', result['candidates'][0]['issues'][0])
        self.assertFalse(result['candidates'][0]['recommended'])

    def test_search_results_prefers_product_page_and_rejects_other_hosts(self):
        hits = [
            {'url': 'https://www.jd.com/', 'id': 'S1'},
            {'url': 'https://item.jd.com.evil.example/1.html', 'id': 'S2'},
            {'url': 'https://item.jd.com/coffee.html', 'id': 'S3'},
            {'url': 'https://item.jd.com/coffee.html', 'id': 'S4'},
            {'url': 'https://item.jd.com:9999/2.html', 'id': 'S5'},
        ]
        self.assertEqual([hit['id'] for hit in product_page_hits(hits)], ['S3'])

    def test_bailian_search_uses_same_key_and_only_returned_sources(self):
        provider = Providers()
        provider.key = 'test-bailian-key'
        def respond(request):
            self.assertEqual(request.url.host, 'dashscope.aliyuncs.com')
            self.assertEqual(request.headers['Authorization'], 'Bearer test-bailian-key')
            payload = json.loads(request.content)
            self.assertEqual(payload['model'], 'qwen-plus')
            self.assertTrue(payload['parameters']['enable_search'])
            self.assertTrue(payload['parameters']['search_options']['enable_source'])
            return httpx.Response(200, json={'output': {
                'choices': [{'message': {'content': '我觉得某商品只要 1 元：https://not-source.example'}}],
                'search_info': {'search_results': [
                    {'title': '咖啡机商品页', 'url': 'https://item.jd.com/coffee.html'}]}}})
        client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch('shopping.workflow.httpx.Client', return_value=client):
            result = provider.search('咖啡机')
        self.assertEqual(result, [{'id': 'S1', 'title': '咖啡机商品页',
                                   'url': 'https://item.jd.com/coffee.html'}])

    def test_failed_provider_does_not_save_turn(self):
        with patch.object(self.service, 'graph') as graph:
            graph.stream.side_effect = RuntimeError('provider failure')
            with self.assertRaises(RuntimeError):
                self.turn('想买耳机')
        self.assertIsNone(self.turn('预算 1500 元')['profile']['product'])

    def test_api_and_stream(self):
        with patch('shopping.router.service', return_value=self.service):
            with TestClient(app) as client:
                response = client.post('/api/v1/shopping/run', json={'query': '  ', 'thread_id': 'api'})
                self.assertEqual(response.status_code, 422)
                response = client.post('/api/v1/shopping/stream', json={'query': '想买跑鞋，预算 1000 元，寄到北京', 'thread_id': 'api'})
                self.assertEqual(response.status_code, 200)
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                self.assertEqual(events[-1]['type'], 'final')
                self.assertEqual(events[-1]['profile']['product'], '跑鞋')
                self.assertEqual([event['node'] for event in events if event['type'] == 'phase'], ['understand', 'retrieve', 'compare'])
                response = client.post('/api/v1/shopping/run', json={'query': '两周内到', 'thread_id': 'api'})
                self.assertEqual(response.json()['profile']['product'], '跑鞋')
                for rejected in ({'mode': 'links'}, {'links': ['https://item.jd.com/a.html']}):
                    response = client.post('/api/v1/shopping/run', json={
                        'query': '想买耳机', 'thread_id': 'api', **rejected})
                    self.assertEqual(response.status_code, 422)

    def test_stream_failure_is_explicit(self):
        with patch('shopping.router.service', return_value=self.service), patch.object(self.service, 'run', side_effect=ValueError('缺少密钥')):
            response = TestClient(app).post('/api/v1/shopping/stream', json={'query': '耳机', 'thread_id': 'error'})
            self.assertIn('缺少密钥', response.text)
            self.assertNotIn('"type": "final"', response.text)


if __name__ == '__main__':
    unittest.main()
