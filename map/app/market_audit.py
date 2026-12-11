"""Сопоставление каталогов площадок с корпусами из списочного API ДОМ.РФ."""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path


STOP = {"жк", "жилой", "комплекс", "дом", "квартал", "апарт", "отель", "резиденции",
        "жилые", "дома", "многофункциональный", "мфк", "клубный"}


def norm(value: str | None) -> str:
    text = (value or "").lower().replace("ё", "е")
    text = re.sub(r"[«»\"'()]", " ", text)
    words = re.findall(r"[а-яa-z0-9]+", text)
    return " ".join(word for word in words if word not in STOP)


def address_tokens(value: str | None) -> set[str]:
    words = re.findall(r"[а-яa-z0-9]+", (value or "").lower().replace("ё", "е"))
    noise = {"россия", "санкт", "петербург", "свердловская", "ленинградская", "область",
             "район", "город", "улица", "проспект", "шоссе", "переулок", "проезд", "дом"}
    return {word for word in words if word not in noise and (len(word) >= 3 or word.isdigit())}


def geo_of(row: dict) -> str | None:
    code = int(row.get("rpdRegionCd") or 0)
    if code in (78, 47):
        return "spb"
    address = f"{row.get('shortAddr') or ''} {row.get('objAddr') or ''}"
    if code == 66 and "екатеринбург" in address.lower():
        return "ekb"
    if code == 54:
        return "nsk"
    if code == 16:
        return "kzn"
    if code == 52:
        return "nn"
    return None


def group_domrf(rows: list[dict]) -> list[dict]:
    groups = {}
    for row in rows:
        geo = geo_of(row)
        name = (row.get("objCommercNm") or "").strip()
        key_name = norm(name)
        if not geo or not key_name:
            continue
        developer = row.get("developer") or {}
        # ДОМ.РФ хранит корпуса одного ЖК отдельными строками, иногда на разных
        # юридических лицах. Для аудита каталога это всё один проект.
        key = (geo, key_name)
        group = groups.setdefault(key, {"geo": geo, "name": name, "name_key": key_name,
                                        "developers": set(), "rows": []})
        if developer.get("shortName"):
            group["developers"].add(developer["shortName"])
        group["rows"].append(row)
        group.setdefault("address_tokens", set()).update(
            address_tokens(f"{row.get('shortAddr') or ''} {row.get('objAddr') or ''}"))
    for group in groups.values():
        dates = [row.get("objReady100PercDt") for row in group["rows"] if row.get("objReady100PercDt")]
        statuses = Counter(row.get("siteStatus") or "неизвестно" for row in group["rows"])
        group["deadline"] = max(dates) if dates else None
        group["statuses"] = dict(statuses)
        group["active"] = statuses.get("Строящиеся", 0) > 0
        group["building_count"] = len(group["rows"])
        group["developers"] = sorted(group["developers"])
        points = [(float(row["latitude"]), float(row["longitude"])) for row in group["rows"]
                  if row.get("latitude") is not None and row.get("longitude") is not None]
        group["latitude"] = sum(point[0] for point in points) / len(points) if points else None
        group["longitude"] = sum(point[1] for point in points) / len(points) if points else None
    return list(groups.values())


def choose_match(item: dict, candidates: list[dict]) -> tuple[dict | None, str | None, float]:
    wanted = norm(item.get("name"))
    exact = [group for group in candidates if group["name_key"] == wanted]
    if len(exact) == 1:
        return exact[0], "exact", 1.0
    # Короткие и общие названия вроде «Уют» автоматически по похожести не склеиваем.
    if len(wanted) < 7:
        return None, None, 0.0
    scored = sorted(((SequenceMatcher(None, wanted, group["name_key"]).ratio(), group)
                     for group in candidates), reverse=True, key=lambda pair: pair[0])
    if not scored or scored[0][0] < 0.90 or (len(scored) > 1 and scored[0][0] - scored[1][0] < 0.06):
        wanted_address = address_tokens(item.get("address"))
        if len(wanted_address) >= 2:
            address_scored = []
            for group in candidates:
                common = wanted_address & group["address_tokens"]
                score = len(common) / len(wanted_address | group["address_tokens"])
                name_score = SequenceMatcher(None, wanted, group["name_key"]).ratio()
                address_scored.append((score, len(common), name_score, group))
            address_scored.sort(reverse=True, key=lambda value: (value[0], value[1]))
            best = address_scored[0]
            second = address_scored[1] if len(address_scored) > 1 else (0, 0, 0, None)
            if best[1] >= 2 and best[0] >= 0.55 and best[2] >= 0.55 and best[0] - second[0] >= 0.12:
                return best[3], "address_review", best[0]
        return None, None, scored[0][0] if scored else 0.0
    return scored[0][1], "fuzzy", scored[0][0]


def run(catalog_path: Path, domrf_path: Path, output_path: Path) -> dict:
    items = json.loads(catalog_path.read_text(encoding="utf-8"))["items"]
    domrf = json.loads(domrf_path.read_text(encoding="utf-8"))
    groups = group_domrf(domrf["rows"])
    by_geo = defaultdict(list)
    for group in groups:
        by_geo[group["geo"]].append(group)

    rows = []
    for item in items:
        if item.get("geo") not in {"spb", "ekb", "nsk", "kzn", "nn"}:
            continue
        match, method, score = choose_match(item, by_geo[item["geo"]])
        sources = [value.strip() for value in (item.get("sources") or "").split(",") if value.strip()]
        rows.append({
            "geo": item["geo"], "catalog_name": item.get("name"), "sources": ", ".join(sources),
            "source_count": len(sources), "catalog_deadline": item.get("deadline"),
            "catalog_status": item.get("status"), "catalog_excluded": bool(item.get("done")),
            "domrf_name": match["name"] if match else None, "domrf_match": method,
            "domrf_score": round(score, 3), "domrf_deadline": match["deadline"] if match else None,
            "domrf_active": match["active"] if match else None,
            "domrf_statuses": match["statuses"] if match else None,
            "domrf_buildings": match["building_count"] if match else None,
            "domrf_lat": match["latitude"] if match else None,
            "domrf_lon": match["longitude"] if match else None,
        })

    summary = {}
    for geo in ("spb", "ekb", "nsk", "kzn", "nn"):
        selected = [row for row in rows if row["geo"] == geo]
        matched = [row for row in selected if row["domrf_match"] in {"exact", "fuzzy"}]
        address_review = [row for row in selected if row["domrf_match"] == "address_review"]
        single = [row for row in selected if row["source_count"] == 1]
        summary[geo] = {
            "catalog_projects": len(selected), "single_source": len(single),
            "without_catalog_deadline": sum(not row["catalog_deadline"] for row in selected),
            "matched_domrf": len(matched),
            "address_review_candidates": len(address_review),
            "matched_domrf_active": sum(row["domrf_active"] is True for row in matched),
            "single_source_matched_domrf": sum(row["domrf_match"] in {"exact", "fuzzy"} for row in single),
            "single_source_active_domrf": sum(row["domrf_match"] in {"exact", "fuzzy"}
                                               and row["domrf_active"] is True for row in single),
        }
    payload = {"catalog_generated_at": json.loads(catalog_path.read_text(encoding="utf-8"))["generated_at"],
               "domrf_asof": domrf.get("asof"), "summary": summary, "rows": rows}
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    csv_path = output_path.with_suffix(".csv")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=[key for key in rows[0] if key != "domrf_statuses"], delimiter=";")
        writer.writeheader()
        writer.writerows({key: value for key, value in row.items() if key != "domrf_statuses"} for row in rows)
    return {"output": str(output_path), "csv": str(csv_path), "summary": summary,
            "domrf_project_groups": {geo: len(values) for geo, values in by_geo.items()}}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("catalog", type=Path)
    parser.add_argument("domrf", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.catalog, args.domrf, args.output), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
