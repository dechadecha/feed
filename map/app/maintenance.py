"""Разовое обслуживание базы: python -m app.maintenance.

Склеивает дубли, заново ищет неточные адреса и отмечает проекты, найденные в реестре застройщиков.
Записи, проверенные человеком, координаты и данные не меняют.
"""
import json
import logging
import re
import sys

import httpx

from . import config, db, geocode
from .normalize import STAGES, name_key, plot_key

log = logging.getLogger("maintenance")
REGISTRY_PATH = config.ROOT / "seed" / "registry_moscow.json"


def _merge_into(conn, keep, other) -> None:
    """Переносит на основной участок события, адреса и всё, чего у него ещё нет."""
    conn.execute("UPDATE OR IGNORE events SET plot_id = ? WHERE plot_id = ?", (keep["id"], other["id"]))
    conn.execute("UPDATE aliases SET plot_id = ? WHERE plot_id = ?", (keep["id"], other["id"]))
    fields = {**json.loads(other["fields"]), **json.loads(keep["fields"])}
    types = sorted(set(json.loads(keep["types"])) | set(json.loads(other["types"])))
    if len(types) > 1 and "land" in types:
        types.remove("land")
    conn.execute(
        """UPDATE plots SET object_name = coalesce(object_name, ?), developer = coalesce(developer, ?),
               fields = ?, types = ?, stage = ?, first_seen = min(first_seen, ?), last_seen = max(last_seen, ?)
           WHERE id = ?""",
        (other["object_name"], other["developer"], json.dumps(fields, ensure_ascii=False), json.dumps(types),
         max(keep["stage"], other["stage"], key=STAGES.index), other["first_seen"], other["last_seen"], keep["id"]),
    )
    conn.execute("DELETE FROM plots WHERE id = ?", (other["id"],))


def merge_duplicates(conn) -> int:
    groups: dict[str, list] = {}
    for row in conn.execute("SELECT * FROM plots ORDER BY verified DESC, id"):
        groups.setdefault(plot_key(row["zu_name"]), []).append(row)
    merged = 0
    for rows in groups.values():
        for other in rows[1:]:
            _merge_into(conn, rows[0], other)
            merged += 1
    for key, rows in groups.items():
        conn.execute("UPDATE plots SET key = ? WHERE id = ?", (key, rows[0]["id"]))
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (key, rows[0]["id"]))
    conn.commit()
    return merged


def merge_same_name(conn, meters: int = 500) -> list[str]:
    """Один ЖК под русским и английским названием («Ракурс» и «Rakurs») или из разных источников.

    Склеиваем записи с одинаковым ключом названия, если они не дальше meters друг от друга
    (или у одной нет координат). Две проверенные вручную записи не трогаем. Основной остаётся
    проверенная, затем из канала, затем самая старая.
    """
    from .cian_import import distance
    from .normalize import name_keys
    rows = conn.execute("SELECT * FROM plots WHERE hidden = 0 AND object_name IS NOT NULL").fetchall()
    rows = sorted(rows, key=lambda r: (-r["verified"], r["source"] == "cian", r["id"]))
    # группы по любому из ключей названия (целиком, без скобок, в скобках), через общий корень
    parent = {r["id"]: r["id"] for r in rows}
    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    first: dict[str, int] = {}
    for row in rows:
        for k in name_keys(row["object_name"]):
            if k in first:
                a, b = root(first[k]), root(row["id"])
                if a != b:
                    parent[b] = a
            else:
                first[k] = row["id"]
    groups: dict[int, list] = {}
    for row in rows:
        groups.setdefault(root(row["id"]), []).append(row)
    merged = []
    for items in groups.values():
        keep = items[0]
        key = name_key(keep["object_name"])
        for other in items[1:]:
            keep_verification = json.loads(keep["fields"]).get("verification") or {}
            other_verification = json.loads(other["fields"]).get("verification") or {}
            keep_manual = keep["verified"] and keep_verification.get("method") != "auto" and keep["source"] != "cian"
            other_manual = other["verified"] and other_verification.get("method") != "auto" and other["source"] != "cian"
            if keep_manual and other_manual:
                continue
            far = (keep["lat"] is not None and other["lat"] is not None
                   and distance(keep["lat"], keep["lon"], other["lat"], other["lon"]) > meters)
            if far:
                continue
            if keep["lat"] is None or other["lat"] is None:
                same_address = plot_key(keep["zu_name"]) == plot_key(other["zu_name"])
                same_developer = (keep["developer"] and other["developer"]
                                  and keep["developer"].lower() == other["developer"].lower())
                if not same_address and not same_developer:
                    continue
            _merge_into(conn, keep, other)
            keep = conn.execute("SELECT * FROM plots WHERE id = ?", (keep["id"],)).fetchone()
            merged.append(f"{other['object_name']} -> {keep['object_name']}")
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (f"name:{key}", keep["id"]))
    conn.commit()
    return merged


def tidy_developers(conn) -> dict:
    """«Специализированный застройщик» -> «СЗ», без ООО/АО и кавычек; одинаковые после этого
    названия получают одно написание (самое частое, при равенстве — не капслоком)."""
    from collections import Counter
    from .normalize import developer_key, developer_name
    rows = conn.execute("SELECT id, developer FROM plots WHERE developer IS NOT NULL").fetchall()
    variants: dict[str, Counter] = {}
    for r in rows:
        variants.setdefault(developer_key(r["developer"]), Counter())[developer_name(r["developer"])] += 1
    best = {k: max(c.items(), key=lambda kv: (kv[1], not kv[0].isupper()))[0] for k, c in variants.items() if k}
    # СЗ, в названии которого есть бренд с карты: «СЗ Брусника-Москва» -> «Брусника / СЗ Брусника-Москва»
    from .developers import resolve
    brands = {}
    for name in set(best.values()):
        if not name.upper().startswith("СЗ") and " / " not in name and len(developer_key(name)) >= 4:
            brands[developer_key(name)] = name.split(" / ")[0]
    def with_brand(name):
        if not name or " / " in name or not name.upper().startswith("СЗ") or resolve(name)[0] != name:
            return name                   # не СЗ, уже с брендом или бренд знает реестр (его покажет карта сама)
        # бренд должен совпасть с первыми словами названия СЗ целиком: «Гранель» -> «СЗ Гранель Инвест»,
        # но не «Капель+» -> «СЗ Капельский» и не «Север» -> «СЗ Северо-Восток»
        words = lambda t: re.findall(r"[а-яa-z0-9]+", t.lower().replace("ё", "е"))
        tail = words(name)[1:]
        hits = [b for b in brands.values() if words(b) and tail[:len(words(b))] == words(b)]
        return f"{max(hits, key=len)} / {name}" if hits else name
    best = {k: with_brand(v) for k, v in best.items()}
    changed = 0
    for r in rows:
        name = best.get(developer_key(r["developer"]))
        if name and name != r["developer"]:
            conn.execute("UPDATE plots SET developer = ? WHERE id = ?", (name, r["id"]))
            changed += 1
    conn.commit()
    return {"было написаний": len({r["developer"] for r in rows}), "стало": len(set(best.values())), "исправлено записей": changed}


def relocate(conn) -> dict:
    rows = conn.execute(
        "SELECT * FROM plots WHERE verified = 0 AND precision IN ('street', 'near', 'none') ORDER BY id"
    ).fetchall()
    result = {"house": 0, "near": 0, "street": 0, "none": 0}
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=70) as client:
        for row in rows:
            point = geocode.geocode(conn, client, row["zu_name"])
            if point["precision"] == "none" and row["address"]:
                point = geocode.geocode(conn, client, row["zu_name"], row["address"])
            result[point["precision"]] += 1
            if point["precision"] != "none":
                conn.execute(
                    "UPDATE plots SET lat = ?, lon = ?, precision = ?, district = ?, address = ? WHERE id = ?",
                    (point["lat"], point["lon"], point["precision"], point["district"], point["address"], row["id"]),
                )
            elif not geocode.same_ordinal(row["zu_name"], row["address"] or ""):
                # Пин стоял на чужой улице: лучше без пина, чем с ошибкой.
                conn.execute("UPDATE plots SET lat = NULL, lon = NULL, precision = 'none' WHERE id = ?", (row["id"],))
            conn.commit()
            log.info("%s: %s", row["zu_name"], point["precision"])
    return result


def mark_registry(conn) -> int:
    """Отмечает проекты, которые уже есть в реестре. Совпадением считается только точное название."""
    if not REGISTRY_PATH.exists():
        return 0
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    by_name = {item["key"]: item for item in registry["objects"]}
    marked = 0
    for row in conn.execute("SELECT * FROM plots WHERE hidden = 0 AND object_name IS NOT NULL").fetchall():
        item = by_name.get(name_key(row["object_name"]))
        if not item:
            continue
        fields = json.loads(row["fields"])
        fields["market"] = f"В реестре застройщиков: {item['name']}, на {registry['asof']}"
        fields["domrf"] = {
            "name": item["name"], "developer": item["developer"], "address": item["district"],
            "deadline": item["deadline"], "flats": item["flats"], "buildings": item["buildings"],
            "asof": registry["asof"],
        }
        fields.setdefault("verification", {
            "status": "verified", "method": "auto", "source": "domrf",
            "reason": "точное название найдено в выгрузке ЕИСЖС/наш.дом.рф",
            "checked_at": registry["asof"],
        })
        fields.setdefault("deadline", item["deadline"])
        if item["flats"]:
            fields.setdefault("flats", str(item["flats"]))
        stage = max(row["stage"], "construction", key=STAGES.index)
        conn.execute(
            "UPDATE plots SET fields = ?, stage = ?, verified = 1 WHERE id = ?",
            (json.dumps(fields, ensure_ascii=False), stage, row["id"]),
        )
        marked += 1
    conn.commit()
    return marked


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    conn = db.connect()
    if "--developers" in sys.argv:   # только названия застройщиков
        log.info("застройщики: %s", tidy_developers(conn))
        return
    if "--names" in sys.argv:        # только склейка одинаковых названий (рус/англ), без поиска координат
        merged = merge_same_name(conn)
        for line in merged:
            log.info("склеено: %s", line)
        log.info("склеено по названию: %s", len(merged))
        return
    if "--registry" in sys.argv:     # только официальная выгрузка ЕИСЖС, без геокодирования
        log.info("отмечено по реестру: %s", mark_registry(conn))
        return
    try:
        log.info("склеено дублей: %s", merge_duplicates(conn))
        log.info("отмечено по реестру: %s", mark_registry(conn))
        log.info("координаты: %s", relocate(conn))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
