import asyncio, json, re
from bs4 import BeautifulSoup
import browser

BASE = "https://www.cian.ru"
CATALOG = BASE + "/kottedzhnye-poselki-moskovskaya-oblast/"

async def fetch(url):
    return await browser.fetch_page(url, wait_selector="h1", timeout=45000, block_scripts=False)

async def main():
    html = await fetch(CATALOG)
    soup = BeautifulSoup(html, "html.parser")
    urls = []
    for anchor in soup.select("a[aria-label*=коттедж]"):
        href = anchor.get("href", "")
        if href.startswith("/kottedzhnyj-poselok-") and href not in urls:
            urls.append(href)
    result = []
    for number, href in enumerate(urls, 1):
        try:
            page = await fetch(BASE + href)
            detail = BeautifulSoup(page, "html.parser")
            heading = detail.find("h1") or detail.find("title")
            name = heading.get_text(" ", strip=True) if heading else href
            photos = []
            for image in detail.select("img[src]"):
                source = image.get("src", "")
                if "cdn-p.cian" in source and source not in photos:
                    photos.append(source)
            listings = {}
            for anchor in detail.select("a[href]"):
                url = anchor.get("href", "")
                if "cian.ru/sale/" in url and re.search(r"/\d+/?$", url):
                    listings[url] = {"url": url, "title": anchor.get_text(" ", strip=True)[:240]}
            result.append({
                "id": href.rstrip("/").rsplit("-", 1)[-1],
                "name": name,
                "url": BASE + href,
                "photos": photos[:8],
                "listings": list(listings.values()),
            })
            print(f"{number}/{len(urls)} {name} listings={len(listings)}", flush=True)
        except Exception as error:
            print(f"ERROR {number} {href} {type(error).__name__}: {error}", flush=True)
    print(json.dumps(result, ensure_ascii=False))

if __name__ == "__main__":
    asyncio.run(main())
