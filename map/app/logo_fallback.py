"""Локальные логотипы застройщиков с их сайтов."""
import hashlib, json, os, re
from pathlib import Path
from urllib.parse import urljoin
import httpx
from . import db
from .developers import _brand_key

OUT = Path(__file__).parent / "static" / "logos" / "developers"
LLM_BUDGET_USD = float(os.getenv("LOGO_LLM_BUDGET_USD", "15"))

def run(limit=1000):
    OUT.mkdir(parents=True, exist_ok=True)
    conn = db.connect()
    rows = conn.execute("SELECT developer, fields FROM plots WHERE hidden=0 AND developer IS NOT NULL").fetchall()
    candidates = {}
    for row in rows:
        site = json.loads(row["fields"] or "{}").get("site_url")
        if site and site.startswith(("http://", "https://")):
            brand = row["developer"].split(" / ", 1)[0]
            candidates.setdefault(_brand_key(brand), (brand, site))
    manifest, saved, uncertain, failed = [], 0, [], []
    with httpx.Client(timeout=8, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for key, (brand, site) in list(candidates.items())[:limit]:
            try:
                page = client.get(site)
                page.raise_for_status()
                # Сначала берём явный og:image. Favicon используем только как запасной вариант.
                match = re.search(r'''<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)''', page.text, re.I)
                source_kind = "og:image" if match else "favicon"
                response = client.get(urljoin(str(page.url), match.group(1) if match else "/favicon.ico"))
                response.raise_for_status()
                if not response.content or len(response.content) > 2_000_000:
                    continue
                suffix = ".svg" if "svg" in response.headers.get("content-type", "") else ".png"
                filename = hashlib.sha1(key.encode()).hexdigest()[:16] + suffix
                (OUT / filename).write_bytes(response.content)
                manifest.append({"name": brand, "aliases": [key], "file": filename, "source": site})
                if source_kind == "favicon" or response.headers.get("content-type", "").lower().startswith("image/x-icon"):
                    uncertain.append({"name": brand, "site": site, "file": filename, "reason": source_kind})
                saved += 1
            except (httpx.HTTPError, ValueError) as exc:
                failed.append({"name": brand, "site": site, "error": type(exc).__name__})
                continue
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    review = OUT / "logo_review.json"
    review.write_text(json.dumps({"budget_usd": LLM_BUDGET_USD, "items": uncertain}, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    (OUT / "logo_failures.json").write_text(json.dumps(failed, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    return {"candidates": len(candidates), "saved": saved, "uncertain": len(uncertain), "failed": len(failed), "llm_budget_usd": LLM_BUDGET_USD, "review_file": str(review)}

if __name__ == "__main__":
    print(run())
