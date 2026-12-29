"""Read public product-page JSON-LD without inferring missing checkout charges."""
from __future__ import annotations

import ipaddress
import json
import os
import socket
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit

import httpx

MAX_BYTES = 1_000_000
DEFAULT_HOSTS = 'jd.com,taobao.com,tmall.com,suning.com,dangdang.com,vip.com'


class ProductPageError(ValueError):
    pass


def allowed_url(value: str, hosts: str | None = None) -> str:
    """Only explicitly approved public HTTPS storefronts may be fetched."""
    try:
        url = urlsplit(value.strip())
        host = (url.hostname or '').rstrip('.').lower().encode('idna').decode('ascii')
    except (ValueError, UnicodeError):
        raise ProductPageError('商品链接格式不正确。') from None
    rules = [h.strip().lower() for h in (hosts if hosts is not None else os.getenv('SHOPPING_ALLOWED_HOSTS', DEFAULT_HOSTS)).split(',') if h.strip()]
    if (url.scheme.lower() != 'https' or not host or url.username or url.password or url.port not in (None, 443)
            or not any(host == rule or host.endswith('.' + rule) for rule in rules)):
        raise ProductPageError('该页面不是允许名单中的 HTTPS 商品页。')
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise ProductPageError('商品站点无法解析，请检查链接或网络。') from None
    # Some managed desktop environments route public domains through 198.18/15.
    # Enable that reserved range only by explicit local configuration.
    managed_egress = os.getenv('SHOPPING_ALLOW_MANAGED_EGRESS') == 'true'
    benchmark = ipaddress.ip_network('198.18.0.0/15')
    if not addresses or any(not (ipaddress.ip_address(address[4][0]).is_global or
                                 (managed_egress and ipaddress.ip_address(address[4][0]) in benchmark))
                            for address in addresses):
        raise ProductPageError('商品链接不能指向本机或内部网络。')
    return urlunsplit(('https', url.netloc.lower(), url.path or '/', url.query, ''))


class ProductMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.json_scripts: list[str] = []
        self.title = ''
        self.meta_title = ''
        self._in_json = False
        self._in_title = False
        self._parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == 'script' and data.get('type', '').lower().split(';')[0].strip() == 'application/ld+json':
            self._in_json = True
            self._parts = []
        elif tag == 'title':
            self._in_title = True
        elif tag == 'meta' and data.get('property') == 'og:title':
            self.meta_title = data.get('content', '')[:200]

    def handle_data(self, data):
        if self._in_json:
            self._parts.append(data)
        if self._in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == 'script' and self._in_json:
            self.json_scripts.append(''.join(self._parts))
            self._in_json = False
        elif tag == 'title':
            self._in_title = False


def entries(obj):
    if isinstance(obj, list):
        for part in obj:
            yield from entries(part)
    elif isinstance(obj, dict):
        yield obj
        if '@graph' in obj:
            yield from entries(obj['@graph'])
        if 'mainEntity' in obj:
            yield from entries(obj['mainEntity'])


def has_type(value, name):
    types = value.get('@type', [])
    if not isinstance(types, list):
        types = [types]
    return any(str(item).rsplit('/', 1)[-1] == name for item in types)


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > 100_000_000:
            return None
        return float(amount)
    except (InvalidOperation, TypeError, ValueError):
        return None


def country_code(destination: str) -> str | None:
    value = destination.lower().strip()
    countries = [('中国', 'CN'), ('china', 'CN'), ('日本', 'JP'), ('japan', 'JP'),
                 ('美国', 'US'), ('united states', 'US'), ('英国', 'GB'), ('united kingdom', 'GB'),
                 ('德国', 'DE'), ('germany', 'DE'), ('澳大利亚', 'AU'), ('australia', 'AU')]
    for name, code in countries:
        if name in value:
            return code
    china_places = ('北京', '上海', '天津', '重庆', '河北', '山西', '辽宁', '吉林', '黑龙江', '江苏', '浙江',
                    '安徽', '福建', '江西', '山东', '河南', '湖北', '湖南', '广东', '海南', '四川', '贵州',
                    '云南', '陕西', '甘肃', '青海', '内蒙古', '广西', '西藏', '宁夏', '新疆',
                    '广州', '深圳', '杭州', '南京', '成都', '武汉', '苏州', '郑州',
                    '西安', '合肥', '福州', '厦门', '济南', '青岛', '长沙', '昆明', '南昌', '石家庄')
    return 'CN' if any(place in value for place in china_places) else None


def matching_shipping(offer: dict, destination: str, currency: str) -> tuple[float | None, int | None, bool | None]:
    target = country_code(destination)
    if not target:
        return None, None, None
    details = offer.get('shippingDetails') or []
    if not isinstance(details, list):
        details = [details]
    matched = []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        regions = detail.get('shippingDestination') or []
        if not isinstance(regions, list):
            regions = [regions]
        if not any(isinstance(r, dict) and str(r.get('addressCountry', '')).upper() == target
                   and not r.get('postalCode') and not r.get('addressRegion') for r in regions):
            continue
        if detail.get('doesNotShip') is True:
            return None, None, False
        rate = detail.get('shippingRate')
        if not isinstance(rate, dict) or str(rate.get('currency', '')).upper() != currency:
            continue
        cost = money(rate.get('value'))
        if cost is None:
            continue
        # Conditional shipping rates cannot safely be treated as a checkout quote.
        if any(key in detail for key in ('shippingSettingsLink', 'validForMemberTier')):
            continue
        matched.append(cost)
    return (matched[0], None, True) if len(matched) == 1 else (None, None, None)


def parse_product_html(html: str, url: str, destination: str) -> dict:
    parser = ProductMarkup()
    parser.feed(html)
    products = []
    for script in parser.json_scripts:
        try:
            parsed = json.loads(script)
        except json.JSONDecodeError:
            continue
        products.extend(node for node in entries(parsed) if has_type(node, 'Product'))
    product = next((node for node in products if node.get('offers')), None)
    if not product:
        raise ProductPageError('页面没有可识别的商品结构化数据，无法核实报价。')
    offers = product.get('offers')
    if not isinstance(offers, list):
        offers = [offers]
    offers = [o for o in offers if isinstance(o, dict) and has_type(o, 'Offer')]
    title = str(product.get('name') or parser.meta_title or parser.title).strip()[:200]
    checked_at = datetime.now(timezone.utc).isoformat()
    base = dict(title=title or '未识别商品名称', url=url, seller=urlsplit(url).hostname,
                price=None, currency=None, shipping_cost=None,
                delivery_days=None, return_policy=None, shipping_to_destination=None,
                availability=None, checked_at=checked_at, issues=[])
    if len(offers) != 1:
        base['issues'].append('页面含多种报价或规格，请打开具体规格页面核对价格。')
        return base
    offer = offers[0]
    price = offer.get('price')
    currency = offer.get('priceCurrency')
    if price is None and isinstance(offer.get('priceSpecification'), dict):
        price = offer['priceSpecification'].get('price')
        currency = currency or offer['priceSpecification'].get('priceCurrency')
    amount = money(price)
    code = str(currency or '').upper()
    if len(code) == 3 and code.isalpha() and amount is not None:
        base['price'], base['currency'] = amount, code
    else:
        base['issues'].append('页面没有可核实的单一商品价格及币种。')
    valid_until = offer.get('priceValidUntil')
    try:
        if valid_until and date.fromisoformat(str(valid_until)[:10]) < date.today():
            base['price'] = None
            base['issues'].append('页面标记的价格有效期已过。')
    except ValueError:
        base['issues'].append('页面价格有效期格式无法确认。')
    availability = str(offer.get('availability') or '').rsplit('/', 1)[-1]
    base['availability'] = availability or None
    if availability in ('OutOfStock', 'Discontinued', 'SoldOut'):
        base['issues'].append('页面标记为缺货或停售。')
    if base['currency']:
        shipping, days, can_ship = matching_shipping(offer, destination, base['currency'])
        base['shipping_cost'], base['delivery_days'], base['shipping_to_destination'] = shipping, days, can_ship
    policy = offer.get('hasMerchantReturnPolicy') or product.get('hasMerchantReturnPolicy')
    if isinstance(policy, dict):
        applicable = policy.get('applicableCountry')
        if isinstance(applicable, dict):
            applicable = applicable.get('name')
        if applicable and str(applicable).upper() == country_code(destination):
            days = policy.get('merchantReturnDays')
            if isinstance(days, int) and 0 <= days <= 365:
                base['return_policy'] = f'{days} 天退货期（页面声明，条款待核对）'
    if base['shipping_cost'] is None:
        base['issues'].append('寄往收货地的运费未核实。')
    return base


def fetch_product_page(value: str, destination: str, client: httpx.Client | None = None) -> dict:
    url = allowed_url(value)
    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=12, follow_redirects=False, trust_env=False,
                              headers={'User-Agent': 'DomesticShoppingResearch/0.1 (product metadata reader)',
                                       'Accept': 'text/html,application/xhtml+xml'})
    try:
        with client.stream('GET', url) as response:
            if response.is_redirect:
                raise ProductPageError('该商品页发生跳转，无法自动核实报价。')
            response.raise_for_status()
            content_type = response.headers.get('content-type', '').lower()
            if 'text/html' not in content_type and 'application/xhtml+xml' not in content_type:
                raise ProductPageError('商品链接返回的不是 HTML 页面。')
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ProductPageError('商品页面过大，无法安全读取。')
                chunks.append(chunk)
            html = b''.join(chunks).decode(response.encoding or 'utf-8', errors='replace')
        return parse_product_html(html, url, destination)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 429):
            raise ProductPageError(f'站点拒绝或限制自动读取（HTTP {exc.response.status_code}）；请换一个公开商品页。') from None
        raise ProductPageError(f'商品页返回 HTTP {exc.response.status_code}，暂时无法核实报价。') from None
    except httpx.HTTPError as exc:
        raise ProductPageError(f'商品页读取失败：{type(exc).__name__}。') from None
    finally:
        if owns_client:
            client.close()
