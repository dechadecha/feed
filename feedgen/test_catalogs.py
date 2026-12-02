"""Регрессия поиска источников и повторной загрузки сохраненной схемы."""
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest.mock import patch

if os.name == 'nt':
    sys.modules.setdefault('fcntl', types.ModuleType('fcntl'))
import engine
import catalogs


BASE = 'https://example.org'


def rows(start=0, count=3):
    return [{'id': str(n), 'price': 10_000_000 + n, 'area': 40.5 + n,
             'url': BASE + '/flat/' + str(n)} for n in range(start, start + count)]


def hydra():
    return {'apartments': {str(n): dict(b=1, s=2, f=5, n=n, rc=2, sq=50.5 + n,
            st=(1 if n < 3 else n - 3), tc=20_000_000, ptc=18_000_000,
            tcd=(17_000_000 if n == 1 else None), plan='/plan.png') for n in range(1, 6)}}


def fake_fetch(responses):
    def fetch(url, **kwargs):
        if url not in responses:
            raise OSError('Not found')
        value = responses[url]
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        return value.encode(), 'application/json', url
    return fetch


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in [('DATA', self.tmp.name), ('PAUSE', 0)]:
            p = patch.object(engine, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(engine.time, 'sleep')
        p.start()
        self.addCleanup(p.stop)

    def load(self, responses, source=None):
        source = source or {'kind': 'api', 'url': BASE + '/api/flats/', 'path': 'results'}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            return engine.load_records({'source': source})

    def test_old_absolute_next(self):
        a, b = BASE + '/api/flats/', BASE + '/api/flats/?page=2'
        actual = self.load({a: {'results': rows(), 'next': b}, b: {'results': rows(3), 'next': None}})
        self.assertEqual(actual, rows() + rows(3))

    def test_explicit_empty_next_confirms_completeness(self):
        source = {'kind': 'api', 'url': BASE + '/api/flats/', 'path': 'results'}
        self.load({source['url']: {'results': rows(), 'next': None}}, source)
        self.assertTrue(source['pagination_confirmed'])

    def test_relative_next_and_links(self):
        a, b = BASE + '/api/flats/', BASE + '/api/flats/?page=2'
        actual = self.load({a: {'results': rows(), 'links': {'next': '?page=2'}},
                            b: {'results': rows(3, 1), 'links': {'next': None}}})
        self.assertEqual(len(actual), 4)

    def test_old_pages(self):
        a = BASE + '/api/flats/'
        actual = self.load({a: {'results': rows(), 'pagination': {'pages': 2}},
                            a + '?page=2': {'results': rows(3), 'pagination': {'pages': 2}}})
        self.assertEqual(len(actual), 6)

    def test_pagination_metadata_only_on_first_page(self):
        a = BASE + '/api/flats/'
        actual = self.load({a: {'results': rows(), 'pagination': {'pages': 3}},
                            a + '?page=2': {'results': rows(3)},
                            a + '?page=3': {'results': rows(6, 1)}})
        self.assertEqual(len(actual), 7)

    def test_page_parameter_replaced_not_duplicated(self):
        a = BASE + '/api/flats/?page=1&limit=3'
        actual = self.load({a: {'results': rows(), 'meta': {'last_page': 2, 'current_page': 1}},
                            a.replace('page=1', 'page=2'): {'results': rows(3), 'meta': {'last_page': 2, 'current_page': 2}}},
                           {'url': a, 'kind': 'api', 'path': 'results'})
        self.assertEqual(len(actual), 6)

    def test_nested_laravel_pagination(self):
        a = BASE + '/api/v1/buildings/flats?limit=3&page=1'
        b = a.replace('page=1', 'page=2')
        source = {'url': a, 'kind': 'api', 'path': 'data.data'}
        actual = self.load({
            a: {'data': {'total': 4, 'currentPage': 1, 'lastPage': 2, 'data': rows()}},
            b: {'data': {'total': 4, 'currentPage': 2, 'lastPage': 2, 'data': rows(3, 1)}},
        }, source)
        self.assertEqual(len(actual), 4)
        self.assertTrue(source['pagination_confirmed'])

    def test_camel_case_total_pages(self):
        a = BASE + '/api/v3/flats?limit=3&page=1'
        b = a.replace('page=1', 'page=2')
        source = {'url': a, 'kind': 'api', 'path': 'items'}
        actual = self.load({
            a: {'total': 4, 'page': 1, 'totalPages': 2, 'items': rows()},
            b: {'total': 4, 'page': 2, 'totalPages': 2, 'items': rows(3, 1)},
        }, source)
        self.assertEqual(len(actual), 4)
        self.assertTrue(source['pagination_confirmed'])

    def test_nuxt_hydration_query_is_applied_to_matching_api(self):
        values = [['ShallowReactive', 1], {'data': 2}, {'page:buildings.flats': 3},
                  {'query': 4}, {'limit': 5, 'page': 6, 'city[]': 7}, 12, 3, [8], 1]
        html = ('<script id="__NUXT_DATA__" type="application/json">' +
                json.dumps(values) + '</script>')
        urls = engine.hydration_api_urls(
            BASE + '/buildings/search/flats/spb', html,
            [BASE + '/api/v1/buildings/flats', BASE + '/api/v1/news'])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(urls[0]).query)
        self.assertEqual(query['limit'], ['100'])
        self.assertEqual(query['page'], ['1'])
        self.assertEqual(query['city[]'], ['1'])

    def test_offset(self):
        a = BASE + '/api/flats/?limit=3&offset=0'
        actual = self.load({a: {'results': rows(), 'total': 4},
                            a.replace('offset=0', 'offset=3'): {'results': rows(3, 1), 'total': 4}},
                           {'url': a, 'kind': 'api', 'path': 'results'})
        self.assertEqual(len(actual), 4)

    def test_embedded_json_cursor_uses_server_offset_until_finished(self):
        cursor1 = {'haveItem': True, 'page': 1, 'object': None, 'offset': 0, 'limit': 3}
        cursor2 = {'haveItem': True, 'page': 2, 'object': None, 'offset': 4, 'limit': 3}
        a = BASE + '/api/flats/?pagination=' + urllib.parse.quote(
            json.dumps(cursor1, separators=(',', ':')))
        b = BASE + '/api/flats/?pagination=' + urllib.parse.quote(
            json.dumps(cursor2, separators=(',', ':')))
        responses = {
            a: {'data': {'itemList': rows(), 'pagination': cursor2}},
            b: {'data': {'itemList': rows(3, 2), 'pagination': {
                'haveItem': False, 'page': 3, 'object': None, 'offset': 6, 'limit': 3}}},
        }
        source = {'url': a, 'kind': 'api', 'path': 'data.itemList'}
        actual = self.load(responses, source)
        self.assertEqual(len(actual), 5)
        self.assertTrue(source['pagination_confirmed'])

    def test_captured_embedded_cursor_is_reset_to_first_page(self):
        cursor = {'haveItem': True, 'page': 2, 'object': None, 'offset': 8, 'limit': 9}
        url = BASE + '/api/flats/?x=1&pagination=' + urllib.parse.quote(
            json.dumps(cursor, separators=(',', ':')))
        parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(catalogs.first_page_url(url)).query)
        first = json.loads(parsed['pagination'][0])
        self.assertEqual((first['page'], first['offset'], first['limit']), (1, 0, 9))

    def test_captured_standard_cursor_is_reset_to_first_page(self):
        url = BASE + '/api/flats/?limit=100&offset=18&page=2&city=1'
        parsed = urllib.parse.parse_qs(urllib.parse.urlsplit(catalogs.first_page_url(url)).query)
        self.assertEqual(parsed['offset'], ['0'])
        self.assertEqual(parsed['page'], ['1'])
        self.assertEqual(parsed['city'], ['1'])

    def test_etalon_style_fields_map_without_domain_rules(self):
        mapping = engine.guess_map(['id', 'price', 'area', 'img', 'objectTitle', 'deliveryName'])
        self.assertEqual(mapping['plan'], 'img')
        self.assertEqual(mapping['building'], 'objectTitle')
        self.assertEqual(mapping['due'], 'deliveryName')

    def test_actual_price_has_priority_over_list_price(self):
        mapping = engine.guess_map(['id', 'price', 'actual_price', 'base_price', 'area',
                                    'flatsplan_type', 'big_layout_png'])
        self.assertEqual(mapping['price'], 'actual_price')
        self.assertEqual(mapping['plan'], 'big_layout_png')

    def test_pre_discount_price_is_old_price(self):
        mapping = engine.guess_map(['_id', 'price', 'preDiscountPrice', 'discount',
                                    'area', 'rooms', 'plan'])
        self.assertEqual(mapping['price'], 'price')
        self.assertEqual(mapping['oldprice'], 'preDiscountPrice')

    def test_price_offer_is_current_and_plain_price_is_old(self):
        rows = [engine.flatten({'id': n, 'price': 5_000_000 + n,
                                'priceOffer': 4_000_000 + n, 'square': 30 + n,
                                'images': {'plan': f'https://img/{n}.png'}})
                for n in range(3)]
        with patch.object(engine, 'ask_ai', return_value={}):
            mapping, _ = engine.build_map(rows, BASE + '/flats', '')
        self.assertEqual(mapping['price'], 'priceOffer')
        self.assertEqual(mapping['oldprice'], 'price')
        self.assertEqual(mapping['area'], 'square')
        self.assertEqual(mapping['plan'], 'images.plan')

    def test_url_filters_are_applied_locally_to_complete_catalog(self):
        flat = [dict(id=str(n), price=8_000_000 + n * 2_000_000,
                     area=30 + n * 10, rooms=n % 3) for n in range(5)]
        mapping = {'price': 'price', 'area': 'area', 'rooms': 'rooms'}
        filters = engine.find_filters(
            flat, BASE + '/flats?rooms=1,2&price_min=10000000&areaTo=60&utm_source=x', mapping)
        self.assertEqual([(item['param'], item['op']) for item in filters],
                         [('rooms', 'in'), ('price_min', 'ge'), ('areaTo', 'le')])
        spec = {'source': {'url': BASE}, 'map': {
            'id': 'id', 'price': 'price', 'area': 'area', 'rooms': 'rooms',
            'oldprice': None, 'floor': None, 'floors_total': None, 'section': None,
            'building': None, 'number': None, 'finishing': None, 'due': None,
            'plan': None, 'url': None}, 'url_template': BASE + '/flats',
            'filters': filters, 'kinds': ['flat']}
        lots = engine.to_lots(spec, flat)
        self.assertEqual([lot['id'] for lot in lots], ['1', '2'])

    def test_composite_catalog_only_fills_missing_fields_by_strong_id(self):
        primary = [{'id': str(n), 'price': 10_000_000 + n, 'area': 40 + n}
                   for n in range(3)]
        addon = [{'flat_id': str(n), 'price': 1, 'plan': f'https://img/{n}.png'}
                 for n in range(3)]
        path, partial = engine.partial_records_in({'data': addon})
        self.assertEqual(path, 'data')
        merged, sources, joins = engine.merge_component_records(
            primary, [({'kind': 'api', 'url': BASE + '/plans', 'path': 'data'}, partial)])
        self.assertEqual([row['plan'] for row in merged], [f'https://img/{n}.png' for n in range(3)])
        self.assertEqual([row['price'] for row in merged], [10_000_000 + n for n in range(3)])
        self.assertEqual(joins, [{'primary_key': 'id', 'addon_key': 'flat_id'}])
        composite = {'kind': 'composite', 'url': BASE + '/api/flats',
                     'primary': {'kind': 'api', 'url': BASE + '/api/flats'},
                     'addons': sources, 'joins': joins}

        def load(spec):
            return primary if spec['source']['url'].endswith('/flats') else addon

        with patch.object(engine, 'load_records', side_effect=load):
            refreshed = engine.load_composite(composite)
        self.assertEqual(refreshed, merged)

    def test_discovery_builds_composite_from_complementary_apis(self):
        page = BASE + '/flats'
        flats_url = BASE + '/api/flats/?limit=100&offset=0'
        plans_url = BASE + '/api/plans/'
        html = '<script>fetch("/api/flats/");fetch("/api/plans/")</script>'
        primary = [{'id': str(n), 'price': 9_000_000 + n, 'area': 40 + n}
                   for n in range(3)]
        plans = [{'flat_id': str(n), 'plan': f'https://img/{n}.png'} for n in range(3)]
        responses = {page: html, flats_url: primary, plans_url: plans,
                     BASE + '/api/flats/?limit=100&offset=3': []}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            source, records, _ = engine.discover(page)
        self.assertEqual(source['kind'], 'composite')
        self.assertEqual([row['plan'] for row in records], [f'https://img/{n}.png' for n in range(3)])

    def test_discovery_combines_catalog_when_no_api_is_complete_alone(self):
        page = BASE + '/flats'
        areas_url = BASE + '/api/areas/'
        prices_url = BASE + '/api/prices/'
        plans_url = BASE + '/api/plans/'
        html = ('<script>fetch("/api/areas/");fetch("/api/prices/");'
                'fetch("/api/plans/")</script>')
        areas = [{'flat_id': str(n), 'area': 40 + n, 'rooms': 2} for n in range(3)]
        prices = [{'id': str(n), 'price': 9_000_000 + n} for n in range(3)]
        plans = [{'property_id': str(n), 'plan': f'https://img/{n}.png'} for n in range(3)]
        with patch.object(engine, 'fetch', side_effect=fake_fetch(
                {page: html, areas_url: areas, prices_url: prices, plans_url: plans})):
            source, records, _ = engine.discover(page)
        self.assertEqual(source['kind'], 'composite')
        self.assertEqual(len(source['addons']), 2)
        self.assertEqual(records[0]['price'], 9_000_000)
        self.assertEqual(records[0]['plan'], 'https://img/0.png')

    def test_incomplete_and_repeating_pages_fail(self):
        a = BASE + '/api/flats/'
        cases = [{a: {'results': rows(), 'total': 20}},
                 {a: {'results': rows(), 'next': a}},
                 {a: {'results': rows(), 'next': '?page=2'}, a + '?page=2': {'results': rows()}},
                 {a: {'results': rows(), 'next': 'https://another.org/api'}}]
        for response in cases:
            with self.subTest(response=response), self.assertRaises(engine.FeedError):
                self.load(response)

    def test_limit_offset_list_confirms_with_empty_control_page(self):
        first = BASE + '/api/flats/?limit=100&offset=0'
        last = BASE + '/api/flats/?limit=100&offset=3'
        source = engine.api_source(first, rows(), BASE + '/flats/', '')
        with patch.object(engine, 'fetch', side_effect=fake_fetch({last: []})):
            result = engine.load_api(source, rows())
        self.assertEqual(len(result), 3)
        self.assertTrue(source['pagination_confirmed'])

    def test_array_without_total_is_confirmed_by_live_page_counter(self):
        api = BASE + '/api/flats'
        page = BASE + '/flats'
        source = {'kind': 'api', 'url': api, 'path': '', 'page_url': page,
                  'count_evidence': True}
        responses = {api: rows(), page: '<div>Найдено 3 квартиры</div>'}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            result = engine.load_api(source)
        self.assertEqual(len(result), 3)
        self.assertTrue(source['pagination_confirmed'])
        self.assertEqual(engine.catalog_counts('<b>В продаже: 27 апартаментов</b>'), {27})

    def test_new_endpoint_from_config_and_script_on_arbitrary_host(self):
        html = '<script>config={JSON_FOLDER:"\\u002Fcustom\\u002Fjson"}</script>'
        js = 'function x(){var a="/data.json";return a}'
        self.assertIn(BASE + '/custom/json/data.json', catalogs.endpoint_urls(BASE, [html, js]))
        self.assertIn(BASE + '/another/data.json', catalogs.endpoint_urls(BASE, ['{"JSON_FOLDER":"/another"}', js]))

    def test_matching_catalog_endpoint_wins_large_bundle_budget(self):
        noise = ''.join(f'"/api/v1/news/{n}",' for n in range(50))
        urls = catalogs.endpoint_urls(BASE + '/buildings/search/flats/spb',
                                      [noise + '"/api/v1/buildings/flats"'])
        self.assertIn(BASE + '/api/v1/buildings/flats', urls)

    def test_api_root_and_catalog_route_are_composed(self):
        urls = catalogs.endpoint_urls(BASE + '/flats/list', [
            'baseURL:"/api/v3"; const routes={list:"/flats",all:"/flats/all"}'
        ])
        self.assertIn(BASE + '/api/v3/flats?limit=100&page=1', urls)

    def test_explicit_catalog_endpoint_gets_safe_page_size(self):
        urls = catalogs.endpoint_urls(BASE + '/flat/', ['fetch("/api/flats/")'])
        self.assertEqual(urls[0], BASE + '/api/flats/?limit=100&offset=0')

    def test_generic_filter_endpoint_on_filter_page_gets_priority(self):
        urls = catalogs.endpoint_urls(BASE + '/filter/', [
            'fetch("/api/news/"); fetch("/api/filter/")'
        ])
        self.assertEqual(urls[0], BASE + '/api/filter/?limit=100&offset=0')

    def test_conventional_endpoint_avoids_bundle_scan(self):
        self.assertEqual(
            catalogs.conventional_endpoint_urls(BASE + '/filter/'),
            [BASE + '/api/filter/?limit=100&offset=0'])
        self.assertEqual(catalogs.conventional_endpoint_urls(BASE + '/about/'), [])

    def test_next_app_router_pagination_metadata(self):
        html = ('<script>self.__next_f.push([1,"\\"pagination\\":{'
                '\\"total\\":3371,\\"currentPage\\":2,\\"perPage\\":39,'
                '\\"totalPages\\":87}"])</script>')
        self.assertEqual(engine.html_pagination(html), {
            'total': 3371, 'currentPage': 2, 'perPage': 39, 'totalPages': 87})

    def test_external_scripts_and_endpoints_excluded(self):
        html = ('<script src="https://evil.org/a.js"></script><script src="/app.js"></script>'
                '<script src="https://cdn.example.org/chunk.js"></script>')
        self.assertEqual(catalogs.script_urls(BASE, html),
                         [BASE + '/app.js', 'https://cdn.example.org/chunk.js'])
        self.assertEqual(catalogs.endpoint_urls(BASE, ['"http://127.0.0.1/data.json"']), [])
        self.assertTrue(catalogs.related_site(BASE, 'https://api.example.org/graphql'))
        self.assertFalse(catalogs.related_site(BASE, 'https://api.evil.org/graphql'))

    def test_dictionary_ids_preserved(self):
        payload = {'catalog': {str(n): dict(price=20_000_000, area=50.5 + n) for n in range(3)}}
        path, result = engine.records_in(payload)
        self.assertEqual(path, 'catalog')
        self.assertEqual([r['_catalog_key'] for r in result], ['0', '1', '2'])
        self.assertEqual(self.load({BASE: payload}, {'kind': 'api', 'url': BASE, 'path': path}), result)

    def test_hydra_profile_price_status_and_urls(self):
        records = catalogs.collection(hydra()['apartments'])
        template = catalogs.hydra_template(BASE, '<a href="/choose?building=1&section=2&floor=5&flat=1">', records)
        self.assertTrue(template.startswith(BASE + '/choose?'))
        result = catalogs.normalize(records, {'schema': 'hydra', 'lot_template': template})
        self.assertEqual([r['id'] for r in result], ['1', '2', '4'])
        self.assertEqual([r['price'] for r in result], [17_000_000, 18_000_000, 18_000_000])
        self.assertEqual(result[0]['url'], BASE + '/choose?building=1&section=2&floor=5&flat=1')
        self.assertEqual(result[0]['plan'], '/plan.png')

    def test_hydra_relative_svg_uses_evidenced_asset_prefix(self):
        records = [dict(id='1', st=1, sq=40, rc=1, f=2, s=1, b=3, n=4,
                        tc=10_000_000, tcd=10_000_000,
                        svg=['/project/apts/b3-s1-f2-p4.svg'])]
        result = catalogs.normalize(records, {
            'schema': 'hydra', 'page_url': BASE + '/search',
            'asset_prefix': BASE + '/hydra/svg/'})
        self.assertEqual(result[0]['plan'], BASE + '/hydra/svg/project/apts/b3-s1-f2-p4.svg')
        self.assertIsNone(result[0]['oldprice'])

    def test_hydra_without_ssr_links_uses_bundle_evidence(self):
        js = 'var p=new URLSearchParams({building:b,section:s,floor:f,flat:n});return"".concat(root,"/choose?").concat(p.toString())'
        self.assertTrue(catalogs.hydra_template(BASE, js, []).startswith(BASE + '/choose?'))
        self.assertIsNone(catalogs.hydra_template(BASE, '', []))

    def test_end_to_end_new_source_beats_seo_and_refreshes(self):
        page = BASE + '/search'
        html = '<script type="application/ld+json">' + json.dumps(rows()) + '</script>'
        html += '<script>config={JSON_FOLDER:"/custom"}</script><script src="/app.js"></script>'
        html += '<a href="/choose?building=1&section=2&floor=5&flat=1">'
        responses = {page: html, BASE + '/app.js': 'var file="/data.json";', BASE + '/custom/data.json': hydra()}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            source, records, _ = engine.discover(page)
            self.assertEqual(source['schema'], 'hydra')
            self.assertEqual(source['url'], BASE + '/custom/data.json')
            self.assertEqual(engine.load_records({'source': source}), records)
            self.assertEqual(len(records), 3)

    def test_old_html_source_and_next_payload(self):
        html = '<script>window.data=' + json.dumps(rows()) + '</script>'
        with patch.object(engine, 'fetch', side_effect=fake_fetch({BASE: html})):
            source, records, _ = engine.discover(BASE)
            self.assertEqual(source['kind'], 'html')
            self.assertEqual(engine.load_records({'source': source, 'map': {'price': 'price', 'area': 'area'}}), records)
        escaped = '<script>self.__next_f.push([1,' + json.dumps(json.dumps(rows())) + '])</script>'
        self.assertEqual(engine.html_candidates(escaped)[0], rows())

    def test_old_standard_api_discovery(self):
        responses = {BASE: '<html></html>', BASE + '/api/flats/?limit=10000': rows()}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            source, result, _ = engine.discover(BASE)
            self.assertEqual(source['kind'], 'api')
            self.assertEqual(result, rows())

    def test_failed_new_source_does_not_block_working_old_api(self):
        responses = {BASE: '<script>var url="/catalog.json";</script>',
                     BASE + '/catalog.json': {'results': rows(), 'total': 50},
                     BASE + '/api/flats/?limit=10000': rows(10)}
        with patch.object(engine, 'fetch', side_effect=fake_fetch(responses)):
            source, result, _ = engine.discover(BASE)
            self.assertEqual(source['url'], BASE + '/api/flats/?limit=10000')
            self.assertEqual(result, rows(10))

    def test_direct_json_catalog(self):
        with patch.object(engine, 'fetch', side_effect=fake_fetch({BASE: {'results': rows()}})):
            self.assertEqual(engine.discover(BASE)[1], rows())

    def test_old_feed_formats_and_refresh(self):
        samples = [
            ('yrl', '<realty-feed><offer internal-id="1"><price><value>10000000</value></price><area><value>40</value></area></offer></realty-feed>'),
            ('yml', '<yml_catalog><shop><offers><offer id="1"><price>10000000</price><param name="Площадь">40</param></offer></offers></shop></yml_catalog>'),
            ('cian', '<feed><object><ExternalId>1</ExternalId><Category>newBuildingFlatSale</Category><BargainTerms><Price>10000000</Price></BargainTerms><TotalArea>40</TotalArea></object></feed>'),
            ('avito', '<Ads><Ad><Id>1</Id><Price>10000000</Price><Square>40</Square></Ad></Ads>'),
            ('csv', 'id;price;area\n1;10000000;40\n2;11000000;50\n')]
        for fmt, body in samples:
            with self.subTest(fmt=fmt), patch.object(engine, 'fetch', side_effect=fake_fetch({BASE: body})):
                source, records, _ = engine.discover(BASE)
                self.assertEqual(source['format'], fmt)
                self.assertEqual(engine.load_records({'source': source}), records)

    def test_old_adapter_priority_and_refresh(self):
        adapter = {'host': 'example.org', 'code': r'/project/(\w+)', 'url': BASE + '/graphql',
                   'query': 'query {}', 'variables': {'code': '{code}'}, 'path': 'data.lots',
                   'lot_url': BASE + '/flat/{id}'}
        with patch.object(engine, 'adapters', return_value=[adapter]), patch.object(engine, 'fetch',
                side_effect=fake_fetch({BASE + '/graphql': {'data': {'lots': rows()}}})):
            source, result, _ = engine.discover(BASE + '/project/test')
            self.assertEqual(source['kind'], 'adapter')
            self.assertEqual(engine.load_records({'source': source}), result)

    def test_project_name_without_ai(self):
        cases = [('<title>Подбор квартир в Дом Дау по параметрам</title>', 'Дом Дау'),
                 ('<title>Подбор квартир в Дом Пример по параметрам</title>', 'Дом Пример'),
                 ('<h1>ЖК «Северный парк»</h1>', 'Северный парк'),
                 ('<title>Квартиры в ЖК «Новый сад» — официальный сайт</title>', 'Новый сад'),
                 ('<title>Купить квартиру в Москве</title>', '')]
        for html, expected in cases:
            with self.subTest(html=html):
                self.assertEqual(engine.project_name([], None, {}, html), expected)

    def test_idalite_discovery_and_refresh_on_arbitrary_domain(self):
        project = '12345678-1234-1234-1234-123456789012'
        page = BASE + '/flats'
        html = '<script src="https://cdn.idalite.ru/n/app.js"></script>"catalog/' + project + '/residential/plans/a.jpg"'
        source = catalogs.idalite_source(page, html)
        raw = [dict(id='a', slug='studio-a', project_id=project, status='free',
                    project_name='Тестовый дом', total_area=30, price=5000000, old_price=5500000,
                    rooms=0, floor_number=3, total_floors=20, layout_plan='catalog/a.jpg', finishing_type='pre_fine')]
        with patch.object(engine, 'fetch', side_effect=fake_fetch({page: html, source['url']: raw})):
            found, result, _ = engine.discover(page)
            self.assertEqual(found, source)
            self.assertEqual(engine.load_records({'source': found}), result)
            self.assertEqual(result[0]['url'], BASE + '/flats/studio-a')
            self.assertEqual(result[0]['complex'], 'Тестовый дом')
            self.assertEqual(result[0]['oldprice'], 5500000)
            self.assertTrue(result[0]['plan'].endswith('/catalog/a.jpg@jpg'))

    def test_idalite_rejects_wrong_project_and_sold_lots(self):
        for r in [dict(project_id='other', status='free'), dict(project_id='wanted', status='sold')]:
            with self.assertRaises(catalogs.CatalogError):
                catalogs.normalize([r], {'schema': 'idalite', 'project_id': 'wanted'})

    def test_array_total_header_pagination(self):
        start = BASE + '/list?limit=3&offset=0'
        def fetch(url, **kw):
            kw['response_headers']['x-total-count'] = '4'
            return json.dumps(rows(0, 3) if 'offset=0' in url else rows(3, 1)).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            result = engine.load_api({'url': start, 'path': ''})
        self.assertEqual(len(result), 4)

    def test_array_pagination_without_total_header(self):
        start = BASE + '/list?limit=3&offset=0'
        with patch.object(engine, 'fetch', side_effect=fake_fetch({start: rows(),
                start.replace('offset=0', 'offset=3'): rows(3, 1)})):
            result = engine.load_api({'url': start, 'path': '', 'page_size': 3})
        self.assertEqual(len(result), 4)

    def test_project_metadata_and_existing_index_priority(self):
        html = '<script type="application/ld+json">' + json.dumps({'@graph': [
            {'@type': 'Organization', 'name': 'Застройщик'},
            {'@type': 'ApartmentComplex', 'name': 'ЖК «Тестовый»'}]}) + '</script>'
        self.assertEqual(engine.project_name([], None, {}, html), 'Тестовый')
        self.assertEqual(engine.project_name([], {'value': '123'}, {'123': 'Из справочника'}, html), 'Из справочника')
        html += '<script type="application/ld+json">' + json.dumps({'@type': 'ApartmentComplex', 'name': 'Другой'}) + '</script>'
        self.assertEqual(engine.project_name([], None, {}, html), '')


if __name__ == '__main__':
    unittest.main()
