import asyncio
import json
import sys

import browser
import village_parser


async def main():
    url = sys.argv[1]
    html = await browser.fetch_page(url, wait_selector="h1", timeout=45000, block_scripts=False)
    for key in ("latitude", "longitude", "lat", "lng", "mapPoint", "coordinates"):
        print(key, html.lower().count(key.lower()))
    parsed = village_parser.parse_village_page(html, sys.argv[2], url)
    print(json.dumps({"bytes": len(html), "parsed": parsed}, ensure_ascii=False))


asyncio.run(main())
