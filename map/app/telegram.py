"""Сбор постов из публичного превью канала t.me/s/<канал>."""
import html
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import config

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; competitor-map/1.0)"}
_POST_SPLIT = re.compile(r'(?=<div class="tgme_widget_message_wrap)')
_TEXT = re.compile(
    r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>\s*'
    r'(?:<div class="tgme_widget_message_(?:footer|reply|link)|<div class="message_media|</div>)',
    re.S,
)


def parse_page(page: str, channel: str) -> list[dict]:
    posts = []
    for block in _POST_SPLIT.split(page):
        post_id = re.search(rf'data-post="{re.escape(channel)}/(\d+)"', block)
        date = re.search(r'<time[^>]*datetime="([^"]+)"', block)
        text = _TEXT.search(block)
        if not (post_id and date and text):
            continue
        body = re.sub(r"<br\s*/?>", "\n", text.group(1))
        body = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
        if body:
            posts.append({"id": int(post_id.group(1)), "date": date.group(1), "text": body})
    return posts


def fetch_posts(known_ids: set[int], days: int, channel: str | None = None, deep: bool = False) -> list[dict]:
    """Идёт от свежих постов к старым, пока не дойдёт до известных или до границы по дате.
    deep — не останавливаться на известных: глубина сбора выросла, надо догрузить старые посты."""
    channel = channel or config.TG_CHANNEL
    border = datetime.now(timezone.utc) - timedelta(days=days)
    found: dict[int, dict] = {}
    before = None
    with httpx.Client(headers=_HEADERS, timeout=30, follow_redirects=True) as client:
        while True:
            url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
            response = client.get(url)
            response.raise_for_status()
            page = parse_page(response.text, channel)
            if not page:
                break
            new = [p for p in page if p["id"] not in known_ids]
            found.update({p["id"]: p for p in new})
            oldest = min(page, key=lambda p: p["id"])
            if not new and known_ids and not deep:
                break
            if datetime.fromisoformat(oldest["date"]) < border:
                break
            before = oldest["id"]
            time.sleep(1)
    return [p for p in found.values() if datetime.fromisoformat(p["date"]) >= border]
