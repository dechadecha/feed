"""Скачивает лоты из суточной выгрузки ГИС Торги в JSON Lines."""

import argparse
import json
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests


DATASET = "https://torgi.gov.ru/new/opendata/7710568760-notice/"


def fetch_json(session, url):
    with session.get(url, timeout=(10, 45), allow_redirects=False) as response:
        if response.status_code != 200:
            raise RuntimeError(f"ГИС Торги вернула HTTP {response.status_code}: {url}")
        return response.json()


def iter_lots(session, day):
    end = day + timedelta(days=1)
    index_url = f"{DATASET}data-{day:%Y%m%d}T0000-{end:%Y%m%d}T0000-structure-20220101.json"
    seen = set()
    for entry in fetch_json(session, index_url)["listObjects"]:
        if entry.get("documentType") != "notice":
            continue
        url = urljoin(index_url, entry["href"])
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc) != ("https", "torgi.gov.ru") or not parts.path.startswith(
            "/new/opendata/7710568760-notice/docs/"
        ):
            raise ValueError(f"Неожиданный адрес документа: {url}")
        if url in seen:
            continue
        seen.add(url)
        time.sleep(0.25)
        notice = fetch_json(session, url)["exportObject"]["structuredObject"]["notice"]
        lots = notice["lots"]
        if not isinstance(lots, list):
            raise ValueError(f"Ожидался список лотов: {url}")
        for lot in lots:
            yield {"source_url": url, "lot": lot}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat, help="Сутки выгрузки, ГГГГ-ММ-ДД")
    parser.add_argument("output", type=Path, help="Путь к файлу JSONL")
    args = parser.parse_args()
    temporary_path = None
    try:
        # Старый файл остаётся доступен, пока новая выгрузка не скачалась целиком.
        with requests.Session() as session, tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=args.output.parent, delete=False
        ) as output:
            temporary_path = Path(output.name)
            for record in iter_lots(session, args.day):
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
        temporary_path.replace(args.output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
