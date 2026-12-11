import base64
import json
import os

os.environ["APP_PASSWORD"] = "secret"
os.environ["APP_LOGIN"] = "konkurenty"
os.environ["BASE_PATH"] = "/map"

from app.extract import extract_rules
from app.normalize import main_house, name_key, plot_key
from app.telegram import parse_page


def test_key_merges_spellings():
    assert plot_key("2-й Синичкина, 1А") == plot_key("2-я Синичкина, 1а")
    assert plot_key("Ленинградское шоссе, 65") == plot_key("Ленинградское, 65")
    assert plot_key("Большая Филёвская, 2") != plot_key("Большая Филёвская, 2Б")
    assert plot_key("5\u2011ая Магистральная, 15") == plot_key("5-ая Магистральная, 15")
    assert plot_key("Цветной, 30–32–34") == plot_key("Цветной, 30 32 34")
    assert name_key("ЖК PRIDE") == name_key("ЖК «Прайд»")
    assert name_key("Will Towers") == name_key("Вил Тауэрс")


def test_main_house():
    assert main_house("24, стр. 24") == "24"
    assert main_house("8–10") == "8"
    assert main_house("10А/21") == "10а"
    assert main_house("24С2") == "24"
    assert main_house("9к4") == "9"
    assert main_house("д. 2, стр. 5") == "2"
    assert main_house("2Г") == "2г"


def test_rules_extract_address_and_alias():
    text = ("Мухин раскопал проект на ЗУ «Шарикоподшипниковская, 11» или ЗУ «1-я Дубровская, 13А». "
            "Девелопером выступит ГК «Основа». Согласовали 138 тыс. кв. м и АГР, квартиры.")
    [obj] = extract_rules(text)
    assert obj["zu_name"] == "Шарикоподшипниковская, 11"
    assert obj["aliases"] == ["1-я Дубровская, 13А"]
    assert obj["developer"] == "Основа"
    assert obj["stage"] == "permits"
    assert "flats" in obj["types"]
    assert obj["fields"]["area"].startswith("138")


def test_rules_extract_venue():
    [obj] = extract_rules("На ЗУ «Тверская, 10» откроется новый конференц-зал и площадка для мероприятий.")
    assert "venues" in obj["types"]


def test_developer_spellings():
    from pathlib import Path

    from app.developers import REGISTRY, resolve
    assert resolve("Филиал MR-MR Орион")[0] == "MR Group"
    assert resolve("КОЛДИ") == resolve("Колди")
    assert resolve("Региональный Аквилон")[0] == "Аквилон"
    assert resolve("Capital Alliance") == ("Capital Alliance", None)
    assert resolve("Бюро Kanva") == (None, None)
    assert resolve("Asadov") == (None, None)
    for _, logo, _ in REGISTRY:
        assert logo is None or (Path("app/static/logos") / logo).exists()


def test_yandex_poi_state_and_choice():
    from app.yandex_poi import STATE_MARKER, choose, state_items
    item = {"title": "ЖК Тест", "coordinates": [37.6, 55.7], "chain": {"name": "Тест"},
            "businessImages": {"logo": {"urlTemplate": "https://example/%s"}}, "id": "1"}
    html = STATE_MARKER + json.dumps({"stack": [{"results": {"items": [item]}}]}) + "</script>"
    assert state_items(html) == [item]
    project = {"object_name": "ЖК Тест", "brand": "Тест", "lat": 55.7, "lon": 37.6}
    assert choose([item], project)["id"] == "1"


def test_domrf_locality():
    from app.domrf_projects import locality, project_types
    assert locality("г. Якутск, улица Петровского") == "г. Якутск"
    assert locality("Красноярский край, город Ачинск, улица Ленина") == "город Ачинск"
    assert locality("Республика, с. Майя, квартал Новый") == "с. Майя"
    assert project_types([{"objCommercNm": "Апарт-отель Парус", "objElemLivingCnt": 0}]) == ["apartments", "hotels"]
    assert project_types([{"objCommercNm": "Деловой центр", "objElemLivingCnt": 0}]) == ["offices"]
    assert project_types([{"objCommercNm": "ЖК в Котельниках", "objElemLivingCnt": 10}]) == ["flats"]


def test_building_choice():
    from app.geocode import house_variants, pick_building, same_ordinal
    assert {"94к4", "94с4"} <= house_variants("94/4")
    assert "6к2" in house_variants("6 корп 2")
    assert "2с5" in house_variants("д. 2, стр. 5")
    buildings = [{"house": "94 к4", "lat": 55.7, "lon": 37.6}, {"house": "94", "lat": 55.8, "lon": 37.7}]
    assert pick_building(buildings, "94/4", 55.75, 37.65)["precision"] == "house"
    assert pick_building(buildings, "94/4", 55.75, 37.65)["house"] == "94 к4"
    assert pick_building([{"house": "30", "lat": 55.7, "lon": 37.6}], "30А", 55.7, 37.6)["precision"] == "near"
    assert pick_building([{"house": "12", "lat": 55.7, "lon": 37.6}], "30", 55.7, 37.6) is None
    assert same_ordinal("5-ая Магистральная", "5-я магистральная улица")
    assert not same_ordinal("5-ая Магистральная", "3-я магистральная улица")
    assert same_ordinal("Столярный", "столярный переулок")


def test_parse_page():
    page = ('<div class="tgme_widget_message_wrap"><div data-post="ch/5">'
            '<div class="tgme_widget_message_text js">Текст<br/>дальше</div>'
            '<div class="tgme_widget_message_footer"><time datetime="2026-11-01T10:00:00+00:00"></time></div>')
    assert parse_page(page, "ch") == [{"id": 5, "date": "2026-11-01T10:00:00+00:00", "text": "Текст\nдальше"}]


def test_password_required(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import config, main
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "no-seed.gz")
    client = TestClient(main.app)
    good = {"Authorization": "Basic " + base64.b64encode(b"konkurenty:secret").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"konkurenty:wrong").decode()}
    assert client.get("/map/api/plots").status_code == 401
    assert client.get("/map/api/plots", headers=bad).status_code == 401
    assert client.get("/map/health").status_code == 200
    assert client.get("/map/api/plots", headers=good).json() == {
        "items": [], "total": 0, "offset": 0, "limit": 500,
    }


def test_existing_database_gets_moscow_geo(tmp_path, monkeypatch):
    import sqlite3
    from app import config, db
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "old.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "none.gz")
    old = sqlite3.connect(config.DB_PATH)
    old.execute("CREATE TABLE plots (id INTEGER PRIMARY KEY, key TEXT, zu_name TEXT, source TEXT)")
    old.execute("INSERT INTO plots (key, zu_name, source) VALUES ('x', 'Объект', 'rules')")
    old.commit()
    old.close()
    conn = db.connect()
    assert conn.execute("SELECT geo FROM plots").fetchone()["geo"] == "moscow"
    conn.close()


def test_snapshot_restores_on_empty_server(tmp_path, monkeypatch):
    from app import backup, config, db
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "old")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "old" / "map.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "seed" / "map.db.gz")
    conn = db.connect()
    conn.execute("INSERT INTO posts (id, date, text) VALUES (1, '2026-11-01', 'пост')")
    conn.commit()
    conn.close()
    backup.make_snapshot()
    first = config.SEED_PATH.read_bytes()
    backup.make_snapshot()
    assert config.SEED_PATH.read_bytes() == first

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "new")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "new" / "map.db")
    conn = db.connect()
    assert conn.execute("SELECT text FROM posts").fetchone()["text"] == "пост"
    conn.close()


def _item(**extra):
    base = {"id": 1, "name": "ЖК Стендаль", "developer": "Колди", "status": "Сдача в 4 кв. 2027", "done": False,
            "types": ["flats"], "street": "Малый Лёвшинский переулок", "house": "7", "address": "Москва, Малый Лёвшинский",
            "district": "Хамовники", "lat": 55.74, "lon": 37.58, "url": "https://x", "deadline": "4 кв. 2027", "price": None}
    return {**base, **extra}


def test_market_import(tmp_path, monkeypatch):
    from app import cian_import, config, db
    from app.pipeline import upsert_object
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "none.gz")
    conn = db.connect()
    conn.execute("INSERT INTO posts (id, date, text) VALUES (1, '2026-11-01', 'пост')")
    obj = {"zu_name": "Малый Лёвшинский, 7", "aliases": [], "street_full": None, "developer": "КОЛДИ",
           "object_name": None, "name_status": "none", "types": ["land"], "stage": "concept", "fields": {}, "summary": ""}
    upsert_object(conn, obj, {"id": 1, "date": "2026-11-01"}, "llm")
    far = _item(id=2, name="Другой", developer="ПИК", street=None, house=None, lat=55.9, lon=37.7)
    near_other = _item(id=3, name="Сосед", developer="ПИК", street=None, house=None, lat=55.7401, lon=37.5801)
    done = _item(id=4, name="Старый", done=True, status="Сдан", lat=None, lon=None, street=None, house=None)
    conn.execute("UPDATE plots SET lat = 55.74, lon = 37.58")
    result = cian_import.run(conn, [_item(), far, near_other, done])
    assert (result["matched"], result["added"], result["skipped_done"]) == (1, 2, 1)
    assert len(result["review"]) == 1
    plot = conn.execute("SELECT * FROM plots WHERE zu_name LIKE '%Лёвшинский, 7'").fetchone()
    assert plot["object_name"] == "ЖК Стендаль" and plot["stage"] == "sales" and plot["precision"] == "cian"
    assert plot["verified"] == 1
    assert "land" not in plot["types"]
    again = cian_import.run(conn, [_item(), far, near_other, done])
    assert (again["matched"], again["added"]) == (3, 0)
    assert conn.execute("SELECT count(*) FROM plots").fetchone()[0] == 3
    conn.close()


def test_auto_verification_only_accepts_exact_locations(tmp_path, monkeypatch):
    from app import config, db, verification
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "none.gz")
    conn = db.connect()
    for n, precision in enumerate(("house", "cian", "manual", "street", "near", "none"), 1):
        conn.execute(
            "INSERT INTO plots (key, zu_name, precision, source) VALUES (?, ?, ?, 'llm')",
            (f"p{n}", f"Объект {n}", precision),
        )
    conn.commit()
    result = verification.run(conn)
    assert result == {"checked": 6, "verified": 3, "remaining": 3}
    assert conn.execute("SELECT count(*) FROM plots WHERE verified = 1").fetchone()[0] == 3
    conn.close()


def test_domrf_import_matches_name_and_nearby_coordinates(tmp_path, monkeypatch):
    from app import config, db, domrf_import
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "SEED_PATH", tmp_path / "none.gz")
    conn = db.connect()
    conn.execute(
        """INSERT INTO plots (key, zu_name, object_name, lat, lon, precision, source)
           VALUES ('q', 'Магистральная, 1', 'QOOB', 55.7500, 37.5500, 'street', 'llm')"""
    )
    payload = {"asof": "2026-11-25", "count": 1, "rows": [{
        "objId": 10, "objCommercNm": "КУБ", "rpdRegionCd": 77,
        "objAddr": "г. Москва, Магистральная улица, 1", "shortAddr": "Москва, Магистральная, 1",
        "latitude": 55.7505, "longitude": 37.5505, "objElemLivingCnt": 20,
        "objFloorMax": 12, "objReady100PercDt": "2028-12-31",
        "developer": {"shortName": "СЗ КУБ"},
    }]}
    dry = domrf_import.run(conn, payload, False)
    assert dry["newly_verified"] == 1 and dry["coordinates_improved"] == 1
    domrf_import.run(conn, payload, True)
    row = conn.execute("SELECT * FROM plots").fetchone()
    assert row["verified"] == 1 and row["precision"] == "domrf"
    assert json.loads(row["fields"])["domrf"]["ids"] == [10]
    conn.close()
