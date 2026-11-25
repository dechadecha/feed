"""Автоматическое подтверждение карточек по уже собранным доказательствам.

Подтверждаем только точные случаи, согласованные для карты:
- адрес геокодирован до конкретного дома;
- карточка сопоставлена со справочником ЦИАН/Яндекса/Авито и получила точный адрес;
- координаты поставлены редактором вручную.

Приблизительные точки по улице или рядом не подтверждаем. Их сначала повторно
геокодирует ``app.maintenance``, а справочники площадок перепроверяет
``app.market_feed``.
"""
import json
import logging
from datetime import datetime, timezone

from . import db

log = logging.getLogger("verification")
TRUSTED_PRECISION = {
    "house": "адрес определён с точностью до дома",
    "cian": "объект сопоставлен со справочниками площадок и точным адресом",
    "manual": "координаты подтверждены редактором",
}


def run(conn) -> dict:
    result = {"checked": 0, "verified": 0, "remaining": 0}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = conn.execute("SELECT * FROM plots WHERE hidden = 0 AND verified = 0").fetchall()
    result["checked"] = len(rows)
    for row in rows:
        reason = TRUSTED_PRECISION.get(row["precision"])
        if not reason:
            continue
        fields = json.loads(row["fields"])
        fields["verification"] = {
            "status": "verified", "method": "auto", "reason": reason, "checked_at": now,
        }
        conn.execute("UPDATE plots SET verified = 1, fields = ? WHERE id = ?",
                     (json.dumps(fields, ensure_ascii=False), row["id"]))
        result["verified"] += 1
    conn.commit()
    result["remaining"] = conn.execute(
        "SELECT count(*) FROM plots WHERE hidden = 0 AND verified = 0").fetchone()[0]
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conn = db.connect()
    try:
        log.info("итог: %s", run(conn))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
