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
import macro_catalog
from catalogs import CatalogError

PAGE = 'https://developer.example/flats#/macrocatalog/houses/20/objects?category=flat&activity=sell'
EMBED = 'https://api.macroserver.ru/estate/embedjs/?domain=' + urlsplit(PAGE).hostname
HTML = '<script src="' + EMBED + '"></script>'


def house():
    return {'id': 20, 'complex_id': 10, 'name': 'Дом 1', 'complex_name': 'ЖК Пример'}


def row(ident, status='available'):
    return {'id': ident, 'status': status, 'public_house_name': 'Дом 1', 'houseFloors': 15,
            'complex_id': 10, 'complex_title': 'ЖК «Пример»',
            'estate': {'house': 20, 'category': 'flat', 'category_raw': 'flat',
                       'estate_activity': 'sell', 'estate_rooms': 2, 'estate_studia': None,
                       'estate_area': '42.30', 'estate_price': '9000000.00',
                       'priceWithoutDiscount': '9500000.00', 'estate_floor': 3,
                       'geo_flatnum': str(ident), 'geo_house_entrance': 1,
                       'restoration_id': 5},
            'plans': {'primary': {'plan_url': 'https://developer.example/plan.jpg'}},
            'inService': {'year': 2027, 'quartal': 2}}


class MacroCatalogTests(unittest.TestCase):
    def setUp(self):
        self.source = macro_catalog.discover(PAGE, [HTML])
        self.calls = []

    def fetcher(self, pages):
        def fetch(url, **kwargs):
            self.calls.append((url, kwargs))
            if '/embedjs/' in url:
                value = "api_url: 'https://api.macroserver.ru/estate/request/get_request_url/?domain=developer.example&check=public'"
            elif '/get_request_url/' in url:
                value = {'url': 'https://api.macroserver.ru/estate/catalog/?session=public'}
            else:
                request = json.loads(kwargs['body'])
                if request['action'] == 'get_data':
                    value = {'success': True, 'houses': [house()],
                             'restorations': [{'id': 5, 'name': 'Чистовая'}]}
                else:
                    page = request['data']['page']
                    value = pages[page]
            if not isinstance(value, str):
                value = json.dumps(value)
            return value.encode(), 'application/json', url
        return fetch

    def test_discovery_scope_and_filters(self):
        self.assertEqual(self.source['house_id'], 20)
        self.assertEqual(self.source['category'], 'flat')
        self.assertEqual(self.source['embed_url'], EMBED)
        direct = 'https://developer.example/#/macrocatalog/complex/objects/10?category=apartment&activity=sell'
        source = macro_catalog.discover(direct, [HTML])
        self.assertEqual(source['complex_id'], 10)
        self.assertEqual(source['category'], 'apartment')
        filtered = macro_catalog.discover(PAGE + '&rooms=2', [HTML])
        self.assertEqual(filtered['page_filters'], ['rooms=2'])
        with self.assertRaises(CatalogError):
            macro_catalog.discover(PAGE, [HTML.replace('api.macroserver.ru', 'evil.example')])

    def test_first_page_covers_two_pages_and_refresh(self):
        pages = {0: {'objects': [row(1), row(2)], 'count': 3, 'isLastPage': False},
                 2: {'objects': [row(3)], 'count': 3, 'isLastPage': True}}
        with patch.object(engine, 'fetch', side_effect=self.fetcher(pages)), patch.object(macro_catalog.time, 'sleep'):
            actual = engine.load_records({'source': self.source})
            again = engine.load_records({'source': self.source})
        self.assertEqual(actual, again)
        self.assertEqual([r['id'] for r in actual], ['1', '2', '3'])
        self.assertEqual(actual[0]['complex'], 'Пример')
        self.assertEqual(actual[0]['finishing'], 'Чистовая')
        self.assertEqual(actual[0]['due'], '2027-2')
        self.assertEqual(actual[0]['url'], 'https://developer.example/flats#/macrocatalog/unit/1')
        object_requests = [json.loads(k['body']) for _, k in self.calls if k.get('body')]
        self.assertEqual([r['data']['page'] for r in object_requests if r['action'] == 'objects_list'], [0, 2, 0, 2])

    def test_status_category_activity_and_studio(self):
        records = [row(1), row(2, 'booked'), row(3), row(4)]
        records[2]['estate']['category_raw'] = 'garage'
        records[3]['estate']['estate_rooms'] = 1
        records[3]['estate']['estate_studia'] = 1
        records[0]['estate']['priceWithoutDiscount'] = records[0]['estate']['estate_price']
        result = macro_catalog.normalize(records, self.source, {'20': house()}, [{'id': 5, 'name': 'Чистовая'}])
        self.assertEqual([r['id'] for r in result], ['1', '4'])
        self.assertIsNone(result[0]['oldprice'])
        self.assertEqual(result[1]['rooms'], 0)

    def test_partial_duplicate_changed_and_limit_rejected(self):
        cases = [
            {0: {'objects': [row(1)], 'count': 2, 'isLastPage': False},
             2: {'objects': [], 'count': 2, 'isLastPage': True}},
            {0: {'objects': [row(1)], 'count': 2, 'isLastPage': False},
             2: {'objects': [row(1)], 'count': 2, 'isLastPage': True}},
            {0: {'objects': [row(1)], 'count': 2, 'isLastPage': False},
             2: {'objects': [row(2)], 'count': 3, 'isLastPage': True}},
        ]
        for pages in cases:
            with self.subTest(pages=pages), self.assertRaises(CatalogError):
                macro_catalog.load(self.source, self.fetcher(pages), pause=0)
        pages = {0: {'objects': [row(1), row(2)], 'count': 2, 'isLastPage': True}}
        with self.assertRaises(CatalogError):
            macro_catalog.load(self.source, self.fetcher(pages), max_lots=1, pause=0)

    def test_engine_discovers_external_initializer(self):
        page = 'https://developer.example/flats'
        responses = {page: '<script src="/init.js"></script>',
                     'https://developer.example/init.js': HTML}
        api = self.fetcher({0: {'objects': [row(1)], 'count': 1, 'isLastPage': True}})
        def fetch(url, **kwargs):
            if url in responses:
                return responses[url].encode(), 'text/html', url
            return api(url, **kwargs)
        with patch.object(engine, 'fetch', side_effect=fetch), patch.object(engine, 'adapter_for', return_value=(None, None)):
            source, records, _ = engine.discover(page)
        self.assertEqual(source['kind'], 'macro')
        self.assertEqual(len(records), 1)

    def test_first_floor_is_not_treated_as_boolean(self):
        spec = {'source': self.source, 'map': {field: field for field in engine.FIELDS},
                'url_template': '{url}', 'url_confirmed': True}
        normalized = macro_catalog.normalize([row(1)], self.source, {'20': house()}, [])
        lot = engine.to_lots(spec, normalized)[0]
        self.assertEqual(lot['floor'], '3')
        normalized[0]['floor'] = 1
        self.assertEqual(engine.to_lots(spec, normalized)[0]['floor'], '1')


if __name__ == '__main__':
    unittest.main()
