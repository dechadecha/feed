import json
import os
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

if os.name == 'nt':
    sys.modules.setdefault('fcntl', types.ModuleType('fcntl'))
import engine
import profitbase
from catalogs import CatalogError

PAGE = 'https://developer.example/flats'
WIDGET = '''ProfitbaseWidget(); widget.init({params: {
host: "https://smart-catalog.profitbase.ru/eco", pbDomain: "profitbase.ru", accountId: 12345}})'''


def row(ident):
    return {'id': ident, 'house_id': 20, 'houseName': '1', 'projectId': 10,
            'projectName': 'ЖК Пример', 'status': 'AVAILABLE', 'typePurpose': 'residential',
            'area': {'area_total': 42.3}, 'rooms_amount': 2, 'studio': False,
            'price': {'value': 9000000, 'prevValue': 9500000},
            'specialOffers': [{'price': 1000000}], 'floor': 3, 'sectionNumber': 1,
            'planImages': [{'source': 'https://example.org/plan.jpg', 'technical': False}]}


class ProfitbaseTests(unittest.TestCase):
    def setUp(self):
        self.source = profitbase.discover(PAGE, [WIDGET])
        self.calls = []

    def fetcher(self, pages):
        def fetch(url, **kwargs):
            self.calls.append((url, kwargs))
            if url.endswith('/token'):
                self.assertEqual(json.loads(kwargs['body'])['scope'], 'SITE_WIDGET')
                data = {'access_token': 'public-test-token'}
            elif url.endswith('/house'):
                data = {'data': [{'id': 20, 'maxFloor': 15, 'developmentEndQuarter': {'year': '2027', 'quarter': 2}}]}
            else:
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query['status[]'], ['AVAILABLE'])
                data = {'data': pages[int(query['offset'][0])]}
            return json.dumps(data).encode(), 'application/json', url
        return fetch

    def test_widget_discovery_and_no_stored_tokens(self):
        self.assertEqual(self.source['account_id'], '12345')
        self.assertNotIn('token', json.dumps(self.source))
        self.assertIsNone(profitbase.discover(PAGE, ['<img src="https://pb12345.profitbase.ru/image.jpg">']))
        with self.assertRaises(CatalogError):
            profitbase.discover(PAGE, [WIDGET, WIDGET.replace('12345', '23456')])

    def test_iframe_and_project_scope(self):
        url = 'https://smart-catalog.profitbase.ru/eco/catalog/projects/houses?accountId=12345&filter=project:10'
        src = profitbase.discover(PAGE, ['<iframe src="' + url.replace('&', '&amp;') + '"></iframe>'])
        self.assertEqual(src['project_ids'], ['10'])
        self.assertTrue(src['direct_links'])
        self.assertEqual(profitbase.discover(url, [])['account_id'], '12345')
        src = profitbase.discover(PAGE + '#/catalog/house/20/grid', [WIDGET])
        self.assertEqual(src['house_ids'], ['20'])
        filtered = profitbase.discover(
            PAGE + '#/catalog/projects/houses?filter=property.count:2', [WIDGET])
        self.assertEqual(filtered['page_filters'], ['property.count:2'])

    def test_embedded_widget_uses_direct_card_and_sends_scope(self):
        source = profitbase.discover(PAGE, [WIDGET.replace('params:', 'embedElement: "#catalog", params:')])
        source['project_ids'] = ['10']
        source['house_ids'] = ['20']
        fetch = self.fetcher({0: {'properties': [row(1)], 'filteredCount': 1}})
        result = profitbase.load(source, fetch)
        url = urlsplit(result[0]['url'])
        self.assertEqual(url.hostname, 'smart-catalog.profitbase.ru')
        self.assertEqual(url.path, '/catalog/house/20/grid')
        self.assertEqual(parse_qs(url.query)['propertyId'], ['1'])
        api_query = parse_qs(urlsplit(self.calls[-1][0]).query)
        self.assertEqual(api_query['projectIds[]'], ['10'])
        self.assertEqual(api_query['houseId'], ['20'])

    def test_all_pages_refresh_mapping_and_real_price(self):
        pages = {0: {'properties': [row(1), row(2)], 'filteredCount': 3},
                 2: {'properties': [row(3)], 'filteredCount': 3}}
        with patch.object(engine, 'fetch', side_effect=self.fetcher(pages)), patch.object(profitbase.time, 'sleep'):
            actual = engine.load_records({'source': self.source})
            again = engine.load_records({'source': self.source})
        self.assertEqual(actual, again)
        self.assertEqual(len(actual), 3)
        self.assertEqual(actual[0]['price'], 9000000)
        self.assertEqual(actual[0]['oldprice'], 9500000)
        self.assertEqual(actual[0]['complex'], 'Пример')
        self.assertEqual(urlsplit(actual[0]['url']).path, '/catalog/house/20/grid')
        self.assertEqual(parse_qs(urlsplit(actual[0]['url']).query)['propertyId'], ['1'])
        self.assertEqual(sum(u.endswith('/token') for u, _ in self.calls), 2)

    def test_partial_repeated_changed_and_oversized_catalog_rejected(self):
        for last in [[], [row(1)]]:
            pages = {0: {'properties': [row(1)], 'filteredCount': 2},
                     1: {'properties': last, 'filteredCount': 2}}
            with self.subTest(last=last), self.assertRaises(CatalogError):
                profitbase.load(self.source, self.fetcher(pages), pause=0)
        pages = {0: {'properties': [row(1)], 'filteredCount': 2},
                 1: {'properties': [row(2)], 'filteredCount': 3}}
        with self.assertRaises(CatalogError):
            profitbase.load(self.source, self.fetcher(pages), pause=0)
        with self.assertRaises(CatalogError):
            profitbase.load(self.source, self.fetcher(pages), max_lots=1)

    def test_status_types_and_project_validation(self):
        records = [row(i) for i in range(1, 6)]
        records[1]['status'] = 'SOLD'
        records[2]['status'] = 'BOOKED'
        records[3]['typePurpose'] = 'commercial'
        records[4]['studio'] = True
        result = profitbase.normalize(records, self.source, {'20': {'id': 20}})
        self.assertEqual([r['id'] for r in result], ['1', '5'])
        self.assertEqual(result[-1]['rooms'], 0)
        src = dict(self.source, project_ids=['99'])
        with self.assertRaises(CatalogError):
            profitbase.normalize(records, src, {'20': {}})

    def test_external_initializer_discovered_without_old_api_guessing(self):
        responses = {PAGE: '<script src="/init.js"></script>', PAGE.rsplit('/', 1)[0] + '/init.js': WIDGET}
        api = self.fetcher({0: {'properties': [row(1)], 'filteredCount': 1}})
        def fetch(url, **kwargs):
            if url in responses:
                return responses[url].encode(), 'text/html', url
            return api(url, **kwargs)
        with patch.object(engine, 'fetch', side_effect=fetch), patch.object(engine, 'adapter_for', return_value=(None, None)):
            source, records, _ = engine.discover(PAGE)
        self.assertEqual(source['kind'], 'profitbase')
        self.assertEqual(len(records), 1)


if __name__ == '__main__':
    unittest.main()
