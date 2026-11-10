# -*- coding: utf-8 -*-
"""Брендированные планировки: из планировки лота и шаблона проекта собирается креатив.

Шаблон проекта (data/brand/<проект>.json) — рендер ЖК, логотип, цвета, шрифт, строка УТП.
Картинка 1200×900: слева рендер под фигурной маской, справа логотип, УТП, планировка
и подпись «2К | 35.8 м²». Без рендера правая часть встаёт на всю ширину.
"""
import hashlib
import io
import json
import os
import re

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = {'manrope': 'Manrope.ttf', 'unbounded': 'Unbounded.ttf', 'montserrat': 'Montserrat.ttf',
         'playfair': 'PlayfairDisplay.ttf'}
W, H = 1200, 900
DEFAULT = {'bg': '#e9e3d8', 'ink': '#1d1d1b', 'font': 'manrope', 'tagline': '', 'title': '',
           'show_price': False, 'badge': '', 'curve': True, 'mode': 'layout', 'version': 0}
EXT = {'render': 'png', 'logo': 'png', 'svg': 'svg', 'font': 'ttf'}
# второе УТП — своё у каждого лота, из данных сайта
BADGES = {'': 'нет', 'finishing': 'Отделка', 'due': 'Срок сдачи', 'discount': 'Скидка', 'price': 'Цена'}
LIVING = ('flat', 'apartment')
COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def folder(data):
    path = os.path.join(data, 'brand')
    os.makedirs(path, exist_ok=True)
    return path


def asset_path(data, project, kind):
    return os.path.join(folder(data), f'{project}-{kind}.{EXT[kind]}')


def load(data, project):
    path = os.path.join(folder(data), project + '.json')
    tpl = dict(DEFAULT)
    if os.path.exists(path):
        with open(path, encoding='utf-8') as fh:
            tpl.update(json.load(fh))
    tpl['render'] = os.path.exists(asset_path(data, project, 'render'))
    tpl['logo'] = os.path.exists(asset_path(data, project, 'logo'))
    tpl['svg'] = os.path.exists(asset_path(data, project, 'svg'))
    tpl['own_font'] = os.path.exists(asset_path(data, project, 'font'))
    if tpl['svg']:
        with open(asset_path(data, project, 'svg'), encoding='utf-8', errors='replace') as fh:
            tpl['svg_check'] = check_svg(fh.read())
    return tpl


def clean(body):
    """Только известные поля и безопасные значения."""
    out = {}
    for key in ('bg', 'ink'):
        if COLOR.match(str(body.get(key) or '')):
            out[key] = body[key]
    if body.get('font') in FONTS:
        out['font'] = body['font']
    for key, size in (('tagline', 60), ('title', 30)):
        out[key] = re.sub(r'[\x00-\x1f]', '', str(body.get(key) or ''))[:size]
    out['badge'] = body.get('badge') if body.get('badge') in BADGES else ''
    out['mode'] = 'svg' if body.get('mode') == 'svg' else 'layout'
    for key in ('show_price', 'curve'):
        out[key] = bool(body.get(key))
    return out


STATE = ('render', 'logo', 'svg', 'own_font', 'svg_check')


def stored(data, project):
    return {k: v for k, v in load(data, project).items() if k not in STATE}


def save(data, project, body):
    tpl = stored(data, project)
    tpl.update(clean(body))
    tpl['version'] = int(tpl.get('version') or 0) + 1
    path = os.path.join(folder(data), project + '.json')
    with open(path + '.tmp', 'w', encoding='utf-8') as fh:
        json.dump(tpl, fh, ensure_ascii=False)
    os.replace(path + '.tmp', path)
    return load(data, project)


def save_asset(data, project, kind, raw):
    """Рендер и логотип храним в PNG; рендер ужимаем, чтобы не таскать 40 Мп."""
    if kind == 'svg':
        text = raw.decode('utf-8')
        if '<svg' not in text[:5000]:
            raise ValueError('это не SVG')
        with open(asset_path(data, project, kind), 'w', encoding='utf-8') as fh:
            fh.write(text)
        return save(data, project, {**stored(data, project), 'mode': 'svg'})
    if kind == 'font':
        ImageFont.truetype(io.BytesIO(raw), 20)          # проверка, что это шрифт
        with open(asset_path(data, project, kind), 'wb') as fh:
            fh.write(raw)
        return save(data, project, stored(data, project))
    Image.MAX_IMAGE_PIXELS = 60_000_000
    if b'<svg' in raw[:3000]:                 # логотип в SVG — растрируем
        import resvg_py
        raw = bytes(resvg_py.svg_to_bytes(svg_string=raw.decode('utf-8', 'replace'), width=1200))
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img).convert('RGBA')
    img.thumbnail((1600, 1600) if kind == 'render' else (900, 900), Image.LANCZOS)
    img.save(asset_path(data, project, kind), 'PNG', optimize=True)
    return save(data, project, stored(data, project))


def drop_asset(data, project, kind):
    path = asset_path(data, project, kind)
    if os.path.exists(path):
        os.remove(path)
    tpl = stored(data, project)
    if kind == 'svg':
        tpl['mode'] = 'layout'
    return save(data, project, tpl)


def font(tpl, size, weight=600):
    f = ImageFont.truetype(os.path.join(HERE, 'fonts', FONTS.get(tpl.get('font'), FONTS['manrope'])), size)
    try:
        axes = f.get_variation_axes()
        f.set_variation_by_axes([max(axes[0]['minimum'], min(axes[0]['maximum'], weight))])
    except (OSError, IndexError, KeyError):
        pass
    return f


def rgb(value):
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))


def caption(lot):
    k, r = lot.get('kind') or 'flat', lot.get('rooms')
    if k == 'parking':
        what = 'Машиноместо'
    elif k == 'storage':
        what = 'Кладовая'
    elif k == 'commercial':
        what = 'Помещение'
    elif re.search(r'пентхаус|penthouse', str(lot.get('type') or ''), re.I):
        what = 'Пентхаус'
    elif re.search(r'дуплекс|duplex|двухуров', str(lot.get('type') or ''), re.I):
        what = 'Дуплекс'
    elif re.search(r'таунхаус|townhouse', str(lot.get('type') or ''), re.I):
        what = 'Таунхаус'
    elif r == 0:
        what = 'Студия'
    elif r:
        what = f'{r}К'
    else:
        what = 'Апартаменты' if k == 'apartment' else 'Квартира'
    area = str(lot.get('area') or '').replace(',', '.')
    return what, (f'{area} м²' if area else '')


def price_text(value):
    return f'{int(value):,} ₽'.replace(',', ' ') if value else ''


def trim(img):
    """Срезает белые поля вокруг планировки."""
    bg = Image.new('RGB', img.size, 'white')
    box = ImageChops.difference(img.convert('RGB'), bg).convert('L').point(lambda v: 255 if v > 18 else 0).getbbox()
    return img.crop(box) if box else img


def fit(img, w, h):
    k = min(w / img.width, h / img.height)
    return img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)


def cover(img, w, h):
    k = max(w / img.width, h / img.height)
    img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def centered(draw, text, f, cx, y, fill, spacing=0):
    if not text:
        return 0
    box = draw.textbbox((0, 0), text, font=f)
    draw.text((cx - (box[2] - box[0]) / 2 - box[0], y - box[1]), text, font=f, fill=fill)
    return box[3] - box[1]


# ─── Свой макет: SVG из Фигмы или другого редактора ──────────────────────────
# Слой с именем plan (прямоугольник или группа) — место планировки.
# Тексты {комнаты} {площадь} {цена} {старая_цена} {скидка} {утп} {жк} — данные лота.

TOKENS = ('комнаты', 'комнат', 'площадь', 'площадь_число', 'этаж', 'цена', 'старая_цена', 'скидка', 'утп', 'жк')
PLAN_RX = re.compile(r'<(rect|g|image|path)\b[^>]*\bid="(plan[^"]*)"', re.I)


def check_svg(text):
    return {'plan': bool(PLAN_RX.search(text)), 'tokens': [t for t in TOKENS if '{' + t + '}' in text],
            'outlined': '<text' not in text}


def num(attrs, name):
    m = re.search(r'\s' + name + r'="([\d.\-]+)', attrs)
    return float(m.group(1)) if m else 0.0


def plan_slot(text):
    """Слой plan: кусок разметки и его прямоугольник (x, y, ширина, высота)."""
    m = PLAN_RX.search(text)
    if not m:
        return None
    start, tag = m.start(), m.group(1).lower()
    open_end = text.index('>', m.end()) + 1
    selfclosed = text[open_end - 2] == '/'
    if tag == 'g' and not selfclosed:
        depth, end = 1, len(text)
        for t in re.finditer(r'<(/?)g\b[^>]*?(/?)>', text[open_end:]):
            if t.group(2):
                continue
            depth += -1 if t.group(1) else 1
            if depth == 0:
                end = open_end + t.end()
                break
        block = text[start:end]
        inner = re.search(r'<rect\b[^>]*>', block)
        attrs = inner.group(0) if inner else text[start:open_end]
    else:
        end = open_end if selfclosed else text.index('>', text.index('</' + m.group(1), open_end)) + 1
        block = attrs = text[start:end]
    return block, num(attrs, 'x'), num(attrs, 'y'), num(attrs, 'width'), num(attrs, 'height')


def values(tpl, lot, name):
    what, area = caption(lot)
    old, new = lot.get('oldprice'), lot.get('price')
    return {'комнаты': what, 'комнат': what[:-1] if re.fullmatch(r'\d+К', what) else what, 'площадь': area, 'площадь_число': area.replace(' м²', ''),
            'этаж': str(lot.get('floor') or '—'), 'цена': price_text(new), 'старая_цена': price_text(old) if old else '',
            'скидка': f'{round((old - new) * 100 / old)}%' if old and new and old > new else '',
            'утп': badge(tpl, lot), 'жк': name or ''}


def svg_card(tpl, plan, lot, name, data, project):
    import base64
    import resvg_py
    from xml.sax.saxutils import escape
    with open(asset_path(data, project, 'svg'), encoding='utf-8') as fh:
        text = fh.read()
    # чужие файлы и адреса макету не нужны: оставляем только встроенные картинки
    text = re.sub(r'(xlink:href|href)="(?!data:|#)[^"]*"', r'\1="#"', text)
    slot = plan_slot(text)
    if slot and plan is not None:
        block, x, y, w, h = slot
        buf = io.BytesIO()
        trim(plan.convert('RGB')).save(buf, 'JPEG', quality=90)
        href = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
        text = text.replace(block, f'<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="xMidYMid meet" '
                                   f'style="mix-blend-mode:multiply" href="{href}"/>', 1)
    for key, value in values(tpl, lot, name).items():
        text = text.replace('{' + key + '}', escape(value))
    fonts = [os.path.join(HERE, 'fonts', f) for f in FONTS.values()]
    if os.path.exists(asset_path(data, project, 'font')):
        fonts.insert(0, asset_path(data, project, 'font'))
    empty = os.path.join(folder(data), 'none')     # пустая папка: макет не может подтянуть локальные файлы
    os.makedirs(empty, exist_ok=True)
    png = bytes(resvg_py.svg_to_bytes(svg_string=text, width=W, background='white', font_files=fonts,
                                      resources_dir=empty))
    img = Image.open(io.BytesIO(png)).convert('RGB')
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=90, optimize=True)
    return buf.getvalue()


def card(tpl, plan, lot, name, data=None, project=None):
    """plan — картинка планировки (PIL), lot — поля лота. Возвращает JPEG."""
    if tpl.get('mode') == 'svg' and data and project and os.path.exists(asset_path(data, project, 'svg')):
        return svg_card(tpl, plan, lot, name, data, project)
    bg, ink = rgb(tpl.get('bg') or DEFAULT['bg']), rgb(tpl.get('ink') or DEFAULT['ink'])
    canvas = Image.new('RGB', (W, H), bg)
    render = logo = None
    if data and project:
        if tpl.get('render') and os.path.exists(asset_path(data, project, 'render')):
            render = Image.open(asset_path(data, project, 'render')).convert('RGB')
        if tpl.get('logo') and os.path.exists(asset_path(data, project, 'logo')):
            logo = Image.open(asset_path(data, project, 'logo')).convert('RGBA')
    left = 0
    if render:
        left = round(W * 0.46)
        part = cover(render, left + 60, H)
        mask = Image.new('L', part.size, 0)
        md = ImageDraw.Draw(mask)
        if tpl.get('curve', True):
            # правый край — дуга, как у вырезанной по лекалу карточки
            md.ellipse((-part.width * 1.15, -H * 0.25, part.width - 4, H * 1.9), fill=255)
            md.rectangle((0, 0, part.width * 0.35, H), fill=255)
        else:
            md.rectangle((0, 0, left, H), fill=255)
        canvas.paste(part, (0, 0), mask)
        left += 20
    draw = ImageDraw.Draw(canvas)
    cx, y = left + (W - left) / 2, 60
    width = W - left - 80
    if logo:
        mark = fit(logo, min(width, 440), 120)
        canvas.paste(mark, (round(cx - mark.width / 2), y), mark)
        y += mark.height + 18
        if tpl.get('title'):                       # значок без надписи: название под ним
            y += centered(draw, tpl['title'], font(tpl, 52, 700), cx, y, ink) + 16
    else:
        title = tpl.get('title') or name or ''
        size = 64
        f = font(tpl, size, 700)
        while size > 30 and draw.textlength(title, font=f) > width:
            size -= 4
            f = font(tpl, size, 700)
        y += centered(draw, title, f, cx, y, ink) + 22
    if tpl.get('tagline'):
        y += centered(draw, tpl['tagline'], font(tpl, 28, 500), cx, y, ink) + 26
    else:
        y += 10
    # подпись внизу: «2К | 35.8 м²», под ней этаж и цена
    what, area = caption(lot)
    extra = badge(tpl, lot)
    probe = font(tpl, 40)
    if '₽' in extra and probe.getmask('₽').getbbox() == probe.getmask('\U0010ffff').getbbox():
        extra = extra.replace('₽', 'руб.')        # в шрифте нет знака рубля — не рисуем квадратик
    big = font(tpl, 58, 500)
    small = font(tpl, 28, 500)
    bottom = H - 60 - (44 if extra else 0)
    cap_h = draw.textbbox((0, 0), 'Ag', font=big)[3]
    plan_top, plan_bottom = y, bottom - cap_h - 34
    if plan is not None:
        p = fit(trim(plan.convert('RGB')), min(width, 500), max(60, plan_bottom - plan_top - 20))
        # белый фон планировки «растворяется» в цвете шаблона
        tinted = ImageChops.multiply(p, Image.new('RGB', p.size, bg))
        canvas.paste(tinted, (round(cx - p.width / 2), round(plan_top + (plan_bottom - plan_top - p.height) / 2)))
    parts = [t for t in (what, area) if t]
    gap, size = 34, 58
    while True:                      # длинная подпись ужимается, а не вылезает за край
        widths = [draw.textlength(t, font=big) for t in parts]
        total = sum(widths) + gap * 2 * (len(parts) - 1)
        if total <= width or size <= 34:
            break
        size -= 4
        big = font(tpl, size, 500)
    x = cx - total / 2
    cy = bottom - cap_h
    for i, t in enumerate(parts):
        draw.text((x, cy), t, font=big, fill=ink)
        x += widths[i]
        if i < len(parts) - 1:
            draw.line((x + gap, cy + 8, x + gap, cy + cap_h + 4), fill=ink, width=2)
            x += gap * 2
    if extra:
        centered(draw, extra, small, cx, H - 72, ink)
    buf = io.BytesIO()
    canvas.save(buf, 'JPEG', quality=90, optimize=True)
    return buf.getvalue()


def badge(tpl, lot):
    """Строка под подписью: отделка, срок сдачи, скидка или цена лота."""
    kind = tpl.get('badge') or ('price' if tpl.get('show_price') else '')
    if kind == 'price':
        return price_text(lot.get('price'))
    if kind == 'discount':
        old, new = lot.get('oldprice'), lot.get('price')
        if old and new and old > new:
            return f'Скидка {round((old - new) * 100 / old)}% · {price_text(new)}'
        return ''
    if kind == 'finishing':
        text = str(lot.get('finishing') or '').lower()
        if re.search(r'white|вайт', text):
            return 'Отделка White Box'
        if re.search(r'предчист', text):
            return 'Предчистовая отделка'
        if re.search(r'без отдел|чернов|^нет', text):
            return 'Без отделки'
        if re.search(r'чистов|с отдел|ремонт|под ключ|^да', text):
            return 'С отделкой'
        return ''
    if kind == 'due':
        text = str(lot.get('due') or '')
        year = re.search(r'20\d\d', text)
        q = re.search(r'([1-4]|IV|III|II|I)\s*(?:кв|q)', text, re.I)
        if year:
            return 'Сдача ' + (f'{q.group(1)} кв. ' if q else '') + year.group(0)
        return 'Дом сдан' if re.search(r'сдан|готов', text, re.I) else ''
    return ''


def key_of(tpl, lot, plan_name):
    """Имя файла: меняется, если поменялся шаблон, планировка или подпись."""
    what, area = caption(lot)
    bits = [str(tpl.get('version')), plan_name, what, area, badge(tpl, lot)]
    return 'b_' + hashlib.sha1('|'.join(bits).encode()).hexdigest()[:16] + '.jpg'
