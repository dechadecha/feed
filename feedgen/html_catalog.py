"""Поиск повторяющихся карточек недвижимости внутри HTML.

Модуль читает HTML как обычное дерево тегов. JavaScript, шаблоны и обработчики
кнопок здесь не выполняются, поэтому HTML из чужого API остаётся просто данными.
Все размеры и глубина обхода ограничены, чтобы огромная страница не заняла память.
"""
import re
from html.parser import HTMLParser


CARD = re.compile(r'(?:^|[-_\s])(flat|apartment|offer|lot|unit|property|estate|room|catalog[-_]?item|cards?|card-item)(?:$|[-_\s])', re.I)
USEFUL = re.compile(r'price|cost|area|square|room|floor|number|title|name|status|image|plan', re.I)


class Node:
    """Один HTML-тег: его атрибуты, собственный текст и вложенные теги."""
    def __init__(self, tag='', attrs=None, parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs or []), parent
        self.children, self.text = [], []


class Tree(HTMLParser):
    """Минимальное дерево HTML на стандартном парсере Python."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root, self.current, self.nodes = Node(), None, 0
        self.current = self.root

    def handle_starttag(self, tag, attrs):
        # 20 тысяч тегов достаточно для каталога и защищает от аномально большой страницы.
        if self.nodes >= 20_000:
            return
        node = Node(tag, attrs, self.current)
        self.current.children.append(node)
        self.nodes += 1
        if tag not in ('area', 'base', 'br', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source'):
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.current.tag == tag:
            self.current = self.current.parent

    def handle_endtag(self, tag):
        # Браузеры прощают незакрытые теги. Ищем подходящего родителя так же терпимо.
        node = self.current
        while node is not self.root:
            if node.tag == tag:
                self.current = node.parent
                return
            node = node.parent

    def handle_data(self, data):
        value = ' '.join(data.split())
        if value and len(value) <= 2_000:
            self.current.text.append(value)


def _text(node):
    """Собираем видимый текст тега и его потомков, но не более 200 кусочков."""
    values = list(node.text)
    for child in node.children:
        values.extend(_text(child))
    return values[:200]


def _key(node):
    """Превращаем CSS-класс вроде flat-price в понятное имя поля записи."""
    values = []
    for name in ('class', 'id', 'itemprop', 'data-field', 'data-name'):
        values.extend(re.split(r'\s+', node.attrs.get(name, '')))
    return next((re.sub(r'[^\w.-]+', '_', value).strip('_') for value in values
                 if value and USEFUL.search(value)), None)


def _record(node):
    """Собираем из одной карточки словарь: цена, площадь, ссылка, планировка и т. п."""
    record = {}
    for name, value in node.attrs.items():
        if name.startswith('data-') and value and len(value) <= 1_000:
            record[name[5:].replace('-', '_')] = value
    queue = [node]
    while queue and len(record) < 80:
        item = queue.pop(0)
        key = _key(item)
        values = _text(item)
        if key and values:
            joined = ' '.join(values)[:2_000]
            record.setdefault(key, joined)
            # Из «от 12 500 000 ₽» получаем число. Диапазоны не дают принять телефон за цену.
            numbers = [value.replace(' ', '').replace('\xa0', '').replace(',', '.')
                       for value in re.findall(r'\d[\d\s\xa0]*(?:[.,]\d+)?', joined)]
            numeric = [float(value) for value in numbers if re.fullmatch(r'\d+(?:\.\d+)?', value)]
            if re.search(r'price|cost', key, re.I):
                price = next((value for value in numeric if 500_000 <= value <= 5_000_000_000), None)
                if price is not None: record[key + '_value'] = price
            if re.search(r'area|square|size|sq', key, re.I):
                area = next((value for value in numeric if 10 <= value <= 1_000), None)
                if area is not None: record[key + '_value'] = area
        href = item.attrs.get('href')
        src = item.attrs.get('src') or item.attrs.get('data-src')
        if href and len(href) <= 2_000:
            record.setdefault('url', href)
        if src and len(src) <= 2_000 and re.search(r'plan|layout|flat|apartment', key or '', re.I):
            record.setdefault('plan', src)
        style = item.attrs.get('style', '')
        bg = re.search(r'background-image\s*:\s*url\((?:["\']?)([^)"\']+)', style, re.I)
        if bg and len(bg.group(1)) <= 2_000:
            image = bg.group(1).strip()
            if image.startswith('!'):
                # У Rodina «!» входит в настоящий публичный путь /!upload/.
                image = '/' + image.lstrip('/')
            record.setdefault('plan', image)
        queue.extend(item.children[:100])
    record.setdefault('text', ' '.join(_text(node))[:5_000])
    # Часть PHP-каталогов использует нейтральные классы вроде
    # ``card-footer-accent``. В этом случае смысл поля виден только по единице
    # измерения в тексте карточки.
    text = record['text']
    if 'area_value' not in record:
        match = re.search(r'(\d+(?:[.,]\d+)?)\s*(?:м²|м2|кв\.\s*м)', text, re.I)
        if match:
            record['area_value'] = float(match.group(1).replace(',', '.'))
    if 'price_value' not in record:
        values = [v.replace(' ', '').replace('\xa0', '').replace(',', '.')
                  for v in re.findall(r'\d[\d\s\xa0]*(?:[.,]\d+)?', text)]
        prices = [float(v) for v in values if re.fullmatch(r'\d+(?:\.\d+)?', v)
                  and 500_000 <= float(v) <= 5_000_000_000]
        if prices:
            record['price_value'] = prices[-1]
    return record


def records(html, minimum=2):
    """Возвращаем самое большое семейство одинаковых карточек из HTML.

    При первом обнаружении нужны хотя бы две карточки: одиночный рекламный блок
    слишком легко перепутать с квартирой. На последней странице пагинации можно
    передать ``minimum=1``, потому что источник к этому моменту уже подтверждён.
    """
    if not isinstance(html, str) or not html.strip() or len(html) > 12 * 1024 * 1024:
        return []
    parser = Tree()
    try:
        parser.feed(html)
    except (ValueError, AssertionError):
        return []
    # Группируем карточки по тегу и CSS-классу, чтобы не смешать квартиры с акциями.
    groups = {}
    queue = list(parser.root.children)
    while queue:
        node = queue.pop(0)
        marker = ' '.join((node.attrs.get('class', ''), node.attrs.get('id', '')))
        marker_tokens = set(re.split(r'\s+', marker))
        # Не считаем вложенные card-header/card-row элементы отдельными
        # карточками. Для них нужен самостоятельный токен card или явный
        # суффикс item/offer/flat.
        card_marker = ('card' in marker_tokens or 'card-item' in marker_tokens
                       or any(token in marker_tokens for token in ('flat', 'apartment', 'offer', 'lot', 'unit', 'property', 'estate')))
        if card_marker and CARD.search(marker):
            signature = (node.tag, tuple(sorted(token for token in re.split(r'\s+', marker)
                                                if token and CARD.search(token))))
            groups.setdefault(signature, []).append(_record(node))
        queue.extend(node.children[:200])
    candidates = [items for items in groups.values() if len(items) >= minimum]
    return max(candidates, key=len) if candidates else []
