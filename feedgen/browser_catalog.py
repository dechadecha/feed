"""Ограниченный браузерный поиск источников динамического каталога.

Playwright подключается только здесь и только тогда, когда быстрые способы ничего
не нашли. Страница может показать адрес API или поток, но cookies и служебные
заголовки браузера в схему фида не сохраняются. Обычные HTTP-источники затем
повторяются безопасным клиентом из engine.py; браузер остаётся только там, где без
него действительно нельзя получить DOM, SSE или бинарный ответ.
"""
import ipaddress
import base64
import json
import re
import socket
import struct
from urllib.parse import parse_qs, urlsplit

from catalogs import related_site


class BrowserUnavailable(Exception):
    pass


def _public(url):
    """Разрешаем только публичные HTTP(S)/WebSocket-адреса на стандартных портах."""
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
    """Числовые page/limit/offset превращаем в int, остальные поля сохраняем строками."""
    if (re.search(r'(?:^|_|\[)(?:offset|skip|from|page|page_number|current_page|limit|first|page_size|per_page|take)\]?$',
                  key, re.I) and re.fullmatch(r'-?\d+', value)):
        return int(value)
    return value


def _form_values(raw):
    """Разбираем application/x-www-form-urlencoded без потери повторяющихся полей."""
    values = parse_qs(raw, keep_blank_values=True, max_num_fields=300)
    return {key: _paging_scalar(key, items[0]) if len(items) == 1
            else [_paging_scalar(key, item) for item in items] for key, items in values.items()}


def _multipart_values(raw, content_type):
    """Читаем только текстовые поля multipart; загруженные файлы намеренно пропускаем."""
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
    """Готовим ограниченное тело публичного POST, которое сможет повторить engine.py."""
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


def _msgpack(data):
    """Декодируем безопасное подмножество MessagePack: только данные, без расширений."""
    pos, items = 0, 0
    def read(size):
        nonlocal pos
        if size < 0 or pos + size > len(data):
            raise ValueError('truncated msgpack')
        value = data[pos:pos + size]; pos += size
        return value
    def value(depth=0):
        nonlocal items
        # Ограничения не позволяют специально вложенному сообщению исчерпать память/стек.
        if depth > 40 or items > 100_000:
            raise ValueError('large msgpack')
        items += 1
        code = read(1)[0]
        if code <= 0x7f: return code
        if code >= 0xe0: return code - 256
        if 0xa0 <= code <= 0xbf: return read(code & 31).decode('utf-8')
        if 0x90 <= code <= 0x9f: return [value(depth + 1) for _ in range(code & 15)]
        if 0x80 <= code <= 0x8f: return {value(depth + 1): value(depth + 1) for _ in range(code & 15)}
        if code == 0xc0: return None
        if code in (0xc2, 0xc3): return code == 0xc3
        if code == 0xca: return struct.unpack('>f', read(4))[0]
        if code == 0xcb: return struct.unpack('>d', read(8))[0]
        sizes = {0xcc:(1,'>B'), 0xcd:(2,'>H'), 0xce:(4,'>I'), 0xcf:(8,'>Q'),
                 0xd0:(1,'>b'), 0xd1:(2,'>h'), 0xd2:(4,'>i'), 0xd3:(8,'>q')}
        if code in sizes:
            size, fmt = sizes[code]; return struct.unpack(fmt, read(size))[0]
        if code in (0xd9, 0xda, 0xdb):
            length = int.from_bytes(read({0xd9:1, 0xda:2, 0xdb:4}[code]), 'big')
            return read(length).decode('utf-8')
        if code in (0xdc, 0xdd):
            length = int.from_bytes(read(2 if code == 0xdc else 4), 'big')
            return [value(depth + 1) for _ in range(length)]
        if code in (0xde, 0xdf):
            length = int.from_bytes(read(2 if code == 0xde else 4), 'big')
            return {value(depth + 1): value(depth + 1) for _ in range(length)}
        raise ValueError('unsupported msgpack type')
    result = value()
    if pos != len(data):
        raise ValueError('trailing msgpack')
    return result


def binary_payload(data):
    """Декодируем JSON/MessagePack, в том числе внутри несжатой рамки gRPC-web.

    Сам protobuf без его схемы угадать нельзя. Поэтому после снятия пятибайтовой
    рамки принимается только содержимое, которое само является JSON или MessagePack.
    """
    if not isinstance(data, bytes) or not data or len(data) > 4 * 1024 * 1024:
        return None
    candidates = [data]
    if len(data) % 4 == 0 and re.fullmatch(br'[A-Za-z0-9+/=\r\n]+', data):
        try:
            decoded = base64.b64decode(data, validate=True)
            if decoded:
                candidates.insert(0, decoded)
                data = decoded
        except ValueError:
            pass
    pos = 0
    frames = []
    # Формат gRPC-web: 1 байт флагов, 4 байта длины, затем полезная нагрузка.
    while pos + 5 <= len(data):
        flag, size = data[pos], int.from_bytes(data[pos + 1:pos + 5], 'big')
        pos += 5
        if size > len(data) - pos:
            frames = []; break
        if flag & 0x80 == 0 and flag & 1 == 0:
            frames.append(data[pos:pos + size])
        pos += size
    if frames and pos == len(data):
        candidates = frames + candidates
    for raw in candidates:
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            pass
        try:
            return _msgpack(raw)
        except (UnicodeDecodeError, ValueError, TypeError):
            pass
    return None


def websocket_payload(value):
    """Извлекаем JSON/MessagePack из обычного WebSocket или сообщения Socket.IO."""
    if isinstance(value, bytes):
        return binary_payload(value)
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


def sse_payloads(text):
    """Разбираем JSON-сообщения из завершившегося текста ``text/event-stream``."""
    result = []
    for block in re.split(r'\r?\n\r?\n', text)[:1000]:
        data = '\n'.join(line[5:].lstrip() for line in block.splitlines() if line.startswith('data:'))
        if not data or data == '[DONE]':
            continue
        try:
            result.append(json.loads(data))
        except ValueError:
            continue
    return result


def capture(page_url, timeout_ms=35_000, max_responses=80, max_bytes=12 * 1024 * 1024):
    """Наблюдаем публичные API, потоки и DOM в заданных лимитах времени и памяти."""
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
            # Чужая страница не должна превратить серверный браузер в прокси к локальной сети.
            if request.url.startswith(('http://', 'https://')) and not _public(request.url):
                route.abort()
            elif request.resource_type in ('image', 'media', 'font'):
                route.abort()
            else:
                route.continue_()

        context.route('**/*', route_request)
        page = context.new_page()
        page.add_init_script("""() => {
          window.__feedgenSSE = [];
          const Native = window.EventSource;
          if (!Native) return;
          function Wrapped(url, options) {
            const stream = new Native(url, options);
            stream.addEventListener('message', event => {
              if (window.__feedgenSSE.length < 1000 && event.data.length < 4194304)
                window.__feedgenSSE.push({url: stream.url, data: event.data});
            });
            return stream;
          }
          Wrapped.prototype = Native.prototype;
          Object.defineProperties(Wrapped, {
            CONNECTING: {value: Native.CONNECTING}, OPEN: {value: Native.OPEN}, CLOSED: {value: Native.CLOSED}
          });
          window.EventSource = Wrapped;
        }""")

        def frame_seen(frame):
            # Внешний домен разрешается только после того, как страница реально открыла его iframe.
            if frame.parent_frame and _public(frame.url):
                frame_sites.add(frame.url)

        page.on('framenavigated', frame_seen)

        def allowed(url, request=None):
            # API должно принадлежать исходному сайту либо подтверждённому им iframe.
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
            supported = ('json' in ctype or 'text/html' in ctype
                         or 'text/event-stream' in ctype or 'grpc-web' in ctype
                         or 'msgpack' in ctype or 'octet-stream' in ctype)
            if not supported:
                return
            # Бесконечный EventSource нельзя читать через response.body(): он никогда не завершится.
            # Сообщения перехватывает установленный выше обработчик EventSource.
            if 'event-stream' in ctype:
                return
            try:
                body = response.body()
                if len(body) > max_bytes or used + len(body) > max_bytes:
                    return
            except Exception:
                return
            if any(word in ctype for word in ('grpc-web', 'msgpack', 'octet-stream')):
                decoded = binary_payload(body)
                payloads = [decoded] if decoded is not None else []
                method = 'BINARY'
            elif 'json' in ctype:
                try:
                    payloads = [json.loads(body)]
                except (UnicodeDecodeError, ValueError):
                    return
                method = request.method
            else:
                payloads = [{'__html__': body.decode('utf-8', 'replace')}]
                method = request.method
            if not payloads:
                return
            request_body = None
            encoding = None
            if request.method == 'POST':
                encoding, request_body = parse_request_body(request)
                if method == 'BINARY' and encoding is None:
                    encoding = 'browser'
                elif encoding is None or request_body is None:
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
                if not (method == 'BINARY' or isinstance(query, str) or isinstance(extensions, dict) or batched or any(
                        word in response.url.lower() for word in
                        ('graphql', 'search', 'filter', 'catalog', 'flat', 'apartment', 'lot', 'unit',
                         'realty', 'ajax', 'bitrix'))):
                    return
            used += len(body)
            for payload in payloads[:100]:
                if len(captured) >= max_responses:
                    break
                captured.append({'url': response.url, 'method': method,
                                 'request_method': request.method,
                                 'body': request_body, 'encoding': encoding,
                                 'content_type': ctype, 'frame_url': request.frame.url,
                                 'payload': payload})

        def websocket_seen(ws):
            # Сохраняем только декодируемые сообщения и учитываем общий лимит ответов/байтов.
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
        dom_used, dom_items = 0, 0

        def capture_dom_snapshot(step, complete=False):
            """Снимки нужны виртуальным спискам, которые удаляют карточки вне экрана."""
            nonlocal dom_used, dom_items
            for frame in page.frames[:20]:
                if dom_items >= 32 or not _public(frame.url):
                    continue
                if frame is not page.main_frame:
                    frame_sites.add(frame.url)
                try:
                    html = frame.content()
                except Exception:
                    continue
                size = len(html.encode('utf-8', 'replace'))
                if size > 4 * 1024 * 1024 or dom_used + size > 16 * 1024 * 1024:
                    continue
                dom_used += size
                dom_items += 1
                captured.append({'url': frame.url, 'method': 'DOM',
                                 'frame_url': frame.url, 'snapshot': step,
                                 'scroll_complete': bool(complete),
                                 'payload': {'__html__': html}})

        try:
            page.goto(page_url, wait_until='domcontentloaded', timeout=timeout_ms)
            page.wait_for_timeout(8_000)
            capture_dom_snapshot(0)
            # Идём небольшими шагами: при виртуализации прыжок сразу в конец пропускает
            # карточки посередине. Формы и ссылки не открываем.
            stable, previous = 0, None
            for step in range(1, 31):
                state = page.evaluate("""() => {
                    for (const button of document.querySelectorAll('button')) {
                      const text = (button.innerText || '').trim().toLowerCase();
                      if (/^(показать|загрузить|show|load).*(ещ[её]|more)/.test(text)) button.click();
                    }
                    const candidates = [document.scrollingElement,
                      ...document.querySelectorAll('main,[class*="list"],[class*="catalog"],'
                        + '[class*="scroll"],[style*="overflow"]')]
                      .filter(Boolean).filter(el => el.scrollHeight > el.clientHeight + 100)
                      .sort((a, b) => (b.scrollHeight - b.clientHeight) -
                                      (a.scrollHeight - a.clientHeight));
                    const el = candidates[0] || document.scrollingElement;
                    const before = el.scrollTop;
                    const amount = Math.max(500, Math.floor(el.clientHeight * 0.8));
                    el.scrollTop = Math.min(el.scrollTop + amount, el.scrollHeight - el.clientHeight);
                    if (el === document.scrollingElement) window.scrollTo(0, el.scrollTop);
                    return {top: el.scrollTop, before, height: el.scrollHeight,
                            client: el.clientHeight,
                            bottom: el.scrollTop + el.clientHeight >= el.scrollHeight - 2};
                }""")
                page.wait_for_timeout(500)
                current = (state.get('top'), state.get('height'), state.get('client'))
                stable = stable + 1 if state.get('bottom') and current == previous else 0
                complete = stable >= 2
                capture_dom_snapshot(step, complete)
                previous = current
                if complete:
                    break
            try:
                events = page.evaluate('() => window.__feedgenSSE || []')
            except Exception:
                events = []
            for event in events[:100]:
                if len(captured) >= max_responses or not _public(event.get('url', '')):
                    break
                try:
                    payload = json.loads(event.get('data', ''))
                except (TypeError, ValueError):
                    continue
                captured.append({'url': event['url'], 'method': 'SSE', 'payload': payload})
        finally:
            context.close()
            browser.close()
    return captured
