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
           'show_price': False, 'badge': '', 'curve': True, 'version': 0}
# второе УТП — своё у каждого лота, из данных сайта
BADGES = {'': 'нет', 'finishing': 'Отделка', 'due': 'Срок сдачи', 'discount': 'Скидка', 'price': 'Цена'}
LIVING = ('flat', 'apartment')
COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def folder(data):
    path = os.path.join(data, 'brand')
    os.makedirs(path, exist_ok=True)
    return path


def asset_path(data, project, kind):
    return os.path.join(folder(data), f'{project}-{kind}.png')


def load(data, project):
    path = os.path.join(folder(data), project + '.json')
    tpl = dict(DEFAULT)
    if os.path.exists(path):
        with open(path, encoding='utf-8') as fh:
            tpl.update(json.load(fh))
    tpl['render'] = os.path.exists(asset_path(data, project, 'render'))
    tpl['logo'] = os.path.exists(asset_path(data, project, 'logo'))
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
    for key in ('show_price', 'curve'):
        out[key] = bool(body.get(key))
    return out


def save(data, project, body):
    tpl = {k: v for k, v in load(data, project).items() if k not in ('render', 'logo')}
    tpl.update(clean(body))
    tpl['version'] = int(tpl.get('version') or 0) + 1
    path = os.path.join(folder(data), project + '.json')
    with open(path + '.tmp', 'w', encoding='utf-8') as fh:
        json.dump(tpl, fh, ensure_ascii=False)
    os.replace(path + '.tmp', path)
    return load(data, project)


def save_asset(data, project, kind, raw):
    """Рендер и логотип храним в PNG; рендер ужимаем, чтобы не таскать 40 Мп."""
    Image.MAX_IMAGE_PIXELS = 60_000_000
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img).convert('RGBA')
    img.thumbnail((1600, 1600) if kind == 'render' else (900, 900), Image.LANCZOS)
    img.save(asset_path(data, project, kind), 'PNG', optimize=True)
    tpl = {k: v for k, v in load(data, project).items() if k not in ('render', 'logo')}
    return save(data, project, tpl)


def drop_asset(data, project, kind):
    path = asset_path(data, project, kind)
    if os.path.exists(path):
        os.remove(path)
    tpl = {k: v for k, v in load(data, project).items() if k not in ('render', 'logo')}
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


def card(tpl, plan, lot, name, data=None, project=None):
    """plan — картинка планировки (PIL), lot — поля лота. Возвращает JPEG."""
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
        if re.search(r'предчист|white|вайт', text):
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
