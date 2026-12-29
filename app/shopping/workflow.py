"""Shopping dialogue: clarify -> retrieve -> compare, with durable session state."""
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import TypedDict
from uuid import uuid4
from .retrieval import Policy, ProductCache, decide
from .evolution import Evolution
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from .product_pages import DEFAULT_HOSTS, ProductPageError, country_code, fetch_product_page

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / '.env')
DEMO_CATALOG = json.loads((Path(__file__).with_name('demo_catalog.json')).read_text(encoding='utf-8'))


class Profile(BaseModel):
    product: str | None = Field(None, max_length=100)
    brand: str | None = Field(None, max_length=100)
    model: str | None = Field(None, max_length=100)
    specs: dict[str, str] = Field(default_factory=dict, max_length=20)
    use_case: str | None = Field(None, max_length=200)
    category: str | None = Field(None, pattern='^(数码|鞋服|户外|其他)$')
    budget: float | None = Field(None, gt=0, le=100000000)
    destination: str | None = Field(None, max_length=100)
    days: int | None = Field(None, ge=1, le=365)
    priority: str = Field('综合', pattern='^(综合|价格|时效|退货)$')
    details: str = Field('', max_length=2000)


class State(TypedDict, total=False):
    query: str
    profile: dict
    history: list
    mode: str
    missing: list
    final: str
    sources: list
    candidates: list
    checked_at: str
    previous_profile: dict
    previous_items: list
    previous_checked_at: str | None
    items: list
    page_errors: list
    policy: dict
    policy_version: str
    decision: dict
    available: bool
    age: float
    cache_status: str


RULES = {
    '数码': '核对具体型号、版本兼容、插头/电压以及收货地保修资格。',
    '鞋服': '核对品牌尺码表、脚长/身材尺寸以及退货运费和期限。',
    '户外': '核对使用环境、尺寸重量、运输限制和售后条件。',
    '其他': '核对商品规格、目的地可配送性和售后条件。',
}


def landed_cost(price, shipping):
    """A domestic total is known only when delivery cost is known."""
    subtotal = Decimal(str(price)) + Decimal(str(shipping)) if shipping is not None else None
    rounding = lambda x: float(x.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
    return {'known_cost': rounding(subtotal) if subtotal is not None else rounding(Decimal(str(price))),
            'total': rounding(subtotal) if subtotal is not None else None}


def searchable_product_url(value: str) -> bool:
    """Search hits are untrusted; only selected store hosts may be fetched."""
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or '').lower().rstrip('.')
        safe = parsed.scheme == 'https' and not parsed.username and not parsed.password and parsed.port in (None, 443)
    except ValueError:
        return False
    hosts = os.getenv('SHOPPING_ALLOWED_HOSTS', DEFAULT_HOSTS).split(',')
    return (safe and any(host == rule.strip() or host.endswith('.' + rule.strip())
                    for rule in hosts if rule.strip()))


def product_page_hits(hits: list[dict]) -> list[dict]:
    seen, selected = set(), []
    for hit in hits:
        url = hit.get('url', '')
        if url not in seen and searchable_product_url(url):
            seen.add(url)
            selected.append(hit)
    markers = ('/product/', '/item/', '/detail/', '/sku/', '/goods/', '.html', '.htm')
    return [hit for hit in selected if any(marker in urlparse(hit['url']).path.lower() for marker in markers)]


def unverified_search_item(source: dict, checked_at: str, reason: str) -> dict:
    return {'source_id': source['id'], 'title': source['title'], 'url': source['url'],
            'checked_at': checked_at, 'price': None, 'currency': None,
            'shipping_cost': None, 'delivery_days': None,
            'return_policy': None, 'shipping_to_destination': None,
            'availability': None, 'issues': [reason]}


def compare_demo_offers(profile: dict) -> tuple[list[dict], str]:
    """Compare fixed case records without turning missing facts into a recommendation."""
    case = next((record for record in DEMO_CATALOG.values() if record['product'] == profile['product']), None)
    if case is None:
        return [], ('演示资料目前只有耳机、跑鞋和帐篷三个商品案例。'
                    f'没有“{profile["product"]}”的案例报价，不能用其他品类的数字代替。'
                    '你可以改选其中一个案例，或切换联网模式搜索该商品。')

    destination = country_code(profile['destination'])
    candidates = []
    for offer in case['offers']:
        row = dict(offer)
        row['source_id'] = offer['id']
        row['name'] = f"{offer['seller']} · {offer['title']}"
        row['exclusions'] = []
        row['issues'] = []
        row['shipping_cost'] = offer['shipping_cny']
        row['shipping_to_destination'] = None if destination is None or offer['ships_to'] is None else destination in offer['ships_to']
        row['return_policy'] = offer['return_policy']
        if row['shipping_to_destination'] is False:
            row['exclusions'].append('案例资料显示不配送到该国家/地区')
        elif row['shipping_to_destination'] is None:
            row['issues'].append('配送资格待核实')

        known = Decimal(str(offer['price']))
        if offer['shipping_cny'] is None:
            row['issues'].append('寄往收货地的运费待核实')
        else:
            known += Decimal(str(offer['shipping_cny']))
        row['known_cost_cny'] = float(known.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
        complete_cost = offer['shipping_cny'] is not None
        row['total_cny'] = row['known_cost_cny'] if complete_cost else None
        if known > Decimal(str(profile['budget'])):
            row['budget_status'] = '超预算'
            row['exclusions'].append('已知费用已超预算')
        elif complete_cost:
            row['budget_status'] = '预算内'
        else:
            row['budget_status'] = '待核实'

        if profile.get('days'):
            if offer['delivery_days'] is None:
                row['time_status'] = '待核实'
                row['issues'].append('到货时间待核实')
            elif offer['delivery_days'] > profile['days']:
                row['time_status'] = '超出时限'
                row['exclusions'].append('超过到货时限')
            else:
                row['time_status'] = '符合时限'
        else:
            row['time_status'] = '未限制'
        if offer['return_policy'] is None:
            row['issues'].append('退货条款待核实')
        row['status'] = '不符合' if row['exclusions'] else '待核实' if row['issues'] else '可选'
        candidates.append(row)

    priority = profile['priority']
    def rank(row):
        score = (-int(row['easy_return'] is True), row['total_cny'] or float('inf')) if priority == '退货' else (
            row['delivery_days'] or float('inf'), row['total_cny'] or float('inf')) if priority == '时效' else (
            row['total_cny'] or float('inf'), row['delivery_days'] or float('inf'))
        return ({'可选': 0, '待核实': 1, '不符合': 2}[row['status']], *score)
    candidates.sort(key=rank)
    eligible = next((row for row in candidates if row['status'] == '可选'), None)
    for row in candidates:
        row['recommended'] = row is eligible
        row['decision_reason'] = (
            '满足当前约束；先比较退货便利性，再比较到手价。' if priority == '退货' else
            '满足当前约束；先比较配送天数，再比较到手价。' if priority == '时效' else
            '满足当前约束；优先选择到手价更低的方案，价格相同时比较配送天数。'
        ) if row is eligible else (
            '、'.join(row['exclusions']) if row['exclusions'] else
            '关键信息不完整，暂不推荐。' if row['issues'] else
            '满足当前约束，可作为备选；按本轮偏好排序靠后。')
    lines = ['演示模式 · 以下商品、商店和费用均为本地虚构案例资料，不可用于实际购买。',
             f"当前需求：{profile['product']}；预算 ¥{profile['budget']:g}；寄到 {profile['destination']}；优先考虑{priority}。"]
    if profile.get('days'):
        lines.append(f"到货时限：{profile['days']} 天。")
    lines.append(f"本轮首选：{eligible['name']} [{eligible['source_id']}]。" if eligible else
                 '没有同时满足已知预算、配送和时限条件，且资料完整的案例方案；请调整条件或核实待确认项。')
    for row in candidates:
        shipping = f"¥{row['shipping_cny']:g}" if row['shipping_cny'] is not None else '待核实'
        total = f"¥{row['total_cny']:.2f}" if row['total_cny'] is not None else '待核实'
        lines.append(f"\n### {row['name']} [{row['source_id']}] · {row['status']}\n"
                     f"商品价 ¥{row['price']:g}；运费 {shipping}；"
                     f"已知费用 ¥{row['known_cost_cny']:.2f}；到手价 {total}。\n"
                     f"预算：{row['budget_status']}；时效：{row['time_status']}；"
                     f"退货：{row['return_policy'] or '待核实'}。\n"
                     f"资料说明：{row['note']}"
                     + (f"\n不符合：{'、'.join(row['exclusions'])}。" if row['exclusions'] else '')
                     + (f"\n待核实：{'、'.join(row['issues'])}。" if row['issues'] else ''))
    lines.append('可以继续修改预算、到货时限或退货偏好；每次都会重新比较同一组案例资料。')
    return candidates, '\n\n'.join(lines)


def demo_extract(query: str, previous: dict) -> dict:
    profile = dict(previous)
    groups = {'数码': ['耳机', '相机', '镜头', '键盘', '鼠标', '手表', '手机', '电脑'],
              '鞋服': ['跑鞋', '运动鞋', '鞋子', '外套', '衣服', '衬衫'],
              '户外': ['帐篷', '背包', '睡袋', '登山杖']}
    for category, words in groups.items():
        for word in words:
            if word in query:
                if profile.get('product') != word:
                    profile.update(details='', brand=None, model=None, specs={}, use_case=None)
                profile.update(product=word, category=category)
                break
    if not profile.get('product'):
        generic = re.search(r'(?:想买|购买|买)\s*([^，,。；;\s]{2,50})', query)
        if generic and not generic[1].startswith(('http://', 'https://')):
            profile.update(product=generic[1], category='其他')
    specs = dict(profile.get('specs') or {})
    if '无线' in query or '蓝牙' in query:
        specs['connection'] = '无线'
    elif '有线' in query:
        specs['connection'] = '有线'
    profile['specs'] = specs
    brand = re.search(r'品牌[改为成是：:]*\s*([^，,。；;\s]+)', query)
    if brand:
        profile['brand'] = brand[1]
    model = re.search(r'型号[改为成是：:]*\s*([^，,。；;\s]+)', query)
    if model:
        profile['model'] = model[1]
    budget = re.search(r'(?:预算|改成|改为|提高到|降到)\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(千|万)?', query)
    if not budget:
        budget = re.search(r'(\d+(?:\.\d+)?)\s*(千|万)?\s*(?:元|块)', query)
    if budget:
        profile['budget'] = float(budget[1]) * {'千': 1000, '万': 10000, None: 1}[budget[2]]
    destination = re.search(r'(?:寄到|送到|收货地[是为：:]?|收货在)\s*([^，。,；;\s]{1,40})', query)
    if destination:
        profile['destination'] = destination[1]
    days = re.search(r'(\d+)\s*天', query)
    weeks = re.search(r'([一二两三四1-4])\s*周', query)
    if days:
        profile['days'] = int(days[1])
    elif weeks:
        profile['days'] = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '1': 1, '2': 2, '3': 3, '4': 4}[weeks[1]] * 7
    if '不着急' in query or '取消时限' in query:
        profile['days'] = None
    if any(word in query for word in ['退货', '售后']):
        profile['priority'] = '退货'
    elif any(word in query for word in ['尽快', '时效', '快一点']):
        profile['priority'] = '时效'
    elif any(word in query for word in ['便宜', '价格优先', '省钱']):
        profile['priority'] = '价格'
    elif '综合' in query:
        profile['priority'] = '综合'
    profile['details'] = (profile.get('details', '') + '\n' + query)[-2000:]
    return Profile.model_validate(profile).model_dump()


class Providers:
    def __init__(self):
        self.key = os.getenv('DASHSCOPE_API_KEY', '')
        self.model = os.getenv('MODEL') or 'qwen-plus'
        self.search_model = os.getenv('SHOPPING_SEARCH_MODEL') or 'qwen-plus'

    def llm(self, system, data):
        if not self.key:
            raise ValueError('联网模式需要 DASHSCOPE_API_KEY，请配置后重试，或切换演示模式。')
        try:
            with httpx.Client(timeout=60) as client:
                response = client.post('https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions',
                    headers={'Authorization': f'Bearer {self.key}'},
                    json={'model': self.model, 'temperature': 0, 'messages': [
                        {'role': 'system', 'content': system},
                        {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}]})
                response.raise_for_status()
                return response.json()['choices'][0]['message']['content']
        except httpx.HTTPStatusError as exc:
            raise ValueError(self._service_error('通义千问', 'DASHSCOPE_API_KEY', exc.response.status_code)) from None
        except httpx.TimeoutException:
            raise ValueError('通义千问连接超时，请检查网络后重试。') from None
        except httpx.RequestError:
            raise ValueError('无法连接通义千问，请检查网络或服务地址。') from None
        except (KeyError, IndexError, json.JSONDecodeError):
            raise ValueError('通义千问返回格式异常，请检查模型配置后重试。') from None

    def search(self, query):
        if not self.key:
            raise ValueError('联网模式需要 DASHSCOPE_API_KEY，请配置后重试，或切换演示模式。')
        try:
            with httpx.Client(timeout=90) as client:
                response = client.post('https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation',
                    headers={'Authorization': f'Bearer {self.key}', 'Content-Type': 'application/json'},
                    json={'model': self.search_model,
                          'input': {'messages': [{'role': 'user', 'content':
                                    f'搜索以下国内电商商品的公开详情页，优先京东、天猫、淘宝、苏宁、当当的具体商品页面，不要只给分类页：{query}'}]},
                          'parameters': {'enable_search': True, 'result_format': 'message',
                                         'search_options': {'search_strategy': 'turbo', 'enable_source': True}}})
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPStatusError as exc:
            raise ValueError(self._service_error('百炼联网搜索', 'DASHSCOPE_API_KEY', exc.response.status_code)) from None
        except httpx.TimeoutException:
            raise ValueError('百炼联网搜索连接超时，请稍后重试。') from None
        except httpx.RequestError:
            raise ValueError('无法连接百炼联网搜索，请检查网络或服务地址。') from None
        except json.JSONDecodeError:
            raise ValueError('百炼联网搜索返回格式异常，请重试。') from None
        if body.get('code') not in (None, 200, '200'):
            raise ValueError('百炼联网搜索返回失败，请检查模型、权限和额度。')
        pages = ((body.get('output') or {}).get('search_info') or {}).get('search_results') or []
        return [{'id': f'S{i+1}', 'title': str(p.get('title') or '商品参考页面'),
                 'url': p['url']}
                for i, p in enumerate(pages) if isinstance(p, dict)
                and isinstance(p.get('url'), str) and urlparse(p['url']).scheme in ('https', 'http')]

    @staticmethod
    def _service_error(name: str, key_name: str, status: int) -> str:
        if status == 401:
            return f'{name}鉴权失败（401）：API Key 无效或已过期。请检查项目 .env 里的 {key_name}，保存后重启后端。'
        if status == 403:
            return f'{name}拒绝访问（403）：请检查账号权限、服务开通状态和 API Key。'
        if status == 429:
            return f'{name}调用频率或额度受限（429），请稍后重试并检查账号额度。'
        if status >= 500:
            return f'{name}服务暂时异常（HTTP {status}），请稍后重试。'
        return f'{name}请求失败（HTTP {status}），请检查配置后重试。'

    def fetch_item(self, url, destination):
        return fetch_product_page(url, destination)


def compare_product_items(items: list[dict], profile: dict) -> tuple[list[dict], str]:
    """Only deterministic, evidenced figures are used for eligibility and sorting."""
    candidates = []
    for item in items:
        row = dict(item)
        row['issues'] = list(item.get('issues') or [])
        row['known_cost_cny'] = None
        row['total_cny'] = None
        row['budget_status'] = '待核实'
        row['time_status'] = '待核实' if profile.get('days') else '未限制'
        row['exclusions'] = []
        if row.get('availability') in ('OutOfStock', 'Discontinued', 'SoldOut'):
            row['exclusions'].append('页面标记缺货或停售')
        if row.get('shipping_to_destination') is False:
            row['exclusions'].append('页面声明不配送到收货地')
        elif row.get('shipping_to_destination') is None:
            row['issues'].append('寄往收货地的配送资格待核实')
        if row.get('currency') == 'CNY' and row.get('price') is not None:
            known = Decimal(str(row['price']))
            if row.get('shipping_cost') is not None:
                known += Decimal(str(row['shipping_cost']))
            row['known_cost_cny'] = float(known.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
            if known > Decimal(str(profile['budget'])):
                row['budget_status'] = '超预算'
                row['exclusions'].append('已知费用已超预算')
            elif row.get('shipping_cost') is not None:
                row['total_cny'] = row['known_cost_cny']
                row['budget_status'] = '预算内'
        elif row.get('price') is None or not row.get('currency'):
            row['issues'].append('商品价格或币种待核实')
        else:
            row['issues'].append('当前仅比较人民币报价，请核实该商品的人民币价格')
        if row.get('shipping_cost') is None:
            row['issues'].append('运费待核实')
        if profile.get('days') and row.get('delivery_days') is not None:
            row['time_status'] = '符合时限' if row['delivery_days'] <= profile['days'] else '超出时限'
            if row['time_status'] == '超出时限':
                row['exclusions'].append('超过到货时限')
        elif profile.get('days'):
            row['issues'].append('到货时间待核实')
        if not row.get('return_policy'):
            row['issues'].append('退货条款待核实')
        row['issues'] = list(dict.fromkeys(row['issues']))
        row['status'] = '不符合' if row['exclusions'] else '待核实' if row['issues'] else '可选'
        row['recommended'] = False
        row['decision_reason'] = ('、'.join(row['exclusions']) if row['exclusions'] else
                                  '费用或交易条件尚未核实，不能确认符合预算，也不能作为最终推荐。' if row['issues'] else
                                  '页面资料满足当前条件；请在商家结算页再次核对。')
        candidates.append(row)

    # Missing delivery fees prevent a defensible cross-offer price ranking.
    candidates.sort(key=lambda r: ({'可选': 0, '待核实': 1, '不符合': 2}[r['status']], r['budget_status'] != '预算内',
                                   r.get('currency') != 'CNY',
                                   r['known_cost_cny'] if r['known_cost_cny'] is not None else float('inf')))
    eligible = next((row for row in candidates if row['status'] == '可选'), None)
    if eligible:
        eligible['recommended'] = True
        eligible['decision_reason'] = '已核实的条件符合当前需求；按到手价排序。结算前仍需再次核对。'
    lines = [f"联网商品比较 · {profile['product']} · 预算 ¥{profile['budget']:g} · 寄到 {profile['destination']}",
             '排序先排除已知不符合条件的商品；费用或配送信息不全的候选不能判定为预算内，也不能当作最终推荐。']
    for index, row in enumerate(candidates, 1):
        price = f"{row['price']:g} {row['currency']}" if row.get('price') is not None else '待确认'
        shipping = f"{row['shipping_cost']:g} {row['currency']}" if row.get('shipping_cost') is not None else '待确认'
        known = f"¥{row['known_cost_cny']:.2f}（仅已知费用）" if row['known_cost_cny'] is not None else '待确认；仅比较人民币报价'
        total = f"¥{row['total_cny']:.2f}" if row['total_cny'] is not None else '待确认'
        lines.append(f"{index}. {row['title']} [{row['source_id']}]\n"
                     f"商品价：{price}；运费：{shipping}；已知费用：{known}；到手价：{total}。\n"
                     f"预算：{row['budget_status']}；时效：{row['time_status']}；退货：{row.get('return_policy') or '待确认'}。"
                     + (f"\n不符合：{'、'.join(row['exclusions'])}。" if row['exclusions'] else '')
                     + (f"\n待核查：{'、'.join(row['issues'])}" if row.get('issues') else ''))
    lines.append('可以继续修改预算、收货地或优先考虑的条件；商品资料会在有效期内复用。最终费用、库存及配送资格以商家结算页为准。')
    return candidates, '\n\n'.join(lines)


def build_graph(providers, cache=None):
    cache = cache or ProductCache()
    def understand(state):
        if state['mode'] == 'demo':
            profile = demo_extract(state['query'], state['profile'])
        else:
            raw = providers.llm(
                '你是购物需求提取器。只输出符合 schema 的 JSON 对象。合并历史需求与本轮明确修改；'
                '未修改字段保留，取消约束设为 null。场景是国内购物，预算统一人民币；不清楚预算时设 null。'
                'brand 是品牌，model 是具体型号，specs 是关键规格的键值对象（如 connection:有线），use_case 是用途。'
                '切换品类时清除旧品牌、型号、规格和用途。纠正反馈中明确的条件也需合并。'
                '切换商品时清除不适用的商品规格。不要编造预算、地点或偏好。product 是具体商品类型/型号，'
                'category 只能是数码、鞋服、户外、其他。priority 只能是综合、价格、时效、退货。',
                {'schema': Profile.model_json_schema(), 'previous': state['profile'],
                 'history': state['history'][-8:], 'message': state['query']})
            raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw.strip())
            profile = Profile.model_validate_json(raw).model_dump()
        missing = [name for name in ['product', 'budget', 'destination'] if not profile.get(name)]
        return {'profile': profile, 'missing': missing}

    def clarify(state):
        labels = {'product': '想买什么商品（可补充型号或用途）？',
                  'budget': '总预算是多少人民币（包含运费等费用）？',
                  'destination': '商品需要寄到哪个国家/地区和城市？'}
        known = state['profile']
        return {'final': '我先确认一下购买需求。已记录：' + '、'.join(str(known[k]) for k in ['product', 'budget', 'destination'] if known.get(k))
                + '\n\n' + '\n'.join('- ' + labels[k] for k in state['missing'])
                + '\n\n也可以补充最晚到货时间，以及更看重价格、时效还是退货。'}

    def retrieve(state):
        now = datetime.now(timezone.utc).isoformat()
        if state['mode'] == 'demo':
            return {'sources': [], 'checked_at': now}
        old = state.get('previous_profile', {})
        previous_items = state.get('previous_items', [])
        cached_time = state.get('previous_checked_at')
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(cached_time)).total_seconds()
        except (TypeError, ValueError):
            age = float('inf')
        policy = Policy.model_validate(state['policy']).checked()
        decision = decide(old, state['profile'], policy, bool(previous_items), age)
        trace = {'decision': decision, 'available': bool(previous_items), 'age': age if age != float('inf') else 1e9}
        if decision['action'] == 'reuse':
            items = [dict(item) for item in previous_items]
            sources = [{'id': item['source_id'], 'title': item['title'], 'url': item['url'],
                        'checked_at': item['checked_at']} for item in items]
            return {'items': items, 'sources': sources, 'checked_at': cached_time, 'page_errors': [], **trace, 'cache_status': 'session'}
        p = state['profile']
        cache_key = cache.key(p, state['policy_version'])
        cached = cache.get(cache_key)
        if cached:
            return {**cached, **trace, 'cache_status': 'redis_hit'}
        attributes = ' '.join(str(p.get(k) or '') for k in ('brand', 'model', 'specs', 'use_case'))
        query = f"{p['product']} {attributes} 国内电商 商品 购买 配送到{p['destination']} {p.get('details', '')[-200:]}"
        search_hits = providers.search(query)
        trusted_hits = product_page_hits(search_hits)
        if not trusted_hits:
            search_hits = providers.search(f"{p['product']} {attributes} site:item.jd.com 商品")
            trusted_hits = product_page_hits(search_hits)
        items, errors = [], []
        for hit in trusted_hits[:3]:
            try:
                item = providers.fetch_item(hit['url'], p['destination'])
            except ProductPageError as exc:
                item = unverified_search_item(hit, now, f'商品页读取失败：{exc}')
                errors.append(f"[{hit['id']}] {exc}")
            item['source_id'] = hit['id']
            items.append(item)
        result = {'sources': search_hits, 'items': items, 'checked_at': now, 'page_errors': errors}
        if items and not errors:
            cache.put(cache_key, result)
        return {**result, **trace, 'cache_status': 'redis_miss' if cache.status == 'connected' else cache.status}

    def compare(state):
        p = state['profile']
        rule = RULES.get(p.get('category'), RULES['其他'])
        if state['mode'] == 'demo':
            candidates, answer = compare_demo_offers(p)
            return {'final': answer + '\n\n品类核查：' + rule, 'candidates': candidates}
        if not state.get('items'):
            return {'final': '搜索结果暂未找到可核实的商品页。请补充品牌或型号后重试。', 'candidates': []}
        candidates, answer = compare_product_items(state['items'], p)
        if state.get('page_errors'):
            answer += '\n\n未读到的商品页：' + '；'.join(state['page_errors'])
        return {'final': '联网检索 · 依据商品页结构化资料核查，非结算报价\n\n' + answer + '\n\n品类核查：' + rule,
                'candidates': candidates}

    graph = StateGraph(State)
    for name, node in [('understand', understand), ('clarify', clarify), ('retrieve', retrieve), ('compare', compare)]:
        graph.add_node(name, node)
    graph.add_edge(START, 'understand')
    graph.add_conditional_edges('understand', lambda s: 'clarify' if s['missing'] else 'retrieve')
    graph.add_edge('clarify', END)
    graph.add_edge('retrieve', 'compare')
    graph.add_edge('compare', END)
    return graph.compile()


class ShoppingService:
    def __init__(self, db_path=None, providers=None, cache=None):
        self.db_path = str(db_path or ROOT / 'output' / 'shopping.sqlite3')
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS shopping_sessions (id TEXT PRIMARY KEY, version INTEGER, state TEXT)')
        self.providers = providers or Providers()
        self.cache = cache or ProductCache()
        self.evolution = Evolution(self.db_path)
        self.graph = build_graph(self.providers, self.cache)

    def run(self, request, emit=lambda event: None):
        key = json.dumps([request.tenant_id, request.user_id, request.thread_id, request.mode])
        with sqlite3.connect(self.db_path) as db:
            row = db.execute('SELECT version, state FROM shopping_sessions WHERE id=?', (key,)).fetchone()
        previous = json.loads(row[1]) if row else {}
        if previous.get('scenario') != 'domestic_v1':
            previous = {'profile': {}, 'history': [], 'items': []}
        active = self.evolution.active()
        run_id = str(uuid4())
        state = State(policy=active['config'], policy_version=active['id'], query=request.query, profile=previous['profile'], history=previous['history'],
                      mode=request.mode, sources=[], candidates=[],
                      previous_profile=previous['profile'], previous_items=previous.get('items', []) if previous.get('items_policy_version') == active['id'] else [],
                      previous_checked_at=previous.get('checked_at'))
        labels = {'understand': '已更新购买需求', 'clarify': '需要补充购买条件',
                  'retrieve': '已读取或复用商品资料' if request.mode == 'live' else '已载入演示商品',
                  'compare': '已完成条件比较'}
        for update in self.graph.stream(state, stream_mode='updates'):
            for node, values in update.items():
                state.update(values)
                emit({'type': 'phase', 'node': node, 'message': labels[node]})
        history = (previous['history'] + [{'role': 'user', 'content': request.query},
                   {'role': 'assistant', 'content': state['final']}])[-12:]
        saved = json.dumps({'scenario': 'domestic_v1', 'profile': state['profile'], 'history': history,
                            'items': state.get('items', previous.get('items', [])),
                            'items_policy_version': active['id'] if 'items' in state else previous.get('items_policy_version'),
                            'checked_at': state.get('checked_at', previous.get('checked_at'))}, ensure_ascii=False)
        # Optimistic version check also protects against concurrent worker processes.
        with sqlite3.connect(self.db_path) as db:
            if row:
                changed = db.execute('UPDATE shopping_sessions SET state=?, version=version+1 WHERE id=? AND version=?',
                                     (saved, key, row[0])).rowcount
            else:
                changed = db.execute('INSERT OR IGNORE INTO shopping_sessions VALUES (?, 1, ?)', (key, saved)).rowcount
            if not changed:
                raise ValueError('同一会话有另一条请求刚刚完成，请重新发送本条消息。')
            self.evolution.record(db, run_id, key, {'mode': request.mode, 'query': request.query,
                'old': previous['profile'], 'new': state['profile'], 'policy_version': active['id'],
                'decision': state.get('decision'), 'available': state.get('available', False),
                'age': state.get('age', 1e9), 'cache_status': state.get('cache_status', 'demo')})
        return {'run_id': run_id, 'policy_version': active['id'], 'decision': state.get('decision'),
                'cache_status': state.get('cache_status', 'demo'), **{k: state.get(k) for k in ['final', 'profile', 'sources', 'candidates', 'checked_at', 'mode']}}
