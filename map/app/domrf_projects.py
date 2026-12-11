"""Создаёт проекты всей России из сохранённого списочного снимка ДОМ.РФ."""
import hashlib
import json
import logging
import os
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from . import db
from .cian_import import run
from .normalize import developer_key, name_key
from .regions import REGION_NAMES, geo_code

# Для исследовательской карты полезны не только продажи сегодня, но и недавно
# завершённые проекты. Стадия «Сдан» позволяет при необходимости скрыть их фильтром.
COMPLETED_YEARS = int(os.getenv("DOMRF_COMPLETED_YEARS", "4"))
CUTOFF = date.today().replace(year=date.today().year - COMPLETED_YEARS, month=1, day=1).isoformat()
LOCALITY_RE = re.compile(
    r"(?:^|,\s*)(город|г\.?|пгт\.?|рп\.?|поселок|пос\.?|село|с\.?|деревня|д\.?)\s+([^,]+)", re.I
)
TYPE_PATTERNS = {
    "hotels": re.compile(r"апарт[ -]?отел|гостиниц|\bотел(?:ь|я|и|е)\b", re.I),
    "apartments": re.compile(r"\bапарт(?:амент|[ -]?комплекс|\b)|\bрезиденц", re.I),
    "offices": re.compile(r"(?:бизнес|деловой)[ -]?центр|офисн|\bбц\b", re.I),
    "retail": re.compile(r"торгов(?:ый|о-развлекательный) центр|\bтрц\b|\bтц\b|ритейл", re.I),
}


def locality(address: str) -> str | None:
    """Возвращает населённый пункт из адреса ДОМ.РФ без улицы и номера дома."""
    match = LOCALITY_RE.search(address or "")
    if not match:
        return None
    kind, name = match.groups()
    return f"{kind.strip()} {name.strip()}"


def project_types(rows: list[dict]) -> list[str]:
    """Классифицирует нежилые форматы по коммерческому названию комплекса."""
    text = " ".join(str(row.get(key) or "") for row in rows
                    for key in ("objCommercNm", "complexShortName"))
    types = {kind for kind, pattern in TYPE_PATTERNS.items() if pattern.search(text)}
    if any(int(row.get("objElemLivingCnt") or 0) > 0 for row in rows):
        types.add("flats")
    if "hotels" in types and re.search(r"апарт[ -]?отел", text, re.I):
        types.add("apartments")
    return sorted(types or {"other_commercial"})


def build_items(payload: dict) -> list[dict]:
    groups = defaultdict(list)
    for row in payload["rows"]:
        code = int(row.get("rpdRegionCd") or 0)
        if code not in REGION_NAMES:
            continue
        developer = row.get("developer") or {}
        name = (row.get("objCommercNm") or "").strip()
        address = (row.get("shortAddr") or row.get("objAddr") or "").strip()
        city = locality(address)
        identity = name_key(name) or name_key(address)
        if not identity:
            continue
        # Корпуса одного проекта могут быть оформлены на разные СЗ. Группа компаний
        # стабильнее юридического лица и не создаёт дубли одного ЖК.
        group = developer.get("companyGroupId") or developer_key(developer.get("groupName"))
        groups[(code, city or "", identity, group or developer_key(developer.get("shortName")))].append(row)
    items = []
    base_cities = defaultdict(set)
    for code, city, identity, group in groups:
        base_cities[(code, identity, group)].add(city)
    for (code, city, identity, group), rows in groups.items():
        active = any(row.get("siteStatus") == "Строящиеся" for row in rows)
        deadlines = [row["objReady100PercDt"] for row in rows if row.get("objReady100PercDt")]
        deadline = max(deadlines) if deadlines else None
        if not active and (not deadline or deadline < CUTOFF):
            continue
        named = [row.get("objCommercNm", "").strip() for row in rows if row.get("objCommercNm", "").strip()]
        addresses = [row.get("shortAddr") or row.get("objAddr") for row in rows if row.get("shortAddr") or row.get("objAddr")]
        name = min(named, key=len) if named else f"Проект · {min(addresses, key=len)}"
        points = [(float(row["latitude"]), float(row["longitude"])) for row in rows
                  if row.get("latitude") is not None and row.get("longitude") is not None]
        developer_data = next((row.get("developer", {}) for row in rows if row.get("developer")), {})
        brand = (developer_data.get("groupName") or "").strip()
        legal = (developer_data.get("shortName") or "").strip()
        developer = f"{brand} / {legal}" if brand and legal and brand != legal else (brand or legal or None)
        types = project_types(rows)
        # Единственный город сохраняет прежний ID. Если одинаковый проект встретился
        # в нескольких городах региона, старый ID остаётся у первого, остальные получают новые.
        cities = sorted(base_cities[(code, identity, group)])
        stable_source = f"{code}:{identity}:{developer_key(developer)}"
        if len(cities) > 1 and city != cities[0]:
            stable_source = f"{code}:{city}:{identity}:{developer_key(developer)}"
        stable = hashlib.sha1(stable_source.encode()).hexdigest()[:16]
        items.append({"id": stable, "source": "domrf", "name": name, "developer": developer,
                      "geo": geo_code(code), "address": min(addresses, key=len) if addresses else name,
                      "full_address": min(addresses, key=len) if addresses else name,
                      "street": None, "house": None, "district": None,
                      "lat": sum(p[0] for p in points) / len(points) if points else None,
                      "lon": sum(p[1] for p in points) / len(points) if points else None,
                      "precision": "domrf", "types": types, "built": not active, "done": False,
                      "deadline": deadline, "price": None, "url": None, "sources": "ДОМ.РФ", "city": city or None,
                      "status": (f"строится, сдача {deadline}" if active else f"сдан {deadline}"),
                      "buildings": len(rows)})
    return items


def migrate_legacy_geos(conn) -> None:
    conn.execute("UPDATE plots SET geo='r66' WHERE geo='ekb'")
    conn.execute("UPDATE plots SET geo='r54' WHERE geo='nsk'")
    conn.execute("UPDATE plots SET geo='r16' WHERE geo='kzn'")
    conn.execute("UPDATE plots SET geo='r52' WHERE geo='nn'")
    conn.execute("UPDATE plots SET geo=CASE WHEN coalesce(address, zu_name) LIKE '%Ленинградск%' THEN 'r47' ELSE 'r78' END WHERE geo='spb'")
    conn.execute("""UPDATE plots SET geo=CASE
        WHEN coalesce(address, zu_name) LIKE '%Московская область%' OR coalesce(address, zu_name) LIKE 'МО,%'
        THEN 'r50' ELSE 'r77' END WHERE geo='moscow'""")
    conn.commit()


def main() -> None:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    items = build_items(payload)
    by_geo = defaultdict(int)
    for item in items:
        by_geo[item["geo"]] += 1
    print(json.dumps({"projects": len(items), "regions": len(by_geo), "largest": sorted(by_geo.items(), key=lambda p: p[1], reverse=True)[:10]}, ensure_ascii=True))
    if "--apply" not in sys.argv:
        return
    conn = db.connect()
    migrate_legacy_geos(conn)
    if "--replace-domrf" in sys.argv:
        # Используется при изменении ключа группировки. Сначала убираем только записи,
        # созданные прошлым импортом ДОМ.РФ; участки канала и ручные объекты не затрагиваем.
        ids = [row[0] for row in conn.execute("SELECT id FROM plots WHERE source='domrf'")]
        if ids:
            marks = ",".join("?" for _ in ids)
            conn.execute(f"DELETE FROM aliases WHERE plot_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM events WHERE plot_id IN ({marks})", ids)
            conn.execute(f"DELETE FROM plots WHERE id IN ({marks})", ids)
            conn.commit()
        print(json.dumps({"removed_domrf": len(ids)}))
    # Массовый импорт по всей России не должен засорять журнал строкой на каждое совпадение.
    logging.getLogger("cian_import").setLevel(logging.WARNING)
    result = run(conn, items)
    # Подробный список соседей бывает огромным; для пакетного запуска достаточно счётчика.
    result["review"] = len(result["review"])
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
