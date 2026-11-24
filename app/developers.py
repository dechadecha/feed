"""Справочник застройщиков: разные написания из постов -> одно имя и логотип."""
import re

# Имя, файл логотипа в static/logos, написания. Логотип есть только там, где компания подтверждена.
REGISTRY = [
    ("MR Group", "mr.png", r"^mr\b|mr group|mr-mr|филиал mr"),
    ("Колди", "koldi.png", r"колди|koldi|coldy"),
    ("Element Development", "element.png", r"^element"),
    ("Sminex", "sminex.png", r"sminex|сминекс"),
    ("ПИК", "pik.png", r"^(гк )?пик\b"),
    ("Галс", "gals.png", r"галс|hals"),
    ("Гранель", "granel.png", r"гранел|granel"),
    ("Аквилон", "akvilon.png", r"аквилон"),
    ("Эталон", "etalon.svg", r"эталон"),
    ("Level Group", "level.png", r"^level"),
    ("ЛСР", None, r"\bлср\b"),
    ("Esve Group", "esve.png", r"esve|эсвэ"),
    ("Tekta Group", "tekta.png", r"tekta|текта"),
    ("Vesper", None, r"vesper|веспер"),
    ("Основа", "osnova.png", r"основа"),
    ("Гута", None, r"гута"),
    ("Пионер", "pioneer.png", r"пионер|pioneer"),
    ("Stone", "stone.svg", r"^stone|стоун"),
    ("А101", "a101.png", r"[аa]101"),
    ("ФСК", "fsk.png", r"\bфск\b"),
    ("Самолёт", "samolet.png", r"самол[её]т"),
    ("Донстрой", "donstroy.png", r"донстрой"),
    ("Брусника", "brusnika.png", r"брусника"),
    ("Мангазея", "mangazeya.png", r"мангазе"),
    ("AFI", None, r"^afi\b"),
    ("Capital Group", "capital.png", r"capital group|капиталист"),
    ("October Group", "october.png", r"october"),
    (".Sense", "sense.png", r"^\.?sense$|^сенс"),
    ("Главстрой", "glavstroy.png", r"главстрой"),
    ("Stenoy", "stenoy.png", r"stenoy"),
    ("Sezar Group", "sezar.png", r"sezar"),
]
_COMPILED = [(name, logo, re.compile(pattern, re.I)) for name, logo, pattern in REGISTRY]

# Архитекторы, которых модель иногда принимает за застройщиков.
_NOT_DEVELOPERS = re.compile(r"asadov|асадов|wowhaus|бюро |^kamen$", re.I)


def resolve(name: str | None) -> tuple[str | None, str | None]:
    """Возвращает каноническое имя и путь к логотипу."""
    if not name or _NOT_DEVELOPERS.search(name):
        return None, None
    for canonical, logo, pattern in _COMPILED:
        if pattern.search(name.strip()):
            return canonical, f"static/logos/{logo}" if logo else None
    return name, None
