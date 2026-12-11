"""Справочник застройщиков: разные написания из постов -> одно имя и логотип."""
import json
import re
from pathlib import Path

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
    ("Vesper", "vesper.png", r"vesper|веспер"),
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
    ("FORMA", "forma.ico", r"^forma$|^форма$"),
    ("СберСити", "sbercity.png", r"сберсити|sbercity|sber city"),
    ("КРОСТ", "krost.png", r"\bкрост\b|\bkrost\b"),
    ("КОРТРОС", "kortros.ico", r"кортрос|kortros"),
    ("3S Group", "3s.png", r"^3s\b"),
    ("Dominanta", "dominanta.jpg", r"dominanta|доминанта"),
]
_COMPILED = [(name, logo, re.compile(pattern, re.I)) for name, logo, pattern in REGISTRY]
_POI_MANIFEST = Path(__file__).parent / "static" / "logos" / "poi" / "manifest.json"
_SITE_MANIFEST = Path(__file__).parent / "static" / "logos" / "developers" / "manifest.json"


def _brand_key(name: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", name.casefold())


def _load_poi_registry() -> dict:
    try:
        rows = json.loads(_POI_MANIFEST.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return {alias: row for row in rows for alias in row.get("aliases", [])}


_POI_REGISTRY = _load_poi_registry()


def _load_site_registry() -> dict:
    try:
        rows = json.loads(_SITE_MANIFEST.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return {alias: row for row in rows for alias in row.get("aliases", [])}


_SITE_REGISTRY = _load_site_registry()

# Архитекторы, которых модель иногда принимает за застройщиков.
_NOT_DEVELOPERS = re.compile(r"asadov|асадов|wowhaus|бюро |^kamen$", re.I)


def resolve(name: str | None) -> tuple[str | None, str | None]:
    """Возвращает каноническое имя и путь к логотипу."""
    if not name or _NOT_DEVELOPERS.search(name):
        return None, None
    for canonical, logo, pattern in _COMPILED:
        if pattern.search(name.strip()):
            return canonical, f"static/logos/{logo}" if logo else None
    poi = _POI_REGISTRY.get(_brand_key(name))
    if poi:
        return poi["name"], f"static/logos/poi/{poi['file']}"
    site = _SITE_REGISTRY.get(_brand_key(name))
    if site:
        return site["name"], f"static/logos/developers/{site['file']}"
    return name, None
