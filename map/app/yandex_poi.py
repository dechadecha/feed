"""Кэширует брендированные логотипы POI Яндекс.Карт локально.

Запросы выполняются только для московских брендов без логотипа, по одному
представительному проекту на бренд. Стандартные HTTPS_PROXY/ALL_PROXY позволяют
направить весь проход через отдельный SOCKS-туннель.
"""
import argparse
import hashlib
import http.cookiejar
import json
import logging
import os
import re
import time
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote

import httpx

from . import db
from .cian_import import distance
from .developers import _brand_key, resolve
from .normalize import name_key

log = logging.getLogger("yandex_poi")
OUT = Path(__file__).parent / "static" / "logos" / "poi"
MANIFEST = OUT / "manifest.json"
STATE_MARKER = '<script type="application/json" class="state-view">'


def state_items(html: str) -> list[dict]:
    """Достаёт результаты поиска из серверного JSON страницы Яндекс.Карт."""
    start = html.find(STATE_MARKER)
    if start < 0:
        return []
    start += len(STATE_MARKER)
    end = html.find("</script>", start)
    if end < 0:
        return []
    state = json.loads(html[start:end])
    stack = state.get("stack") or []
    return ((stack[0].get("results") or {}).get("items") or []) if stack else []


def logo_template(item: dict) -> str | None:
    return ((item.get("businessImages") or {}).get("logo") or {}).get("urlTemplate")


def similarity(left: str | None, right: str | None) -> float:
    return SequenceMatcher(None, name_key(left or ""), name_key(right or "")).ratio()


def choose(items: list[dict], project: dict) -> dict | None:
    """Не принимает одноимённый POI из другого конца города или чужой бренд."""
    ranked = []
    for item in items:
        if not logo_template(item) or len(item.get("coordinates") or []) != 2:
            continue
        lon, lat = item["coordinates"]
        meters = distance(project["lat"], project["lon"], lat, lon)
        if meters > 8_000:
            continue
        chain = (item.get("chain") or {}).get("name")
        brand_score = similarity(project["brand"], chain)
        title_score = similarity(project["object_name"], item.get("title"))
        if max(brand_score, title_score) < 0.35:
            continue
        ranked.append((brand_score * 3 + title_score * 2 - meters / 8_000, item))
    return max(ranked, default=(None, None), key=lambda pair: pair[0])[1]


def candidates(conn) -> list[dict]:
    grouped = {}
    for row in conn.execute("""SELECT * FROM plots WHERE hidden=0 AND geo='r77'
                               AND lat IS NOT NULL AND lon IS NOT NULL"""):
        raw = (row["developer"] or "").partition(" / ")[0].strip()
        if not raw or raw.casefold() in {"неизвестно", "нет данных", "домрф", "дом.рф"} or resolve(raw)[1]:
            continue
        key = _brand_key(raw)
        entry = grouped.setdefault(key, {"brand": raw, "count": 0, "object_name": row["object_name"] or row["zu_name"],
                                         "lat": row["lat"], "lon": row["lon"]})
        entry["count"] += 1
        # Проект с явным названием обычно даёт Яндексу более точный результат.
        if row["object_name"] and not entry.get("object_name"):
            entry.update(object_name=row["object_name"], lat=row["lat"], lon=row["lon"])
    return sorted(grouped.values(), key=lambda row: (-row["count"], row["brand"]))


def load_cookies(path: str | None) -> http.cookiejar.MozillaCookieJar | None:
    if not path:
        return None
    jar = http.cookiejar.MozillaCookieJar(path)
    jar.load(ignore_discard=True, ignore_expires=True)
    return jar


def save_manifest(rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    temp = MANIFEST.with_suffix(".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(MANIFEST)


def run(limit: int, delay: float, cookies: str | None) -> dict:
    existing = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else []
    known = {alias for row in existing for alias in row.get("aliases", [])}
    conn = db.connect()
    todo = [row for row in candidates(conn) if _brand_key(row["brand"]) not in known][:limit]
    conn.close()
    stats = {"candidates": len(todo), "saved": 0, "not_found": 0, "errors": 0, "blocked": False}
    consecutive_forbidden = 0
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}
    with httpx.Client(headers=headers, cookies=load_cookies(cookies), follow_redirects=True, timeout=45) as client:
        for number, project in enumerate(todo, 1):
            query = f"ЖК {project['object_name']} {project['brand']} Москва"
            url = f"https://yandex.ru/maps/213/moscow/search/{quote(query, safe='')}/?ll={project['lon']}%2C{project['lat']}&z=15"
            try:
                response = client.get(url)
                if response.status_code == 403:
                    consecutive_forbidden += 1
                    stats["errors"] += 1
                    log.warning("%d/%d Яндекс отказал: %s", number, len(todo), project["brand"])
                    if consecutive_forbidden >= 3:
                        stats["blocked"] = True
                        log.warning("три отказа подряд — проход остановлен")
                        break
                    time.sleep(delay)
                    continue
                response.raise_for_status()
                consecutive_forbidden = 0
                item = choose(state_items(response.text), project)
                if not item:
                    stats["not_found"] += 1
                    log.info("%d/%d нет точного POI: %s", number, len(todo), project["brand"])
                    time.sleep(delay)
                    continue
                image = client.get(logo_template(item).replace("%s", "orig"))
                image.raise_for_status()
                mime = image.headers.get("content-type", "").split(";", 1)[0]
                suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/svg+xml": ".svg"}.get(mime)
                if not suffix or not 100 < len(image.content) < 2_000_000:
                    raise ValueError(f"неподходящий логотип: {mime}, {len(image.content)} байт")
                filename = hashlib.sha1(_brand_key(project["brand"]).encode()).hexdigest()[:16] + suffix
                OUT.mkdir(parents=True, exist_ok=True)
                (OUT / filename).write_bytes(image.content)
                chain = (item.get("chain") or {}).get("name") or project["brand"]
                aliases = sorted({_brand_key(project["brand"]), _brand_key(chain)})
                existing.append({"name": chain, "aliases": aliases, "file": filename,
                                 "yandex_business_id": item.get("id"), "updated": date.today().isoformat()})
                known.update(aliases)
                save_manifest(existing)
                stats["saved"] += 1
                log.info("%d/%d сохранён: %s", number, len(todo), chain)
            except (httpx.HTTPError, ValueError, json.JSONDecodeError) as error:
                stats["errors"] += 1
                log.warning("%d/%d ошибка %s: %s", number, len(todo), project["brand"], error)
            time.sleep(delay)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--delay", type=float, default=2.5)
    parser.add_argument("--cookies", default=os.getenv("YANDEX_COOKIE_FILE"),
                        help="локальный Netscape cookie-файл; в Git не попадает")
    parser.add_argument("--list", action="store_true", help="только показать кандидатов без сетевых запросов")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.list:
        conn = db.connect()
        print(json.dumps(candidates(conn)[:args.limit], ensure_ascii=False, indent=2))
        return
    print(json.dumps(run(args.limit, args.delay, args.cookies), ensure_ascii=False))


if __name__ == "__main__":
    main()
