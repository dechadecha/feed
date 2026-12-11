"""Загрузка проектов рынка из файла и сопоставление с участками канала.

Запуск: python -m app.cian_import seed/cian_moscow.json
Сам ЦИАН сервис не трогает: файл собирается отдельно, поэтому сервис остаётся без прокси.
Повторный запуск обновляет те же объекты.
"""
import json
import logging
import math
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .developers import resolve
from .geocode import same_ordinal
from .normalize import STAGES, developer_name, main_house, name_key, plot_key, split_address

log = logging.getLogger("cian_import")
NEAR_METERS = 200
SPATIAL_STEP = 0.01


def distance(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    dy = (a_lat - b_lat) * 111_320
    dx = (a_lon - b_lon) * 111_320 * math.cos(math.radians(a_lat))
    return math.hypot(dx, dy)


def short_address(item: dict) -> str | None:
    if item.get("street") and item.get("house"):
        return f"{item['street']}, {item['house']}"
    return None


def same_house(item: dict, plot) -> bool:
    """«Вавилова ул., 64» и «Вавилова, 64/1»: та же улица и тот же первый номер дома."""
    if not item.get("street") or not item.get("house"):
        return False
    street, house = split_address(plot["zu_name"])
    words = re.findall(r"[а-яё]{4,}", street.lower().replace("ё", "е"))
    theirs = item["street"].lower().replace("ё", "е")
    return (bool(words) and max(words, key=len)[:-2] in theirs and same_ordinal(street, theirs)
            and main_house(house) == main_house(item["house"]) != "")


def spatial_cell(lat: float, lon: float) -> tuple[int, int]:
    return int(lat / SPATIAL_STEP), int(lon / SPATIAL_STEP)


def find_match(conn, item: dict, plots_by_name: dict, spatial: dict) -> tuple:
    """Возвращает участок и причину. Близость без того же застройщика совпадением не считаем."""
    item_geo = item.get("geo") or "moscow"
    item_city = name_key(item.get("city") or "")
    keys = [("адрес", plot_key(short_address(item)))] if short_address(item) else []
    keys.append(("название", f"name:{name_key(item['name'])}"))
    for reason, key in keys:
        if item_city:
            row = conn.execute(
                """SELECT p.* FROM plots p JOIN aliases a ON a.plot_id = p.id
                   WHERE a.key = ? AND p.geo = ? AND json_extract(p.fields, '$.city_key') = ?""",
                (key, item_geo, item_city),
            ).fetchone()
            if row is None:
                legacy = conn.execute(
                    """SELECT p.* FROM plots p JOIN aliases a ON a.plot_id = p.id
                       WHERE a.key = ? AND p.geo = ? AND json_extract(p.fields, '$.city') IS NULL""",
                    (key, item_geo),
                ).fetchone()
                if (legacy and item.get("lat") is not None and legacy["lat"] is not None
                        and distance(item["lat"], item["lon"], legacy["lat"], legacy["lon"]) <= 2_000):
                    row = legacy
        else:
            row = conn.execute(
                "SELECT p.* FROM plots p JOIN aliases a ON a.plot_id = p.id WHERE a.key = ? AND p.geo = ?",
                (key, item_geo),
            ).fetchone()
        if row:
            return row, reason
    target = name_key(item["name"])
    if plots_by_name.get((item_geo, item_city, target)):
        return plots_by_name[(item_geo, item_city, target)][0], "название"
    for legacy in plots_by_name.get((item_geo, "", target), []):
        if (item.get("lat") is not None and legacy["lat"] is not None
                and distance(item["lat"], item["lon"], legacy["lat"], legacy["lon"]) <= 2_000):
            return legacy, "название и близкие координаты"
    if item.get("lat") is None:
        return None, None
    developer = resolve(item.get("developer"))[0]
    cell = spatial_cell(item["lat"], item["lon"])
    candidates = [plot for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                  for plot in spatial.get((item_geo, cell[0] + dy, cell[1] + dx), [])]
    near = [p for p in candidates
            if distance(item["lat"], item["lon"], p["lat"], p["lon"]) <= NEAR_METERS]
    same = [p for p in near if developer and resolve(p["developer"])[0] == developer]
    if same:
        return same[0], "рядом и тот же застройщик"
    house = [p for p in near if same_house(item, p)]
    if house:
        return house[0], "тот же дом"
    return None, near


def market(item: dict) -> str:
    """«На ЦИАН, Яндексе: строится, сдача IV кв. 2027». Старые выгрузки без источников — как раньше."""
    where = item.get("sources") or "ЦИАН"
    return f"На площадках ({where}): {item['status']}"


def apply_match(conn, row, item: dict, keys: list[str]) -> None:
    fields = json.loads(row["fields"])
    fields["market"] = market(item)
    if item.get("url") and not fields.get("cian_url") and "cian.ru" in item["url"]:   # прошлые ссылки не затираем
        fields["cian_url"] = item["url"]
    if item.get("deadline"):
        fields["deadline"] = item["deadline"]
    if item.get("price"):
        fields["price"] = item["price"]
    if item.get("city"):
        fields["city"] = item["city"]
        fields["city_key"] = name_key(item["city"])
    exact = bool(short_address(item) or item.get("lat") is not None)
    if exact:
        fields["verification"] = {
            "status": "verified", "method": "auto",
            "reason": "объект сопоставлен со справочниками площадок и точным адресом",
        }
    if row["source"] == "domrf" and (item.get("source") or "cian") == "domrf":
        types = set(item["types"])
    else:
        types = set(json.loads(row["types"])) | set(item["types"])
    types -= {"land"}
    if types & {"flats", "apartments", "hotels", "offices", "retail", "venues"}:
        types -= {"other_commercial"}
    # стадию меняем только по известному сроку: сдан — «сдан», строится — не ниже «продаж».
    # ЖК без срока (done=True как «не добавлять») стадию участка не трогает.
    if item.get("built"):
        stage = "commissioned"
    elif item["done"]:
        stage = row["stage"]
    else:
        stage = max(row["stage"], "sales", key=STAGES.index)
    conn.execute(
        """UPDATE plots SET object_name = coalesce(object_name, ?), name_status = 'named',
               developer = coalesce(developer, ?), fields = ?, types = ?, stage = ?,
               geo = coalesce(?, geo), verified = CASE WHEN ? THEN 1 ELSE verified END WHERE id = ?""",
        (item["name"], item.get("developer"), json.dumps(fields, ensure_ascii=False),
         json.dumps(sorted(types)), stage, item.get("geo"), exact, row["id"]),
    )
    # Для собственных записей ДОМ.РФ обновляем связку «бренд / юрлицо» при каждом снимке.
    if row["source"] == "domrf" and (item.get("source") or "cian") == "domrf":
        conn.execute("UPDATE plots SET developer = ? WHERE id = ?", (item.get("developer"), row["id"]))
    if item.get("lat") is not None and row["precision"] != "manual":
        conn.execute("UPDATE plots SET lat = ?, lon = ?, precision = 'cian' WHERE id = ?",
                     (item["lat"], item["lon"], row["id"]))
    for key in keys:
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (key, row["id"]))


def insert_object(conn, item: dict, keys: list[str]) -> None:
    today = datetime.now(timezone.utc).isoformat(timespec="seconds")
    fields = {"market": market(item)}
    if item.get("city"):
        fields["city"] = item["city"]
        fields["city_key"] = name_key(item["city"])
    if item.get("url") and "cian.ru" in item["url"]:
        fields["cian_url"] = item["url"]
    for name in ("deadline", "price"):
        if item.get(name):
            fields[name] = item[name]
    source = item.get("source") or "cian"
    plot_id = conn.execute(
        """INSERT INTO plots (key, zu_name, object_name, name_status, developer, geo, address, district, lat, lon,
                              precision, types, stage, fields, summary, source, verified, first_seen, last_seen)
           VALUES (?, ?, ?, 'named', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
        (f"{source}-{item['id']}", short_address(item) or item["name"], item["name"], item.get("developer"),
         item.get("geo") or "r77", item.get("address"), item.get("district"), item["lat"], item["lon"],
         item.get("precision") or source, json.dumps(item["types"]),
         "commissioned" if item.get("built") else "sales", json.dumps(fields, ensure_ascii=False), item["status"], source, today, today),
    ).lastrowid
    for key in keys:
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (key, plot_id))


def run(conn, items: list[dict]) -> dict:
    result = {"matched": 0, "added": 0, "no_coords": 0, "skipped_done": 0, "review": []}
    plots = conn.execute("SELECT * FROM plots WHERE source != 'cian' OR verified = 0").fetchall()
    plots_by_name = defaultdict(list)
    spatial = defaultdict(list)
    for plot in plots:
        plot_fields = json.loads(plot["fields"])
        plot_city = plot_fields.get("city_key") or name_key(plot_fields.get("city") or "")
        if plot["object_name"]:
            plots_by_name[(plot["geo"], plot_city, name_key(plot["object_name"]))].append(plot)
        if plot["lat"] is not None:
            cell = spatial_cell(plot["lat"], plot["lon"])
            spatial[(plot["geo"], cell[0], cell[1])].append(plot)
    for item in items:
        item["developer"] = developer_name(item.get("developer"))
        keys = [f"name:{name_key(item['name'])}"]
        if short_address(item):
            keys.append(plot_key(short_address(item)))
        # тот же ЖК мог прийти из прошлой выгрузки ЦИАН под тем же ID
        source = item.get("source") or "cian"
        row = conn.execute("SELECT * FROM plots WHERE key = ?", (f"{source}-{item['id']}",)).fetchone()
        reason = f"тот же ID {source}"
        if row is None:
            row, reason = find_match(conn, item, plots_by_name, spatial)
        if row is not None:
            if row["source"] in {"cian", "domrf"} or not row["verified"]:
                apply_match(conn, row, item, keys)
            result["matched"] += 1
            log.info("совпало (%s): %s -> %s", reason, item["name"], row["zu_name"])
            continue
        if item["done"]:
            result["skipped_done"] += 1
        elif item.get("lat") is None:
            result["no_coords"] += 1
        else:
            insert_object(conn, item, keys)
            result["added"] += 1
            for plot in reason or []:
                result["review"].append(f"{item['name']} ({item.get('developer')}) рядом с {plot['zu_name']} "
                                         f"({plot['developer']})")
    conn.commit()
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    items = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    conn = db.connect()
    try:
        result = run(conn, items)
    finally:
        conn.close()
    review = result.pop("review")
    print(result)
    print(f"рядом, но без склейки: {len(review)}")
    print("\n".join(f"- {line}" for line in review))


if __name__ == "__main__":
    main()
