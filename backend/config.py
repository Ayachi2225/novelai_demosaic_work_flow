from __future__ import annotations

import json
from pathlib import Path

from backend.models import AppSettings

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / ".webwuma_data"
CONFIG_PATH = DATA_DIR / "settings.json"
PROJECTS_DIR = DATA_DIR / "projects"


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> AppSettings:
    ensure_data_dirs()
    if not CONFIG_PATH.exists():
        settings = AppSettings()
        save_settings(settings)
        return settings
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return AppSettings(**raw)
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings) -> AppSettings:
    ensure_data_dirs()
    CONFIG_PATH.write_text(
        json.dumps(settings.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return settings
