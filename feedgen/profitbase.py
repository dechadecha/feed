"""Public Profitbase Smart Catalog. No CRM keys or persisted access tokens."""
import json
import re
import time
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from catalogs import CatalogError, decoded, unescape


def discover(page_url, documents):
    candidates = set()
    widget_urls = []
    for document in documents:
        text = unescape(decoded(document)).replace(r'\"', '"')
        # Inspect the widget initializer, not unrelated account IDs in the page.
        for match in re.finditer(r'ProfitbaseWidget\s*\(|https://smart-catalog\.profitbase\.ru/eco', text):
            block = text[max(0, match.start() - 200):match.end() + 1800]
            ids = re.findall(r'\baccountId["\']?\s*:\s*["\']?(\d+)', block)
            domains = re.findall(r'\bpbDomain["\']?\s*:\s*["\']([^"\']+)', block)
            if domains and any(d != 'profitbase.ru' for d in domains):
                continue
            candidates.update(ids)
        widget_urls += re.findall(r'https://smart-catalog\.profitbase\.ru/[^\s"\'<>`]*', text)
    if urlsplit(page_url).hostname == 'smart-catalog.profitbase.ru':
        widget_urls.append(page_url)
    for url in widget_urls:
        query = dict(parse_qsl(urlsplit(url).query))
        if re.fullmatch(r'\d+', query.get('accountId', '')):
            candidates.add(query['accountId'])
    if not candidates:
        return None
    if len(candidates) != 1:
        raise CatalogError('На странице несколько каталогов Profitbase: укажи ссылку на один каталог')
    source = {'kind': 'profitbase', 'schema': 'profitbase', 'url': page_url,
              'account_id': candidates.pop(), 'project_ids': [], 'house_ids': [],
              'direct_links': True}
    # Keep the scope of explicit catalog links. Never silently discard filters.
    scopes = [page_url] + [u for u in widget_urls if 'accountId=' in u]
    for url in scopes:
        parts = urlsplit(url)
        path = parts.fragment.split('?', 1)[0] if parts.fragment.startswith('/catalog/') else parts.path
        house = re.search(r'/catalog/house/(\d+)', path)
        if house:
            source['house_ids'].append(house[1])
        queries = [parts.query]
        if '?' in parts.fragment:
            queries.append(parts.fragment.split('?', 1)[1])
        for query in queries:
            for key, value in parse_qsl(query):
                if key == 'projectId' and value.isdigit():
                    source['project_ids'].append(value)
                if key == 'filter':
                    if re.fullmatch(r'project:\d+(?:,\d+)*', value):
                        source['project_ids'].extend(value.split(':')[1].split(','))
                    elif value != 'property.status:AVAILABLE':
                        raise CatalogError('Фильтр Profitbase пока не поддерживается: открой каталог без фильтров по цене, комнатам и статусу')
    for key in ('project_ids', 'house_ids'):
        source[key] = sorted(set(source[key]))
    return source


def load(source, fetch, max_lots=3000, pause=0.4):
    account = str(source.get('account_id', ''))
    if not re.fullmatch(r'\d{1,12}', account):
        raise CatalogError('Некорректный идентификатор каталога Profitbase')
    page = urlsplit(source['url'])
    referer = urlunsplit((page.scheme, page.netloc, '', '', ''))
    if page.hostname == 'smart-catalog.profitbase.ru':
        referer = dict(parse_qsl(page.query)).get('referrer', referer)

    def request(url, **kwargs):
        return json.loads(fetch(url, accept='application/json', **kwargs)[0])

    # These are public widget client identifiers from cdn.profitbase.ru/smart/sw.js.
    auth = request('https://sso.profitbase.ru/api/oauth2/token',
                   body=json.dumps({'client_id': 'site_widget', 'client_secret': 'site_widget',
                                    'grant_type': 'site_widget', 'scope': 'SITE_WIDGET',
                                    'referer': referer}).encode(),
                   headers={'Content-Type': 'application/json', 'X-Tenant-Id': account,
                            'Referer': referer + '/'})
    if not isinstance(auth.get('access_token'), str):
        raise CatalogError('Profitbase не разрешил чтение публичного каталога')
    headers = {'Authorization': 'Bearer ' + auth['access_token']}
    root = f'https://pb{account}.profitbase.ru/api/v4/json/'
    houses_response = request(root + 'house', headers=headers)
    houses = houses_response.get('data')
    if not isinstance(houses, list):
        raise CatalogError('Не удалось получить дома каталога Profitbase')
    houses = {str(h['id']): h for h in houses}
    params = [('returnFilteredCount', 'true'), ('full', 'true'), ('limit', '100'),
              ('status[]', 'AVAILABLE')]
    params += [('projectIds[]', p) for p in source.get('project_ids', [])]
    house_ids = source.get('house_ids', [])
    if len(house_ids) > 1:
        raise CatalogError('На странице несколько отдельных каталогов домов Profitbase')
    if house_ids:
        params.append(('houseId', house_ids[0]))
    rows, seen, expected = [], set(), None
    for _ in range(100):
        response = request(root + 'property?' + urlencode(params + [('offset', len(rows))]), headers=headers)
        data = response.get('data', {})
        part, total = data.get('properties'), data.get('filteredCount')
        if not isinstance(part, list) or not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise CatalogError('Profitbase вернул неизвестный формат или не сообщил количество лотов')
        if expected is not None and total != expected:
            raise CatalogError('Количество лотов Profitbase изменилось во время загрузки; повтори обновление')
        expected = total
        if total > max_lots:
            raise CatalogError(f'Каталог Profitbase превышает лимит {max_lots} лотов; выбери отдельный ЖК')
        for row in part:
            ident = row.get('id')
            if not ident or str(ident) in seen:
                raise CatalogError('Profitbase повторяет лоты или не сообщил идентификатор')
            seen.add(str(ident))
        rows.extend(part)
        if len(rows) == total:
            return normalize(rows, source, houses)
        if not part or len(rows) > total:
            raise CatalogError(f'Каталог Profitbase загружен не полностью: {len(rows)} из {total}')
        time.sleep(pause)
    raise CatalogError('Каталог Profitbase превышает лимит 100 страниц')


def normalize(rows, source, houses):
    result = []
    for row in rows:
        if source.get('project_ids') and str(row.get('projectId')) not in source['project_ids']:
            raise CatalogError('Profitbase вернул лот другого проекта')
        if source.get('house_ids') and str(row.get('house_id')) not in source['house_ids']:
            raise CatalogError('Profitbase вернул лот другого дома')
        if row.get('status') != 'AVAILABLE' or row.get('isHouseArchive'):
            continue
        # Parking, storage and commercial units are not apartments.
        if row.get('typePurpose') != 'residential':
            continue
        house = houses.get(str(row.get('house_id')))
        if not house:
            raise CatalogError('Для лота Profitbase не найден дом')
        price = row.get('price') or {}
        area = row.get('area') or {}
        plan = next((p.get('source') for p in row.get('planImages', []) if p.get('source') and not p.get('technical')), None)
        plan = plan or row.get('preset')
        quarter = house.get('developmentEndQuarter') or {}
        due = f"{quarter['year']}-{quarter['quarter']}" if quarter.get('year') and quarter.get('quarter') else None
        route = f"/catalog/house/{row['house_id']}/grid?propertyId={row['id']}"
        page = urlsplit(source['url'])
        query = urlencode({'accountId': source['account_id'], 'pbDomain': 'profitbase.ru',
                           'referrer': dict(parse_qsl(page.query)).get('referrer',
                               urlunsplit((page.scheme, page.netloc, '', '', ''))),
                           'propertyId': row['id']})
        # /eco waits for parent authentication. The public /catalog shell opens
        # independently; host sites can override/ignore incoming widget hashes.
        url = urlunsplit(('https', 'smart-catalog.profitbase.ru', route.split('?')[0], query, ''))
        result.append({'id': str(row['id']), 'type': row.get('propertyType'),
                       'price': price.get('value'), 'oldprice': price.get('prevValue'),
                       'area': area.get('area_total'), 'rooms': 0 if row.get('studio') else row.get('rooms_amount'),
                       'floor': row.get('floor'), 'floors_total': house.get('maxFloor'),
                       'section': row.get('sectionName') or row.get('sectionNumber'),
                       'building': row.get('houseName'), 'number': row.get('number'),
                       'complex': re.sub(r'^ЖК\s+', '', row.get('projectName') or '', flags=re.I).strip(' «»'),
                       'plan': plan, 'url': url, 'finishing': (row.get('attributes') or {}).get('facing') or house.get('facing'),
                       'due': due})
    return result
