# -*- coding: utf-8 -*-
"""Справочники ЖК и корпусов площадок: скачать раз в сутки, найти нужный ЖК.

Все три файла публичные. Единый вид записи:
{'id', 'name', 'address', 'region', 'houses': [{'id', 'name', 'address'}]}.
"""
import difflib
import json
import os
import re
import time
import xml.etree.ElementTree as ET

SOURCES = {
    'yandex': 'https://realty.yandex.ru/newbuildings.tsv',
    'cian': 'https://www.cian.ru/newObjects/feed/',
    'avito': 'https://autoload.avito.ru/format/New_developments.xml',
}
MAX_SIZE = 80 * 1024 * 1024
MAX_AGE = 20 * 3600


def parse_yandex(data):
    out = {}
    for line in data.decode('utf-8', 'replace').splitlines():
        c = line.split('\t')
        if len(c) < 7 or not c[2].isdigit() or not c[6].isdigit():
            continue
        item = out.setdefault(c[2], {'id': c[2], 'name': c[1], 'address': c[5], 'region': c[0], 'houses': []})
        item['houses'].append({'id': c[6], 'name': f'{c[3]}, сдача {c[4]}', 'address': c[5]})
    return list(out.values())


def parse_cian(data):
    out = []
    for o in ET.fromstring(data).findall('newobject'):
        houses = [{'id': h.get('Id') or h.get('id') or '', 'name': h.findtext('name') or '',
                   'address': h.findtext('address') or ''} for h in o.iter('house')]
        out.append({'id': o.get('id'), 'name': o.findtext('name') or '', 'address': o.findtext('address') or '',
                    'region': o.findtext('region') or '', 'houses': [h for h in houses if h['id']]})
    return out


def parse_avito(data):
    out = []
    for region in ET.fromstring(data).iter('Region'):
        for city in region.iter('City'):
            for o in city.iter('Object'):
                out.append({'id': o.get('id'), 'name': o.get('name') or '', 'developer': o.get('developer') or '',
                            'address': f'{city.get("name")}, {o.get("address") or ""}',
                            'region': region.get('name') or '',
                            'houses': [{'id': h.get('id'), 'name': h.get('name') or '',
                                        'address': h.get('address') or ''} for h in o.iter('Housing')]})
    return out


PARSERS = {'yandex': parse_yandex, 'cian': parse_cian, 'avito': parse_avito}


def path_of(data_dir, platform):
    return os.path.join(data_dir, 'dirs', platform + '.json')


def update(data_dir, fetch, log, force=False):
    """Старую копию не трогаем, если площадка не ответила: справочник меняется медленно."""
    os.makedirs(os.path.join(data_dir, 'dirs'), exist_ok=True)
    for platform, url in SOURCES.items():
        path = path_of(data_dir, platform)
        if not force and os.path.exists(path) and time.time() - os.path.getmtime(path) < MAX_AGE:
            continue
        try:
            items = PARSERS[platform](fetch(url, limit=MAX_SIZE, timeout=90, tries=2)[0])
            if len(items) < 1000:
                raise ValueError(f'мало записей: {len(items)}')
            with open(path + '.tmp', 'w', encoding='utf-8') as fh:
                json.dump(items, fh, ensure_ascii=False)
            os.replace(path + '.tmp', path)
            log(f'справочник {platform}: {len(items)}')
        except Exception as exc:
            log(f'справочник {platform} не обновлён: {type(exc).__name__}: {exc}')


def norm(text):
    text = (text or '').lower().replace('ё', 'е')
    text = re.sub(r'жилой комплекс|\bжк\b|\bклубный дом\b|\bдом\b', ' ', text)
    return ' '.join(re.sub(r'[^0-9a-zа-я]+', ' ', text).split())


def words_inside(short, long):
    """Целыми словами: иначе «Дом А» (после очистки «а») совпадёт с любым названием."""
    parts = short.split()
    return len(short) >= 3 and set(parts) <= set(long.split())


def score(want, item, city):
    name = norm(item['name'])
    if not name:
        return 0
    if name == want:
        s = 3
    elif words_inside(want, name) or words_inside(name, want):
        s = 2
    elif difflib.SequenceMatcher(None, want, name).ratio() > 0.8:
        s = 1
    else:
        return 0
    if city and city in f'{item["address"]} {item["region"]}'.lower().replace('ё', 'е'):
        s += 2
    return s


def tokens(text):
    return set(re.findall(r'\d+(?:[.,]\d+)?[а-яa-z]?', (text or '').lower().replace(',', '.')))


ROMAN = {'1': 'I', '2': 'II', '3': 'III', '4': 'IV'}


def by_due(due, houses):
    """В справочнике Яндекса нет номеров корпусов, зато есть срок сдачи очереди."""
    m = re.search(r'([1-4])\s*кв\D*(20\d\d)', due or '')
    if not m:
        return None
    want = f'{ROMAN[m.group(1)]} кв. {m.group(2)}'
    return next((h['id'] for h in houses if want in h['name']), None)


def guess_house(key, due, houses):
    want = tokens(key)
    hits = [h for h in houses if want & tokens(h['name'])] if want else []
    if len(hits) == 1:
        return hits[0]['id']
    return by_due(due, houses) or (hits[0]['id'] if hits else None) or (houses[0]['id'] if houses else None)


def auto_houses(item, keys):
    auto = {k: guess_house(k, due, item['houses']) for k, due in keys.items()}
    return {k: v for k, v in auto.items() if v}


def place(address):
    """«Россия, Москва, Примерная улица, 1» → город и улица с домом."""
    parts = [x.strip() for x in (address or '').split(',') if x.strip()]
    if parts and parts[0] == 'Россия':
        parts = parts[1:]
    return (re.sub(r'^г\.\s*', '', parts[0]), ', '.join(parts[1:])) if parts else ('', '')


def city_hits(item, text):
    city = place(item['address'])[0].lower().replace('ё', 'е')
    return text.count(city) if len(city) > 2 else 0


def item_fill(item, platform):
    """Что подставить в поля после выбора ЖК. Адрес и срок точнее всего у Яндекса."""
    house = item['houses'][0] if item['houses'] else {}
    city, address = place(item['address'] if platform == 'avito' else house.get('address') or item['address'])
    out = {'city': city, 'address': address, 'org': item.get('developer') or ''}
    m = re.search(r'сдача (IV|III|II|I) кв\. (20\d\d)', ' '.join(h['name'] for h in item['houses'][-1:]))
    if m:
        out['due'] = f"{ {'I': 1, 'II': 2, 'III': 3, 'IV': 4}[m.group(1)] } кв. {m.group(2)}"
    return out


def search(data_dir, name, city, keys, page_text='', limit=6):
    want, city = norm(name), (city or '').strip().lower().replace('ё', 'е')
    text = page_text.lower().replace('ё', 'е')
    result, fill = {}, {}
    for platform in SOURCES:
        path = path_of(data_dir, platform)
        if not os.path.exists(path):
            result[platform] = {'error': 'Справочник площадки пока не скачан', 'items': [], 'chosen': None}
            continue
        with open(path, encoding='utf-8') as fh:
            items = json.load(fh)
        ranked = sorted(((score(want, i, city), i) for i in items), key=lambda p: -p[0])
        found = [dict(i, score=s) for s, i in ranked[:limit * 3] if s]
        # Тёзки: выше тот, чей город упомянут на сайте застройщика
        found.sort(key=lambda i: (-i['score'], -city_hits(i, text)))
        found = found[:limit]
        for item in found:
            item['auto'] = auto_houses(item, keys)
            item['default_house'] = next(iter(item['auto'].values()), '')
        chosen = None
        if found:
            top = found[0]
            rival = found[1] if len(found) > 1 else None
            same = rival and rival['score'] == top['score'] and city_hits(rival, text) == city_hits(top, text)
            chosen = None if same else top['id']
        for item in found:
            item['fill'] = item_fill(item, platform)
        if chosen:
            for k, v in found[0]['fill'].items():
                weak = k == 'address' and not re.search(r'\d', fill.get(k, ''))   # название ЖК вместо адреса не годится
                if v and (platform == 'yandex' or k not in fill or weak):
                    fill[k] = v
        for item in found:
            item.pop('houses', None)
        result[platform] = {'items': found, 'chosen': chosen}
    result['fill'] = fill
    return result


def houses_of(data_dir, platform, complex_id, keys):
    path = path_of(data_dir, platform)
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as fh:
        item = next((i for i in json.load(fh) if str(i['id']) == complex_id), None)
    if not item:
        return {}
    auto = auto_houses(item, keys)
    return {'houses': auto, 'default_house': next(iter(auto.values()), '')}
