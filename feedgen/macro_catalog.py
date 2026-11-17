"""Read the public MACRO catalog through the same session flow as its widget."""
import json
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from catalogs import CatalogError, decoded, unescape

API_HOSTS = {'api.macroserver.ru', 'api.macro.sbercrm.com',
             'api.macroserver.kz', 'api.macroserver.uz'}


def discover(page_url, documents):
    endpoints = set()
    for document in documents:
        text = unescape(decoded(document)).replace(r'\"', '"')
        for value in re.findall(r'https?://[^\s"\'<>`]+/estate/embedjs/\?domain=[^\s"\'<>`]*', text):
            parts = urlsplit(value)
            if parts.hostname not in API_HOSTS or parts.port not in (None, 443, 80):
                raise CatalogError('Этот сервер виджета MACRO пока не поддерживается')
            domain = dict(parse_qsl(parts.query)).get('domain') or urlsplit(page_url).hostname
            domain = domain.encode('idna').decode('ascii')
            if not re.fullmatch(r'[a-zA-Z0-9.-]+', domain):
                raise CatalogError('Не удалось определить домен каталога MACRO')
            endpoints.add('https://' + parts.hostname + '/estate/embedjs/?' + urlencode({'domain': domain}))
    if not endpoints:
        return None
    if len(endpoints) != 1:
        raise CatalogError('На странице несколько каталогов MACRO: укажи ссылку на один каталог')
    source = {'kind': 'macro', 'schema': 'macro', 'url': page_url,
              'embed_url': endpoints.pop(), 'category': 'flat', 'complex_id': None, 'house_id': None}
    fragment = urlsplit(page_url).fragment
    path, _, query = fragment.partition('?')
    house = re.search(r'/macrocatalog/houses/(\d+)', path)
    complex_id = re.search(r'/macrocatalog/complex/(?:plan|list|objects)/(\d+)', path)
    if house:
        source['house_id'] = int(house[1])
    if complex_id:
        source['complex_id'] = int(complex_id[1])
    for key, value in parse_qsl(query):
        if key == 'category' and value in ('flat', 'apartment'):
            source['category'] = value
        elif key == 'activity' and value == 'sell':
            pass
        elif key in ('studio', 'type') and value == 'null':
            pass
        elif key in ('presMode', 'locale'):
            pass
        else:
            raise CatalogError('Этот фильтр MACRO пока не поддерживается; укажи каталог квартир или апартаментов без дополнительных фильтров')
    if '/macrocatalog/unit/' in path:
        raise CatalogError('Укажи каталог MACRO или дом, а не отдельную квартиру')
    return source


def checked_url(value, origin, path):
    """Public session URLs must stay on the recognized widget server."""
    parts = urlsplit(value)
    if (parts.scheme != 'https' or parts.netloc != urlsplit(origin).netloc
            or parts.path != path or parts.username or parts.password):
        raise CatalogError('MACRO вернул неожиданный адрес публичного каталога')
    return value


def load(source, fetch, max_lots=3000, pause=0.4):
    embed = source['embed_url']
    parts = urlsplit(embed)
    if parts.hostname not in API_HOSTS or parts.netloc != parts.hostname:
        raise CatalogError('Неизвестный сервер MACRO')
    checked_url(embed, embed, '/estate/embedjs/')
    script = fetch(embed, limit=2 * 1024 * 1024)[0].decode('utf-8')
    match = re.search(r'\bapi_url\s*:\s*["\']([^"\']+)', script)
    if not match:
        raise CatalogError('MACRO не выдал публичную сессию для этого сайта')
    session_url = checked_url(unescape(decoded(match[1])), embed, '/estate/request/get_request_url/')
    session = json.loads(fetch(session_url + '&type=catalog&inline=true', accept='application/json')[0])
    catalog_url = checked_url(session.get('url', ''), embed, '/estate/catalog/')

    def request(action, data):
        body = json.dumps({'action': action, 'data': dict(data, cabinetMode=False),
                           'auth_token': None, 'locale': 'ru'}).encode()
        response = json.loads(fetch(catalog_url, body=body, accept='application/json',
                                    headers={'Content-Type': 'application/json'})[0])
        if not isinstance(response, dict) or response.get('error') or response.get('success') is False:
            raise CatalogError('MACRO не разрешил чтение публичного каталога')
        return response

    meta = request('get_data', {})
    houses = meta.get('houses')
    if not isinstance(houses, list):
        raise CatalogError('MACRO не вернул список домов')
    houses = {str(h['id']): h for h in houses}
    if source.get('house_id') and str(source['house_id']) not in houses:
        raise CatalogError('Указанный дом не опубликован в этом каталоге MACRO')
    complex_ids = {str(h.get('complex_id')) for h in houses.values()}
    if source.get('complex_id') and str(source['complex_id']) not in complex_ids:
        raise CatalogError('Указанный ЖК не опубликован в этом каталоге MACRO')
    records, seen, expected, page = [], set(), None, 0
    for _ in range(100):
        data = {'category': source['category'], 'activity': 'sell', 'page': page, 'filters': {}}
        for key in ('house_id', 'complex_id'):
            if source.get(key):
                data[key] = source[key]
        response = request('objects_list', data)
        part, total, last = response.get('objects'), response.get('count'), response.get('isLastPage')
        if (not isinstance(part, list) or type(total) is not int or total < 0 or type(last) is not bool):
            raise CatalogError('MACRO не сообщил количество объектов или признак последней страницы')
        if expected is not None and total != expected:
            raise CatalogError('Количество объектов MACRO изменилось во время загрузки; повтори обновление')
        expected = total
        if total > max_lots:
            raise CatalogError(f'Каталог MACRO превышает лимит {max_lots} объектов; выбери отдельный ЖК или дом')
        for row in part:
            ident = str(row.get('id') or '')
            if not ident or ident in seen:
                raise CatalogError('MACRO повторяет объекты или не сообщает их идентификатор')
            seen.add(ident)
        records.extend(part)
        if last:
            if len(records) != total:
                raise CatalogError(f'Каталог MACRO загружен не полностью: {len(records)} из {total}')
            return normalize(records, source, houses, meta.get('restorations', []))
        if not part or len(records) >= total:
            raise CatalogError('MACRO не завершил пагинацию корректно')
        # Widget afterInitObjects: first request covers two 30-object pages.
        page = page + 1 if page else 2
        time.sleep(pause)
    raise CatalogError('Каталог MACRO превышает лимит 100 страниц')


def normalize(records, source, houses, restorations):
    result = []
    finishes = {str(r['id']): r.get('name') for r in restorations}
    for row in records:
        estate = row.get('estate') or {}
        house_id = str(estate.get('house') or row.get('house_id') or '')
        house = houses.get(house_id)
        if house is None:
            raise CatalogError('MACRO вернул объект дома, которого нет в публичном каталоге')
        if source.get('house_id') and house_id != str(source['house_id']):
            raise CatalogError('MACRO вернул объект другого дома')
        complex_id = str(row.get('complex_id') or house.get('complex_id') or '')
        if source.get('complex_id') and complex_id != str(source['complex_id']):
            raise CatalogError('MACRO вернул объект другого ЖК')
        category = estate.get('category_raw') or estate.get('category')
        if (row.get('status') != 'available' or category != source['category']
                or estate.get('estate_activity') != 'sell'):
            continue
        date = row.get('inService') or {}
        due = f"{date['year']}-{date['quartal']}" if date.get('year') and date.get('quartal') else None
        # estate_studia with 2+ rooms means euro-layout, not a studio apartment.
        rooms = estate.get('estate_rooms')
        if str(rooms) == '1' and str(estate.get('estate_studia')) == '1':
            rooms = 0
        page = urlsplit(source['url'])
        url = urlunsplit(page._replace(fragment=f"/macrocatalog/unit/{row['id']}"))
        name = row.get('complex_title') or house.get('complex_name') or ''
        current_price = estate.get('estate_price')
        old_price = estate.get('priceWithoutDiscount')
        if str(old_price or '') == str(current_price or ''):
            old_price = None
        result.append({'id': str(row['id']), 'type': category,
                       'complex': re.sub(r'^ЖК\s+', '', unescape(name), flags=re.I).strip(' «»'),
                       'price': current_price, 'oldprice': old_price,
                       'area': estate.get('estate_area'), 'rooms': rooms,
                       'floor': estate.get('estate_floor'), 'floors_total': row.get('floors_in_entrance') or row.get('houseFloors'),
                       'section': estate.get('geo_house_section_title') or estate.get('geo_house_entrance'),
                       'building': unescape(row.get('public_house_name') or house.get('name') or ''),
                       'number': estate.get('geo_flatnum'),
                       'plan': ((row.get('plans') or {}).get('primary') or {}).get('plan_url'),
                       'url': url, 'finishing': finishes.get(str(estate.get('restoration_id'))), 'due': due})
    return result
