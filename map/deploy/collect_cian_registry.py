"""Собирает реестр коттеджных посёлков из региональных каталогов Циана."""
import asyncio
import json
import re
import sys
import hashlib
import asyncio
from pathlib import Path
from bs4 import BeautifulSoup
import browser

BASE = "https://www.cian.ru"
SLUGS = {
    "Московская область": "moskovskaya-oblast",
    "Ленинградская область": "leningradskaya-oblast",
    "Краснодарский край": "krasnodarskiy-kray",
    "Ростовская область": "rostovskaya-oblast",
    "Санкт-Петербург": "sankt-peterburg",
    "Татарстан": "respublika-tatarstan",
    "Свердловская область": "sverdlovskaya-oblast",
    "Новосибирская область": "novosibirskaya-oblast",
    "Нижегородская область": "nizhegorodskaya-oblast",
    "Самарская область": "samarskaya-oblast",
    "Воронежская область": "voronezhskaya-oblast",
    "Пермский край": "permskiy-kray",
    "Красноярский край": "krasnoyarskiy-kray",
    "Челябинская область": "chelyabinskaya-oblast",
    "Башкортостан": "respublika-bashkortostan",
    "Тюменская область": "tyumenskaya-oblast",
    "Крым": "respublika-krym",
    "Калининградская область": "kaliningradskaya-oblast",
}
HOSTS = {
    "Краснодарский край": "krasnodar.cian.ru",
    "Ростовская область": "rostov.cian.ru",
    "Ленинградская область": "spb.cian.ru",
    "Санкт-Петербург": "spb.cian.ru",
    "Татарстан": "kazan.cian.ru",
    "Свердловская область": "ekaterinburg.cian.ru",
    "Новосибирская область": "novosibirsk.cian.ru",
    "Нижегородская область": "nizhniy-novgorod.cian.ru",
    "Самарская область": "samara.cian.ru",
    "Воронежская область": "voronezh.cian.ru",
    "Пермский край": "perm.cian.ru",
    "Красноярский край": "krasnoyarsk.cian.ru",
    "Челябинская область": "chelyabinsk.cian.ru",
    "Башкортостан": "ufa.cian.ru",
    "Тюменская область": "tyumen.cian.ru",
    "Крым": "simferopol.cian.ru",
    "Калининградская область": "kaliningrad.cian.ru",
}

async def main():
    output = Path(sys.argv[1])
    stats_output = output.with_name(output.stem + "_stats.json")
    found = {}
    stats = []
    for region, slug in SLUGS.items():
        host = HOSTS.get(region, "www.cian.ru")
        root = f"https://{host}/kottedzhnye-poselki-{slug}/"
        record = {"region": region, "url": root, "status": "error", "pages": 0, "added": 0}
        try:
            count = 0
            for page in range(1, 101):
                url = root if page == 1 else f"{root}?p={page}"
                html = await asyncio.wait_for(
                    browser.fetch_page(url, wait_selector="h1", timeout=15000),
                    timeout=90,
                )
                record["pages"] = page
                soup = BeautifulSoup(html, "html.parser")
                anchors = soup.select("a[aria-label*=коттедж]")
                if not anchors:
                    record["status"] = "no_more_pages" if page > 1 else "empty"
                    break
                fingerprint = hashlib.sha256(
                    "|".join(a.get("href", "") for a in anchors).encode()
                ).hexdigest()
                if record.get("fingerprint") == fingerprint:
                    record["status"] = "repeated_page"
                    break
                record["fingerprint"] = fingerprint
                before = len(found)
                for anchor in anchors:
                    href = anchor.get("href", "")
                    if not href.startswith("/kottedzhnyj-poselok-"):
                        continue
                    project_id = href.rstrip("/").rsplit("-", 1)[-1]
                    found[project_id] = {
                        "id": project_id,
                        "name": anchor.get_text(" ", strip=True),
                        "url": f"https://{host}{href}",
                        "region": region,
                        "source": "cian_catalog",
                    }
                count += len(found) - before
                if len(anchors) < 20:
                    record["status"] = "complete"
                    break
            else:
                record["status"] = "page_limit"
            print(region, count, flush=True)
        except Exception as error:
            message = str(error)
            if isinstance(error, asyncio.TimeoutError):
                record["status"] = "timeout"
                record["error"] = "регион не ответил за 90 секунд"
            else:
                record["status"] = "blocked" if any(x in message.lower() for x in ("captcha", "waf", "403", "response_code_failure")) else "error"
                record["error"] = message[:300]
            print(region, "ERROR", type(error).__name__, str(error)[:120], flush=True)
        record["added"] = count
        record.pop("fingerprint", None)
        stats.append(record)
    output.write_text(json.dumps(list(found.values()), ensure_ascii=False, indent=2), encoding="utf-8")
    stats_output.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print("TOTAL", len(found), flush=True)

if __name__ == "__main__":
    asyncio.run(main())
