"""SQLite: посты канала, участки и события по ним."""
import gzip
import json
import os
import sqlite3
import time

from . import config
from .developers import resolve

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL,
    text TEXT NOT NULL,
    extracted_by TEXT
);
CREATE TABLE IF NOT EXISTS plots (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    zu_name TEXT NOT NULL,
    object_name TEXT,
    name_status TEXT NOT NULL DEFAULT 'none',
    developer TEXT,
    geo TEXT NOT NULL DEFAULT 'moscow',
    address TEXT,
    district TEXT,
    lat REAL,
    lon REAL,
    precision TEXT NOT NULL DEFAULT 'none',
    types TEXT NOT NULL DEFAULT '[]',
    stage TEXT NOT NULL DEFAULT 'rumor',
    fields TEXT NOT NULL DEFAULT '{}',
    summary TEXT,
    notes TEXT,
    source TEXT NOT NULL DEFAULT 'rules',
    verified INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS aliases (
    key TEXT PRIMARY KEY,
    plot_id INTEGER NOT NULL REFERENCES plots(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    plot_id INTEGER NOT NULL REFERENCES plots(id) ON DELETE CASCADE,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    date TEXT NOT NULL,
    stage TEXT,
    summary TEXT,
    UNIQUE (plot_id, post_id)
);
CREATE TABLE IF NOT EXISTS geocache (
    query TEXT PRIMARY KEY,
    response TEXT NOT NULL
);
"""


def _restore_seed() -> None:
    """На новом сервере разворачивает базу из снимка. Сайт и сборщик могут стартовать одновременно."""
    if config.DB_PATH.exists() or not config.SEED_PATH.exists():
        return
    lock = config.DATA_DIR / ".restoring"
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        for _ in range(150):
            if not lock.exists():
                break
            time.sleep(0.2)
        return
    try:
        temporary = config.DB_PATH.with_suffix(".tmp")
        temporary.write_bytes(gzip.decompress(config.SEED_PATH.read_bytes()))
        os.replace(temporary, config.DB_PATH)
    finally:
        lock.unlink()


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _restore_seed()
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(plots)")}
    if "source" not in columns:
        conn.execute("ALTER TABLE plots ADD COLUMN source TEXT NOT NULL DEFAULT 'rules'")
    if "geo" not in columns:
        # До появления географии карта содержала только Москву и область.
        conn.execute("ALTER TABLE plots ADD COLUMN geo TEXT NOT NULL DEFAULT 'moscow'")
    return conn


def plot_to_dict(row: sqlite3.Row) -> dict:
    plot = dict(row)
    plot["types"] = json.loads(plot["types"])
    plot["fields"] = json.loads(plot["fields"])
    plot["verified"] = bool(plot["verified"])
    plot["hidden"] = bool(plot["hidden"])
    # «Брусника / СЗ Брусника-Москва»: бренд для фильтра и логотипа, юрлицо через косую черту
    raw = plot["developer"] or ""
    brand_raw, sep, legal = raw.partition(" / ")
    brand, plot["logo"] = resolve(brand_raw or None)
    if brand and not sep and brand != raw and raw.upper().startswith("СЗ"):
        legal = raw                        # СЗ из реестра брендов: «СЗ Брусника-М» -> «Брусника / СЗ Брусника-М»
    plot["brand"] = brand
    plot["developer"] = f"{brand} / {legal}" if brand and legal and legal != brand else brand
    return plot
