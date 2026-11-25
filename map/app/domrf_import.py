"""Сопоставление актуальной list-выгрузки ЕИСЖС с карточками карты.

По умолчанию только считает результат. ``--apply`` обновляет базу. Автоматически
подтверждаются только однозначные совпадения по названию вместе с координатами/
застройщиком либо по точному адресу. Координаты ЕИСЖС заменяют приблизительный пин.
"""
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from . import db
from .normalize import developer_key, name_key, name_keys, plot_key


def distance(a_lat, a_lon, b_lat, b_lon) -> float | None:
    if None in (a_lat, a_lon, b_lat, b_lon):
        return None
    dy = (float(a_lat) - float(b_lat)) * 111_320
    dx = (float(a_lon) - float(b_lon)) * 111_320 * math.cos(math.radians(float(a_lat)))
    return math.hypot(dx, dy)


def address_keys(*values: str | None) -> set[str]:
    out = set()
    for value in values:
        parts = [part.strip() for part in (value or "").split(",") if part.strip()]
        for start in range(max(0, len(parts) - 3), len(parts)):
            key = plot_key(", ".join(parts[start:]))
            if len(key) >= 5:
                out.add(key)
    return out


def group_rows(payload: dict) -> list[dict]:
    groups = {}
    for item in payload["rows"]:
        key = name_key(item.get("objCommercNm"))
        if not key:
            key = f"id:{item.get('objId')}"
        group = groups.setdefault(key, {"key": key, "items": [], "names": set(), "developers": set(),
                                         "addresses": set(), "lat": [], "lon": []})
        group["items"].append(item)
        if item.get("objCommercNm"):
            group["names"].add(item["objCommercNm"].strip())
        developer = item.get("developer") or {}
        if developer.get("shortName"):
            group["developers"].add(developer["shortName"].strip())
        group["addresses"] |= address_keys(item.get("objAddr"), item.get("shortAddr"))
        if item.get("latitude") is not None and item.get("longitude") is not None:
            group["lat"].append(float(item["latitude"]))
            group["lon"].append(float(item["longitude"]))
    for group in groups.values():
        group["latitude"] = sum(group["lat"]) / len(group["lat"]) if group["lat"] else None
        group["longitude"] = sum(group["lon"]) / len(group["lon"]) if group["lon"] else None
    return list(groups.values())


def evidence(plot, group) -> dict:
    plot_names = name_keys(plot["object_name"])
    same_name = group["key"] in plot_names
    same_address = bool(address_keys(plot["zu_name"], plot["address"]) & group["addresses"])
    dist = distance(plot["lat"], plot["lon"], group["latitude"], group["longitude"])
    plot_dev = developer_key(plot["developer"])
    same_developer = bool(plot_dev and any(
        plot_dev == developer_key(value) or plot_dev in developer_key(value) or developer_key(value) in plot_dev
        for value in group["developers"] if developer_key(value)
    ))
    accepted = same_address or (same_name and ((dist is not None and dist <= 500) or same_developer))
    score = 80 * same_address + 60 * same_name + 20 * same_developer
    if dist is not None:
        score += 50 if dist <= 100 else 35 if dist <= 300 else 20 if dist <= 500 else 0
    return {"accepted": accepted, "score": score, "name": same_name, "address": same_address,
            "developer": same_developer, "distance": round(dist) if dist is not None else None}


def official_block(group: dict, asof: str) -> dict:
    items = group["items"]
    deadlines = [item["objReady100PercDt"] for item in items if item.get("objReady100PercDt")]
    floors = [item["objFloorMax"] for item in items if item.get("objFloorMax") is not None]
    return {
        "ids": sorted({item.get("objId") for item in items if item.get("objId") is not None}),
        "name": sorted(group["names"], key=len)[0] if group["names"] else None,
        "developers": sorted(group["developers"]),
        "addresses": sorted({item.get("shortAddr") or item.get("objAddr") for item in items
                             if item.get("shortAddr") or item.get("objAddr")}),
        "deadline": max(deadlines) if deadlines else None,
        "flats": sum(int(item.get("objElemLivingCnt") or 0) for item in items),
        "floors": max(floors) if floors else None,
        "buildings": len(items), "asof": asof,
    }


def run(conn, payload: dict, apply: bool = False) -> dict:
    groups = group_rows(payload)
    by_name = defaultdict(list)
    by_address = defaultdict(list)
    for group in groups:
        by_name[group["key"]].append(group)
        for key in group["addresses"]:
            by_address[key].append(group)
    plots = conn.execute("SELECT * FROM plots WHERE hidden = 0").fetchall()
    result = {"plots": len(plots), "official_objects": payload["count"], "matched": 0,
              "newly_verified": 0, "coordinates_improved": 0, "ambiguous": 0, "examples": []}
    for plot in plots:
        candidates = {}
        for key in name_keys(plot["object_name"]):
            for group in by_name.get(key, []):
                candidates[group["key"]] = group
        for key in address_keys(plot["zu_name"], plot["address"]):
            for group in by_address.get(key, []):
                candidates[group["key"]] = group
        if plot["lat"] is not None:
            for group in groups:
                dist = distance(plot["lat"], plot["lon"], group["latitude"], group["longitude"])
                if dist is not None and dist <= 300:
                    candidates[group["key"]] = group
        ranked = sorted(((evidence(plot, group), group) for group in candidates.values()),
                        key=lambda pair: pair[0]["score"], reverse=True)
        accepted = [pair for pair in ranked if pair[0]["accepted"]]
        if not accepted:
            continue
        if len(accepted) > 1 and accepted[0][0]["score"] == accepted[1][0]["score"]:
            result["ambiguous"] += 1
            continue
        proof, group = accepted[0]
        result["matched"] += 1
        if not plot["verified"]:
            result["newly_verified"] += 1
        improve = (plot["precision"] in ("none", "street", "near") and group["latitude"] is not None)
        if improve:
            result["coordinates_improved"] += 1
        if len(result["examples"]) < 20 and (not plot["verified"] or improve):
            result["examples"].append({"id": plot["id"], "map": plot["object_name"] or plot["zu_name"],
                                       "domrf": official_block(group, payload["asof"])["name"], **proof})
        if not apply:
            continue
        fields = json.loads(plot["fields"])
        fields["domrf"] = official_block(group, payload["asof"])
        fields["verification"] = {"status": "verified", "method": "auto", "source": "domrf",
                                  "reason": "объект однозначно сопоставлен с актуальной ЕИСЖС/наш.дом.рф",
                                  "checked_at": payload["asof"]}
        params = [json.dumps(fields, ensure_ascii=False), plot["id"]]
        conn.execute("UPDATE plots SET fields = ?, verified = 1 WHERE id = ?", params)
        if improve:
            conn.execute("UPDATE plots SET lat = ?, lon = ?, precision = 'domrf' WHERE id = ?",
                         (group["latitude"], group["longitude"], plot["id"]))
    if apply:
        conn.commit()
    return result


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("укажи JSON-выгрузку ДОМ.РФ")
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    result = run(db.connect(), payload, "--apply" in sys.argv)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
