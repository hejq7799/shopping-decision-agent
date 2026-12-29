import json
import socket
import unittest
from datetime import date, timedelta
from unittest.mock import patch

import httpx
from shopping.product_pages import ProductPageError, allowed_url, country_code, fetch_product_page, parse_product_html


def page(name, price, currency='CNY', shipping=None, availability='InStock', offers=None):
    offer = {'@type': 'Offer', 'price': price, 'priceCurrency': currency,
             'availability': 'https://schema.org/' + availability}
    if shipping is not None:
        offer['shippingDetails'] = {'@type': 'OfferShippingDetails', 'shippingDestination':
                                    {'@type': 'DefinedRegion', 'addressCountry': 'CN'},
                                    'shippingRate': {'@type': 'MonetaryAmount', 'value': shipping, 'currency': currency}}
    record = {'@context': 'https://schema.org', '@type': 'Product', 'name': name,
              'offers': offers if offers is not None else offer}
    return '<html><head><script type="application/ld+json">' + json.dumps(record, ensure_ascii=False) + '</script></head></html>'


class ProductPageTests(unittest.TestCase):
    def test_domestic_destination_recognition(self):
        self.assertEqual(country_code('安徽合肥'), 'CN')
        self.assertEqual(country_code('郑州'), 'CN')
        self.assertIsNone(country_code('香港'))

    def test_structured_price_and_destination_shipping(self):
        result = parse_product_html(page('耳机 A', '999.00', shipping=20),
                                    'https://item.jd.com/123.html', '中国上海')
        self.assertEqual((result['price'], result['currency'], result['shipping_cost']), (999.0, 'CNY', 20.0))
        self.assertNotIn('import_fee', result)
        result = parse_product_html(page('耳机 A', 999, shipping=20),
                                    'https://item.jd.com/123.html', '美国纽约')
        self.assertIsNone(result['shipping_cost'])

    def test_no_unverified_or_ambiguous_prices(self):
        with self.assertRaises(ProductPageError):
            parse_product_html('<html><meta property="product:price:amount" content="999"></html>',
                               'https://item.jd.com/123.html', '中国上海')
        offers = [{'@type': 'Offer', 'price': 600, 'priceCurrency': 'CNY'},
                  {'@type': 'Offer', 'price': 800, 'priceCurrency': 'CNY'}]
        item = parse_product_html(page('多尺码商品', 0, offers=offers), 'https://item.jd.com/123.html', '中国上海')
        self.assertIsNone(item['price'])
        self.assertIn('多种报价', item['issues'][0])
        stale = page('旧商品', 100).replace('"priceCurrency": "CNY"',
            '"priceCurrency": "CNY", "priceValidUntil": "2020-01-01"')
        self.assertIsNone(parse_product_html(stale, 'https://item.jd.com/123.html', '中国上海')['price'])

    def test_url_validation_and_safe_fetch(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.215.14', 443))]
        with patch('shopping.product_pages.socket.getaddrinfo', return_value=public):
            for url in ['http://item.jd.com/123.html', 'https://localhost/x',
                        'https://item.jd.com.evil.example/x', 'https://user:pass@item.jd.com/x',
                        'https://item.jd.com:8080/x']:
                with self.assertRaises(ProductPageError, msg=url):
                    allowed_url(url)
            def handler(request):
                return httpx.Response(200, headers={'content-type': 'text/html; charset=utf-8'},
                                      text=page('耳机 A', 999, shipping=20))
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                item = fetch_product_page('https://item.jd.com/123.html', '中国上海', client)
            self.assertEqual(item['price'], 999)
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]
        with patch('shopping.product_pages.socket.getaddrinfo', return_value=private):
            with self.assertRaises(ProductPageError):
                allowed_url('https://item.jd.com/123.html')

    def test_redirect_is_not_followed(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.215.14', 443))]
        with patch('shopping.product_pages.socket.getaddrinfo', return_value=public):
            with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(302, headers={'location': 'http://localhost'}))) as client:
                with self.assertRaises(ProductPageError):
                    fetch_product_page('https://item.jd.com/123.html', '中国上海', client)


if __name__ == '__main__':
    unittest.main()
