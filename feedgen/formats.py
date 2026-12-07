# -*- coding: utf-8 -*-
"""Форматы фидов для площадок. Лоты собирает engine.py, здесь только запись.

Требования взяты из справок площадок (ноябрь 2026):
Директ YRL: yandex.ru/support/direct/ru/feeds/requirements-other-categories.md
Директ «Недвижимость»: yandex.com/support/direct/ru/realty-ads/feeds-requirements.md
Яндекс Недвижимость: yandex.ru/support/realty/ru/feed/requirements-sale-new.md
Циан: cian.ru/xml_import/doc, Авито: avito.ru/autoload/documentation/templates/67066
"""
import csv
import io
import re
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

MSK = timezone(timedelta(hours=3))

FILES = {
    'yml': ('feed.xml', 'Директ: YML'),
    'direct_yrl': ('direct-yrl.xml', 'Директ: YRL'),
    'direct_realty': ('direct-realty.xml', 'Директ: кампании «Недвижимость», объекты'),
    'realty': ('realty.xml', 'Яндекс Недвижимость'),
    'cian': ('cian.xml', 'Циан'),
    'avito': ('avito.xml', 'Авито'),
}
CAMPAIGN_FILE = ('direct-campaign.xml', 'Директ: кампании «Недвижимость», ставки')

# Поля настроек, без которых площадка не примет фид
NEED = {
    'direct_yrl': {'city': 'город', 'org': 'название продавца'},
    'direct_realty': {'address': 'адрес', 'phone': 'телефон', 'cost_per_call': 'ставка за звонок'},
    'realty': {'city': 'город', 'address': 'адрес', 'phone': 'телефон'},
    'cian': {'address': 'адрес', 'phone': 'телефон', 'inn': 'ИНН застройщика'},
    'avito': {'phone': 'телефон'},
}
IDS = {'direct_realty': 'yandex', 'realty': 'yandex', 'cian': 'cian', 'avito': 'avito'}

# Типы лотов. Квартиры и апартаменты принимают все площадки; остальное — только где формат описан
# в справке: Яндекс Недвижимость (гаражи и коммерция), Директ YRL (гаражи), YML — всё.
# Циан: машиноместа (garageSale) и ПСН (freeAppointmentObjectSale); кладовых в его справке нет.
# Авито для машиномест и коммерции — пока только жильё: справку с нашего IP не открыть.
KINDS = {'flat': 'Квартиры', 'apartment': 'Апартаменты', 'parking': 'Машиноместа', 'storage': 'Кладовые',
         'commercial': 'Коммерция'}
SUPPORTS = {'yml': set(KINDS), 'direct_yrl': {'flat', 'apartment', 'parking'}, 'direct_realty': {'flat'},
            'realty': {'flat', 'apartment', 'parking', 'commercial'},
            'cian': {'flat', 'apartment', 'parking', 'commercial'},
            'avito': {'flat', 'apartment'}}

DEFAULTS = {'seller': 'застройщик', 'deal_status': 'продажа от застройщика', 'sale_type': 'fz214',
            'house_type': 'Монолитный', 'decoration': 'Чистовая', 'rights': 'Застройщик',
            'state': 'unfinished'}

# В открытых JSON-каталогах иногда встречаются внутренние значения вроде
# masterWardrobeBathroom или floor_plan. Это имена полей для разработчиков, а не
# текст для покупателя. Не даём им попасть ни в один из выходных форматов.
TECHNICAL_VALUE = re.compile(
    r'(?<![A-Za-z0-9])(?:[a-z][a-z0-9]{2,}(?:[A-Z][A-Za-z0-9]*)+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![A-Za-z0-9])')
PUBLIC_FIELDS = ('floor', 'floors_total', 'section', 'building', 'number', 'finishing', 'due', 'type')


def public_text(value):
    """Убирает из человекочитаемого значения необработанные ключи API."""
    text = TECHNICAL_VALUE.sub(' ', str(value or ''))
    text = re.sub(r'\s+', ' ', text)
    return text.strip(' ,;.:-')


def public_lot(lot):
    """Копия лота с очищенными полями, которые выводятся человеку."""
    clean = dict(lot)
    for key in PUBLIC_FIELDS:
        if key in clean and isinstance(clean[key], str):
            clean[key] = public_text(clean[key]) or None
    return clean


def kind(lot):
    k = lot.get('kind') or 'flat'
    if k == 'parking':
        return 'Машиноместо'
    if k == 'storage':
        return 'Кладовая'
    if k == 'commercial':
        return 'Коммерческое помещение'
    word = 'апартаменты' if k == 'apartment' else 'квартира'
    r = lot['rooms']
    if r is None:
        return word.capitalize()
    if r == 0:
        return 'Студия' if k == 'flat' else 'Апартаменты-студия'
    return f'{r}-комнатная {word}' if k == 'flat' else f'{r}-комнатные апартаменты'


def title(lot, name):
    return f'{kind(lot)} {lot["area"]} м² в ЖК «{name}»'


def description(lot, name):
    bits = [title(lot, name)]
    for tpl, key in (('{} этаж', 'floor'), ('Корпус {}', 'building'), ('Секция {}', 'section'),
                     ('Отделка: {}', 'finishing'), ('Сдача: {}', 'due')):
        if lot.get(key):
            bits.append(tpl.format(lot[key]))
    return '. '.join(bits) + '.'


def phone10(value):
    d = re.sub(r'\D', '', value or '')
    if len(d) == 11 and d[0] in '78':
        d = d[1:]
    return d if len(d) == 10 else ''


def house_key(lot):
    return lot.get('building') or ''


def house_id(spec, platform, lot):
    ids = (spec.get('ids') or {}).get(platform) or {}
    houses = ids.get('houses') or {}
    return houses.get(house_key(lot)) or ids.get('default_house') or ''


def complex_id(spec, platform):
    return ((spec.get('ids') or {}).get(platform) or {}).get('complex') or ''


def due_parts(lot, params):
    text = f'{lot.get("due") or ""} {params.get("due") or ""}'
    year = re.search(r'20\d\d', text)
    quarter = re.search(r'\b([1-4])\s*(?:кв|q)', text, re.I)
    roman = re.search(r'\b(IV|III|II|I)\s*кв', text)
    q = quarter.group(1) if quarter else {'I': '1', 'II': '2', 'III': '3', 'IV': '4'}.get(roman.group(1)) if roman else None
    return q, year.group(0) if year else None


def decoration(lot, params):
    """Единое значение Авито: Без отделки / Предчистовая / Чистовая."""
    text = (lot.get('finishing') or '').lower()
    if re.search(r'предчист|white|вайт', text):
        return 'Предчистовая'
    if re.search(r'без отдел|чернов|нет', text):
        return 'Без отделки'
    if re.search(r'чистов|с отдел|да', text):
        return 'Чистовая'
    return params.get('decoration') or DEFAULTS['decoration']


def tag(name, value):
    return f'<{name}>{escape(str(value))}</{name}>'


def int_of(value):
    m = re.search(r'-?\d+', str(value or ''))
    return int(m.group(0)) if m else None


def floors_of(lot, params):
    """Этажность: с сайта, из настроек, иначе верхний этаж среди лотов корпуса (оценка снизу)."""
    return int_of(lot.get('floors_total')) or int_of(params.get('floors')) or lot.get('floors_est')


def state_of(quarter, year, default):
    """Яндекс требует «сдан», если срок сдачи уже прошёл, иначе фид получит ошибку."""
    if year and default == 'unfinished':
        now = datetime.now(MSK)
        if (int(year), int(quarter or 4)) < (now.year, (now.month - 1) // 3 + 1):
            return 'hand-over'
    return default


# ─── Семейство YRL ───────────────────────────────────────────────────────────

def yrl_offer(spec, lot, pic, mode):
    p, name = spec['params'], spec['name']
    now = datetime.now(MSK)
    meta = mode == 'direct_realty'
    q, year = due_parts(lot, p)
    k = lot.get('kind') or 'flat'
    living = k in ('flat', 'apartment')
    r = [tag('type', 'продажа')]
    if not meta and living:
        r.append(tag('property-type', 'жилая'))
    r.append(tag('category', 'квартира' if living else 'гараж' if k == 'parking' else 'коммерческая'))
    if k == 'parking':
        r.append(tag('garage-type', 'машиноместо'))
    if k == 'commercial':
        r.append(tag('commercial-type', p.get('commercial_type') or 'free purpose'))
    r.append(tag('url', lot['url']))
    if mode == 'realty':
        r.append(tag('creation-date', f'{spec.get("created", f"{now:%Y-%m-%d %H:%M}").replace(" ", "T")}:00+03:00'))
        r.append(tag('deal-status', p['deal_status']))
    if meta:
        r.append(tag('deal-status', p['deal_status']))
    loc = []
    if not meta:
        loc += [tag('country', 'Россия'), tag('locality-name', p['city'])]
    if p.get('address'):
        loc.append(tag('address', p['address']))
    if meta and lot.get('number'):
        loc.append(tag('apartment', lot['number']))
    r.append('<location>' + ''.join(loc) + '</location>')
    agent = []
    if p.get('phone'):
        agent.append(tag('phone', '+7' + phone10(p['phone'])))
    if p.get('org'):
        agent.append(tag('organization' if not meta else 'name', p['org']))
    agent.append(tag('category', p['seller']))
    if p.get('email') and mode == 'realty':
        agent.append(tag('email', p['email']))
    r.append('<sales-agent>' + ''.join(agent) + '</sales-agent>')
    # Яндекс Недвижимость: value — старая цена, цена со скидкой уходит в discount
    use_discount = mode == 'realty' and lot.get('oldprice')
    value = lot['oldprice'] if use_discount else lot['price']
    r.append(f'<price><value>{int(value)}</value><currency>RUB</currency></price>')
    if use_discount:
        end = now + timedelta(days=30)
        r.append(f'<discount><final-price>{int(lot["price"])}</final-price>'
                 f'<end-date>{end:%Y-%m-%dT%H:%M}</end-date></discount>')
    r.append(f'<area><value>{lot["area"]}</value><unit>кв. м</unit></area>')
    if k == 'apartment':
        r.append(tag('apartments', '1'))
    if lot['rooms'] == 0:
        r.append(tag('studio', '1'))
    elif lot['rooms']:
        r.append(tag('rooms', lot['rooms']))
    if k == 'parking':
        r.append(tag('parking-type', 'подземная'))
        r.append(tag('new-parking', '1'))
    if k == 'commercial' and floors_of(lot, p):
        r.append(tag('floors-total', floors_of(lot, p)))
    if int_of(lot.get('floor')) is not None:
        r.append(tag('floor', int_of(lot['floor'])))
    if int_of(lot.get('floors_total')) is not None and k != 'commercial':
        r.append(tag('floors-total', int_of(lot['floors_total'])))
    if pic:
        r.append(f'<image tag="plan">{escape(pic)}</image>')
    r.append(tag('description', description(lot, name)))
    if not meta and living:
        r.append(tag('new-flat', '1'))
    if not meta:
        r.append(tag('building-name', name))
    if not meta and living:
        if year:
            r.append(tag('built-year', year))
        if q:
            r.append(tag('ready-quarter', q))
    if mode == 'realty' and living:
        r.append(tag('building-state', state_of(q, year, p['state'])))
    if mode != 'direct_yrl' and living:
        r.append(tag('yandex-building-id', complex_id(spec, 'yandex')))
        r.append(tag('yandex-house-id', house_id(spec, 'yandex', lot)))
    body = '\n    '.join(r)
    return f'  <offer internal-id="{lot["id"]}">\n    {body}\n  </offer>'


def yrl_feed(spec, lots, pics, mode):
    ns = 'metarealty/2024-12' if mode == 'direct_realty' else 'realty/2010-06'
    stamp = datetime.now(MSK).strftime('%Y-%m-%dT%H:%M:%S+03:00')
    offers = '\n'.join(yrl_offer(spec, l, pics.get(l['id']), mode) for l in lots)
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<realty-feed xmlns="http://webmaster.yandex.ru/schemas/feed/{ns}">\n'
            f'  <generation-date>{stamp}</generation-date>\n{offers}\n</realty-feed>\n')


def campaign_feed(spec):
    p = spec['params']
    stamp = datetime.now(MSK).strftime('%Y-%m-%dT%H:%M:%S+03:00')
    kopecks = int(round(float(str(p['cost_per_call']).replace(',', '.')) * 100))
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<campaign-feed xmlns="http://webmaster.yandex.ru/schemas/feed/metarealty/campaigns/2024-12">\n'
            f'  <generation-date>{stamp}</generation-date>\n'
            f'  <campaign>\n    {tag("newbuilding-id", complex_id(spec, "yandex"))}\n'
            f'    <cost-per-call>{kopecks}</cost-per-call>\n'
            f'    {tag("phone", "+7" + phone10(p["phone"]))}\n  </campaign>\n</campaign-feed>\n')


# ─── Циан ────────────────────────────────────────────────────────────────────

def cian_rooms(lot):
    r = lot['rooms']
    return 9 if r == 0 else min(r, 6) if r else 1


CIAN_DECOR = {'Чистовая': 'fine', 'Предчистовая': 'rough', 'Без отделки': 'without'}


def cian_object(spec, lot, pic):
    """Порядок тегов задан схемой Циана (xs:sequence), менять его нельзя."""
    p, name = spec['params'], spec['name']
    q, year = due_parts(lot, p)
    text = description(lot, name).replace('&', ' и ').replace('№', '')[:3000]
    r = [tag('Category', 'newBuildingFlatSale'), tag('ExternalId', lot['id']), tag('Description', text),
         tag('Address', ', '.join(x for x in (p.get('city'), p['address']) if x)),
         tag('FlatRoomsCount', cian_rooms(lot)),
         f'<Phones><PhoneSchema><CountryCode>+7</CountryCode>{tag("Number", phone10(p["phone"]))}</PhoneSchema></Phones>',
         tag('IsApartments', 'true' if lot.get('kind') == 'apartment' else 'false'), tag('TotalArea', lot['area']), tag('FloorNumber', int_of(lot['floor']))]
    flat = ''
    if int_of(lot.get('number')) is not None:
        flat += tag('FlatNumber', int_of(lot['number']))
    if lot.get('section'):
        flat += tag('SectionNumber', lot['section'])
    house = tag('Id', house_id(spec, 'cian', lot)) + (f'<Flat>{flat}</Flat>' if flat else '')
    r.append(f'<JKSchema>{tag("Id", complex_id(spec, "cian"))}{tag("Name", name)}<House>{house}</House></JKSchema>')
    if pic:
        r.append(f'<LayoutPhoto><FullUrl>{escape(pic)}</FullUrl><IsDefault>true</IsDefault></LayoutPhoto>')
    r.append(tag('Decoration', CIAN_DECOR.get(decoration(lot, p), 'fine')))
    deadline = ''
    if q and year:
        deadline = ('<Deadline>' + tag('Quarter', {'1': 'first', '2': 'second', '3': 'third', '4': 'fourth'}[q])
                    + tag('Year', year) + '</Deadline>')
    r.append(f'<Building>{tag("FloorsCount", floors_of(lot, p))}{deadline}</Building>')
    r.append(f'<CplModeration><PersonType>legal</PersonType>{tag("Inn", p["inn"])}</CplModeration>')
    r.append(f'<BargainTerms>{tag("Price", int(lot["price"]))}<Currency>rur</Currency>{tag("SaleType", p["sale_type"])}</BargainTerms>')
    return '  <object>\n    ' + '\n    '.join(r) + '\n  </object>'


def cian_other(spec, lot, pic):
    """Машиноместо (garageSale) и помещение свободного назначения (freeAppointmentObjectSale).
    Кладовых у Циана нет — их сюда не пускает SUPPORTS."""
    p, name = spec['params'], spec['name']
    k = lot.get('kind')
    text = description(lot, name).replace('&', ' и ').replace('№', '')[:3000]
    if len(text) < 15:
        text = (text + f' ЖК «{name}».')[:3000]
    phones = f'<Phones><PhoneSchema><CountryCode>+7</CountryCode>{tag("Number", phone10(p["phone"]))}</PhoneSchema></Phones>'
    address = tag('Address', ', '.join(x for x in (p.get('city'), p['address']) if x))
    photo = f'<LayoutPhoto><FullUrl>{escape(pic)}</FullUrl><IsDefault>true</IsDefault></LayoutPhoto>' if pic else ''
    price = (f'<BargainTerms>{tag("Price", int(lot["price"]))}<Currency>rur</Currency>'
             f'<ContractType>sale</ContractType></BargainTerms>')
    if k == 'parking':
        r = [tag('Category', 'garageSale'), tag('ExternalId', lot['id']), tag('Description', text), address, phones,
             '<Garage><Type>parkingPlace</Type><Status>ownership</Status></Garage>', tag('TotalArea', lot['area']),
             photo, f'<Building>{tag("Name", name)}<Parking><Type>underground</Type></Parking></Building>', price]
    else:
        floor = int_of(lot.get('floor'))
        r = [tag('Category', 'freeAppointmentObjectSale'), tag('ExternalId', lot['id']), tag('Description', text),
             address, phones, tag('TotalArea', lot['area']),
             tag('FloorNumber', floor) if floor is not None else '', photo,
             f'<Building>{tag("Name", name)}{tag("FloorsCount", floors_of(lot, p)) if floors_of(lot, p) else ""}'
             f'{tag("Developer", p["org"]) if p.get("org") else ""}</Building>', price]
    return '  <object>\n    ' + '\n    '.join(x for x in r if x) + '\n  </object>'


def cian_feed(spec, lots, pics):
    body = '\n'.join((cian_object if (l.get('kind') or 'flat') in ('flat', 'apartment') else cian_other)(
        spec, l, pics.get(l['id'])) for l in lots)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<feed>\n  <feed_version>2</feed_version>\n{body}\n</feed>\n'


# ─── Авито ───────────────────────────────────────────────────────────────────

def cdata(text):
    return '<![CDATA[' + text.replace(']]>', '') + ']]>'


def avito_ad(spec, lot, pic):
    p, name = spec['params'], spec['name']
    r = lot['rooms']
    rooms = 'Студия' if r == 0 else ('10 и более' if r and r >= 10 else r or 1)
    obj = house_id(spec, 'avito', lot) or complex_id(spec, 'avito')
    rows = [tag('Id', lot['id']), tag('Category', 'Квартиры'), tag('OperationType', 'Продам'),
            f'<Description>{cdata(description(lot, name)[:7500])}</Description>',
            tag('Price', int(lot['price'])), tag('MarketType', 'Новостройка'),
            tag('HouseType', p['house_type']), tag('Floor', int_of(lot['floor'])),
            tag('Floors', floors_of(lot, p)), tag('Rooms', rooms),
            tag('Square', lot['area']), tag('Status', 'Апартаменты' if lot.get('kind') == 'apartment' else 'Квартира'), tag('NewDevelopmentId', obj),
            tag('PropertyRights', p['rights']), tag('Decoration', decoration(lot, p)),
            tag('ContactPhone', '+7' + phone10(p['phone']))]
    if p.get('org'):
        rows.append(tag('ManagerName', p['org']))
    if lot.get('oldprice'):
        rows.append(tag('BasePriceND', int(lot['oldprice'])))
    if pic:
        rows.append(f'<Images><Image url="{escape(pic, {chr(34): "&quot;"})}"/></Images>')
    return '  <Ad>\n    ' + '\n    '.join(rows) + '\n  </Ad>'


def avito_feed(spec, lots, pics):
    body = '\n'.join(avito_ad(spec, l, pics.get(l['id'])) for l in lots)
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<Ads formatVersion="3" target="Avito.ru">\n{body}\n</Ads>\n'


# ─── CSV ─────────────────────────────────────────────────────────────────────

def csv_bytes(spec, lots, pics):
    """UTF-8 с BOM и точка с запятой: Excel на Windows иначе покажет кракозябры
    и сложит всё в один столбец."""
    buf = io.StringIO(newline='')
    w = csv.writer(buf, delimiter=';', lineterminator='\r\n')
    w.writerow(['ID', 'Тип', 'Ссылка', 'Картинка', 'Название', 'Цена', 'Старая цена', 'Комнат', 'Площадь',
                'Этаж', 'Этажей', 'Корпус', 'Секция', 'Номер', 'Отделка', 'Срок сдачи'])
    for l in lots:
        w.writerow([l['id'], KINDS.get(l.get('kind') or 'flat'), l['url'], pics.get(l['id']) or '', title(l, spec['name']), int(l['price']),
                    int(l['oldprice']) if l.get('oldprice') else '',
                    'студия' if l['rooms'] == 0 else l['rooms'] if l['rooms'] is not None else '',
                    str(l['area']).replace('.', ','), l.get('floor') or '', l.get('floors_total') or '',
                    l.get('building') or '', l.get('section') or '', l.get('number') or '',
                    l.get('finishing') or '', l.get('due') or ''])
    return buf.getvalue().encode('utf-8-sig')


# ─── Проверки перед сборкой ──────────────────────────────────────────────────

def lots_for(fmt, spec, lots, pics):
    """Лоты, которые площадка примет. Остальные пропускаем, а не ломаем весь фид."""
    lots = [l for l in lots if (l.get('kind') or 'flat') in SUPPORTS.get(fmt, set(KINDS))]
    if fmt in ('yml', 'direct_yrl'):
        return lots
    platform = IDS[fmt]
    out = []
    p = spec['params']
    for l in lots:
        if fmt == 'realty' and (l.get('kind') or 'flat') not in ('flat', 'apartment'):
            out.append(l)                 # гаражи и коммерция: корпус Яндекса не обязателен
            continue
        if fmt == 'cian' and (l.get('kind') or 'flat') not in ('flat', 'apartment'):
            out.append(l)                 # машиноместа и коммерция у Циана без привязки к корпусу ЖК
            continue
        if fmt != 'avito' and not house_id(spec, platform, l):
            continue
        if fmt in ('cian', 'avito') and (int_of(l.get('floor')) is None or
                                         not floors_of(l, p)):
            continue
        if fmt == 'direct_realty' and not pics.get(l['id']):
            continue
        out.append(l)
    return out


def preflight(spec):
    """Что заполнить человеку, чтобы фид вообще можно было собрать."""
    p, problems = spec.get('params') or {}, []
    for fmt in spec.get('outputs') or ['yml']:
        label = FILES[fmt][1]
        for key, text in NEED.get(fmt, {}).items():
            if not str(p.get(key) or '').strip():
                problems.append(f'{label}: не указано поле «{text}»')
        if 'phone' in NEED.get(fmt, {}) and p.get('phone') and not phone10(p['phone']):
            problems.append(f'{label}: телефон должен быть российским, 10 цифр после +7')
        if fmt in IDS and not complex_id(spec, IDS[fmt]):
            problems.append(f'{label}: не выбран ЖК из справочника')
    return problems
