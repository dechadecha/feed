"""Bounded browser fallback that observes public JSON catalog responses.

Playwright is imported lazily: ordinary discovery and every refresh stay browser-free.
Page JavaScript is allowed to reveal an endpoint, but its response is never trusted as
the saved source until engine.py has replayed that endpoint with the normal safe fetch.
"""
import ipaddress
import json
import re
import socket
from urllib.parse import parse_qs, urlsplit

from catalogs import related_site


class BrowserUnavailable(Exception):
    pass


def _public(url):
    parts = urlsplit(url)
    allowed_ports = (None, 80, 443)
    if parts.scheme not in ('http', 'https', 'ws', 'wss') or not parts.hostname or parts.port not in allowed_ports:
        return False
    try:
        return all(ipaddress.ip_address(info[4][0].split('%')[0]).is_global
                   for info in socket.getaddrinfo(parts.hostname, None))
    except OSError:
        return False


def _paging_scalar(key, value):
    if (re.search(r'(?:^|_|\[)(?:offset|skip|from|page|page_number|current_page|limit|first|page_size|per_page|take)\]?$',
                  key, re.I) and re.fullmatch(r'-?\d+', value)):
        return int(value)
    return value


def _form_values(raw):
    values = parse_qs(raw, keep_blank_values=True, max_num_fields=300)
    return {key: _paging_scalar(key, items[0]) if len(items) == 1
            else [_paging_scalar(key, item) for item in items] for key, items in values.items()}


def _multipart_values(raw, content_type):
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    if not match:
        return None
    boundary = (match[1] or match[2]).encode()
    data = raw.encode('utf-8', 'surrogatepass') if isinstance(raw, str) else raw
    result = {}
    for part in data.split(b'--' + boundary)[1:-1]:
        head, sep, value = part.lstrip(b'\r\n').partition(b'\r\n\r\n')
        if not sep or b'filename=' in head.lower():
            continue
        name = re.search(br'name="([^"]{1,100})"', head, re.I)
        if not name:
            continue
        key = name[1].decode('utf-8', 'replace')
        text = _paging_scalar(key, value.rstrip(b'\r\n').decode('utf-8', 'replace'))
        if key in result:
            result[key] = result[key] + [text] if isinstance(result[key], list) else [result[key], text]
        else:
            result[key] = text
    return result or None


def parse_request_body(request):
    """A bounded, credential-free representation that engine.py can replay."""
    ctype = (request.headers.get('content-type') or '').lower()
    raw = request.post_data or ''
    if len(raw) > 100_000:
        return None, None
    try:
        if 'application/json' in ctype or ctype.endswith('+json'):
            return 'json', json.loads(raw)
        if 'application/x-www-form-urlencoded' in ctype:
            return 'form', _form_values(raw)
        if 'application/graphql' in ctype:
            return 'graphql', raw
        if 'multipart/form-data' in ctype:
            return 'multipart', _multipart_values(raw, ctype)
    except (TypeError, ValueError):
        return None, None
    return None, None


def websocket_payload(value):
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    if not isinstance(value, str) or len(value) > 4 * 1024 * 1024:
        return None
    candidates = [value]
    stripped = re.sub(r'^\d+(?:/[^,]+,)?', '', value)
    if stripped != value:
        candidates.append(stripped)
    for text in candidates:
        try:
            payload = json.loads(text)
        except ValueError:
            continue
        if (isinstance(payload, list) and len(payload) == 2
                and isinstance(payload[0], str) and isinstance(payload[1], (dict, list))):
            return payload[1]
        return payload
    return None


def capture(page_url, timeout_ms=35_000, max_responses=80, max_bytes=12 * 1024 * 1024):
    """Return replayable public JSON GET/POST responses observed while rendering."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable('Playwright не установлен') from exc

    captured, used, frame_sites = [], 0, set()
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, args=[
            '--disable-dev-shm-usage', '--disable-gpu', '--no-sandbox'])
        context = browser.new_context(
            user_agent='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/131 Safari/537.36',
            viewport={'width': 1365, 'height': 900})

        def route_request(route):
            request = route.request
            # A public page must not turn the server-side browser into an internal proxy.
            if request.url.startswith(('http://', 'https://')) and not _public(request.url):
                route.abort()
            elif request.resource_type in ('image', 'media', 'font'):
                route.abort()
            else:
                route.continue_()

        context.route('**/*', route_request)
        page = context.new_page()

        def frame_seen(frame):
            if frame.parent_frame and _public(frame.url):
                frame_sites.add(frame.url)

        page.on('framenavigated', frame_seen)

        def allowed(url, request=None):
            if related_site(page_url, url):
                return True
            frame_url = request.frame.url if request is not None else ''
            if frame_url and request is not None and request.frame.parent_frame and _public(frame_url):
                frame_sites.add(frame_url)
            return any(related_site(frame_url, url) for frame_url in frame_sites)

        def response_seen(response):
            nonlocal used
            request = response.request
            if (len(captured) >= max_responses or request.method not in ('GET', 'POST')
                    or request.resource_type not in ('xhr', 'fetch') or not _public(response.url)
                    or not allowed(response.url, request)):
                return
            ctype = (response.headers.get('content-type') or '').lower()
            if 'json' not in ctype:
                return
            try:
                body = response.body()
                if len(body) > max_bytes or used + len(body) > max_bytes:
                    return
                payload = json.loads(body)
            except Exception:
                return
            request_body = None
            encoding = None
            if request.method == 'POST':
                encoding, request_body = parse_request_body(request)
                if encoding is None or request_body is None:
                    return
                queries = ([request_body.get('query')] if isinstance(request_body, dict)
                           else [item.get('query') for item in request_body]
                           if isinstance(request_body, list) else [request_body]
                           if encoding == 'graphql' else [])
                if any(isinstance(query, str) and
                       ('mutation' in query.lower() or len(query) > 100_000) for query in queries):
                    return
                query = queries[0] if len(queries) == 1 else None
                extensions = request_body.get('extensions') if isinstance(request_body, dict) else None
                batched = isinstance(request_body, list) and all(isinstance(item, dict) for item in request_body)
                if not (isinstance(query, str) or isinstance(extensions, dict) or batched or any(
                        word in response.url.lower() for word in
                        ('graphql', 'search', 'filter', 'catalog', 'flat', 'apartment', 'lot', 'unit', 'realty'))):
                    return
            used += len(body)
            captured.append({'url': response.url, 'method': request.method,
                             'body': request_body, 'encoding': encoding,
                             'frame_url': request.frame.url, 'payload': payload})

        def websocket_seen(ws):
            if not _public(ws.url) or not allowed(ws.url):
                return
            def received(value):
                nonlocal used
                if len(captured) >= max_responses:
                    return
                payload = websocket_payload(value)
                if payload is None:
                    return
                size = len(json.dumps(payload, ensure_ascii=False))
                if size > max_bytes or used + size > max_bytes:
                    return
                used += size
                captured.append({'url': ws.url, 'method': 'WS', 'payload': payload})
            ws.on('framereceived', received)

        page.on('websocket', websocket_seen)

        page.on('response', response_seen)
        try:
            page.goto(page_url, wait_until='domcontentloaded', timeout=timeout_ms)
            page.wait_for_timeout(8_000)
        finally:
            context.close()
            browser.close()
    return captured
