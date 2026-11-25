"""Раз в сутки: лист «Библиотека_данных» из таблицы конкурентного анализа -> parser_import.

Таблица задаётся в окружении: PARSER_SHEET_ID (и при желании PARSER_SHEET_NAME).
Доступ: ключ сервисного аккаунта, добавленного в таблицу (PARSER_SA_FILE, по умолчанию
/etc/feed-platform/parser-sa.json). Без ключа — лист, открытый по ссылке на просмотр.
Если данные не поменялись с прошлого раза, импорт не запускается.
"""
import csv
import hashlib
import io
import json
import logging
import os
import sys
from urllib.parse import quote

import httpx

from . import config, db, parser_import

log = logging.getLogger("parser_sync")


SA_FILE = os.getenv("PARSER_SA_FILE", "/etc/feed-platform/parser-sa.json")


def fetch_api(sheet_id: str, sheet: str) -> list[dict]:
    """Через сервисный аккаунт: Sheets API, только чтение."""
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_file(
        SA_FILE, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    creds.refresh(Request())
    r = httpx.get(f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/{quote(sheet)}",
                  headers={"Authorization": f"Bearer {creds.token}"}, timeout=60)
    r.raise_for_status()
    values = r.json().get("values") or []
    if not values or "Проект" not in values[0]:
        raise RuntimeError("в листе нет колонки «Проект»")
    head = values[0]
    return [dict(zip(head, row + [""] * (len(head) - len(row)))) for row in values[1:]]


def fetch(sheet_id: str, sheet: str) -> list[dict]:
    if os.path.exists(SA_FILE):
        return fetch_api(sheet_id, sheet)
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&sheet={quote(sheet)}"
    r = httpx.get(url, timeout=60, follow_redirects=True)
    if r.status_code != 200 or "text/csv" not in r.headers.get("content-type", ""):
        raise RuntimeError(f"таблица не отдалась ({r.status_code}): открой лист по ссылке на просмотр")
    rows = list(csv.DictReader(io.StringIO(r.text)))
    if not rows or "Проект" not in rows[0]:
        raise RuntimeError("в листе нет колонки «Проект»")
    return rows


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sheet_id = os.getenv("PARSER_SHEET_ID")
    if not sheet_id:
        sys.exit("нет PARSER_SHEET_ID")
    rows = fetch(sheet_id, os.getenv("PARSER_SHEET_NAME", "Библиотека_данных"))
    path = config.DATA_DIR / "parser_library.json"
    data = json.dumps(rows, ensure_ascii=False)
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if "--force" not in sys.argv and hashlib.sha1(data.encode()).digest() == hashlib.sha1(old.encode()).digest():
        log.info("данные парсера не менялись (%s строк)", len(rows))
        return
    path.write_text(data, encoding="utf-8")
    result = parser_import.run(db.connect(), rows)
    missing = result.pop("not_found")
    (config.DATA_DIR / "parser_unmatched.txt").write_text("\n".join(missing), encoding="utf-8")
    log.info("итог: %s, не нашлись на карте: %s", result, len(missing))


if __name__ == "__main__":
    main()
