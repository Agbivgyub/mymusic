"""Настройки приложения. Всё можно переопределить переменными окружения."""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent

LIBRARY_DIR = Path(
    os.environ.get("MYMUSIC_LIBRARY", str(Path.home() / "Music"))
).expanduser()

DATA_DIR = Path(
    os.environ.get("MYMUSIC_DATA", str(PROJECT_DIR / "data"))
).expanduser()

DB_PATH = DATA_DIR / "mymusic.db"
COVER_DIR = DATA_DIR / "covers"
VIDEO_DIR = DATA_DIR / "videos"

WEB_DIR = PROJECT_DIR / "web"

# Куда build-apk.sh кладёт update.json и свежий APK для обновления с телефона.
UPDATE_DIR = Path(
    os.environ.get("MYMUSIC_UPDATE_DIR", str(PROJECT_DIR / "android"))
).expanduser()

HOST = os.environ.get("MYMUSIC_HOST", "127.0.0.1")
PORT = int(os.environ.get("MYMUSIC_PORT", "8765"))

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".oga", ".opus",
    ".wav", ".wv", ".aiff", ".aif", ".ape", ".mpc",
}

# Длительность фрагмента для аудиоанализа (секунды).
ANALYSIS_SECONDS = 90
ANALYSIS_SR = 22050

# Сколько треков максимум в автоматической подборке.
COLLECTION_SIZE = 30

# Подборка «Новое»: последние добавленные треки для оценки пользователями.
NEW_COLLECTION_SIZE = 20


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVER_DIR.mkdir(parents=True, exist_ok=True)
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
