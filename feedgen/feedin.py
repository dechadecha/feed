# -*- coding: utf-8 -*-
"""Материнский фид застройщика -> записи для генератора.

Понимает YRL (Яндекс Недвижимость и Директ), Циан, Авито, YML и CSV/TSV из Excel.
Каждый формат приводится к одним полям: id, url, price, oldprice, area, rooms, floor,
floors_total, building, section, number, plan, finishing, due, type, complex.
Поля называются как в engine.FIELDS, поэтому схему полей угадывать не нужно.
"""
import csv
import io
import re
try:                       # чужой XML: без внешних сущностей и «бомб»
    import defusedxml.ElementTree as ET
except ImportError:
    import xml.etree.ElementTree as ET

KEYS = ('id', 'url', 'price', 'oldprice', 'area', 'rooms', 'floor', 'floors_total', 'building', 'section',
        'number', 'plan', 'finishing', 'due', 'type', 'complex')
FORMATS = {'yrl': 'YRL (Яндекс)', 'cian': 'Циан', 'avito': 'Авито', 'yml': 'YML', 'csv': 'CSV/Excel',
           'xml': 'XML из CRM'}
# форматы, где поля уже приведены к нашим; у выгрузок CRM поля свои — их сопоставляет engine
KNOWN = {'yrl', 'cian', 'avito', 'yml', 'csv'}


def looks_like_feed(data):
    head = data[:3000].lstrip(b'\xef\xbb\xbf \r\n\t').lower()
    return head.startswith(b'<?xml') or any(t in head for t in (b'<realty-feed', b'<yml_catalog', b'<ads', b'<feed'))


def strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and '}' in el.tag:
            el.tag = el.tag.split('}', 1)[1]
        for k in list(el.attrib):
            if '}' in k:
                el.attrib[k.split('}', 1)[1]] = el.attrib.pop(k)
    return root


def txt(el, path):
    x = el.find(path) if el is not None else None
    return (x.text or '').strip() if x is not None and x.text else ''


def clean(rec):
    return {k: v for k, v in rec.items() if v not in (None, '')}


# ─── YRL ─────────────────────────────────────────────────────────────────────

def yrl(root):
    out = []
    for o in root.iter('offer'):
        cat = txt(o, 'category').lower()
        kind = ('апартаменты' if txt(o, 'apartments') in ('1', 'true', 'да') else
                'машиноместо' if cat in ('гараж', 'garage', 'машиноместо') else
                'коммерция' if cat in ('коммерческая', 'commercial') else 'квартира')
        studio = txt(o, 'studio') in ('1', 'true', 'да')
        images = o.findall('image')
        plan = next((i.text for i in images if (i.get('tag') or '').lower() == 'plan' and i.text), None) \
            or next((i.text for i in images if i.text), None)
        q, year = txt(o, 'ready-quarter'), txt(o, 'built-year')
        discount = txt(o, 'discount/final-price')
        price = discount or txt(o, 'price/value')
        out.append(clean({
            'id': o.get('internal-id'), 'url': txt(o, 'url'), 'price': price,
            'oldprice': txt(o, 'price/value') if discount else '',
            'area': txt(o, 'area/value'), 'rooms': 0 if studio else txt(o, 'rooms'),
            'floor': txt(o, 'floor'), 'floors_total': txt(o, 'floors-total'),
            'building': txt(o, 'building-section') or txt(o, 'building-phase'),
            'section': txt(o, 'building-section'), 'number': txt(o, 'location/apartment'),
            'plan': plan, 'finishing': txt(o, 'renovation'),
            'due': f'{q} кв. {year}' if q and year else year, 'type': kind,
            'complex': txt(o, 'building-name')}))
    return out


# ─── Циан ────────────────────────────────────────────────────────────────────

CIAN_DECOR = {'fine': 'чистовая', 'rough': 'предчистовая', 'without': 'без отделки', 'whiteBox': 'предчистовая'}
CIAN_Q = {'first': '1', 'second': '2', 'third': '3', 'fourth': '4'}


def cian(root):
    out = []
    for o in root.iter('object'):
        cat = txt(o, 'Category')
        kind = ('машиноместо' if cat.startswith('garage') else
                'коммерция' if re.match(r'(office|freeAppointment|shopping|building|industry|warehouse|business)', cat) else
                'апартаменты' if txt(o, 'IsApartments') == 'true' else 'квартира')
        rooms = txt(o, 'FlatRoomsCount')
        plan = txt(o, 'LayoutPhoto/FullUrl') or next((p.text for p in o.iter('FullUrl') if p.text), '')
        q, year = CIAN_Q.get(txt(o, 'Building/Deadline/Quarter'), ''), txt(o, 'Building/Deadline/Year')
        out.append(clean({
            'id': txt(o, 'ExternalId'), 'url': '', 'price': txt(o, 'BargainTerms/Price'),
            'area': txt(o, 'TotalArea'), 'rooms': 0 if rooms == '9' else rooms,
            'floor': txt(o, 'FloorNumber'), 'floors_total': txt(o, 'Building/FloorsCount'),
            'building': txt(o, 'JKSchema/House/Name'), 'section': txt(o, 'JKSchema/House/Flat/SectionNumber'),
            'number': txt(o, 'JKSchema/House/Flat/FlatNumber'), 'plan': plan,
            'finishing': CIAN_DECOR.get(txt(o, 'Decoration'), txt(o, 'Decoration')),
            'due': f'{q} кв. {year}' if q and year else year, 'type': kind,
            'complex': txt(o, 'JKSchema/Name')}))
    return out


# ─── Авито ───────────────────────────────────────────────────────────────────

def avito(root):
    out = []
    for o in root.iter('Ad'):
        cat = txt(o, 'Category').lower()
        status = txt(o, 'Status').lower()
        kind = ('машиноместо' if 'гараж' in cat or 'машином' in cat else
                'коммерция' if 'коммерч' in cat else 'апартаменты' if 'апарт' in status else 'квартира')
        img = o.find('Images/Image')
        rooms = txt(o, 'Rooms')
        out.append(clean({
            'id': txt(o, 'Id'), 'url': '', 'price': txt(o, 'Price'), 'oldprice': txt(o, 'BasePriceND'),
            'area': txt(o, 'Square'), 'rooms': 0 if 'студ' in rooms.lower() else rooms,
            'floor': txt(o, 'Floor'), 'floors_total': txt(o, 'Floors'),
            'building': txt(o, 'NewDevelopmentId'), 'plan': img.get('url') if img is not None else '',
            'finishing': txt(o, 'Decoration'), 'type': kind, 'complex': ''}))
    return out


# ─── YML ─────────────────────────────────────────────────────────────────────

PARAM = {'комнат': 'rooms', 'площад': 'area', 'этажей': 'floors_total', 'этаж': 'floor', 'корпус': 'building',
         'секци': 'section', 'номер': 'number', 'отделк': 'finishing', 'срок': 'due', 'сдач': 'due', 'жк': 'complex',
         'тип': 'type'}


def yml(root):
    cats = {c.get('id'): (c.text or '') for c in root.iter('category')}
    out = []
    for o in root.iter('offer'):
        rec = {'id': o.get('id'), 'url': txt(o, 'url'), 'price': txt(o, 'price'), 'oldprice': txt(o, 'oldprice'),
               'plan': txt(o, 'picture'), 'type': cats.get(txt(o, 'categoryId'), '') + ' ' + txt(o, 'name')}
        for p in o.findall('param'):
            name = (p.get('name') or '').lower()
            key = next((v for k, v in PARAM.items() if k in name), None)
            if key and p.text and not rec.get(key):
                rec[key] = p.text.strip()
        out.append(clean(rec))
    return out


# ─── CSV ─────────────────────────────────────────────────────────────────────

COLS = {'id': r'^(id|ид|артикул|код)$', 'url': r'ссылк|url|link', 'price': r'^цена|price',
        'oldprice': r'стар|old|без скидки', 'area': r'площад|area|square', 'rooms': r'комнат|rooms',
        'floor': r'^этаж$|^floor$', 'floors_total': r'этажност|этажей|floors', 'building': r'корпус|building|дом',
        'section': r'секци|section', 'number': r'номер|number', 'plan': r'планир|plan|картин|image|photo',
        'finishing': r'отделк|finish', 'due': r'срок|сдач|due', 'type': r'^тип|type|категор', 'complex': r'жк|complex|проект'}


def table(data):
    text = data.decode('utf-8-sig', 'replace')
    dialect = csv.Sniffer().sniff(text[:5000], delimiters=';,\t')
    rows = list(csv.DictReader(io.StringIO(text), dialect=dialect))
    if not rows:
        return []
    head = list(rows[0])
    names = {}
    for key, rx in COLS.items():
        col = next((h for h in head if h and re.search(rx, h.strip(), re.I) and h not in names.values()), None)
        if col:
            names[key] = col
    return [clean({k: (r.get(c) or '').strip() for k, c in names.items()}) for r in rows]


# ─── Любой другой XML: выгрузки CRM (MacroCRM, Profitbase, 1С…) ──────────────

PRICE_TAG = re.compile(r'price|cost|цена|стоим', re.I)
AREA_TAG = re.compile(r'area|square|площ', re.I)


def leaves(el, prefix=''):
    """Простые поля элемента: тег -> текст. Повторы (фото) — первое значение; вложенные — через точку."""
    out = {}
    for k, v in el.attrib.items():
        out.setdefault(prefix + '@' + k, v)
    for c in el:
        if not isinstance(c.tag, str):
            continue
        if len(c):
            for k, v in leaves(c, prefix + c.tag + '.').items():
                out.setdefault(k, v)
        elif (c.text or '').strip():
            out.setdefault(prefix + c.tag, c.text.strip())
    return out


def generic(root):
    """Ищем повторяющийся элемент с ценой и площадью — это лот. К нему добавляем простые поля
    элементов, в которые он вложен (корпус, секция, ЖК)."""
    parent = {c: p for p in root.iter() for c in p}
    counts = {}
    for el in root.iter():
        if isinstance(el.tag, str) and len(el) >= 4:
            counts[el.tag] = counts.get(el.tag, 0) + 1
    best = None
    for tag, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n < 3:
            break
        sample = next(root.iter(tag))
        kids = [c.tag for c in sample if isinstance(c.tag, str)]
        if any(PRICE_TAG.search(k) for k in kids) and any(AREA_TAG.search(k) for k in kids):
            best = tag
            break
    if not best:
        return []
    out = []
    for el in root.iter(best):
        rec = leaves(el)
        up, level = parent.get(el), 0
        while up is not None and level < 4:
            for c in up:
                if isinstance(c.tag, str) and not len(c) and (c.text or '').strip():
                    rec.setdefault(f'{up.tag}.{c.tag}', c.text.strip())
            up, level = parent.get(up), level + 1
        out.append(rec)
    return out


def parse(data):
    """(формат, записи) или None, если это не фид."""
    if looks_like_feed(data):
        root = strip_ns(ET.fromstring(data))
        tag = root.tag.lower()
        if tag == 'realty-feed':
            return 'yrl', yrl(root)
        if tag == 'yml_catalog':
            return 'yml', yml(root)
        if tag == 'ads':
            return 'avito', avito(root)
        if tag == 'feed' and root.find('object') is not None:
            return 'cian', cian(root)
        recs = generic(root)
        return ('xml', recs) if recs else None
    head = data[:2000].decode('utf-8-sig', 'ignore')
    if '\n' in head and re.search(r'(цена|price).*(площад|area)|(площад|area).*(цена|price)', head.split('\n')[0], re.I):
        return 'csv', table(data)
    return None
