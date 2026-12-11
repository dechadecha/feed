"""Справочники и приведение адресов участков к одному ключу."""
import re

# Порядок важен: чем дальше стадия, тем выше ранг.
STAGES = ["rumor", "land_sale", "concept", "permits", "construction", "sales", "commissioned"]
TYPES = ["flats", "apartments", "hotels", "offices", "retail", "venues", "other_commercial", "land"]
NAME_STATUSES = ["named", "working", "none"]
GEOS = [f"r{code:02d}" for code in (*range(1, 80), 83, 86, 87, 89, 90, 91, 92, 93, 94, 95)]

_STREET_WORDS = (
    r"улица|ул|шоссе|ш|проспект|пр-т|просп|переулок|пер|проезд|пр-д|"
    r"набережная|наб|бульвар|б-р|площадь|пл|тупик|аллея"
)


_NAME_NOISE = {"жк", "жилой", "комплекс", "квартал", "дом", "ооо", "мфк", "многофункциональный", "клубный"}


def plot_key(address: str) -> str:
    """«2-я Синичкина, 1А» и «2-й Синичкина, 1а» дают один ключ."""
    text = address.lower().replace("ё", "е")
    text = re.sub(r"[\u2010-\u2015]", "-", text)
    text = re.sub(r"\b(\d+)-(?:й|я|е|ый|ая|ое)\b", r"\1", text)
    text = re.sub(rf"(?<![а-я])(?:{_STREET_WORDS})\.?(?![а-я])", " ", text)
    text = re.sub(r"\bстроение\b|\bстр\.?(?=\s|\d)", "с", text)
    text = re.sub(r"\bкорпус\b|\bкорп\.?(?=\s|\d)", "к", text)
    text = re.sub(r"(?<=\d)-(?=\d)", " ", text)  # «30-32-34» и «30 32 34» один участок
    text = re.sub(r"[,.;«»\"]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_TRANSLIT = dict(zip("абвгдежзийклмнопрстуфхцчшщъыьэюя",
                     ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                      "u", "f", "h", "ts", "ch", "sh", "sh", "", "i", "", "e", "u", "ya"]))
# английские слова из названий ЖК так, как их пишут по-русски: «Towers» = «Тауэрс», «One» = «Уан»
_EN_WORDS = {"tower": "tauer", "towers": "tauers", "one": "uan", "city": "siti", "house": "haus", "club": "klab",
             "hills": "hils", "hill": "hil", "square": "skver", "home": "hom", "life": "laif", "sky": "skai",
             "light": "lait", "time": "taim", "view": "viu", "new": "niu", "high": "hai", "prime": "praim",
             "pride": "praid",
             "side": "said", "white": "vait", "line": "lain", "five": "faiv", "nine": "nain", "mont": "mon",
             "blanc": "blan", "green": "grin", "beach": "bich", "bay": "bei", "lake": "leik", "point": "point",
             "place": "pleis", "state": "steit", "house's": "haus", "residence": "rezidens", "residences": "rezidens"}
# латиница по-разному передаёт одни звуки: сводим к одному виду, чтобы «Rakurs» = «Ракурс», «Level» = «Левел»
_LATIN = [("x", "ks"), ("w", "v"), ("ph", "f"), ("th", "t"), ("ck", "k"), ("q", "k"), ("ce", "se"), ("ci", "si"),
          ("cy", "si"), ("y", "i"), ("j", "i"), ("ou", "u"), ("oo", "u"), ("ee", "i"), ("ts", "c"), ("c", "k"),
          ("kh", "h"), ("ie", "e")]


def _latin(word: str) -> str:
    word = _EN_WORDS.get(word, word)
    word = "".join(_TRANSLIT.get(ch, ch) for ch in word)
    for a, b in _LATIN:
        word = word.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", word)          # двойные буквы: «Will» = «Вил»


def name_key(name: str | None) -> str:
    """«ЖК "Стендаль"», «Стендаль» и «Stendal» дают один ключ: русские и английские названия склеиваются."""
    words = re.sub(r"[^а-яa-z0-9 ]", " ", (name or "").lower().replace("ё", "е")).split()
    # без пробелов: «Монблан» = «Mont Blanc»
    return "".join(_latin(w) for w in words if w not in _NAME_NOISE and w not in {"zhk", "jk", "dom", "house"})


def name_keys(name: str | None) -> set[str]:
    """Все ключи названия: целиком, без скобок и то, что в скобках.
    «Прайм Парк (Prime Park)» совпадёт и с «Прайм Парк», и с «Prime Park»."""
    name = name or ""
    inside = re.findall(r"\(([^()]*)\)", name)
    outside = re.sub(r"\([^()]*\)", " ", name)
    return {k for k in map(name_key, [name, outside, *inside]) if len(k) >= 3}


def split_address(address: str) -> tuple[str, str]:
    """Отделяет улицу от номера дома: «Столярный, 3/6» -> («Столярный», «3/6»)."""
    street, _, house = address.partition(",")
    return street.strip(), house.strip()


def main_house(house: str) -> str:
    """Первый номер дома без строений: «24, стр. 24» -> «24», «8–10» -> «8», «24С2» -> «24», «2Г» -> «2г»."""
    match = re.match(r"\s*(?:д\.?\s*)?(\d+)([а-яёa-z])?(\d)?", house.lower())
    if not match:
        return ""
    number, letter, tail = match.groups()
    return number if tail else number + (letter or "")


_ORG_FORM = re.compile(r"^(?:ооо|ао|пао|зао|оао|нао|ип)\s+", re.I)


def developer_name(name: str | None) -> str | None:
    """«ООО "СЗ "Стадион "Спартак"» -> «СЗ Стадион Спартак»;
    «АО «Специализированный застройщик Стройтэкс»» -> «СЗ Стройтэкс»."""
    if not name:
        return None
    text = re.sub(r"специализированн\w*\s+застройщик\w*", "СЗ", name, flags=re.I)
    text = re.sub(r"[«»\"„“”']", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,.;")
    while _ORG_FORM.match(text):
        text = _ORG_FORM.sub("", text, 1).strip()
    return text or None


def developer_key(name: str | None) -> str:
    """Для склейки: без регистра, знаков и пробелов. «СЗ Брусника» и «Брусника» остаются разными."""
    return re.sub(r"[^0-9a-zа-я]", "", (developer_name(name) or "").lower().replace("ё", "е"))
