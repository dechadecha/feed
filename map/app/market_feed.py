"""Регулярный импорт проектов рынка Москвы и области из открытых справочников площадок.

Запуск: python -m app.market_feed          (по расписанию раз в две недели)
        python -m app.market_feed --dry    (только посчитать, базу не трогать)

Сайт ЦИАН не обходим: берём один публичный файл со списком всех ЖК, который ЦИАН
отдаёт для подачи фидов. Так же поступаем с Яндексом и Авито. Это три запроса за
запуск, поэтому блокировок от защиты сайта (WAF) можно не бояться.

- ЦИАН (newObjects/feed): название, адрес, корпуса, ID для ссылки.
- Яндекс (newbuildings.tsv): сроки сдачи корпусов, по ним «строится» или «сдан».
- Авито (New_developments.xml): застройщик.
Застройщик может быть только на одной площадке, поэтому ЖК берём из всех трёх.
Если лежит data/parser_library.json (выгрузка парсера конкурентного анализа), ЖК с лотами
в продаже тоже идут на карту, даже без срока у Яндекса.
На карту идут строящиеся и сданные за последние два года (продажи там ещё идут).
Координат ни в одном справочнике нет: ищем адрес через Nominatim, ответы кешируются
навсегда, так что долго идёт только первый запуск.
Дальше всё делает cian_import.run: склейка с участками из канала и добавление новых.
"""
import json
import logging
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import httpx

from . import config, db
from .cian_import import run
from .geocode import _query
from .normalize import name_key

log = logging.getLogger("market_feed")

SOURCES = {
    "cian": "https://www.cian.ru/newObjects/feed/",
    "yandex": "https://realty.yandex.ru/newbuildings.tsv",
    "avito": "https://autoload.avito.ru/format/New_developments.xml",
}
REGIONS = {"Москва": "r77", "Московская область": "r50", "Санкт-Петербург": "r78",
           "Ленинградская область": "r47", "Свердловская область": "r66",
           "Новосибирская область": "r54", "Республика Татарстан": "r16", "Татарстан": "r16",
           "Нижегородская область": "r52"}
BBOXES = {"r77": (55.10, 36.80, 56.05, 37.98), "r50": (54.20, 35.10, 57.00, 40.25),
          "r78": (59.60, 29.40, 60.30, 30.80), "r47": (58.75, 27.70, 61.35, 32.10),
          "r66": (56.55, 60.20, 57.15, 61.10), "r54": (53.55, 75.00, 56.90, 85.00),
          "r16": (53.90, 47.20, 56.80, 54.50), "r52": (54.40, 41.70, 58.10, 47.80)}
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4}


def download(client: httpx.Client, name: str) -> bytes:
    """Один запрос на источник; при отказе пауза и повтор, после трёх неудач запуск прерываем."""
    for attempt in range(3):
        try:
            response = client.get(SOURCES[name], timeout=180)
            if response.status_code == 200 and len(response.content) > 100_000:
                log.info("%s: %.1f МБ", name, len(response.content) / 1e6)
                return response.content
            log.warning("%s: ответ %s, %s байт", name, response.status_code, len(response.content))
        except httpx.HTTPError as error:
            log.warning("%s: %s", name, error)
        time.sleep(60 * (attempt + 1))
    raise RuntimeError(f"справочник {name} не скачался, база не тронута")


def region_of(text: str) -> str | None:
    if "Ленинградская обл" in text or "Санкт-Петербург" in text:
        return "r47" if "Ленинградская" in text else "r78"
    if "Екатеринбург" in text:
        return "r66"
    if "Новосибирская обл" in text or "Новосибирск" in text:
        return "r54"
    if "Татарстан" in text or "Казань" in text:
        return "r16"
    if "Нижегородская обл" in text or "Нижний Новгород" in text:
        return "r52"
    if "Московская обл" in text:
        return "r50"
    if "Москва" in text:
        return "r77"
    return None


def key(name: str, region: str) -> str:
    return f"{region}:{name_key(name)}"


def parse_yandex(data: bytes) -> dict:
    """ключ -> название, адрес, ссылка и сроки сдачи корпусов вида (год, квартал) или None, если срок неизвестен."""
    out: dict[str, dict] = {}
    for line in data.decode("utf-8", "replace").splitlines():
        cols = line.split("\t")
        if len(cols) < 8 or cols[0] not in {"Москва и МО", "Санкт-Петербург и ЛО", "Свердловская область",
                                            "Новосибирская область", "Республика Татарстан", "Татарстан",
                                            "Нижегородская область"}:
            continue
        region = region_of(cols[5])
        if not region:
            continue
        m = re.search(r"\b(IV|III|II|I) кв\. (20\d\d)", cols[4])
        item = out.setdefault(key(cols[1], region), {"name": cols[1], "region": region, "id": cols[2], "url": cols[7],
                                                       "address": re.sub(r"^Россия,\s*", "", cols[5]), "dues": []})
        item["dues"].append((int(m[2]), ROMAN[m[1]]) if m else None)
    return out


def parse_avito(data: bytes) -> dict:
    out = {}
    for region in ET.fromstring(data).iter("Region"):
        code = REGIONS.get(region.get("name") or "")
        if not code:
            continue
        for city in region.iter("City"):
            if code == "r66" and (city.get("name") or "").strip() != "Екатеринбург":
                continue
            for obj in city.iter("Object"):
                out[key(obj.get("name") or "", code)] = {
                    "name": obj.get("name") or "", "region": code, "id": obj.get("id"), "developer": obj.get("developer"),
                    "address": f"{region.get('name')}, {city.get('name')}, {obj.get('address') or ''}".replace("Москва, Москва,", "Москва,")}
    return out


def split_house(text: str) -> tuple[str | None, str | None]:
    """«Василия Ощепкова, 1 (Корпус 1)» -> («Василия Ощепкова», «1»)."""
    text = re.sub(r"\s*\(.*?\)", "", text or "").strip()
    street, sep, house = text.rpartition(", ")
    if not sep or not re.match(r"\d", house):
        return None, None
    return street, house


def parse_cian(data: bytes) -> dict:
    out = {}
    for obj in ET.fromstring(data).findall("newobject"):
        region = REGIONS.get(obj.findtext("region") or "")
        name = (obj.findtext("name") or "").strip()
        if not region or not name:
            continue
        houses = obj.findall("houses/house")
        address = (houses[0].findtext("address") if houses else None) or obj.findtext("address") or ""
        if region == "r66" and "Екатеринбург" not in address:
            continue
        street, house = split_house(houses[0].findtext("name") if houses else "")
        out[key(name, region)] = {
            "name": name, "region": region, "id": obj.get("id"), "street": street, "house": house,
            "address": address,
            "url": f"https://www.cian.ru/cat.php?deal_type=sale&engine_version=2&offer_type=flat&newobject%5B0%5D={obj.get('id')}"}
    return out


# Сданные дома ещё долго продаются: сданные за последние два с небольшим года тоже показываем.
RECENT_YEARS = 2


PARSER_FILE = config.DATA_DIR / "parser_library.json"
DOMRF_AUDIT_FILE = config.DATA_DIR / "market_domrf_audit.json"


def parser_selling() -> set[str]:
    """ЖК, где парсер конкурентного анализа видел лоты в продаже: ключи по названию для Москвы и области."""
    if not PARSER_FILE.exists():
        return set()
    rows = json.loads(PARSER_FILE.read_text(encoding="utf-8"))
    out = set()
    for r in rows:
        if re.search(r"\d+\s*шт", r.get("Наличие лотов в продаже") or ""):
            out |= {key(r.get("Проект") or "", "r77"), key(r.get("Проект") or "", "r50")}
    return out


def build_items(cian: dict, yandex: dict, avito: dict, selling: set[str] = frozenset()) -> list[dict]:
    """Один ЖК может быть только на одной площадке, поэтому объединяем все три справочника.

    Статус берём по срокам Яндекса. ЖК без сроков (есть только на ЦИАН или Авито) новыми точками
    не добавляем: среди них много давно сданных. С участками из канала они всё равно склеятся.
    """
    now = datetime.now(timezone.utc)
    current = (now.year, (now.month - 1) // 3 + 1)
    recent = (now.year - RECENT_YEARS, 1)
    items = []
    for k in set(cian) | set(yandex) | set(avito):
        c, y, a = cian.get(k), yandex.get(k), avito.get(k)
        base = c or y or a
        dues = y["dues"] if y else []
        known = [d for d in dues if d]
        built = bool(dues) and len(known) == len(dues) and max(known) < current
        last = max(known) if known else None
        deadline = f"{['', 'I', 'II', 'III', 'IV'][last[1]]} кв. {last[0]}" if last else None
        if k in selling:          # парсер видел живые лоты: продажи идут, что бы ни было со сроками
            status, skip = "в продаже, есть лоты", False
        elif not dues:
            status, skip = "срок неизвестен", True
        elif built:
            status, skip = f"сдан ({deadline}), продажи могут идти", last < recent
        else:
            status, skip = (f"строится, сдача {deadline}" if deadline else "строится"), False
        street, house = (c["street"], c["house"]) if c else split_house(base["address"])
        name = base["name"]
        title = name if re.match(r"(ЖК|жк|дом|Дом|Квартал|МФК|КП)\b", name) else f"ЖК «{name}»"
        items.append({
            "id": c["id"] if c else (f"y{y['id']}" if y else f"a{a['id']}"),
            "name": title, "developer": a["developer"] if a else None,
            "geo": base["region"],
            "status": status, "done": skip, "built": built, "deadline": deadline, "types": ["flats"],
            "street": street, "house": house, "address": base["address"], "full_address": base["address"],
            "district": None, "lat": None, "lon": None, "price": None,
            "url": c["url"] if c else (y["url"] if y else None),
            "sources": ", ".join(n for n, x in (("ЦИАН", c), ("Яндекс", y), ("Авито", a)) if x),
        })
    return items


def apply_domrf_audit(items: list[dict]) -> int:
    """Возвращает на карту только проекты, чью стройку подтвердил ДОМ.РФ."""
    if not DOMRF_AUDIT_FILE.exists():
        return 0
    rows = json.loads(DOMRF_AUDIT_FILE.read_text(encoding="utf-8")).get("rows", [])
    confirmed = {(row["geo"], row["catalog_name"]): row for row in rows
                 if row.get("domrf_match") in {"exact", "fuzzy"} and row.get("domrf_active") is True}
    restored = 0
    for item in items:
        row = confirmed.get((item["geo"], item["name"]))
        if not row:
            continue
        if item["done"]:
            restored += 1
        item["done"] = False
        item["built"] = False
        item["deadline"] = row.get("domrf_deadline") or item.get("deadline")
        item["status"] = (f"строится, ДОМ.РФ, сдача {item['deadline']}" if item["deadline"]
                          else "строится, подтверждено ДОМ.РФ")
        item["lat"] = row.get("domrf_lat") or item.get("lat")
        item["lon"] = row.get("domrf_lon") or item.get("lon")
        if "ДОМ.РФ" not in item["sources"]:
            item["sources"] += ", ДОМ.РФ"
    return restored


def locate(conn, client: httpx.Client, item: dict) -> None:
    """Сначала адрес с домом, потом без дома. Принимаем только ответы внутри Москвы и области."""
    tries = [item["full_address"]]
    if item["house"]:
        tries.append(item["full_address"].rsplit(",", 1)[0])
    bbox = BBOXES[item["geo"]]
    for query in tries:
        try:
            results = _query(conn, client, query)
        except httpx.HTTPError as error:       # геокодер не ответил: объект подождёт следующего запуска
            log.warning("геокодер: %s: %s", query, error)
            return
        for result in results:
            lat, lon = float(result["lat"]), float(result["lon"])
            if bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]:
                item["lat"], item["lon"] = lat, lon
                addr = result.get("address", {})
                item["district"] = addr.get("city_district") or addr.get("suburb") or addr.get("city") or addr.get("town")
                return


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # не писать в журнал каждый запрос
    dry = "--dry" in sys.argv
    if not (os.getenv("HTTPS_PROXY") or os.getenv("ALL_PROXY")):
        raise RuntimeError("импорт рынка запрещён без HTTPS_PROXY/ALL_PROXY: прямые запросы отключены")
    headers = {"User-Agent": config.USER_AGENT}
    # Каталоги площадок скачиваем только через прокси из окружения. Геокодер —
    # отдельным прямым клиентом: это публичный Nominatim, а не сайт площадки.
    with httpx.Client(headers=headers, follow_redirects=True) as client, \
            httpx.Client(headers=headers, follow_redirects=True, trust_env=False) as geocoder:
        cian = parse_cian(download(client, "cian"))
        yandex = parse_yandex(download(client, "yandex"))
        avito = parse_avito(download(client, "avito"))
        items = build_items(cian, yandex, avito, parser_selling())
        # Полный результат до фильтрации нужен для аудита одиночных источников,
        # сроков сдачи и последующего сопоставления со списочным API ДОМ.РФ.
        audit_path = config.DATA_DIR / "market_catalog_audit.json"
        audit_path.write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(),
                                          "items": items}, ensure_ascii=False), encoding="utf-8")
        restored = apply_domrf_audit(items)
        live = [i for i in items if not i["done"]]
        log.info("ДОМ.РФ вернул на карту подтверждённых проектов: %s", restored)
        log.info("ЖК выбранных регионов: %s, на карту: %s (строятся %s, недавно сданы %s), с застройщиком: %s",
                 len(items), len(live), sum(1 for i in live if not i["built"]), sum(1 for i in live if i["built"]),
                 sum(1 for i in items if i["developer"]))
        if dry:
            print(json.dumps(live[:3], ensure_ascii=False, indent=1))
            return
        conn = db.connect()
        for n, item in enumerate(live, 1):     # сданные не добавляются, координаты им не нужны
            if item["lat"] is None:
                locate(conn, geocoder, item)
            if n % 200 == 0:
                log.info("координаты: %s из %s", n, len(live))
        result = run(conn, items)
    review = result.pop("review")
    log.info("итог: %s, спорных пар: %s", result, len(review))
    (config.DATA_DIR / "market_review.txt").write_text("\n".join(review), encoding="utf-8")


if __name__ == "__main__":
    main()
