"""Bounded browser fallback that observes public JSON catalog responses.

Playwright is imported lazily: ordinary discovery and every refresh stay browser-free.
Page JavaScript is allowed to reveal an endpoint, but its response is never trusted as
the saved source until engine.py has replayed that endpoint with the normal safe fetch.
"""
import ipaddress
import json
import socket
from urllib.parse import urlsplit

from catalogs import related_site


class BrowserUnavailable(Exception):
    pass


def _public(url):
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.port not in (None, 80, 443):
        return False
    try:
        return all(ipaddress.ip_address(info[4][0].split('%')[0]).is_global
                   for info in socket.getaddrinfo(parts.hostname, None))
    except OSError:
        return False


def capture(page_url, timeout_ms=35_000, max_responses=80, max_bytes=12 * 1024 * 1024):
    """Return replayable public JSON GET/POST responses observed while rendering."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable('Playwright не установлен') from exc

    captured, used = [], 0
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

        def response_seen(response):
            nonlocal used
            request = response.request
            if (len(captured) >= max_responses or request.method not in ('GET', 'POST')
                    or request.resource_type not in ('xhr', 'fetch') or not _public(response.url)
                    or not related_site(page_url, response.url)):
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
            if request.method == 'POST':
                raw = request.post_data or ''
                if len(raw) > 100_000:
                    return
                try:
                    request_body = json.loads(raw)
                except (TypeError, ValueError):
                    return
                query = request_body.get('query') if isinstance(request_body, dict) else None
                if isinstance(query, str) and ('mutation' in query.lower() or len(query) > 100_000):
                    return
                if not (isinstance(query, str) or any(
                        word in response.url.lower() for word in
                        ('graphql', 'search', 'filter', 'catalog', 'flat', 'apartment', 'lot', 'unit', 'realty'))):
                    return
            used += len(body)
            captured.append({'url': response.url, 'method': request.method,
                             'body': request_body, 'payload': payload})

        page.on('response', response_seen)
        try:
            page.goto(page_url, wait_until='domcontentloaded', timeout=timeout_ms)
            page.wait_for_timeout(8_000)
        finally:
            context.close()
            browser.close()
    return captured
