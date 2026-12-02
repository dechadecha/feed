"""Дополнительное обнаружение каталогов. Код чужих страниц не исполняется."""
import html as html_lib
import json
import re
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode


class CatalogError(ValueError):
    pass


def decoded(text):
    # Только escape-последовательности путей, не выполнение JS/Nuxt payload.
    return text.replace(r'\u002F', '/').replace(r'\u002f', '/').replace(r'\/', '/')


def unescape(text):
    # html.unescape превращает &section= в §ion= даже без точки с запятой.
    return re.sub(r'&(?:#\d+|#x[\da-fA-F]+|\w+);', lambda m: html_lib.unescape(m[0]), text)


def project_name(html):
    """Название ЖК из разметки проекта и заголовков, без зависимости от LLM."""
    def clean(value):
        if not isinstance(value, str):
            return ''
        value = re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', value))).strip()
        value = re.sub(r'^(?:ЖК|жилой комплекс)\s+', '', value, flags=re.I).strip(' «»"')
        return value if 2 <= len(value) <= 80 else ''

    names = set()
    def visit(obj):
        if isinstance(obj, list):
            for item in obj:
                visit(item)
        elif isinstance(obj, dict):
            types = obj.get('@type', [])
            types = [types] if isinstance(types, str) else types
            if isinstance(types, list) and 'ApartmentComplex' in types:
                name = clean(obj.get('name'))
                if name:
                    names.add(name)
            for value in obj.values():
                if isinstance(value, (dict, list)):
                    visit(value)
    for content in re.findall(r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.I | re.S):
        try:
            visit(json.loads(content))
        except ValueError:
            continue
    if len(names) == 1:
        return names.pop()
    if len(names) > 1:
        return ''  # Страница нескольких комплексов: нельзя выбрать произвольный.
    for tag in ('h1', 'title'):
        for content in re.findall(fr'<{tag}\b[^>]*>(.*?)</{tag}>', html, re.I | re.S):
            text = re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', content))).strip()
            match = re.search(r'(?:ЖК|жилой комплекс|квартал)\s+[«"]?([^«»"|,.:;—–<]{2,80})', text, re.I)
            if match:
                return clean(re.split(r'\s+(?:по параметрам|от застройщика|официальный сайт)\b', match[1], flags=re.I)[0])
            # «Подбор квартир в Дом … по параметрам». Не принимаем за ЖК
            # произвольную географию из «Купить квартиру в Москве».
            match = re.search(r'(?:подбор|выбор|продажа|купить)\s+квартир\w*\s+в\s+'
                              r'(Дом\s+.+?)(?:\s+по параметрам|\s+от застройщика|\s*[|—–]|$)', text, re.I)
            if match:
                return clean(match[1])
    return ''


def same_origin(a, b):
    x, y = urlsplit(a), urlsplit(b)
    return (x.scheme, x.netloc.lower()) == (y.scheme, y.netloc.lower())


def related_site(a, b):
    """Same site or a sibling CDN/API subdomain; never an unrelated host or IP."""
    x, y = urlsplit(a), urlsplit(b)
    if x.scheme not in ('http', 'https') or y.scheme not in ('http', 'https'):
        return False
    if same_origin(a, b):
        return True
    hx = (x.hostname or '').encode('idna').decode('ascii')
    hy = (y.hostname or '').encode('idna').decode('ascii')
    if (not hx or not hy or re.fullmatch(r'[\d.]+|[\da-f:]+', hx, re.I)
            or re.fullmatch(r'[\d.]+|[\da-f:]+', hy, re.I)):
        return False
    def site(host):
        labels = host.lower().split('.')
        common = {('co', 'uk'), ('com', 'au'), ('com', 'br'), ('co', 'jp'), ('co', 'kz')}
        size = 3 if len(labels) >= 3 and tuple(labels[-2:]) in common else 2
        return '.'.join(labels[-size:]) if len(labels) >= size else host
    return site(hx) == site(hy)


def idalite_source(page_url, html):
    """Профиль платформы Idalite: проект берём из данных страницы, не из домена."""
    if urlsplit(page_url).path.rstrip('/') != '/flats':
        return None
    scripts = re.findall(r'<script\b[^>]*src=["\']([^"\']+)', html, re.I)
    if not any(urlsplit(u).hostname == 'cdn.idalite.ru' for u in scripts):
        return None
    projects = set(re.findall(r'catalog/([0-9a-f-]{36})/residential/', decoded(html)))
    if len(projects) != 1:
        raise CatalogError('Не удалось однозначно определить проект каталога Idalite')
    project = projects.pop()
    source = {'kind': 'api', 'schema': 'idalite', 'path': '', 'project_id': project,
              'page_url': page_url, 'page_size': 100,
              'url': urljoin(page_url, '/api/realty-filter/residential/real-estates') + '?' + urlencode(
                  {'project_id': project, 'status': 'free', 'limit': 100, 'offset': 0})}
    filters = [f'{key}={value}'[:300] for key, value in parse_qsl(urlsplit(page_url).query)]
    if filters:
        source['page_filters'] = filters
    return source


def endpoint_urls(page_url, documents):
    """Явные JSON/API-адреса и JSON_FOLDER + имя файла из скрипта."""
    urls, folders, files, api_roots, catalog_paths = [], [], [], [], []
    for document in documents:
        text = decoded(document)
        folders += re.findall(r'\bJSON_FOLDER["\']?\s*:\s*["\']([^"\']+)["\']', text)
        api_roots += re.findall(r'["\'`]((?:https?://[^"\'`\s]+)?/api/v\d+)["\'`]', text, re.I)
        catalog_paths += re.findall(
            r'["\'`](/(?:flats?|apartments?|properties|lots?|units)(?:/all)?)["\'`]', text, re.I)
        for value in re.findall(r'["\'`]((?:/|https?://)[^"\'`\s<>]{1,300})["\'`]', text):
            value = unescape(value)
            if value.startswith('/') and re.fullmatch(r'/[\w.-]+\.json', value):
                files.append(value)
            path = urlsplit(value).path
            query = dict(parse_qsl(urlsplit(value).query))
            graphql_get = (path.rstrip('/').endswith(('/graphql', '/gql'))
                           and ('query' in query or 'extensions' in query))
            if not (value.startswith(('/', 'https://', 'http://')) and
                    (path.endswith('.json') or '/api/' in path or graphql_get)):
                continue
            if re.search(r'manifest|package|tsconfig|map\.json|/locales/|/(?:feedback|recaptcha|login|logout|auth)(?:/|$)', path, re.I):
                continue
            url = urljoin(page_url, value)
            if related_site(page_url, url):
                if (not urlsplit(url).query and re.search(
                        r'/api/(?:v\d+/)?(?:buildings/)?(?:flats?|apartments?|properties|lots?|units|filter)/?$',
                        urlsplit(url).path, re.I)):
                    urls.append(urlunsplit(urlsplit(url)._replace(
                        query=urlencode({'limit': 100, 'offset': 0}))))
                urls.append(url)
    joined = [urljoin(page_url, folder.rstrip('/') + name)
              for folder in dict.fromkeys(folders) for name in dict.fromkeys(files)
              if related_site(page_url, urljoin(page_url, folder))]
    composed = []
    for root in dict.fromkeys(api_roots):
        root = urljoin(page_url, root)
        for path in dict.fromkeys(catalog_paths):
            url = root.rstrip('/') + '/' + path.lstrip('/')
            if related_site(page_url, url):
                parts = urlsplit(url)
                composed.append(urlunsplit(parts._replace(query=urlencode({'limit': 100, 'page': 1}))))
    result = list(dict.fromkeys(composed + joined + urls))
    page_words = set(re.findall(r'[a-z]+', urlsplit(page_url).path.lower()))
    catalog_words = {'flat', 'flats', 'apartment', 'apartments', 'commercial', 'filter',
                     'commercials', 'parking', 'parkings', 'storeroom',
                     'storerooms', 'property', 'properties', 'lot', 'lots', 'units'}

    def priority(url):
        words = set(re.findall(r'[a-z]+', urlsplit(url).path.lower()))
        page_catalog = {word.rstrip('s') for word in page_words & catalog_words}
        url_catalog = {word.rstrip('s') for word in words & catalog_words}
        if page_catalog & url_catalog:
            return 0
        if words & catalog_words:
            return 1
        return 2

    # В больших bundle первыми часто перечислены новости и служебные методы.
    # Каталог текущего раздела должен попасть в ограниченный бюджет проверки.
    return sorted(result, key=priority)[:40]


def conventional_endpoint_urls(page_url):
    """Пробуем стандартную пару /filter/ -> /api/filter/ до загрузки тяжёлых bundle."""
    parts = urlsplit(page_url)
    slug = parts.path.rstrip('/').rsplit('/', 1)[-1].lower()
    # /flats/ часто принадлежит Profitbase, MACRO и другим платформам с особым
    # протоколом, поэтому без дополнительных признаков угадываем только /filter/.
    if slug != 'filter':
        return []
    endpoint = urljoin(page_url, f'/api/{slug}/')
    return [urlunsplit(urlsplit(endpoint)._replace(
        query=urlencode({'limit': 100, 'offset': 0})))]


def script_urls(page_url, html):
    urls = [urljoin(page_url, unescape(x)) for x in
            re.findall(r'<script\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', html, re.I)]
    return list(dict.fromkeys(u for u in urls if related_site(page_url, u)))[:16]


def collection(value):
    if isinstance(value, dict) and all(isinstance(v, dict) for v in value.values()):
        # Ключ словаря часто является единственным стабильным ID.
        return [dict(v, **({'_catalog_key': k} if '_catalog_key' not in v else {}))
                for k, v in value.items()]
    if isinstance(value, list) and all(isinstance(v, dict) for v in value):
        return value
    raise CatalogError('Каталог изменил формат списка лотов')


def is_hydra(records):
    required = {'b', 's', 'f', 'n', 'rc', 'sq', 'st', 'tc'}
    return bool(records) and all(required <= r.keys() for r in records[:30])


def hydra_template(page_url, html, records):
    """Подтверждаем маршрут карточки по существующим ссылкам, не по имени сайта."""
    text = unescape(decoded(html))
    links = re.findall(r'(?:https?://[^\s"<>\\]+|/[\w/-]+)\?[^\s"<>\\]+', text)
    fields = {'building': 'b', 'section': 's', 'floor': 'f', 'flat': 'n'}
    signatures = {tuple(str(r.get(f)) for f in fields.values()) for r in records}
    for link in links:
        url = urljoin(page_url, link)
        if not same_origin(page_url, url):
            continue
        p = urlsplit(url)
        query = dict(parse_qsl(p.query))
        if set(query) != set(fields):
            continue
        if tuple(query[k] for k in fields) in signatures:
            return urlunsplit((p.scheme, p.netloc, p.path, '', '')) + '?' + '&'.join(
                k + '={' + v + '}' for k, v in fields.items())
    # SSR иногда не содержит карточек. Подтверждаем маршрут по коду конструктора
    # ссылки в bundle, не исполняя JS и не подставляя заранее известный /plans.
    for match in re.finditer(r'new URLSearchParams\(\{building:\w+,section:\w+,floor:\w+,flat:\w+\}\)', text):
        following = text[match.end():match.end() + 180]
        route = re.search(r'["\'](/[\w/-]+)\?["\']', following)
        if route:
            return urljoin(page_url, route[1]) + '?' + '&'.join(k + '={' + v + '}' for k, v in fields.items())
    return None


def normalize(records, source):
    if source.get('schema') == 'idalite':
        out = []
        for r in records:
            if r.get('project_id') != source['project_id'] or r.get('status') != 'free':
                raise CatalogError('Каталог Idalite вернул чужой проект или недоступные лоты')
            if not r.get('id') or not r.get('slug') or r.get('total_area') is None:
                raise CatalogError('Изменилась структура каталога Idalite')
            plan = r.get('plan') or r.get('layout_plan')
            if plan and not plan.startswith(('https://', 'http://')):
                plan = 'https://cdn.idalite.ru/i/insecure/q:85/rs:fit:1200:1200/plain/s3://idalite-media/' + plan.lstrip('/') + '@jpg'
            from urllib.parse import quote
            out.append(dict(r, area=r['total_area'], oldprice=r.get('old_price'),
                            floor=r.get('floor_number'), floors_total=r.get('total_floors'),
                            building=r.get('building_number'), section=r.get('section_number'),
                            complex=r.get('project_name'), due=r.get('completion_title'),
                            finishing={'pre_fine': 'Предчистовая', 'fine': 'Чистовая',
                                       'without': 'Без отделки'}.get(r.get('finishing_type')),
                            plan=plan, url=urljoin(source['page_url'], '/flats/' + quote(r['slug'], safe=''))))
        if len({r['id'] for r in out}) != len(out):
            raise CatalogError('Каталог Idalite повторяет квартиры на разных страницах')
        return out
    if source.get('schema') != 'hydra':
        return records
    if records and not is_hydra(records):
        raise CatalogError('Изменилась структура каталога Hydra')
    out = []
    for r in records:
        if str(r.get('st')) != '1':
            continue
        price = next((r[k] for k in ('tcd', 'ptc', 'tc') if r.get(k) is not None), None)
        oldprice = r.get('tc') if r.get('tc') != price else None
        plan = r.get('plan') or r.get('layout')
        if not plan:
            svg = r.get('svg')
            plan = svg[0] if isinstance(svg, list) and svg else svg
        if isinstance(plan, str) and plan:
            if plan.startswith(('https://', 'http://')):
                pass
            elif plan.startswith('/hydra/svg/') and source.get('page_url'):
                plan = urljoin(source['page_url'], plan)
            elif source.get('asset_prefix'):
                plan = source['asset_prefix'].rstrip('/') + '/' + plan.lstrip('/')
            elif source.get('page_url'):
                plan = urljoin(source['page_url'], plan)
        row = dict(r)
        row.update(id=r.get('id') or r.get('_catalog_key'), price=price, oldprice=oldprice,
                   area=r.get('sq'), rooms=r.get('rc'), floor=r.get('f'),
                   section=r.get('s'), building=r.get('b'), number=r.get('tr_n') or r.get('n'),
                   plan=plan)
        template = source.get('lot_template')
        if template:
            from urllib.parse import quote
            row['url'] = re.sub(r'\{(\w+)\}', lambda m: quote(str(r[m[1]]), safe=''), template)
        out.append(row)
    return out


def next_page(payload, current_url, received, page_size, state=None):
    """Распространенные next/links, pagination/meta, total + limit/offset."""
    state = {} if state is None else state
    if not isinstance(payload, dict):
        payload = {}
    containers = [payload]
    for key in ('pagination', 'meta'):
        if isinstance(payload.get(key), dict):
            containers.insert(0, payload[key])
    if isinstance(payload.get('data'), dict):
        # Laravel и похожие API кладут total/currentPage/lastPage прямо в data,
        # рядом с вложенным массивом data.
        containers.insert(0, payload['data'])
        for key in ('pagination', 'meta'):
            if isinstance(payload['data'].get(key), dict):
                containers.insert(0, payload['data'][key])
    total = next((c[k] for c in containers for k in ('total', 'total_count', 'count')
                  if isinstance(c.get(k), int) and not isinstance(c[k], bool)), None)
    if total is not None:
        state['total'] = total
    total = state.get('total')
    for c in containers:
        links = c.get('links')
        nxt = c.get('next') or c.get('next_page_url') or (links.get('next') if isinstance(links, dict) else None)
        if isinstance(nxt, str) and nxt:
            return urljoin(current_url, nxt), total
    if any(('next' in c or 'next_page_url' in c
            or isinstance(c.get('links'), dict) and 'next' in c['links']) for c in containers):
        state['confirmed'] = True
    parts = urlsplit(current_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    # Некоторые Nuxt/Vue-каталоги передают весь курсор следующим запросом в
    # одном JSON-параметре. Важно брать ответ сервера целиком: вычисленный нами
    # offset может отличаться из-за закрепленных или аукционных лотов.
    embedded = query.get('pagination')
    cursor = next((c for c in containers if type(c.get('haveItem')) is bool), None)
    if embedded is not None and cursor is not None:
        try:
            previous = json.loads(embedded)
        except (TypeError, ValueError):
            previous = None
        if isinstance(previous, dict):
            if not cursor['haveItem']:
                state['confirmed'] = True
                return None, total
            safe = {key: value for key, value in cursor.items()
                    if key in ('haveItem', 'page', 'object', 'offset', 'limit')
                    and (value is None or type(value) in (bool, int, float, str))}
            if safe:
                query['pagination'] = json.dumps(safe, ensure_ascii=False,
                                                 separators=(',', ':'))
                return urlunsplit(parts._replace(query=urlencode(query))), total
    pages = next((c[k] for c in containers for k in ('pages', 'total_pages', 'totalPages', 'last_page', 'lastPage', 'pageCount')
                  if isinstance(c.get(k), int)), None)
    if pages is not None:
        state['pages'] = pages
    pages = state.get('pages')
    current = next((c[k] for c in containers for k in ('current_page', 'page', 'currentPage')
                    if isinstance(c.get(k), int)), None)
    if pages is not None:
        current = current if current is not None else int(query.get('page', '1'))
        if current < pages:
            query['page'] = str(current + 1)
            return urlunsplit(parts._replace(query=urlencode(query))), total
        state['confirmed'] = True
        return None, total
    if total is not None and received < total and page_size:
        if 'offset' in query:
            query['offset'] = str(int(query['offset']) + page_size)
        elif 'page' in query or current is not None:
            query['page'] = str((current if current is not None else int(query['page'])) + 1)
        else:
            # total без контракта пагинации недостаточно, чтобы угадывать URL.
            raise CatalogError('Каталог отдал только часть лотов без ссылки на следующую страницу')
        return urlunsplit(parts._replace(query=urlencode(query))), total
    if total is not None and received >= total:
        state['confirmed'] = True
    return None, total


def first_page_url(url):
    """Возвращает перехваченный API-адрес к началу пагинации."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    raw = query.get('pagination')
    if raw is not None:
        try:
            cursor = json.loads(raw)
        except (TypeError, ValueError):
            cursor = None
        if isinstance(cursor, dict) and any(key in cursor for key in ('page', 'offset', 'haveItem')):
            if 'page' in cursor:
                cursor['page'] = 1
            if 'offset' in cursor:
                cursor['offset'] = 0
            if 'haveItem' in cursor:
                cursor['haveItem'] = True
            query['pagination'] = json.dumps(cursor, ensure_ascii=False, separators=(',', ':'))
    # Браузер часто успевает подгрузить вторую страницу до перехвата запроса.
    # Сбрасываем только стандартный курсор рядом с явным размером страницы.
    if 'page' in query:
        query['page'] = '1'
    if 'offset' in query and any(key in query for key in ('limit', 'per_page', 'perPage')):
        query['offset'] = '0'
    return urlunsplit(parts._replace(query=urlencode(query)))
