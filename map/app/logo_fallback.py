"""Локальные логотипы застройщиков с их сайтов."""
import hashlib, json, re
from pathlib import Path
from urllib.parse import urljoin
import httpx
from . import db
from .developers import _brand_key

OUT = Path(__file__).parent / "static" / "logos" / "developers"

def run(limit=100):
    OUT.mkdir(parents=True, exist_ok=True)
    conn = db.connect()
    rows = conn.execute("SELECT developer, fields FROM plots WHERE hidden=0 AND developer IS NOT NULL").fetchall()
    candidates = {}
    for row in rows:
        site = json.loads(row["fields"] or "{}").get("site_url")
        if site and site.startswith(("http://", "https://")):
            brand = row["developer"].split(" / ", 1)[0]
            candidates.setdefault(_brand_key(brand), (brand, site))
    manifest, saved = [], 0
    with httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for key, (brand, site) in list(candidates.items())[:limit]:
            try:
                page = client.get(site)
                page.raise_for_status()
                match = re.search(r'''<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)''', page.text, re.I)
                response = client.get(urljoin(str(page.url), match.group(1) if match else "/favicon.ico"))
                response.raise_for_status()
                if not response.content or len(response.content) > 2_000_000:
                    continue
                suffix = ".svg" if "svg" in response.headers.get("content-type", "") else ".png"
                filename = hashlib.sha1(key.encode()).hexdigest()[:16] + suffix
                (OUT / filename).write_bytes(response.content)
                manifest.append({"name": brand, "aliases": [key], "file": filename, "source": site})
                saved += 1
            except (httpx.HTTPError, ValueError):
                continue
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    return {"candidates": len(candidates), "saved": saved}

if __name__ == "__main__":
    print(run())
