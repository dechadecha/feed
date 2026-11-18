"""Static discovery for Next.js, Nuxt and literal public GraphQL requests.

The module parses data and request descriptions; it never executes page JavaScript.
"""
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from catalogs import CatalogError, decoded, related_site, same_origin, unescape


def _scripts(html, ident):
    pattern = r'<script\b(?=[^>]*\bid=["\']' + re.escape(ident) + r'["\'])[^>]*>(.*?)</script>'
    return re.findall(pattern, html, re.I | re.S)


def unflatten_nuxt(values):
    """Resolve Nuxt/devalue's flattened JSON without evaluating JavaScript."""
    if not isinstance(values, list) or not values or len(values) > 200_000:
        raise CatalogError('Некорректный или слишком большой payload Nuxt')
    cache, active = {}, set()
    wrappers = {'Reactive', 'ShallowReactive', 'Ref', 'ShallowRef', 'Readonly',
                'ShallowReadonly', 'EmptyRef', 'EmptyShallowRef'}
    special = {-1: None, -2: float('nan'), -3: float('inf'), -4: float('-inf'), -5: -0.0}

    def ref(token, depth):
        if isinstance(token, bool) or not isinstance(token, int):
            return token
        if token < 0:
            return special.get(token)
        if token >= len(values):
            raise CatalogError('Payload Nuxt содержит ссылку за пределами массива')
        return resolve(token, depth + 1)

    def resolve(index, depth=0):
        if depth > 80:
            raise CatalogError('Payload Nuxt слишком глубоко вложен')
        if index in cache:
            return cache[index]
        if index in active:
            return None  # циклы состояния не нужны для поиска каталога
        active.add(index)
        value = values[index]
        if isinstance(value, dict):
            out = {}
            cache[index] = out
            for key, item in value.items():
                out[str(key)] = ref(item, depth)
        elif isinstance(value, list):
            if value and isinstance(value[0], str) and value[0] in wrappers:
                out = ref(value[1], depth) if len(value) > 1 else None
            elif value and value[0] == 'Date':
                out = ref(value[1], depth) if len(value) > 1 else None
            elif value and value[0] in ('Set', 'Map'):
                out = [ref(item, depth) for item in value[1:]]
            elif value and isinstance(value[0], str) and len(value) == 2:
                # App-defined devalue reducer: preserve its payload, not the type tag.
                out = ref(value[1], depth)
            else:
                out = []
                cache[index] = out
                out.extend(ref(item, depth) for item in value)
        else:
            out = value
        cache[index] = out
        active.remove(index)
        return out
    return resolve(0)


class _JSLiteral:
    """Small non-evaluating parser for the literal subset emitted by Nuxt 2."""
    def __init__(self, text, env=None):
        self.text, self.pos, self.env = text, 0, env or {}

    def ws(self):
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def value(self, depth=0):
        if depth > 80:
            raise ValueError('deep literal')
        self.ws()
        if self.pos >= len(self.text):
            raise ValueError('missing literal')
        char = self.text[self.pos]
        if char in "'\"":
            return self.string()
        if char == '{':
            return self.object(depth + 1)
        if char == '[':
            return self.array(depth + 1)
        number = re.match(r'-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?', self.text[self.pos:])
        if number:
            token = number.group(0); self.pos += len(token)
            return float(token) if any(c in token for c in '.eE') else int(token)
        ident = re.match(r'[A-Za-z_$][\w$]*', self.text[self.pos:])
        if not ident:
            raise ValueError('unsupported JavaScript')
        token = ident.group(0); self.pos += len(token)
        if token in self.env:
            return self.env[token]
        if token in ('null', 'undefined', 'NaN'):
            return None
        if token in ('true', 'false'):
            return token == 'true'
        raise ValueError('unknown identifier')

    def string(self):
        quote = self.text[self.pos]; self.pos += 1; out = []
        escapes = {'n': '\n', 'r': '\r', 't': '\t', 'b': '\b', 'f': '\f'}
        while self.pos < len(self.text):
            char = self.text[self.pos]; self.pos += 1
            if char == quote:
                return ''.join(out)
            if char != '\\':
                out.append(char); continue
            if self.pos >= len(self.text):
                break
            char = self.text[self.pos]; self.pos += 1
            if char == 'u':
                code = self.text[self.pos:self.pos + 4]
                if not re.fullmatch(r'[0-9a-fA-F]{4}', code): raise ValueError('bad escape')
                self.pos += 4; out.append(chr(int(code, 16)))
            else:
                out.append(escapes.get(char, char))
        raise ValueError('unterminated string')

    def array(self, depth):
        self.pos += 1; result = []; self.ws()
        while self.pos < len(self.text) and self.text[self.pos] != ']':
            result.append(self.value(depth)); self.ws()
            if self.text[self.pos:self.pos + 1] != ',': break
            self.pos += 1; self.ws()
        if self.text[self.pos:self.pos + 1] != ']': raise ValueError('array')
        self.pos += 1; return result

    def object(self, depth):
        self.pos += 1; result = {}; self.ws()
        while self.pos < len(self.text) and self.text[self.pos] != '}':
            if self.text[self.pos] in "'\"": key = self.string()
            else:
                match = re.match(r'[A-Za-z_$][\w$]*', self.text[self.pos:])
                if not match: raise ValueError('object key')
                key = match.group(0); self.pos += len(key)
            self.ws()
            if self.text[self.pos:self.pos + 1] != ':': raise ValueError('colon')
            self.pos += 1; result[key] = self.value(depth); self.ws()
            if self.text[self.pos:self.pos + 1] != ',': break
            self.pos += 1; self.ws()
        if self.text[self.pos:self.pos + 1] != '}': raise ValueError('object')
        self.pos += 1; return result


def nuxt2_payloads(html):
    """Parse direct and standard IIFE window.__NUXT__ assignments without eval."""
    result = []
    for match in re.finditer(r'window\.__NUXT__\s*=\s*', html):
        tail = html[match.end():match.end() + 2_000_000]
        try:
            direct = _JSLiteral(tail)
            result.append(direct.value())
            continue
        except ValueError:
            pass
        iife = re.match(r'\(function\s*\(([^)]*)\)\s*\{\s*return\s+', tail)
        if not iife:
            continue
        start = iife.end()
        try:
            params = [p.strip() for p in iife.group(1).split(',') if p.strip()]
            function_open = tail.find('{', iife.start())
            function_block = _balanced(tail, function_open, '{', '}')
            if not function_block:
                continue
            closing = function_open + len(function_block) - 1
            open_pos = closing + 1
            if tail[open_pos:open_pos + 1] != '(':
                continue
            call = _balanced(tail, open_pos)
            if not call:
                continue
            args_parser = _JSLiteral('[' + call[1:-1] + ']')
            args = args_parser.array(0)
            env = dict(zip(params, args))
            result.append(_JSLiteral(tail[start:closing], env).value())
        except (ValueError, IndexError):
            continue
    return result


def embedded_payloads(html):
    """Decoded hydration payloads from Next Pages Router and Nuxt 2/3/4."""
    result = nuxt2_payloads(html)
    for content in _scripts(html, '__NEXT_DATA__'):
        try:
            result.append(json.loads(content))
        except ValueError:
            continue
    for content in _scripts(html, '__NUXT_DATA__'):
        try:
            result.append(unflatten_nuxt(json.loads(content)))
        except (ValueError, CatalogError):
            continue
    return result


def payload_incomplete(html, scorer):
    """Whether hydration explicitly says that a matching record list has more pages."""
    def visit(value, depth=0):
        if depth > 12:
            return False
        if isinstance(value, dict):
            lists = [item for item in value.values()
                     if isinstance(item, list) and len(item) >= 2
                     and all(isinstance(row, dict) for row in item) and scorer(item)]
            if lists:
                size = max(map(len, lists))
                pagination = value.get('pagination') or value.get('pageInfo') or {}
                if isinstance(pagination, dict) and (pagination.get('haveItem') is True
                                                     or pagination.get('hasNextPage') is True):
                    return True
                for key in ('total', 'totalCount', 'total_count', 'count'):
                    if type(value.get(key)) is int and value[key] > size:
                        return True
            return any(visit(item, depth + 1) for item in value.values()
                       if isinstance(item, (dict, list)))
        if isinstance(value, list):
            return any(visit(item, depth + 1) for item in value[:50]
                       if isinstance(item, (dict, list)))
        return False
    return any(visit(payload) for payload in embedded_payloads(html))


def script_dependencies(script_url, text, page_url):
    values = re.findall(r'(?:from\s*|import\s*|import\(\s*)["\']([^"\']+\.js(?:\?[^"\']*)?)["\']', text)
    urls = [urljoin(script_url, value) for value in values]
    return list(dict.fromkeys(url for url in urls if related_site(page_url, url)))[:100]


def data_urls(page_url, html):
    """Refreshable framework payload URLs explicitly evidenced by the page."""
    urls = []
    for content in _scripts(html, '__NEXT_DATA__'):
        try:
            payload = json.loads(content)
        except ValueError:
            continue
        build = payload.get('buildId') if isinstance(payload, dict) else None
        if not isinstance(build, str) or not re.fullmatch(r'[\w.-]{3,100}', build):
            continue
        parts = urlsplit(page_url)
        path = parts.path.rstrip('/') or '/index'
        target = f'/_next/data/{build}{path}.json'
        urls.append(urlunsplit((parts.scheme, parts.netloc, target, parts.query, '')))
    text = unescape(decoded(html))
    for value in re.findall(r'["\']([^"\']*_payload\.json(?:\?[^"\']*)?)["\']', text):
        url = urljoin(page_url, value)
        if same_origin(page_url, url):
            urls.append(url)
    return list(dict.fromkeys(urls))[:10]


def _balanced(text, start, opening='(', closing=')'):
    depth, quote, escaped = 0, None, False
    for pos in range(start, min(len(text), start + 100_000)):
        char = text[pos]
        if quote:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in ('"', "'", '`'):
            quote = char
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return text[start:pos + 1]
    return None


def graphql_sources(page_url, documents):
    """Find strict JSON.stringify GraphQL fetches with literal public queries."""
    sources = []
    for document in documents:
        text = decoded(document)
        for match in re.finditer(r'fetch\(\s*(["\'])((?:\\.|(?!\1).)+)\1\s*,', text):
            try:
                endpoint = json.loads('"' + match[2].replace('"', '\\"') + '"') if match[1] == '"' else match[2]
            except ValueError:
                continue
            endpoint = unescape(endpoint)
            url = urljoin(page_url, endpoint)
            if not related_site(page_url, url) or not re.search(r'(?:^|/)(?:graphql|gql)(?:/|$)', urlsplit(url).path, re.I):
                continue
            call = _balanced(text, match.start())
            if not call or not re.search(r'method\s*:\s*["\']POST["\']', call, re.I):
                continue
            body_at = call.find('JSON.stringify(')
            if body_at < 0:
                continue
            obj_at = call.find('{', body_at)
            raw = _balanced(call, obj_at, '{', '}') if obj_at >= 0 else None
            if not raw:
                continue
            try:
                body = json.loads(raw)
            except ValueError:
                continue  # only strict data literals; never evaluate JavaScript
            query = body.get('query') if isinstance(body, dict) else None
            if (not isinstance(query, str) or len(query) > 100_000
                    or not re.match(r'^\s*(?:query\b|\{)', query) or re.search(r'\bmutation\b', query)):
                continue
            variables = body.get('variables', {})
            if not isinstance(variables, dict) or len(json.dumps(variables)) > 50_000:
                continue
            sources.append({'kind': 'graphql', 'schema': 'graphql', 'url': url,
                            'query': query, 'operation_name': body.get('operationName'),
                            'variables': variables})
    unique = {}
    for source in sources:
        key = (source['url'], source['query'], json.dumps(source['variables'], sort_keys=True))
        unique[key] = source
    return list(unique.values())[:10]
