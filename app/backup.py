"""Снимок базы в seed/map.db.gz. С него новый сервер стартует сразу с данными."""
import gzip
import os
import sqlite3
import tempfile
from pathlib import Path

from . import config


def make_snapshot() -> int:
    """Делает согласованную копию работающей базы и возвращает размер снимка."""
    config.SEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "copy.db"
        source = sqlite3.connect(config.DB_PATH, timeout=30)
        target = sqlite3.connect(copy)
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")
        target.close()
        source.close()
        # mtime=0: если данные не менялись, снимок выйдет тем же и коммита не будет.
        packed = gzip.compress(copy.read_bytes(), mtime=0)
    temporary = config.SEED_PATH.with_suffix(".tmp")
    temporary.write_bytes(packed)
    os.replace(temporary, config.SEED_PATH)
    return len(packed)


if __name__ == "__main__":
    print(f"снимок базы: {make_snapshot() // 1024} КБ")
