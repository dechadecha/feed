"""Собирает безопасный переносимый seed-пакет карты."""
import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FORBIDDEN = [
    re.compile(rb"-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----"),
    re.compile(rb"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(rb"(?i)(?:password|secret|token)\s*[=:]\s*[^\s,;]{8,}"),
    # Номера секций вроде «1.4.01.3» встречаются в адресах и не являются IP.
    # Ищем IP только в сетевом контексте.
    re.compile(rb"(?i)(?:https?|socks5?)://(?:\d{1,3}\.){3}\d{1,3}"),
    re.compile(rb"(?i)(?:server|host|ip)\s*[=:]\s*(?:\d{1,3}\.){3}\d{1,3}"),
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--domrf", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "map-seed"
        root.mkdir()
        target_db = root / "map.db"
        source = sqlite3.connect(args.db)
        target = sqlite3.connect(target_db)
        source.backup(target)
        target.execute("UPDATE plots SET notes = NULL")
        target.commit()
        target.execute("VACUUM")
        target.close(); source.close()
        shutil.copy2(args.domrf, root / "domrf_russia.json")
        shutil.copy2(args.audit, root / "market_domrf_audit.json")
        manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "files": {}}
        for path in sorted(root.glob("*")):
            if path.name != "manifest.json":
                manifest["files"][path.name] = {"size": path.stat().st_size, "sha256": sha256(path)}
        (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        for path in root.glob("*"):
            data = path.read_bytes()
            for pattern in FORBIDDEN:
                if pattern.search(data):
                    raise SystemExit(f"пакет не создан: подозрительные данные в {path.name}")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(args.output, "w:gz") as archive:
            archive.add(root, arcname="map-seed")
    print(json.dumps({"output": str(args.output), "sha256": sha256(args.output),
                      "size": args.output.stat().st_size}, ensure_ascii=False))


if __name__ == "__main__":
    main()
