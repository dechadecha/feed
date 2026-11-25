"""Сбор постов -> разбор -> участки -> координаты. Запуск: python -m app.pipeline [--loop]."""
from datetime import datetime, timedelta, timezone
import json
import logging
import sys
import time

import httpx

from . import config, db, geocode, telegram, verification
from .extract import LimitReached, extract, mentions_address
from .normalize import STAGES, name_key, plot_key

log = logging.getLogger("pipeline")
_BACKLOG_PAUSE_HOURS = 1


def collect(conn) -> int:
    known = {row["id"] for row in conn.execute("SELECT id FROM posts")}
    oldest = conn.execute("SELECT min(date) FROM posts").fetchone()[0]
    border = (datetime.now(timezone.utc) - timedelta(days=config.COLLECT_DAYS - 2)).isoformat()
    posts = telegram.fetch_posts(known, config.COLLECT_DAYS, deep=bool(oldest and oldest > border))
    conn.executemany("INSERT OR IGNORE INTO posts (id, date, text) VALUES (:id, :date, :text)", posts)
    conn.commit()
    return len(posts)


def _find_plot(conn, keys: list[str]):
    for key in keys:
        row = conn.execute(
            "SELECT p.* FROM plots p JOIN aliases a ON a.plot_id = p.id WHERE a.key = ?", (key,)
        ).fetchone()
        if row:
            return row
    return None


def _merge(row, obj: dict, date: str, method: str) -> tuple:
    """Новые данные дополняют участок; при конфликте побеждает более свежий пост.

    Первый разбор через LLM полностью заменяет то, что нашли правила.
    """
    if row["source"] == "rules" and method == "llm":
        return (obj["object_name"], obj["name_status"], obj["developer"], json.dumps(obj["types"]),
                obj["stage"], json.dumps(obj["fields"], ensure_ascii=False), obj["summary"], method)
    newer = date >= row["last_seen"]
    old_fields = json.loads(row["fields"])
    fields = {**old_fields, **obj["fields"]} if newer else {**obj["fields"], **old_fields}
    types = sorted(set(json.loads(row["types"])) | set(obj["types"]))
    if len(types) > 1 and "land" in types:
        types.remove("land")
    stage = max(row["stage"], obj["stage"], key=STAGES.index)
    take_name = obj["object_name"] and (newer or not row["object_name"])
    take_developer = obj["developer"] and (newer or not row["developer"])
    return (
        obj["object_name"] if take_name else row["object_name"],
        obj["name_status"] if take_name else row["name_status"],
        obj["developer"] if take_developer else row["developer"],
        json.dumps(types),
        stage,
        json.dumps(fields, ensure_ascii=False),
        obj["summary"] if newer and obj["summary"] else row["summary"],
        row["source"],
    )


def upsert_object(conn, obj: dict, post: dict, method: str = "rules") -> int:
    names = [obj["zu_name"], *obj["aliases"], obj.get("street_full")]
    keys = list(dict.fromkeys(plot_key(a) for a in names if a))
    date = post["date"]
    # Проект с ЦИАН мог получить адрес иначе, поэтому ищем и по названию.
    by_name = [f"name:{name_key(obj['object_name'])}"] if obj["object_name"] else []
    row = _find_plot(conn, keys + by_name)
    if row is None:
        plot_id = conn.execute(
            """INSERT INTO plots (key, zu_name, object_name, name_status, developer, types, stage,
                                  fields, summary, address, first_seen, last_seen, source)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (keys[0], obj["zu_name"], obj["object_name"], obj["name_status"], obj["developer"],
             json.dumps(obj["types"]), obj["stage"], json.dumps(obj["fields"], ensure_ascii=False),
             obj["summary"], obj.get("street_full"), date, date, method),
        ).lastrowid
    else:
        plot_id = row["id"]
        verification_info = json.loads(row["fields"]).get("verification") or {}
        # Автоматически подтверждённые карточки продолжаем обновлять новыми постами.
        # Карточку, которую подтвердил редактор, не перезаписываем.
        if not row["verified"] or verification_info.get("method") == "auto":
            conn.execute(
                """UPDATE plots SET object_name = ?, name_status = ?, developer = ?, types = ?, stage = ?,
                       fields = ?, summary = ?, source = ? WHERE id = ?""",
                (*_merge(row, obj, date, method), plot_id),
            )
        conn.execute(
            "UPDATE plots SET first_seen = min(first_seen, ?), last_seen = max(last_seen, ?) WHERE id = ?",
            (date, date, plot_id),
        )
    for key in keys:
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?, ?)", (key, plot_id))
    conn.execute(
        "INSERT OR REPLACE INTO events (plot_id, post_id, date, stage, summary) VALUES (?, ?, ?, ?, ?)",
        (plot_id, post["id"], date, obj["stage"], obj["summary"]),
    )
    return plot_id


def _forget_rule_events(conn, post_id: int) -> None:
    """Убирает из поста находки правил: LLM мог понять, что это не объект."""
    conn.execute(
        """DELETE FROM events WHERE post_id = ? AND plot_id IN
           (SELECT id FROM plots WHERE source = 'rules' AND verified = 0)""",
        (post_id,),
    )


def _drop_orphans(conn) -> None:
    conn.execute(
        """DELETE FROM plots WHERE verified = 0 AND source = 'rules'
           AND id NOT IN (SELECT plot_id FROM events)"""
    )


def process(conn) -> bool:
    """Разбирает посты, свежие первыми. Возвращает True, если из-за лимита что-то осталось на потом."""
    condition = "extracted_by IS NULL" + (" OR extracted_by = 'rules'" if config.LLM_API_KEY else "")
    posts = conn.execute(f"SELECT * FROM posts WHERE {condition} ORDER BY id DESC").fetchall()
    log.info("постов к разбору: %s", len(posts))
    for post in posts:
        if config.LLM_API_KEY and not mentions_address(post["text"]):
            conn.execute("UPDATE posts SET extracted_by = 'skipped' WHERE id = ?", (post["id"],))
            conn.commit()
            continue
        try:
            objects, method = extract(post["text"])
        except LimitReached:
            log.info("лимит LLM исчерпан, продолжу позже")
            return True
        except (httpx.HTTPError, ValueError, KeyError) as error:
            log.warning("пост %s не разобран: %s", post["id"], error)
            time.sleep(5)
            continue
        if method == "llm":
            _forget_rule_events(conn, post["id"])
        for obj in objects:
            upsert_object(conn, obj, dict(post), method)
        _drop_orphans(conn)
        conn.execute("UPDATE posts SET extracted_by = ? WHERE id = ?", (method, post["id"]))
        conn.commit()
    return False


def locate(conn) -> int:
    rows = conn.execute("SELECT * FROM plots WHERE lat IS NULL AND verified = 0").fetchall()
    found = 0
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=30) as client:
        for row in rows:
            try:
                point = geocode.geocode(conn, client, row["zu_name"], row["address"])
            except httpx.HTTPError as error:
                log.warning("геокодер: %s: %s", row["zu_name"], error)
                continue
            if point["precision"] == "none":
                continue
            conn.execute(
                "UPDATE plots SET lat = ?, lon = ?, precision = ?, district = ?, address = ? WHERE id = ?",
                (point["lat"], point["lon"], point["precision"], point["district"], point["address"], row["id"]),
            )
            conn.commit()
            found += 1
    return found


def run_once() -> bool:
    conn = db.connect()
    try:
        log.info("новых постов: %s", collect(conn))
        backlog = process(conn)
        log.info("найдены координаты: %s", locate(conn))
        log.info("автопроверка: %s", verification.run(conn))
        return backlog
    finally:
        conn.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    loop = "--loop" in sys.argv
    while True:
        backlog = False
        try:
            backlog = run_once()
        except httpx.HTTPError as error:
            log.error("сбор не удался: %s", error)
            if not loop:
                sys.exit(1)
        if not loop:
            return
        time.sleep((_BACKLOG_PAUSE_HOURS if backlog else config.COLLECT_EVERY_HOURS) * 3600)


if __name__ == "__main__":
    main()
