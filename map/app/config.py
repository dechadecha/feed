"""Настройки сервиса. Всё, что зависит от сервера, приходит из окружения."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

APP_LOGIN = os.getenv("APP_LOGIN", "konkurenty")
APP_PASSWORD = os.getenv("APP_PASSWORD", "")
BASE_PATH = os.getenv("BASE_PATH", "/map").rstrip("/")
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "map.db"
SEED_PATH = ROOT / "seed" / "map.db.gz"

TG_CHANNEL = os.getenv("TG_CHANNEL", "propertyinsider")
COLLECT_DAYS = int(os.getenv("COLLECT_DAYS", "180"))
COLLECT_EVERY_HOURS = float(os.getenv("COLLECT_EVERY_HOURS", "24"))

LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
# Запасные модели: у бесплатного плана дневной лимит считается отдельно по каждой.
LLM_FALLBACK_MODELS = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "openai/gpt-oss-20b").split(",") if m.strip()]

MAP_STYLE_URL = os.getenv("MAP_STYLE_URL", "https://tiles.openfreemap.org/styles/liberty")
MAP_STYLE_DARK_URL = os.getenv("MAP_STYLE_DARK_URL", "https://tiles.openfreemap.org/styles/dark")
OVERPASS_URL = os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
USER_AGENT = os.getenv("USER_AGENT", "competitor-map/1.0")
