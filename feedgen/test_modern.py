import json
import os
import sys
import types
import unittest
import urllib.parse
from unittest.mock import patch

if os.name == 'nt':
    sys.modules.setdefault('fcntl', types.ModuleType('fcntl'))
import engine
import modern
import browser_catalog
import html_catalog

BASE = 'https://example.org'


def rows(start=0, count=3):
    return [{'id': str(n), 'price': 10_000_000 + n, 'area': 40.5 + n,
             'rooms': 2, 'url': BASE + '/flat/' + str(n)} for n in range(start, start + count)]


def flatten_nuxt(value):
    values = []
    def put(item):
        index = len(values)
        values.append(None)
        if isinstance(item, dict):
            values[index] = {key: put(child) for key, child in item.items()}
        elif isinstance(item, list):
            values[index] = [put(child) for child in item]
        else:
            values[index] = item
        return index
    put(value)
    return values


class ModernFrameworkTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(engine.time, 'sleep')
        self.sleep.start()
        self.addCleanup(self.sleep.stop)

    def test_next_payload_and_refresh_url(self):
        payload = {'buildId': 'build-123', 'page': '/flats',
                   'props': {'pageProps': {'lots': rows()}}}
        html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + '</script>'
        self.assertEqual(engine.html_candidates(html)[0], rows())
        self.assertEqual(modern.data_urls(BASE + '/flats?city=1', html),
                         [BASE + '/_next/data/build-123/flats.json?city=1'])

    def test_nuxt_flat_payload_and_wrapper(self):
        values = flatten_nuxt({'data': {'lots': rows()}})
        html = '<script id="__NUXT_DATA__" type="application/json">' + json.dumps(values) + '</script>'
        self.assertEqual(engine.html_candidates(html)[0], rows())
        wrapped = [['ShallowReactive', 1], {'lots': 2}, [3, 4, 5],
                   {'id': 6, 'price': 7, 'area': 8},
                   {'id': 9, 'price': 10, 'area': 11},
                   {'id': 12, 'price': 13, 'area': 14},
                   '1', 10000000, 40.5, '2', 11000000, 41.5, '3', 12000000, 42.5]
        self.assertEqual(modern.unflatten_nuxt(wrapped)['lots'][0]['price'], 10000000)

    def test_nuxt2_direct_and_iife_payloads(self):
        direct = '<script>window.__NUXT__={data:[{lots:' + json.dumps(rows()) + '}]};</script>'
        self.assertEqual(engine.html_candidates(direct)[0], rows())
        iife = ('<script>window.__NUXT__=(function(a,b){return {data:[{lots:['
                '{id:a,price:10000000,area:40,rooms:b,url:"https://example.org/flat/1"},'
                '{id:"2",price:11000000,area:41,rooms:b,url:"https://example.org/flat/2"}]}]}'
                '}("1",2));</script>')
        payloads = modern.nuxt2_payloads(iife)
        self.assertEqual(payloads[0]['data'][0]['lots'][0]['id'], '1')

    def test_partial_nuxt_hydration_is_not_accepted_as_full_catalog(self):
        values = flatten_nuxt({'data': {'itemList': rows(0, 3),
                                        'pagination': {'haveItem': True, 'page': 2}}})
        html = '<script id="__NUXT_DATA__" type="application/json">' + json.dumps(values) + '</script>'
        with patch.object(engine, 'fetch', return_value=(html.encode(), 'text/html', BASE)), \
             patch.object(engine, 'adapter_for', return_value=(None, None)), \
             patch.object(browser_catalog, 'capture', side_effect=browser_catalog.BrowserUnavailable()):
            with self.assertRaisesRegex(engine.FeedError, 'целиком'):
                engine.discover(BASE)

    def test_recursive_chunk_dependencies_stay_on_related_site(self):
        script = ('import "./route.js"; import("https://cdn.example.org/catalog.js"); '
                  'import("https://evil.test/tracker.js")')
        self.assertEqual(modern.script_dependencies(BASE + '/_nuxt/app.js', script, BASE),
                         [BASE + '/_nuxt/route.js', 'https://cdn.example.org/catalog.js'])

    def test_browser_fallback_saves_only_replayable_api(self):
        page = '<html><script>window.__NUXT__={}</script></html>'
        api = BASE + '/api/flats/?city=1'
        project_rows = [{'id': n, 'min_price_flat': 10_000_000, 'square': 50,
                         'name': 'Project'} for n in range(5)]
        responses = [
            {'url': BASE + '/api/projects/', 'payload': {'items': project_rows}},
            {'url': api, 'payload': {'items': rows(0, 5)}},
        ]
        def fetch(url, **kwargs):
            if url == BASE:
                return page.encode(), 'text/html', url
            if url == api:
                return json.dumps({'items': rows(0, 5)}).encode(), 'application/json', url
            raise OSError('not found')
        with patch.object(engine, 'fetch', side_effect=fetch), \
             patch.object(engine, 'adapter_for', return_value=(None, None)), \
             patch.object(browser_catalog, 'capture', return_value=responses):
            source, actual, _ = engine.discover(BASE)
            refreshed = engine.load_records({'source': source})
        self.assertEqual(source['kind'], 'api')
        self.assertEqual(source['url'], api)
        self.assertNotIn('payload', source)
        self.assertEqual(actual, rows(0, 5))
        self.assertEqual(refreshed, actual)

    def test_browser_response_that_needs_fresh_session_is_preserved_safely(self):
        page = '<html><script>window.__NUXT__={}</script></html>'
        responses = [{'url': BASE + '/private/flats', 'payload': {'items': rows(0, 5)}}]
        def fetch(url, **kwargs):
            if url == BASE:
                return page.encode(), 'text/html', url
            raise OSError('session required')
        with patch.object(engine, 'fetch', side_effect=fetch), \
             patch.object(engine, 'adapter_for', return_value=(None, None)), \
             patch.object(browser_catalog, 'capture', return_value=responses):
            source, records, _ = engine.discover(BASE)
        self.assertEqual(source['kind'], 'browser_session')
        self.assertEqual(records, rows(0, 5))
        self.assertNotIn('cookie', json.dumps(source).lower())

    def test_many_incidental_endpoints_use_browser_before_probing(self):
        page = '<html><script src="/app.js"></script></html>'
        script = ';'.join('fetch("/api/incidental%d/")' % n for n in range(12))
        api = BASE + '/api/flats/'
        responses = [{'url': api, 'payload': {'items': rows(0, 6)}}]
        calls = []
        def fetch(url, **kwargs):
            calls.append(url)
            if url == BASE:
                return page.encode(), 'text/html', url
            if url == BASE + '/app.js':
                return script.encode(), 'application/javascript', url
            if url == api:
                return json.dumps({'items': rows(0, 6)}).encode(), 'application/json', url
            raise AssertionError('incidental endpoint was probed before browser: ' + url)
        with patch.object(engine, 'fetch', side_effect=fetch), \
             patch.object(engine, 'adapter_for', return_value=(None, None)), \
             patch.object(browser_catalog, 'capture', return_value=responses):
            source, actual, _ = engine.discover(BASE)
        self.assertEqual(source['url'], api)
        self.assertEqual(actual, rows(0, 6))
        self.assertNotIn(BASE + '/api/incidental0/', calls)

    def test_browser_api_ignores_broken_next_page_size(self):
        source = {'kind': 'api', 'url': BASE + '/api/flats/?offset=0&limit=100',
                  'path': 'results', 'page_size': 100}
        offsets = []
        def fetch(url, **kwargs):
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            offset = int(query['offset'])
            offsets.append(offset)
            part = rows(offset, min(100, 150 - offset))
            payload = {'count': 150, 'results': part,
                       'next': BASE + '/api/flats/?offset=8&limit=8'}
            return json.dumps(payload).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            actual = engine.load_api(source)
        self.assertEqual(len(actual), 150)
        self.assertEqual(offsets, [0, 100])

    def test_captured_request_body_formats(self):
        class Request:
            def __init__(self, content_type, data):
                self.headers = {'content-type': content_type}
                self.post_data = data
        self.assertEqual(browser_catalog.parse_request_body(Request(
            'application/x-www-form-urlencoded', 'offset=0&tag=a&tag=b')),
            ('form', {'offset': 0, 'tag': ['a', 'b']}))
        self.assertEqual(browser_catalog.parse_request_body(Request(
            'application/graphql', 'query Lots { lots { id } }')),
            ('graphql', 'query Lots { lots { id } }'))
        raw = ('--abc\r\nContent-Disposition: form-data; name="page"\r\n\r\n1\r\n--abc--\r\n')
        self.assertEqual(browser_catalog.parse_request_body(Request(
            'multipart/form-data; boundary=abc', raw)), ('multipart', {'page': 1}))

    def test_form_post_pagination_and_refresh(self):
        source = {'kind': 'post_api', 'url': BASE + '/search', 'path': 'items',
                  'body': {'offset': 0, 'limit': 2}, 'encoding': 'form', 'origin': BASE}
        offsets = []
        def fetch(url, **kwargs):
            data = dict(urllib.parse.parse_qsl(kwargs['body'].decode()))
            offsets.append(int(data['offset']))
            offset = offsets[-1]
            value = {'items': rows(offset, min(2, 3 - offset)), 'total': 3}
            self.assertIn('application/x-www-form-urlencoded', kwargs['headers']['Content-Type'])
            return json.dumps(value).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            self.assertEqual(engine.load_post_api(source), rows())
        self.assertEqual(offsets, [0, 2])

    def test_persisted_and_batched_graphql_post(self):
        persisted = {'operationName': 'Lots', 'variables': {'offset': 0, 'limit': 2},
                     'extensions': {'persistedQuery': {'version': 1, 'sha256Hash': 'a' * 64}}}
        source = {'kind': 'post_api', 'url': BASE + '/graphql', 'path': '[0].data.lots.items',
                  'body': [persisted], 'encoding': 'json', 'origin': BASE}
        calls = []
        def fetch(url, **kwargs):
            body = json.loads(kwargs['body'])
            offset = body[0]['variables']['offset']; calls.append(offset)
            return json.dumps([{'data': {'lots': {'items': rows(offset, min(2, 3-offset)),
                                                   'totalCount': 3}}}]).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            self.assertEqual(engine.load_post_api(source), rows())
        self.assertEqual(calls, [0, 2])

    def test_socketio_frames_and_browser_ws_refresh(self):
        frame = '42["lots",{"items":' + json.dumps(rows()) + ',"total":3}]'
        self.assertEqual(browser_catalog.websocket_payload(frame)['items'], rows())
        captured = [{'url': 'wss://example.org/socket.io/?sid=one', 'method': 'WS',
                     'payload': {'items': rows(n, 1), 'total': 3}} for n in range(3)]
        source = {'kind': 'browser_ws', 'page_url': BASE, 'url': captured[0]['url'],
                  'ws_route': 'wss://example.org/socket.io/', 'path': 'items'}
        with patch.object(browser_catalog, 'capture', return_value=captured):
            self.assertEqual(engine.load_browser_ws(source), rows())
        self.assertTrue(source['pagination_confirmed'])
        with patch.object(browser_catalog, 'capture', return_value=captured):
            discovered, actual = engine.discover_browser(BASE)
        self.assertEqual(discovered['kind'], 'browser_ws')
        self.assertEqual(actual, rows())

    def card_html(self, start=0, count=3):
        # Одинаковая разметка используется для JSON+HTML, Bitrix и DOM-only сценариев.
        return ''.join(
            f'<article class="flat-card" data-id="{n}">'
            f'<span class="flat-price">{10_000_000+n}</span>'
            f'<span class="flat-area">{40.5+n}</span>'
            '<span class="flat-rooms">2</span>'
            f'<a href="/flat/{n}">Flat {n}</a></article>'
            for n in range(start, start + count))

    def test_html_cards_nested_in_json_post(self):
        # Первая страница содержит две карточки, вторая — одну: частый крайний случай пагинации.
        first = {'html': self.card_html(0, 2), 'total': 3}
        path, records = engine.html_records_in(first)
        self.assertEqual(path, 'html')
        self.assertEqual(len(records), 2)
        source = {'kind': 'html_api', 'url': BASE + '/ajax/filter.php', 'html_path': 'html',
                  'body': {'page': 1, 'pageSize': 2}, 'encoding': 'json', 'origin': BASE}
        pages = []
        def fetch(url, **kwargs):
            page = json.loads(kwargs['body'])['page']; pages.append(page)
            payload = first if page == 1 else {'html': self.card_html(2, 1), 'total': 3}
            return json.dumps(payload).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            actual = engine.load_html_api(source)
        self.assertEqual(len(actual), 3)
        self.assertEqual(pages, [1, 2])
        self.assertTrue(source['pagination_confirmed'])

    def test_bitrix_form_ajax_html_and_empty_last_page(self):
        # Bitrix обычно принимает форму и завершает выдачу пустым HTML-фрагментом.
        source = {'kind': 'html_api', 'url': BASE + '/bitrix/services/main/ajax.php',
                  'html_path': '__html__', 'body': {'page': 1}, 'encoding': 'form', 'origin': BASE}
        pages = []
        def fetch(url, **kwargs):
            page = int(dict(urllib.parse.parse_qsl(kwargs['body'].decode()))['page'])
            pages.append(page)
            html = self.card_html(0, 3) if page == 1 else '<div class="empty">empty</div>'
            return html.encode(), 'text/html', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            actual = engine.load_html_api(source)
        self.assertEqual(len(actual), 3)
        self.assertEqual(pages, [1, 2])

    def test_dom_only_discovery_and_refresh(self):
        # Проверяем и первое обнаружение, и последующее обновление сохранённого источника.
        captured = [{'url': BASE + '/flats', 'method': 'DOM', 'frame_url': BASE + '/flats',
                     'payload': {'__html__': self.card_html(0, 4)}}]
        with patch.object(browser_catalog, 'capture', return_value=captured):
            source, actual = engine.discover_browser(BASE + '/flats')
            refreshed = engine.load_browser_dom(source)
        self.assertEqual(source['kind'], 'browser_dom')
        self.assertEqual(len(actual), 4)
        self.assertEqual(len(refreshed), 4)

    def test_virtual_dom_snapshots_are_merged(self):
        captured = [
            {'url': BASE + '/flats', 'method': 'DOM', 'frame_url': BASE + '/flats',
             'snapshot': 0, 'payload': {'__html__': self.card_html(0, 4)}},
            {'url': BASE + '/flats', 'method': 'DOM', 'frame_url': BASE + '/flats',
             'snapshot': 1, 'scroll_complete': True,
             'payload': {'__html__': self.card_html(2, 4)}},
        ]
        source = {'kind': 'browser_dom', 'page_url': BASE + '/flats',
                  'frame_url': BASE + '/flats'}
        actual = engine.load_browser_dom(source, captured)
        self.assertEqual(len(actual), 6)
        self.assertTrue(source['pagination_confirmed'])

    def test_public_browser_session_refreshes_without_saved_tokens(self):
        captured = [
            {'url': BASE + '/api/session/flats?page=1', 'method': 'GET',
             'request_method': 'GET', 'payload': {'items': rows(0, 2), 'total': 3}},
            {'url': BASE + '/api/session/flats?page=2', 'method': 'GET',
             'request_method': 'GET', 'payload': {'items': rows(2, 1), 'total': 3}},
        ]
        source = {'kind': 'browser_session', 'page_url': BASE + '/flats',
                  'session_route': BASE + '/api/session/flats',
                  'request_method': 'GET', 'path': 'items'}
        actual = engine.load_browser_session(source, captured)
        self.assertEqual(actual, rows())
        self.assertTrue(source['pagination_confirmed'])
        self.assertNotIn('cookie', json.dumps(source).lower())
        with patch.object(browser_catalog, 'capture', return_value=captured):
            self.assertEqual(engine.load_records({'source': source}), rows())

    def test_sse_catalog_discovery_and_refresh(self):
        # Один SSE event содержит один лот; загрузчик должен собрать полный список.
        captured = [{'url': BASE + '/events', 'method': 'SSE',
                     'payload': {'items': rows(n, 1), 'total': 3}} for n in range(3)]
        self.assertEqual(browser_catalog.sse_payloads(
            'event: lots\ndata: {"items":[{"id":1}]}\n\ndata: [DONE]\n\n'),
            [{'items': [{'id': 1}]}])
        with patch.object(browser_catalog, 'capture', return_value=captured):
            source, actual = engine.discover_browser(BASE)
            refreshed = engine.load_browser_sse(source)
        self.assertEqual(source['kind'], 'browser_sse')
        self.assertEqual(actual, rows())
        self.assertEqual(refreshed, rows())

    def test_messagepack_and_grpc_web_frames(self):
        # Один payload проверяется напрямую и внутри стандартной пятибайтовой gRPC-web рамки.
        packed = bytes.fromhex('82 a5 69 74 65 6d 73 91 83 a2 69 64 a1 31 a5 70 72 69 63 65 ce 00 98 96 80 a4 61 72 65 61 cb 40 44 40 00 00 00 00 00 a5 74 6f 74 61 6c 01')
        payload = browser_catalog.binary_payload(packed)
        self.assertEqual(payload['items'][0]['price'], 10_000_000)
        framed = b'\x00' + len(packed).to_bytes(4, 'big') + packed
        self.assertEqual(browser_catalog.binary_payload(framed), payload)
        captured = [{'url': BASE + '/grpc/catalog.Service/Lots', 'method': 'BINARY',
                     'payload': {'items': rows(), 'total': 3}}]
        with patch.object(browser_catalog, 'capture', return_value=captured):
            source, actual = engine.discover_browser(BASE)
            refreshed = engine.load_browser_binary(source)
        self.assertEqual(source['kind'], 'browser_binary')
        self.assertEqual(actual, rows())
        self.assertEqual(refreshed, rows())

    def graphql_script(self, variables=None, query=None):
        body = {'query': query or 'query Lots($limit:Int!,$offset:Int!){lots{items{id price area url} totalCount}}',
                'variables': variables or {'limit': 2, 'offset': 0}}
        return 'fetch("/graphql",{method:"POST",headers:{},body:JSON.stringify(' + json.dumps(body) + ')})'

    def test_graphql_literal_discovery_safety(self):
        sources = modern.graphql_sources(BASE, [self.graphql_script()])
        self.assertEqual(sources[0]['url'], BASE + '/graphql')
        self.assertEqual(sources[0]['variables']['limit'], 2)
        mutation = self.graphql_script(query='mutation Delete { deleteAll }')
        self.assertEqual(modern.graphql_sources(BASE, [mutation]), [])
        external = self.graphql_script().replace('"/graphql"', '"https://other.example/graphql"')
        self.assertEqual(modern.graphql_sources(BASE, [external]), [])
        dynamic = 'fetch("/graphql",{method:"POST",body:JSON.stringify({query:q,variables:v})})'
        self.assertEqual(modern.graphql_sources(BASE, [dynamic]), [])

    def test_graphql_offset_pagination_and_refresh(self):
        source = modern.graphql_sources(BASE, [self.graphql_script()])[0]
        offsets = []
        def fetch(url, **kwargs):
            request = json.loads(kwargs['body'])
            offset = request['variables']['offset']
            offsets.append(offset)
            part = rows(offset, min(2, 3 - offset))
            value = {'data': {'lots': {'items': part, 'totalCount': 3}}}
            return json.dumps(value).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            actual = engine.load_graphql(source)
            again = engine.load_records({'source': source})
        self.assertEqual(actual, rows())
        self.assertEqual(again, rows())
        self.assertEqual(offsets, [0, 2, 0, 2])
        self.assertTrue(source['pagination_confirmed'])

    def test_graphql_cursor_pagination(self):
        source = modern.graphql_sources(BASE, [self.graphql_script(
            variables={'first': 2, 'after': None},
            query='query Lots($first:Int!,$after:String){lots(first:$first,after:$after){nodes{id price area} pageInfo{hasNextPage endCursor}}}')])[0]
        def fetch(url, **kwargs):
            after = json.loads(kwargs['body'])['variables']['after']
            part = rows(0, 2) if after is None else rows(2, 1)
            info = {'hasNextPage': after is None, 'endCursor': 'next' if after is None else None}
            value = {'data': {'lots': {'nodes': part, 'pageInfo': info}}}
            return json.dumps(value).encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch):
            self.assertEqual(engine.load_graphql(source), rows())

    def test_graphql_incomplete_response_rejected(self):
        source = modern.graphql_sources(BASE, [self.graphql_script(variables={'limit': 2})])[0]
        value = {'data': {'lots': {'items': rows(0, 2), 'totalCount': 5}}}
        with patch.object(engine, 'fetch', return_value=(json.dumps(value).encode(), 'application/json', BASE + '/graphql')):
            with self.assertRaises(engine.FeedError):
                engine.load_graphql(source)

    def test_end_to_end_next_data_beats_small_ssr_sample(self):
        payload = {'buildId': 'build123', 'props': {'pageProps': {'lots': rows(0, 3)}}}
        html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + '</script>'
        data_url = BASE + '/_next/data/build123/index.json'
        responses = {BASE: html, data_url: {'pageProps': {'lots': rows(0, 7)}}}
        def fetch(url, **kwargs):
            if url not in responses:
                raise OSError('not found')
            value = responses[url]
            if not isinstance(value, str):
                value = json.dumps(value)
            return value.encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch), patch.object(engine, 'adapter_for', return_value=(None, None)):
            source, actual, _ = engine.discover(BASE)
        self.assertEqual(source['url'], data_url)
        self.assertEqual(actual, rows(0, 7))

    def test_external_nuxt_payload_refresh(self):
        payload = flatten_nuxt({'data': {'lots': rows(0, 4)}})
        page = '<script id="__NUXT_DATA__" type="application/json" data-src="/_payload.json"></script>'
        responses = {BASE: page, BASE + '/_payload.json': payload}
        def fetch(url, **kwargs):
            if url not in responses:
                raise OSError('not found')
            value = responses[url]
            if not isinstance(value, str):
                value = json.dumps(value)
            return value.encode(), 'application/json', url
        with patch.object(engine, 'fetch', side_effect=fetch), patch.object(engine, 'adapter_for', return_value=(None, None)):
            source, actual, _ = engine.discover(BASE)
            refreshed = engine.load_records({'source': source})
        self.assertEqual(source['schema'], 'nuxt')
        self.assertEqual(actual, rows(0, 4))
        self.assertEqual(refreshed, actual)

    def test_end_to_end_graphql_and_refresh(self):
        script = self.graphql_script()
        page = '<script src="/app.js"></script>'
        def fetch(url, **kwargs):
            if url == BASE:
                return page.encode(), 'text/html', url
            if url == BASE + '/app.js':
                return script.encode(), 'application/javascript', url
            if url == BASE + '/graphql':
                request = json.loads(kwargs['body'])
                offset = request['variables']['offset']
                value = {'data': {'lots': {'items': rows(offset, min(2, 3 - offset)), 'totalCount': 3}}}
                return json.dumps(value).encode(), 'application/json', url
            raise OSError('not found')
        with patch.object(engine, 'fetch', side_effect=fetch), patch.object(engine, 'adapter_for', return_value=(None, None)):
            source, actual, _ = engine.discover(BASE)
            refreshed = engine.load_records({'source': source})
        self.assertEqual(source['kind'], 'graphql')
        self.assertEqual(actual, rows())
        self.assertEqual(refreshed, rows())


if __name__ == '__main__':
    unittest.main()
