"""Извлечение объектов из поста: через LLM, а без ключа по правилам."""
import json
import logging
import re
import time

import httpx

from . import config
from .normalize import NAME_STATUSES, STAGES, TYPES

_ZU = r"[«\"]([^»\"]{3,70})[»\"]"
_ZU_RE = re.compile(rf"ЗУ\s*{_ZU}")
_ZU_ALIAS_RE = re.compile(rf"ЗУ\s*{_ZU}\s+или\s+(?:ЗУ\s*)?{_ZU}")
_HAS_DIGIT = re.compile(r"\d")
# Признак адреса в посте: «ЗУ», «Столярный, 3/6» или «шоссе, 2А». Остальное в LLM не отправляем.
_ADDRESS_HINT = re.compile(r"\bЗУ\b|[А-ЯЁ][а-яё-]+(?:\s+[а-яёА-ЯЁ-]+){0,2},\s*\d")
_MAX_WAIT_SECONDS = 90

log = logging.getLogger("extract")


class LimitReached(Exception):
    """У всех моделей закончился лимит, продолжим позже."""


def mentions_address(text: str) -> bool:
    return bool(_ADDRESS_HINT.search(text))

DEVELOPERS = {
    "ПИК": r"\bПИК\w*", "MR Group": r"\bMR\b|MR Group", "Форма": r"«Форм\w+»", "Колди": r"Колди|КОЛДИ",
    "October Group": r"October Group", ".Sense": r"\.Sense", "ФСК": r"\bФСК\b", "Самолёт": r"Самол[её]т",
    "Донстрой": r"Донстро\w+", "Level Group": r"\bLevel\b", "А101": r"А101", "Пионер": r"Пионер\w*",
    "Основа": r"«Основ\w+»", "Стилобат": r"Стилобат", "Sminex": r"Sminex", "Инград": r"Инград",
    "Аквилон": r"Аквилон", "Гранель": r"Гранел\w+", "Кортрос": r"Кортрос", "Эталон": r"«?Эталон\w*",
    "Tekta": r"Tekta", "Брусника": r"Брусник\w+", "ЛСР": r"\bЛСР\b", "Hutton": r"Hutton",
    "Stone": r"\bSTONE\b|\bStone\b", "Vesper": r"Vesper", "Мангазея": r"Мангазе\w+", "Ташир": r"Ташир",
    "Крост": r"Крост\w*", "Абсолют": r"Абсолют\w*", "РЖД Недвижимость": r"РЖД[- ]Недвижимост\w+",
    "Esve Group": r"Esve", "AFI": r"\bAFI\b", "Галс": r"«?Галс\w*", "Capital Group": r"Capital Group",
    "KR Properties": r"KR Properties", "Равновесие Капитал": r"Равновесие Капитал",
}

_STAGE_RULES = [
    ("commissioned", r"ввод\w* в эксплуатацию|ввели в эксплуатацию|\bЗОС\b"),
    ("sales", r"старт\w* продаж|открыл\w* (?:продажи|брони)|\bДДУ\b|Дом продаж"),
    ("construction", r"\bРнС\b|\bРНС\b|разрешени\w+ на строительство|стройк\w+ (?:идёт|началась|стартовала)|котлован"),
    ("permits", r"\bАГР\b|ГПЗУ|экспертиз\w+|\bТЭП\w*|МаИП|\bППТ\b"),
    ("concept", r"концепци\w+|проектир\w+|проект\w* планировк|\bКРТ\b|визуализаци\w+"),
    ("land_sale", r"выставил\w* на продажу|на продажу|продают ЗУ|продаж\w+ (?:площадк|участк|ЗУ)"),
]
_TYPE_RULES = [
    ("apartments", r"апартамент\w*|апарт\w*"),
    ("offices", r"офис\w*|бизнес-центр\w*|\bБЦ\b|деловой квартал"),
    ("venues", r"конференц[- ]?зал\w*|ивент[- ]?площадк\w*|мероприяти\w*|банкетн\w+ зал\w*|лофт\w* для мероприяти\w*"),
    ("retail", r"\bТЦ\b|торгов\w+|ретейл\w*|ритейл\w*"),
    ("flats", r"квартир\w*|\bЖК\b|жил\w+ (?:дом|комплекс|квартал|недвижимост)|клубн\w+ дом\w*|жильё"),
]
_FIELD_RULES = {
    "area": r"(\d[\d ,.]*\s*тыс\.?\s*кв\.?\s*м)",
    "flats": r"(\d[\d ]*)\s+квартир",
    "floors": r"(\d{1,3})\s*-?\s*этаж",
    "height": r"(\d{2,3})\s*-?\s*метр\w*|высот\w+\s+(\d{2,3})\s*м",
    "land_area": r"(\d[\d,.]*)\s*га\b",
    "price": r"(\d[\d ,.]*\s*(?:млн|млрд|мульт\w*|ярд\w*))",
    "architect": r"бюро\s+[«\"]?([A-Za-zА-Яа-яЁё0-9&.\- ]{2,30}?)[»\"]?(?=[,.;\n]|\s+(?:и|на|в|для)\s)",
    "deadline": r"((?:[IV]{1,3}|[1-4])[- ]?(?:й\s+)?квартал\w*\s+20[2-4]\d|в\s+20[2-4]\d\s+году)",
}


def _context(text: str, start: int, end: int, radius: int = 450) -> str:
    return text[max(0, start - radius): end + radius]


def _rule_stage(context: str) -> str:
    for stage, pattern in _STAGE_RULES:
        if re.search(pattern, context):
            return stage
    return "rumor"


def _rule_types(context: str, stage: str) -> list[str]:
    types = [name for name, pattern in _TYPE_RULES if re.search(pattern, context, re.I)]
    if stage == "land_sale" and not types:
        types.append("land")
    return types or ["other_commercial"]


def _rule_fields(context: str) -> dict:
    fields = {}
    for name, pattern in _FIELD_RULES.items():
        match = re.search(pattern, context, re.I)
        if match:
            fields[name] = next(g for g in match.groups() if g).strip()
    return fields


def _rule_developer(context: str) -> str | None:
    hits = []
    for name, pattern in DEVELOPERS.items():
        match = re.search(pattern, context)
        if match:
            hits.append((match.start(), name))
    return min(hits)[1] if hits else None


def _rule_summary(text: str, start: int) -> str:
    begin = max(text.rfind(". ", 0, start), text.rfind("\n", 0, start)) + 1
    end = text.find(". ", start)
    return text[begin: end + 1 if end != -1 else None].strip()[:320]


def extract_rules(text: str) -> list[dict]:
    """Находит только адреса вида ЗУ «...». Название проекта правила не определяют."""
    aliases: dict[str, list[str]] = {}
    for first, second in _ZU_ALIAS_RE.findall(text):
        aliases.setdefault(first, []).append(second)
    alias_values = {a for values in aliases.values() for a in values}

    objects, seen = [], set()
    for match in _ZU_RE.finditer(text):
        address = match.group(1).strip()
        if address in seen or address in alias_values or not _HAS_DIGIT.search(address):
            continue
        seen.add(address)
        context = _context(text, match.start(), match.end())
        stage = _rule_stage(context)
        objects.append({
            "zu_name": address,
            "aliases": aliases.get(address, []),
            "street_full": None,
            "developer": _rule_developer(context),
            "object_name": None,
            "name_status": "none",
            "types": _rule_types(context, stage),
            "stage": stage,
            "fields": _rule_fields(context),
            "summary": _rule_summary(text, match.start()),
        })
    return objects


PROMPT = f"""Ты разбираешь пост канала о девелопменте в Москве. Найди все конкретные объекты
или участки с адресом в Москве, о которых пост сообщает новую информацию. Не включай объекты,
упомянутые только для сравнения, и объекты вне Москвы. Ничего не выдумывай: нет данных — null.

Верни JSON: {{"objects": [{{
  "zu_name": "короткий адрес в именительном падеже, например Столярный, 3/6 или Малый Лёвшинский, 7",
  "aliases": ["другие адреса того же участка"],
  "street_full": "полный адрес для геокодера: Столярный переулок, 3/6",
  "developer": "застройщик или null",
  "object_name": "название проекта или null",
  "name_status": "{'|'.join(NAME_STATUSES)}: named — официальное, working — рабочее, none — нет",
  "types": ["из списка: {', '.join(TYPES)}"],
  "stage": "одно из: {', '.join(STAGES)}",
  "fields": {{"area": "", "flats": "", "floors": "", "height": "", "land_area": "", "price": "",
             "architect": "", "deadline": "", "class": "", "parking": "", "other": ""}},
  "summary": "что нового по объекту, одно-два предложения"
}}]}}

Стадии: rumor — слух или интерес; land_sale — участок продаётся; concept — концепция, проектирование, КРТ;
permits — АГР, ГПЗУ, экспертиза, согласованные ТЭПы; construction — РНС или идёт стройка;
sales — брони или продажи; commissioned — ввод.
Типы: land — участок без понятного будущего продукта. В fields оставляй только найденное."""


def _clean(item: dict) -> dict | None:
    if not item.get("zu_name") or not _HAS_DIGIT.search(str(item["zu_name"])):
        return None
    stage = item.get("stage") if item.get("stage") in STAGES else "rumor"
    types = [t for t in item.get("types") or [] if t in TYPES] or ["other_commercial"]
    status = item.get("name_status") if item.get("name_status") in NAME_STATUSES else "none"
    name = item.get("object_name") or None
    fields = {k: str(v) for k, v in (item.get("fields") or {}).items() if v not in (None, "", [])}
    return {
        "zu_name": str(item["zu_name"]).strip(),
        "aliases": [str(a).strip() for a in item.get("aliases") or [] if a],
        "street_full": item.get("street_full") or None,
        "developer": item.get("developer") or None,
        "object_name": name,
        "name_status": status if name else "none",
        "types": types,
        "stage": stage,
        "fields": fields,
        "summary": (item.get("summary") or "")[:500],
    }


def _ask(model: str, text: str) -> httpx.Response:
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 3000,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}],
    }
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"
    return httpx.post(
        f"{config.LLM_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {config.LLM_API_KEY}"},
        json=body,
        timeout=120,
    )


def extract_llm(text: str) -> list[dict]:
    """Короткий лимит пережидает, при дневном переходит к запасной модели."""
    for model in [config.LLM_MODEL, *config.LLM_FALLBACK_MODELS]:
        while True:
            response = _ask(model, text)
            if response.status_code != 429:
                response.raise_for_status()
                data = json.loads(response.json()["choices"][0]["message"]["content"])
                return [obj for obj in map(_clean, data.get("objects") or []) if obj]
            wait = float(response.headers.get("retry-after", 60))
            if wait > _MAX_WAIT_SECONDS:
                log.info("лимит модели %s закончился, ждать %.0f с", model, wait)
                break
            time.sleep(wait + 1)
    raise LimitReached


def extract(text: str) -> tuple[list[dict], str]:
    if config.LLM_API_KEY:
        return extract_llm(text), "llm"
    return extract_rules(text), "rules"
