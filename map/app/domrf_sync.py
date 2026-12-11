"""Безопасная выгрузка списочного API ЕИСЖС/наш.дом.рф для Москвы и МО.

WAF пропускает API только из браузерной сессии. Скрипт принимает Netscape cookie-файл,
открывает официальный каталог в обычном Chrome и делает 14 небольших same-origin запросов
по 500 записей. Детальные карточки объектов не обходятся.

Запуск локально (Chrome и playwright уже должны быть установлены):
    python -m app.domrf_sync путь_к_cookies.txt
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config

BASE = "https://xn--80az8a.xn--d1aqf.xn--p1ai"
CATALOG = f"{BASE}/новостройки/строящиеся/москва/"
API = "/сервисы/api/kn/object"
REGIONS = (77, 50)
LIMIT = 500


def read_netscape_cookies(path: Path) -> list[dict]:
    cookies = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        if not raw or (raw.startswith("#") and not raw.startswith("#HttpOnly_")):
            continue
        if raw.startswith("#HttpOnly_"):
            raw = raw[len("#HttpOnly_"):]
        parts = raw.split("\t")
        if len(parts) < 7:
            continue
        domain, _, cookie_path, secure, expires, name, value = parts[:7]
        item = {"name": name, "value": value, "domain": domain,
                "path": cookie_path or "/", "secure": secure.upper() == "TRUE"}
        if expires.isdigit() and int(expires) > 0:
            item["expires"] = int(expires)
        cookies.append(item)
    if not cookies:
        raise RuntimeError("cookie-файл пуст или имеет неизвестный формат")
    return cookies


def collect(cookie_file: Path, output: Path) -> dict:
    from playwright.sync_api import sync_playwright

    browser_path = os.getenv("DOMRF_BROWSER_PATH", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    resume = os.getenv("DOMRF_RESUME") == "1" and output.exists()
    saved = json.loads(output.read_text(encoding="utf-8")) if resume else {}
    rows = saved.get("rows", [])
    totals = saved.get("regions", {})
    with sync_playwright() as playwright:
        interactive = os.getenv("DOMRF_INTERACTIVE") == "1"
        context = playwright.chromium.launch_persistent_context(
            "", executable_path=browser_path, headless=False, locale="ru-RU",
            args=["--disable-blink-features=AutomationControlled",
                  "--window-position=80,80" if interactive else "--window-position=-2000,0"],
        )
        try:
            context.add_cookies(read_netscape_cookies(cookie_file))
            page = context.pages[0]
            response = page.goto(CATALOG, wait_until="domcontentloaded", timeout=60_000)
            if interactive:
                # Пользователь может один раз пройти WAF в открывшемся Chrome.
                deadline = time.time() + 120
                while time.time() < deadline and "новострой" not in page.title().lower():
                    page.wait_for_timeout(2_000)
            if not response or response.status != 200 or "новострой" not in page.title().lower():
                raise RuntimeError("браузер не прошёл WAF: обнови cookies из открытого сайта")
            regions = tuple(int(value) for value in os.getenv("DOMRF_REGIONS", "77,50").split(",") if value.strip())
            for region in regions:
                if str(region) in totals:
                    print(f"регион {region}: уже сохранён ({totals[str(region)]})", flush=True)
                    continue
                offset = 0
                expected = None
                while expected is None or offset < expected:
                    result = page.evaluate(
                        """async ({api, offset, limit, region}) => {
                          const query = new URLSearchParams({offset, limit, sortField: 'objPublDt',
                            sortType: 'desc', place: region});
                          const response = await fetch(`${api}?${query}`);
                          const text = await response.text();
                          if (!response.ok) throw new Error(`HTTP ${response.status}: ${text.slice(0, 120)}`);
                          return JSON.parse(text);
                        }""",
                        {"api": API, "offset": offset, "limit": LIMIT, "region": region},
                    )
                    if str(result.get("errcode")) != "0" or not result.get("data"):
                        raise RuntimeError(f"ЕИСЖС вернула ошибку для региона {region}: {result.get('errcode')}")
                    batch = result["data"].get("list") or []
                    expected = int(result["data"].get("total") or 0)
                    rows.extend(batch)
                    offset += len(batch)
                    print(f"регион {region}: {min(offset, expected)} из {expected}", flush=True)
                    if not batch and offset < expected:
                        raise RuntimeError(f"пустая страница региона {region} на offset={offset}")
                    time.sleep(1.5)
                totals[str(region)] = expected
                # После каждого региона сохраняем контрольную точку: длинный
                # всероссийский прогон можно безопасно продолжить после WAF/сети.
                checkpoint = {"asof": datetime.now(timezone.utc).date().isoformat(), "regions": totals,
                              "count": len(rows), "rows": rows}
                temp = output.with_suffix(output.suffix + ".tmp")
                output.parent.mkdir(parents=True, exist_ok=True)
                temp.write_text(json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8")
                temp.replace(output)
        finally:
            context.close()
    if len(rows) != sum(totals.values()):
        raise RuntimeError(f"неполная выгрузка: получено {len(rows)}, ожидалось {sum(totals.values())}")
    payload = {"asof": datetime.now(timezone.utc).date().isoformat(), "regions": totals,
               "count": len(rows), "rows": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {"output": str(output), "count": len(rows), "regions": totals}


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("укажи Netscape cookie-файл")
    output = Path(sys.argv[2]) if len(sys.argv) > 2 else config.DATA_DIR / "domrf_moscow_mo.json"
    print(collect(Path(sys.argv[1]), output))


if __name__ == "__main__":
    main()
