"""Данные парсера конкурентного анализа -> карта: лоты в продаже, цены, сроки, застройщик.

Запуск: python -m app.parser_import файл.json
Файл — выгрузка листа «Библиотека_данных» из таблицы конкурентного анализа: список строк
с заголовками листа. Её собирает отдельный парсер (сам он к площадкам ходит своим способом,
карта площадки не трогает).

Сопоставление: по ссылке ЦИАН, иначе по названию ЖК. Проверенные вручную записи
получают только поле «Лоты в продаже», остальное в них не меняем.
"""
import json
import logging
import re
import sys

from . import db
from .normalize import developer_name as short_developer, name_key, name_keys

log = logging.getLogger("parser_import")


def clean_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", (url or "").strip().lower()).split("?")[0].rstrip("/")


def lots_summary(text: str) -> tuple[str, int]:
    """«Студии от 23 м², 16,9–19,4 млн ₽, 82 шт.\\n1-комнатные …» -> короткая строка и сумма лотов."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    total = sum(int(n) for n in re.findall(r"(\d+)\s*шт", text or ""))
    return "; ".join(lines)[:600], total


def developer_name(text: str) -> str | None:
    """«MR (с 2003 г., сдал 152 дома…)» -> «MR»; «Специализированный застройщик» -> «СЗ»."""
    name = re.split(r"\s*\(", (text or "").strip(), 1)[0].strip()
    return short_developer(name[:80])


def cian_slug(url: str) -> str:
    """zhk-akvilon-beside-20-i.cian.ru -> akvilon-beside-20; …zhiloy-kompleks-mangazeya-na-tulskoy-4914587 -> 4914587."""
    url = clean_url(url)
    m = re.match(r"zhk-(.+?)-i\.cian\.ru", url)
    if m:
        return m.group(1)
    m = re.search(r"-(\d{4,})$", url)
    return m.group(1) if m else ""


def out_of_area(r: dict) -> bool:
    """Карта — Москва и область: Питер и коттеджные посёлки пропускаем."""
    text = " ".join(str(v) for v in r.values())
    return bool(re.search(r"-spb-|spb\.|piter|санкт-петербург|ленинградская обл", text, re.I)
                or re.match(r"\s*(кп|коттеджный)\b", r.get("Проект") or "", re.I))


def pick(rx: str, text: str) -> str:
    m = re.search(rx, text or "")
    return m.group(1).strip() if m else ""


def extra_fields(r: dict) -> dict:
    """Что ещё полезно в карточке: условия покупки, акции, темп продаж, метро, этажность, сайт."""
    first = lambda k, n=200: (r.get(k) or "").split("\n")[0].strip()[:n]
    prices = r.get("Цены, за лот, за кв. метр")
    out = {
        "installment": first("Рассрочка"),
        "mortgage": first("Ипотека"),
        "promo": first("Текущие скидки/акции", 300),
        "metro": "; ".join((r.get("Метро, удалённость") or "").split("; ")[:3])[:200],
        "floors": first("Этажность, корпуса, очередь", 120),
        "pace": pick(r"Темп продаж:\s*([^;\n]+)", prices),
        "avg_price": pick(r"Ср\. м²:\s*([^;\n]+)", prices),
        "status": first("Статус дома — клубный, закрытая территория", 200),
        "site_url": (r.get("Сайт URL") or "").strip()[:300],
    }
    return {k: v for k, v in out.items() if v and v not in ("—", "-", "нет данных")}


def run(conn, rows: list[dict]) -> dict:
    plots = conn.execute("SELECT * FROM plots WHERE hidden = 0").fetchall()
    by_url, by_name, keys = {}, {}, []
    for p in plots:
        slug = cian_slug(json.loads(p["fields"]).get("cian_url", ""))
        if slug:
            by_url.setdefault(slug, p)
        if p["object_name"]:
            for k in name_keys(p["object_name"]):
                by_name.setdefault(k, p)
                keys.append((k, p))

    def by_part(key):
        """«Ильинка 3/8» внутри «Клубные особняки «Ильинка 3/8»»: только если такой объект один."""
        if len(key) < 6:
            return None
        hits = {p["id"]: p for k, p in keys if key in k or (len(k) >= 6 and k in key)}
        return next(iter(hits.values())) if len(hits) == 1 else None

    result = {"matched": 0, "with_lots": 0, "skipped": 0, "not_found": []}
    for r in rows:
        name = (r.get("Проект") or "").strip()
        if not name:
            continue
        if out_of_area(r):
            result["skipped"] += 1
            continue
        slug = cian_slug(r.get("ЦИАН URL") or r.get("Источник ЦИАН") or "")
        candidates = [by_name.get(k) for k in name_keys(name)]
        row = ((by_url.get(slug) if slug else None)
               or next((candidate for candidate in candidates if candidate is not None), None)
               or by_part(name_key(name)))
        if row is None:
            result["not_found"].append(name)
            continue
        fields = json.loads(row["fields"])
        for k, v in extra_fields(r).items():   # данные парсера свежее; проверенное вручную не затираем
            if not row["verified"] or not fields.get(k) or k not in ("floors", "site_url"):
                fields[k] = v
        lots, count = lots_summary(r.get("Наличие лотов в продаже", ""))
        date = (r.get("Дата обновления") or "")[:10]
        if lots:
            fields["lots"] = f"{lots} (парсер, {date})" if date else lots
        if count:
            result["with_lots"] += 1
        if not row["verified"]:
            price = (r.get("Цены, за лот, за кв. метр") or "").split("\n")[0].strip()
            if price:
                fields["price"] = price[:200]
            deadline = (r.get("Срок сдачи") or "").split("\n")[0].split("|")[0].strip()
            if deadline and not fields.get("deadline"):
                fields["deadline"] = deadline[:120]
            if r.get("ЦИАН URL") and not fields.get("cian_url"):
                fields["cian_url"] = r["ЦИАН URL"].strip()
            developer = developer_name(r.get("Застройщик"))
            conn.execute("UPDATE plots SET developer = coalesce(developer, ?) WHERE id = ?", (developer, row["id"]))
        conn.execute("UPDATE plots SET fields = ? WHERE id = ?", (json.dumps(fields, ensure_ascii=False), row["id"]))
        result["matched"] += 1
    conn.commit()
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(sys.argv[1], encoding="utf-8") as fh:
        rows = json.load(fh)
    result = run(db.connect(), rows)
    missing = result.pop("not_found")
    log.info("итог: %s, не нашлись на карте: %s", result, len(missing))
    for name in missing:
        log.info("нет на карте: %s", name)


if __name__ == "__main__":
    main()
