"""Веб-приложение: страница карты и API под общим паролем."""
import base64
import binascii
import json
import os
import secrets
from datetime import date

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db
from .normalize import GEOS, NAME_STATUSES, STAGES, TYPES
from .regions import REGION_NAMES

if not config.APP_PASSWORD:
    raise SystemExit("Задай APP_PASSWORD в .env: без пароля сервис не запускается")

STATIC = config.ROOT / "app" / "static"
BASE = config.BASE_PATH
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
router = APIRouter(prefix=BASE)


def _authorized(header: str) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        login, _, password = base64.b64decode(encoded).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    login_ok = secrets.compare_digest(login.encode(), config.APP_LOGIN.encode())
    password_ok = secrets.compare_digest(password.encode(), config.APP_PASSWORD.encode())
    return login_ok and password_ok


@app.middleware("http")
async def require_password(request: Request, call_next):
    if request.url.path == f"{BASE}/health" or _authorized(request.headers.get("authorization", "")):
        response = await call_next(request)
        # Карта и её API обновляются независимо от портала. Запрещаем браузеру держать
        # старую HTML/JS-версию, иначе после импорта регионов вкладка показывает прежнюю базу.
        if request.url.path.startswith(f"{BASE}/static/"):
            response.headers["Cache-Control"] = "public, max-age=2592000, immutable"
        elif request.url.path.startswith(f"{BASE}/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Cache-Control"] = "no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        # Один раз очищаем ранее накопленный кэш карты у каждого браузера.
        # Месяц меняет версию автоматически, а MAP_CACHE_EPOCH позволяет сделать
        # внеплановый сброс по команде без изменения логики приложения.
        cache_version = f"{date.today():%Y-%m}:{os.getenv('MAP_CACHE_EPOCH', '5')}"
        if request.url.path in {BASE, f"{BASE}/"} and request.cookies.get("map_cache_version") != cache_version:
            response.headers["Clear-Site-Data"] = '"cache"'
            response.set_cookie("map_cache_version", cache_version, path=f"{BASE}/",
                                secure=True, httponly=True, samesite="lax", max_age=31_536_000)
        return response
    return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="map", charset="UTF-8"'})


class PlotPatch(BaseModel):
    zu_name: str | None = None
    object_name: str | None = None
    name_status: str | None = None
    developer: str | None = None
    geo: str | None = None
    address: str | None = None
    district: str | None = None
    lat: float | None = None
    lon: float | None = None
    types: list[str] | None = None
    stage: str | None = None
    fields: dict[str, str] | None = None
    notes: str | None = None
    verified: bool | None = None
    hidden: bool | None = None


@router.get("/health")
def health():
    return {"ok": True}


@router.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/api/meta")
def meta():
    conn = db.connect()
    try:
        last = conn.execute("SELECT max(date) AS d, count(*) AS n FROM posts").fetchone()
        geos = []
        for row in conn.execute("""SELECT geo, count(*) count, avg(lat) lat, avg(lon) lon
                                   FROM plots WHERE hidden = 0 AND lat IS NOT NULL
                                   GROUP BY geo ORDER BY count(*) DESC"""):
            code = int(row["geo"][1:]) if row["geo"].startswith("r") and row["geo"][1:].isdigit() else None
            geos.append({"value": row["geo"], "label": REGION_NAMES.get(code, row["geo"]),
                         "count": row["count"], "center": [row["lon"], row["lat"]], "zoom": 7,
                         "cities": []})
        geos_by_value = {geo["value"]: geo for geo in geos}
        for row in conn.execute("""SELECT geo, json_extract(fields, '$.city') city, count(*) count,
                                          avg(lat) lat, avg(lon) lon
                                   FROM plots
                                   WHERE hidden = 0 AND lat IS NOT NULL
                                     AND json_extract(fields, '$.city') IS NOT NULL
                                   GROUP BY geo, city ORDER BY city"""):
            if row["geo"] in geos_by_value:
                geos_by_value[row["geo"]]["cities"].append({
                    "value": row["city"], "label": row["city"], "count": row["count"],
                    "center": [row["lon"], row["lat"]], "zoom": 11,
                })
        total = conn.execute("SELECT count(*) FROM plots WHERE hidden = 0").fetchone()[0]
        return {"map_style": config.MAP_STYLE_URL, "map_style_dark": config.MAP_STYLE_DARK_URL,
                "channel": config.TG_CHANNEL,
                "last_post": last["d"], "posts": last["n"], "llm": bool(config.LLM_API_KEY),
                "geos": geos, "plots_total": total}
    finally:
        conn.close()


@router.get("/api/plots")
def list_plots(offset: int = 0, limit: int = 500, geo: str | None = None):
    conn = db.connect()
    try:
        limit = max(1, min(limit, 2000))
        where, params = "hidden = 0", []
        if geo:
            where += " AND geo = ?"
            params.append(geo)
        total = conn.execute(f"SELECT count(*) FROM plots WHERE {where}", params).fetchone()[0]
        rows = conn.execute(f"""SELECT * FROM plots WHERE {where}
            ORDER BY CASE geo WHEN 'r77' THEN 0 WHEN 'r50' THEN 1 ELSE 2 END, last_seen DESC
            LIMIT ? OFFSET ?""", [*params, limit, max(0, offset)]).fetchall()
        counts = {r["plot_id"]: r["n"] for r in conn.execute(
            "SELECT plot_id, count(*) AS n FROM events GROUP BY plot_id")}
        return {"items": [{**db.plot_to_dict(r), "events_count": counts.get(r["id"], 0)} for r in rows],
                "total": total, "offset": offset, "limit": limit}
    finally:
        conn.close()


@router.get("/api/plots/{plot_id}")
def get_plot(plot_id: int):
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM plots WHERE id = ?", (plot_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        events = conn.execute(
            "SELECT post_id, date, stage, summary FROM events WHERE plot_id = ? ORDER BY date DESC", (plot_id,)
        ).fetchall()
        plot = db.plot_to_dict(row)
        plot["events"] = [
            {**dict(e), "url": f"https://t.me/{config.TG_CHANNEL}/{e['post_id']}"} for e in events
        ]
        return plot
    finally:
        conn.close()


@router.patch("/api/plots/{plot_id}")
def patch_plot(plot_id: int, patch: PlotPatch):
    values = patch.model_dump(exclude_unset=True)
    if "stage" in values and values["stage"] not in STAGES:
        raise HTTPException(422, "Неизвестная стадия")
    if "name_status" in values and values["name_status"] not in NAME_STATUSES:
        raise HTTPException(422, "Неизвестный статус названия")
    if "geo" in values and values["geo"] not in GEOS:
        raise HTTPException(422, "Неизвестная география")
    if not set(values.get("types") or []) <= set(TYPES):
        raise HTTPException(422, "Неизвестный тип")
    if "lat" in values:
        values["precision"] = "manual"
    for key in ("types", "fields"):
        if key in values:
            values[key] = json.dumps(values[key], ensure_ascii=False)
    if not values:
        return get_plot(plot_id)
    conn = db.connect()
    try:
        assignments = ", ".join(f"{name} = ?" for name in values)  # имена только из PlotPatch
        cursor = conn.execute(f"UPDATE plots SET {assignments} WHERE id = ?", [*values.values(), plot_id])
        conn.commit()
        if not cursor.rowcount:
            raise HTTPException(404)
    finally:
        conn.close()
    return get_plot(plot_id)


app.include_router(router)
app.mount(f"{BASE}/static", StaticFiles(directory=STATIC), name="static")

if BASE:
    @app.get(BASE)
    def add_slash():
        return RedirectResponse(f"{BASE}/")
