"""Адрес -> координаты: Nominatim, затем точный поиск дома через Overpass. С кешем и оценкой точности."""
import json
import logging
import re
import time

import httpx

from . import config
from .normalize import main_house, split_address

log = logging.getLogger("geocode")

# Москва вместе с Новой Москвой
_BBOX = (55.10, 36.80, 56.05, 37.98)
_STREET_TYPES = ["", "улица", "переулок", "проспект", "шоссе", "проезд", "набережная", "бульвар"]
_HAS_TYPE = re.compile(r"улица|шоссе|проспект|переулок|проезд|набережная|бульвар|площадь", re.I)


def _query(conn, client: httpx.Client, query: str) -> list:
    row = conn.execute("SELECT response FROM geocache WHERE query = ?", (query,)).fetchone()
    if row:
        return json.loads(row["response"])
    response = client.get(
        f"{config.NOMINATIM_URL}/search",
        params={"q": query, "format": "jsonv2", "limit": 3, "addressdetails": 1,
                "accept-language": "ru", "countrycodes": "ru"},
    )
    response.raise_for_status()
    results = response.json()
    conn.execute("INSERT OR REPLACE INTO geocache VALUES (?, ?)", (query, json.dumps(results, ensure_ascii=False)))
    conn.commit()
    time.sleep(1.1)  # правило публичного Nominatim: не больше запроса в секунду
    return results


def _in_moscow(result: dict) -> bool:
    lat, lon = float(result["lat"]), float(result["lon"])
    return _BBOX[0] <= lat <= _BBOX[2] and _BBOX[1] <= lon <= _BBOX[3]


def _stem(street: str) -> str:
    """Самое длинное слово улицы без окончания: для сверки с ответом геокодера."""
    words = re.findall(r"[а-яёa-z]{3,}", street.lower().replace("ё", "е"))
    return max(words, key=len)[:-2] if words else ""


def same_ordinal(street: str, road: str) -> bool:
    """«5-я Магистральная» не должна прилипать к «3-й Магистральной»."""
    number = re.match(r"\s*(\d+)", street)
    return not number or re.search(rf"(?<!\d){number.group(1)}(?!\d)", road) is not None


def _score(result: dict, street: str, house: str) -> tuple[int, str]:
    address = result.get("address", {})
    road = (address.get("road") or "").lower().replace("ё", "е")
    if not _in_moscow(result) or (_stem(street) and _stem(street) not in road) or not same_ordinal(street, road):
        return 0, "none"
    if house and main_house(address.get("house_number") or "") == house:
        return 3, "house"
    return 2, "street"


def _district(result: dict) -> str | None:
    address = result.get("address", {})
    raw = address.get("suburb") or address.get("city_district") or address.get("quarter")
    return re.sub(r"^район\s+", "", raw).strip() if raw else None


def _compact(house: str) -> str:
    """Приводит номер к одному виду: «6 корп 2», «6к2» и «6 К 2» дают «6к2»."""
    text = house.lower().replace("c", "с").replace("k", "к")
    text = re.sub(r"корпус|корп\.?", "к", text)
    text = re.sub(r"строение|стр\.?", "с", text)
    return re.sub(r"^д\.?|[\s.,]", "", text)


def house_variants(house: str) -> set[str]:
    """В канале «94/4» часто значит дом 94 корпус 4 или строение 4."""
    base = _compact(house)
    variants = {base}
    match = re.fullmatch(r"(\d+[а-я]?)/(\d+)", base)
    if match:
        variants |= {f"{match[1]}к{match[2]}", f"{match[1]}с{match[2]}"}
    return variants


def pick_building(buildings: list[dict], house: str, lat: float, lon: float) -> dict | None:
    """Выбирает нужный дом, а если его нет, ближайшее здание с тем же номером."""
    near = lambda b: (b["lat"] - lat) ** 2 + (b["lon"] - lon) ** 2
    wanted = house_variants(house)
    exact = [b for b in buildings if _compact(b["house"]) in wanted]
    if exact:
        return {**min(exact, key=near), "precision": "house"}
    number = main_house(house)
    same = [b for b in buildings if main_house(b["house"]) == number]
    same = same or [b for b in buildings if re.match(r"\d+", main_house(b["house"]))[0] == re.match(r"\d+", number)[0]]
    return {**min(same, key=near), "precision": "near"} if same else None


def _overpass(client: httpx.Client, query: str) -> list:
    for attempt in range(4):
        response = client.post(config.OVERPASS_URL, data={"data": query})
        if response.status_code == 200:
            time.sleep(2)
            return response.json().get("elements", [])
        time.sleep(20 * (attempt + 1))
    response.raise_for_status()
    return []


def refine(client: httpx.Client, road: str, house: str, lat: float, lon: float) -> dict | None:
    number = re.match(r"\s*(?:д\.?\s*)?(\d+)", house)
    if not number:
        return None
    street = road.replace('"', "")
    query = f"""[out:json][timeout:25];
nwr(around:1500,{lat},{lon})["addr:housenumber"~"^{number[1]}([^0-9]|$)"]["addr:street"="{street}"];
out center 60;"""
    buildings = []
    for item in _overpass(client, query):
        point = item.get("center") or item
        if "lat" in point:
            buildings.append({"house": item["tags"]["addr:housenumber"], "lat": point["lat"], "lon": point["lon"]})
    return pick_building(buildings, house, lat, lon) if buildings else None


def geocode(conn, client: httpx.Client, zu_name: str, street_full: str | None = None) -> dict:
    street, house_raw = split_address(zu_name)
    house = main_house(house_raw)
    queries = [f"Москва, {street_full}"] if street_full else []
    kinds = [""] if _HAS_TYPE.search(street) else _STREET_TYPES
    # Сначала адрес целиком, потом только номер дома без строений, в конце просто улица.
    for tail in dict.fromkeys(filter(None, [house_raw, house])):
        queries += [f"Москва, {street} {kind}".strip() + f", {tail}" for kind in kinds]
    queries += [f"Москва, {street} {kind}".strip() for kind in kinds]

    best, best_score, precision = None, 0, "none"
    for query in queries:
        for result in _query(conn, client, query):
            score, level = _score(result, street, house)
            if score > best_score:
                best, best_score, precision = result, score, level
        if best_score == 3:
            break
    if not best:
        return {"precision": "none"}
    road = best.get("address", {}).get("road") or street
    lat, lon = float(best["lat"]), float(best["lon"])
    if precision == "street" and house_raw:
        try:
            building = refine(client, road, house_raw, lat, lon)
        except (httpx.HTTPError, ValueError) as error:
            log.warning("overpass: %s: %s", zu_name, error)
            building = None
        if building:
            lat, lon, precision = building["lat"], building["lon"], building["precision"]
    return {
        "lat": lat,
        "lon": lon,
        "precision": precision,
        "district": _district(best),
        # Номер дома берём из поста: геокодер мог вернуть соседний дом.
        "address": f"{road}, {house_raw}".strip(", "),
    }
